"""Сторож Джарвиса: раз в несколько минут проверяет, что фоновые части живы.

  • «слово активации» (jarvis_wake.py) и Telegram-бот (jarvis_telegram.py) — если процесс пропал,
    перезапускает его задачу Планировщика и пишет владельцу в Telegram;
  • если часть падает снова и снова (больше 3 раз за час) — перестаёт её дёргать и сообщает один раз;
  • смотрит jarvis_brain.log: если Claude отвечает ошибкой входа — предупреждает (не чаще раза в сутки).

Запуск: задача «Джарвис — сторож» (каждые 5 минут), pythonw jarvis_watchdog.py
Проверка без отправки в Telegram:  python jarvis_watchdog.py --dry
"""
import json, os, re, subprocess, sys, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, "jarvis_secrets.env")
LOG = os.path.join(HERE, "jarvis_watchdog.log")
STATE = os.path.join(HERE, "jarvis_watchdog_state.json")
BRAIN_LOG = os.path.join(HERE, "jarvis_brain.log")
NO_WINDOW = 0x08000000
DRY = "--dry" in sys.argv

PARTS = {  # имя файла скрипта -> (задача Планировщика, как назвать в сообщении)
    "jarvis_wake.py":     ("Джарвис — слово активации", "слово «Джарвис»"),
    "jarvis_telegram.py": ("Джарвис — Telegram", "Telegram-бот"),
    "jarvis_brain.py --server": ("Джарвис — мозг", "постоянно загруженный «мозг»"),
}
MAX_RESTARTS = 3          # за час
AUTH_RX = re.compile(r"err=(?!None).*(логин|вход|login|auth|401|expired|истек|токен|token|/login)", re.I)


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


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)


def notify(text):
    if DRY:
        print("TG:", text); return
    env = read_env()
    token, owner = env.get("TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_TOKEN"), env.get("TELEGRAM_OWNER_ID")
    if not token or not owner:
        log("no telegram token/owner, message: " + text); return
    try:
        data = urllib.parse.urlencode({"chat_id": owner, "text": "🛡 Сторож Джарвиса: " + text}).encode()
        urllib.request.urlopen("https://api.telegram.org/bot%s/sendMessage" % token, data=data, timeout=20).read()
    except Exception as e:
        log("notify error: %r" % e)


def running_scripts():
    """Командные строки всех python-процессов (через CIM — без сторонних библиотек)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
          "ForEach-Object { $_.CommandLine }")
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True,
                       timeout=60, creationflags=NO_WINDOW)
    return r.stdout.decode("utf-8", "replace").lower()


def start_task(name):
    r = subprocess.run(["schtasks", "/Run", "/TN", name], capture_output=True, timeout=30, creationflags=NO_WINDOW)
    return r.returncode == 0


def check_parts(st):
    procs = running_scripts()
    now = time.time()
    for script, (task, title) in PARTS.items():
        rs = st.setdefault("restarts", {}).setdefault(script, [])
        rs[:] = [t for t in rs if now - t < 3600]
        if script.lower() in procs:
            st.setdefault("gave_up", {}).pop(script, None)
            continue
        if len(rs) >= MAX_RESTARTS:
            if not st.setdefault("gave_up", {}).get(script):
                st["gave_up"][script] = now
                log("gave up: %s" % script)
                notify("%s падает снова и снова (%d раза за час). Больше не перезапускаю — "
                       "загляните в журнал %s." % (title, len(rs), script.replace(".py", ".log")))
            continue
        ok = False if DRY else start_task(task)
        rs.append(now)
        log("restart %s -> %s" % (script, ok))
        notify("%s не работал — %s." % (title, "перезапустил" if ok else "перезапустить НЕ удалось"))


def check_brain(st):
    """Новые строки jarvis_brain.log: ищем ошибки входа в Claude."""
    try:
        size = os.path.getsize(BRAIN_LOG)
    except OSError:
        return
    pos = st.get("brain_pos", size)          # первый запуск — старое не трогаем
    if pos > size:
        pos = 0                              # журнал начали заново
    if size > pos:
        with open(BRAIN_LOG, "rb") as f:
            f.seek(pos); chunk = f.read().decode("utf-8", "replace")
        if AUTH_RX.search(chunk) and time.time() - st.get("auth_alert", 0) > 86400:
            st["auth_alert"] = time.time()
            log("claude auth error seen")
            notify("Claude не пускает Джарвиса — похоже, истёк вход. Выполните в PowerShell "
                   "«claude setup-token» и впишите токен в jarvis_secrets.env (CLAUDE_CODE_OAUTH_TOKEN=...).")
    st["brain_pos"] = size


def check_wake_mic(st):
    """Процесс жив, но микрофон не открывается (ошибки PortAudio подряд) — сообщить раз в 6 часов."""
    try:
        with open(os.path.join(HERE, "jarvis_wake.log"), "rb") as f:
            f.seek(0, 2); f.seek(max(0, f.tell() - 4000))
            tail = f.read().decode("utf-8", "replace").splitlines()[-10:]
    except OSError:
        return
    if len(tail) >= 10 and all("PortAudioError" in l for l in tail):
        if time.time() - st.get("mic_alert", 0) > 6 * 3600:
            st["mic_alert"] = time.time()
            log("wake mic error loop")
            notify("слово «Джарвис» не может открыть микрофон. Проверьте, не выключен ли микрофон "
                   "(кнопка на клавиатуре или значок у часов) и не занят ли он другой программой. "
                   "Если не помогло — перезагрузите компьютер.")
    else:
        st.pop("mic_alert", None)


def main():
    st = load_state()
    try:
        check_parts(st)
        check_brain(st)
        check_wake_mic(st)
    except Exception as e:
        log("error: %r" % e)
    st["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_state(st)


if __name__ == "__main__":
    main()
