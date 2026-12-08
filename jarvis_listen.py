"""Слушает микрофон до N секунд и печатает распознанную команду Джарвиса (офлайн, Vosk).

Возможные ответы (одна строка):
  work | study | studio | games | none          — режимы
  lock                                          — заблокировать компьютер
  shutdown:<секунды>                            — выключить через время
  cancel_shutdown                               — отменить выключение
  open:<app>                                    — открыть приложение
  (пусто)                                       — ничего не понял за отведённое время

Запуск для проверки разбора без микрофона:  python jarvis_listen.py --parse "выключи компьютер через полтора часа"
"""
import array, json, os, queue, re, sys, time

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jarvis_listen.log")
MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "vosk-model-small-ru-0.22")
GAIN = 8  # встроенный микрофон Realtek очень тихий (пик ~4%), усиливаем программно

# ---------- приложения: слово в речи -> ключ ----------
APPS = {
    "telegram": ["телеграм", "телеграмм", "телега", "телегу"],
    "chrome":   ["хром", "браузер", "гугл"],
    "code":     ["вс код", "визуал", "вижуал", "редактор", "код"],
    "obsidian": ["обсидиан", "заметки"],
    "miro":     ["миро"],
    "discord":  ["дискорд"],
    "steam":    ["стим"],
    "youtube":  ["ютуб", "ютьюб", "youtube"],
    "figma":    ["фигма", "фигму"],
    "explorer": ["проводник"],
    "downloads": ["загрузки"],
    "projects": ["проекты"],
    "documents": ["документы"],
    "calc":     ["калькулятор"],
    "notepad":  ["блокнот"],
    "settings": ["параметры", "настройки"],
    "packet":   ["пакет трейсер", "циско", "трейсер"],
}

# ---------- сайты: слово в речи -> (название, адрес) ----------
SITES = {
    ("TikTok Studio", "https://www.tiktok.com/tiktokstudio"): ["тик ток студио", "тикток студио", "тик ток студия", "тикток студия", "тик ток студию", "тикток студию"],
    ("YouTube Studio", "https://studio.youtube.com"):         ["ютуб студио", "ютуб студия", "ютуб студию", "творческую студию"],
    ("TikTok", "https://www.tiktok.com"):                 ["тик ток", "тикток", "тик-ток", "тик так"],
    ("Яндекс Музыка", "https://music.yandex.kz"):         ["яндекс музык", "яндекс мьюзик", "яндекс мьюзек", "музыку", "музыка"],
    ("Яндекс", "https://ya.ru"):                          ["яндекс"],
    ("YouTube Music", "https://music.youtube.com"):       ["ютуб музык", "ютуб мьюзик"],
    ("Google Диск", "https://drive.google.com"):          ["гугл диск", "диск гугл"],
    ("Gmail", "https://mail.google.com"):                 ["почту", "почта", "джимейл", "gmail"],
    ("ChatGPT", "https://chatgpt.com"):                   ["чат джипити", "чат gpt", "чатджипити", "чат жпт"],
    ("Claude", "https://claude.ai"):                      ["клод", "клода"],
    ("GitHub", "https://github.com"):                     ["гитхаб", "гит хаб"],
    ("Google Colab", "https://colab.research.google.com"): ["колаб", "коллаб"],
    ("Instagram", "https://www.instagram.com"):           ["инстаграм", "инсту", "инста"],
    ("ВКонтакте", "https://vk.com"):                      ["вконтакте", "в контакте", "вк"],
    ("WhatsApp", "https://web.whatsapp.com"):             ["ватсап", "вотсап", "whatsapp"],
    ("Google Карты", "https://maps.google.com"):          ["карты", "карту"],
    ("Переводчик", "https://translate.google.com"):       ["переводчик"],
    ("Netflix", "https://www.netflix.com"):               ["нетфликс"],
    ("Kinopoisk", "https://www.kinopoisk.ru"):            ["кинопоиск"],
}

# ---------- установленные программы (список из меню «Пуск» пишет jarvis.ps1) ----------
APPS_INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jarvis_apps.json")
_TR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
               ["a","b","v","g","d","e","e","zh","z","i","y","k","l","m","n","o","p","r","s","t","u","f","h","ts","ch","sh","sch","","y","","e","yu","ya"]))


def translit(s):
    return "".join(_TR.get(c, c) for c in s.lower())


# как называют программы вслух -> часть официального названия в меню «Пуск»
APP_ALIASES = {
    "ворд": "word", "эксель": "excel", "ексель": "excel", "поверпоинт": "powerpoint", "пауэрпоинт": "powerpoint",
    "повер поинт": "powerpoint", "презентации": "powerpoint", "аутлук": "outlook", "ван нот": "onenote",
    "давинчи": "davinci", "да винчи": "davinci", "резолв": "davinci", "эпик": "epic games", "эпик геймс": "epic games",
    "пэинт": "paint", "паинт": "paint", "ножницы": "snipping", "скриншот": "snipping", "терминал": "terminal",
    "командную строку": "command prompt", "диспетчер задач": "task manager", "магазин": "store",
    "камеру": "camera", "камера": "camera", "часы": "clock", "почту виндовс": "mail", "фото": "photos",
    "кап кат": "capcut", "капкат": "capcut", "спотифай": "spotify", "зум": "zoom", "ноушен": "notion",
}


def _phon(s):
    """Грубая «фонетика» латиницы, чтобы word≈vord, excel≈eksel."""
    s = s.lower()
    for a, b in (("ph", "f"), ("th", "t"), ("ck", "k"), ("x", "ks"), ("w", "v"), ("c", "k"), ("q", "k"),
                 ("ee", "i"), ("ea", "i"), ("oo", "u"), ("y", "i"), ("h", "")):
        s = s.replace(a, b)
    return s


def _norm(s):
    return re.sub(r"[^a-zа-я0-9 ]", " ", s.lower().replace("ё", "е")).split()


def find_installed(phrase):
    """Ищет программу из меню «Пуск» по названию (русскому или латиницей «на слух»)."""
    import difflib
    try:
        with open(APPS_INDEX, encoding="utf-8-sig") as f:
            apps = json.load(f)
    except (OSError, ValueError):
        return ""
    words = [w for w in _norm(phrase) if w not in OPEN_VERBS and len(w) > 1]
    if not words:
        return ""
    joined = " ".join(words)
    apps = [a for a in apps if a.get("Name") and not re.search(r"uninstall|удал|readme|help|справк", a["Name"], re.I)]
    # 1) известные «разговорные» названия
    for alias, part in sorted(APP_ALIASES.items(), key=lambda x: -len(x[0])):
        if alias in joined:
            hits = [a for a in apps if part in a["Name"].lower()]
            if hits:
                a = min(hits, key=lambda a: len(a["Name"]))      # самое короткое = основное приложение
                return "app:%s::%s" % (a["Name"], a["AppID"])
    # 2) нечёткое сравнение: русское название как есть + транслит «на слух»
    spoken = [joined, _phon(translit(joined)), "".join(words), _phon(translit("".join(words)))]
    best, best_score = None, 0.0
    for a in apps:
        n = " ".join(_norm(a["Name"]))
        for target in (n, _phon(n), _phon(n.replace(" ", ""))):
            for sp in spoken:
                score = difflib.SequenceMatcher(None, sp, target).ratio()
                if score > best_score:
                    best, best_score = a, score
    if best and best_score >= 0.78:
        return "app:%s::%s" % (best["Name"], best["AppID"])
    return ""


OPEN_VERBS = ("открой", "открыть", "откройте", "запусти", "запустить", "включи", "включить", "покажи", "зайди", "перейди", "на")

MODES = {
    "work":   ["работа", "работать", "работаем", "поработаем", "поработать"],
    "study":  ["учёба", "учеба", "учиться", "учимся", "поучимся", "уроки"],
    "studio": ["студия", "студию", "студии", "контент", "канал", "канала", "каналом", "съемка", "съемки", "монтаж"],
    "games":  ["игры", "играть", "поиграть", "поиграем", "отдых", "отдыхать", "отдохнуть"],
    "none":   ["ничего", "отбой", "не надо", "спасибо"],
}

# ---------- числа словами ----------
NUM = {
    "ноль": 0, "один": 1, "одну": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11,
    "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19, "двадцать": 20, "тридцать": 30,
    "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80,
    "девяносто": 90, "сто": 100, "двести": 200,
}


def parse_duration(text):
    """'через полтора часа' -> 5400, 'через 20 минут' -> 1200, 'через час и десять минут' -> 4200."""
    t = text.split("через", 1)[1] if "через" in text else text
    if "полтора час" in t or "полтора чеса" in t:
        return 90 * 60
    if "полчаса" in t or "пол часа" in t:
        return 30 * 60
    total, num, found = 0, None, False
    for w in t.split():
        if w.isdigit():
            num = (num or 0) + int(w)
        elif w in NUM:
            num = (num or 0) + NUM[w]
        elif w.startswith("час"):
            total += (num if num is not None else 1) * 3600; num = None; found = True
        elif w.startswith("минут") or w.startswith("минуту"):
            total += (num if num is not None else 1) * 60; num = None; found = True
        elif w.startswith("секунд"):
            total += (num if num is not None else 1); num = None; found = True
    if not found and num is not None:      # «через двадцать» — считаем минутами
        total = num * 60; found = True
    return total if found else None


def has_word(text, w):
    return re.search(r"(^|\s)" + re.escape(w) + r"($|\s)", text) is not None or (" " in w and w in text)


def parse(text):
    t = " " + text.lower().replace("ё", "е").strip() + " "
    t = t.replace("учеба", "учеба")
    if not text.strip():
        return ""
    # дела («напомни завтра в 10 …») — не команда: уходит в разговор, там Whisper точнее и есть jarvis_tasks
    if re.match(r"\s*(джарвис\s+)?(напомни|запиши задачу|добавь задачу|запиши в дела|добавь в дела|новая задача)", t):
        return ""
    # отмена выключения
    if ("отмен" in t or "не выключай" in t) and ("выключ" in t or "отмен" in t):
        return "cancel_shutdown"
    # выключение
    if "выключ" in t and ("компьютер" in t or "через" in t or "комп" in t):
        secs = parse_duration(t)
        return "shutdown:%d" % (secs if secs else 60)
    # режим разговора с Claude
    if re.search(r"поговор|разговор|поболта|пообща|у меня (есть )?вопрос|режим (диалога|общения)", t):
        return "talk"
    # проверка пароля на утечки
    if "парол" in t and any(k in t for k in ("провер", "утеч", "слит", "взлом", "надежн", "безопас")):
        return "pwcheck"
    # блокировка
    if "заблокир" in t or "блокир" in t or "заблочь" in t:
        return "lock"
    # открыть приложение или сайт: «открой тик ток», а также просто «тик ток» (название без глагола)
    has_verb = any(has_word(t.strip(), v) for v in OPEN_VERBS[:-1])
    short = len(t.split()) <= 3
    cands = [(w, "open:" + k) for k, ws in APPS.items() for w in ws] + \
            [(w, "site:%s::%s" % (name, url)) for (name, url), ws in SITES.items() for w in ws]
    cands.sort(key=lambda c: -len(c[0]))          # сначала длинные: «яндекс музыка» раньше «яндекс»
    if has_verb or short:
        for w, res in cands:
            if (" " in w and w in t) or has_word(t.strip(), w):
                # голое слово без «открой» принимаем только для однозначных названий
                if not has_verb and w in ("код", "редактор", "браузер", "карты", "карту", "музыка", "музыку", "почта", "почту", "вк", "на"):
                    continue
                return res
    # режимы
    for key, words in MODES.items():
        if any(has_word(t.strip(), w.replace("ё", "е")) for w in words):
            return key
    # любая установленная программа из меню «Пуск»
    if has_verb:
        return find_installed(t)
    return ""


CONFIRM_YES = ("подтверждаю", "подтвердить", "подтверди", "да", "выключай", "давай", "так точно", "конечно")
CONFIRM_NO = ("отмена", "отмени", "отменить", "нет", "не надо", "стоп", "не выключай")


def parse_confirm(text):
    """Ответ на «Подтвердите, сэр»: yes / no / '' (не понял)."""
    t = " " + text.lower().replace("ё", "е").strip() + " "
    if any(has_word(t.strip(), w) for w in CONFIRM_NO):   # «нет» важнее — сначала отказ
        return "no"
    if any(has_word(t.strip(), w) for w in CONFIRM_YES):
        return "yes"
    return ""


def log(text):
    if text:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\t" + text + "\n")


ASK_WAV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_work", "last_question.wav")


def save_wav(path, pcm):
    import wave
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm)


def amplify(data):
    import jarvis_voiceid                            # автоусиление без перегруза (общее со словом «Джарвис»)
    return jarvis_voiceid.amplify(data)


def listen(timeout, parser=None):
    parser = parser or parse
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model, SetLogLevel
    SetLogLevel(-1)
    log("START device=" + str(sd.query_devices(kind="input")["name"]) + " timeout=" + str(timeout))
    rec = KaldiRecognizer(Model(MODEL), 16000)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import jarvis_voiceid as vid                     # команды принимаем только голосом владельца
    if os.path.isdir(vid.SPK_MODEL) and vid.load_print()[0] is not None:
        rec.SetSpkModel(vid.spk_model())
    if "--wait-go" in sys.argv:
        # модель загружена заранее; микрофон включаем, когда Джарвис договорит «Слушаю, сэр»
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.CreateEventW(None, True, False, "Local\\JarvisListenGo")
        k32.WaitForSingleObject(h, 15000)
        log("go")
    q = queue.Queue()
    utter = []                                          # звук текущей фразы — для передачи вопроса в разговор
    with sd.RawInputStream(samplerate=16000, blocksize=8000, dtype="int16", channels=1,
                           callback=lambda data, *_: q.put(bytes(data))):
        end = time.time() + timeout
        while time.time() < end:
            try:
                data = q.get(timeout=0.5)
            except queue.Empty:
                continue
            utter.append(data)
            if rec.AcceptWaveform(amplify(data)):
                res = json.loads(rec.Result())
                text = res.get("text", "")
                log("heard: " + text)
                audio, utter = b"".join(utter), []
                cmd = parser(text)
                if parser is parse and not cmd and len(text.split()) >= 3:
                    # не команда, а вопрос — сохраняем звук фразы: «мозг» распознает его точнее (Whisper) и ответит
                    save_wav(ASK_WAV, audio)
                    log("ask: handed to conversation")
                    return "ask"
                owner, sim = vid.is_owner(res.get("spk"))
                if not owner and text:
                    log("foreign voice (similarity %.2f) — command ignored" % sim)
                    continue
                if cmd:
                    log("cmd: " + cmd)
                    return cmd
    return parser(json.loads(rec.FinalResult()).get("text", ""))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--parse":
        print(parse(sys.argv[2]))
        sys.exit(0)
    if len(sys.argv) > 2 and sys.argv[1] == "--parse-confirm":
        print(parse_confirm(sys.argv[2]))
        sys.exit(0)
    confirm = "--confirm" in sys.argv                     # режим «подтверждаю / отмена»
    args = [a for a in sys.argv[1:] if a not in ("--confirm", "--wait-go")]
    try:
        print(listen(float(args[0]) if args else 60, parse_confirm if confirm else None))
    except Exception as e:  # нет микрофона и т.п. — Джарвис покажет кнопки
        log("ERROR " + repr(e))
        print("")
