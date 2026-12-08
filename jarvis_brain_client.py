"""Быстрый «переходник» к постоянно загруженному «мозгу» (jarvis_brain.py --server).

Окно Джарвиса запускает jarvis_brain.py --embedded [--standby|--ask] как раньше. Если «мозг»-сервер уже
работает, этот модуль за доли секунды подключается к нему и просто пересылает: команду (ask/talk) — туда,
события (слушаю/думаю/ответ…) — обратно в окно. Тяжёлые модели заново не грузятся.
Если сервера нет или он занят — run() возвращает False, и jarvis_brain.py работает по-старому (грузит всё сам).
Только стандартная библиотека: никаких numpy/torch, чтобы запуск был мгновенным.
"""
import json, os, socket, sys

HERE = os.path.dirname(os.path.abspath(__file__))
INFO = os.path.join(HERE, "ai_work", "brain_server.json")


def _log(msg):
    try:
        import time
        with open(os.path.join(HERE, "jarvis_brain.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\tclient: " + msg + "\n")
    except OSError:
        pass


def run(argv):
    try:
        with open(INFO, encoding="utf-8") as f:
            info = json.load(f)
        s = socket.create_connection(("127.0.0.1", int(info["port"])), timeout=0.5)
    except (OSError, ValueError, KeyError):
        return False                                        # сервера нет — пусть грузится по-старому
    try:
        s.settimeout(3)
        s.sendall((info["token"] + "\n").encode())
        f = s.makefile("rb")
        first = f.readline()                                # сервер свободен → сразу шлёт {"state": "ready"}
        if not first:
            raise OSError("no ready")
    except OSError as e:
        _log("server busy or not answering (%r) — loading locally" % e)
        try:
            s.close()
        except OSError:
            pass
        return False
    out = sys.stdout
    if "--standby" in argv:
        out.write(first.decode("utf-8", "ignore")); out.flush()  # окно увидит «готов» сразу
        cmd = sys.stdin.readline().strip()                  # ждём, пока окно решит: ask / talk
        if cmd not in ("ask", "talk", "listen"):
            s.close(); return True
    else:
        cmd = "ask" if "--ask" in argv else "listen" if "--listen" in argv else "talk"
    s.settimeout(None)
    s.sendall((cmd + "\n").encode())
    for line in f:                                          # события разговора → окну
        try:
            out.write(line.decode("utf-8", "ignore")); out.flush()
        except (OSError, ValueError):
            break                                           # окно закрылось
    s.close()
    return True
