"""Команда агентов Джарвиса.

Агенты лежат в папке agents\\ — по одному .md-файлу на агента (шапка name/description/tools/model + инструкция).
Чтобы добавить агента — положите туда новый .md-файл. Перед каждым вызовом Claude они собираются
в ai_work\\.agents.json и передаются флагом --agents (работает и в быстром режиме --bare).
"""
import glob, json, os

HERE = os.path.dirname(os.path.abspath(__file__))
AGENTS_DIR = os.path.join(HERE, "agents")
OUT = os.path.join(HERE, "ai_work", ".agents.json")
SETTINGS = os.path.join(HERE, "ai_work", ".jarvis-settings.json")

# какие инструменты агентам можно давать в принципе (без файлов и команд)
SAFE_TOOLS = {"WebSearch", "WebFetch"}


def _parse(path):
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    if not text.startswith("---"):
        return None, None
    head, _, body = text[3:].partition("\n---")
    meta = {}
    for line in head.strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    name = meta.get("name") or os.path.splitext(os.path.basename(path))[0]
    spec = {"description": meta.get("description", ""), "prompt": body.strip()}
    tools = [t.strip() for t in meta.get("tools", "").split(",") if t.strip() in SAFE_TOOLS]
    spec["tools"] = tools
    if meta.get("model"):
        spec["model"] = meta["model"]
    return name, spec


def claude_path():
    """Путь к claude.exe. Не claude.cmd: cmd.exe обрезает команду на переносе строки и портит «%»,
    из-за этого терялись флаги после системной подсказки (разрешения, агенты)."""
    npm = os.path.join(os.environ.get("APPDATA", ""), "npm")
    exe = os.path.join(npm, "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe")
    if os.path.exists(exe):
        return exe
    cmd = os.path.join(npm, "claude.cmd")
    return cmd if os.path.exists(cmd) else None


def agents_file():
    """Собирает агентов в JSON-файл и возвращает путь к нему (или None, если агентов нет)."""
    agents = {}
    for p in sorted(glob.glob(os.path.join(AGENTS_DIR, "*.md"))):
        try:
            name, spec = _parse(p)
        except OSError:
            continue
        if name and spec["description"]:
            agents[name] = spec
    if not agents:
        return None
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(agents, f, ensure_ascii=False, indent=1)
    # разрешение из --allowedTools до агентов не доходит — без этого файла им запрещено открывать сайты
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump({"permissions": {"allow": sorted(SAFE_TOOLS)}}, f)
    return OUT


def setting(key, default=""):
    """Значение из jarvis_settings.env (строки вида КЛЮЧ=значение)."""
    try:
        with open(os.path.join(HERE, "jarvis_settings.env"), encoding="utf-8-sig") as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if not k.startswith("#") and k.strip().upper() == key.upper():
                    return v.strip()
    except OSError:
        pass
    return default


def enabled():
    """Переключатель AGENTS=on/off в jarvis_settings.env (по умолчанию — включено)."""
    return setting("AGENTS", "on").lower() not in ("off", "0", "no", "нет", "выкл")


def cli_args():
    """Флаги для `claude -p`: агенты + их разрешения. Пустой список, если агенты выключены или их нет."""
    if not enabled():
        return []
    p = agents_file()
    return ["--agents", p, "--settings", SETTINGS] if p else []


TEAM_HINT = (
    " У тебя есть команда помощников (инструмент Agent): researcher — поиск и сравнение в интернете, "
    "content — идеи и сценарии для YouTube и Instagram, planner — планы и цели, tutor — объяснить тему или задачу. "
    "Большие задачи по их теме поручай им, а владельцу коротко передай итог. На простые вопросы отвечай сам, без помощников."
)


if __name__ == "__main__":
    p = agents_file()
    print(p)
    if p:
        with open(p, encoding="utf-8") as f:
            print(", ".join(json.load(f)))
