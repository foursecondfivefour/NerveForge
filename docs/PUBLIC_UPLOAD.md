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

## Streaming uploads up to 5 GiB (8.0.0)

The JSON drop box above is for small text. Large files take a different shape: the body **is** the
file, and it is written to disk in 1 MiB chunks, so a 5 GiB upload costs about 5 MiB of memory, not
5 GiB. Memory does not grow with the file.

Three routes, one per class. They exist separately so that raising a video limit cannot widen what a
document route accepts:

| Route | Extensions | Lands in | Budget |
|---|---|---|---|
| `/api/public/media` | mp3, wav, flac, ogg, m4a, aac, opus, wma, mp4, mkv, mov, webm, avi, … | `inbox/media` | 3/min, 20/h |
| `/api/public/docs` | pdf, docx, xlsx, pptx, odt, ods, rtf, epub, … | `inbox/docs` | 3/min, 20/h |
| `/api/public/archive` | zip, 7z, tar, gz, tgz, bz2, xz, zst, rar | `inbox/archive` | 3/min, 20/h |

`/api/public/scripts` also accepts a raw body now, and keeps its own 5/min budget. Sending
`Content-Type: application/json` there still means the old JSON document, so existing integrations
are unaffected.

`Content-Length` is **required** — without it the transfer cannot be bounded, and the request is
refused before the body is read.

```bash
curl -sS -X POST https://<tunnel>/api/public/archive?filename=assets.zip \
  -H 'Content-Type: application/octet-stream' \
  --data-binary @assets.zip
```

Or put the name in a header instead of the query string (neither is trusted as a path — the name is
validated either way):

```bash
curl -sS -X POST https://<tunnel>/api/public/media \
  -H 'X-Filename: soundtrack.flac' \
  -H 'Content-Type: application/octet-stream' \
  --data-binary @soundtrack.flac
```

Response `201`:

```json
{"ok": true, "path": "assets.zip", "bytes": 209715200,
 "sha256": "0074560e…", "kind": "archive",
 "endpoint": "/api/public/archive", "store": "inbox/archive"}
```

`sha256` is computed during the write, so you can verify the transfer without a second pass.

### What is refused, and when

| Situation | Response | Body read? |
|---|---|---|
| Over 5 GiB declared | `413` | no |
| Missing or `0` `Content-Length` | `400` | no |
| Extension not in the class list | `400` | no |
| Name with `/`, `\`, `..`, control chars, device name | `400` | no |
| Name already taken in the target directory | `409` | no |
| Budget exhausted | `429` | no |
| Connection drops mid-transfer | — | partial file deleted |

"Body read? no" is the point of checking first: an oversized upload is rejected in microseconds
instead of after pushing gigabytes through the link.

### Verifying without moving 5 GiB

You do not need a fast connection to be sure the path works. Declare a large `Content-Length` and
send nothing — the refusal comes back immediately:

```bash
curl -sS -X POST https://<tunnel>/api/public/archive?filename=x.zip \
  -H "Content-Length: 6442450944" --max-time 2 -w ' [%{http_code}]\n'
# {"error": "archive uploads are limited to 5 GiB"} [413]
```

Then a small real file pins the write path, and `sha256` confirms the bytes:

```bash
head -c 2000000 /dev/urandom > /tmp/probe.zip
curl -sS -X POST https://<tunnel>/api/public/archive?filename=probe.zip \
  --data-binary @/tmp/probe.zip
sha256sum /tmp/probe.zip        # must match the sha256 in the response
```

That proves streaming, hashing and placement. The only thing it does not prove is throughput over
your own link, which is exactly what you cannot test with a slow connection — the server side does
not change with file size.
