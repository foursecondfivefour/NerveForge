#!/usr/bin/env python3
"""Generate ``docs/API.md`` and ``docs/ru/API.md`` from the live route table.

The route table is imported from the package, so the documents cannot drift
from the code: a route added without a description shows up as a TODO, and a
route removed from the code disappears on the next run. English is generated
first (the default document), Russian second.

Usage:
    python3 scripts/gen_api_doc.py           # rewrite both documents
    python3 scripts/gen_api_doc.py --check   # fail if either document is stale
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
try:
    from nerveforge.core.console import configure_console
except ImportError:  # pragma: no cover - src tree missing
    pass
else:
    # This script prints Russian messages; a legacy Windows code page cannot
    # encode them and would fail the check with UnicodeEncodeError.
    configure_console()

DOC_EN = ROOT / "docs" / "API.md"
DOC_RU = ROOT / "docs" / "ru" / "API.md"

SWITCHER_EN = "**English** · [Русский](ru/API.md)"
SWITCHER_RU = "[English](../API.md) · **Русский**"

# route name -> (English title, English description, Russian title, Russian description)
DESCRIPTIONS: dict[str, tuple[str, str, str, str]] = {
    "panel": ("Panel", "`index.html` plus every asset under `/static/` and `/assets/`; "
              "only `.html`, `.css`, `.js`, `.json`, `.svg`, `.png`, `.webp`, `.ico`, `.woff2`. No token.",
              "Панель", "`index.html` и все ассеты в `/static/` и `/assets/`; только `.html`, `.css`, "
              "`.js`, `.json`, `.svg`, `.png`, `.webp`, `.ico`, `.woff2`. Без токена."),
    "docs": ("Agent documentation", "Markdown API manual (same text as `/api/docs`).",
             "Документация для агентов", "Markdown-справка по API (тот же текст в `/api/docs`)."),
    "agent_prompt": ("Agent prompt", "Ready-made system prompt and endpoint list. Public, and "
                                     "deliberately free of credentials: it says to ask the operator "
                                     "for the passphrase instead of publishing it.",
                     "Промпт для агента", "Готовый системный промпт и список эндпоинтов. Публичный "
                                          "и намеренно без учётных данных: велит спросить у "
                                          "оператора фразу, а не публикует её."),
    "health": ("Liveness probe",
               "`ok`, `version`, `uptime_seconds` and `checks` (`panel`, `data_dir`, "
               "`data_writable`, `token_loaded`). `ok` is false when any check fails, so a "
               "container probe fails with a broken panel instead of reporting 200. No credentials.",
               "Проверка живости",
               "`ok`, `version`, `uptime_seconds` и `checks` (`panel`, `data_dir`, "
               "`data_writable`, `token_loaded`). `ok` равен false, если любая проверка не прошла, "
               "поэтому проба контейнера падает на сломанной панели, а не отдаёт 200. Без учётных данных."),
    "admin_hint": ("Admin listener address",
                   "`local_admin_url` of the loopback listener. Public, and says nothing about "
                   "the token: the panel needs the address before it can ask for one.",
                   "Адрес админ-слушателя",
                   "`local_admin_url` loopback-слушателя. Публичный, токена не раскрывает: "
                   "панели нужен адрес до того, как она попросит токен."),
    "limits_get": ("Read limits", "Current command/output/body limits.",
                   "Читать лимиты", "Текущие лимиты команд/вывода/тела."),
    "limits_set": ("Set limits", "`max_command_mb`, `max_output_mb`, `max_body_mb`; 0 and `false` are rejected.",
                   "Задать лимиты", "`max_command_mb`, `max_output_mb`, `max_body_mb`; 0 и `false` отклоняются."),
    "quick": ("State summary", "Platform, shells, tunnel, full access, limits, upload allowlist, "
                               "`local_admin_url`. Carries no credentials: the token is obtained "
                               "from the loopback listener and so is the passphrase.",
              "Сводка состояния", "Платформа, оболочки, туннель, полный доступ, лимиты, allowlist "
                                   "загрузок, `local_admin_url`. Учётных данных не содержит: токен "
                                   "берётся у loopback-слушателя, фраза — там же."),
    "tunnel": ("Tunnel state", "`mode`, `url`, `updated_at`, `pending` (a request is queued), `error` "
                              "(why the last switch failed, or `null`).",
               "Состояние туннеля", "`mode`, `url`, `updated_at`, `pending` (есть неприменённая заявка), `error` "
                                   "(почему не удалось последнее переключение, или `null`)."),
    "tunnel_config": ("Switch tunnel", "`{\"mode\": \"cloudflared\"|\"tailscale\"|\"none\"}`. Answers `202`: the "
                                       "process that owns the tunnel applies the request. Answers `409` when that "
                                       "provider is not installed, so a missing binary never waits for a timeout.",
                      "Переключить туннель", "`{\"mode\": \"cloudflared\"|\"tailscale\"|\"none\"}`. Отвечает `202`: "
                                             "заявку применяет процесс, владеющий туннелем. Отвечает `409`, если "
                                             "провайдер не установлен: отсутствующая программа не ждёт таймаута."),
    "tunnel_provider": ("Tunnel provider status",
                        "Where cloudflared comes from: `installed_here`, `path`, `source` "
                        "(`downloaded`|`path`|`null`), `expected` (where a download would land) and "
                        "the release asset `platform` expects. Local copy wins over `PATH`.",
                        "Состояние провайдера туннеля",
                        "Откуда берётся cloudflared: `installed_here`, `path`, `source` "
                        "(`downloaded`|`path`|`null`), `expected` (куда ляжет скачивание) и ассет "
                        "релиза, которого ждёт `platform`. Локальная копия приоритетнее `PATH`."),
    "tunnel_install": ("Download cloudflared",
                       "`{\"force\": bool}` (optional; anything else is a `400`). Fetches the latest "
                       "release, verifies the SHA-256 from the same GitHub response, and writes it to the "
                       "data directory with mode `0700` — no root, no `PATH` change. Answers `201` with "
                       "`path`, `version`, `sha256`; `200 {\"skipped\": true}` when a copy is already "
                       "there and `force` was not set; `409` when the download fails or the digest does not "
                       "match, and no partial file is left behind. Takes 20-60 s (~40-55 MB).",
                       "Скачать cloudflared",
                       "`{\"force\": bool}` (необязательно; остальное — `400`). Берёт последний релиз, "
                       "сверяет SHA-256 из того же ответа GitHub и кладёт файл в папку данных с правами "
                       "`0700` — без root и без правки `PATH`. Отвечает `201` с `path`, `version`, "
                       "`sha256`; `200 {\"skipped\": true}`, если копия уже есть, а `force` не передан; "
                       "`409`, если скачивание сорвалось или хеш не совпал, — недокачанный файл не остаётся. "
                       "Занимает 20-60 с (~40-55 МБ)."),
    "skills": ("Skills", "The skill catalogue with readiness computed from what is installed: "
                          "`ready`, `partial` (a required tool is missing) or `blocked`. Each row names "
                          "the missing tools, so an agent can see what this machine can actually do.",
               "Навыки", "Каталог навыков с готовностью, посчитанной по установленному: `ready`, "
                         "`partial` (нет обязательного инструмента) или `blocked`. В каждой строке "
                         "перечислены недостающие инструменты — агент видит, что машина умеет на самом деле."),
    "skills_one": ("Read a skill", "One skill with its full procedure in `body`, plus `note`: advice built "
                                    "from the tool registry (what to install, or where to stop).",
                   "Читать навык", "Один навык с полной процедурой в `body` и `note` — советом, собранным "
                                    "по реестру инструментов (что доустановить или где остановиться)."),
    "skills_document": ("One skill as SKILL.md",
                        "`/api/skills/<id>/SKILL.md` — `text/markdown`: the agent-skills standard file "
                        "for this skill, front matter included. `/skill.md` and `/SKILL.md` both "
                        "answer. Drop it into `.agents/skills/<id>/` and another client has the same "
                        "procedure.",
                        "Навык как SKILL.md",
                        "`text/markdown`: файл стандарта agent-skills для этого навыка вместе с front "
                        "matter. Отвечают и `/skill.md`, и `/SKILL.md`. Положите его в "
                        "`.agents/skills/<id>/` — и у другого клиента та же процедура."),
    "skills_bundle": ("Every skill as SKILL.md",
                      "`{version, skills: [{id, path, content}]}` — the whole catalogue ready to be "
                      "written to disk in one request.",
                      "Все навыки как SKILL.md",
                      "`{version, skills: [{id, path, content}]}` — весь каталог, готовый лечь на диск "
                      "одним запросом."),
    "skills_validate": ("Check a skill against the spec (path /api/skills/<id>/validate)",
                        "`{valid, problems}`: the name rules, the 1024-character description limit and "
                        "whether the folder, the file and the name agree.",
                        "Проверка навыка по спецификации",
                        "`{valid, problems}`: правила имени, лимит описания в 1024 символа и совпадение "
                        "папки, файла и имени."),
    "tools": ("Tool registry", "External programs and libraries (ghidra, yara, volatility3...) with "
                               "`available`, `via` (`binary`|`module`), `path`, `downloadable` and package "
                               "names per manager.",
               "Реестр инструментов", "Внешние программы и библиотеки (ghidra, yara, volatility3...) с "
                                      "`available`, `via` (`binary`|`module`), `path`, `downloadable` и "
                                      "именами пакетов по менеджерам."),
    "tool_plan": ("Tool install plan", "What a download would fetch for `?id=`: repo, asset name, target "
                                       "path. `downloadable: false` comes with the reason and the packages.",
                  "План установки инструмента", "Что скачает кнопка для `?id=`: репозиторий, имя ассета, "
                                                "путь. При `downloadable: false` — причина и пакеты."),
    "tool_install": ("Install a tool", "`{\"id\": \"radare2\"}`. Fetches the latest release asset, verifies "
                                       "the SHA-256 from the same GitHub response and writes it to the data "
                                       "dir with mode `0700`. `409` when the download fails or a digest is "
                                       "missing; no partial file is left. Only tools that publish a "
                                       "standalone asset can be installed this way.",
                     "Установить инструмент", "`{\"id\": \"radare2\"}`. Берёт последний ассет релиза, "
                                              "сверяет SHA-256 из того же ответа GitHub и кладёт в папку "
                                              "данных с правами `0700`. `409`, если скачивание сорвалось "
                                              "или нет digest; недокачанный файл не остаётся. Так "
                                              "ставятся только инструменты с отдельным ассетом."),
    "mcp_status": ("MCP overview", "Connected sessions, configured servers, the `always_on` ids and the "
                                   "preset catalogue with `ready`, `blockers` and `missing_tools` per "
                                   "preset. Reading this opens the always-on hosted documentation server "
                                   "(Context7); no local process is started.",
                   "Обзор MCP", "Подключённые сессии, настроенные серверы, список `always_on` и каталог "
                                "пресетов с `ready`, `blockers` и `missing_tools`. Чтение открывает "
                                "всегда включённый хостинговый сервер документации (Context7); локальные "
                                "процессы не запускаются."),
    "mcp_presets": ("MCP presets", "The shipped presets (Context7, IDA, Ghidra, radare2, x64dbg, jadx, "
                                   "Frida, Volatility, Sleuth Kit, YARA, nmap) mapped to this host.",
                    "Пресеты MCP", "Поставляемые пресеты (Context7, IDA, Ghidra, radare2, x64dbg, jadx, "
                                   "Frida, Volatility, Sleuth Kit, YARA, nmap) для этой машины."),
    "mcp_catalogue": ("MCP catalogue", "`?q=` searches the public MCP registry and returns servers this "
                                       "host could start, with the argv or URL the bridge would use. "
                                       "The one read route that reaches the network; answers are cached "
                                       "for five minutes.",
                      "Каталог MCP", "`?q=` ищет в публичном реестре MCP и возвращает серверы, которые "
                                     "эта машина могла бы запустить, вместе с argv или URL, который "
                                     "использует мост. Единственный читающий маршрут с выходом в сеть; "
                                     "ответы кешируются на пять минут."),
    "mcp_catalogue_add": ("Add from the catalogue", "`{\"name\"}`. Re-reads the entry from the registry, "
                                                   "validates it again, and writes it to `servers.json`. It "
                                                   "does not start anything: connect is a separate request.",
                          "Добавить из каталога", "`{\"name\"}`. Заново читает запись из реестра, "
                                                  "проверяет её и записывает в `servers.json`. Ничего не "
                                                  "запускает: подключение — отдельный запрос."),
    "skills_sources": ("Skill sources on GitHub", "`?q=` searches GitHub for `SKILL.md` files that "
                                                    "mention the words and ranks them by repository stars, "
                                                    "the author's following and the last commit, halved for "
                                                    "a file that does not talk about the query. The only "
                                                    "skills route that reaches the network; at most eight "
                                                    "files are read per search.",
                       "Источники скиллов на GitHub", "`?q=` ищет на GitHub файлы `SKILL.md`, где есть эти "
                                                     "слова, и ранжирует их по звёздам репозитория, "
                                                     "подписчикам автора и дате последнего коммита, "
                                                     "штрафуя файл, который не про запрос. Единственный "
                                                     "маршрут скиллов с выходом в сеть; за поиск "
                                                     "читается не больше восьми файлов."),
    "skills_download": ("Install a skill from GitHub", "`{\"repository\", \"path\"}`. Re-reads the file "
                                                      "from GitHub, checks its front matter and writes "
                                                      "`<data>/skills/<name>/SKILL.md`. Refuses a name that "
                                                      "breaks the Agent Skills rules.",
                        "Установить скилл с GitHub", "`{\"repository\", \"path\"}`. Заново читает файл "
                                                    "с GitHub, проверяет front matter и пишет "
                                                    "`<data>/skills/<name>/SKILL.md`. Отказывает имени, "
                                                    "которое нарушает правила Agent Skills."),
    "skills_downloaded": ("Downloaded skills", "What was installed from GitHub, with the repository, "
                                              "star count and date recorded at install time.",
                         "Скачанные скиллы", "Что установлено с GitHub, с репозиторием, числом звёзд "
                                            "и датой, записанными при установке."),
    "skills_check_updates": ("Check a downloaded skill for updates",
                             "Compares `<data>/skills/<name>/SKILL.md` with the file it came from, "
                             "by SHA-256. Changes nothing and is called only when a person asks: "
                             "there is no background check. Answers `current`, `update`, `broken` "
                             "(upstream changed but would not install) or `unknown` (no source, or "
                             "GitHub unreachable).",
                             "Проверить скачанный скилл на обновление",
                             "Сравнивает `<data>/skills/<name>/SKILL.md` с файлом, из которого он "
                             "взят, по SHA-256. Ничего не меняет и вызывается только по нажатию: "
                             "фоновых проверок нет. Отвечает `current`, `update`, `broken` (на GitHub "
                             "изменение, которое не установится) или `unknown` (нет источника или "
                             "GitHub недоступен)."),
    "skills_update": ("Update a downloaded skill",
                      "Fetches the file from GitHub again, validates it and replaces the local copy, "
                      "keeping the previous one as `SKILL.md.bak`. A refused update leaves the "
                      "working file untouched.",
                      "Обновить скачанный скилл",
                      "Заново читает файл с GitHub, проверяет его и заменяет локальную копию, "
                      "сохраняя прежнюю как `SKILL.md.bak`. Отклонённое обновление оставляет "
                      "рабочий файл нетронутым."),
    "skills_downloaded_remove": ("Remove a downloaded skill", "Deletes `<data>/skills/<name>/`. A skill "
                                                             "that ships with the bridge is never removed "
                                                             "this way.",
                                "Удалить скачанный скилл", "Удаляет `<data>/skills/<name>/`. Скилл, "
                                                          "поставляемый с мостом, так не удаляется."),
    "mcp_docs": ("Documentation tools", "`?id=` lists the tools of the always-on documentation server "
                                        "(Context7 by default). Connects it on first use: it is hosted "
                                        "over HTTPS, so nothing is installed or spawned.",
                 "Инструменты документации", "`?id=` перечисляет инструменты всегда включённого сервера "
                                             "документации (по умолчанию Context7). Подключает его при "
                                             "первом обращении: он хостится по HTTPS, поэтому ничего не "
                                             "устанавливается и не запускается."),
    "mcp_docs_call": ("Look up library documentation",
                      "`{\"id\": \"context7\", \"tool\", \"arguments\"}` calls a documentation tool "
                      "without listing first, so a name survived from an earlier session still works. "
                      "Arguments are passed through unchanged; failures map to `404`/`409`/`400` like "
                      "any other MCP call.",
                      "Запрос документации библиотеки",
                      "`{\"id\": \"context7\", \"tool\", \"arguments\"}` вызывает инструмент "
                      "документации без предварительного перечисления, поэтому имя, запомненное в "
                      "прошлой сессии, продолжает работать. Аргументы передаются как есть; ошибки "
                      "превращаются в `404`/`409`/`400`, как у любого вызова MCP."),
    "mcp_connect": ("Connect an MCP server", "`{\"id\": \"ghidra-mcp\", \"force\": false}`. Starts a stdio "
                                             "server or opens the HTTP endpoint, runs the MCP handshake and "
                                             "answers `201` with the session. `409` when the server cannot be "
                                             "reached.",
                    "Подключить MCP-сервер", "`{\"id\": \"ghidra-mcp\", \"force\": false}`. Запускает "
                                             "stdio-сервер или открывает HTTP-эндпоинт, выполняет handshake и "
                                             "отвечает `201` сессией. `409`, если сервер недоступен."),
    "mcp_disconnect": ("Disconnect an MCP server", "Closes the session and kills the process tree.",
                       "Отключить MCP-сервер", "Закрывает сессию и убивает дерево процессов."),
    "mcp_tools": ("MCP tools", "`?id=` lists the tools a connected server exposes; `&refresh=1` bypasses the "
                               "cache.",
                  "Инструменты MCP", "`?id=` возвращает инструменты подключённого сервера; `&refresh=1` "
                                     "минует кеш."),
    "mcp_call": ("Call an MCP tool", "`{\"id\", \"tool\", \"arguments\", \"timeout\", \"allow_mutating\"}`. "
                                     "Read tools run at once; a tool whose name says it changes state "
                                     "(rename, patch, breakpoint) answers `409` until `allow_mutating` is "
                                     "set. Every call is written to the MCP audit log before it runs.",
                  "Вызвать инструмент MCP", "`{\"id\", \"tool\", \"arguments\", \"timeout\", \"allow_mutating\"}`. "
                                             "Читающие инструменты выполняются сразу; инструмент, чьё имя "
                                             "означает изменение (переименование, патч, breakpoint), отвечает "
                                             "`409`, пока не передан `allow_mutating`. Каждый вызов пишется "
                                             "в аудит до выполнения."),
    "mcp_config_get": ("Configured MCP servers", "The servers stored in `<config>/mcp/servers.json`, mode "
                                                 "`0600`.",
                       "Настроенные MCP-серверы", "Серверы из `<config>/mcp/servers.json`, права `0600`."),
    "mcp_config_set": ("Add or change an MCP server", "Either `{\"id\"}` (mark a preset as configured) or a "
                                                      "full description: `transport`, `command` or `url`, "
                                                      "optional `env`/`headers`. Validated before it is stored.",
                       "Добавить или изменить MCP-сервер", "Либо `{\"id\"}` (сохранить пресет как настроенный), "
                                                           "либо полное описание: `transport`, `command` или "
                                                           "`url`, необязательные `env`/`headers`. Проверяется "
                                                           "до сохранения."),
    "mcp_enable": ("Enable an MCP server", "`{\"id\", \"enabled\"}`. Disabling also disconnects and stops it.",
                   "Включить MCP-сервер", "`{\"id\", \"enabled\"}`. Отключение также разрывает сессию и "
                                          "останавливает процесс."),
    "mcp_delete": ("Remove an MCP server",
                   "Stops the running process first, then deletes the entry, then keeps the "
                   "last version in a backup file. `POST /api/mcp/rollback` with the same "
                   "`id` puts it back, so a delete is one request away from undone. The "
                   "answer says whether a session was closed and where the copy went.",
                   "Удалить MCP-сервер",
                   "Сначала останавливает процесс, затем удаляет запись и сохраняет "
                   "последнюю версию в файл резервной копии. `POST /api/mcp/rollback` с тем "
                   "же `id` возвращает её, так что удаление отменяется одним запросом. "
                   "Ответ сообщает, была ли закрыта сессия и куда легла копия."),
    "mcp_health": ("Check every MCP server before connecting",
                   "One row per configured server with `ok`, and for each failure a `code` "
                   "(`missing_binary`, `missing_runtime`, `command`, `url`, `transport`), "
                   "what was found and how to fix it. Looks at the config and at `PATH` "
                   "only — never the network — so the panel can call it on every render.",
                   "Проверить MCP-серверы до подключения",
                   "По строке на каждый настроенный сервер с `ok`, а для каждой проблемы — "
                   "`code` (`missing_binary`, `missing_runtime`, `command`, `url`, "
                   "`transport`), что именно не так и как это исправить. Смотрит только в "
                   "конфиг и `PATH`, без сети, поэтому панель может вызывать её при каждой "
                   "отрисовке."),
    "mcp_update": ("Update an MCP server in place",
                   "`{id, ...fields}`. Keeps `created_at` and the catalogue `preset` (an "
                   "update must not make an old server look new), closes the running "
                   "session so the next call is answered by the new configuration, and "
                   "returns `changed` — empty when the entry was already identical. The "
                   "previous version is saved first; `POST /api/mcp/rollback` undoes it. "
                   "Updating an unknown id is 404, never a create.",
                   "Обновить MCP-сервер на месте",
                   "`{id, ...поля}`. Сохраняет `created_at` и `preset` из каталога "
                   "(обновление не должно выдавать старый сервер за новый), закрывает "
                   "живую сессию, чтобы следующий вызов обслуживался новой конфигурацией, "
                   "и возвращает `changed` — пусто, если запись не изменилась. Прежняя "
                   "версия сначала сохраняется; `POST /api/mcp/rollback` отменяет "
                   "обновление. Обновление неизвестного id — 404, а не создание."),
    "mcp_rollback": ("Undo the last update or delete of a server",
                     "`{id}`. Restores the entry saved by the last update or delete of that "
                     "id and closes any session running the newer configuration. 404 when "
                     "no previous version is stored; extra fields are refused.",
                     "Отменить последнее обновление или удаление сервера",
                     "`{id}`. Восстанавливает запись, сохранённую последним обновлением или "
                     "удалением этого id, и закрывает сессию, работавшую по новой "
                     "конфигурации. 404, если прежней версии нет; лишние поля отклоняются."),
    "mcp_server_tools": ("This bridge as an MCP server", "The tools NerveForge exposes to other MCP clients: "
                                                         "`list_skills`, `read_skill`, `list_tools`, `docs`, "
                                                         "`workspace_{list,read,write}`, `run_command`, "
                                                         "`mcp_servers`. Read tools are safe; write and run "
                                                         "are annotated as mutating.",
                         "Этот мост как MCP-сервер", "Инструменты, которые NerveForge отдаёт другим MCP-клиентам: "
                                                     "`list_skills`, `read_skill`, `list_tools`, "
                                                     "`workspace_{list,read,write}`, `run_command`, "
                                                     "`mcp_servers`. Читающие безопасны; запись и запуск "
                                                     "помечены как изменяющие."),
    "mcp_server_call": ("Call this bridge's own MCP tool", "`{\"tool\", \"arguments\"}`. Runs the same "
                                                           "handler a local MCP client would reach, without "
                                                           "starting a second process.",
                        "Вызвать собственный MCP-инструмент", "`{\"tool\", \"arguments\"}`. Запускает тот же "
                                                             "обработчик, что и локальный MCP-клиент, не "
                                                             "поднимая второй процесс."),
    "events": ("Events", "Ring buffer of upload and configuration events.",
               "События", "Кольцевой буфер событий загрузок и конфигураций."),
    "requests": ("HTTP journal", "Recent requests, `?limit=` up to 1000.",
                 "Журнал HTTP", "Последние запросы, `?limit=` до 1000."),
    "state": ("Queue state", "Approval queue and the YOLO/full-access flags.",
              "Состояние очереди", "Очередь подтверждений, флаги YOLO/полного доступа."),
    "system_report": ("System report", "OS, shells, sandbox, configuration paths.",
                      "Отчёт о системе", "ОС, оболочки, песочница, пути конфигураций."),
    "configs": ("Configuration snapshots", "State of the systemd/autostart monitor.",
                "Снапшоты конфигураций", "Состояние монитора systemd/autostart."),
    "configs_scan": ("Rescan configurations", "Creates or updates the baseline and returns the drift.",
                     "Пересканировать конфигурации", "Создаёт или обновляет baseline и возвращает дрейф."),
    "commands_queue": ("Command request", "`{\"command\": \"...\"}`; waits for approval in the panel.",
                       "Заявка на команду", "`{\"command\": \"...\"}`; ждёт подтверждения в панели."),
    "plans_queue": ("Plan request", "A list of steps, each approved separately.",
                    "Заявка на план", "Список шагов, каждый подтверждается отдельно."),
    "command_approve": ("Approve command", "`POST /api/commands/<id>/approve`.",
                        "Подтвердить команду", "`POST /api/commands/<id>/approve`."),
    "command_reject": ("Reject command", "`POST /api/commands/<id>/reject`.",
                       "Отклонить команду", "`POST /api/commands/<id>/reject`."),
    "command_get": ("Command status", "`GET /api/commands/<id>`.",
                    "Статус команды", "`GET /api/commands/<id>`."),
    "workspace_job": ("Workspace job status", "`GET /api/workspace/jobs/<id>`, only with the sandbox unlocked.",
                      "Статус задачи workspace", "`GET /api/workspace/jobs/<id>`, только при разблокированной песочнице."),
    "config_edit": ("Edit configuration", "Requires approval; checks the file hash and symlink races.",
                    "Правка конфигурации", "Требует подтверждения; проверяет хеш файла и symlink-гонки."),
    "system_action": ("System action", "`restart`/`enable`/`disable` a unit; approval queue only.",
                      "Системное действие", "`restart`/`enable`/`disable` юнита; только через очередь подтверждений."),
    "yolo_run": ("Sandboxed run", "Runs a command inside the `bwrap` sandbox of the workspace root.",
                 "Запуск в песочнице", "Команда внутри `bwrap`-песочницы корня workspace."),
    "full_access_state": ("Full access state", "`armed`, remaining timer, active job.",
                          "Состояние полного доступа", "`armed`, остаток таймера, активная задача."),
    "full_access_config": ("Arm/disarm full access", "`armed`, `duration_seconds`, `confirmation` (passphrase).",
                           "Включить/выключить полный доступ", "`armed`, `duration_seconds`, `confirmation` (кодовая фраза)."),
    "full_access_stop": ("Immediate stop", "Kills every full-access process tree.",
                         "Немедленная остановка", "Гасит все деревья процессов полного доступа."),
    "full_access_passphrase": (
        "Change the passphrase",
        "`current` and `new`. The bearer token alone is not enough: rotating the second "
        "credential is exactly what a leaked token must not authorise by itself. The old "
        "value stops working at once and full access is disarmed. Answers `ok`, `changed`, "
        "`length` — never the value.",
        "Сменить кодовую фразу",
        "`current` и `new`. Одного bearer-токена недостаточно: ротация второго фактора — "
        "ровно то, что утёкший токен не должен разрешать сам. Старое значение перестаёт "
        "работать сразу, полный доступ выключается. Ответ: `ok`, `changed`, `length` — "
        "никогда само значение."),
    "full_access_run": ("Full-access command", "`command`, `timeout_seconds`, `sudo`, `shell`, `cwd`; answers `202`.",
                        "Команда полного доступа", "`command`, `timeout_seconds`, `sudo`, `shell`, `cwd`; отвечает `202`."),
    "full_access_job": ("Full-access job status", "`GET /api/full-access/jobs/<id>` (alias `/api/uzhas/jobs/<id>`).",
                        "Статус задачи полного доступа", "`GET /api/full-access/jobs/<id>` (алиас `/api/uzhas/jobs/<id>`)."),
    "workspace": ("File operations", "`list`, `read`, `write`, `run` under `/api/workspace/`.",
                  "Файловые операции", "`list`, `read`, `write`, `run` по префиксу `/api/workspace/`."),
    "public_upload": ("Public upload", "No token, create-only: up to 5 GiB, extension allowlist, 5/min and "
                      "30/hour. JSON body (legacy, 64 KiB text) or a raw body streamed to disk; the name comes "
                      "from `X-Filename` or `?filename=`.",
                      "Публичная загрузка", "Без токена, только создание: до 5 ГиБ, allowlist расширений, 5/мин и "
                      "30/час. JSON-тело (совместимость, 64 КиБ текста) или raw-тело потоком на диск; имя "
                      "берётся из `X-Filename` или `?filename=`."),
    "public_asset": ("Asset upload", "No token, create-only: the legacy JSON drop box, 64 KiB of text, "
                     "extension allowlist.",
                     "Загрузка ассетов", "Без токена, только создание: прежний JSON-дропбокс, 64 КиБ текста, "
                     "allowlist расширений."),
    "public_asset_preflight": ("Asset preflight", "CORS preflight for the JSON drop box.",
                               "Preflight ассетов", "CORS-preflight для JSON-дропбокса."),
    "public_upload_preflight": ("Upload preflight", "CORS preflight; allows the `X-Filename` header.",
                                "Preflight загрузки", "CORS-preflight; разрешает заголовок `X-Filename`."),
    "public_media_preflight": ("Media preflight", "CORS preflight for media uploads.",
                               "Preflight медиа", "CORS-preflight для загрузки медиа."),
    "public_docs_preflight": ("Document preflight", "CORS preflight for document uploads.",
                              "Preflight документов", "CORS-preflight для загрузки документов."),
    "public_archive_preflight": ("Archive preflight", "CORS preflight for archive uploads.",
                                 "Preflight архивов", "CORS-preflight для загрузки архивов."),
    "public_media": ("Media upload", "No token, create-only, streamed: audio, video, images. Up to 5 GiB, "
                     "lands in `inbox/media`, 3/min and 20/hour.",
                     "Загрузка медиа", "Без токена, только создание, потоком: аудио, видео, изображения. До 5 ГиБ, "
                     "попадает в `inbox/media`, 3/мин и 20/час."),
    "public_docs": ("Document upload", "No token, create-only, streamed: pdf, office, epub. Up to 5 GiB, "
                    "lands in `inbox/docs`, 3/min and 20/hour.",
                    "Загрузка документов", "Без токена, только создание, потоком: pdf, office, epub. До 5 ГиБ, "
                    "попадает в `inbox/docs`, 3/мин и 20/час."),
    "public_archive": ("Archive upload", "No token, create-only, streamed: zip, 7z, tar, gz, xz. Up to 5 GiB, "
                       "lands in `inbox/archive`, 3/min and 20/hour.",
                       "Загрузка архивов", "Без токена, только создание, потоком: zip, 7z, tar, gz, xz. До 5 ГиБ, "
                       "попадает в `inbox/archive`, 3/мин и 20/час."),
    "public_preflight": ("CORS preflight", "`OPTIONS` for public uploads (CORS lives here only).",
                         "CORS-предпроверка", "`OPTIONS` для публичных загрузок (CORS только здесь)."),
}

SECTIONS = (
    ("Panel and self-documentation", "Панель и самодокументирование",
     ("panel", "docs", "agent_prompt", "health", "admin_hint")),
    ("State and limits", "Состояние и лимиты",
     ("quick", "limits_get", "limits_set", "state", "events", "requests", "system_report")),
    ("Tunnel", "Туннель", ("tunnel", "tunnel_config", "tunnel_provider", "tunnel_install")),
    ("Skills and tools", "Навыки и инструменты",
     ("skills", "skills_one", "skills_document", "skills_bundle", "skills_validate",
      "skills_sources", "skills_download", "skills_downloaded", "skills_downloaded_remove",
      "skills_check_updates", "skills_update",
      "tools", "tool_plan", "tool_install")),
    ("MCP client", "MCP-клиент", ("mcp_status", "mcp_presets", "mcp_docs", "mcp_docs_call",
                                 "mcp_connect", "mcp_disconnect", "mcp_tools", "mcp_call",
                                 "mcp_config_get", "mcp_config_set", "mcp_enable", "mcp_delete",
                                 "mcp_health", "mcp_update", "mcp_rollback",
                                 "mcp_catalogue", "mcp_catalogue_add")),
    ("MCP server", "MCP-сервер", ("mcp_server_tools", "mcp_server_call")),
    ("Configurations and system actions", "Конфигурации и системные действия",
     ("configs", "configs_scan", "config_edit", "system_action")),
    ("Approval queue", "Очередь подтверждений",
     ("commands_queue", "plans_queue", "command_approve", "command_reject", "command_get")),
    ("Full access (UZHAS)", "Полный доступ (У.Ж.А.С.)",
     ("full_access_state", "full_access_config", "full_access_passphrase",
      "full_access_run", "full_access_job", "full_access_stop")),
    ("Workspace and sandbox", "Workspace и песочница",
     ("workspace", "workspace_job", "yolo_run")),
    ("Public upload", "Публичная загрузка",
     ("public_asset", "public_asset_preflight", "public_upload", "public_upload_preflight",
      "public_media", "public_media_preflight", "public_docs", "public_docs_preflight",
      "public_archive", "public_archive_preflight")),
)

HEADER_EN = """# NerveForge API (generated)

{switcher}

> This file is produced by `python3 scripts/gen_api_doc.py` from the live route
> table (`src/nerveforge/http/router.py`). Do not edit it by hand: CI fails when
> the document drifts from the code (`python3 scripts/gen_api_doc.py --check`).

Every protected route requires `Authorization: Bearer <TOKEN>`. Without a token
only the panel, `/api/health`, `/api/docs`, `/llms.txt`, `/api/agent-prompt` and
the public uploads are reachable. Bodies are JSON objects; errors are
`{{"error": "..."}}` with a `400`/`401`/`403`/`404`/`405`/`409`/`429` status.

"""

HEADER_RU = """# NerveForge API (сгенерировано)

{switcher}

> Файл создан `python3 scripts/gen_api_doc.py` из живой таблицы маршрутов
> (`src/nerveforge/http/router.py`). Не редактируйте вручную: CI падает,
> если документ расходится с кодом (`python3 scripts/gen_api_doc.py --check`).

Все защищённые маршруты требуют заголовок `Authorization: Bearer <TOKEN>`.
Без токена доступны только панель, `/api/health`, `/api/docs`, `/llms.txt`,
`/api/agent-prompt` и публичные загрузки. Тело — JSON-объект, ошибки —
`{{"error": "..."}}` с кодом `400`/`401`/`403`/`404`/`405`/`409`/`429`.

"""

COLUMNS = {
    "en": ("| Method | Path | Token | Purpose |\n|---|---|---|---|\n", "No", "Not described"),
    "ru": ("| Метод | Путь | Токен | Назначение |\n|---|---|---|---|\n", "нет", "Не описано"),
}


def _paths(route) -> str:
    parts = list(route.exact) + [f"{p}*" for p in route.prefixes]
    if route.pattern is not None:
        parts.append(route.pattern.pattern)
    return ", ".join(f"`{p}`" for p in parts) or "—"


def _row(route, lang: str) -> str:
    entries = DESCRIPTIONS.get(route.name)
    if entries is None:
        title, description = "TODO", "" if lang == "en" else "TODO: описать маршрут"
    elif lang == "en":
        title, description = entries[0], entries[1]
    else:
        title, description = entries[2], entries[3]
    methods = "/".join(route.methods)
    token = COLUMNS[lang][1] if route.public else "Bearer"
    note = f"**{title}.** {description}" if description else f"**{title}.**"
    return f"| `{methods}` | {_paths(route)} | {token} | {note} |"


def render(table, lang: str = "en") -> str:
    index = 0 if lang == "en" else 1
    header = (HEADER_EN if lang == "en" else HEADER_RU).format(
        switcher=SWITCHER_EN if lang == "en" else SWITCHER_RU)
    columns = COLUMNS[lang][0]
    by_name = {route.name: route for route in table.routes}
    used: set[str] = set()
    chunks = [header]
    for titles in SECTIONS:
        names = titles[2] if isinstance(titles[2], tuple) else titles[2:]
        rows = [by_name[name] for name in names if name in by_name]
        if not rows:
            continue
        used.update(route.name for route in rows)
        chunks.append(f"## {titles[index]}\n\n{columns}"
                      + "\n".join(_row(route, lang) for route in rows) + "\n\n")
    leftovers = [route for route in table.routes if route.name not in used]
    if leftovers:
        chunks.append(f"## {COLUMNS[lang][2]}\n\n{columns}"
                      + "\n".join(_row(route, lang) for route in leftovers) + "\n\n")
    return "".join(chunks)


def build(lang: str = "en") -> str:
    from nerveforge.http.app import build_routes_only

    return render(build_routes_only(), lang)


def _targets() -> tuple[tuple[Path, str], ...]:
    return ((DOC_EN, "en"), (DOC_RU, "ru"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate docs/API.md and docs/ru/API.md")
    parser.add_argument("--check", action="store_true", help="fail when a generated document is stale")
    args = parser.parse_args(argv)

    stale = []
    for path, lang in _targets():
        text = build(lang)
        if args.check:
            current = path.read_text(encoding="utf-8") if path.exists() else ""
            if current != text:
                stale.append(path.relative_to(ROOT))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"{path.relative_to(ROOT)}: обновлён ({len(text.splitlines())} строк)")
    if args.check:
        if stale:
            for path in stale:
                print(f"{path} устарел: запустите python3 scripts/gen_api_doc.py", file=sys.stderr)
            return 1
        print("docs/API.md и docs/ru/API.md соответствуют маршрутам")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
