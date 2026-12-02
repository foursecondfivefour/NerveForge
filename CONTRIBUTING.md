# Contributing

**English** · [Русский](docs/ru/CONTRIBUTING.md)

## Before you submit

```bash
python3 -m compileall -q src tests run.py
python3 -m ruff check src tests scripts
python3 -m unittest discover -s tests -v
find static -name '*.js' -print0 | xargs -0 -n1 node --check
python3 scripts/gen_api_doc.py --check             # docs/API.md matches the routes
python3 scripts/bump_version.py --check            # version artifacts agree
python3 scripts/check_docs.py                      # EN/RU docs stay in sync
```

Run the suite on Linux and Windows. Windows validation requires a real PowerShell/CMD run: Linux
mocks do not verify Windows process behaviour.

## Architecture: where code goes

| Layer | Directory | Rule |
|---|---|---|
| Transport | `http/` | parse the request and write the response; no business logic |
| Routes | `http/routes/` | one function per route, registered in `register(table, ctx)` |
| Services | `services/` | operations on state; receive `AppContext`, never read module globals |
| State | `service/state.py` | the only mutable object, everything under one `RLock` |
| Infrastructure | `core/` | `AuditLog`, `JobStore`, `Limits`, `RateLimiter`, `safe_path`, `process` |
| Providers | `tunnel/`, `config/` | external processes and files; each stops itself |
| Toolbox | `toolkit/` | skills, tool detection, one-asset installer, MCP client and server; no HTTP, no globals |
| Composition root | `bridge.py` | port, token, servers, startup; no more than ~300 lines |

### No module-level mutable state

A new module does not introduce mutable globals. Anything that changes at runtime lives in
`ReceiverState` (or a manager object such as `TunnelManager`) and is passed in as a parameter.
Reasons:

- globals break test isolation: one test leaks into another;
- globals already caused a real bug (`_tunnel_mode` was not reset after `tailscale funnel` failed,
  so `stop_tailscale` never fired);
- they make it impossible to create two instances — you cannot run two receivers in one process.

Allowed: constants, `Enum`, registries, loggers, `typing` aliases.

### The toolbox respects the machine

`toolkit/` carries the same rule as the rest of the code, applied to things that live outside the
process: a `GET` never downloads, spawns or connects; an install writes exactly one verified file
into the data dir; a stdio MCP server starts on an explicit connect and is killed on disconnect.
Every MCP call is audited, and a mutation-shaped tool name needs `allow_mutating` — the gate lives
in `mcpservice`, never in the panel, so a UI bug cannot bypass it. If you add a tool to
`tools.py`, give it the release asset it would actually use, or leave it out of the download path
entirely; an entry that promises a download the project does not publish is worse than none.
See `docs/TOOLKIT.md` and `docs/ADR/0006-toolkit-safety.md`.

### Import without side effects

`import nerveforge.bridge` must not create directories or read the token. Side effects belong to an
explicit `bootstrap()` and to `main()`. This is enforced by
`tests/test_http_layer.py::ImportSideEffectTests`.

### Path validation

Only through `core/safe_path.py`:

```python
from ..core.safe_path import PathPolicy, resolve_within

target = resolve_within(raw, root, PathPolicy(relative_only=True, forbid_symlinks=True))
```

Do not call `Path(raw).resolve()` directly: expanding `~` and `..` without a root anchor is how you
leave the workspace.

### Process termination

Only through `core/process.py` (`process_options`, `signal_tree`, `terminate_all`). It puts the
child in its own group (`start_new_session` / `CREATE_NEW_PROCESS_GROUP`) and kills the whole tree:
`killpg` with escalation to `SIGKILL` on POSIX, `taskkill /T /F` on Windows.

## Security: what must not be weakened

- The token is issued only by the loopback listener `127.0.0.1:8767`; the public listener always
  answers `403` (see `docs/ADR/0001-loopback-bootstrap.md`).
- Full access is off by default and requires the passphrase; local arming stays loopback-only.
- System changes go through the approval queue only; there is no generic root shell.
- Do not extend the public upload allowlist and do not lift the quotas (64 KiB, 5/min, 30/hour).
- CORS only on `/api/public/*`.
- A new protected route must be added to `PROTECTED_GET`/`PROTECTED_POST` in
  `tests/test_http_layer.py`.

If a change touches one of these points, describe it in its own paragraph in the pull request and
add a test that fails without your change.

## Documentation

Every document exists twice: English at the canonical path and Russian under `docs/ru/` with the
same file name. Both files start with a language switcher, and `python3 scripts/check_docs.py`
verifies that:

- every English document has a Russian counterpart (and nothing is left behind);
- the switcher points to an existing file in the other language;
- the two versions have the same number of fenced code blocks and the same version strings;
- the test-count and version claims match the code.

- `docs/API.md` is generated: `python3 scripts/gen_api_doc.py`. Added a route? Add a description in
  `DESCRIPTIONS` there, otherwise `tests/test_release_metrics.py` fails.
- Decisions that are expensive to reverse are recorded as ADRs in `docs/ADR/` (and `docs/ru/ADR/`).
- Only `python3 scripts/bump_version.py X.Y.Z` changes the version; it also supports `--check`.

## Commits and pull requests

- One logical step per commit, green tests at every step.
- In the pull request: what changed in behaviour, which invariants are affected, and what remains
  unverified (real Windows, a real tunnel, Android).
