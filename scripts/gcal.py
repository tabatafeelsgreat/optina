"""(Пробная правка для проверки GPT-ревью, PR не сливать.)

Copy church services from the parish Google Calendar to _data/calendar.json.

The calendar is read from its private iCal address (GitHub secret GCAL_ICS_URL).
Only church services and feasts go to the site: events whose title is written in both
languages, Russian and English, separated by " | " or " / ", for example
"Акафист | Akathist". Every other event (single-language titles, private events,
cancelled events) stays in the calendar and never reaches the site.
"""
import datetime as dt, json, os, re, sys, urllib.request
from zoneinfo import ZoneInfo

import icalendar, recurring_ical_events

OUT = "_data/calendar.json"
DAYS = 120
TZ = ZoneInfo("America/New_York")
CYR = re.compile(r"[А-Яа-яЁё]")
LAT = re.compile(r"[A-Za-z]")
# Great feasts and parish feasts get the highlighted ("big") style on the site.
BIG = re.compile(r"Рождество Христово|Рождество Господа|Богоявлени|Крещение Господне|Сретение|Благовещени|"
                 r"Вход Господень|Вербное|Пасха|Воскресение Христово|Вознесение Господне|Троиц|Пятидесятниц|"
                 r"Преображени|Успение|Рождество .*Богородицы|Воздвижени|Введение во храм|Покров|"
                 r"Оптинск", re.I)


def clean(s):
    s = re.sub(r"[•\t]+", " ", s)
    return re.sub(r"\s+", " ", s).strip(" .")


def tidy_ru(s):
    """Russian typography: "..." -> «...», first letter capitalised, one spelling of the Kursk-Root icon."""
    s = re.sub(r'["“„]([^"“”„]+)["”“]', r"«\1»", s)
    s = re.sub(r"Курск(?:ая|ой|ую)[ -](?=Коренн)", "Курско-", s)
    return s[:1].upper() + s[1:]


def split_title(title):
    """'Акафист | Akathist' -> ('Акафист', 'Akathist'); None if the title is not bilingual."""
    for sep in (" | ", " / "):
        if sep in title:
            ru, en = title.split(sep, 1)
            ru, en = clean(ru), clean(en)
            if CYR.search(ru) and LAT.search(en) and not CYR.search(en):
                return tidy_ru(ru), en
    return None


def en_time(t):
    h, m = t.hour, t.minute
    return f"{h % 12 or 12}:{m:02d} {'pm' if h >= 12 else 'am'}"


def collect(cal, today):
    days = {}
    for ev in recurring_ical_events.of(cal).between(today, today + dt.timedelta(days=DAYS)):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if str(ev.get("CLASS", "PUBLIC")).upper() in ("PRIVATE", "CONFIDENTIAL"):
            continue
        names = split_title(str(ev.get("SUMMARY", "")))
        if not names:
            continue
        ru, en = names
        start = ev["DTSTART"].dt
        if isinstance(start, dt.datetime):
            if start.tzinfo:
                start = start.astimezone(TZ)
            key = start.date().isoformat()
            day = days.setdefault(key, {"date": key, "feasts": [], "services": []})
            item = {"time": f"{start.hour}:{start.minute:02d}", "time_en": en_time(start), "ru": ru, "en": en}
            if item not in day["services"]:
                day["services"].append(item)
        else:
            key = start.isoformat()
            day = days.setdefault(key, {"date": key, "feasts": [], "services": []})
            item = {"ru": ru, "en": en, "big": bool(BIG.search(ru))}
            if item not in day["feasts"]:
                day["feasts"].append(item)
    out = []
    for key in sorted(days):
        d = days[key]
        d["services"].sort(key=lambda s: s["time"].zfill(5))
        out.append(d)
    return out


def main():
    url = os.environ.get("GCAL_ICS_URL", "").strip()
    src = sys.argv[1] if len(sys.argv) > 1 else None
    if src:
        raw = open(src, "rb").read()
    elif url:
        req = urllib.request.Request(url, headers={"User-Agent": "parish website updater"})
        raw = urllib.request.urlopen(req, timeout=60).read()
    else:
        print("GCAL_ICS_URL is not set, calendar left as is")
        return
    cal = icalendar.Calendar.from_ical(raw)
    today = dt.datetime.now(TZ).date()
    days = collect(cal, today)
    if not days:
        # Never wipe the site schedule because of an empty or broken download.
        print("no services found, calendar left as is")
        return
    data = {"source": "Google Calendar", "days": days}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"{len(days)} days written to {OUT}")


if __name__ == "__main__":
    main()
