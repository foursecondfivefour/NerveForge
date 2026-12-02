# Разработка и проверки

[English](../DEVELOPMENT.md) · **Русский**

## Требования

- Python 3.10 или новее; приложение использует только стандартную библиотеку.
- Node.js нужен только для проверки синтаксиса JavaScript.
- На Windows `setup_windows.ps1` разбирает PowerShell; CI выполняет эту проверку на раннере Windows.
- Тесты песочницы Linux в CI построены на моках. Для проверки реальной изоляции нужен хост Mint/Ubuntu с установленными Bubblewrap и `prlimit`.

## Локальные проверки

Из корня репозитория:

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests run.py
find static -name '*.js' -print0 | xargs -0 -n1 node --check
bash -n setup.sh
python3 scripts/gen_api_doc.py --check         # docs/API.md актуален
python3 scripts/bump_version.py --check        # версия одна на все артефакты
python3 scripts/check_docs.py                  # EN/RU не разъехались
```

Скачивание в CI не проверить: песочница блокирует `release-assets.githubusercontent.com`. Поэтому
установщик тестируется офлайн — на локальных архивах и подменённом `urlopen`: zip с каталогом
внутри, тарбол, неверный хеш, отсутствующий член. Если трогаете `toolkit/installer.py`, добавляйте
такой же случай, а не живое скачивание.

На Windows запускайте Python- и Node-проверки из PowerShell. GitHub Actions
(`.github/workflows/ci.yml`) выполняет те же проверки на Linux (Python 3.10/3.12) и Windows; при этом
полный чек-лист стоит прогнать локально на каждой платформе, которую вы трогали.

Дополнительные инструменты разработки (не рантайм-зависимости) перечислены в `requirements-dev.txt`:

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m ruff check src tests scripts
python3 -m mypy
python3 -m coverage run -m unittest discover -s tests && python3 -m coverage report
```

У версии один источник истины (`src/nerveforge/_version.py`); используйте
`python3 scripts/bump_version.py X.Y.Z` вместо ручной правки строк версии. Тот же скрипт сверяет все
артефакты сразу: `python3 scripts/bump_version.py --check`.

У инструментария есть свой справочник — скиллы, каталог инструментов, установщик и MCP — в
[docs/TOOLKIT.md](../TOOLKIT.md). Его запись о решении —
[docs/ADR/0006-toolkit-safety.md](../ADR/0006-toolkit-safety.md).

`docs/API.md` и `docs/ru/API.md` генерируются из живой таблицы маршрутов:

```bash
python3 scripts/gen_api_doc.py           # пересобрать после добавления маршрута
python3 scripts/gen_api_doc.py --check   # упасть, если документ устарел
```

Обе проверки выполняются и как unit-тесты (`tests/test_release_metrics.py`), поэтому маршрут без
описания или версия, поднятая лишь в одном месте, ломают набор.

## Документация на двух языках

Каждый документ существует на английском по каноническому пути и на русском в `docs/ru/` с тем же
именем файла. Каждый файл начинается со строки-переключателя (`**English** · [Русский](…)`).
Проверка сверяет структуру, ссылки, число блоков кода и строки версий:

```bash
python3 scripts/check_docs.py
```

## Организация тестов

- `test_bridge_platform_api.py`: авторизация, отчёт о платформе, отказ выключенному раннеру, арматура только с loopback.
- `test_v7_features.py`: кодовая фраза полного доступа, удалённая арматура, произвольные команды, `cwd`, разблокировка workspace, состояние туннеля, очередь `POST /api/tunnel/config`, разбор URL Tailscale.
- `test_tunnel_lifecycle.py`: коды возврата (`0/1/2/3`), сигналы, семантика старта/остановки провайдеров, канал заявок и ошибок туннеля, завершение деревьев процессов.
- `test_public_script_endpoint.py`: область публичной загрузки, отсутствие требования токена, CORS-preflight, rate limit, создание без перезаписи.
- `test_workspace_manager.py`: обход путей, защита от symlink/reparse, ограниченные файлы, создание публичных файлов, отсутствие небезопасного фолбэка на Windows.
- `test_windows_support.py`: выбор оболочки, семантика таймеров, отмена процессов, работа с путями Windows.
- `test_tunnel_url.py`: URL API Cloudflare из текста ошибки не должен приниматься за выданный Quick Tunnel.
- `test_release_metrics.py`: `docs/API.md` соответствует таблице маршрутов, у каждого маршрута есть описание, публичными помечены только ожидаемые, версии во всех артефактах совпадают.
- Tailscale: вручную проверьте `tailscale funnel --bg --https=443 <port>` и `tailscale funnel status --json` на реальном tailnet (в CI tailnet нет).
- `test_elevated_mode.py`: явное подтверждение перед запуском с правами администратора.

## Чек-лист изменения

1. Изучите существующее поведение и тесты до правки; избегайте посторонней уборки и восстановления удалённых версий.
2. Сохраняйте раздельные границы авторизации: локальные переключатели, API под bearer-токеном и явно публичные роуты загрузки.
3. На каждое изменение поведения добавляйте точечный регрессионный тест, включая негативные сценарии для путей и лимитов.
4. При изменении наблюдаемого поведения обновляйте `README.md`, `SECURITY.md`, `CHANGELOG.md`, `VERSION` и соответствующие `docs/`. Пересоберите `docs/API.md`; для решений, которые дорого пересматривать, добавьте ADR в `docs/ADR/`.
5. Прогоняйте проверки выше. Не называйте моки Linux реальной проверкой Windows.
6. Для сгенерированных скриптов и файлов сборки запустите их (или хотя бы проверьте синтаксис), прежде чем утверждать, что они работают.
7. Русский перевод в `docs/ru/` обновляется в том же коммите, а затем запускается `python3 scripts/check_docs.py`. Изменение только на английском валит CI.
