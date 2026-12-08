"""Образцы голоса eugene (Silero) в разных настройках — чтобы подобрать звучание «под Джарвиса».
Запуск: python312\\python.exe make_voice_samples.py  → файлы в папке voice_samples\\
"""
import os, site, time, wave
HERE = os.path.dirname(os.path.abspath(__file__))
site.addsitedir(os.path.join(HERE, ".venv-brain", "Lib", "site-packages"))
import numpy as np
import torch

TEXT = ("Сэр, завтра в Алматы будет облачно, около плюс семи днём и минус пяти ночью. "
        "Возможен небольшой снег, так что тёплая куртка не помешает. Подробности отправил в Телеграм.")
OUT = os.path.join(HERE, "voice_samples")
os.makedirs(OUT, exist_ok=True)
torch.set_num_threads(4)


def save(name, audio, sr=48000):
    with wave.open(os.path.join(OUT, name + ".wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((audio.numpy() * 32767).astype(np.int16).tobytes())


def load(ver):
    m = torch.package.PackageImporter(os.path.join(HERE, "models", "silero", ver + ".pt")).load_pickle("tts_models", "model")
    m.to("cpu"); return m


variants = [  # (файл, модель, голос, тон, темп)
    ("1_v4_eugene_obychny", "v4_ru", "eugene", None, None),
    ("2_v5_eugene_obychny", "v5_ru", "eugene", None, None),
    ("3_v5_eugene_nizhe", "v5_ru", "eugene", "low", None),
    ("4_v5_eugene_nizhe_spokoinee", "v5_ru", "eugene", "low", "slow"),
    ("5_v5_eugene_sovsem_nizko", "v5_ru", "eugene", "x-low", "slow"),
    ("6_v5_aidar_nizhe", "v5_ru", "aidar", "low", None),
]
models = {}
for name, ver, spk, pitch, rate in variants:
    m = models.setdefault(ver, load(ver))
    t = time.time()
    if pitch or rate:
        attrs = (' pitch="%s"' % pitch if pitch else "") + (' rate="%s"' % rate if rate else "")
        a = m.apply_tts(ssml_text="<speak><prosody%s>%s</prosody></speak>" % (attrs, TEXT), speaker=spk, sample_rate=48000)
    else:
        a = m.apply_tts(text=TEXT, speaker=spk, sample_rate=48000, put_accent=True, put_yo=True)
    save(name, a)
    print("%-30s %.1fs" % (name, time.time() - t))
