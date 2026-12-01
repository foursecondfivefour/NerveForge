# 0002. A separate process owns the tunnel

**English** · [Русский](../ru/ADR/0002-tunnel-ownership.md)

**Status:** accepted (8.0.0)

## Context

The CLI (`python -m nerveforge`) brings the tunnel up, while the switch lives in the panel, i.e. in
another process — the receiver. The receiver cannot call it directly: it does not own the
`cloudflared` child and cannot run `funnel reset`. Historically `POST /api/tunnel/config` was
documented but never implemented at all, so the panel received `404`.

## Decision

The receiver does **not** drive the tunnel; it queues a request:

1. `POST /api/tunnel/config` writes `tunnel-request.json` (TTL 120 s) and answers `202` with
   `{"ok": true, "requested": "<mode>", "applied": false}`.
2. The tunnel process polls that request while it watches the receiver, performs the switch and
   writes the result to `tunnel.json`.
3. A failed switch lands in `tunnel-error.json` (TTL 10 min) and in `GET /api/tunnel` as
   `last_error`; the receiver keeps running.

## Consequences

- The panel cannot "switch" something that is not in this process, and it does not report success
  it has not observed: after `202` it polls `GET /api/quick`.
- A request nobody consumes (the receiver was started on its own, without the CLI) expires and
  never fires later.
- The request and error files are not secrets, but are written with `0600` like `tunnel.json`.
