# NerveForge API (сгенерировано)

[English](../API.md) · **Русский**

> Файл создан `python3 scripts/gen_api_doc.py` из живой таблицы маршрутов
> (`src/nerveforge/http/router.py`). Не редактируйте вручную: CI падает,
> если документ расходится с кодом (`python3 scripts/gen_api_doc.py --check`).

Все защищённые маршруты требуют заголовок `Authorization: Bearer <TOKEN>`.
Без токена доступны только панель, `/api/health`, `/api/docs`, `/llms.txt`,
`/api/agent-prompt` и публичные загрузки. Тело — JSON-объект, ошибки —
`{"error": "..."}` с кодом `400`/`401`/`403`/`404`/`405`/`409`/`429`.

## Панель и самодокументирование

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `GET` | `/`, `/index.html`, `/static/*`, `/assets/*` | нет | **Панель.** `index.html` и все ассеты в `/static/` и `/assets/`; только `.html`, `.css`, `.js`, `.json`, `.svg`, `.png`, `.webp`, `.ico`, `.woff2`. Без токена. |
| `GET` | `/llms.txt`, `/api/docs`, `/docs` | нет | **Документация для агентов.** Markdown-справка по API (тот же текст в `/api/docs`). |
| `GET` | `/api/agent-prompt` | нет | **Промпт для агента.** Готовый системный промпт и список эндпоинтов. |
| `GET` | `/api/health` | нет | **Проверка живости.** `{"ok": true}`; используется туннелем при старте. |
| `GET` | `/api/admin-hint` | нет | **Адрес админ-слушателя.** `local_admin_url` loopback-слушателя. Публичный, токена не раскрывает: панели нужен адрес до того, как она попросит токен. |

## Состояние и лимиты

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `GET` | `/api/quick` | Bearer | **Сводка состояния.** Платформа, оболочки, туннель, полный доступ, лимиты, allowlist загрузок, `local_admin_url`, `phrase`. |
| `GET` | `/api/limits` | Bearer | **Читать лимиты.** Текущие лимиты команд/вывода/тела. |
| `POST` | `/api/limits` | Bearer | **Задать лимиты.** `max_command_mb`, `max_output_mb`, `max_body_mb`; 0 и `false` отклоняются. |
| `GET` | `/api/state` | Bearer | **Состояние очереди.** Очередь подтверждений, флаги YOLO/полного доступа. |
| `GET` | `/api/events` | Bearer | **События.** Кольцевой буфер событий загрузок и конфигураций. |
| `GET` | `/api/requests` | Bearer | **Журнал HTTP.** Последние запросы, `?limit=` до 1000. |
| `GET` | `/api/system/report` | Bearer | **Отчёт о системе.** ОС, оболочки, песочница, пути конфигураций. |

## Туннель

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `GET` | `/api/tunnel` | Bearer | **Состояние туннеля.** `mode`, `url`, `updated_at`, `pending` (есть неприменённая заявка), `error` (почему не удалось последнее переключение, или `null`). |
| `POST` | `/api/tunnel/config` | Bearer | **Переключить туннель.** `{"mode": "cloudflared"|"tailscale"|"none"}`. Отвечает `202`: заявку применяет процесс, владеющий туннелем. Отвечает `409`, если провайдер не установлен: отсутствующая программа не ждёт таймаута. |
| `GET` | `/api/tunnel/provider` | Bearer | **Состояние провайдера туннеля.** Откуда берётся cloudflared: `installed_here`, `path`, `source` (`downloaded`|`path`|`null`), `expected` (куда ляжет скачивание) и ассет релиза, которого ждёт `platform`. Локальная копия приоритетнее `PATH`. |
| `POST` | `/api/tunnel/install` | Bearer | **Скачать cloudflared.** `{"force": bool}` (необязательно; остальное — `400`). Берёт последний релиз, сверяет SHA-256 из того же ответа GitHub и кладёт файл в папку данных с правами `0700` — без root и без правки `PATH`. Отвечает `201` с `path`, `version`, `sha256`; `200 {"skipped": true}`, если копия уже есть, а `force` не передан; `409`, если скачивание сорвалось или хеш не совпал, — недокачанный файл не остаётся. Занимает 20-60 с (~40-55 МБ). |

## Конфигурации и системные действия

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `GET` | `/api/configs` | Bearer | **Снапшоты конфигураций.** Состояние монитора systemd/autostart. |
| `POST` | `/api/configs/scan` | Bearer | **Пересканировать конфигурации.** Создаёт или обновляет baseline и возвращает дрейф. |
| `POST` | `/api/config-edits` | Bearer | **Правка конфигурации.** Требует подтверждения; проверяет хеш файла и symlink-гонки. |
| `POST` | `/api/system-actions` | Bearer | **Системное действие.** `restart`/`enable`/`disable` юнита; только через очередь подтверждений. |

## Очередь подтверждений

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `POST` | `/api/commands` | Bearer | **Заявка на команду.** `{"command": "..."}`; ждёт подтверждения в панели. |
| `POST` | `/api/plans` | Bearer | **Заявка на план.** Список шагов, каждый подтверждается отдельно. |
| `POST` | `^/api/commands/[^/]+/approve$` | Bearer | **Подтвердить команду.** `POST /api/commands/<id>/approve`. |
| `POST` | `^/api/commands/[^/]+/reject$` | Bearer | **Отклонить команду.** `POST /api/commands/<id>/reject`. |
| `GET` | `/api/commands/*` | Bearer | **Статус команды.** `GET /api/commands/<id>`. |

## Полный доступ (У.Ж.А.С.)

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `GET` | `/api/full-access/state`, `/api/uzhas/state` | Bearer | **Состояние полного доступа.** `armed`, остаток таймера, активная задача. |
| `POST` | `/api/full-access/config`, `/api/uzhas/config` | Bearer | **Включить/выключить полный доступ.** `armed`, `duration_seconds`, `confirmation` (кодовая фраза). |
| `POST` | `/api/full-access/run`, `/api/uzhas/run` | Bearer | **Команда полного доступа.** `command`, `timeout_seconds`, `sudo`, `shell`, `cwd`; отвечает `202`. |
| `GET` | `^/api/(?:full-access|uzhas)/jobs/[^/]+$` | Bearer | **Статус задачи полного доступа.** `GET /api/full-access/jobs/<id>` (алиас `/api/uzhas/jobs/<id>`). |
| `POST` | `/api/full-access/stop` | Bearer | **Немедленная остановка.** Гасит все деревья процессов полного доступа. |

## Workspace и песочница

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `POST` | `/api/workspace/*` | Bearer | **Файловые операции.** `list`, `read`, `write`, `run` по префиксу `/api/workspace/`. |
| `GET` | `/api/workspace/jobs/*` | Bearer | **Статус задачи workspace.** `GET /api/workspace/jobs/<id>`, только при разблокированной песочнице. |
| `POST` | `/api/yolo/run` | Bearer | **Запуск в песочнице.** Команда внутри `bwrap`-песочницы корня workspace. |

## Публичная загрузка

| Метод | Путь | Токен | Назначение |
|---|---|---|---|
| `POST` | `/api/public/assets` | нет | **Загрузка ассетов.** Без токена, только создание: прежний JSON-дропбокс, 64 КиБ текста, allowlist расширений. |
| `OPTIONS` | `/api/public/assets` | нет | **Preflight ассетов.** CORS-preflight для JSON-дропбокса. |
| `POST` | `/api/public/scripts` | нет | **Публичная загрузка.** Без токена, только создание: до 5 ГиБ, allowlist расширений, 5/мин и 30/час. JSON-тело (совместимость, 64 КиБ текста) или raw-тело потоком на диск; имя берётся из `X-Filename` или `?filename=`. |
| `OPTIONS` | `/api/public/scripts` | нет | **Preflight загрузки.** CORS-preflight; разрешает заголовок `X-Filename`. |
| `POST` | `/api/public/media` | нет | **Загрузка медиа.** Без токена, только создание, потоком: аудио, видео, изображения. До 5 ГиБ, попадает в `inbox/media`, 3/мин и 20/час. |
| `OPTIONS` | `/api/public/media` | нет | **Preflight медиа.** CORS-preflight для загрузки медиа. |
| `POST` | `/api/public/docs` | нет | **Загрузка документов.** Без токена, только создание, потоком: pdf, office, epub. До 5 ГиБ, попадает в `inbox/docs`, 3/мин и 20/час. |
| `OPTIONS` | `/api/public/docs` | нет | **Preflight документов.** CORS-preflight для загрузки документов. |
| `POST` | `/api/public/archive` | нет | **Загрузка архивов.** Без токена, только создание, потоком: zip, 7z, tar, gz, xz. До 5 ГиБ, попадает в `inbox/archive`, 3/мин и 20/час. |
| `OPTIONS` | `/api/public/archive` | нет | **Preflight архивов.** CORS-preflight для загрузки архивов. |

