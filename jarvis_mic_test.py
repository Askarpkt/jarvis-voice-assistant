"""Диагностика микрофона: после сигнала слушает 10 секунд,
печатает устройство, громкость и всё, что услышал (без ограничения словаря)."""
import array, json, os, queue, time, winsound

import sounddevice as sd
from vosk import KaldiRecognizer, Model, SetLogLevel

SetLogLevel(-1)
GAIN = 8
MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "vosk-model-small-ru-0.22")

dev = sd.query_devices(kind="input")
print("device:", dev["name"], "| default rate:", dev["default_samplerate"])
rec = KaldiRecognizer(Model(MODEL), 16000)
q = queue.Queue()
winsound.Beep(880, 300)
peaks, texts = [], []
with sd.RawInputStream(samplerate=16000, blocksize=8000, dtype="int16", channels=1,
                       callback=lambda d, *_: q.put(bytes(d))):
    end = time.time() + 10
    while time.time() < end:
        try:
            data = q.get(timeout=0.5)
        except queue.Empty:
            continue
        a = array.array("h", data)
        a = array.array("h", (max(-32768, min(32767, x * GAIN)) for x in a))
        data = a.tobytes()
        peaks.append(max(abs(x) for x in a) if a else 0)
        if rec.AcceptWaveform(data):
            t = json.loads(rec.Result()).get("text", "")
            if t:
                texts.append(t)
winsound.Beep(440, 300)
t = json.loads(rec.FinalResult()).get("text", "")
if t:
    texts.append(t)
print("peak levels (0..32767):", peaks)
print("heard:", texts)
