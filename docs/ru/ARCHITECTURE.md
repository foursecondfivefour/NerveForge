# Архитектура моста NerveForge (Arena.ai ↔ PC & Android)

[English](../ARCHITECTURE.md) · **Русский**

**NerveForge** спроектирован как высокопроизводительный, легковесный мост (шлюз-приёмник), связывающий агентов платформы **Arena.ai** (работающих в облачных изолированных контейнерах) с локальным физическим устройством разработчика (**Linux**, **Windows 10/11**, **Android / Termux**).

```
+--------------------------------------------------------------------------------------------------+
|                                      ПОТОКИ ДАННЫХ И КОМАНД                                      |
+---------------------+             +--------------------+             +---------------------------+
|      Arena.ai       |  (HTTPS)    | Туннель Cloudflare |  (Loopback) |  Устройство (NerveForge)  |
|    (Agent Mode)     | <=========> |     / Tailscale    | <=========> |  • Linux (Ubuntu/Mint)    |
| Облачный контейнер  |  Bearer Auth|  Авто-публикация   |  127.0.0.1  |  • Windows 10/11          |
|      с агентом      |             |     URL-адреса     |  :8766      |  • Android (Termux)       |
+---------------------+             +--------------------+             +---------------------------+
```

## Ключевые компоненты

1. **HTTP Bridge (`src/nerveforge/bridge.py`):**
   * Принимает входящие запросы от Arena.ai через защищённый туннель с авторизацией по Bearer-токену.
   * Обрабатывает запросы в асинхронном пуле воркеров (`concurrent.futures.ThreadPoolExecutor`) с поддержкой сокетов `TCP_NODELAY`.
   * Предоставляет эндпоинты самодокументирования (`/api/docs`, `/llms.txt`, `/api/agent-prompt`) для моментальной ориентации ИИ-моделей.
   * Маршрутизирует вызовы на раннер терминала, файловый менеджер и обработчики конфигураций.

2. **Кроссплатформенный слой (`src/nerveforge/platform_support.py`):**
   * Автоматически распознаёт тип операционной системы: Linux, Windows, Android (Termux).
   * Выбирает доступные оболочки: Bash, Zsh, Sh, PowerShell, CMD.
   * Распознаёт доступность специализированных API (например, `termux-api` на Android).

3. **Shell Runner полного доступа (`src/nerveforge/uzhas_manager.py`):**
   * Запускает системные команды в целевой оболочке с заданным таймаутом и рабочей папкой (`cwd`).
   * Поддерживает параллельное выполнение задач, настраиваемые лимиты (до 40 МБ команд / 50 МБ вывода).
   * Реализует корректную остановку деревьев дочерних процессов (`killpg` на Linux/Android, `taskkill /T /F` на Windows).

4. **Менеджер туннелей (`src/nerveforge/tunnel/`):**
   * `providers.py` — `CloudflaredProvider` (дочерний процесс, URL из лога после строки `Your quick Tunnel has been created`) и `TailscaleProvider` (`funnel --bg`; `stop()` сбрасывает Funnel только если Funnel поднимал именно этот запуск, поэтому упавший старт не оставляет висящий вход).
   * `manager.py` — `TunnelManager`: ровно один активный провайдер, `start/switch/stop/shutdown`, разрешение `auto` (cloudflared → tailscale → локально), запись `tunnel.json` (`0600`).
   * `cli.py` — `python -m nerveforge` / консольный скрипт `nerveforge`: поднимает приёмник дочерним процессом, ждёт `/api/health`, ставит туннель, печатает баннер и следит за обоими процессами.
   * `commands.py` — канал управления между бриджем и процессом туннеля (см. ниже).
   * Автоматически поднимает временный исходящий туннель Cloudflare Quick Tunnel (`*.trycloudflare.com`) или Tailscale Funnel (`*.ts.net`).
   * Позволяет переключать провайдера туннеля на лету прямо из веб-панели управления.

   **Кто чем владеет.** Процесс, поднявший туннель, — единственный, кто может его переключить. Поэтому `POST /api/tunnel/config` из панели не переключает туннель сам: он кладёт заявку в `tunnel-request.json` (с TTL 120 с) и сразу отвечает `202`. Процесс туннеля опрашивает заявку в своём цикле наблюдения, применяет её, пишет результат в `tunnel.json` и — при ошибке — в `tunnel-error.json` (TTL 10 мин), откуда её читает `GET /api/tunnel`. Так панель не может «переключить» провайдера, которого нет в этом процессе, а заявка, оставшаяся без потребителя, не сработает задним числом.

   **Сигналы и коды возврата.** `SIGINT`/`SIGTERM`/`SIGBREAK` не прерывают работу посередине: они выставляют флаг, текущий шаг доводится до конца, затем останавливаются приёмник и туннель. Коды возврата: `0` — штатная остановка, `1` — сбой (приёмник не поднялся или умер сам), `2` — неверные аргументы/провайдер или отказ от подтверждения при запуске от администратора, `3` — прерывание на этапе старта.

5. **Файловый слой (`src/nerveforge/workspace_manager.py`):**
   * Песочница файловых операций в корне workspace и fail-closed `bwrap`-раннер.
   * Анонимные эндпоинты `/api/public/scripts` и `/api/public/assets` создают новые текстовые файлы с разрешённым расширением (allowlist: shell, Python, JSON/YAML, Dockerfile, systemd-юниты, C#/шейдеры и др.); добавление своих — `NERVEFORGE_PUBLIC_UPLOAD_EXTRA`.

6. **Локальная веб-панель (`static/`):**
   * Локальный дашборд разработчика с мониторингом подключений, веб-терминалом, файловым менеджером, переключателем туннелей и журналом событий.

7. **Инструментарий (`src/nerveforge/toolkit/`):**
   * `tools.py` — 24 записи `ToolSpec` (реверс, отладка, мобильные, форензика, сеть) с релизным
     ассетом, который понадобится при скачивании, и способом обнаружить инструмент здесь;
   * `skillcatalog.py` / `skilldoc.py` — двенадцать файлов скиллов и их готовность (`ready`,
     `partial`, `blocked`), посчитанная по установленному, а не объявленная;
   * `installer.py` — скачать один ассет релиза GitHub, сверить SHA-256 из того же ответа API,
     распаковать один член, `chmod 0700` в data dir; `PATH` не трогается;
   * `mcp.py` — MCP 2025-06-18 через stdio и Streamable HTTP: рукопожатие, пагинация
     `tools/list`, `tools/call`, таймауты, одна карта ожидающих по id запроса;
   * `registry.py` / `mcpservice.py` — двенадцать пресетов с причиной блокировки, живые сессии,
     кеш инструментов на 120 с, гейт мутаций и аудит в JSONL;
   * `mcpserver.py` — тот же мост как MCP-сервер (восемь инструментов, `allow_writes` выключен);
   * `cli.py` — `python -m nerveforge.toolkit [--serve | --list-skills | --list-tools | --install]`.

   **Два правила, которые стоит проговорить.** Скилл — это знание, а не запускатор: он объявляет
   нужные инструменты, а `read_skill` возвращает вердикт вместе с телом, чтобы агент не начал
   процедуру, которую не докончит. И MCP — это клиент *и* сервер: клиент не запускает stdio-сервер
   при старте, а серверной половине нужен `--allow-write`, иначе `workspace_write` и `run_command`
   даже не появятся как вызываемые. См. `docs/TOOLKIT.md` и `docs/ADR/0006-toolkit-safety.md`.

8. **Инфраструктурные сервисы (`src/nerveforge/core/`):**
   * `audit.py` — единый `AuditLog` (JSONL, ротация 512 KiB, `tail(limit)`); используется журналами `yolo`, `workspace`, `uzhas`.
   * `ratelimit.py` — `FixedWindowRateLimiter` для публичных загрузок, workspace и YOLO-запросов.
   * `jobstore.py` — `JobStore` с автоматической эвикцией завершённых задач; используется очередями `commands`, `workspace_jobs`, `uzhas_jobs`.
   * `limits.py` — строгая валидация лимитов (`coerce_limit`, `mb_to_bytes`, `Limits`), единые границы 1 байт – 64 МиБ.
   * `errors.py` — иерархия `ApiError` (400/401/403/404/409/429/500) и маппинг на JSON в `Handler._dispatch`.
   * `logging_setup.py` — структурированный JSON-логгер на стандартном `logging` без сторонних зависимостей.

## Слои после рефакторинга (этапы 1–8, версия 8.0.0)

```
bridge.py (composition root: порт, токен, серверы, запуск)
   └── http/            транспорт
        ├── base_handler.py   auth, read_json, send_bytes/send_json, маппинг ApiError
        ├── router.py         RouteTable: exact/prefix/regex, public-флаги, 405
        ├── app.py            AppContext + LocalBridgeHandler + LocalAdminHandler
        └── routes/           system, commands, full_access, workspace, configs
   └── services/        домен (без HTTP)
        approval · full_access · workspace · configs · system
   └── service/state.py ReceiverState: лимиты, JobStore, аудит, лимитеры, флаги
   └── config/monitor.py ConfigMonitor: снапшоты systemd/autostart, события дрейфа
   └── tunnel/          cli.py · manager.py · providers.py · commands.py
   └── toolkit/         скиллы · инструменты · установщик · клиент MCP · сервер MCP · реестр
   └── core/            AuditLog · RateLimiter · JobStore · Limits · ApiError · logging
                        safe_path: единая проверка «путь внутри разрешённого корня»
                        process: process_options · signal_tree · terminate_all
```

Правила слоёв:

* роут только читает тело, вызывает сервис и отдаёт JSON; ошибки — через `ApiError`;
* сервис никогда не импортирует `http`-модули и не знает про статусы;
* состояние изменяется только через методы `ReceiverState` под одним `RLock`;
* добавление эндпоинта = новый `table.add(...)` в нужном домене, без правки хендлера;
* эндпоинт без описания в `scripts/gen_api_doc.py` ломает тест — `docs/API.md` всегда актуален;
* туннелем владеет отдельный процесс, приёмник только ставит заявку (см. `docs/ADR/0002-tunnel-ownership.md`);
* инструментарий выходит за пределы процесса только по просьбе: `GET` ничего не скачивает и не
  запускает, установка пишет один файл в data dir, а stdio-сервер MCP поднимается по «подключить»
  (см. `docs/ADR/0006-toolkit-safety.md`).

Публичные (без токена) роуты объявлены флагом `public=True` в таблице маршрутов:
панель, `/docs`, `/llms.txt`, `/api/agent-prompt`, `/api/health` и POST на `/api/public/*`.
Все остальные GET/POST требуют `Authorization: Bearer <TOKEN>`.
