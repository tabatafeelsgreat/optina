"""Техническое GPT-ревью PR через OpenAI Responses API.

Запускается из .github/workflows/gpt-review.yml. Только стандартная библиотека.
Без OPENAI_API_KEY ничего не делает (бот выключен).

В OpenAI уходят только файлы, разрешённые tech-paths.txt и не попавшие в
content-paths.txt (по новому и старому имени). Описание PR и комментарии людей
не отправляются. Итоговый вердикт считает скрипт, а не модель.
"""

import base64
import fnmatch
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
GITHUB_API = "https://api.github.com"
OPENAI_API = "https://api.openai.com/v1"

MAX_FILES = 3000  # предел GitHub для списка файлов PR
MAX_DIFF_CHARS = 200_000
MAX_PREV_REVIEW_CHARS = 6_000
MAX_UPLOAD_FILES = 20
MAX_UPLOAD_BYTES = 200_000
UPLOAD_TTL_S = 3600  # OpenAI удалит загрузки сам, даже если уборка не выполнится
BUDGET_S = int(os.environ.get("GPT_REVIEW_BUDGET_S") or 1200)  # задание ограничено 30 мин
CLEANUP_RESERVE_S = 120

MARKER = "<!-- gpt-review -->"
PILOT = "Пилот: это дополнительное ревью, вердикт бота не разрешает слияние."

V_APPROVE = "Вердикт: одобряю"
V_BLOCK = "Вердикт: не одобряю"
V_CONSULTANT = "Вердикт: нужен консультант"
V_UNCHECKED = "Вердикт: не проверено"
V_STALE = "Вердикт: устарело"

# $ за 1 млн токенов (вход, вход из кэша, выход, запись в кэш на 30 мин), обычный тариф;
# Flex = половина. Источник: developers.openai.com/api/docs/pricing, 30.10.2026.
PRICES = {
    "gpt-6-luna": (0.10, 0.01, 0.50, 0.125),
    "gpt-6.1-terra": (1.00, 0.05, 5.00, 1.25),
    "gpt-6.1-sol": (2.00, 0.10, 10.00, 2.50),
    "gpt-6-astra": (10.00, 1.00, 50.00, 12.50),
}
CONTAINER_1GB_USD = 0.03  # Code Interpreter, 1 ГБ, за сессию контейнера

def _obj(fields, enums=None):
    enums = enums or {}
    return {"type": "object", "additionalProperties": False, "required": list(fields),
            "properties": {k: ({"type": "string", "enum": enums[k]} if k in enums else {"type": "string"})
                           for k in fields}}


_STR_LIST = {"type": "array", "items": {"type": "string"}}

BLOCKER_FIELDS = ["file", "location", "trigger", "actual", "expected", "impact", "fix", "evidence", "evidence_kind"]
EVIDENCE_KINDS = {
    "executed": "исполнение исходной функции",
    "code_path": "однозначный путь по коду (не исполнялось)",
    "obvious_secret": "очевидная утечка секрета",
}
SUSPICION_FIELDS = ["file", "concern", "to_verify"]
CONSULTANT_FIELDS = ["file", "location", "category", "change", "question", "since_previous"]
CONSULTANT_CATEGORIES = {
    "medical": "медицинский смысл, пороги, личные рекомендации",
    "answer_safety": "правила безопасности ответа",
    "consent": "смысл согласия",
    "data_processing": "цели и сроки обработки данных",
    "access": "права доступа",
    "legal": "юридические обещания",
    "sources": "существенные утверждения об источниках",
}
SINCE_PREVIOUS = ["new", "repeated"]
LIST_KEYS = ["notes", "user_facing_text", "executed", "statically_read", "author_claims",
             "not_checked", "insufficient_context"]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["blockers", "suspicions", "consultant_required"] + LIST_KEYS,
    "properties": {
        "blockers": {"type": "array", "items": _obj(BLOCKER_FIELDS, {"evidence_kind": list(EVIDENCE_KINDS)})},
        "suspicions": {"type": "array", "items": _obj(SUSPICION_FIELDS)},
        "consultant_required": {"type": "array", "items": _obj(
            CONSULTANT_FIELDS, {"category": list(CONSULTANT_CATEGORIES), "since_previous": SINCE_PREVIOUS})},
        **{k: _STR_LIST for k in LIST_KEYS},
    },
}

EMPTY_REVIEW = {k: [] for k in SCHEMA["required"]}


def load_patterns(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return [s.strip() for s in f if s.strip() and not s.lstrip().startswith("#")]


def _match(name, patterns):
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def classify(f, content_patterns, tech_patterns):
    """content / tech / other. Учитывает старое имя при переименовании."""
    names = [f["filename"]] + ([f["previous_filename"]] if f.get("previous_filename") else [])
    if any(_match(n, content_patterns) for n in names):
        return "content"
    if all(_match(n, tech_patterns) for n in names):
        return "tech"
    return "other"


def split_files(files, content_patterns, tech_patterns):
    groups = {"tech": [], "content": [], "other": []}
    for f in files:
        groups[classify(f, content_patterns, tech_patterns)].append(f)
    return groups


def build_diff(tech_files, uploaded_names, limit=MAX_DIFF_CHARS):
    """Возвращает (diff, список неполностью переданных файлов)."""
    parts, total, gaps = [], 0, []
    for f in tech_files:
        name = f["filename"]
        patch = f.get("patch")
        if patch is None:
            if name not in uploaded_names:  # удалённый файл без patch ревьюер тоже не видит
                gaps.append(f"{name}: нет diff и полного файла")
            block = f"### {name} ({f['status']})\n(diff не передан GitHub; см. полный файл в песочнице, если загружен)\n"
        else:
            block = f"### {name} ({f['status']})\n```diff\n{patch}\n```\n"
        if total + len(block) > limit:
            gaps.append(f"{name}: diff не поместился в лимит")
            continue
        parts.append(block)
        total += len(block)
    return "".join(parts), gaps


def last_bot_comment(comments):
    """Полный текст последнего комментария бота (без маркера) или ""."""
    for c in reversed(comments):
        if (c.get("user") or {}).get("type") == "Bot" and (c.get("body") or "").startswith(MARKER):
            return c["body"][len(MARKER):]
    return ""


def last_bot_review(comments):
    return last_bot_comment(comments)[:MAX_PREV_REVIEW_CHARS]


COMPLETE_RE = re.compile(r"<!-- gpt-review-complete head=([0-9A-Za-z]+) base=([0-9A-Za-z]+) -->")
COMPARE_FILES_LIMIT = 300  # GitHub compare отдаёт не больше 300 файлов


def is_complete(review, stale, gaps):
    """Техническая часть проверена полностью: только тогда HEAD годится как точка отсчёта дельты."""
    return (not stale and review is not None and not gaps and not review["insufficient_context"]
            and not any(s.get("_demoted") for s in review["suspicions"]))


def complete_marker(head, base):
    return f"<!-- gpt-review-complete head={head} base={base} -->"


def previous_head(prev_review):
    """(HEAD, база) прошлого ПОЛНОГО ревью из метки в комментарии бота, или None.

    Незасчитанное, неполное или устаревшее ревью метку не ставит: тогда дельты нет
    и проверяются все технические файлы.
    """
    m = COMPLETE_RE.search(prev_review or "")
    return (m.group(1), m.group(2)) if m else None


def prev_anchor(prev_full):
    """Точка отсчёта дельты. Если прошлое ревью не помещается в лимит, модель не увидит
    всех прежних замечаний, поэтому дельтой ограничивать нельзя: проверяется всё."""
    if len(prev_full) > MAX_PREV_REVIEW_CHARS:
        return None
    return previous_head(prev_full)


def review_delta(prev, head, base, compare, tech_names):
    """Технические файлы, изменённые после прошлого полного ревью: (список, пояснение).

    None — дельта неизвестна, проверить всё: нет полного прошлого ревью, сменилась база,
    история переписана, compare недоступен или мог обрезать список файлов.
    """
    if not prev:
        return None, ""
    prev_head, prev_base = prev
    if prev_base != base:
        return None, "База PR изменилась после прошлого ревью: проверь все технические файлы."
    if prev_head == head:
        return [], "HEAD и база не изменились с прошлого ревью."
    try:
        data = compare(prev_head, head)
    except Exception as e:  # noqa: BLE001 — любая ошибка = дельта неизвестна
        return None, f"Дельту с прошлого ревью ({prev_head[:12]}) определить не удалось: {e}. Проверь все технические файлы."
    if data.get("status") not in ("ahead", "identical"):
        return None, f"История PR переписана после прошлого ревью ({prev_head[:12]}): проверь все технические файлы."
    files = data.get("files") or []
    if len(files) >= COMPARE_FILES_LIMIT:
        return None, "Список изменений с прошлого ревью мог быть обрезан: проверь все технические файлы."
    names = sorted({f["filename"] for f in files} & set(tech_names))
    return names, ""


def build_input(pr, groups, diff, uploaded_names, prev_review, delta=None, delta_note=""):
    lines = [
        f"PR #{pr['number']}, HEAD {pr['head']['sha']}, база {pr['base']['ref']}.",
        "Описание PR и комментарии людей намеренно не передаются.",
        "",
        "## Технические файлы",
    ]
    lines += [f"- {f['filename']} ({f['status']}, +{f.get('additions', 0)}/-{f.get('deletions', 0)})"
              for f in groups["tech"]] or ["- нет"]
    hidden = groups["content"] + groups["other"]
    lines += ["", f"## Не переданы (содержание или вне списка технических): {len(hidden)} файл(ов)"]
    lines += ["", "## Полные файлы в песочнице"]
    lines += [f"- {n} (в песочнице: {n.replace('/', '__')})" for n in uploaded_names] or ["- не загружены: проверяй по diff"]
    if prev_review:
        lines += ["", "## Твоё прошлое ревью этого PR", prev_review]
        lines += ["", "## Повторное ревью: технические файлы, изменённые после прошлого ревью"]
        if delta is None:
            lines.append(delta_note or "Дельта неизвестна: проверь все технические файлы.")
        elif delta:
            lines += [f"- {n}" for n in delta]
            lines.append("Проверь прежние существенные замечания и эту дельту; остальное заново не проверяй.")
        else:
            lines.append(delta_note or "Технические файлы не менялись: проверь только прежние существенные замечания.")
    lines += ["", "## Diff технических файлов", diff]
    return "\n".join(lines)


def _valid_items(items, fields, enums=None):
    enums = enums or {}
    for it in items:
        if not isinstance(it, dict) or set(it) != set(fields):
            return False
        if not all(isinstance(it[k], str) for k in fields):
            return False
        if any(it[k] not in allowed for k, allowed in enums.items()):
            return False
    return True


def parse_review(resp):
    """Структурированный ответ модели или None, если он неполный/некорректный.

    Блокер без обязательных частей (условия, факт, ожидание, последствия, правка,
    доказательство) не считается блокером: он переносится в подозрения с пометкой
    `_demoted`, и вердикт «одобряю» становится невозможен (см. decide).
    Обращение к консультанту без конкретного изменения и вопроса — некорректный ответ.
    """
    if resp.get("status") != "completed":
        return None
    text = output_text(resp)
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or set(data) != set(SCHEMA["required"]):
        return None
    for key in SCHEMA["required"]:
        if not isinstance(data[key], list):
            return None
    if not _valid_items(data["blockers"], BLOCKER_FIELDS, {"evidence_kind": list(EVIDENCE_KINDS)}):
        return None
    if not _valid_items(data["suspicions"], SUSPICION_FIELDS):
        return None
    if not _valid_items(data["consultant_required"], CONSULTANT_FIELDS,
                        {"category": list(CONSULTANT_CATEGORIES), "since_previous": SINCE_PREVIOUS}):
        return None
    if any(not c["change"].strip() or not c["question"].strip() for c in data["consultant_required"]):
        return None
    for key in LIST_KEYS:
        if not all(isinstance(x, str) for x in data[key]):
            return None
    blockers, demoted = [], []
    for b in data["blockers"]:
        need = ["file", "trigger", "actual", "expected", "impact", "fix"]
        if b["evidence_kind"] != "obvious_secret":
            need.append("evidence")
        if all(b[k].strip() for k in need):
            blockers.append(b)
        else:
            demoted.append({"file": b["file"], "concern": b["actual"] or b["impact"] or b["trigger"],
                            "to_verify": "блокер заявлен без полного доказательства", "_demoted": True})
    data["blockers"] = blockers
    data["suspicions"] = data["suspicions"] + demoted
    return data


def decide(review, stale, gaps, groups):
    """Единственный итог: (вердикт, причины). Модель вердикт не выбирает.

    Изменённые тексты для пользователя (`user_facing_text`) — только перечень:
    сами по себе консультанта не требуют. Консультант нужен по обоснованным пунктам
    `consultant_required` и по файлам содержания, которые бот не видел.
    """
    if stale:
        return V_STALE, ["HEAD или база PR изменились во время ревью: запустите /gpt-review снова."]
    if review is None:
        return V_UNCHECKED, ["Ответ модели неполный или некорректный, ревью не засчитано."]
    if review["blockers"]:
        return V_BLOCK, [f"Блокеров: {len(review['blockers'])}."]

    unchecked, consultant = [], []
    if gaps:
        unchecked.append("Проверены не все технические изменения: " + "; ".join(gaps))
    if review["insufficient_context"]:
        unchecked.append("Ревьюеру не хватило контекста: " + "; ".join(review["insufficient_context"]))
    if groups["other"]:
        unchecked.append(f"Файлы вне списка технических ({len(groups['other'])}) не отправлялись и не проверены.")
    if any(s.get("_demoted") for s in review["suspicions"]):
        unchecked.append("Блокер заявлен без доказательства и перенесён в подозрения: нужна проверка.")

    if groups["content"]:
        consultant.append(f"Файлы содержания ({len(groups['content'])}) бот не видел: "
                          "содержательная часть не проверена, смотрит консультант.")
    items = review["consultant_required"]
    new = [c for c in items if c["since_previous"] == "new"]
    if new:
        consultant.append(f"Вопросов консультанту по существу: {len(new)}.")
    if len(items) > len(new):
        consultant.append(f"Повторяются вопросы прошлого ревью ({len(items) - len(new)}): "
                          "если консультант их уже согласовал в этой задаче, повторно не нужно.")

    if unchecked:
        return V_UNCHECKED, unchecked + consultant
    if consultant:
        return V_CONSULTANT, consultant
    reasons = []
    if review["suspicions"]:
        reasons.append(f"Неподтверждённых подозрений: {len(review['suspicions'])} (см. «осталось проверить»).")
    return V_APPROVE, reasons


def render(pr_sha, verdict, reasons, review, groups, meta):
    out = [MARKER, f"**GPT-ревью HEAD `{pr_sha}`** (техническая часть)", "", f"_{PILOT}_", ""]
    for title, files in [("Файлы содержания, не отправлялись в OpenAI (не проверены)", groups["content"]),
                         ("Файлы вне списка технических, не отправлялись (не проверены)", groups["other"])]:
        if files:
            out.append(f"{title}: " + ", ".join(f"`{f['filename']}`" for f in files[:30])
                       + (" …" if len(files) > 30 else ""))
            out.append("")
    if review:
        for i, b in enumerate(review["blockers"], 1):
            out += [f"**Блокер {i}.** `{b['file']}` {b['location']}".rstrip(),
                    f"- Когда срабатывает: {b['trigger']}",
                    f"- Фактически: {b['actual']}",
                    f"- Ожидается: {b['expected']}",
                    f"- Последствия: {b['impact']}",
                    f"- Исправить: {b['fix']}",
                    f"- Доказательство ({EVIDENCE_KINDS[b['evidence_kind']]}): {b['evidence'] or '—'}", ""]
        if review["suspicions"]:
            out.append("**Неподтверждённые подозрения (не блокеры):**")
            out += [f"- `{s['file']}`: {s['concern']} Осталось проверить: {s['to_verify']}"
                    for s in review["suspicions"]]
            out.append("")
        if review["consultant_required"]:
            out.append("**Вопросы консультанту:**")
            for c in review["consultant_required"]:
                again = " (повтор из прошлого ревью)" if c["since_previous"] == "repeated" else ""
                out.append(f"- `{c['file']}` {c['location']} — {CONSULTANT_CATEGORIES[c['category']]}{again}. "
                           f"Изменение: {c['change']} Вопрос: {c['question']}")
            out.append("")
        for title, key in [("Замечания", "notes"),
                           ("Изменённые тексты для пользователя (перечень, консультант не обязателен)", "user_facing_text"),
                           ("Выполнено лично в песочнице", "executed"),
                           ("Прочитано статически", "statically_read"),
                           ("Утверждения из кода и комментариев, не проверены", "author_claims"),
                           ("Не хватило контекста", "insufficient_context"),
                           ("Не проверялось", "not_checked")]:
            if review[key]:
                out.append(f"**{title}:**")
                out += [f"- {x}" for x in review[key]]
                out.append("")
    out += [f"**{verdict}**"] + [f"- {r}" for r in reasons]
    out.append(meta)
    return "\n".join(out)


def output_text(resp):
    out = []
    for item in resp.get("output", []):
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    out.append(part.get("text", ""))
    return "\n".join(out).strip()


def token_cost(model, usage):
    """(обычная цена, цена Flex) токенов этого ответа в $, без песочницы; None, если цены нет."""
    # API может вернуть снимок модели с датой: gpt-6.1-sol-2026-10-01.
    keys = [k for k in PRICES if model == k or (model or "").startswith(k + "-")]
    price = PRICES[max(keys, key=len)] if keys else None
    if not price or not usage:
        return None
    inp, out = usage.get("input_tokens"), usage.get("output_tokens")
    if not isinstance(inp, int) or not isinstance(out, int):
        return None
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens") or 0
    written = details.get("cache_write_tokens") or 0  # входят в input_tokens, но дороже обычного входа
    std = ((inp - cached - written) * price[0] + cached * price[1] + written * price[3] + out * price[2]) / 1e6
    return std, std / 2


def meta_line(resp, model, tier_asked, cleanup_failed):
    resp = resp or {}
    u = resp.get("usage") or {}
    cached = (u.get("input_tokens_details") or {}).get("cached_tokens", "?")
    tool_calls = sum(1 for i in resp.get("output", []) if i.get("type") == "code_interpreter_call")
    lines = [
        "", "---",
        f"_Модель {resp.get('model') or model}; режим: запрошен {tier_asked}, "
        f"подтверждён API: {resp.get('service_tier') or 'неизвестно'}; ответ {resp.get('id') or '?'}; "
        f"токены: вход {u.get('input_tokens', '?')} (из кэша {cached}), выход {u.get('output_tokens', '?')}; "
        f"вызовов песочницы: {tool_calls} (это не число оплаченных сессий; песочница оплачивается отдельно)._",
    ]
    cost = token_cost(resp.get("model") or model, u)
    if cost:
        lines.append(f"_Токены этого ревью по тарифу: обычный ${cost[0]:.4f}, Flex ${cost[1]:.4f} "
                     f"(запись в кэш по цене 30 мин; без песочницы; цены от 30.10.2026)._")
    if tool_calls:
        lines.append(f"_Песочница: не меньше одного контейнера, 1 ГБ — ${CONTAINER_1GB_USD:.2f} за сессию по тарифу; "
                     f"точная сумма — в Usage._")
    if cleanup_failed:
        lines.append(f"_Не удалось удалить загруженные файлы: {', '.join(cleanup_failed)}; "
                     f"OpenAI удалит их сам через {UPLOAD_TTL_S // 60} мин._")
    return "\n".join(lines)


# --- сеть ---

def http(method, url, headers, data=None, timeout=60, raw=False):
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return body if raw else (json.loads(body) if body else None)


def gh(method, path, token, payload=None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    return http(method, GITHUB_API + path, headers, data)


def gh_pages(path, token, limit):
    items, page = [], 1
    while len(items) < limit:
        sep = "&" if "?" in path else "?"
        batch = gh("GET", f"{path}{sep}per_page=100&page={page}", token)
        if not batch:
            break
        items += batch
        if len(batch) < 100:
            break
        page += 1
    return items[:limit]


def openai_headers(key, content_type="application/json"):
    return {"Authorization": f"Bearer {key}", "Content-Type": content_type}


def upload_file(key, name, content):
    """Загружает файл для песочницы со сроком жизни; возвращает file_id."""
    boundary = uuid.uuid4().hex
    safe = name.replace("/", "__")
    fields = {"purpose": "assistants", "expires_after[anchor]": "created_at",
              "expires_after[seconds]": str(UPLOAD_TTL_S)}
    body = b"".join(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        for k, v in fields.items()
    ) + (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{safe}\"\r\n"
        f"Content-Type: text/plain\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    resp = http("POST", f"{OPENAI_API}/files",
                openai_headers(key, f"multipart/form-data; boundary={boundary}"), body)
    print(f"загружен {name}: {resp['id']}, expires_at={resp.get('expires_at')}")
    return resp["id"]


def delete_files(key, file_ids):
    """Удаляет загрузки с повтором; возвращает id, которые удалить не удалось."""
    failed = []
    for fid in file_ids:
        for wait in (0, 2, 5):
            time.sleep(wait)
            try:
                http("DELETE", f"{OPENAI_API}/files/{fid}", openai_headers(key), timeout=30)
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    break
                print(f"удаление {fid}: HTTP {e.code}")
            except (urllib.error.URLError, TimeoutError) as e:
                print(f"удаление {fid}: {e}")
        else:
            failed.append(fid)
    return failed


def upload_changed(key, token, repo, sha, tech_files):
    ids, names = [], []
    for f in tech_files:
        name = f["filename"]
        if len(ids) >= MAX_UPLOAD_FILES:
            break
        if f["status"] == "removed":
            continue
        try:
            meta = gh("GET", f"/repos/{repo}/contents/{urllib.parse.quote(name)}?ref={sha}", token)
            if meta.get("size", 0) > MAX_UPLOAD_BYTES or meta.get("encoding") != "base64":
                continue
            ids.append(upload_file(key, name, base64.b64decode(meta["content"])))
            names.append(name)
        except Exception as e:
            print(f"файл {name} не загружен: {e}")
    return ids, names


def call_openai(key, payload, tier, deadline):
    """Flex с повтором; после трёх отказов «занято» — один запрос по обычной цене.
    Не выходит за общий бюджет времени, оставляя запас на уборку."""
    plan = [(tier, 0)]
    if tier == "flex":
        plan += [("flex", 30), ("flex", 90), ("default", 0)]
    last = None
    for t, wait in plan:
        if deadline - time.monotonic() - wait < CLEANUP_RESERVE_S + 60:
            last = last or "исчерпан бюджет времени"
            break
        time.sleep(wait)
        timeout = min(900, deadline - time.monotonic() - CLEANUP_RESERVE_S)
        try:
            body = dict(payload, service_tier=t)
            return http("POST", f"{OPENAI_API}/responses", openai_headers(key),
                        json.dumps(body).encode(), timeout=timeout)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read()[:300]!r}"
            print(f"OpenAI ({t}) {last}")
            if e.code not in (408, 429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError) as e:
            last = str(e)
            print(f"OpenAI ({t}) {last}")
    print(f"OpenAI не ответил: {last}")
    return None


def main():
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        print("OPENAI_API_KEY не задан: GPT-ревью выключено.")
        return 0
    deadline = time.monotonic() + BUDGET_S
    token = os.environ["GITHUB_TOKEN"]
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    model = os.environ.get("GPT_REVIEW_MODEL") or "gpt-6.1-sol"
    tier = os.environ.get("GPT_REVIEW_TIER") or "flex"
    effort = os.environ.get("GPT_REVIEW_EFFORT", "").strip()

    pr = gh("GET", f"/repos/{repo}/pulls/{number}", token)
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    files = gh_pages(f"/repos/{repo}/pulls/{number}/files", token, MAX_FILES)
    groups = split_files(files, load_patterns("content-paths.txt"), load_patterns("tech-paths.txt"))
    gaps = []
    if len(files) != pr.get("changed_files"):
        gaps.append(f"получено {len(files)} файлов из {pr.get('changed_files')}")

    def post(body):
        gh("POST", f"/repos/{repo}/issues/{number}/comments", token, {"body": body})

    if not groups["tech"]:
        verdict, reasons = decide(EMPTY_REVIEW, False, gaps, groups)
        post(render(head, verdict, reasons + ["Технических файлов нет, OpenAI не вызывался."], None, groups, ""))
        return 0

    comments = gh_pages(f"/repos/{repo}/issues/{number}/comments", token, 300)
    with open(os.path.join(HERE, "rules-ru.md"), encoding="utf-8") as f:
        rules = f.read()

    prev_full = last_bot_comment(comments)
    prev = prev_full[:MAX_PREV_REVIEW_CHARS]
    delta, delta_note = review_delta(
        prev_anchor(prev_full), head, base,
        lambda a, b: gh("GET", f"/repos/{repo}/compare/{a}...{b}", token),
        [f["filename"] for f in groups["tech"]])

    file_ids, uploaded = upload_changed(key, token, repo, head, groups["tech"])
    resp, cleanup_failed = None, []
    try:
        diff, diff_gaps = build_diff(groups["tech"], set(uploaded))
        gaps += diff_gaps
        payload = {
            "model": model,
            "instructions": rules,
            "input": build_input(pr, groups, diff, uploaded, prev, delta, delta_note),
            "tools": [{"type": "code_interpreter", "container": {"type": "auto", "file_ids": file_ids}}],
            "text": {"format": {"type": "json_schema", "name": "tech_review", "schema": SCHEMA, "strict": True}},
            "store": False,
        }
        if effort:
            payload["reasoning"] = {"effort": effort}
        resp = call_openai(key, payload, tier, deadline)
    finally:
        cleanup_failed = delete_files(key, file_ids)

    now = gh("GET", f"/repos/{repo}/pulls/{number}", token)
    stale = now["head"]["sha"] != head or now["base"]["sha"] != base
    review = parse_review(resp) if resp else None
    verdict, reasons = decide(review, stale, gaps, groups)
    meta = meta_line(resp, model, tier, cleanup_failed)
    if is_complete(review, stale, gaps):
        meta += "\n" + complete_marker(head, base)
    post(render(head, verdict, reasons, review, groups, meta))
    print(verdict, json.dumps((resp or {}).get("usage"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
