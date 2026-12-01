# Public file upload

**English** · [Русский](ru/PUBLIC_UPLOAD.md)

NerveForge offers a deliberately unauthenticated upload path so that an online agent can create
text files through the public tunnel without ever holding the bridge's bearer token.

> **Risk:** anyone who knows the public tunnel URL can call these routes. A created
> `.sh`/`.py`/`.ps1` is executable code: if you (or a build) run it, it runs with your privileges.
> Limits and path rules are not authentication. Use this on an isolated test machine only and never
> run NerveForge as administrator.

## Routes

### `POST /api/public/scripts`

Creates a new `.cs` file (legacy compatibility) in the workspace root.

### `POST /api/public/assets`

Creates a new text file with an allowlisted extension in the workspace root.

Both accept JSON with exactly these fields:

```json
{
  "filename": "deploy.sh",
  "content": "#!/bin/sh\necho hello\n"
}
```

Send `Content-Type: application/json`. No `Authorization` header is needed. CORS preflight is
enabled on these two routes only.

## Allowed extensions

The full list is served by `GET /api/quick` → `capabilities.public_upload.extensions` (about 50
extensions): shell scripts (`.sh`, `.bash`, `.zsh`, `.fish`, `.ps1`, `.bat`, `.cmd`),
Python/JS/other languages, configs (`.json`, `.yaml`, `.toml`, `.ini`, `.conf`, `.service`,
`.desktop`), build files (`.dockerfile`, `.containerfile`), plus `.cs`/`.shader` for Unity.

Add your own extensions with an environment variable before starting:

```bash
export NERVEFORGE_PUBLIC_UPLOAD_EXTRA=".unity,.prefab,.lua"
```

Binary formats (`.exe`, `.so`, `.zip`, `.bin`), files without an extension and any path containing
`/`, `\` or `:` are rejected.

## Limits

- Workspace root only: subdirectories and absolute paths are forbidden.
- **Create-only:** an existing file is never overwritten (`409`).
- Up to 64 KiB of content, UTF-8 only, no NUL bytes.
- 5 requests per minute and 30 per hour, globally (IP headers are not trusted behind a tunnel).

## Try it

```bash
curl -sS -X POST https://<tunnel>/api/public/assets \
  -H 'Content-Type: application/json' \
  -d '{"filename":"deploy.sh","content":"#!/bin/sh\necho hi\n"}'
```

Response `201`:

```json
{"ok": true, "result": {"ok": true, "path": "deploy.sh", "bytes": 18}}
```

Inspect the current limits and allowlist:

```bash
curl -sS -H "Authorization: Bearer $TOKEN" https://<tunnel>/api/quick | jq '.capabilities.public_upload'
```
