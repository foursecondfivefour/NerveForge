# Contributing

[English](../../CONTRIBUTING.md) · **Русский**

## Перед отправкой

```bash
python3 -m compileall -q src tests run.py
python3 -m ruff check src tests scripts
python3 -m unittest discover -s tests -v
for f in static/app.js static/ui/*.js static/ui/*/*.js; do node --check "$f"; done
python3 scripts/gen_api_doc.py --check      # docs/API.md соответствует маршрутам
python3 scripts/bump_version.py "$(cat VERSION)" --check
```

Прогоняйте набор на Linux и Windows. Локальная проверка на Windows требует
реального запуска PowerShell/CMD: моки на Linux не проверяют поведение
процессов Windows.

## Архитектура: куда что класть

| Слой | Каталог | Правило |
|---|---|---|
| Транспорт | `http/` | только разбор запроса и ответ; никакой бизнес-логики |
| Маршруты | `http/routes/` | одна функция на маршрут, регистрация — в `register(table, ctx)` |
| Сервисы | `services/` | операции над состоянием; получают `AppContext`, не читают глобалы |
| Состояние | `service/state.py` | единственный изменяемый объект, всё под одним `RLock` |
| Инфраструктура | `core/` | `AuditLog`, `JobStore`, `Limits`, `RateLimiter`, `safe_path`, `process` |
| Провайдеры | `tunnel/`, `config/` | внешние процессы и файлы; каждый умеет остановить себя сам |
| Точка сборки | `bridge.py` | порт, токен, серверы, запуск; не более ~300 строк |

### Запрет глобалов

Новый модуль не заводит изменяемых глобалов состояния. Всё, что меняется в
рантайме, живёт в `ReceiverState` (или в объекте-менеджере вида
`TunnelManager`), и получает его параметром. Причины:

- глобалы ломают изоляцию тестов: один тест протекает в другой;
- глобалы уже приводили к багам (`_tunnel_mode` не сбрасывался после падения
  `tailscale funnel`, и `stop_tailscale` не срабатывал);
- их нельзя создать дважды — нельзя поднять два приёмника в одном процессе.

Допустимо: константы, `Enum`, реестры, логгеры, `typing`-алиасы.

### Импорт без побочных эффектов

`import nerveforge.bridge` не создаёт каталогов и не читает токен. Побочные
эффекты — только в явном `bootstrap()` и в `main()`. Это закреплено тестами
`tests/test_http_layer.py::ImportSideEffectTests`.

### Проверка путей

Только через `core/safe_path.py`:

```python
from ..core.safe_path import PathPolicy, resolve_within

target = resolve_within(raw, root, PathPolicy(relative_only=True, forbid_symlinks=True))
```

Не вызывайте `Path(raw).resolve()` напрямую: раскрытие `~` и `..` без корня —
это выход за границу workspace.

### Завершение процессов

Только через `core/process.py` (`process_options`, `signal_tree`,
`terminate_all`). Он ставит ребёнка в отдельную группу (`start_new_session` /
`CREATE_NEW_PROCESS_GROUP`) и гасит всё дерево: на POSIX — `killpg` с
эскалацией до `SIGKILL`, на Windows — `taskkill /T /F`.

## Безопасность: что нельзя ослаблять

- Токен выдаёт только loopback-слушатель `127.0.0.1:8767`; публичный слушатель
  отвечает `403` всегда (см. `docs/ADR/0001-loopback-bootstrap.md`).
- Полный доступ не включён по умолчанию и требует кодовой фразы; локальная
  арматура остаётся loopback-only.
- Системные изменения — только через очередь подтверждений, без «универсального
  root-шелла».
- Не расширяйте allowlist расширений публичных загрузок и не снимайте квоты
  (64 КиБ, 5/мин, 30/час).
- CORS — только на `/api/public/*`.
- Новая защищённая ручка обязана попасть в `PROTECTED_GET`/`PROTECTED_POST` в
  `tests/test_http_layer.py`.

Если изменение касается одного из этих пунктов — опишите его в PR отдельным
абзацем и добавьте тест, который падает без вашей правки.

## Документация

- `docs/API.md` генерируется: `python3 scripts/gen_api_doc.py`. Добавили
  маршрут — добавьте описание в `DESCRIPTIONS` там же, иначе упадёт
  `tests/test_release_metrics.py`.
- Решения, которые дорого пересматривать, оформляйте как ADR в `docs/ADR/`.
- Версию меняет только `python3 scripts/bump_version.py X.Y.Z`; он же умеет
  `--check`.

## Коммиты и PR

- Один логический шаг — один коммит, тесты зелёные на каждом.
- В описании PR: что изменилось в поведении, какие инварианты затронуты, что
  осталось непроверенным (реальный Windows, реальный туннель, Android).
