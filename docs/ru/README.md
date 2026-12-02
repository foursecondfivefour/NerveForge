# NerveForge 8.1.0 ⚡ Arena.ai ↔ PC & Android Bridge

![NerveForge — Build boldly. Ship cleverly.](../../assets/nerveforge-lockup.png)

[English](../../README.md) · **Русский**

**NerveForge** — это быстрый, асинхронный и легковесный мост (шлюз-приёмник) между ИИ-агентами платформы **Arena.ai** (в режиме Agent Mode) и твоим устройством: **Linux** (Ubuntu / Mint), **Windows 10/11** или **Android (Termux)**.

Он позволяет агенту из веб-интерфейса Arena.ai напрямую работать с твоей машиной как с удалённым терминалом: выполнять команды в любой установленной оболочке (Bash, Zsh, Sh, Fish, PowerShell, CMD, WSL), читать и редактировать файлы, собирать проекты и запускать любые сборки — Linux, macOS, Windows и Android/Termux.

```
+--------------------------------------------------------------------------------------------------+
|                                      АРХИТЕКТУРА МОСТА                                           |
+---------------------+             +--------------------+             +---------------------------+
|      Arena.ai       |  (HTTPS)    | Туннель Cloudflare |  (Loopback) |  Устройство (NerveForge)  |
|    (Agent Mode)     | <=========> |     / Tailscale    | <=========> |  • Linux (Ubuntu / Mint)  |
| Облачный контейнер  |  Bearer Auth|  Авто-публикация   |  127.0.0.1  |  • Windows 10 / 11        |
|      с агентом      |             |     URL-адреса     |  :8766      |  • Android (Termux)       |
+---------------------+             +--------------------+             +---------------------------+
```

> ⚠️ **Предупреждение о безопасности:** Режим полного доступа (`full-access`) открывает прямое выполнение команд в терминале хоста для агента с Bearer-токеном. Рекомендуется использовать на рабочем ПК или тестовом устройстве.

---

## ⚡ Главные возможности NerveForge

- **Кроссплатформенность 3-в-1:** нативная поддержка **Linux**, **Windows 10/11** и **Android (Termux)**.
- **Прямая интеграция с Arena.ai:** агент подключается через защищённый HTTPS-туннель и может автономно писать код, тестировать сборку, парсить логи и исправлять ошибки.
- **Встроенное самодокументирование (Zero-Prompt):** эндпоинты `/api/docs`, `/llms.txt` и `/api/agent-prompt` позволяют новому агенту моментально понять протокол без ручных инструкций.
- **Асинхронный высокопроизводительный движок:** пул воркеров (`ThreadPoolExecutor`), сокеты `TCP_NODELAY`, буферизованный I/O и субмиллисекундный отклик.
- **Тихий запуск и чистый терминал:** автоматическое создание туннеля Cloudflare Quick Tunnel без лишнего лог-спама в консоли.
- **Динамическое переключение туннелей в веб-панели:** мгновенный выбор между `⚡ Cloudflare Quick Tunnel`, `🔒 Tailscale Funnel` и `🏠 Только локально` прямо из браузера.
- **Публичная загрузка файлов:** открытые эндпоинты `/api/public/scripts` и `/api/public/assets` создают текст��вые файлы с разрешёнными расширениями (`deploy.sh`, `settings.json`, `notes.md`, `.cs`, `.shader` и ещё ~40) прямо в корне рабочей папки.
- **Масштабируемые лимиты:** поддержка передачи команд до **40 МБ**, вывода до **50 МБ** и тел запросов до **64 МБ** с API динамической регулировки (`GET/POST /api/limits`).
- **Полный доступ без ограничений:** кодовая фраза `yesiknow`, отсутствие искусственного троттлинга запросов и блокировок параллельного запуска.
- **Zero-Dependency:** чистый Python 3.10+ (только стандартная библиотека, никаких сторонних `pip`-пакетов).

---

## 🚀 Руководство пользователя: Как пользоваться приёмником

### Шаг 1: Запуск приёмника на устройстве

Выберите вашу платформу:

#### 🐧 1. На Linux (Ubuntu / Linux Mint / Debian):
```bash
# Клонирование и запуск в 1 команду:
git clone https://github.com/foursecondfivefour/NerveForge.git
cd NerveForge
bash setup.sh
```

#### 🪟 2. На Windows 10 / 11 (PowerShell):
```powershell
git clone https://github.com/foursecondfivefour/NerveForge.git
cd NerveForge
Set-ExecutionPolicy -Scope Process Bypass
.\setup_windows.ps1

# Дополнительные ключи
.\setup_windows.ps1 -InstallTunnel              # предложить cloudflared/Tailscale из winget
.\setup_windows.ps1 -TunnelMode cloudflared     # auto (по умолчанию), cloudflared, tailscale, none
.\setup_windows.ps1 -NoStart                    # только подготовить окружение
```

Установщик проверяет Python, выбирает туннель, спрашивает рабочую папку и
запускает приёмник. Каждый шаг сообщает, что найдено или почему остановились;
ничего не ставится без явного `Y`. Токен и кодовая фраза полного доступа
печатаются в баннере при старте. Если панель пишет **unauthorized** — нет
токена: скопируйте его из баннера или вставьте на экране «Настройки».

#### 📱 3. На Android (в приложении Termux):
```bash
git clone https://github.com/foursecondfivefour/NerveForge.git
cd NerveForge
bash setup_termux.sh
```

*(Или универсально на любой ОС с установленным Python 3.10+: `python3 run.py`)*

### Нет cloudflared? Панель скачает его сама

Для туннеля нужен `cloudflared`. Искать его, распаковывать и прописывать в
`PATH` не нужно: откройте панель, и если файла нет, рядом с переключателем
туннеля появится кнопка **Скачать cloudflared**. Одно нажатие — и программа
сама берёт последний релиз с GitHub, сверяет SHA-256, который GitHub
публикует для этого файла, и кладёт бинарник в
`~/.local/share/nerveforge/bin/cloudflared` (права `0700`): без root, без
системной установки и без правки `PATH`. NerveForge предпочитает эту копию
всему, что лежит в `PATH`, поэтому следующий запуск сразу находит её.

Из терминала — то же самое:

```bash
python3 -m nerveforge.tunnel.cli --install-cloudflared
```

Скачивание только по запросу: при старте ничего не загружается. Если хеш не
совпал или связь оборвалась, недокачанный файл удаляется и ничего не
устанавливается.

---

### Шаг 2: Получение реквизитов подключения

После запуска в терминале появится информационный блок:
```text
================================================================
  NERVEFORGE ГОТОВ К РАБОТЕ

  Публичный адрес:  https://sample-subdomain-1234.trycloudflare.com
  Локальная панель: http://127.0.0.1:8766/
  Токен:            <YOUR_TOKEN>
================================================================
```

---

### Шаг 3: Активация полного доступа (Full Access)

1. Откройте в браузере локальную панель: **`http://127.0.0.1:8766/`**.
2. В верхней красной карточке **«Управление полным доступом»**:
   * Введите кодовую фразу: **`yesiknow`**
   * Выберите желаемую длительность (от 1 минуты до 24 часов; по умолчанию 24 часа, idle-таймаут 10 минут).
   * Нажмите кнопку **ВКЛЮЧИТЬ**.
3. Статус сменится на **АКТИВЕН** (зелёный индикатор).

*(Чтобы привязать мост к конкретному репозиторию или проекту, укажите переменную окружения перед запуском: `export NERVEFORGE_WORKSPACE=/путь/к/проекту`)*

---

### Шаг 4: Передача управления ИИ-агенту

Откройте чат с агентом на **Arena.ai** (в Agent Mode) или в любой другой LLM-системе и отправьте сообщение:

> **«Подключись к моему устройству через NerveForge:**  
> **URL:** `https://sample-subdomain-1234.trycloudflare.com`  
> **Bearer Token:** `ТВОЙ_ТОКЕН`  
> **Инструкции:** запроси `GET /api/docs` или `GET /llms.txt` для изучения API.  
> **Задача:** [твоя задача, например: проверь статус git и собери проект]»

Агент самостоятельно прочитает спецификацию, начнёт выполнять команды и присылать отчёты!

---

### Шаг 5: Экстренная остановка (Kill Switch)

Если нужно моментально прервать работу агента и остановить все запущенные процессы:
* Нажмите кнопку **«Немедленно выключить»** в веб-панели `http://127.0.0.1:8766/`.
* Или отправьте `POST /api/full-access/stop` с токеном.
* Либо нажмите `Ctrl + C` в терминале с запущенным NerveForge.

---

## 📡 Спецификация API приёмника

Полный справочник по всем маршрутам — [docs/API.md](../../docs/API.md). Файл **генерируется** из таблицы маршрутов
(`python3 scripts/gen_api_doc.py`), поэтому не может разойтись с кодом: расхождение ловят тесты и CI.

Все защищённые вызовы требуют заголовок: `Authorization: Bearer <token>`.

### Самодокументирование и статус

| Метод / Эндпоинт | Заголовки | Описание |
| :--- | :--- | :--- |
| `GET /api/docs` или `GET /llms.txt` | Открытый | Возвращает полное руководство для ИИ-агентов в Markdown |
| `GET /api/agent-prompt` | Открытый | JSON с системным промптом и картой всех эндпоинтов |
| `GET /api/quick` | `Bearer <token>` | Сводка платформы (ОС, шеллы, статус доступа, лимиты) |
| `GET /api/limits` / `POST /api/limits` | `Bearer <token>` | Просмотр и изменение лимитов команд/вывода |
| `POST /api/tunnel/config` | `Bearer <token>` | Заявка на переключение туннеля (`cloudflared`, `tailscale`, `none`); `202`, применяет процесс туннеля |

### Управление терминалом (Full Access)

| Метод / Эндпоинт | Тело запроса | Описание |
| :--- | :--- | :--- |
| `POST /api/full-access/config` | `{"armed": true, "duration_seconds": 7200, "confirmation": "yesiknow"}` | Включение/настройка полного доступа |
| `POST /api/full-access/stop` | `{}` | Экстренное отключение и остановка процессов |
| `POST /api/full-access/run` | `{"command": "...", "timeout_seconds": 120, "shell": "bash", "cwd": "/path"}` | Асинхронный запуск команды |
| `GET /api/full-access/jobs/<id>` | — | Получение статуса (`done`, `error`) и вывода команды |

### Файловая система и рабочая область

| Метод / Эндпоинт | Тело запроса | Описание |
| :--- | :--- | :--- |
| `POST /api/workspace/list` | `{"path": "."}` | Список файлов и папок |
| `POST /api/workspace/read` | `{"path": "file.txt"}` | Чтение файла |
| `POST /api/workspace/write` | `{"path": "file.txt", "content": "..."}` | Запись файла с созданием бэкапа |

### Анонимная загрузка файлов (без токена)

| Метод / Эндпоинт | Описание |
| :--- | :--- |
| `POST /api/public/scripts` | Создание нового `.cs`-файла (legacy) в корне рабочей папки |
| `POST /api/public/assets` | Создание текстового файла с разрешённым расширением (`.sh`, `.py`, `.json`, `.md`, `.cs`, `.shader`, …) |

Полный allowlist: `GET /api/quick` → `capabilities.public_upload.extensions`; свои расширения — `NERVEFORGE_PUBLIC_UPLOAD_EXTRA`. Подробнее: [docs/PUBLIC_UPLOAD.md](../../docs/PUBLIC_UPLOAD.md).

---

## 🧪 Тестирование и качество кода

Репозиторий покрыт полным набором из **1657 автоматических unit-тестов** (Linux, Windows, Android/Termux, API, безопасность, туннели). CI запускает их на Linux и Windows:

```bash
# Запуск 1657 unit-тестов
python3 -m unittest discover -s tests -v

# Проверка байткода Python
python3 -m compileall -q src tests run.py

# Проверка синтаксиса JavaScript
find static -name '*.js' -print0 | xargs -0 -n1 node --check    # JavaScript syntax

# Проверка bash-установщиков
bash -n setup.sh
bash -n setup_termux.sh
```

Разработческие инструменты (не рантайм-зависимости) перечислены в `requirements-dev.txt`; версия поднимается через `python3 scripts/bump_version.py X.Y.Z`.

---

## 📚 Документация

| Документ | О чём |
| :--- | :--- |
| [docs/API.md](../../docs/API.md) | Справочник по эндпоинтам (генерируется из кода) |
| [docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md) | Слои, владельцы состояния, туннели, песочница |
| [docs/PANEL.md](../../docs/PANEL.md) | Модули панели, поток данных, токены дизайна, новый экран |
| [docs/ADR/](../../docs/ADR/README.md) | Решения, которые дорого пересматривать (0001–0005) |
| [docs/DEVELOPMENT.md](../../docs/DEVELOPMENT.md) | Проверки, организация тестов, чек-лист изменений |
| [docs/PUBLIC_UPLOAD.md](../../docs/PUBLIC_UPLOAD.md) | Публичная загрузка: allowlist и квоты |
| [SECURITY.md](../../SECURITY.md) | Границы доверия и что нельзя ослаблять |
| [CONTRIBUTING.md](../../CONTRIBUTING.md) | Куда что класть, запрет глобалов, проверки |

## 📂 Структура репозитория

```text
nerveforge/
├── .github/workflows/            # CI: Linux + Windows, тесты и проверки синтаксиса
├── assets/                       # Логотипы и брендинг
├── docs/                         # Документация (английский — по умолчанию)
│   ├── ARCHITECTURE.md           # Описание архитектуры моста
│   ├── PANEL.md                  # Архитектура панели (ES-модули)
│   ├── DEVELOPMENT.md            # Процесс разработки и проверки
│   ├── PUBLIC_UPLOAD.md          # Анонимная загрузка файлов (allowlist расширений)
│   ├── REFACTORING_PLAN.md       # План глобального рефакторинга
│   └── ru/                       # Русский перевод всех документов
├── scripts/                      # Хелперы: bump_version.py, gen_api_doc.py, check_docs.py
├── src/nerveforge/               # Исходный код Python-пакета
│   ├── _version.py               # Единый источник версии
│   ├── bridge.py                 # Composition root: сервер, туннель, запуск
│   ├── http/                     # Транспорт: BaseJsonHandler, роутер, роуты по доменам
│   ├── services/                 # Домен: approval, full_access, workspace, configs, system
│   ├── service/state.py          # ReceiverState: единое изменяемое состояние под одним RLock
│   ├── config/monitor.py         # ConfigMonitor: снапшоты и дрейф systemd/autostart
│   ├── core/                     # AuditLog, RateLimiter, JobStore, Limits, ApiError, safe_path
│   ├── config_manager.py         # Мониторинг конфигураций systemd/autostart
│   ├── paths.py                  # Разрешение путей данных и конфигураций
│   ├── platform_support.py       # ОС и реестр оболочек (bash/zsh/sh/fish/PowerShell/CMD/WSL)
│   ├── tunnel/                   # CLI, менеджер и провайдеры туннелей (cloudflared/tailscale)
│   │   ├── cli.py                # запуск приёмника, сигналы, коды возврата
│   │   ├── manager.py            # ровно один активный провайдер + tunnel.json
│   │   ├── providers.py          # CloudflaredProvider / TailscaleProvider
│   │   └── commands.py           # канал управления из панели (202 + заявка)
│   ├── toolkit/                  # Скиллы, каталог инструментов и установщик, клиент и сервер MCP
│   ├── uzhas_manager.py          # Универсальный запуск команд в любой оболочке
│   └── workspace_manager.py      # Файловые операции, песочница bwrap, публичные загрузки
├── static/                       # Ассеты веб-панели (HTML, CSS, JS)
├── tests/                        # Набор unit-тестов (1657 теста)
├── pyproject.toml                # Стандарт сборки PEP 517/518
├── run.py                        # Точка входа для запуска на месте
├── setup.sh                      # Установщик для Linux Mint / Ubuntu
├── setup_windows.ps1             # Установщик для Windows 10/11
├── setup_termux.sh               # Установщик для Android (Termux)
├── AGENTS.md                     # Инструкция для ИИ-агентов
├── CHANGELOG.md                  # История версий
├── SECURITY.md                   # Политика безопасности
├── LICENSE                       # Лицензия MIT
└── README.md                     # Главная документация моста
```

---

## 📄 Лицензия

Проект распространяется под свободной лицензией [MIT](../../LICENSE).
