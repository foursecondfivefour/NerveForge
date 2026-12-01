# Development and verification

**English** · [Русский](ru/DEVELOPMENT.md)

## Requirements

- Python 3.10 or newer; the application code uses the Python standard library.
- Node.js is needed only for the JavaScript syntax check.
- On Windows, PowerShell parses `setup_windows.ps1`; CI performs this check on a Windows runner.
- Linux sandbox tests use mocks in CI. To validate real Linux command isolation, test on a supported Mint/Ubuntu host with Bubblewrap and `prlimit` installed.

## Local checks

Run from the repository root:

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests run.py
for f in static/app.js static/ui/*.js static/ui/*/*.js; do node --check "$f"; done
bash -n setup.sh
```

On Windows, run the Python and Node checks from PowerShell. GitHub Actions (`.github/workflows/ci.yml`) runs the same checks on Linux (Python 3.10/3.12) and Windows; still run the full checklist locally on each platform you touch.

Optional development tools (not runtime dependencies) are listed in `requirements-dev.txt`:

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m ruff check src tests
python3 -m mypy
python3 -m coverage run -m unittest discover -s tests && python3 -m coverage report
```

Release versioning has a single source of truth (`src/nerveforge/_version.py`); use
`python3 scripts/bump_version.py X.Y.Z` instead of editing version strings by hand.
The same script can verify every artifact at once: `python3 scripts/bump_version.py X.Y.Z --check`.

`docs/API.md` is generated from the live route table:

```bash
python3 scripts/gen_api_doc.py           # regenerate after adding a route
python3 scripts/gen_api_doc.py --check   # fail if the document is stale
```

Both checks run as unit tests (`tests/test_release_metrics.py`), so a route added
without a description, or a version bumped in one place only, fails the suite.

## Documentation in two languages

Every document exists in English at the canonical path and in Russian under `docs/ru/` with the same
file name. Each file starts with a language switcher (`**English** · [Русский](…)`). The checker
verifies structure, links, code-block count and version strings:

```bash
python3 scripts/check_docs.py
```

## Test organization

- `test_bridge_platform_api.py`: authorization, platform reporting, disarmed shell rejection, loopback-only arming.
- `test_v7_features.py`: full-access phrase, remote arming, arbitrary command dispatch, cwd, workspace unlock, tunnel state, `POST /api/tunnel/config` queueing, Tailscale URL parsing.
- `test_tunnel_lifecycle.py`: exit codes (`0/1/2/3`), signal handling, provider start/stop semantics, tunnel request/error channel, process-tree termination.
- `test_public_script_endpoint.py`: anonymous upload scope, no bearer requirement, CORS preflight, rate limiting, and create-only behavior.
- `test_workspace_manager.py`: traversal, symlink/reparse protections, bounded files, public asset creation, and no unsandboxed Windows command fallback.
- `test_windows_support.py`: shell dispatch, timer semantics, process cancellation, and Windows path handling.
- `test_tunnel_url.py`: do not mistake the Cloudflare API error URL for a provisioned Quick Tunnel.
- `test_release_metrics.py`: `docs/API.md` matches the route table, every route is described, no public route is unexpectedly public, and all version artifacts agree.
- Tailscale: manually verify `tailscale funnel --bg --https=443 <port>` and `tailscale funnel status --json` on a real tailnet (there is no CI tailnet).
- `test_elevated_mode.py`: explicit confirmation before elevated launch.

## Change checklist

1. Inspect existing behavior and tests before editing; avoid unrelated cleanup or restoration of removed versions.
2. Preserve separate authorization boundaries: local-only toggles, bearer-protected APIs, and explicitly public upload routes.
3. Add a focused regression test for each behavior change, including negative/abuse cases for file paths and limits.
4. Update `README.md`, `SECURITY.md`, `CHANGELOG.md`, `VERSION`, and relevant `docs/` when observable behavior changes. Regenerate `docs/API.md`; add an ADR in `docs/ADR/` for decisions that are expensive to reverse.
5. Run the checks above. Do not describe Linux mocks as a real Windows validation.
6. For generated scripts or build files, run them (or at least syntax-check them) before claiming they work.
7. Update the Russian translation under `docs/ru/` in the same commit and run `python3 scripts/check_docs.py`.
   A change that exists only in English fails CI.
