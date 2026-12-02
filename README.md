# NerveForge 8.1.0 ⚡ Arena.ai ↔ PC & Android Bridge

![NerveForge — Build boldly. Ship cleverly.](assets/nerveforge-lockup.png)

**English** · [Русский](docs/ru/README.md)

**NerveForge** is a fast, asynchronous, lightweight bridge (a receiving gateway) between the
AI agents of **Arena.ai** (Agent Mode) and your own machine: **Linux** (Ubuntu / Mint),
**Windows 10/11**, **macOS** or **Android (Termux)**.

It lets an agent running in a cloud container work with your machine as a remote terminal:
run commands in any installed shell (Bash, Zsh, Sh, Fish, PowerShell, CMD, WSL), read and
edit files, build projects and run arbitrary toolchains.

```
+--------------------------------------------------------------------------------------------------+
|                                        BRIDGE ARCHITECTURE                                        |
+---------------------+             +--------------------+             +---------------------------+
|      Arena.ai       |  (HTTPS)    | Cloudflare tunnel  |  (Loopback) |  Your machine (NerveForge)|
|    (Agent Mode)     | <=========> |    / Tailscale     | <=========> |  • Linux (Ubuntu / Mint)  |
|  Cloud container    |  Bearer Auth|  Auto-published    |  127.0.0.1  |  • Windows 10 / 11        |
|   running an agent  |             |       URL          |  :8766      |  • Android (Termux)       |
+---------------------+             +--------------------+             +---------------------------+
```

> ⚠️ **Security warning:** full access opens direct command execution on the host to anyone
> holding the bearer token. Use it on a work PC or a disposable test machine.

---

## ⚡ Highlights

- **Three platforms in one:** native support for **Linux**, **Windows 10/11** and **Android (Termux)**.
- **Direct Arena.ai integration:** the agent connects over a secure HTTPS tunnel and can write
  code, build, read logs and fix errors autonomously.
- **Self-documenting:** `/api/docs`, `/llms.txt` and `/api/agent-prompt` let a fresh agent learn
  the protocol without any manual briefing.
- **Async engine:** worker pool (`ThreadPoolExecutor`), `TCP_NODELAY` sockets, buffered I/O.
- **Quiet startup:** the Cloudflare Quick Tunnel is created without log spam in your terminal.
- **Runtime tunnel switching:** pick `⚡ Cloudflare Quick Tunnel`, `🔒 Tailscale Funnel` or
  `🏠 Local only` from the web panel.
- **Public drop box:** `/api/public/assets` (and legacy `/api/public/scripts`) create text files
  with an allowlisted extension (`deploy.sh`, `settings.json`, `notes.md`, `.cs`, `.shader`, …)
  in the workspace root without a token.
- **Generous limits:** up to **40 MB** command, **50 MB** output and **64 MB** request bodies,
  adjustable at runtime via `GET/POST /api/limits`.
- **Full access:** unlocked with the passphrase `yesiknow`; no artificial throttling and no
  lock against parallel runs.
- **Zero dependencies:** pure Python 3.10+ standard library, no third-party `pip` packages.

---

## 🚀 Quick start

### Step 1 — start the receiver

Pick your platform:

```bash
# Linux (Ubuntu / Mint / Debian)
git clone https://github.com/foursecondfivefour/NerveForge.git
cd NerveForge
bash setup.sh
```

```powershell
# Windows 10 / 11 (PowerShell)
git clone https://github.com/foursecondfivefour/NerveForge.git
cd NerveForge
Set-ExecutionPolicy -Scope Process Bypass
.\setup_windows.ps1

# Optional switches
.\setup_windows.ps1 -InstallTunnel              # offer cloudflared/Tailscale via winget
.\setup_windows.ps1 -TunnelMode cloudflared     # auto (default), cloudflared, tailscale, none
.\setup_windows.ps1 -NoStart                    # prepare only, do not run
```

The installer checks Python, picks a tunnel, asks for the working folder and
runs. Every step says what it found or why it stopped; nothing is installed
without an explicit `Y`. The token and the full-access passphrase are printed in
the startup banner. If the panel says **unauthorized**, the token is missing —
copy it from the banner or paste it on the Settings screen.

```bash
# Android (Termux)
git clone https://github.com/foursecondfivefour/NerveForge.git
cd NerveForge
bash setup_termux.sh
```

Or on any OS with Python 3.10+: `python3 run.py`.

### No cloudflared? Let the panel fetch it

A tunnel needs `cloudflared`. You do not have to find it, unpack it or put it on
`PATH`: open the panel, and when the binary is missing a **Download
cloudflared** button appears next to the tunnel switch. One press downloads the
newest release from GitHub, checks the SHA-256 GitHub publishes for that asset
and writes it to `~/.local/share/nerveforge/bin/cloudflared` (mode `0700`) — no
root, no system install, no `PATH` edit. NerveForge prefers that copy over
anything on `PATH`, so the next start just works.

From a terminal, the same thing:

```bash
python3 -m nerveforge.tunnel.cli --install-cloudflared
```

Downloads are on request only; nothing is fetched at startup. If the digest does
not match, or the connection drops, the partial file is deleted and nothing is
installed.

### Step 2 — read the connection details

```
================================================================
  NERVEFORGE 8.1.0 READY
  Public address:   https://sample-subdomain-1234.trycloudflare.com
  Local panel:      http://127.0.0.1:8766/
  Token:            <YOUR_TOKEN>
================================================================
```

### Step 3 — enable full access

1. Open the local panel: **`http://127.0.0.1:8766/`**.
2. In the red **full access** card enter the passphrase **`yesiknow`**, choose a duration
   (1 minute to 24 hours; default 24 hours, idle timeout 10 minutes) and press **ENABLE**.
3. The status turns **ACTIVE** (green).

To pin the bridge to a project, export `NERVEFORGE_WORKSPACE=/path/to/project` before starting.

### Step 4 — hand control to the agent

In an Arena.ai Agent Mode chat, send:

> **Connect to my machine through NerveForge:**
> **URL:** `https://sample-subdomain-1234.trycloudflare.com`
> **Bearer token:** `YOUR_TOKEN`
> **Instructions:** call `GET /api/docs` or `GET /llms.txt` to learn the API.
> **Task:** [for example: check git status and build the project]

### Step 5 — emergency stop

- Press **Stop immediately** in the web panel.
- Or send `POST /api/full-access/stop` with the token.
- Or press `Ctrl + C` in the terminal running NerveForge.

---

## 📡 API overview

The complete reference for every route is [docs/API.md](docs/API.md). That file is **generated**
from the route table (`python3 scripts/gen_api_doc.py`), so it cannot drift from the code —
the test suite and CI fail on any mismatch.

Every protected call needs `Authorization: Bearer <token>`.

| Method / endpoint | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /api/docs`, `GET /llms.txt` | public | Agent manual in Markdown |
| `GET /api/agent-prompt` | public | JSON system prompt and endpoint map |
| `GET /api/quick` | bearer | Platform summary (OS, shells, access state, limits) |
| `GET/POST /api/limits` | bearer | Read and change command/output/body limits |
| `POST /api/tunnel/config` | bearer | Queue a tunnel switch (`cloudflared`, `tailscale`, `none`); `202` |
| `POST /api/full-access/config` | bearer | Arm full access: `{"armed": true, "duration_seconds": 7200, "confirmation": "yesiknow"}` |
| `POST /api/full-access/run` | bearer | Queue a command: `{"command": "...", "timeout_seconds": 120, "shell": "bash", "cwd": "/path"}` |
| `GET /api/full-access/jobs/<id>` | bearer | Poll status (`done`, `error`) and output |
| `POST /api/full-access/stop` | bearer | Kill every command tree immediately |
| `POST /api/workspace/list` | bearer | `{"path": "."}` |
| `POST /api/workspace/read` | bearer | `{"path": "file.txt"}` |
| `POST /api/workspace/write` | bearer | `{"path": "file.txt", "content": "..."}` (previous version is backed up) |
| `POST /api/public/scripts` | public | Create a new `.cs` file (legacy) in the workspace root |
| `POST /api/public/assets` | public | Create a text file with an allowlisted extension |

Full allowlist: `GET /api/quick` → `capabilities.public_upload.extensions`; add your own with
`NERVEFORGE_PUBLIC_UPLOAD_EXTRA`. Details: [docs/PUBLIC_UPLOAD.md](docs/PUBLIC_UPLOAD.md).

---

## 🧪 Tests and code quality

The repository ships **1657 automated unit tests** (Linux, Windows, Android/Termux, API, security,
tunnels). CI runs them on Linux and Windows:

```bash
python3 -m unittest discover -s tests -v      # 1657 tests
python3 -m compileall -q src tests run.py     # Python bytecode
find static -name '*.js' -print0 | xargs -0 -n1 node --check    # JavaScript syntax  # JS syntax
bash -n setup.sh && bash -n setup_termux.sh   # shell installers
python3 scripts/gen_api_doc.py --check        # docs/API.md is current
python3 scripts/bump_version.py --check       # version artifacts agree
```

Development tools (not runtime dependencies) live in `requirements-dev.txt`.
Bump the version with `python3 scripts/bump_version.py X.Y.Z`.

---

## 📚 Documentation

| Document | Contents |
| :--- | :--- |
| [docs/API.md](docs/API.md) | Endpoint reference (generated from the code) |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Layers, state owners, tunnels, sandbox |
| [docs/PANEL.md](docs/PANEL.md) | Panel modules, data flow, design tokens, adding a screen |
| [docs/ADR/](docs/ADR/README.md) | Decisions that are expensive to reverse (0001–0005) |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Checks, test layout, change checklist |
| [docs/PUBLIC_UPLOAD.md](docs/PUBLIC_UPLOAD.md) | Public upload: allowlist and quotas |
| [SECURITY.md](SECURITY.md) | Trust boundaries and what must not be weakened |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Where code goes, no-globals rule, checks |
| [AGENTS.md](AGENTS.md) | Manual for AI agents |

Every document exists in English (default) and in Russian under
[docs/ru/](docs/ru/README.md); each file carries a switcher at the top.

## 📂 Repository layout

```text
nerveforge/
├── .github/workflows/            # CI: Linux + Windows, tests and syntax checks
├── assets/                       # Logos and branding
├── docs/                         # Documentation (English, default)
│   ├── API.md                    # Endpoint reference (generated)
│   ├── ARCHITECTURE.md           # Bridge architecture
│   ├── PANEL.md                  # Panel architecture (ES modules)
│   ├── DEVELOPMENT.md            # Development process and checks
│   ├── PUBLIC_UPLOAD.md          # Anonymous upload (extension allowlist)
│   ├── REFACTORING_PLAN.md       # Refactoring plan and status
│   ├── ADR/                      # Architecture decision records
│   └── ru/                       # Russian translation of every document
├── scripts/                      # Helpers: bump_version.py, gen_api_doc.py, check_docs.py
├── src/nerveforge/               # Python package
│   ├── _version.py               # Single source of the version
│   ├── bridge.py                 # Composition root: server, token, startup
│   ├── http/                     # Transport: BaseJsonHandler, router, routes by domain
│   ├── services/                 # Domain: approval, full_access, workspace, configs, system
│   ├── service/state.py          # ReceiverState: one mutable state under one RLock
│   ├── config/monitor.py         # ConfigMonitor: systemd/autostart snapshots and drift
│   ├── core/                     # AuditLog, RateLimiter, JobStore, Limits, ApiError, safe_path
│   ├── paths.py                  # Per-user data and config locations
│   ├── platform_support.py       # OS detection and shell registry
│   ├── toolkit/                  # Skills, tool catalogue and installer, MCP client and server
│   ├── tunnel/                   # CLIs, manager and providers (cloudflared/tailscale)
│   ├── uzhas_manager.py          # Shell runner with timeout and tree cancellation
│   └── workspace_manager.py      # File operations, bwrap sandbox, public uploads
├── static/                       # Web panel assets (HTML, CSS, JS)
├── tests/                        # Unit tests (1657 tests)
├── pyproject.toml                # PEP 517/518 build metadata
├── run.py                        # Run in place
├── setup.sh / setup_windows.ps1 / setup_termux.sh
├── AGENTS.md                     # Agent manual
├── CHANGELOG.md                  # Release history
├── SECURITY.md                   # Security policy
├── LICENSE                       # MIT
└── README.md                     # This file
```

---

## 📄 License

Released under the [MIT](LICENSE) license.
