# Публичная загрузка файлов

[English](../PUBLIC_UPLOAD.md) · **Русский**

NerveForge предоставляет намеренно неаутентифицированный путь загрузки, чтобы онлайн-агент мог создавать текстовые файлы через публичный туннель, не получая bearer-токен моста.

> **Риск:** любой, кто знает публичный URL туннеля, может вызвать эти роуты. Созданный `.sh`/`.py`/`.ps1` — это исполняемый код: если вы (или сборка) его запустите, он выполнится с вашими правами. Лимиты и ограничения путей не являются аутентификацией. Используйте только на изолированной тестовой машине; не запускайте NerveForge от администратора.

## Роуты

### `POST /api/public/scripts`

Создаёт новый `.cs`-файл (legacy-совместимость) в корне workspace.

### `POST /api/public/assets`

Создаёт новый текстовый файл с разрешённым расширением в корне workspace.

Оба принимают JSON ровно с этими полями:

```json
{
  "filename": "deploy.sh",
  "content": "#!/bin/sh\necho hello\n"
}
```

Отправляйте `Content-Type: application/json`. Заголовок `Authorization` не нужен. CORS-preflight включён только на этих двух роутах.

## Разрешённые расширения

Полный список отдаёт `GET /api/quick` → `capabilities.public_upload.extensions` (≈50 расширений): shell-скрипты (`.sh`, `.bash`, `.zsh`, `.fish`, `.ps1`, `.bat`, `.cmd`), Python/JS/другие языки, конфиги (`.json`, `.yaml`, `.toml`, `.ini`, `.conf`, `.service`, `.desktop`), сборка (`.dockerfile`, `.containerfile`), плюс `.cs`/`.shader` для Unity.

Свои расширения добавляются через переменную окружения перед запуском:

```bash
export NERVEFORGE_PUBLIC_UPLOAD_EXTRA=".unity,.prefab,.lua"
```

Бинарные форматы (`.exe`, `.so`, `.zip`, `.bin`), файлы без расширения и любые пути с `/`, `\` или `:` отклоняются.

## Ограничения

- Только корень workspace: подкаталоги и абсолютные пути запрещены.
- Только **создание**: существующий файл никогда не перезаписывается (`409`).
- До 64 KiB содержимого, только UTF-8 без NUL-байтов.
- 5 запросов в минуту и 30 в час суммарно (глобально, IP-заголовки за туннелем не доверяются).

## Проверка

```bash
curl -sS -X POST https://<туннель>/api/public/assets \
  -H 'Content-Type: application/json' \
  -d '{"filename":"deploy.sh","content":"#!/bin/sh\necho hi\n"}'
```

Ответ `201`:

```json
{"ok": true, "result": {"ok": true, "path": "deploy.sh", "bytes": 18}}
```

Проверить текущие лимиты и allowlist можно так:

```bash
curl -sS -H "Authorization: Bearer $TOKEN" https://<туннель>/api/quick | jq '.capabilities.public_upload'
```
