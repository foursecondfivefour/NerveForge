# 0005. Public upload: create-only, allowlist, quotas

**English** · [Русский](../ru/ADR/0005-public-upload.md)

**Status:** accepted (6.3.2, extended in 7.0.8)

## Context

An agent needs to deliver a file to the user's machine before it holds a token. An unauthenticated
"write anywhere" endpoint is remote file writing on someone else's machine.

## Decision

`POST /api/public/assets` (and legacy `/api/public/scripts`) work without a token, but:

- **create-only** — overwriting an existing file is rejected with `409`, so a foothold cannot be
  replaced;
- workspace root only, no nested paths;
- an extension allowlist (about 50 text formats: `.sh`, `.ps1`, `.py`, `.json`, `.yaml`, `.service`,
  `.dockerfile`, `.cs`, `.shader`, …), extendable via `NERVEFORGE_PUBLIC_UPLOAD_EXTRA`;
- 64 KiB per file, 5 uploads per minute and 30 per hour, globally (the IP is not trusted: behind a
  tunnel it is always local);
- CORS (`Access-Control-Allow-Origin: *`) on these routes only.

## Consequences

- The trade-off is deliberate: anyone who knows the URL can create a text file in the workspace root.
  This is documented in `SECURITY.md` and `docs/PUBLIC_UPLOAD.md`.
- The limits are global rather than per client; per-client limits are trivially bypassed by changing
  the IP.
