# Architecture Decision Records

**English** · [Русский](../ru/ADR/README.md)

Short records of decisions that are expensive to revisit. Format: context → decision →
consequences. A new decision is a new `NNNN-short-name.md`; old records are not rewritten, only
marked as superseded.

| # | Decision | Status |
|---|---|---|
| [0001](0001-loopback-bootstrap.md) | Only the loopback listener `127.0.0.1:8767` issues the token | accepted |
| [0002](0002-tunnel-ownership.md) | A separate process owns the tunnel; the panel queues a request | accepted |
| [0003](0003-universal-shells.md) | Shells are a type registry, not a chain of name branches | accepted (replaces the Unity bridge) |
| [0004](0004-safe-path.md) | One path-containment primitive: `core/safe_path.py` | accepted |
| [0005](0005-public-upload.md) | Public upload: create-only, allowlist, quotas | accepted |
| [0006](0006-toolkit-safety.md) | Skills, the installer and MCP fail closed and ask first | accepted |
