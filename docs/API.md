# NerveForge API (generated)

**English** · [Русский](ru/API.md)

> This file is produced by `python3 scripts/gen_api_doc.py` from the live route
> table (`src/nerveforge/http/router.py`). Do not edit it by hand: CI fails when
> the document drifts from the code (`python3 scripts/gen_api_doc.py --check`).

Every protected route requires `Authorization: Bearer <TOKEN>`. Without a token
only the panel, `/api/health`, `/api/docs`, `/llms.txt`, `/api/agent-prompt` and
the public uploads are reachable. Bodies are JSON objects; errors are
`{"error": "..."}` with a `400`/`401`/`403`/`404`/`405`/`409`/`429` status.

## Panel and self-documentation

| Method | Path | Token | Purpose |
|---|---|---|---|
| `GET` | `/`, `/index.html`, `/static/*`, `/assets/*` | No | **Panel.** `index.html` plus every asset under `/static/` and `/assets/`; only `.html`, `.css`, `.js`, `.json`, `.svg`, `.png`, `.webp`, `.ico`, `.woff2`. No token. |
| `GET` | `/llms.txt`, `/api/docs`, `/docs` | No | **Agent documentation.** Markdown API manual (same text as `/api/docs`). |
| `GET` | `/api/agent-prompt` | No | **Agent prompt.** Ready-made system prompt and endpoint list. |
| `GET` | `/api/health` | No | **Liveness probe.** `{"ok": true}`; used by the tunnel at startup. |
| `GET` | `/api/admin-hint` | No | **Admin listener address.** `local_admin_url` of the loopback listener. Public, and says nothing about the token: the panel needs the address before it can ask for one. |

## State and limits

| Method | Path | Token | Purpose |
|---|---|---|---|
| `GET` | `/api/quick` | Bearer | **State summary.** Platform, shells, tunnel, full access, limits, upload allowlist, `local_admin_url`, `phrase`. |
| `GET` | `/api/limits` | Bearer | **Read limits.** Current command/output/body limits. |
| `POST` | `/api/limits` | Bearer | **Set limits.** `max_command_mb`, `max_output_mb`, `max_body_mb`; 0 and `false` are rejected. |
| `GET` | `/api/state` | Bearer | **Queue state.** Approval queue and the YOLO/full-access flags. |
| `GET` | `/api/events` | Bearer | **Events.** Ring buffer of upload and configuration events. |
| `GET` | `/api/requests` | Bearer | **HTTP journal.** Recent requests, `?limit=` up to 1000. |
| `GET` | `/api/system/report` | Bearer | **System report.** OS, shells, sandbox, configuration paths. |

## Tunnel

| Method | Path | Token | Purpose |
|---|---|---|---|
| `GET` | `/api/tunnel` | Bearer | **Tunnel state.** `mode`, `url`, `updated_at`, `pending` (a request is queued), `error` (why the last switch failed, or `null`). |
| `POST` | `/api/tunnel/config` | Bearer | **Switch tunnel.** `{"mode": "cloudflared"|"tailscale"|"none"}`. Answers `202`: the process that owns the tunnel applies the request. Answers `409` when that provider is not installed, so a missing binary never waits for a timeout. |
| `GET` | `/api/tunnel/provider` | Bearer | **Tunnel provider status.** Where cloudflared comes from: `installed_here`, `path`, `source` (`downloaded`|`path`|`null`), `expected` (where a download would land) and the release asset `platform` expects. Local copy wins over `PATH`. |
| `POST` | `/api/tunnel/install` | Bearer | **Download cloudflared.** `{"force": bool}` (optional; anything else is a `400`). Fetches the latest release, verifies the SHA-256 from the same GitHub response, and writes it to the data directory with mode `0700` — no root, no `PATH` change. Answers `201` with `path`, `version`, `sha256`; `200 {"skipped": true}` when a copy is already there and `force` was not set; `409` when the download fails or the digest does not match, and no partial file is left behind. Takes 20-60 s (~40-55 MB). |

## Configurations and system actions

| Method | Path | Token | Purpose |
|---|---|---|---|
| `GET` | `/api/configs` | Bearer | **Configuration snapshots.** State of the systemd/autostart monitor. |
| `POST` | `/api/configs/scan` | Bearer | **Rescan configurations.** Creates or updates the baseline and returns the drift. |
| `POST` | `/api/config-edits` | Bearer | **Edit configuration.** Requires approval; checks the file hash and symlink races. |
| `POST` | `/api/system-actions` | Bearer | **System action.** `restart`/`enable`/`disable` a unit; approval queue only. |

## Approval queue

| Method | Path | Token | Purpose |
|---|---|---|---|
| `POST` | `/api/commands` | Bearer | **Command request.** `{"command": "..."}`; waits for approval in the panel. |
| `POST` | `/api/plans` | Bearer | **Plan request.** A list of steps, each approved separately. |
| `POST` | `^/api/commands/[^/]+/approve$` | Bearer | **Approve command.** `POST /api/commands/<id>/approve`. |
| `POST` | `^/api/commands/[^/]+/reject$` | Bearer | **Reject command.** `POST /api/commands/<id>/reject`. |
| `GET` | `/api/commands/*` | Bearer | **Command status.** `GET /api/commands/<id>`. |

## Full access (UZHAS)

| Method | Path | Token | Purpose |
|---|---|---|---|
| `GET` | `/api/full-access/state`, `/api/uzhas/state` | Bearer | **Full access state.** `armed`, remaining timer, active job. |
| `POST` | `/api/full-access/config`, `/api/uzhas/config` | Bearer | **Arm/disarm full access.** `armed`, `duration_seconds`, `confirmation` (passphrase). |
| `POST` | `/api/full-access/run`, `/api/uzhas/run` | Bearer | **Full-access command.** `command`, `timeout_seconds`, `sudo`, `shell`, `cwd`; answers `202`. |
| `GET` | `^/api/(?:full-access|uzhas)/jobs/[^/]+$` | Bearer | **Full-access job status.** `GET /api/full-access/jobs/<id>` (alias `/api/uzhas/jobs/<id>`). |
| `POST` | `/api/full-access/stop` | Bearer | **Immediate stop.** Kills every full-access process tree. |

## Workspace and sandbox

| Method | Path | Token | Purpose |
|---|---|---|---|
| `POST` | `/api/workspace/*` | Bearer | **File operations.** `list`, `read`, `write`, `run` under `/api/workspace/`. |
| `GET` | `/api/workspace/jobs/*` | Bearer | **Workspace job status.** `GET /api/workspace/jobs/<id>`, only with the sandbox unlocked. |
| `POST` | `/api/yolo/run` | Bearer | **Sandboxed run.** Runs a command inside the `bwrap` sandbox of the workspace root. |

## Public upload

| Method | Path | Token | Purpose |
|---|---|---|---|
| `POST` | `/api/public/assets` | No | **Asset upload.** No token, create-only: the legacy JSON drop box, 64 KiB of text, extension allowlist. |
| `OPTIONS` | `/api/public/assets` | No | **Asset preflight.** CORS preflight for the JSON drop box. |
| `POST` | `/api/public/scripts` | No | **Public upload.** No token, create-only: up to 5 GiB, extension allowlist, 5/min and 30/hour. JSON body (legacy, 64 KiB text) or a raw body streamed to disk; the name comes from `X-Filename` or `?filename=`. |
| `OPTIONS` | `/api/public/scripts` | No | **Upload preflight.** CORS preflight; allows the `X-Filename` header. |
| `POST` | `/api/public/media` | No | **Media upload.** No token, create-only, streamed: audio, video, images. Up to 5 GiB, lands in `inbox/media`, 3/min and 20/hour. |
| `OPTIONS` | `/api/public/media` | No | **Media preflight.** CORS preflight for media uploads. |
| `POST` | `/api/public/docs` | No | **Document upload.** No token, create-only, streamed: pdf, office, epub. Up to 5 GiB, lands in `inbox/docs`, 3/min and 20/hour. |
| `OPTIONS` | `/api/public/docs` | No | **Document preflight.** CORS preflight for document uploads. |
| `POST` | `/api/public/archive` | No | **Archive upload.** No token, create-only, streamed: zip, 7z, tar, gz, xz. Up to 5 GiB, lands in `inbox/archive`, 3/min and 20/hour. |
| `OPTIONS` | `/api/public/archive` | No | **Archive preflight.** CORS preflight for archive uploads. |

