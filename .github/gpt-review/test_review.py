"""Тесты GPT-ревью без сети: python -m pytest .github/gpt-review"""

import base64
import io
import json
import os
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(__file__))
import review  # noqa: E402

CONTENT = review.load_patterns("content-paths.txt")
TECH = review.load_patterns("tech-paths.txt")
SECRET = "МАРКЕР-СОДЕРЖАНИЯ"


def f(name, status="modified", patch="@@ -1 +1 @@\n-a\n+b", previous=None):
    d = {"filename": name, "status": status, "patch": patch, "additions": 1, "deletions": 1}
    if previous:
        d["previous_filename"] = previous
    return d


def kind(name, previous=None):
    return review.classify(f(name, previous=previous), CONTENT, TECH)


def test_classification():
    for name in [
        "packages/metabolic_health/manifest.json",
        "server/prompts/medical.md",
        "server/system_prompt.md",
        "docs/knowledge/oozree_metabolic_cards.txt",
        "docs/universal-core/runs/acceptance-2026-10-25/prompts/system-prompts.json",
        "docs/answer-traces/examples.json",
        "n8n/workflow.json",
        "web/legal/ru/privacy-policy.md",
        "server/utils/consent_journal.py",
        "server/tests/fixtures/case.json",
        ".github/gpt-review/rules-ru.md",
        ".github/gpt-review/tech-paths.txt",
    ]:
        assert kind(name) == "content", name
    for name in ["server/core/answer_check.py", "server/main.py", "app/lib/main.dart",
                 "web/src/App.tsx", ".github/gpt-review/review.py", ".github/workflows/gpt-review.yml"]:
        assert kind(name) == "tech", name
    for name in ["server/notes.md", "README.md", "app/assets/x.png"]:
        assert kind(name) == "other", name


def test_rename_counts_old_name():
    assert kind("server/data.py", previous="server/prompts/medical.md") == "content"
    assert kind("server/core/b.py", previous="server/core/a.py") == "tech"
    assert kind("server/core/b.py", previous="notes/a.py") == "other"


def test_diff_gaps():
    files = [f("a.py", patch="x" * 50), f("b.py", patch="y" * 500), f("c.py", patch=None),
             f("d.py", patch=None), f("e.py", status="removed", patch=None)]
    d, gaps = review.build_diff(files, {"d.py"}, limit=400)
    assert "### a.py" in d and "### b.py" not in d
    assert gaps == ["b.py: diff не поместился в лимит", "c.py: нет diff и полного файла",
                    "e.py: нет diff и полного файла"]


EMPTY = review.EMPTY_REVIEW
G_TECH = {"tech": [f("server/a.py")], "content": [], "other": []}
BLK = {"file": "server/a.py", "location": "save()", "trigger": "два файла с одним именем",
       "actual": "второй перезаписывает первый", "expected": "оба сохранены", "impact": "потеря анализа",
       "fix": "ключ по id", "evidence": "save([a, a]) -> 1 запись", "evidence_kind": "executed"}


def cq(category="consent", since="new", change="кнопка теперь подтверждает и файлы", question="Это то же согласие?"):
    return {"file": "app/lib/x.dart", "location": "строка 10", "category": category,
            "change": change, "question": question, "since_previous": since}


def test_decide_order():
    blk = dict(EMPTY, blockers=[BLK])
    g_all = {"tech": [f("server/a.py")], "content": [f("packages/x")], "other": [f("README.md")]}
    g_content = {"tech": [f("server/a.py")], "content": [f("packages/x")], "other": []}
    assert review.decide(EMPTY, True, [], G_TECH)[0] == review.V_STALE
    assert review.decide(None, False, [], G_TECH)[0] == review.V_UNCHECKED
    assert review.decide(blk, False, ["gap"], g_all)[0] == review.V_BLOCK
    assert review.decide(EMPTY, False, ["gap"], g_all)[0] == review.V_UNCHECKED
    assert review.decide(EMPTY, False, [], g_content)[0] == review.V_CONSULTANT
    assert review.decide(EMPTY, False, [], G_TECH)[0] == review.V_APPROVE


def test_user_facing_text_alone_needs_no_consultant():
    # опечатка / переименование кнопки / равноценный перевод / строка в тесте
    r = dict(EMPTY, user_facing_text=["app/lib/x.dart:3 «Отправит» → «Отправить»"],
             notes=["можно короче"])
    v, reasons = review.decide(r, False, [], G_TECH)
    assert v == review.V_APPROVE and reasons == []


def test_consent_meaning_needs_concrete_question():
    v, reasons = review.decide(dict(EMPTY, consultant_required=[cq()]), False, [], G_TECH)
    assert v == review.V_CONSULTANT and "по существу: 1" in reasons[0]
    body = review.render("abc", v, reasons, dict(EMPTY, consultant_required=[cq()]), G_TECH, "")
    assert "смысл согласия" in body and "Вопрос: Это то же согласие?" in body


def test_consultant_item_without_question_is_invalid():
    assert review.parse_review(msg(json.dumps(dict(EMPTY, consultant_required=[cq(question=" ")])))) is None
    assert review.parse_review(msg(json.dumps(dict(EMPTY, consultant_required=[cq(category="style")])))) is None


def test_repeated_consultant_question_is_labelled():
    v, reasons = review.decide(dict(EMPTY, consultant_required=[cq(since="repeated")]), False, [], G_TECH)
    assert v == review.V_CONSULTANT and "уже согласовал" in reasons[0]


def test_suspicion_is_not_blocker():
    r = dict(EMPTY, suspicions=[{"file": "server/a.py", "concern": "возможна гонка", "to_verify": "два запроса"}])
    v, reasons = review.decide(r, False, [], G_TECH)
    assert v == review.V_APPROVE and "подозрений: 1" in reasons[0]


def test_blocker_without_evidence_is_demoted_and_not_approved():
    raw = dict(EMPTY, blockers=[dict(BLK, evidence="", evidence_kind="code_path")])
    r = review.parse_review(msg(json.dumps(raw)))
    assert r["blockers"] == [] and r["suspicions"][0]["_demoted"]
    assert review.decide(r, False, [], G_TECH)[0] == review.V_UNCHECKED


def test_secret_blocker_needs_no_execution():
    raw = dict(EMPTY, blockers=[dict(BLK, evidence="", evidence_kind="obvious_secret")])
    r = review.parse_review(msg(json.dumps(raw)))
    assert len(r["blockers"]) == 1 and review.decide(r, False, [], G_TECH)[0] == review.V_BLOCK
    body = review.render("abc", review.V_BLOCK, [], r, G_TECH, "")
    assert "Последствия: потеря анализа" in body and "очевидная утечка секрета" in body


def test_proven_data_loss_is_blocker():
    r = review.parse_review(msg(json.dumps(dict(EMPTY, blockers=[BLK]))))
    assert review.decide(r, False, [], G_TECH)[0] == review.V_BLOCK
    body = review.render("abc", review.V_BLOCK, [], r, G_TECH, "")
    assert "исполнение исходной функции" in body and "save([a, a])" in body


def test_insufficient_context_is_unchecked():
    v, _ = review.decide(dict(EMPTY, insufficient_context=["логика в непереданном файле"]), False, [], G_TECH)
    assert v == review.V_UNCHECKED


def test_hidden_files_never_approved():
    # содержание: маршрут к консультанту; неизвестный файл: не проверено, а не «медицинский»
    v, reasons = review.decide(EMPTY, False, [], {"tech": [f("server/a.py")], "content": [], "other": [f("README.md")]})
    assert v == review.V_UNCHECKED and "не проверены" in reasons[0]
    v, reasons = review.decide(EMPTY, False, [], {"tech": [], "content": [f("packages/x")], "other": [f("README.md")]})
    assert v == review.V_UNCHECKED and any("смотрит консультант" in x for x in reasons)
    body = review.render("abc", v, reasons, None, {"tech": [], "content": [f("packages/x")], "other": [f("README.md")]}, "")
    assert "Файлы содержания, не отправлялись" in body and "Файлы вне списка технических" in body


A, B, BASE = "a" * 40, "b" * 40, "c" * 40


def test_previous_head_and_delta():
    prev = "**GPT-ревью HEAD `" + A + "`**\n" + review.complete_marker(A, BASE)
    assert review.previous_head(prev) == (A, BASE)
    assert review.previous_head("**GPT-ревью HEAD `" + A + "`**") is None  # нет метки полноты
    assert review.previous_head("") is None
    ok = lambda a, b: {"status": "ahead", "files": [{"filename": "server/a.py"}, {"filename": "packages/x"}]}
    assert review.review_delta((A, BASE), B, BASE, ok, ["server/a.py", "server/b.py"]) == (["server/a.py"], "")
    assert review.review_delta((A, BASE), A, BASE, ok, ["server/a.py"])[0] == []
    diverged = lambda a, b: {"status": "diverged", "files": []}
    assert review.review_delta((A, BASE), B, BASE, diverged, ["server/a.py"])[0] is None

    def boom(a, b):
        raise RuntimeError("404")
    d, note = review.review_delta((A, BASE), B, BASE, boom, ["server/a.py"])
    assert d is None and "не удалось" in note
    assert review.review_delta(None, B, BASE, ok, [])[0] is None


def test_delta_unknown_when_compare_may_be_truncated():
    full = lambda a, b: {"status": "ahead", "files": [{"filename": f"docs/{i}.md"} for i in range(300)]}
    d, note = review.review_delta((A, BASE), B, BASE, full, ["server/a.py"])
    assert d is None and "обрезан" in note


def test_truncated_previous_review_means_full_check():
    marker = review.complete_marker(A, BASE)
    assert review.prev_anchor("ревью\n" + marker) == (A, BASE)
    long = "Блокер 1 " + "x" * 6500 + " Блокер 2 server/b.py\n" + marker
    assert review.prev_anchor(long) is None  # второй блокер не попал бы в лимит


def test_delta_unknown_when_base_changed():
    ok = lambda a, b: {"status": "ahead", "files": []}
    d, note = review.review_delta((A, BASE), A, "d" * 40, ok, ["server/a.py"])
    assert d is None and "База" in note


def test_only_complete_review_sets_marker(monkeypatch):
    blk = review.parse_review(msg(json.dumps(dict(EMPTY, blockers=[dict(BLK, evidence="", evidence_kind="code_path")]))))
    assert review.is_complete(EMPTY, False, [])
    assert not review.is_complete(None, False, [])
    assert not review.is_complete(EMPTY, True, [])
    assert not review.is_complete(EMPTY, False, ["gap"])
    assert not review.is_complete(dict(EMPTY, insufficient_context=["x"]), False, [])
    assert not review.is_complete(blk, False, [])
    # незасчитанный ответ модели: метки нет → следующий запуск проверит всё
    body = run(monkeypatch, Fake([f("server/a.py")], reply=msg("не JSON")))
    assert "gpt-review-complete" not in body and review.previous_head(body) is None


def test_complete_run_sets_marker(monkeypatch):
    body = run(monkeypatch, Fake([f("server/a.py")]))
    assert review.previous_head(body) == ("abc", "base1")


def test_reinput_lists_delta_only():
    pr = {"number": 7, "head": {"sha": "b"}, "base": {"ref": "main"}}
    text = review.build_input(pr, G_TECH, "diff", [], "прошлое", ["server/a.py"], "")
    assert "изменённые после прошлого ревью" in text and "- server/a.py" in text
    assert "остальное заново не проверяй" in text


def msg(text, status="completed"):
    return {"status": status, "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def test_parse_review_rejects_free_text_and_incomplete():
    assert review.parse_review(msg("Вердикт: Одобряю")) is None
    assert review.parse_review(msg("Вердикт: **одобряю**")) is None
    assert review.parse_review(msg(json.dumps(EMPTY), status="incomplete")) is None
    assert review.parse_review(msg(json.dumps(dict(EMPTY, verdict="одобряю")))) is None
    assert review.parse_review(msg(json.dumps(dict(EMPTY, blockers=[{"file": "a"}])))) is None
    assert review.parse_review(msg(json.dumps(dict(EMPTY, blockers=[dict(BLK, evidence_kind="guess")])))) is None
    assert review.parse_review(msg(json.dumps(dict(EMPTY, suspicions=["строка"])))) is None
    assert review.parse_review(msg(json.dumps(dict(EMPTY, notes=[1])))) is None
    assert review.parse_review(msg(json.dumps(EMPTY))) == EMPTY


def test_meta_tier_unknown_when_api_silent():
    m = review.meta_line({"id": "resp_1", "usage": {}}, "gpt-x", "flex", [])
    assert "запрошен flex" in m and "подтверждён API: неизвестно" in m and "resp_1" in m
    m = review.meta_line({"service_tier": "flex"}, "gpt-x", "flex", ["file-1"])
    assert "подтверждён API: flex" in m and "file-1" in m


def test_no_key_does_nothing(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(review, "http", lambda *a, **k: (_ for _ in ()).throw(AssertionError("сеть")))
    assert review.main() == 0


class Fake:
    """Подменяет review.http: GitHub и OpenAI. Тела файлов содержат имя файла и, для содержания, маркер."""

    def __init__(self, files, changed=None, errors=(), reply=None, head_after="abc", delete_fail=False):
        self.files = files
        self.changed = len(files) if changed is None else changed
        self.errors = list(errors)
        self.reply = reply if reply is not None else msg(json.dumps(EMPTY))
        self.head_after = head_after
        self.delete_fail = delete_fail
        self.pr_calls = 0
        self.posted, self.tiers, self.uploads, self.deleted, self.fetched, self.payloads = [], [], [], [], [], []

    def pr(self):
        self.pr_calls += 1
        head = "abc" if self.pr_calls == 1 else self.head_after
        return {"number": 7, "title": f"title {SECRET}", "body": f"body {SECRET}", "changed_files": self.changed,
                "head": {"sha": head}, "base": {"sha": "base1", "ref": "main"}}

    def __call__(self, method, url, headers, data=None, timeout=60, raw=False):
        if url.startswith(review.GITHUB_API):
            path = url[len(review.GITHUB_API):]
            if method == "POST":
                self.posted.append(json.loads(data)["body"])
                return {}
            if path == "/repos/o/r/pulls/7":
                return self.pr()
            if path.startswith("/repos/o/r/pulls/7/files"):
                page = int(path.rsplit("page=", 1)[1])
                return self.files[(page - 1) * 100: page * 100]
            if path.startswith("/repos/o/r/issues/7/comments"):
                return [{"id": 1, "user": {"login": "x", "type": "User"}, "body": f"отчёт {SECRET}"},
                        {"id": 2, "user": {"login": "github-actions[bot]", "type": "Bot"},
                         "body": review.MARKER + "прошлое ревью"}] if "page=1" in path else []
            if path.startswith("/repos/o/r/contents/"):
                name = path.split("/contents/", 1)[1].split("?")[0]
                self.fetched.append(name)
                text = name + (SECRET if review._match(name, CONTENT) else "")
                return {"size": len(text), "encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        if url.endswith("/files") and method == "POST":
            self.uploads.append(data)
            return {"id": f"file-{len(self.uploads)}"}
        if "/files/" in url and method == "DELETE":
            if self.delete_fail:
                raise urllib.error.HTTPError(url, 500, "err", {}, io.BytesIO(b""))
            self.deleted.append(url)
            return None
        if url.endswith("/responses"):
            body = json.loads(data)
            self.payloads.append(body)
            self.tiers.append(body["service_tier"])
            if self.errors:
                raise urllib.error.HTTPError(url, self.errors.pop(0), "busy", {}, io.BytesIO(b"busy"))
            return dict(self.reply, model=body["model"], service_tier=body["service_tier"], id="resp_1",
                        usage={"input_tokens": 10, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 2}})
        raise AssertionError(f"неожиданный запрос {method} {url}")


def run(monkeypatch, fake):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("PR_NUMBER", "7")
    monkeypatch.setattr(review.time, "sleep", lambda s: None)
    monkeypatch.setattr(review, "http", fake)
    assert review.main() == 0
    assert len(fake.posted) == 1
    return fake.posted[0]


MIXED = [f("server/a.py"), f("packages/x.json", patch=f"+{SECRET}"),
         f("server/data.py", status="renamed", patch=f"+{SECRET}", previous="server/prompts/medical.md"),
         f("docs/universal-core/runs/r/prompts/system-prompts.json", patch=f"+{SECRET}"),
         f("README.md", patch=f"+{SECRET}")]


def test_nothing_but_tech_leaves(monkeypatch):
    fake = Fake(MIXED)
    body = run(monkeypatch, fake)
    sent = json.dumps(fake.payloads, ensure_ascii=False) + b"".join(fake.uploads).decode()
    assert SECRET not in sent  # ни описание, ни комментарии, ни содержание
    assert fake.fetched == ["server/a.py"]
    assert "server/a.py" in fake.payloads[0]["input"] and "прошлое ревью" in fake.payloads[0]["input"]
    assert b"expires_after[seconds]" in fake.uploads[0]
    assert fake.payloads[0]["store"] is False
    assert fake.payloads[0]["text"]["format"]["type"] == "json_schema"
    # README.md вне списка → «не проверено», но маршрут к консультанту для содержания сохранён
    assert review.V_UNCHECKED in body and "смотрит консультант" in body
    assert "`server/data.py`" in body and review.PILOT in body


def test_rereview_sends_delta_since_previous_head(monkeypatch):
    fake = Fake([f("server/a.py"), f("server/b.py")])
    fake_prev = review.MARKER + "\n**GPT-ревью HEAD `" + "1" * 40 + "`**\n" + review.complete_marker("1" * 40, "base1")
    orig = fake.__call__

    def call(method, url, headers, data=None, timeout=60, raw=False):
        if "/issues/7/comments" in url and method == "GET":
            return [{"id": 2, "user": {"type": "Bot"}, "body": fake_prev}] if "page=1" in url else []
        if "/compare/" in url:
            assert "1" * 40 + "...abc" in url
            return {"status": "ahead", "files": [{"filename": "server/b.py"}]}
        return orig(method, url, headers, data, timeout, raw)
    call.posted = fake.posted
    body = run(monkeypatch, call)
    assert review.V_APPROVE in body
    inp = fake.payloads[0]["input"]
    assert "- server/b.py\nПроверь прежние" in inp


def test_model_cannot_approve_in_words(monkeypatch):
    body = run(monkeypatch, Fake([f("server/a.py")], reply=msg("Вердикт: Одобряю")))
    assert review.V_UNCHECKED in body and review.V_APPROVE not in body


def test_clean_tech_pr_approves_with_pilot_note(monkeypatch):
    body = run(monkeypatch, Fake([f("server/a.py")]))
    assert review.V_APPROVE in body and review.PILOT in body and "`abc`" in body


def test_truncated_file_list_is_unchecked(monkeypatch):
    fake = Fake([f(f"server/m{i}.py") for i in range(300)], changed=301)
    body = run(monkeypatch, fake)
    assert review.V_UNCHECKED in body and "получено 300 файлов из 301" in body


def test_more_than_300_files_are_all_read(monkeypatch):
    files = [f(f"server/m{i}.py") for i in range(300)] + [f("packages/late.json")]
    body = run(monkeypatch, Fake(files))
    assert review.V_CONSULTANT in body


def test_stale_head(monkeypatch):
    body = run(monkeypatch, Fake([f("server/a.py")], head_after="def"))
    assert review.V_STALE in body


def test_content_only_pr_skips_openai(monkeypatch):
    fake = Fake([f("packages/x.json")])
    body = run(monkeypatch, fake)
    assert fake.tiers == [] and fake.uploads == []
    assert review.V_CONSULTANT in body


def test_flex_fallback_and_cleanup(monkeypatch):
    fake = Fake([f("server/a.py")], errors=[429, 429, 503])
    body = run(monkeypatch, fake)
    assert fake.tiers == ["flex", "flex", "flex", "default"]
    assert len(fake.uploads) == 1 and len(fake.deleted) == 1
    assert "запрошен flex, подтверждён API: default" in body


def test_cleanup_failure_is_reported(monkeypatch):
    body = run(monkeypatch, Fake([f("server/a.py")], delete_fail=True))
    assert "Не удалось удалить загруженные файлы: file-1" in body


def test_openai_failure_is_unchecked_and_cleans_up(monkeypatch):
    fake = Fake([f("server/a.py")], errors=[400])
    body = run(monkeypatch, fake)
    assert fake.tiers == ["flex"] and len(fake.deleted) == 1
    assert review.V_UNCHECKED in body


def test_time_budget_stops_retries(monkeypatch):
    monkeypatch.setattr(review, "BUDGET_S", 200)
    fake = Fake([f("server/a.py")], errors=[429, 429, 429, 429])
    body = run(monkeypatch, fake)
    assert fake.tiers == ["flex"]  # пауза 30 с уже не помещается с запасом на уборку
    assert review.V_UNCHECKED in body and len(fake.deleted) == 1


def test_token_cost():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000, "input_tokens_details": {"cached_tokens": 200_000}}
    std, flex = review.token_cost("gpt-6.1-sol", usage)
    assert round(std, 4) == round(0.8 * 2 + 0.2 * 0.1 + 0.1 * 10, 4) and flex == std / 2
    assert review.token_cost("gpt-6.1-sol-2026-10-01", usage) == (std, flex)
    assert review.token_cost("unknown", usage) is None
    m = review.meta_line({"model": "gpt-6.1-sol", "usage": usage, "service_tier": "flex"}, "gpt-6.1-sol", "flex", [])
    assert "обычный $2.6200, Flex $1.3100" in m


def test_removed_file_without_patch_is_not_approved(monkeypatch):
    fake = Fake([f("server/auth.py", status="removed", patch=None)])
    body = run(monkeypatch, fake)
    assert fake.uploads == []
    assert review.V_UNCHECKED in body and review.V_APPROVE not in body
    assert "server/auth.py: нет diff и полного файла" in body


def test_token_cost_counts_cache_writes():
    # пробный запуск #301: 9813 вход (4175 записаны в кэш), 924 выход
    usage = {"input_tokens": 9813, "output_tokens": 924,
             "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 4175}}
    std, flex = review.token_cost("gpt-6.1-sol", usage)
    assert round(std, 6) == round((5638 * 2 + 4175 * 2.5 + 924 * 10) / 1e6, 6) and flex == std / 2
    m = review.meta_line({"model": "gpt-6.1-sol", "usage": usage, "service_tier": "flex",
                          "output": [{"type": "code_interpreter_call"}]}, "gpt-6.1-sol", "flex", [])
    assert "обычный $0.0310, Flex $0.0155" in m and "$0.03 за сессию" in m


def test_medical_threshold_goes_to_consultant_without_bot_threshold():
    item = cq(category="medical", change="порог HbA1c в answer_check 6.5 → 7.0",
              question="Согласован ли новый порог 7.0?")
    v, reasons = review.decide(dict(EMPTY, consultant_required=[item]), False, [], G_TECH)
    assert v == review.V_CONSULTANT
    assert "медицинский смысл" in review.render("abc", v, reasons, dict(EMPTY, consultant_required=[item]), G_TECH, "")


def test_rules_state_boundaries():
    rules = open(os.path.join(os.path.dirname(__file__), "rules-ru.md"), encoding="utf-8").read()
    for phrase in ["Границы сайта прихода", "access_key", "Не повышай подозрение до блокера",
                   "Исправленное не переоткрывай", "не прячь её под «это содержание»",
                   "Консультант **не нужен** только потому, что строку видит пользователь"]:
        assert phrase in rules, phrase
    for cat in review.CONSULTANT_CATEGORIES:
        assert f"`{cat}`" in rules, cat
    for kind in review.EVIDENCE_KINDS:
        assert f"`{kind}`" in rules, kind
