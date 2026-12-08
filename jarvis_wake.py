"""Фоновый слушатель слова «Джарвис» (офлайн, Vosk).

Постоянно слушает микрофон, но распознаёт ТОЛЬКО слово «джарвис» (всё остальное
модель отбрасывает как [unk]). Услышал — запускает Джарвиса в быстром режиме.
Пока окно Джарвиса открыто, слушатель молчит, чтобы не мешать ему слушать команду.
Звук никуда не отправляется: всё распознаётся на этом компьютере.

Запуск без окна: pythonw jarvis_wake.py   (автозапуск — задача «Джарвис — слово активации»)
"""
import array, ctypes, json, os, queue, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
MODEL = os.path.join(HERE, "models", "vosk-model-small-ru-0.22")
JARVIS = os.path.join(HERE, "jarvis.ps1")
LOG = os.path.join(HERE, "jarvis_wake.log")
GAIN = 8                  # встроенный микрофон тихий — тот же усилитель, что у Джарвиса
COOLDOWN = 4.0            # сек после запуска, чтобы не сработать дважды
MIN_CONF = 0.85           # минимальная уверенность модели в слове

kernel32 = ctypes.windll.kernel32
SYNCHRONIZE = 0x00100000


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\t" + msg + "\n")
    except OSError:
        pass


def mutex_exists(name):
    h = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
    if h:
        kernel32.CloseHandle(h)
        return True
    return False


def launch_jarvis():
    cmd = ["conhost.exe", "--headless", "powershell.exe", "-NoProfile", "-STA",
           "-ExecutionPolicy", "Bypass", "-File", JARVIS, "-NoDelay", "-Quick"]
    flags = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED | NEW_PROCESS_GROUP | NO_WINDOW
    subprocess.Popen(cmd, creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def amplify(data):
    import jarvis_voiceid                            # автоусиление без перегруза (общее с командами)
    return jarvis_voiceid.amplify(data)


MAX_WORDS = 4             # «Джарвис» или «Джарвис, открой ютуб» — да; длинная речь из видео с этим словом — нет
SOUNDALIKES = {"норрис", "сервис", "джервис", "дарвис", "чарвис", "чарльз", "дарвин"}   # по журналу диагностики
AFTER_CLOSE_PAUSE = 6.0   # сек тишины после закрытия окна, чтобы не «услышать» самого себя


def heard_wake(result_json):
    """Распознавание по ВСЕМУ словарю: срабатываем, только если модель реально выбрала слово
    «джарвис» среди десятков тысяч слов, уверенно, и фраза короткая."""
    r = json.loads(result_json)
    words = r.get("result", [])
    for w in words:
        if w.get("word") == "джарвис" and w.get("conf", 0) >= MIN_CONF and len(words) <= MAX_WORDS:
            return True, w.get("conf", 0), r.get("text", ""), r.get("spk")
    # как модель иногда слышит ваше «Джарвис» — принимаем ТОЛЬКО если это одно слово (дальше всё равно проверка голоса)
    if 1 <= len(words) <= 2 and words[0].get("word") in SOUNDALIKES:
        return True, words[0].get("conf", 0), r.get("text", ""), r.get("spk")
    return False, 0, r.get("text", ""), r.get("spk")


def run():
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model, SetLogLevel
    SetLogLevel(-1)
    model = Model(MODEL)

    import jarvis_voiceid as vid                     # проверка «это голос владельца?»
    spk = vid.spk_model() if os.path.isdir(vid.SPK_MODEL) else None

    def new_rec():
        rec = KaldiRecognizer(model, 16000)          # без ограничения словаря — так ложных срабатываний почти нет
        rec.SetWords(True)
        if spk:
            rec.SetSpkModel(spk)
        return rec

    rec = new_rec()
    q = queue.Queue()
    last = 0.0
    closed_at = 0.0
    with sd.RawInputStream(samplerate=16000, blocksize=4000, dtype="int16", channels=1,
                           callback=lambda d, *_: q.put(bytes(d))):
        log("listening on: " + str(sd.query_devices(kind="input")["name"]))
        while True:
            data = q.get()
            if mutex_exists("Local\\JarvisAssistant"):      # Джарвис открыт — не мешаем
                closed_at = time.time()
                if q.qsize() == 0:
                    rec = new_rec()
                continue
            if time.time() - closed_at < AFTER_CLOSE_PAUSE:  # только что закрылся — пропускаем хвост его речи
                continue
            if rec.AcceptWaveform(amplify(data)):
                ok, conf, text, spk_vec = heard_wake(rec.Result())
                if "джарв" in text and not ok:
                    log("ignored (conf %.2f): %s" % (conf, text))
                elif text and os.path.exists(os.path.join(HERE, "wake_debug.flag")):
                    log("short: %s" % text)          # диагностика: за что модель принимает «Джарвис»
                if ok:
                    owner, sim = vid.is_owner(spk_vec, "wake")
                    if not owner:                    # слово верное, но голос чужой — молчим
                        log("foreign voice (similarity %.2f) — ignored | heard: %s" % (sim, text))
                        rec = new_rec(); continue
                    if sim is not None:
                        log("owner voice similarity %.2f" % sim)
                if ok and time.time() - last > COOLDOWN:
                    last = time.time()
                    log("wake word (conf %.2f) -> launching Jarvis | heard: %s" % (conf, text))
                    launch_jarvis()
                    rec = new_rec()


def main():
    # только один экземпляр слушателя
    kernel32.CreateMutexW(None, False, "Local\\JarvisWakeWord")
    if kernel32.GetLastError() == 183:   # ERROR_ALREADY_EXISTS
        return
    log("start")
    while True:                          # микрофон отключили/сменили наушники — перезапуск
        try:
            run()
        except Exception as e:
            log("error: %r — restart in 5 s" % (e,))
            time.sleep(5)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print(heard_wake(json.dumps({"result": [{"word": "джарвис", "conf": 0.9}]})))
    else:
        main()
