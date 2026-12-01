# 0001. Only the loopback listener issues the token

**English** · [Русский](../ru/ADR/0001-loopback-bootstrap.md)

**Status:** accepted (7.0.1, tightened in 7.0.8)

## Context

`/api/local-bootstrap` on the public listener trusted the `Host` and `Origin` headers. Through a
tunnel those headers arrive from the client unchanged, so a remote client could send
`Host: 127.0.0.1:8766` and receive the bearer token. Checking `client_address` for localhost does
not help either: the tunnel connects to the receiver locally.

## Decision

- The public listener (`:8766`, the one a tunnel publishes) **never** returns the token:
  `/api/local-bootstrap` always answers `403` there.
- The token is issued by a separate listener bound to `127.0.0.1:8767` only, and only when the
  `Origin` header is on the local panel allowlist.
- An environment flag such as `NERVEFORGE_PREVIEW_BOOTSTRAP` cannot re-enable token delivery —
  such a bypass existed once and was removed.

## Consequences

- A tunnel cannot leak the token even with a misconfiguration.
- The panel and the CLI must know about the second port (`local_admin_port` in `/api/quick`).
- The second listener must never bind to `0.0.0.0`; `tests/test_security_boundaries.py` catches
  that regression.
