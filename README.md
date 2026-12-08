# Джарвис: голосовой ИИ-ассистент для Windows

> Voice AI assistant for Windows: wake word → speech recognition (Whisper / Vosk) → LLM (Claude, model routing + multi-agent team) → speech synthesis (Silero / Piper), plus a Telegram bot with tasks and reminders. Russian-language.

<p align="center"><img src="docs/jarvis-demo.gif" width="620" alt="Джарвис отвечает на голосовой вопрос"></p>

Личный проект: ассистент, который просыпается на слово «Джарвис», понимает речь на русском, отвечает голосом с помощью Claude, выполняет команды на компьютере и ведёт дела через Telegram.

## Возможности


- **Голосовой конвейер «речь → LLM → речь».** Распознавание через Whisper (faster-whisper, CPU int8) и Vosk, ответ от Claude, озвучка через Silero или Piper. Полный ответ на вопрос приходит примерно через 8 секунд.
- **Выбор модели по сложности запроса.** Простые вопросы обрабатывает Haiku (около 5 с), сложные Sonnet или Opus.
- **Команда агентов.** Исследователь, контент-мейкер, планировщик и репетитор с веб-поиском. Главная модель сама решает, кому поручить задачу (`agents/*.md`, `jarvis_agents.py`).
- **Слово активации и проверка голоса.** Vosk слушает «Джарвис», отпечаток голоса владельца включается по желанию (`jarvis_wake.py`, `jarvis_voiceid.py`).
- **Быстрые команды без LLM.** «Открой браузер», «заблокируй компьютер», режимы работы выполняются сразу, без запроса к Claude.
- **Постоянный сервер «мозга».** Whisper и Silero держатся в памяти, поэтому окно подключается за 0,1 с вместо 12–30 с. При изменении кода сервер перезапускается сам.
- **Telegram-бот.** Доступен только владельцу. Ведёт дела и напоминания с разбором времени из обычной фразы («завтра в 15», «каждый понедельник», «через 2 часа»), шлёт утреннюю и вечернюю сводку, отвечает через `/ai`.
- **Сторож.** Каждые 5 минут проверяет процессы, перезапускает упавшие и пишет владельцу в Telegram.
- **Нормализация текста для озвучки.** Числа, время, проценты, валюты и латиница переводятся в произносимый русский текст.
- **Проверка пароля на утечки** через Have I Been Pwned (k-anonymity, сам пароль никуда не отправляется).

## Как выглядит

Вопрос задан голосом, ответ Sonnet за 6,5 с; внизу живая панель системы.

![Окно Джарвиса](docs/jarvis-window.png)

## Архитектура

```mermaid
flowchart LR
    Mic[Микрофон] --> Wake["jarvis_wake.py<br/>слово «Джарвис» (Vosk)"]
    Wake --> UI["jarvis.ps1<br/>окно WPF / HUD"]
    UI <--> Client[jarvis_brain_client.py]
    Client <--> Brain["jarvis_brain.py --server<br/>Whisper → Claude → Silero"]
    Brain --> Router{"сложность<br/>вопроса"}
    Router -->|простой| Haiku
    Router -->|сложный| Agents["Sonnet / Opus<br/>+ агенты"]
    TG["jarvis_telegram.py<br/>бот"] <--> Tasks[(jarvis_tasks.py)]
    Brain <--> Tasks
    Watchdog[jarvis_watchdog.py] -.следит.-> Wake & TG & Brain
```

## Стек

Python 3.12 · Claude Code CLI (Haiku / Sonnet / Opus, субагенты) · faster-whisper · Vosk · Silero TTS (PyTorch) · Piper · sounddevice · Telegram Bot API · PowerShell 5.1 + WPF · Планировщик заданий Windows

## Структура

| Файл | Назначение |
| --- | --- |
| `jarvis.ps1` | Окно ассистента (WPF/XAML), выполнение команд |
| `jarvis_brain.py` | «Мозг»: распознавание → Claude → озвучка; режимы `--server`, `--embedded`, `--standby` |
| `jarvis_brain_client.py` | Подключение окна к постоянному серверу «мозга» |
| `jarvis_agents.py`, `agents/` | Команда агентов и их описания |
| `jarvis_listen.py` | Распознавание команд (Vosk, грамматика + свободная речь) |
| `jarvis_wake.py`, `jarvis_voiceid.py` | Слово активации и отпечаток голоса |
| `jarvis_tts.py` | Синтез речи Silero и нормализация текста |
| `jarvis_tasks.py` | Дела и напоминания, разбор времени из фразы (только stdlib) |
| `jarvis_telegram.py` | Telegram-бот |
| `jarvis_watchdog.py` | Сторож процессов |
| `jarvis_settings.env` | Настройки (агенты, голос, сводки, проверка голоса) |

## Запуск

1. Python 3.12, затем `pip install -r requirements.txt`.
2. Установите [Claude Code](https://claude.com/claude-code) и войдите в аккаунт.
3. Скачайте модели в `models/`: Vosk `vosk-model-small-ru-0.22` и `vosk-model-spk-0.4`, Piper `ru_RU-dmitri-medium`, Silero `v5_ru.pt`. Whisper small скачается сам.
4. Скопируйте `jarvis_secrets.env.example` в `jarvis_secrets.env` и вставьте токен Telegram-бота.
5. Запустите окно: `powershell -STA -ExecutionPolicy Bypass -File jarvis.ps1 -NoDelay`.

Проверить разбор дел без микрофона: `python jarvis_tasks.py "завтра в 15 позвонить в банк !"`.

## Безопасность

- Секреты лежат только в `jarvis_secrets.env`, он в `.gitignore`.
- Бот отвечает только владельцу, которого привязывают одноразовым кодом.
- Агенты получают только веб-поиск, без доступа к файлам и командам.

## Автор

Аскар Туганбай · [github.com/Askarpkt](https://github.com/Askarpkt)
