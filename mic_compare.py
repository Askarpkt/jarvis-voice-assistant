"""Сравнить входы микрофона: по 4 с с каждого, пока человек считает вслух. Показывает громкость речи и шума."""
import os, site, time
HERE = os.path.dirname(os.path.abspath(__file__))
site.addsitedir(os.path.join(HERE, ".venv-brain", "Lib", "site-packages"))
import numpy as np, sounddevice as sd

time.sleep(5)
print("REC — считайте вслух…", flush=True)
for idx in (1, 9, 15, 10):
    d = sd.query_devices(idx); api = sd.query_hostapis(d["hostapi"])["name"]
    sr = int(d["default_samplerate"])
    try:
        a = sd.rec(4 * sr, samplerate=sr, channels=1, dtype="float32", device=idx); sd.wait(); a = a[:, 0]
        b = [float(np.sqrt(np.mean(a[i:i + sr // 10] ** 2))) for i in range(0, len(a), sr // 10)]
        print("%2d %-22s %-45s речь %.4f  шум %.4f  пик %.3f" % (idx, api[:22], d["name"][:45],
              np.percentile(b, 95), np.percentile(b, 15), np.max(np.abs(a))), flush=True)
    except Exception as e:
        print("%2d %-22s %-45s ошибка: %s" % (idx, api[:22], d["name"][:45], str(e)[:60]), flush=True)
