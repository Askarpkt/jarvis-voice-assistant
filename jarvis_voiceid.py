"""Голосовой отпечаток владельца: запись образца и проверка «это мой голос?» (офлайн, Vosk speaker model).

Звук не сохраняется — только «отпечаток» (вектор чисел) в jarvis_voiceprint.json.
Запись образца:  python jarvis_voiceid.py enroll
"""
import array, json, math, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SPK_MODEL = os.path.join(HERE, "models", "vosk-model-spk-0.4")
ASR_MODEL = os.path.join(HERE, "models", "vosk-model-small-ru-0.22")
PRINT = os.path.join(HERE, "jarvis_voiceprint.json")
GAIN = 8

PHRASES = ["Джарвис", "Джарвис, открой ютуб", "Привет, Джарвис, как дела", "Джарвис, запусти телеграм",
           "Работа", "Джарвис, проверь пароль", "Сегодня хорошая погода", "Джарвис, заблокируй компьютер",
           "Открой калькулятор пожалуйста", "Джарвис, выключи компьютер через час"]


_level = 0.0


def amplify(data):
    """Автоусиление: тихий микрофон усиливаем (до GAIN раз), громкий — нет, чтобы звук не «хрипел» (перегруз).
    Уровень берём по недавним пикам и плавно забываем (~10 с), чтобы громкость не скакала."""
    global _level
    a = array.array("h", data)
    if not a:
        return data
    peak = max(max(a), -min(a))
    _level = max(peak, _level * 0.97)
    g = min(GAIN, max(1.0, 0.5 * 32767 / _level)) if _level > 0 else GAIN
    if g <= 1.01:
        return data
    return array.array("h", (max(-32768, min(32767, int(x * g))) for x in a)).tobytes()


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)); nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def load_print(kind="phrase"):
    """kind='phrase' — отпечаток по фразам (команды), kind='wake' — по короткому слову «Джарвис»."""
    try:
        with open(PRINT, encoding="utf-8-sig") as f:   # utf-8-sig: не ломаемся, если файл сохранён с BOM
            d = json.load(f)
        if kind == "wake" and "wake_vector" in d:
            return d["wake_vector"], d["wake_threshold"]
        return d["vector"], d["threshold"]
    except (OSError, ValueError, KeyError):
        return None, None


_spk = None


def spk_model():
    global _spk
    if _spk is None:
        from vosk import SpkModel
        _spk = SpkModel(SPK_MODEL)
    return _spk


def check_enabled():
    """VOICE_ID=on|off в jarvis_settings.env (по умолчанию off — отзываться на любой голос)."""
    try:
        with open(os.path.join(HERE, "jarvis_settings.env"), encoding="utf-8-sig") as f:
            for line in f:
                if line.strip().upper().startswith("VOICE_ID="):
                    return line.split("=", 1)[1].strip().lower() in ("on", "1", "yes", "да")
    except OSError:
        pass
    return False


def is_owner(spk_vector, kind="phrase"):
    """True — голос владельца (или проверка выключена/не настроена). Возвращает (ok, похожесть)."""
    if not check_enabled():
        return True, None
    ref, thr = load_print(kind)
    if ref is None or not spk_vector:
        return True, None
    sim = cosine(ref, spk_vector)
    return sim >= thr, sim


def vector_from_audio(pcm):
    from vosk import KaldiRecognizer, Model
    rec = KaldiRecognizer(Model(ASR_MODEL), 16000)
    rec.SetSpkModel(spk_model())
    rec.AcceptWaveform(pcm)
    r = json.loads(rec.FinalResult())
    return r.get("spk"), r.get("text", "")


def enroll():
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model, SetLogLevel
    SetLogLevel(-1)
    os.system("")  # цвета в консоли
    print("\n  ДЖАРВИС — запись образца вашего голоса\n  " + "─" * 44)
    print("  Говорите обычным голосом, в тихом месте, на своём обычном расстоянии от ноутбука.")
    print("  Звук не сохраняется — только «голосовой отпечаток» (набор чисел).\n")
    model = Model(ASR_MODEL); spk = spk_model()
    vecs = []
    for i, ph in enumerate(PHRASES, 1):
        input("  [%d/%d] Нажмите Enter и скажите:  «%s»" % (i, len(PHRASES), ph))
        rec = KaldiRecognizer(model, 16000); rec.SetSpkModel(spk)
        print("        🎙 говорите…", end="", flush=True)
        audio = sd.rec(int(3.5 * 16000), samplerate=16000, channels=1, dtype="int16"); sd.wait()
        rec.AcceptWaveform(amplify(audio.tobytes()))
        r = json.loads(rec.FinalResult())
        if r.get("spk"):
            vecs.append(r["spk"]); print("  ✓ услышал: %s" % (r.get("text") or "…"))
        else:
            print("  ✗ слишком тихо или коротко — эту фразу пропускаем")
    if len(vecs) < 5:
        print("\n  Мало удачных записей (%d). Запустите запись ещё раз в более тихом месте." % len(vecs))
        input("\n  Enter — закрыть"); return
    mean = [sum(v[k] for v in vecs) / len(vecs) for k in range(len(vecs[0]))]
    sims = sorted(cosine(mean, v) for v in vecs)
    # порог: чуть ниже самой «непохожей» из ваших собственных записей, но не ниже 0.45
    thr = round(max(0.45, sims[0] - 0.12), 3)
    with open(PRINT, "w", encoding="utf-8") as f:
        json.dump({"vector": mean, "threshold": thr, "samples": len(vecs),
                   "self_similarity": [round(s, 3) for s in sims], "created": time.strftime("%Y-%m-%d %H:%M")}, f)
    print("\n  ✅ Готово: %d записей. Ваша похожесть сама на себя: %.2f–%.2f. Порог: %.2f" % (len(vecs), sims[0], sims[-1], thr))
    print("  Теперь Джарвис будет отзываться только на ваш голос.")
    input("\n  Enter — закрыть")


def enroll_wake(target=10):
    """Образец именно короткого «Джарвис» — записывается тем же способом, каким слушает слушатель."""
    import queue
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model, SetLogLevel
    SetLogLevel(-1)
    os.system("")
    print("\n  ДЖАРВИС — образец слова «Джарвис»\n  " + "─" * 44)
    print("  Говорите «Джарвис» обычным голосом, как будете к нему обращаться,")
    print("  с паузой 2–3 секунды. Нужно %d удачных раз. Окно само скажет, когда хватит.\n" % target)
    model = Model(ASR_MODEL); spk = spk_model()
    rec = KaldiRecognizer(model, 16000); rec.SetSpkModel(spk)
    q = queue.Queue(); vecs = []
    with sd.RawInputStream(samplerate=16000, blocksize=4000, dtype="int16", channels=1,
                           callback=lambda d, *_: q.put(bytes(d))):
        print("  🎙 Слушаю… скажите «Джарвис»")
        while len(vecs) < target:
            if rec.AcceptWaveform(amplify(q.get())):
                r = json.loads(rec.Result()); text = r.get("text", "")
                if "джарвис" in text.split() and r.get("spk") and len(text.split()) <= 3:
                    vecs.append(r["spk"]); print("  ✓ %2d/%d  (%s)" % (len(vecs), target, text))
                elif text:
                    print("     не то слово: «%s» — ещё раз" % text)
                rec = KaldiRecognizer(model, 16000); rec.SetSpkModel(spk)
    mean = [sum(v[k] for v in vecs) / len(vecs) for k in range(len(vecs[0]))]
    sims = sorted(cosine(mean, v) for v in vecs)
    thr = round(max(0.30, sims[0] - 0.08), 3)      # ниже самого «непохожего» из ваших «Джарвис», но не ниже 0.30
    with open(PRINT, encoding="utf-8") as f:
        d = json.load(f)
    d.update({"wake_vector": mean, "wake_threshold": thr, "wake_samples": len(vecs),
              "wake_self_similarity": [round(s, 3) for s in sims]})
    with open(PRINT, "w", encoding="utf-8") as f:
        json.dump(d, f)
    print("\n  ✅ Готово. Похожесть ваших «Джарвис» друг на друга: %.2f–%.2f. Порог: %.2f" % (sims[0], sims[-1], thr))
    input("\n  Enter — закрыть")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "enroll":
        enroll()
    elif len(sys.argv) > 1 and sys.argv[1] == "enroll-wake":
        enroll_wake()
