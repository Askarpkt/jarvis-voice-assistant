"""Дела и напоминания Джарвиса (только стандартная библиотека — работает и в боте, и в «мозге»).

Хранилище: jarvis_tasks.json рядом. Задача:
  {"id": 7, "text": "позвонить в банк", "due": 1796000000 | null, "prio": 1|2|3,
   "repeat": null|"day"|"weekdays"|"week", "done": false, "created": ..., "reminded": 0, "pings": 0}

Как записывать (обычными словами):
  «завтра в 15:00 позвонить в банк !»      — время + важно
  «через 2 часа выпить таблетку»
  «в пятницу сдать отчёт срочно»
  «каждый день в 9 зарядка», «по будням в 8:30 созвон», «каждый понедельник в 10 планёрка»
  «купить молоко потом»                     — без времени, низкий приоритет
Важность: ! / важно / срочно → 🔴 1;  обычная → 🟡 2;  потом / не срочно / когда-нибудь → ⚪ 3.

Проверка разбора:  python jarvis_tasks.py "завтра в 15 позвонить в банк !"
"""
import datetime as dt, json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "jarvis_tasks.json")
LOCK = FILE + ".lock"
PRIO_ICON = {1: "🔴", 2: "🟡", 3: "⚪"}
DEFAULT_HOUR = 9          # дата без времени → в 9:00

WEEKDAYS = [("понедельник",), ("вторник",), ("сред", "среду"), ("четверг",), ("пятниц",), ("суббот",), ("воскресень",)]
WD_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MONTHS = ["январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр"]
NUMW = {"один": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
        "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12, "пятнадцать": 15,
        "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50}


# ---------------- хранилище (с замком: пишут и бот, и голосовой «мозг») ----------------
class _Lock:
    def __enter__(self):
        import msvcrt
        self.f = open(LOCK, "a+")
        for _ in range(100):
            try:
                self.f.seek(0); msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1); return self
            except OSError:
                time.sleep(0.05)
        return self

    def __exit__(self, *a):
        import msvcrt
        try:
            self.f.seek(0); msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.f.close()


def _load():
    try:
        with open(FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"next_id": 1, "tasks": []}


def _save(db):
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FILE)


def load():
    with _Lock():
        return _load()


def update(fn):
    """fn(db) меняет базу и что-то возвращает; всё — под замком."""
    with _Lock():
        db = _load()
        res = fn(db)
        _save(db)
        return res


# ---------------- разбор фразы ----------------
def _num(s):
    s = s.strip()
    return int(s) if s.isdigit() else NUMW.get(s)


def _next_weekday(now, wd):
    days = (wd - now.weekday()) % 7
    return (now + dt.timedelta(days=days)).date(), days


def parse(phrase, now=None):
    """→ dict(text, due, prio, repeat). due — секунды (epoch) или None."""
    now = now or dt.datetime.now()
    t = " " + phrase.strip() + " "
    low = t.lower().replace("ё", "е")
    cut = []                                     # куски, которые относятся ко времени — выкинем из текста

    def take(m):
        cut.append(m.span()); return m

    # приоритет
    prio = 2
    m = re.search(r"\s(не срочно|не важно|когда[- ]нибудь|потом|низкий приоритет|приоритет низкий)(?=[\s.,!]|$)", low)
    if m:
        prio = 3; take(m)
    m = re.search(r"[\s,]+(?:это\s+)?(очень важно|срочно|важно|важное|важная|высокий приоритет|приоритет высокий)(?=[\s.,!]|$)", low)
    if m:
        prio = 1; take(m)
    m = re.search(r"\s(средний приоритет|приоритет средний)(?=[\s.,!]|$)", low)
    if m:
        prio = 2; take(m)
    if "!" in low:
        prio = 1

    # повтор
    repeat, rep_wd = None, None
    m = re.search(r"\s(каждый день|ежедневно|каждое утро|каждый вечер)(?=\s)", low)
    if m:
        repeat = "day"; take(m)
    m = re.search(r"\s(по будням|в будни|каждый будний день)(?=\s)", low)
    if m:
        repeat = "weekdays"; take(m)
    m = re.search(r"\s(кажд(ый|ую|ое)|по)\s+(понедельник|вторник|сред[уа]|средам|четверг|пятниц[уа]|субботу?|воскресень[ея])\w*", low)
    if m:
        repeat = "week"; take(m)
        rep_wd = next(i for i, ws in enumerate(WEEKDAYS) if any(m.group(3).startswith(w) for w in ws))
    m = re.search(r"\s(каждую неделю|еженедельно)(?=\s)", low)
    if m:
        repeat = "week"; take(m)

    date, has_time, hh, mm = None, False, None, 0

    # через N минут/часов/дней
    m = re.search(r"\sчерез\s+(полчаса|пол часа|полтора часа|(\d+|\w+)?\s*(минут\w*|мин|час\w*|ч|дн\w*|день|недел\w*))(?=[\s.,!]|$)", low)
    if m:
        take(m)
        g = m.group(1)
        if g.startswith("пол") and "полтора" not in g:
            delta = dt.timedelta(minutes=30)
        elif "полтора" in g:
            delta = dt.timedelta(minutes=90)
        else:
            n = _num(m.group(2)) if m.group(2) else 1
            n = n or 1
            unit = m.group(3)
            delta = (dt.timedelta(minutes=n) if unit.startswith("мин") else
                     dt.timedelta(hours=n) if unit.startswith("ч") else
                     dt.timedelta(weeks=n) if unit.startswith("недел") else dt.timedelta(days=n))
        target = now + delta
        whole_days = not g.startswith("пол") and "полтора" not in g and m.group(3)[:2] in ("дн", "де", "не")
        if whole_days:
            date = target.date()
        else:
            date, has_time, hh, mm = target.date(), True, target.hour, target.minute

    # дата: сегодня / завтра / послезавтра / день недели / 15.12 / 15 декабря
    if date is None or (date and not has_time):
        m = re.search(r"\s(послезавтра|завтра|сегодня)(?=[\s.,!]|$)", low)
        if m:
            take(m); date = now.date() + dt.timedelta(days={"сегодня": 0, "завтра": 1, "послезавтра": 2}[m.group(1)])
        m = re.search(r"\s(в|во|на|до|к)?\s*(понедельник|вторник|сред[уы]|четверг|пятниц[уы]|суббот[уы]|воскресень[яе])(?=[\s.,!]|$)", low)
        if m and rep_wd is None and repeat != "week":
            take(m)
            wd = next(i for i, ws in enumerate(WEEKDAYS) if any(m.group(2).startswith(w) for w in ws))
            date, _ = _next_weekday(now, wd)
        m = re.search(r"\s(до|к)\s+(завтра|послезавтра|вечера|конца дня)(?=[\s.,!]|$)", low)
        if m:
            take(m)
            if m.group(2) in ("завтра", "послезавтра"):
                date = now.date() + dt.timedelta(days=1 if m.group(2) == "завтра" else 2)
            else:
                date = now.date(); has_time, hh, mm = True, 18, 0
        m = re.search(r"\s(?<!в )(?<!к )(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?=[\s.,!]|$)", low)
        if m:
            y = int(m.group(3)) if m.group(3) else now.year
            y = y + 2000 if y < 100 else y
            try:
                date = dt.date(y, int(m.group(2)), int(m.group(1)))
                take(m)
                if not m.group(3) and date < now.date():
                    date = date.replace(year=y + 1)
            except ValueError:
                pass
        m = re.search(r"\s(\d{1,2})\s+(" + "|".join(MONTHS) + r")\w*", low)
        if m:
            take(m)
            mon = next(i for i, w in enumerate(MONTHS) if m.group(2).startswith(w)) + 1
            try:
                date = dt.date(now.year, mon, int(m.group(1)))
                if date < now.date():
                    date = date.replace(year=now.year + 1)
            except ValueError:
                pass

    # время: в 15:30 / в 15.30 / в 15 / в 9 утра / в 7 вечера / в 15 часов / утром / вечером
    if not has_time:
        m = re.search(r"\s(?:в|к|на)\s+(\d{1,2})[:.](\d{2})(?=[\s.,!]|$)", low) or \
            re.search(r"\s(\d{1,2}):(\d{2})(?=[\s.,!]|$)", low)
        if m:
            take(m); hh, mm, has_time = int(m.group(1)), int(m.group(2)), True
        else:
            m = next((c for c in re.finditer(r"\s(?:в|к|на)\s+(\d{1,2}|\w+)\s*(час\w*)?\s*(утра|дня|вечера|ночи)?(?=[\s.,!]|$)", low)
                      if _num(c.group(1)) is not None and _num(c.group(1)) <= 24
                      and (c.group(1).isdigit() or c.group(2) or c.group(3))), None)
            if m:
                take(m); hh, has_time = _num(m.group(1)), True
                part = m.group(3) or ""
                if part in ("дня", "вечера") and hh < 12:
                    hh += 12
                elif part == "ночи" and hh == 12:
                    hh = 0
            m2 = re.search(r"\s(утром|днем|днём|вечером|ночью)(?=[\s.,!]|$)", low)
            if m2:
                take(m2)
                if not has_time:
                    hh, has_time = {"утром": 9, "днем": 13, "днём": 13, "вечером": 19, "ночью": 23}[m2.group(1)], True
                elif m2.group(1) == "вечером" and hh < 12:
                    hh += 12
        if has_time and not (0 <= hh <= 23 and 0 <= mm <= 59):
            has_time, hh, mm = False, None, 0

    due = None
    if repeat:
        h, mi = (hh, mm) if has_time else (DEFAULT_HOUR, 0)
        due = _next_occurrence(now, repeat, rep_wd, h, mi, first=True)
    elif date or has_time:
        if date is None:
            date = now.date()
        h, mi = (hh, mm) if has_time else (DEFAULT_HOUR, 0)
        when = dt.datetime.combine(date, dt.time(h, mi))
        if when <= now and has_time and not re.search(r"сегодня", low):
            when += dt.timedelta(days=1)          # «в 9» вечером → завтра в 9
        due = when.timestamp()

    # текст задачи без «служебных» слов
    keep = [True] * len(t)                       # маска: перекрывающиеся куски не портят текст
    for a, b in cut:
        for i in range(a, b):
            keep[i] = False
    text = "".join(c if k else " " for c, k in zip(t, keep))
    text = re.sub(r"!+", " ", text)
    text = re.sub(r"^\s*(джарвис[,.]?\s*)?(пожалуйста\s+)?(напомни(те)?(\s+мне)?|запиши(\s+задачу)?|добавь(\s+задачу)?|"
                  r"новая задача|задача|нужно|надо|/task|/t|/задача|\+)\s*[:,-]?\s*", "", text, flags=re.I)
    text = re.sub(r"^\s*(что|о том,? что|про)\s+", "", text, flags=re.I)
    text = re.sub(r"\s+([,.])", r"\1", re.sub(r"\s{2,}", " ", text)).strip(" ,.-:")
    text = re.sub(r"[\s,]+(до|к|в|на|это)$", "", text, flags=re.I).strip(" ,.-:")
    if text:
        text = text[0].upper() + text[1:]
    return {"text": text, "due": due, "prio": prio, "repeat": repeat, "rep_wd": rep_wd}


def _next_occurrence(now, repeat, wd, h, mi, first=False):
    d = now.date()
    for i in range(0, 15):
        day = d + dt.timedelta(days=i)
        when = dt.datetime.combine(day, dt.time(h, mi))
        if when <= now:
            continue
        if repeat == "weekdays" and day.weekday() >= 5:
            continue
        if repeat == "week" and wd is not None and day.weekday() != wd:
            continue
        if repeat == "week" and wd is None and not first and i < 7:
            continue
        return when.timestamp()
    return (now + dt.timedelta(days=1)).timestamp()


# ---------------- действия ----------------
def add(phrase):
    p = parse(phrase)
    if not p["text"]:
        return None

    def fn(db):
        task = {"id": db["next_id"], "text": p["text"], "due": p["due"], "prio": p["prio"],
                "repeat": p["repeat"], "rep_wd": p["rep_wd"], "done": False,
                "created": time.time(), "reminded": 0, "pings": 0}
        db["next_id"] += 1
        db["tasks"].append(task)
        return task
    return update(fn)


def _find(db, tid):
    return next((x for x in db["tasks"] if x["id"] == tid), None)


def complete(tid):
    """Выполнено. Повторяющаяся — переносится на следующий раз."""
    def fn(db):
        x = _find(db, tid)
        if not x:
            return None
        if x.get("repeat") and x.get("due"):
            d = dt.datetime.fromtimestamp(x["due"])
            if x["due"] <= time.time() or x.get("reminded"):        # заранее нажатое «сделал» не съедает следующий раз
                x["due"] = _next_occurrence(dt.datetime.now(), x["repeat"], x.get("rep_wd"), d.hour, d.minute)
            x["reminded"] = 0; x["pings"] = 0
        else:
            x["done"] = True; x["done_at"] = time.time()
        return dict(x)
    return update(fn)


def delete(tid):
    def fn(db):
        x = _find(db, tid)
        if x:
            db["tasks"].remove(x)
        return x
    return update(fn)


def snooze(tid, seconds=None, tomorrow=False):
    def fn(db):
        x = _find(db, tid)
        if not x:
            return None
        if tomorrow:
            base = dt.datetime.fromtimestamp(x["due"]) if x.get("due") else dt.datetime.now().replace(hour=DEFAULT_HOUR, minute=0)
            x["due"] = dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), base.time()).timestamp()
        else:
            x["due"] = time.time() + seconds
        x["reminded"] = 0; x["pings"] = 0; x["done"] = False
        return dict(x)
    return update(fn)


def active():
    return [x for x in load()["tasks"] if not x.get("done")]


def due_now():
    """Задачи, о которых пора напомнить: время пришло и ещё не напоминали,
    или важная (🔴) без ответа — повторяем каждые 30 минут, до 3 раз."""
    now = time.time()
    out = []
    for x in active():
        if not x.get("due") or x["due"] > now:
            continue
        if not x.get("reminded"):
            out.append(x)
        elif x["prio"] == 1 and x.get("pings", 0) < 3 and now - x["reminded"] >= 1800:
            out.append(x)
    return out


def mark_reminded(tid):
    def fn(db):
        x = _find(db, tid)
        if x:
            x["reminded"] = time.time(); x["pings"] = x.get("pings", 0) + 1
            if x.get("repeat") and (x["prio"] != 1 or x["pings"] >= 3):   # повторяющаяся — на следующий раз
                d = dt.datetime.fromtimestamp(x["due"])
                x["due"] = _next_occurrence(dt.datetime.now(), x["repeat"], x.get("rep_wd"), d.hour, d.minute)
                x["reminded"] = 0; x["pings"] = 0
    update(fn)


# ---------------- вид ----------------
def fmt_due(x, now=None):
    if not x.get("due"):
        return "без срока"
    now = now or dt.datetime.now()
    d = dt.datetime.fromtimestamp(x["due"])
    days = (d.date() - now.date()).days
    day = {0: "сегодня", 1: "завтра", 2: "послезавтра", -1: "вчера"}.get(days) or \
        ("%s %s" % (WD_SHORT[d.weekday()], d.strftime("%d.%m")) if 0 < days < 7 else d.strftime("%d.%m"))
    s = "%s %s" % (day, d.strftime("%H:%M"))
    rep = {"day": "каждый день", "weekdays": "по будням", "week": "каждую неделю"}.get(x.get("repeat"))
    if rep:
        s += " 🔁 " + rep
    return s


def line(x):
    over = x.get("due") and x["due"] < time.time() and not x.get("repeat")
    return "%s <b>%s</b> — %s%s  <i>#%d</i>" % (PRIO_ICON.get(x["prio"], "🟡"), _esc(x["text"]), fmt_due(x),
                                               " ⚠️ просрочено" if over else "", x["id"])


def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def sort_key(x):
    return (x["prio"], x.get("due") or 9e12, x["id"])


def agenda(today_only=False):
    """Список дел: просроченные, сегодня, потом, без срока — каждое по важности."""
    now = dt.datetime.now()
    end_today = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time()).timestamp()
    xs = active()
    over = sorted([x for x in xs if x.get("due") and x["due"] < now.timestamp() and not x.get("repeat")], key=sort_key)
    today = sorted([x for x in xs if x.get("due") and now.timestamp() <= x["due"] < end_today
                    or (x.get("repeat") and x.get("due") and x["due"] < end_today)], key=lambda x: x["due"])
    later = sorted([x for x in xs if x.get("due") and x["due"] >= end_today], key=lambda x: x["due"])
    nodate = sorted([x for x in xs if not x.get("due")], key=sort_key)
    parts = []
    if over:
        parts.append("⚠️ <b>Просрочено</b>\n" + "\n".join(map(line, over)))
    if today:
        parts.append("📅 <b>Сегодня</b>\n" + "\n".join(map(line, today)))
    if not today_only and later:
        parts.append("🗓 <b>Дальше</b>\n" + "\n".join(map(line, later[:15])))
    if nodate:
        parts.append("📝 <b>Без срока</b>\n" + "\n".join(map(line, nodate[:15])))
    return "\n\n".join(parts)


def confirm_text(x):
    return "✅ Записал: %s" % line(x)


def say_agenda():
    """Дела на сегодня — для ответа голосом."""
    now = time.time()
    end = dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), dt.time()).timestamp()
    xs = active()
    today = sorted([x for x in xs if x.get("due") and x["due"] < end], key=lambda x: x["due"])
    nodate = sorted([x for x in xs if not x.get("due")], key=sort_key)
    parts = []
    for x in today:
        hm = dt.datetime.fromtimestamp(x["due"]).strftime("%H:%M")
        late = x["due"] < now and not x.get("repeat")
        parts.append("%s%s — %s" % ("важное: " if x["prio"] == 1 else "", x["text"],
                                    ("просрочено, было в " + hm) if late else "в " + hm))
    out = ("На сегодня: " + "; ".join(parts) + ".") if parts else "На сегодня дел со временем нет."
    if nodate:
        out += " Без срока: " + "; ".join(x["text"] for x in nodate[:5]) + "."
    return out


def say_text(x):
    """Короткий ответ голосом."""
    if not x.get("due"):
        when = "без срока"
    else:
        d = dt.datetime.fromtimestamp(x["due"])
        days = (d.date() - dt.date.today()).days
        day = {0: "сегодня", 1: "завтра", 2: "послезавтра"}.get(days, d.strftime("%d.%m"))
        when = "%s в %s" % (day, d.strftime("%H:%M"))
    return "Записал, сэр: %s — %s.%s Напомню в Телеграм." % (x["text"], when, " Отметил как важное." if x["prio"] == 1 else "")


if __name__ == "__main__":
    for ph in sys.argv[1:]:
        p = parse(ph)
        print(ph, "->", p["text"], "|", fmt_due(p), "| prio", p["prio"], "| repeat", p["repeat"])
