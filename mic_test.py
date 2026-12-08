"""Проверка микрофона: 12 с записи → уровни по секундам, шум и речь, что распознали Whisper и Vosk.
Запуск: python312\\python.exe mic_test.py   (результат и запись — voice_samples\\mic_test.wav)
"""
import json, os, site, sys, wave
HERE = os.path.dirname(os.path.abspath(__file__))
site.addsitedir(os.path.join(HERE, ".venv-brain", "Lib", "site-packages"))
import numpy as np, sounddevice as sd

SR, SEC = 16000, int(sys.argv[1]) if len(sys.argv) > 1 else 12
print("REC %d s — говорите…" % SEC, flush=True)
a = sd.rec(SEC * SR, samplerate=SR, channels=1, dtype="float32"); sd.wait()
a = a[:, 0]
with wave.open(os.path.join(HERE, "voice_samples", "mic_test.wav"), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes((np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes())

blocks = [float(np.sqrt(np.mean(a[i:i + SR // 10] ** 2))) for i in range(0, len(a), SR // 10)]
per_sec = [max(blocks[i:i + 10]) for i in range(0, len(blocks), 10)]
noise = float(np.percentile(blocks, 15)); speech = float(np.percentile(blocks, 95)); peak = float(np.max(np.abs(a)))
print("по секундам (макс. RMS):", " ".join("%.4f" % x for x in per_sec))
print("шум %.5f | речь %.5f | речь/шум %.1f раз | пик %.3f" % (noise, speech, speech / max(noise, 1e-6), peak))
print("порог Джарвиса сейчас: max(шум*5, 0.0015) = %.5f" % max(noise * 5, 0.0015))

from faster_whisper import WhisperModel
m = WhisperModel("small", device="cpu", compute_type="int8", download_root=os.path.join(HERE, "models", "whisper"))
x = (a / (peak or 1) * 0.9).astype(np.float32)
segs, _ = m.transcribe(x, language="ru", beam_size=1, vad_filter=True, initial_prompt="Джарвис, сэр.")
print("WHISPER:", " ".join(s.text for s in segs).strip())

from vosk import Model, KaldiRecognizer, SetLogLevel
SetLogLevel(-1)
r = KaldiRecognizer(Model(os.path.join(HERE, "models", "vosk-model-small-ru-0.22")), SR)
r.AcceptWaveform((np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes())
print("VOSK (как слышит слово активации):", json.loads(r.FinalResult()).get("text", ""))
