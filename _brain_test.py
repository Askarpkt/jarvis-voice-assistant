import time, wave, os, sys, numpy as np
from faster_whisper import WhisperModel
here = sys.argv[1]; wav = os.path.join(here,"models","piper","test.wav")
with wave.open(wav) as w:
    sr = w.getframerate(); pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
# Piper даёт 22050 Гц, Whisper ждёт 16000 — простой ресэмплинг
idx = np.linspace(0, len(pcm) - 1, int(len(pcm) * 16000 / sr)); audio = np.interp(idx, np.arange(len(pcm)), pcm).astype(np.float32)
t=time.time(); m = WhisperModel("small", device="cpu", compute_type="int8", download_root=os.path.join(here,"models","whisper")); print("whisper load %.1fs" % (time.time()-t))
t=time.time(); segs,_ = m.transcribe(audio, language="ru", beam_size=1); print("stt %.1fs:" % (time.time()-t), " ".join(s.text for s in segs).strip())
