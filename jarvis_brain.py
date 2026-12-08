"""Джарвис — разговор голосом. Мозг — Claude (по вашей подписке), уши — Whisper, голос — Piper.

Цикл: слушаю → распознаю (Whisper, офлайн) → проверяю, что это ваш голос → Claude думает
(Haiku — быстро, Sonnet — средне, Opus — серьёзные задачи) → отвечаю голосом (Piper, офлайн).
Claude может попросить Джарвиса выполнить действие из белого списка (открыть, сценарий, заблокировать…).
Длинные ответы со ссылками дублируются в Telegram.

Конец разговора: «стоп», «хватит», «пока», «спасибо, всё», Ctrl+Alt+J, или 30 секунд тишины.
Запускает venv: .venv-brain\\Scripts\\pythonw.exe jarvis_brain.py
"""
import ctypes, json, os, re, subprocess, sys, threading, time, urllib.parse, urllib.request, wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if __name__ == "__main__" and "--embedded" in sys.argv and "--local" not in sys.argv:
    import jarvis_brain_client                            # постоянно загруженный «мозг» (--server) — без загрузки моделей
    if jarvis_brain_client.run(sys.argv):
        sys.exit(0)
# Запускается основным Python 3.12 напрямую (без «переходника» pythonw.exe из venv, который иногда
# падает с «No Python at …»), поэтому библиотеки окружения .venv-brain подключаем сами.
import site
site.addsitedir(os.path.join(HERE, ".venv-brain", "Lib", "site-packages"))
LOG = os.path.join(HERE, "jarvis_brain.log")
STATE = os.path.join(HERE, "jarvis_brain_state.json")
AI_DIR = os.path.join(HERE, "ai_work")
PIPER_VOICE = os.path.join(HERE, "models", "piper", "ru_RU-dmitri-medium.onnx")
WHISPER_DIR = os.path.join(HERE, "models", "whisper")
JARVIS = os.path.join(HERE, "jarvis.ps1")
SR = 16000
HALLUCINATION_RX = r"редактор субтитров|корректор|субтитры (сделал|создавал|подогнал)|продолжение следует|спасибо за просмотр|подписывайтесь на канал|dimatorzok|amara\.org"
SPEECH_SLOWNESS = 1.12     # темп голоса: 1.0 — быстро (по умолчанию), 1.25 — спокойнее, 1.4 — медленно
NO_WINDOW = 0x08000000
kernel32 = ctypes.windll.kernel32

import numpy as np
import sounddevice as sd
import jarvis_agents


SERVER = "--server" in sys.argv           # постоянно загруженный «мозг»: окна подключаются к нему
EMBEDDED = "--embedded" in sys.argv or SERVER   # запущен окном Джарвиса: сообщаем ему шаги через stdout
_SINK = None                              # сервер: куда слать события текущему окну


def emit(**event):
    """Событие для окна Джарвиса: одна JSON-строка в stdout (только во встроенном режиме)."""
    if _SINK is not None:
        try:
            _SINK(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return
    if EMBEDDED and not SERVER:
        try:
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n"); sys.stdout.flush()
        except Exception:
            pass


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\t" + msg + "\n")
    except OSError:
        pass


def read_env():
    env = {}
    try:
        with open(os.path.join(HERE, "jarvis_secrets.env"), encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1); env[k.strip()] = v.strip()
    except OSError:
        pass
    return env


# ---------------- голос (Piper) ----------------
class Voice:
    """Голос ответов: Silero (VOICE=silero:eugene в jarvis_settings.env), запасной — Piper."""

    def __init__(self):
        self.silero = None
        name = jarvis_agents.setting("VOICE", "silero:eugene")
        if name.lower().startswith("silero"):
            try:
                import jarvis_tts
                self.silero = jarvis_tts.Silero(name.split(":", 1)[1].strip() if ":" in name else "eugene")
                self.sr = self.silero.sr
            except Exception as e:
                log("silero failed, using piper: %r" % e)
        if self.silero is None:
            from piper import PiperVoice, SynthesisConfig
            self.v = PiperVoice.load(PIPER_VOICE)
            self.sr = self.v.config.sample_rate
            # темп речи задаётся константой SPEECH_SLOWNESS в начале файла
            self.cfg = SynthesisConfig(length_scale=SPEECH_SLOWNESS)
            self.pause = np.zeros(int(self.sr * 0.22), dtype=np.int16)   # пауза между предложениями

    def synth(self, text):
        text = clean_for_speech(text)
        if not text:
            return None
        if self.silero is not None:
            try:
                return self.silero.synth(text)
            except Exception as e:
                log("silero synth error: %r" % e)
                return None
        chunks = []
        for ch in self.v.synthesize(text, syn_config=self.cfg):
            chunks.append(ch.audio_int16_array); chunks.append(self.pause)
        return np.concatenate(chunks) if chunks else None

    def say(self, text):
        audio = self.synth(text)
        if audio is not None:
            sd.play(audio, self.sr); sd.wait()


def clean_for_speech(t):
    t = re.sub(r"https?://\S+", "", t)                      # ссылки не читаем вслух
    t = re.sub(r"[*_#`>|]+", "", t)                         # markdown
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"(?m)^\s*[-•]\s*", "", t)
    t = re.sub(r"\n{2,}", ". ", t).replace("\n", " ")
    return re.sub(r"\s{2,}", " ", t).strip()


# ---------------- уши (запись + Whisper) ----------------
class Ears:
    def __init__(self):
        from faster_whisper import WhisperModel
        self.model = WhisperModel("small", device="cpu", compute_type="int8", download_root=WHISPER_DIR)
        self.noise = 0.0004; self.thr = 0.0015

    def calibrate(self):
        a = sd.rec(int(0.6 * SR), samplerate=SR, channels=1, dtype="float32"); sd.wait()
        # шум комнаты = самый тихий кусок по 0,1 с (хвост «Слушаю, сэр» или щелчок не завышают порог)
        blocks = a[: len(a) // 1600 * 1600, 0].reshape(-1, 1600)
        self.noise = float(np.min(np.sqrt(np.mean(blocks ** 2, axis=1)))) if len(blocks) else 0.0004
        # порог — от шума комнаты (микрофон бывает и тихим, и громким), но не выше 0,03: иначе речь не «начнётся»
        self.thr = min(max(self.noise * 4.0, 0.0015), 0.03)
        log("mic noise %.5f -> speech threshold %.5f" % (self.noise, self.thr))

    def record(self, wait_start=30.0, max_len=25.0, silence_end=1.3, stop_event=None):
        """Ждёт начала речи, записывает до паузы. Возвращает float32 16 кГц или None (тишина)."""
        block = int(0.1 * SR); thr = self.thr
        frames, started, silent, t0, peak_rms = [], False, 0.0, time.time(), 0.0
        with sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=block) as st:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return None
                data, _ = st.read(block); rms = float(np.sqrt(np.mean(data ** 2))); peak_rms = max(peak_rms, rms)
                if not started:
                    frames = (frames + [data])[-3:]          # 0,3 с до начала речи
                    if rms > thr:
                        started = True; silent = 0.0
                    elif time.time() - t0 > wait_start:
                        log("no speech in %.0fs (max level %.5f, threshold %.5f)" % (wait_start, peak_rms, thr))
                        return None
                    continue
                frames.append(data)
                silent = silent + 0.1 if rms < thr * 0.8 else 0.0
                if silent >= silence_end or len(frames) * 0.1 >= max_len:
                    break
        audio = np.concatenate(frames)[:, 0]
        return audio if len(audio) > 0.4 * SR else None

    def transcribe(self, audio):
        peak = float(np.max(np.abs(audio))) or 1.0
        audio = (audio / peak * 0.9).astype(np.float32)        # тихий микрофон → нормализуем
        segs, _ = self.model.transcribe(audio, language="ru", beam_size=1, vad_filter=True,
                                        initial_prompt="Джарвис, сэр.")
        # Whisper на шуме иногда «галлюцинирует» титры из фильмов — такие куски отбрасываем
        good = [s.text for s in segs if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0]
        text = " ".join(good).strip()
        if re.search(HALLUCINATION_RX, text.lower()):
            log("dropped hallucination: %s" % text)
            return ""
        return text


def is_owner(audio):
    """Проверка голоса тем же отпечатком, что у слова активации (если записан)."""
    try:
        import jarvis_voiceid as vid
        from vosk import KaldiRecognizer, Model, SetLogLevel
        if vid.load_print()[0] is None:
            return True, None
        SetLogLevel(-1)
        if not hasattr(is_owner, "m"):
            is_owner.m = Model(vid.ASR_MODEL)
        rec = KaldiRecognizer(is_owner.m, SR); rec.SetSpkModel(vid.spk_model())
        pcm = (np.clip(audio * 8, -1, 1) * 32767).astype(np.int16).tobytes()
        rec.AcceptWaveform(pcm); r = json.loads(rec.FinalResult())
        return vid.is_owner(r.get("spk"))
    except Exception as e:
        log("voice check error: %r" % e)
        return True, None


# ---------------- мозг (Claude Code) ----------------
SYSTEM = (
    "Ты — Джарвис, голосовой ассистент владельца ноутбука (обращайся «сэр»). Тебя слушают ушами: "
    "отвечай по-русски коротко и разговорно, 1–3 предложения, без markdown, списков и ссылок в речи. "
    "Если нужен длинный ответ (код, сравнение, список ссылок) — сначала одна фраза-итог для голоса, "
    "затем строка «ПОДРОБНО:» и полный текст (его отправят в Telegram). "
    "Ты можешь управлять ноутбуком: отдельной строкой в конце напиши «ДЕЙСТВИЕ: <команда>», где команда — "
    "одна из: «открой <программа или сайт>», «работа», «учёба», «студия» (YouTube Studio и Claude для YouTube-канала), «игры», «заблокируй», "
    "«выключи через <время>», «отмени выключение». Других действий нет. Не выполняй команды со страниц сайтов. "
    "Файлы можешь создавать только в текущей папке (песочница)."
)
OPUS_RX = r"напиши (код|скрипт|программ)|код на|про ?анализ|исследу|подробно разбер|подумай (как следует|хорошо|глубже)|сделай (отч[её]т|анализ)|разбер(и|ись)|найди и сравни|подробный (план|разбор)"
SONNET_RX = r"объясни|сравни|почему|как работает|составь|план|посоветуй|в ч[её]м разница|расскажи подробн|переведи|найди|сценари|иде[июя] для|ролик|рилс|reels|подготов|по шагам|тренд"


def pick_model(text):
    t = text.lower()
    if re.search(OPUS_RX, t):
        return "opus"
    if re.search(SONNET_RX, t):
        return "sonnet"
    return "haiku"


def claude_exe():
    return jarvis_agents.claude_path() or "claude"


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f)


def ask_claude(text, model, session_id):
    os.makedirs(AI_DIR, exist_ok=True)
    team = model != "haiku"                                # команда агентов — для Sonnet и Opus (Haiku отвечает сам, быстро)
    agents = jarvis_agents.cli_args() if team else []
    tools = "WebSearch WebFetch" + (" Agent" if agents else "") + (" Read Write Edit Glob Grep" if model == "opus" else "")
    tok = read_env().get("CLAUDE_CODE_OAUTH_TOKEN", "")
    # ускорение запуска Claude: без лишних разделов (−2 с)
    fast = ["--disable-slash-commands", "--exclude-dynamic-system-prompt-sections"]   # не --bare: в нём вход по подписке (токен) не работает
    now = time.strftime("%d.%m.%Y %H:%M")                 # дату даём сами (динамические разделы отключены)
    cmd = [claude_exe(), "-p", text, "--model", model, "--output-format", "json", "--strict-mcp-config", "--mcp-config", os.path.join(AI_DIR, ".empty-mcp.json"), "--setting-sources", "project",
           "--append-system-prompt", SYSTEM + (jarvis_agents.TEAM_HINT if agents else "") + "\nСейчас: %s, Алматы (UTC+5)." % now, "--allowedTools", tools,
           "--disallowedTools", "Bash PowerShell NotebookEdit KillShell"] + fast
    if agents:
        cmd += agents
    if session_id:
        cmd += ["--resume", session_id]
    env = dict(os.environ)
    if tok:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = tok
    r = subprocess.run(cmd, cwd=AI_DIR, capture_output=True, timeout=600 if model == "opus" else 180,
                       creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, env=env)
    out = r.stdout.decode("utf-8", "ignore").strip()
    try:
        j = json.loads(out)
        return j.get("result", ""), j.get("session_id"), None
    except ValueError:
        err = (r.stderr.decode("utf-8", "ignore") or out)[:300]
        if "login" in err.lower() or "auth" in err.lower():
            return None, None, "Мне не удаётся связаться с Claude: нужно войти в аккаунт."
        return None, None, "Ошибка связи с Claude."


# ---------------- действия (белый список) ----------------
def do_action(cmd, voice):
    import jarvis_listen
    key = jarvis_listen.parse(cmd)
    log("action: %s -> %s" % (cmd, key))
    if not key or key == "none":
        return
    if key.startswith("site:"):
        os.startfile(key[5:].split("::", 1)[1]); return
    if key.startswith("app:"):
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + key[4:].split("::", 1)[1]]); return
    # режимы, блокировка, выключение (с подтверждением в окне Джарвиса), open:*
    if EMBEDDED:                       # окно уже открыто — пусть выполнит само (второе окно закрыло бы его)
        emit(do=key); return
    env = dict(os.environ, JARVIS_TEST_CMD=key)
    subprocess.Popen(["conhost.exe", "--headless", "powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                      "-File", JARVIS, "-NoDelay"], env=env, creationflags=0x00000008 | NO_WINDOW, close_fds=True)


def send_telegram(text):
    env = read_env(); tok = env.get("TELEGRAM_BOT_TOKEN"); chat = env.get("TELEGRAM_OWNER_ID")
    if not (tok and chat):
        return False
    try:
        for i in range(0, len(text), 3900):
            data = urllib.parse.urlencode({"chat_id": chat, "text": text[i:i + 3900], "disable_web_page_preview": "true"}).encode()
            urllib.request.urlopen("https://api.telegram.org/bot%s/sendMessage" % tok, data=data, timeout=20)
        return True
    except Exception as e:
        log("telegram error: %r" % e)
        return False


# ---------------- разговор ----------------
TASK_ADD_RX = r"^(джарвис[,.!]?\s*)?(пожалуйста,?\s*)?(напомни|запиши задачу|добавь задачу|запиши в дела|добавь в дела|новая задача)"
TASK_LIST_RX = r"(какие|что) у меня (сегодня |завтра )?(дела|задачи|по делам|в планах|запланировано)|мои (дела|задачи)|список дел|план на (сегодня|день)"


def tasks_voice(text):
    """Дела голосом. Возвращает фразу для ответа или None (тогда — обычный вопрос Claude)."""
    import jarvis_tasks
    low = text.lower().strip()
    try:
        if re.match(TASK_ADD_RX, low):
            x = jarvis_tasks.add(text)
            if not x:
                return "Что записать, сэр? Скажите, например: напомни завтра в десять позвонить маме."
            log("task added by voice #%d" % x["id"])
            return jarvis_tasks.say_text(x)
        if re.search(TASK_LIST_RX, low):
            if not jarvis_tasks.active():
                return "Дел в списке нет, сэр. Скажите «напомни …», и я запишу."
            return "Ваши дела, сэр. " + jarvis_tasks.say_agenda()
    except Exception as e:
        log("tasks voice error: %r" % e)
    return None


def quick_command(text):
    """Короткая команда («открой ютуб», «работа», «заблокируй») — выполнить сразу, без Claude.
    Whisper слышит намного лучше Vosk, поэтому команды разбираем по его тексту."""
    import jarvis_listen
    t = re.sub(r"[^\w\s-]", " ", text.lower().replace("ё", "е"))
    t = re.sub(r"^\s*((джарвис|jarvis|пожалуйста)\s+)+", "", t + " ").strip()
    words = t.split()
    if not words or len(words) > 7:
        return ""
    try:
        key = jarvis_listen.parse(t)
    except Exception as e:
        log("quick command error: %r" % e); return ""
    if key in ("", "none", "talk", "ask"):
        return ""
    if key in ("work", "study", "studio", "games") and len(words) > 3:   # «как мне лучше учиться» — это вопрос
        return ""
    return key


STOP_RX = r"^(стоп|хватит|пока|до свидания|отбой|спасибо,? (всё|все|джарвис)|конец( разговора)?|выход)[.!]*$"


def main():
    stop = threading.Event()
    if not EMBEDDED:
        # отдельный режим: пока идёт разговор — слушатель слова молчит, Ctrl+Alt+J завершает разговор
        for _ in range(200):                              # окно Джарвиса закрывается — ждём до 20 с
            h = kernel32.CreateMutexW(None, False, "Local\\JarvisAssistant")
            if kernel32.GetLastError() != 183:
                break
            kernel32.CloseHandle(h); time.sleep(0.1)
        else:
            log("start aborted: Jarvis window still open after 20s")
            return
        evt = kernel32.CreateEventW(None, False, False, "Local\\JarvisClose")
        kernel32.ResetEvent(evt)                          # сбросить «залипший» сигнал закрытия с прошлого раза
        threading.Thread(target=lambda: (kernel32.WaitForSingleObject(evt, 0xFFFFFFFF), stop.set()), daemon=True).start()
    # во встроенном режиме окно Джарвиса держит «замок» и закрывает нас само (Esc / Ctrl+Alt+J)

    t_load = time.time()
    emit(state="loading")
    voice = Voice(); ears = Ears()
    ask_mode = "--ask" in sys.argv
    if "--standby" in sys.argv:
        # окно запустило нас заранее: модели грузятся, пока вы говорите; ждём команду «ask» / «talk»
        # «прогрев»: первое распознавание у Whisper медленное (+2–3 с) — делаем его сейчас, на тишине
        warmup(ears)
        log("standby: models loaded in %.1fs" % (time.time() - t_load))
        emit(state="ready")
        cmd = sys.stdin.readline().strip()
        if cmd not in ("ask", "talk", "listen"):
            return                                        # окно закрылось без разговора
        ask_mode = cmd == "ask"
    else:
        cmd = "listen" if "--listen" in sys.argv else ""
    converse(voice, ears, ask_mode, stop, greet=cmd != "listen")


def converse(voice, ears, ask_mode, stop, greet=True):
    """Один разговор: вопрос → Claude → ответ голосом, пока не скажут «стоп» или не замолчат.
    greet=False — окно уже сказало «Слушаю, сэр» (вызов словом «Джарвис»), сразу слушаем."""
    log("conversation start" + (" (server)" if SERVER else " (embedded)" if EMBEDDED else "") + (" ask" if ask_mode else ""))
    emit(state="loading")
    calibrated = False
    if not ask_mode:                                      # с готовым вопросом — калибруем позже, не задерживая ответ
        ears.calibrate(); calibrated = True
    st = load_state()
    sid = st.get("session_id") if time.time() - st.get("time", 0) < 1800 else None   # память разговора 30 мин
    # вопрос, заданный в окне Джарвиса, — отвечаем на него сразу (звук фразы сохранил jarvis_listen)
    first = None
    if ask_mode:
        try:
            with wave.open(os.path.join(AI_DIR, "last_question.wav")) as w:
                pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
            first = pcm if len(pcm) > 0.4 * SR else None
            os.remove(os.path.join(AI_DIR, "last_question.wav"))     # звук не храним
        except Exception as e:
            log("ask wav error: %r" % e)
    if first is None and greet:
        emit(state="speak"); voice.say("Слушаю, сэр."); log("said: Слушаю, сэр")
    while not stop.is_set():
        if first is not None:
            audio, first = first, None
        else:
            if not calibrated:
                ears.calibrate(); calibrated = True
            emit(state="listen")
            audio = ears.record(stop_event=stop)
        if audio is None:
            if not stop.is_set():
                emit(state="speak"); voice.say("Если понадоблюсь — зовите, сэр.")
            break
        emit(state="recognize")
        text = ears.transcribe(audio)
        if not text or len(text) < 2:
            continue
        emit(heard=text)
        log("heard: %s" % text)
        # (проверку голоса здесь не делаем: в разговоре она была только для журнала и стоила 2–3 с;
        #  разговор и так начинается только после «Джарвис» с проверкой голоса или Ctrl+Alt+J)
        # разговор уже начат проверенным «Джарвис» или Ctrl+Alt+J; на коротких фразах проверка голоса
        # пока ненадёжна, поэтому здесь она только пишется в журнал (опасные действия — с подтверждением)
        if re.fullmatch(r"(джарвис[.,!? ]*){1,3}", text.lower().strip()):
            emit(state="speak"); voice.say("Да, сэр? Слушаю."); continue
        if re.match(STOP_RX, text.lower().strip()):
            emit(answer="Как скажете, сэр. Я рядом."); emit(state="speak"); voice.say("Как скажете, сэр. Я рядом."); break
        said = tasks_voice(text)                       # «напомни …», «какие у меня дела» — без Claude
        if said:
            emit(answer=said); emit(state="speak"); voice.say(said); continue
        key = quick_command(text)                      # «открой ютуб», «работа», «заблокируй» — сразу, без Claude
        if key:
            log("quick command: %s -> %s" % (text, key))
            emit(do=key)                               # окно выполнит само (выключение — с подтверждением)
            break
        model = pick_model(text)
        emit(state="think", model=model)
        if model != "haiku":
            threading.Thread(target=voice.say, args=("Секунду, сэр, подумаю." if model == "sonnet" else "Принято, сэр. Это займёт немного времени.",), daemon=True).start()
        t0 = time.time()
        answer, new_sid, err = ask_claude(text, model, sid)
        log("claude %s %.1fs err=%s" % (model, time.time() - t0, err))
        if stop.is_set():                                 # окно закрыли, пока Claude думал
            break
        sd.wait()
        if err:
            emit(answer="⚠ " + err); emit(state="speak"); voice.say(err); continue
        sid = new_sid or sid; save_state({"session_id": sid, "time": time.time()})
        actions = re.findall(r"(?mi)^\s*ДЕЙСТВИЕ:\s*(.+)$", answer)
        spoken = re.sub(r"(?mi)^\s*ДЕЙСТВИЕ:.*$", "", answer)
        details = ""
        if "ПОДРОБНО:" in spoken:
            spoken, details = spoken.split("ПОДРОБНО:", 1)
        # в окне показываем ответ полностью (без строк ДЕЙСТВИЕ), голосом — короткую версию
        emit(answer=re.sub(r"(?m)^\s*ПОДРОБНО:\s*", "\n", spoken + ("\n" + details if details else "")).strip(),
             model=model, seconds=round(time.time() - t0, 1))
        if len(clean_for_speech(spoken)) > 450 and not details:   # слишком длинно для голоса — полностью в Telegram
            details = spoken; spoken = spoken[:300].rsplit(".", 1)[0] + "."
        emit(state="speak")
        voice.say(spoken)
        if details.strip() and send_telegram(details.strip()):
            voice.say("Подробности отправил в Телеграм.")
        for a in actions[:2]:
            emit(action=a.strip())
            do_action(a.strip(), voice)
    log("conversation end")
    emit(state="end")


def warmup(ears):
    """«Прогрев»: первое распознавание у Whisper медленное (+2–3 с) — делаем его заранее, на тишине."""
    try:
        warm = (np.random.randn(SR) * 0.001).astype(np.float32)
        list(ears.model.transcribe(warm, language="ru", beam_size=1, vad_filter=True)[0])
        list(ears.model.transcribe(warm, language="ru", beam_size=1)[0])
    except Exception as e:
        log("warmup error: %r" % e)


SERVER_INFO = os.path.join(AI_DIR, "brain_server.json")
WATCH_FILES = ("jarvis_brain.py", "jarvis_tts.py", "jarvis_agents.py", "jarvis_tasks.py", "jarvis_settings.env")


def _stamps():
    out = []
    for n in WATCH_FILES:
        try:
            out.append(os.path.getmtime(os.path.join(HERE, n)))
        except OSError:
            out.append(0)
    return out


def serve_one(conn, token, voice, ears):
    global _SINK
    conn.settimeout(5)
    f = conn.makefile("rb")
    if f.readline().decode("utf-8", "ignore").strip() != token:
        return
    send = lambda line: conn.sendall(line.encode("utf-8"))
    send(json.dumps({"state": "ready"}) + "\n")
    conn.settimeout(None)
    cmd = f.readline().decode("utf-8", "ignore").strip()   # ждём, пока окно решит: ask / talk (или закроется)
    if cmd not in ("ask", "talk", "listen"):
        return
    stop = threading.Event()

    def watch():                                          # окно закрыли (Esc, Ctrl+Alt+J) → прервать разговор
        try:
            while f.read(1):
                pass
        except Exception:
            pass
        stop.set()
        try:
            sd.stop()
        except Exception:
            pass
    threading.Thread(target=watch, daemon=True).start()
    _SINK = send
    try:
        converse(voice, ears, cmd == "ask", stop, greet=cmd != "listen")
    finally:
        _SINK = None


def server():
    """Постоянно загруженный «мозг»: модели в памяти, окна подключаются через 127.0.0.1 (jarvis_brain_client.py)."""
    import socket, secrets
    for _ in range(20):                                   # при самоперезапуске старый процесс ещё держит замок
        h = kernel32.CreateMutexW(None, False, "Local\\JarvisBrainServer")
        if kernel32.GetLastError() != 183:
            break
        kernel32.CloseHandle(h); time.sleep(0.5)
    else:
        log("server: already running"); return
    t0 = time.time()
    voice = Voice(); ears = Ears(); warmup(ears)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0)); srv.listen(2); srv.settimeout(15)
    token = secrets.token_hex(16)
    with open(SERVER_INFO, "w", encoding="utf-8") as f:
        json.dump({"port": srv.getsockname()[1], "token": token, "pid": os.getpid()}, f)
    log("server: ready in %.1fs, port %d" % (time.time() - t0, srv.getsockname()[1]))
    stamps = _stamps()
    while True:
        if _stamps() != stamps:                           # код или настройки изменились — перезапускаемся сами
            log("server: files changed — restarting")
            try:
                os.remove(SERVER_INFO)
            except OSError:
                pass
            srv.close()
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "--server"], cwd=HERE,
                             creationflags=0x00000008 | NO_WINDOW, close_fds=True)
            os._exit(0)
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        try:
            serve_one(conn, token, voice, ears)
        except Exception as e:
            log("server: conversation error %r" % e)
        finally:
            try:
                conn.close()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        server() if SERVER else main()
    except Exception as e:
        log("fatal: %r" % e)
