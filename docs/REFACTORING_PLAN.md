# NerveForge refactoring plan

**English** · [Русский](ru/REFACTORING_PLAN.md)

> Prepared from a static analysis of commit `0139986` (branch `arena/36a4d756-nerveforge`,
> version 7.0.7). The analysis covered `src/`, `static/`, `tests/`, the installers and the
> documentation. Test suite at the time of analysis: **66/66 green**.
>
> **Status: all eight stages are done. Eight releases later the project is at 8.2.0 with 1660
> tests.** The "before" numbers below are kept as the record of what motivated each stage; the
> tables say what each stage started from, not what the suite contains today.
>
> A later pass measured coverage and duplication, and removed what the
> stages themselves left behind: dead
> module-level facades in `bridge.py`, three duplicate `PUBLIC_PATHS` constants,
> eight unused CSS classes, six unused design tokens and two orphaned translation
> keys. See "Leftovers" at the end.

---

## 0. Scope and principles

**Goal:** bring the project to a maintainable modular architecture without changing the public
contract: every HTTP endpoint, response shape, status code and feature behaviour must survive
(deliberate security fixes are listed separately).

**Principles:**

1. **Behaviour-preserving first.** Pin the behaviour with "golden" tests, then move the code.
2. **Zero dependencies stays.** Standard library of Python 3.10+ only.
3. **Thin HTTP, thick services.** Handlers route, validate input and answer JSON; the logic lives in
   testable services.
4. **One source of truth.** Version, ports, passphrase, limits and constants are defined once.
5. **Security is not optional.** The refactor must not weaken loopback-only arming, bearer auth,
   the public upload routes or the sandbox.
6. **Every stage is revertible.** Each stage ends with green tests and one commit.

**Definition of done:**

- `python3 -m unittest discover -s tests -v` green, with the missing tests added (stage 0).
- No production function longer than ~40 lines or with cyclomatic complexity above 15.
- The public API is compatible (contract test).
- No module-level mutable state in the business logic.
- CI runs on Linux and Windows.

---

## 1. Diagnosis (before the refactor)

| Module | Lines | Key problems |
|---|---:|---|
| `src/nerveforge/bridge.py` | 1268 | God object: `do_POST` was 333 lines at complexity ~133, `do_GET` 100 lines at ~38. Mixed routing, authorization, validation, audit, rate limiting and business logic. |
| `src/nerveforge/config_manager.py` | 439 | No direct tests; `__import__('re')` inside a function; systemd, autostart, reports and the monitor in one file. |
| `src/nerveforge/workspace_manager.py` | 298 | Paths, symlinks, backup and sandbox in one file; `run_command` was 64 lines. |
| `src/nerveforge/tunnel.py` | 414 | One `main()` of 98 lines; no signal handling. |
| `src/nerveforge/uzhas_manager.py` | 178 | Fine on its own, but the `sudo`/`su` branch was unsafe with quoting. |
| `src/nerveforge/platform_support.py` | 80 | Fine, but duplicated in `uzhas_manager.supported_shells`/`default_shell`. |
| `src/nerveforge/admin_helper.py` | 99 | No tests; duplicated path checks from `config_manager`. |
| `static/app.js` | 593 | Monolith, global functions, hardcoded port 8767. |
| `tests/*` | 1058 | 66 tests; heavy dependence on global state and monkey patching. |

Key findings, by priority (all closed):

1. **Unbounded growth of `commands`** — the dictionary never evicted anything (P0).
2. **`/api/local-bootstrap` returned the token** with `NERVEFORGE_PREVIEW_BOOTSTRAP=1` and no peer
   or Origin check (P0).
3. **`set_limits` had no upper bounds and no strict validation** — gigabytes of memory were
   reachable, and a bad value produced `500` instead of `400` (P0).
4. **The `su` branch in `uzhas_manager.build_argv` was unsafe** — quoting broke, and injection was
   possible (P0).
5. **No single version source** — `7.0.7` was hardcoded in eight places.
6. **`_tunnel_mode` was not reset after a failed start**, so `stop_tailscale` never fired and a
   public Funnel could outlive the process.
7. **`POST /api/tunnel/config` was documented and called by the panel but never implemented** —
   the switch returned `404`.

---

## 2. Stages

### Stage 0 — Foundation ✅

`.gitignore`, lint configuration (`ruff`), GitHub Actions on Linux and Windows, ABI contract test,
`test_config_manager.py`, `test_admin_helper.py`, `test_limits_validation.py`, `test_job_eviction.py`.

### Stage 1 — Infrastructure services ✅ (2026-12-01)

`core/{audit,ratelimit,jobstore,limits,errors,logging_setup}.py`. Three copies of the audit log, the
rate limiter and the job eviction replaced by one class each. `Handler._dispatch` maps `ApiError` to
JSON. Tests: 121.

### Stage 2 — Decomposing `bridge.py` ✅ (2026-12-01)

`http/` (`base_handler`, `router`, `app`, `routes/{system,commands,full_access,workspace,configs}`)
and `services/` (`approval`, `full_access`, `workspace`, `configs`, `system`). `bridge.py` became a
composition root (port, token, servers, startup). `RouteTable` declares `public` flags explicitly and
answers `405` for wrong methods.

### Stage 3 — State and dependency injection ✅ (2026-12-01)

`service/state.py::ReceiverState` holds limits, `JobStore` queues, audit logs, rate limiters and the
full-access flags under one `RLock`. Handlers receive `AppContext` through `self.app`. Legacy names
(`bridge.uzhas_enabled`, `bridge.MAX_COMMAND`) are projections onto `bridge.state`. Import no longer
has side effects: `bootstrap()` is explicit, and a server without a token answers `401`.

### Stage 4 — Security ✅ (2026-12-01)

CSP plus `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Opener-Policy` and
`X-Content-Type-Options` on every response. The inline panel style became a class. `safe_path`
rejects `~` and Windows absolute forms on every OS. A matrix test pins "every protected route → 401"
and CSP compatibility.

### Stage 5 — Configuration and monitoring ✅ (2026-12-01)

`ConfigMonitor` moved to `config/monitor.py` (injectable `scan_fn` and `state_path`, event rotation,
resilience to corrupt JSON). `core/safe_path.py` became the single path-containment primitive;
`workspace_manager`, `config_manager` and `admin_helper` were moved onto it.

### Stage 6 — Frontend ✅ (2026-12-01)

The panel no longer hardcodes the admin port or the passphrase: both come from `GET /api/quick`
(`local_admin_url`, `local_admin_port`, `phrase`). Tests: no `yesiknow` in the client, no port
fallback at all, every element reference resolves, `node --check` over every module.

### Stage 6b — Panel ✅ (2026-12-01)

The panel is a new application, not a patched one; see `docs/PANEL.md`.

- The 614-line `app.js` became 17 ES modules under `static/ui/`: a shell, one
  observable store, the i18n catalogue, a DOM builder, a single `fetch` call
  site, a controller and one file per screen.
- Serving that required the server change the backlog had been blocked on:
  `/static/*` and `/assets/*` are now contained prefixes instead of two
  hardcoded filenames (traversal, absolute paths, escaping symlinks and unknown
  extensions rejected, with tests).
- Interface rebuilt: navigation rail, six screens at the time (eight today — Skills and MCP came
  later), one component vocabulary,
  design tokens for both themes, compact density, responsive down to a phone.
- Bilingual: English by default, Russian mirrored, a test for missing keys.
- Rendering became structural (`textContent`, never interpolated markup), so the
  queue and the request log stopped being an injection surface by construction.

### Stage 7 — Tunnels and lifecycle ✅ (2026-12-01)

`tunnel.py` became the `tunnel/` package (`cli.py`, `manager.py`, `providers.py`, `commands.py`).
`TunnelManager` owns exactly one provider. Exit codes `0/1/2/3`; `SIGINT`/`SIGTERM` set a flag
instead of interrupting. `TailscaleProvider.started` replaced the global mode check.
`POST /api/tunnel/config` was implemented as a request queue (`202` plus `tunnel-request.json`),
with failures reported through `tunnel-error.json`. `core/process.py` replaced two drifting copies
of process-tree termination.

### Stage 8 — Documentation and release ✅ (2026-12-01), 8.0.0

`docs/API.md` is generated from the route table; ADRs 0001–0005; `CONTRIBUTING.md` documents the
layer table and the no-globals rule; `bump_version.py --check` and `gen_api_doc.py --check` run in CI;
`check_docs.py` keeps English and Russian in sync.

---

## 3. Backlog

| ID | Task | Files | Priority | Size |
|---|---|---|---|---|
| NF-01 ✅ | `.gitignore` + CI + linters | root, `.github/` | P0 | S |
| NF-02 ✅ | API contract test | `tests/test_http_layer.py` | P0 | M |
| NF-03 ✅ | Tests for `config_manager` and `admin_helper` | `tests/` | P0 | M |
| NF-04 ✅ | Eviction for `commands` | `core/jobstore.py` | P0 | S |
| NF-05 ✅ | Bounds and validation for `set_limits` | `core/limits.py` | P0 | S |
| NF-06 ✅ | Close the env bypass of `/api/local-bootstrap` | `http/app.py` | P0 | S |
| NF-07 ✅ | Safe `su`/`tsu` branch | `uzhas_manager.py` | P0 | M |
| NF-08 ✅ | Single `AuditLog` | `core/audit.py` | P1 | M |
| NF-09 ✅ | Single `RateLimiter` | `core/ratelimit.py` | P1 | S |
| NF-10 ✅ | `JobStore` for every job queue | `service/state.py` | P1 | M |
| NF-11 ✅ | `errors.py`, no unexplained 500 | `core/errors.py` | P1 | S |
| NF-12 ✅ | Logging instead of `print` | modules | P1 | M |
| NF-13 ✅ | Split `bridge.py` into routes | `http/` | P1 | L |
| NF-14 ✅ | `ReceiverState` + `AppContext`, no globals | modules | P1 | L |
| NF-15 ✅ | No import side effects (`load_token`) | `bridge.py` | P1 | S |
| NF-16 ✅ | Robust `static/assets` paths for the package | `paths.py` | P1 | S |
| NF-17 ✅ | Security headers for the panel | `http/base_handler.py` | P1 | S |
| NF-18 ✅ | Shared safe-path primitive | `core/safe_path.py` | P1 | M |
| NF-19 ✅ | Split `config_manager.py` | `config/` | P2 | M |
| NF-20 ✅ | Path/symlink/race tests for configs | `tests/` | P2 | M |
| NF-21 ✅ | Frontend on ES modules | `static/ui/` | P2 | M |
| NF-22 ✅ | Use `local_admin_port` in the panel | `static/app.js` | P2 | S |
| NF-23 ✅ | Tunnel lifecycle and signals | `tunnel/` | P2 | M |
| NF-24 ✅ | Single version source + `bump_version.py` | root | P2 | S |
| NF-25 ✅ | Generated API doc + ADR | `docs/` | P3 | M |
| NF-26 | Property/fuzz tests for boundaries | `tests/` | P3 | M |
| NF-27 ✅ | HTTP cycle integration test | `tests/` | P3 | M |
| NF-28 ✅ | Bilingual documentation (EN default, RU mirror) | `docs/`, `scripts/check_docs.py` | P2 | M |

---

## 4. Risks and rollback

| Risk | Mitigation |
|---|---|
| API regression while moving routes | Contract test plus section-by-section migration |
| Loss of security invariants (arming, public routes, CORS) | Dedicated security tests; no allowlist weakening in review |
| Weakened workspace isolation in the `bwrap` refactor | Keep the sandbox argv byte-for-byte; test "no run without bwrap/prlimit" |
| Version drift after the single-source switch | `bump_version.py --check` in CI |
| Breaking a packaged install (`pip install .`) | Test that an installed package serves the panel |
| No real Windows/Android during the refactor | Windows CI; Android by the DEVELOPMENT.md checklist |
| English and Russian documentation drifting apart | `scripts/check_docs.py` in CI and in the test suite |

**Rollback:** each stage is its own commit; reverting one does not touch the others.

---

## 5. Success metrics

| Metric | Before | Now |
|---|---|---|
| Tests | 66 | 219 |
| `bridge.py` | 1268 lines | ~300 (composition root) |
| Largest function | 333 lines (`do_POST`) | < 60 lines |
| Module globals in business logic | 12 | 0 (state lives in `ReceiverState`/managers) |
| Hardcoded versions | 8 places | 1 (`_version.py`) |
| Known P0 defects | 5 | 0 |
| Docs languages | 1 (Russian) | 2 (English default, Russian mirror) |

---

## 6. Leftovers (8.1.0)

A refactor of this size leaves debris that is invisible to tests, because dead
code does not fail. This pass looked for it deliberately.

| Found | Where | Why it survived |
|---|---|---|
| Five service instances created twice | `bridge.py` | `build_context()` made its own; the module-level copies were never read, since callers use `bridge.app.<service>` |
| `set_full_access`, `execute_approved`, `tunnel_state` | `bridge.py` | Wrappers written for a migration that ended up calling services directly |
| `workspace_jobs` alias | `bridge.py` | Nothing ever read it |
| Three competing `PUBLIC_PATHS` | `app.py`, `routes/workspace.py`, `routes/public_upload.py` | Each new route file defined its own; only the last was used |
| `PUBLIC_ALWAYS` | `app.py` | The router now decides publicity from the route table |
| `send_public_script_json`, `make_handler_class` | `http/app.py` | Superseded by `send_public_json` and `bridge.make_handler` |
| `post_screenshot` | `routes/commands.py` | Never registered on the table: a route function with no route |
| `EXIT_CODES`, `setup_logging` | `tunnel/commands.py`, `core/logging_setup.py` | Written as configuration, never called; `get_logger` now configures itself |
| Eight CSS classes, six tokens | `static/ui/` | Rules kept "just in case" after the panel rewrite; tokens described a design that changed |
| Two translation keys | `core/i18n.js` | Screens removed, strings stayed |

Two removals turned out to be live and were reverted on the spot:
`uzhas_idle_monitor` is started by `main()`, and `bridge.prune_commands`,
`register_pending`, `disarm_uzhas`, `quick_state`, `uzhas_state` are used by the
test suite. Grepping for `bridge.name` misses a bare `bridge.name` inside a
`getattr` wrapper, which is exactly how those calls are written — the check has
to search for the bare name.

One advertised endpoint was wrong rather than dead: `/api/quick` promised
`public_unity_script`, an artefact of the Unity bridge that was removed in 8.0.0.
It now lists `public_script`, `public_media`, `public_docs` and `public_archive`.

---

## 7. Coverage and duplication (8.1.0)

Measured, not estimated: `coverage.py` over `src/`, `pylint --enable=duplicate-code`
over the same tree.

| Metric | Before | After |
|---|---|---|
| Statements covered | 71% | 78% |
| Uncovered lines | 1048 | 784 |
| Duplicate blocks over 6 lines | 4 | 0 |
| Tests | 301 | 407 |

The three weakest files were all on the path from a request to a shell —
`approval.py` at 25%, `configs.py` at 23%, `workspace.py` at 37%. They are now
87%, 97% and 94%. The queue tests assert ordering (only one request in flight),
refusal (nothing runs unapproved), and recovery (a failed execution clears the
active slot instead of wedging the queue).

Four behaviours had been written more than once, and two copies had already
drifted: the mode-preserving write, and the scope label the config editor needs
but the root helper never produced. `MAX_TIMEOUT` existed four times. All four
are now single implementations in `core/command.py`, `core/atomic.py` and
`safe_path.resolve_under_roots`.

One hypothesis was wrong and the tests said so: the sandboxed runner does not
fall back to running without `bubblewrap`, it refuses. That is the better
behaviour and it is now pinned.
