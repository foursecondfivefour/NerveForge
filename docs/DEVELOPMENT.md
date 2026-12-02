# Development and verification

**English** · [Русский](ru/DEVELOPMENT.md)

## Requirements

- Python 3.10 or newer; the application code uses the Python standard library.
- Node.js is needed only for the JavaScript syntax check.
- The installer is Python, so the same steps run on every system; the shell scripts only
  find an interpreter and hand over to `./nerveforge install`.
- Linux sandbox tests use mocks in CI. To validate real Linux command isolation, test on a supported Mint/Ubuntu host with Bubblewrap and `prlimit` installed.

## Local checks

Run from the repository root:

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests run.py
find static -name '*.js' -print0 | xargs -0 -n1 node --check
bash -n setup.sh && bash -n setup_termux.sh
python3 nerveforge install --plan                # the installer still runs
python3 scripts/gen_api_doc.py --check         # docs/API.md is current
python3 scripts/bump_version.py --check        # every artifact carries one version
python3 scripts/check_docs.py                  # EN/RU stay in step
```

A download cannot be exercised in CI: the sandbox blocks `release-assets.githubusercontent.com`.
The installer is therefore tested offline against local archives and a mocked `urlopen` — a zip
with a directory inside, a tarball, a wrong digest, a missing member. If you touch
`toolkit/installer.py`, add the same kind of case rather than a live fetch.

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
The toolbox has its own guide — skills, the tool catalogue, the installer and MCP — in
[docs/TOOLKIT.md](TOOLKIT.md). Its decision record is
[docs/ADR/0006-toolkit-safety.md](ADR/0006-toolkit-safety.md).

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
- `test_toolkit_registry.py`: the tool catalogue, asset names per host, `match_asset` fallbacks, skill readiness and the agent block; every test names the platform it means instead of assuming the one it runs on.
- `test_toolkit_mcp.py`: the protocol itself — line framing, stdio and HTTP transports, SSE bodies, paging, request/response pairing under threads — against a real child process.
- `test_toolkit_mcp_service.py`: the registry file (corrupt JSON is an empty registry, not a crash), twelve presets, live sessions, the 120 s cache, the mutation gate and the audit.
- `test_toolkit_server.py`: this bridge as an MCP server (every advertised tool is actually callable), and the installer's archive paths — zip with a directory, missing member, bad digest, `chmod 0700`.
- `test_toolkit_routes.py`: the 17 routes, their status mapping (`400` shape, `404` unknown, `409` refused, `429` timeout) and the CLI.
- `test_toolkit_edges.py`: the branches only a misbehaving server reaches — HTTP errors as answers, a dead pipe, a reader that saw EOF, a tarball asset.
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
