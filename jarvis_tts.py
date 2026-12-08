"""Голос Джарвиса для ответов — Silero (офлайн). Модель: models\\silero\\v5_ru.pt.

Silero не читает цифры и латиницу, поэтому перед озвучкой текст «готовится»:
числа → слова (num2words), «+7» → «плюс семь», «18:30» → «восемнадцать тридцать», «%», «°», «₸», «$» → словами,
частые английские слова → по-русски, остальная латиница → русскими буквами.
Голос выбирается в jarvis_settings.env: VOICE=silero:eugene (или aidar, baya, kseniya, xenia; VOICE=piper — старый голос).
"""
import os, re

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "models", "silero", "v5_ru.pt")

WORDS = {  # как произносить частые английские слова
    "telegram": "телеграм", "youtube": "ютуб", "instagram": "инстаграм", "reels": "рилс", "claude": "клод",
    "google": "гугл", "iphone": "айфон", "apple": "эпл", "windows": "виндоус", "wi-fi": "вай-фай", "wifi": "вай-фай",
    "ok": "окей", "email": "имейл", "chatgpt": "чат джи пи ти", "ai": "эй ай", "pc": "пи си", "usb": "ю эс би",
    "macbook": "макбук", "studio": "студио", "tiktok": "тикток", "whatsapp": "вотсап", "zoom": "зум",
    "jarvis": "джарвис", "sir": "сэр", "online": "онлайн", "offline": "офлайн", "air": "эйр", "pro": "про",
}
LAT = {"a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к",
       "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
       "w": "в", "x": "кс", "y": "й", "z": "з"}
LAT2 = {"sh": "ш", "ch": "ч", "th": "т", "ph": "ф", "oo": "у", "ee": "и", "ck": "к", "kh": "х", "zh": "ж", "ya": "я", "yu": "ю"}
UNITS = {"%": "процентов", "°c": "градусов", "°": "градусов", "₸": "тенге", "тг": "тенге", "руб": "рублей",
         "$": "долларов", "€": "евро", "км": "километров", "кг": "килограммов", "гб": "гигабайт", "мб": "мегабайт"}


def _num(s):
    from num2words import num2words
    s = s.replace(" ", "").replace(" ", "")
    try:
        if "," in s or "." in s:
            whole, frac = re.split(r"[.,]", s, 1)
            return num2words(int(whole), lang="ru") + " и " + num2words(int(frac), lang="ru") if len(frac) > 2 \
                else num2words(float(whole + "." + frac), lang="ru")
        return num2words(int(s), lang="ru")
    except (ValueError, OverflowError):
        return s


def _latin(word):
    low = word.lower()
    if low in WORDS:
        return WORDS[low]
    out, i = "", 0
    while i < len(low):
        if low[i:i + 2] in LAT2:
            out += LAT2[low[i:i + 2]]; i += 2
        else:
            out += LAT.get(low[i], low[i]); i += 1
    return out


def normalize(t):
    t = re.sub(r"\$\s?(\d[\d\s.,]*)", r"\1 $", t)                                   # $100 → 100 $
    t = re.sub(r"(\d{1,3})((?:[  ]\d{3})+)(?!\d)", lambda m: m.group(1) + m.group(2).replace(" ", "").replace(" ", ""), t)
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", lambda m: _num(m.group(1)) + " " + ("ноль-ноль" if m.group(2) == "00" else _num(m.group(2))), t)
    t = re.sub(r"(?<![\w])[−–-]\s?(?=\d)", " минус ", t)
    t = re.sub(r"(?<![\w])\+\s?(?=\d)", " плюс ", t)
    t = re.sub(r"(\d[\d.,]*)\s?(%|°[cсCС]?|₸|\$|€|тг\b|руб\b|км\b|кг\b|гб\b|ГБ\b|мб\b|МБ\b)",
               lambda m: m.group(1) + " " + UNITS.get(m.group(2).lower().replace("с", "c"), m.group(2)), t)
    t = re.sub(r"\d+(?:[.,]\d+)?", lambda m: _num(m.group(0)), t)
    t = re.sub(r"[A-Za-z][A-Za-z'\-]*", lambda m: _latin(m.group(0)), t)
    return re.sub(r"\s{2,}", " ", t).strip()


def split_text(t, limit=700):
    """Silero не любит длинные куски — режем по предложениям."""
    parts, cur = [], ""
    for s in re.split(r"(?<=[.!?…])\s+", t):
        if len(cur) + len(s) > limit and cur:
            parts.append(cur); cur = ""
        cur = (cur + " " + s).strip()
        while len(cur) > limit:
            cut = cur.rfind(",", 0, limit)
            cut = cut if cut > 100 else limit
            parts.append(cur[:cut + 1]); cur = cur[cut + 1:].strip()
    if cur:
        parts.append(cur)
    return parts


class Silero:
    def __init__(self, speaker="eugene", sr=48000):
        import torch
        torch.set_num_threads(4)
        self.torch = torch
        self.m = torch.package.PackageImporter(MODEL).load_pickle("tts_models", "model")
        self.m.to("cpu")
        if speaker not in getattr(self.m, "speakers", [speaker]):
            speaker = "eugene"
        self.speaker, self.sr = speaker, sr
        self.synth("Да, сэр.")                     # «прогрев»: первая фраза у Silero медленнее

    def synth(self, text):
        """Текст → numpy int16 (без пауз в начале и конце) или None."""
        import numpy as np
        text = normalize(text)
        if not re.search(r"[а-яёА-ЯЁ]", text):
            return None
        pause = np.zeros(int(self.sr * 0.18), dtype=np.int16)
        chunks = []
        with self.torch.no_grad():
            for part in split_text(text):
                if not re.search(r"[а-яёА-ЯЁ]", part):
                    continue
                a = self.m.apply_tts(text=part, speaker=self.speaker, sample_rate=self.sr, put_accent=True, put_yo=True)
                chunks += [(a.numpy() * 32767).astype(np.int16), pause]
        return np.concatenate(chunks) if chunks else None
