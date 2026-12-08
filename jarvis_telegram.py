"""Джарвис в Telegram + охрана ноутбука.

Что умеет:
  • команды с телефона (только с аккаунта владельца): статус, скриншот, фото с камеры,
    блокировка, выключение через N (с кнопкой подтверждения), отмена выключения,
    «открой …», режимы «работа/учёба/игры», список открытых портов;
  • фото с веб-камеры при каждой разблокировке ноутбука и при входе в Windows;
  • уведомление о новых открытых наружу сетевых портах.

Секреты — в jarvis_secrets.env рядом (токен бота, ID владельца). В код ничего не зашито.
Работает в фоне без окна: pythonw jarvis_telegram.py  (автозапуск — задача «Джарвис — Telegram»)
"""
import ctypes, json, os, random, re, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, "jarvis_secrets.env")
LOG = os.path.join(HERE, "jarvis_telegram.log")
STATE = os.path.join(HERE, "jarvis_telegram_state.json")
SNAP_DIR = os.path.join(HERE, "snapshots")
CAMERA = "USB2.0 HD UVC WebCam"
JARVIS = os.path.join(HERE, "jarvis.ps1")
NO_WINDOW = 0x08000000
sys.path.insert(0, HERE)
import jarvis_listen  # разбор русских команд — тот же, что у голосового Джарвиса
import jarvis_tasks   # дела и напоминания (jarvis_tasks.json)
import datetime as dt

SETTINGS = os.path.join(HERE, "jarvis_settings.env")
TASK_RX = re.compile(r"^\s*(\+|/task\b|/t\b|/задача\b|задача\b|новая задача|напомни|запиши задачу|добавь задачу|нужно\s|надо\s)", re.I)


def read_settings():
    out = {}
    try:
        with open(SETTINGS, encoding="utf-8-sig") as f:
            for l in f:
                l = l.strip()
                if l and not l.startswith("#") and "=" in l:
                    k, v = l.split("=", 1); out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def task_buttons(x):
    i = x["id"]
    return {"inline_keyboard": [[{"text": "✓ Сделал", "callback_data": "tdone:%d" % i},
                                 {"text": "⏰ 15 мин", "callback_data": "tsn:%d:900" % i},
                                 {"text": "⏰ 1 час", "callback_data": "tsn:%d:3600" % i}],
                                [{"text": "📅 Завтра", "callback_data": "tsn:%d:tm" % i},
                                 {"text": "🗑 Удалить", "callback_data": "tdel:%d" % i}]]}


def agenda_buttons():
    xs = sorted(jarvis_tasks.active(), key=jarvis_tasks.sort_key)[:12]
    rows = [[{"text": "✓ #%d %s" % (x["id"], x["text"][:28]), "callback_data": "tdone:%d" % x["id"]}] for x in xs]
    return {"inline_keyboard": rows} if rows else None

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32


# ---------------- утилиты ----------------
def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\t" + msg + "\n")
    except OSError:
        pass


def read_env():
    env = {}
    try:
        with open(ENV, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


def write_env_value(key, value):
    with open(ENV, encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    done = False
    for i, line in enumerate(lines):
        if line.strip().startswith(key + "="):
            lines[i] = "%s=%s" % (key, value); done = True
    if not done:
        lines.append("%s=%s" % (key, value))
    with open(ENV, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"guard": True, "ports_alert": True}


def save_state(st):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)


def run(cmd, timeout=30):
    return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)


# ---------------- Telegram API ----------------
class TG:
    def __init__(self, token):
        self.base = "https://api.telegram.org/bot%s/" % token

    def call(self, method, params=None, timeout=35):
        data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (dict, list)) else v)
                                       for k, v in (params or {}).items()}).encode()
        with urllib.request.urlopen(self.base + method, data=data, timeout=timeout) as r:
            return json.loads(r.read().decode())

    def send(self, chat, text, **kw):
        try:
            return self.call("sendMessage", dict(chat_id=chat, text=text, parse_mode="HTML", **kw))
        except Exception as e:
            log("send error: %r" % e)

    def send_file(self, chat, kind, path, caption=""):
        field = {"photo": "photo", "document": "document"}[kind]
        method = {"photo": "sendPhoto", "document": "sendDocument"}[kind]
        boundary = uuid.uuid4().hex
        with open(path, "rb") as f:
            blob = f.read()
        parts = []
        for k, v in (("chat_id", str(chat)), ("caption", caption), ("parse_mode", "HTML")):
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode())
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                      "Content-Type: application/octet-stream\r\n\r\n" % (boundary, field, os.path.basename(path))).encode())
        body = b"".join(parts) + blob + ("\r\n--%s--\r\n" % boundary).encode()
        req = urllib.request.Request(self.base + method, data=body,
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            log("send_file error: %r" % e)


# ---------------- действия на ноутбуке ----------------
def webcam_photo():
    os.makedirs(SNAP_DIR, exist_ok=True)
    path = os.path.join(SNAP_DIR, time.strftime("cam_%Y%m%d_%H%M%S.jpg"))
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "dshow", "-video_size", "1280x720",
         "-i", "video=" + CAMERA, "-ss", "0.8", "-frames:v", "1", path], timeout=20)
    return path if os.path.exists(path) else None


def screenshot():
    os.makedirs(SNAP_DIR, exist_ok=True)
    path = os.path.join(SNAP_DIR, time.strftime("screen_%Y%m%d_%H%M%S.jpg"))
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "gdigrab", "-i", "desktop",
         "-frames:v", "1", "-q:v", "3", path], timeout=20)
    return path if os.path.exists(path) else None


def trim_logs(max_lines=400):
    """Приватность: журналы не растут бесконечно (в jarvis_listen.log — всё, что расслышал микрофон)."""
    for name in ("jarvis_listen.log", "jarvis_wake.log", "jarvis_telegram.log", "jarvis.log"):
        p = os.path.join(HERE, name)
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
            if len(lines) > max_lines:
                with open(p, "w", encoding="utf-8") as f:
                    f.writelines(lines[-max_lines:])
        except OSError:
            pass


def cleanup_snapshots(keep_days=7):
    try:
        for n in os.listdir(SNAP_DIR):
            p = os.path.join(SNAP_DIR, n)
            if time.time() - os.path.getmtime(p) > keep_days * 86400:
                os.remove(p)
    except OSError:
        pass


def is_locked():
    r = run(["tasklist", "/FI", "IMAGENAME eq LogonUI.exe", "/NH"], timeout=10)
    return b"LogonUI.exe" in r.stdout


class MEMSTAT(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]


class PWR(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("pct", ctypes.c_byte), ("sys", ctypes.c_byte),
                ("life", ctypes.c_long), ("full", ctypes.c_long)]


def cpu_percent(interval=0.5):
    def times():
        i, k, u = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
        kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
        return i.value, k.value + u.value
    i1, t1 = times(); time.sleep(interval); i2, t2 = times()
    return max(0.0, min(100.0, 100.0 * (1 - (i2 - i1) / max(1, t2 - t1))))


def status_text():
    m = MEMSTAT(); m.len = ctypes.sizeof(MEMSTAT); kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    p = PWR(); kernel32.GetSystemPowerStatus(ctypes.byref(p))
    free = ctypes.c_ulonglong(); total = ctypes.c_ulonglong()
    kernel32.GetDiskFreeSpaceExW("C:\\", None, ctypes.byref(total), ctypes.byref(free))
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    up = kernel32.GetTickCount64() // 1000
    pct = p.pct & 0xFF
    bat = "от сети" if pct == 255 else "%d%%%s" % (pct, " ⚡ заряжается" if p.ac == 1 else "")
    temp = ""
    try:
        r = run(["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation | Select -First 1).Temperature"], timeout=15)
        k = float(r.stdout.decode().strip().replace(",", "."))
        temp = "\n🌡 Температура: <b>%.0f°C</b>" % (k - 273.15)
    except Exception:
        pass
    return ("💻 <b>Статус ноутбука</b>\n"
            "🔒 Экран: <b>%s</b>\n"
            "⚙️ CPU: <b>%.0f%%</b>   🧠 RAM: <b>%d%%</b>\n"
            "💾 Диск C: свободно <b>%.0f ГБ</b> из %.0f\n"
            "🔋 Батарея: <b>%s</b>%s\n"
            "⏱ Работает: <b>%dч %02dм</b>") % (
        "заблокирован" if is_locked() else "разблокирован", cpu_percent(), m.load,
        free.value / 1e9, total.value / 1e9, bat, temp, up // 3600, up % 3600 // 60)


def listening_ports():
    """Порты, открытые НАРУЖУ (не только на 127.0.0.1), кроме динамического диапазона."""
    r = run(["netstat", "-ano", "-p", "TCP"], timeout=20)
    res = {}
    for line in r.stdout.decode("cp866", "ignore").splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3].upper() in ("LISTENING", "ПРОСЛУШИВАНИЕ"):
            addr = parts[1]; pid = parts[4]
            host, _, port = addr.rpartition(":")
            if host.startswith("127.") or host in ("[::1]",):
                continue
            try:
                port = int(port)
            except ValueError:
                continue
            if port >= 49152:
                continue
            res[port] = pid
    return res


def process_name(pid):
    r = run(["tasklist", "/FI", "PID eq %s" % pid, "/FO", "CSV", "/NH"], timeout=10)
    m = re.match(r'"([^"]+)"', r.stdout.decode("cp866", "ignore").strip())
    return m.group(1) if m else "?"


def lock_pc():
    user32.LockWorkStation()


def run_in_jarvis(cmd):
    """Выполнить команду через самого Джарвиса (его окно, голос, журнал)."""
    env = dict(os.environ, JARVIS_TEST_CMD=cmd)
    subprocess.Popen(["conhost.exe", "--headless", "powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                      "-File", JARVIS, "-NoDelay"], env=env, creationflags=0x00000008 | NO_WINDOW, close_fds=True)


def open_target(key):
    """Открыть сайт/программу без окна Джарвиса."""
    if key.startswith("site:"):
        name, url = key[5:].split("::", 1); os.startfile(url); return name
    if key.startswith("app:"):
        name, appid = key[4:].split("::", 1)
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + appid]); return name
    if key.startswith("open:"):
        run_in_jarvis(key); return key[5:]
    return None


def sleep_pc():
    """Сон (на этом ноутбуке — «современный ждущий режим»; гибернация выключена)."""
    ctypes.windll.powrprof.SetSuspendState(0, 0, 0)


# ---------------- ИИ-агент: Claude Code только с поиском и чтением сайтов ----------------
AI_DIR = os.path.join(HERE, "ai_work")
AI_TOOLS = "WebSearch WebFetch"
AI_PROMPT = ("Ты — Джарвис, ассистент владельца ноутбука. Задание пришло из Telegram. "
             "Найди информацию в интернете (WebSearch/WebFetch), проверь по нескольким источникам "
             "и ответь по-русски кратко и по делу: выводы списком, в конце — ссылки на источники. "
             "Без markdown-таблиц, ответ до 3000 символов. Задание: ")


def find_claude():
    import jarvis_agents
    p = jarvis_agents.claude_path()
    if p:
        return p
    from shutil import which
    return which("claude.cmd") or which("claude")


SEARCH_PROMPT = ("Найди в интернете по запросу ниже 5–6 самых полезных страниц. Ответь по-русски списком: "
                 "номер, название, ссылка, одна строка — чем полезна. Без вступлений. Запрос: ")


def run_ai(task, timeout=420, prompt=None, tools=None):
    exe = find_claude()
    if not exe:
        return None, "Claude Code не установлен на ноутбуке."
    os.makedirs(AI_DIR, exist_ok=True)
    import jarvis_agents
    agents = jarvis_agents.cli_args() if tools is None else []          # команда агентов — для /ai и обычных заданий
    if agents:
        prompt = (prompt or AI_PROMPT).replace("Задание: ", jarvis_agents.TEAM_HINT.strip() + " Задание: ")
        tools = AI_TOOLS + " Agent"
    cmd = [exe, "-p", (prompt or AI_PROMPT) + task, "--strict-mcp-config", "--mcp-config", os.path.join(AI_DIR, ".empty-mcp.json"), "--setting-sources", "project", "--allowedTools", tools or AI_TOOLS,
           "--disallowedTools", "Bash Edit Write NotebookEdit Read Glob Grep",   # только интернет, без доступа к файлам и командам
           "--output-format", "text"] + agents
    try:
        env = dict(os.environ)
        tok = read_env().get("CLAUDE_CODE_OAUTH_TOKEN", "")   # долгий токен из `claude setup-token` (если задан)
        if tok:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = tok
        r = subprocess.run(cmd, cwd=AI_DIR, capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
                           stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return None, "Задание заняло больше %d минут и было остановлено." % (timeout // 60)
    out = r.stdout.decode("utf-8", "ignore").strip()
    err = r.stderr.decode("utf-8", "ignore").strip()
    if r.returncode != 0 or not out:
        low = (out + err).lower()
        if "login" in low or "auth" in low or "api key" in low:
            return None, "Claude Code на ноутбуке не вошёл в аккаунт. Запустите на ноутбуке «claude» и выполните /login."
        return None, "Ошибка Claude Code: " + (err or out)[:400]
    return out, None


def fmt_duration(s):
    h, m = s // 3600, s % 3600 // 60
    return " ".join(x for x in ((("%d ч" % h) if h else ""), (("%d мин" % m) if m else "")) if x) or "%d сек" % s


HELP = ("🤖 <b>Джарвис на связи.</b> Пишите обычными словами или командами:\n\n"
        "/status — состояние ноутбука\n"
        "/screen — скриншот экрана\n"
        "/photo — фото с веб-камеры\n"
        "/lock — заблокировать\n"
        "/shutdown 60 — выключить через 60 мин (с подтверждением)\n"
        "/cancel — отменить выключение\n"
        "/ports — открытые наружу порты\n"
        "/guard on|off — фото при разблокировке\n"
        "/sleep — отправить ноутбук спать (с подтверждением)\n\n"
        "📝 <b>Дела:</b> «+ завтра в 15 позвонить в банк !» — записать (! = важно, «потом» = не срочно)\n"
        "/tasks или «дела» — список, /done 5 — выполнено, /del 5 — удалить\n"
        "Повтор: «каждый день в 9 зарядка», «по будням в 8:30 созвон»\n\n"
        "🔎 /search запрос — найти в интернете, ссылки сюда\n"
        "🧠 /ai задание — Claude сам ищет, читает сайты и отвечает\n\n"
        "Или текстом: «открой ютуб», «запусти телеграм», «работа», «выключи через полчаса», «заблокируй».")


# ---------------- бот ----------------
class Bot:
    def __init__(self):
        env = read_env()
        self.token = env.get("TELEGRAM_BOT_TOKEN", "")
        self.owner = env.get("TELEGRAM_OWNER_ID", "")
        self.tg = TG(self.token)
        self.state = load_state()
        self.pair_code = None
        self.offset = None
        self.ai_busy = False
        self.pending_task = None

    def notify(self, text, photo=None):
        if not self.owner:
            return
        if photo:
            self.tg.send_file(self.owner, "photo", photo, text)
        else:
            self.tg.send(self.owner, text)

    def start_pairing(self):
        # код живёт 30 минут и переживает перезапуск бота (хранится в локальном файле состояния)
        pc = self.state.get("pair_code"); pt = self.state.get("pair_time", 0)
        if pc and time.time() - pt < 1800:
            self.pair_code = pc
        else:
            self.pair_code = "%06d" % random.SystemRandom().randint(0, 999999)
            self.state["pair_code"] = self.pair_code; self.state["pair_time"] = time.time(); save_state(self.state)
        log("pairing code issued")
        msg = ("Привязка Telegram к Джарвису.\n\nОткройте своего бота в Telegram и отправьте:\n\n"
               "/start %s\n\nКод одноразовый. Окно можно закрыть после отправки." % self.pair_code)
        threading.Thread(target=lambda: user32.MessageBoxW(None, msg, "Джарвис — Telegram", 0x40 | 0x40000), daemon=True).start()

    # --- обработка сообщений ---
    def handle(self, upd):
        if "callback_query" in upd:
            return self.handle_callback(upd["callback_query"])
        msg = upd.get("message") or {}
        chat = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip()
        if not chat or not text:
            return
        if not self.owner:
            m = re.match(r"^/start\s+(\d{6})$", text)
            if m and self.pair_code and m.group(1) == self.pair_code:
                self.owner = chat; write_env_value("TELEGRAM_OWNER_ID", chat); self.pair_code = None
                self.state.pop("pair_code", None); self.state.pop("pair_time", None); save_state(self.state)
                log("paired with owner chat")
                self.tg.send(chat, "✅ Готово, сэр. Теперь я слушаюсь только вас.\n\n" + HELP)
            else:
                log("unpaired message ignored")
            return
        if chat != self.owner:
            log("message from stranger chat %s ignored" % chat)
            return
        log("cmd: " + text[:80])
        self.command(text)

    def command(self, text):
        o = self.owner
        low = text.lower().strip()
        # --- дела ---
        if low in ("/tasks", "/дела", "дела", "задачи", "мои дела", "мои задачи", "список дел", "что у меня", "что по делам"):
            ag = jarvis_tasks.agenda()
            return self.tg.send(o, ("📋 <b>Ваши дела, сэр</b>\n\n" + ag + "\n\nНажмите на дело, когда сделаете:") if ag
                                else "📋 Дел нет, сэр. Записать: «+ завтра в 15 позвонить в банк»", reply_markup=agenda_buttons())
        m = re.match(r"^/?(done|сделал|сделано|выполнено|готово)\s+#?(\d+)$", low)
        if m:
            x = jarvis_tasks.complete(int(m.group(2)))
            return self.tg.send(o, ("✅ Отлично, сэр: «%s» выполнено." % x["text"] if not x.get("repeat") else
                                    "✅ Отметил. Следующий раз: %s" % jarvis_tasks.fmt_due(x)) if x else "Нет дела с таким номером.")
        m = re.match(r"^/?(del|удали|удалить)\s+#?(\d+)$", low)
        if m:
            x = jarvis_tasks.delete(int(m.group(2)))
            return self.tg.send(o, "🗑 Удалил: «%s»" % x["text"] if x else "Нет дела с таким номером.")
        if TASK_RX.match(low):
            x = jarvis_tasks.add(text)
            if not x:
                return self.tg.send(o, "Что записать, сэр? Например: «+ завтра в 15 позвонить в банк»")
            log("task added #%d" % x["id"])
            hint = "" if x.get("due") else "\nБез срока — будет в утреннем списке. Срок можно указать: «завтра в 10», «через 2 часа»."
            return self.tg.send(o, jarvis_tasks.confirm_text(x) + hint, reply_markup=task_buttons(x))
        # обычные фразы → команды («сделай фото с вебкамеры», «скинь скрин», «как там ноут?»)
        if not low.startswith("/"):
            if re.search(r"фот|камер|вебк", low):
                low = "/photo"
            elif re.search(r"скрин|экран", low):
                low = "/screen"
            elif re.search(r"статус|состояни|как (там|дела)|батаре|заряд|температур", low):
                low = "/status"
            elif re.search(r"порт", low):
                low = "/ports"
        if low in ("/start", "/help", "помощь", "help", "?"):
            return self.tg.send(o, HELP)
        if low in ("/status", "статус", "состояние"):
            return self.tg.send(o, status_text())
        if low in ("/screen", "скрин", "скриншот"):
            p = screenshot()
            return self.tg.send_file(o, "photo", p, "🖥 Экран, %s" % time.strftime("%H:%M")) if p else self.tg.send(o, "Не удалось сделать скриншот.")
        if low in ("/photo", "фото", "камера"):
            p = webcam_photo()
            return self.tg.send_file(o, "photo", p, "📷 Камера, %s" % time.strftime("%H:%M")) if p else self.tg.send(o, "Камера недоступна (возможно, занята другой программой).")
        if low in ("/lock", "заблокируй", "блок"):
            lock_pc(); return self.tg.send(o, "🔒 Ноутбук заблокирован, сэр.")
        if low in ("/cancel", "отмена", "отмени выключение"):
            r = run(["shutdown", "/a"])
            return self.tg.send(o, "✅ Выключение отменено." if r.returncode == 0 else "Таймера выключения нет.")
        if low in ("/ports", "порты"):
            ports = listening_ports()
            lines = ["%5d  %s%s" % (p, process_name(pid), ("  — " + self.SAFE_PORTS[p]) if p in self.SAFE_PORTS else "")
                     for p, pid in sorted(ports.items())]
            return self.tg.send(o, "🌐 <b>Открытые наружу порты</b>\n<pre>%s</pre>" % ("\n".join(lines) or "нет"))
        m = re.match(r"^/guard\s+(on|off)$", low)
        if m:
            self.state["guard"] = m.group(1) == "on"; save_state(self.state)
            return self.tg.send(o, "🛡 Фото при разблокировке: <b>%s</b>" % ("включено" if self.state["guard"] else "выключено"))
        m = re.match(r"^/shutdown\s+(\d+)$", low)
        if m:
            return self.ask_shutdown(int(m.group(1)) * 60)
        if low in ("/sleep", "усни", "спать", "в сон"):
            kb = {"inline_keyboard": [[{"text": "✓ Усыпить", "callback_data": "sleep:yes"}, {"text": "✕ Отмена", "callback_data": "sleep:no"}]]}
            return self.tg.send(o, "😴 Отправить ноутбук в сон? Разбудить из Telegram потом не получится — только кнопкой питания или открыв крышку.", reply_markup=kb)
        m = re.match(r"^/(search|найди|поиск)\s+(.+)$", text.strip(), re.S | re.I) or re.match(r"^(найди|загугли|поищи)\s+(.+)$", text.strip(), re.S | re.I)
        if m:
            q = m.group(2).strip()
            self.tg.send(o, "🔎 Ищу «%s», сэр…" % q)
            def job():
                # поиск через встроенный WebSearch Claude Code (официальный поиск, без обхода защит сайтов)
                out, err = run_ai(q, prompt=SEARCH_PROMPT, tools="WebSearch", timeout=180)
                if err:
                    return self.tg.send(o, "⚠️ " + err)
                kb = {"inline_keyboard": [[{"text": "🖥 Открыть поиск на ноутбуке", "callback_data": "gopen:" + q[:50]}]]}
                self.tg.call("sendMessage", {"chat_id": o, "text": "🔎 " + out[:3900], "disable_web_page_preview": True, "reply_markup": kb})
            threading.Thread(target=job, daemon=True).start()
            return
        m = re.match(r"^/(ai|ии|claude)\s+(.+)$", text.strip(), re.S | re.I)
        if m:
            task = m.group(2).strip()
            if self.ai_busy:
                return self.tg.send(o, "⏳ Я ещё работаю над прошлым заданием, сэр. Подождите ответа.")
            self.ai_busy = True
            self.tg.send(o, "🧠 Принято, сэр. Ищу и читаю источники — это займёт 1–3 минуты.")
            def job():
                try:
                    out, err = run_ai(task)
                    if err:
                        return self.tg.send(o, "⚠️ " + err)
                    for i in range(0, len(out), 3900):               # Telegram: до 4096 символов в сообщении
                        self.tg.call("sendMessage", {"chat_id": o, "text": out[i:i + 3900], "disable_web_page_preview": True})
                    log("ai done: %d chars" % len(out))
                finally:
                    self.ai_busy = False
            threading.Thread(target=job, daemon=True).start()
            return
        if low == "/pwcheck" or ("парол" in low and re.search(r"провер|утеч|слит|взлом", low)):
            return self.tg.send(o, "🔐 Пароли в Telegram не присылайте — они останутся в истории чата.\n\n"
                                   "Проверяйте на ноутбуке: скажите «Джарвис, проверь пароль» или откройте ярлык "
                                   "«Проверка пароля». Пароль не покидает компьютер: наружу уходят только 5 символов его хеша.")
        if low.startswith("/open "):
            text = "открой " + text[6:]
        # обычный текст — тот же разбор, что у голоса
        key = jarvis_listen.parse(text)
        if key.startswith("shutdown:"):
            return self.ask_shutdown(int(key.split(":")[1]))
        if key == "lock":
            lock_pc(); return self.tg.send(o, "🔒 Ноутбук заблокирован, сэр.")
        if key == "cancel_shutdown":
            return self.command("/cancel")
        if key in ("work", "study", "studio", "games"):
            run_in_jarvis(key); return self.tg.send(o, "▶ Запускаю сценарий «%s», сэр." % {"work": "Работа", "study": "Учёба", "studio": "Студия", "games": "Игры"}[key])
        if key and key != "none":
            name = open_target(key)
            if name:
                return self.tg.send(o, "🚀 Открываю %s, сэр." % name)
        # не команда — предложить записать как дело
        self.pending_task = text
        kb = {"inline_keyboard": [[{"text": "📝 Записать в дела", "callback_data": "tadd"},
                                   {"text": "✕ Не надо", "callback_data": "tno"}]]}
        self.tg.send(o, "Не понял команду, сэр. Записать это в дела?\n/help — список команд.", reply_markup=kb)

    def ask_shutdown(self, secs):
        secs = max(30, secs)
        at = time.strftime("%H:%M", time.localtime(time.time() + secs))
        kb = {"inline_keyboard": [[{"text": "✓ Подтверждаю", "callback_data": "sd:%d" % secs},
                                   {"text": "✕ Отмена", "callback_data": "sd:no"}]]}
        self.tg.send(self.owner, "⚠️ Выключить ноутбук через <b>%s</b>, в %s?" % (fmt_duration(secs), at), reply_markup=kb)

    def handle_callback(self, cq):
        chat = str(((cq.get("message") or {}).get("chat") or {}).get("id", ""))
        try:
            self.tg.call("answerCallbackQuery", {"callback_query_id": cq["id"]})
        except Exception:
            pass
        if chat != self.owner:
            return
        data = cq.get("data", "")
        mid = cq["message"]["message_id"]

        def edit(t, kb=None):
            p = {"chat_id": chat, "message_id": mid, "text": t, "parse_mode": "HTML"}
            if kb:
                p["reply_markup"] = kb
            try:
                self.tg.call("editMessageText", p)
            except Exception:
                self.tg.send(chat, t)
        # --- дела ---
        if data == "tadd":
            x = jarvis_tasks.add(self.pending_task or "") if self.pending_task else None
            self.pending_task = None
            return edit(jarvis_tasks.confirm_text(x), task_buttons(x)) if x else edit("Текст потерялся, сэр — напишите ещё раз с «+» в начале.")
        if data == "tno":
            self.pending_task = None
            return edit("Хорошо, сэр.")
        m = re.match(r"^tdone:(\d+)$", data)
        if m:
            x = jarvis_tasks.complete(int(m.group(1)))
            if not x:
                return edit("Этого дела уже нет.")
            if cq["message"].get("text", "").startswith(("📋", "☀", "🌙")):   # нажали в списке — обновить список
                ag = jarvis_tasks.agenda()
                return edit(("📋 <b>Ваши дела, сэр</b>\n\n" + ag + "\n\n✅ «%s» — сделано." % jarvis_tasks._esc(x["text"])) if ag
                            else "🎉 Все дела сделаны, сэр!", agenda_buttons())
            return edit("✅ Сделано: <s>%s</s>" % jarvis_tasks._esc(x["text"]) if not x.get("repeat") else
                        "✅ Сделано. Следующий раз: %s" % jarvis_tasks.fmt_due(x))
        m = re.match(r"^tdel:(\d+)$", data)
        if m:
            x = jarvis_tasks.delete(int(m.group(1)))
            return edit("🗑 Удалено: <s>%s</s>" % jarvis_tasks._esc(x["text"]) if x else "Этого дела уже нет.")
        m = re.match(r"^tsn:(\d+):(\d+|tm)$", data)
        if m:
            tid = int(m.group(1))
            x = jarvis_tasks.snooze(tid, tomorrow=True) if m.group(2) == "tm" else jarvis_tasks.snooze(tid, int(m.group(2)))
            return edit("⏰ Перенёс: %s" % jarvis_tasks.line(x), task_buttons(x)) if x else edit("Этого дела уже нет.")
        if data.startswith("port_ok:"):
            ports = [int(p) for p in data[8:].split(",") if p.isdigit()]
            self.state["allowed_ports"] = sorted(set(self.state.get("allowed_ports", [])) | set(ports)); save_state(self.state)
            try:
                self.tg.call("editMessageText", {"chat_id": chat, "message_id": mid,
                                                 "text": "✓ Порт %s добавлен в разрешённые, напоминать не буду." % ", ".join(map(str, ports))})
            except Exception:
                pass
            return
        if data.startswith("gopen:"):
            os.startfile("https://www.google.com/search?" + urllib.parse.urlencode({"q": data[6:]}))
            p = None; time.sleep(4); p = screenshot()
            if p:
                self.tg.send_file(chat, "photo", p, "🖥 Открыл поиск на ноутбуке")
            return
        if data == "sleep:no":
            text = "Хорошо, сэр, ноутбук остаётся включённым."
        elif data == "sleep:yes":
            text = "😴 Усыпляю ноутбук. До связи, сэр."
            try:
                self.tg.call("editMessageText", {"chat_id": chat, "message_id": mid, "text": text})
            except Exception:
                pass
            log("sleep from telegram"); time.sleep(2); sleep_pc(); return
        elif data == "sd:no":
            text = "Отменено, сэр. Ноутбук не будет выключен."
        elif data.startswith("sd:"):
            secs = int(data[3:]); run(["shutdown", "/a"]); run(["shutdown", "/s", "/t", str(secs)])
            text = "✅ Ноутбук выключится в %s. Отмена: /cancel" % time.strftime("%H:%M", time.localtime(time.time() + secs))
            log("shutdown set from telegram: %ss" % secs)
        else:
            return
        try:
            self.tg.call("editMessageText", {"chat_id": chat, "message_id": mid, "text": text})
        except Exception:
            self.tg.send(chat, text)

    # --- фоновые охранники ---
    def guard_loop(self):
        was_locked = is_locked()
        if self.state.get("guard", True) and self.owner:
            p = webcam_photo()
            self.notify("💻 Вход в Windows, %s" % time.strftime("%d.%m %H:%M"), p)
        while True:
            time.sleep(2)
            try:
                locked = is_locked()
                if was_locked and not locked and self.state.get("guard", True):
                    time.sleep(1.5)                    # дать камере и сети проснуться
                    p = webcam_photo()
                    self.notify("🔓 Ноутбук разблокирован, %s" % time.strftime("%H:%M"), p)
                    log("unlock photo sent")
                was_locked = locked
            except Exception as e:
                log("guard error: %r" % e)

    # стандартные порты Windows и известных программ — не тревожим
    SAFE_PORTS = {135: "RPC Windows", 139: "NetBIOS Windows", 445: "общий доступ к файлам Windows",
                  5040: "служба CDP Windows", 7680: "оптимизация доставки обновлений Windows", 27036: "Steam (локальная сеть)"}

    def ports_loop(self):
        # разрешённые порты хранятся в файле состояния и переживают перезапуск бота
        allowed = set(int(p) for p in self.state.get("allowed_ports", [])) | set(self.SAFE_PORTS)
        allowed |= set(listening_ports())
        self.state["allowed_ports"] = sorted(allowed); save_state(self.state)
        while True:
            time.sleep(60)
            try:
                allowed |= set(int(p) for p in self.state.get("allowed_ports", []))   # «✓ Это моё» из Telegram
                now = listening_ports()
                new = set(now) - allowed
                if new and self.state.get("ports_alert", True):
                    lines = ["%d — %s" % (p, process_name(now[p])) for p in sorted(new)]
                    kb = {"inline_keyboard": [[{"text": "✓ Это моё, не напоминать", "callback_data": "port_ok:" + ",".join(map(str, sorted(new)))}]]}
                    self.tg.send(self.owner, "🌐 <b>Новый открытый наружу порт</b>\n%s\n\nЕсли это не ваша программа — проверьте её (/ports)." % "\n".join(lines), reply_markup=kb)
                    log("new ports: %s" % ",".join(map(str, sorted(new))))
                    allowed |= new                       # не повторять, пока не перезапустимся
            except Exception as e:
                log("ports error: %r" % e)

    def tasks_loop(self):
        """Напоминания о делах (раз в 20 с) и сводки утром/вечером."""
        while True:
            try:
                for x in jarvis_tasks.due_now():
                    again = " (ещё раз)" if x.get("reminded") else ""
                    self.tg.send(self.owner, "⏰ <b>Напоминаю, сэр%s</b>\n%s" % (again, jarvis_tasks.line(x)),
                                 reply_markup=task_buttons(x))
                    jarvis_tasks.mark_reminded(x["id"])
                    log("task reminder #%d" % x["id"])
                self.digests()
            except Exception as e:
                log("tasks error: %r" % e)
            time.sleep(20)

    def digests(self):
        st = read_settings()
        now = dt.datetime.now()
        today = now.strftime("%Y-%m-%d")
        for key, late_h in (("TASKS_MORNING", 3), ("TASKS_EVENING", 2)):
            hm = st.get(key, "09:00" if key == "TASKS_MORNING" else "21:00")
            m = re.match(r"^(\d{1,2}):(\d{2})$", hm)
            if not m:
                continue                                         # off
            at = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0)
            # ноутбук был выключен в нужное время — пришлём, если включили в течение пары часов
            if not (at <= now < at + dt.timedelta(hours=late_h)) or self.state.get("digest_" + key) == today:
                continue
            self.state["digest_" + key] = today; save_state(self.state)
            if key == "TASKS_MORNING":
                ag = jarvis_tasks.agenda()
                text = ("☀️ <b>Доброе утро, сэр. План на сегодня:</b>\n\n" + ag) if ag else None
            else:
                ag = jarvis_tasks.agenda(today_only=True)
                tom = [x for x in jarvis_tasks.active() if x.get("due") and
                       dt.datetime.fromtimestamp(x["due"]).date() == now.date() + dt.timedelta(days=1)]
                text = None
                if ag or tom:
                    text = "🌙 <b>Итоги дня, сэр</b>\n\n" + (("Ещё не сделано:\n" + ag) if ag else "Всё на сегодня сделано 👍")
                    if tom:
                        text += "\n\n🗓 <b>Завтра</b>\n" + "\n".join(map(jarvis_tasks.line, sorted(tom, key=lambda x: x["due"])))
            if text:
                self.tg.send(self.owner, text, reply_markup=agenda_buttons())
                log("digest sent: " + key)

    def run(self):
        if not self.token:
            log("no TELEGRAM_BOT_TOKEN in jarvis_secrets.env — waiting")
            while not read_env().get("TELEGRAM_BOT_TOKEN"):
                time.sleep(15)
            self.__init__()
        log("bot started")
        if not self.owner:
            self.start_pairing()
        cleanup_snapshots(); trim_logs()
        def housekeeping():                      # раз в сутки: старые фото/скрины и длинные журналы
            while True:
                time.sleep(86400); cleanup_snapshots(); trim_logs()
        threading.Thread(target=housekeeping, daemon=True).start()
        threading.Thread(target=self.guard_loop, daemon=True).start()
        threading.Thread(target=self.ports_loop, daemon=True).start()
        threading.Thread(target=self.tasks_loop, daemon=True).start()
        backoff = 2
        while True:
            try:
                params = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
                if self.offset:
                    params["offset"] = self.offset
                res = self.tg.call("getUpdates", params, timeout=35)
                for upd in res.get("result", []):
                    self.offset = upd["update_id"] + 1
                    try:
                        self.handle(upd)
                    except Exception as e:
                        log("handle error: %r" % e)
                backoff = 2
            except urllib.error.HTTPError as e:
                wait = backoff
                try:                                   # Telegram сам говорит, сколько ждать — ждём ровно столько
                    body = json.loads(e.read().decode())
                    wait = int((body.get("parameters") or {}).get("retry_after", backoff)) + 2
                except Exception:
                    pass
                log("poll error: HTTP %s (retry in %ss)" % (e.code, wait))
                time.sleep(wait); backoff = min(120, backoff * 2)
            except Exception as e:
                log("poll error: %r (retry in %ss)" % (e, backoff))
                time.sleep(backoff); backoff = min(120, backoff * 2)


def main():
    kernel32.CreateMutexW(None, False, "Local\\JarvisTelegram")
    if kernel32.GetLastError() == 183:
        return
    Bot().run()


if __name__ == "__main__":
    main()
