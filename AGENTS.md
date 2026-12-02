# Agent guide (Arena.ai ↔ PC / Android bridge)

**English** · [Русский](docs/ru/AGENTS.md)

This document is written for AI agents (Arena.ai Agent Mode, Claude, ChatGPT, Gemini, Grok, Qwen
and others) that connect to a user's machine through the **NerveForge** receiver.

---

## 1. How the receiver works

NerveForge runs on the user's machine (Linux, Windows or Android/Termux) and starts:

1. a local HTTP REST API on `127.0.0.1:8766`;
2. an outbound tunnel: Cloudflare (`https://*.trycloudflare.com`) or Tailscale Funnel
   (`https://*.ts.net`);
3. bearer-token authorization.

You do not need the repository or any knowledge of the internals. Everything happens over plain
HTTP/JSON.

---

## 2. Step-by-step protocol

### Step 1 — discover the platform (`GET /api/quick`)

```bash
curl -H "Authorization: Bearer <TOKEN>" https://<TUNNEL_URL>/api/quick
```

```json
{
  "platform": {
    "os": "linux",                     // "linux", "windows", "android", "macos"
    "label": "Linux Mint 22.3",
    "architecture": "x86_64",
    "shells": [{"id": "bash", "label": "Bash"}],
    "default_shell": "bash",
    "workspace_root": "/home/user/NerveForgeProjects"
  },
  "full_access": {"armed": true, "seconds_remaining": 3590},
  "limits": {"max_command_mb": 40.0, "max_output_mb": 50.0}
}
```

`full_access.armed` must be `true` before you can run commands.

---

### Step 2 — run terminal commands

#### 1. Queue a command: `POST /api/full-access/run`

```json
{
  "command": "git status && df -h",
  "timeout_seconds": 60,
  "shell": "bash",              // Linux/Android: bash, zsh, sh, fish; Windows: powershell, cmd, wsl
  "cwd": "/path/to/project"     // optional working directory
}
```

Response (`202 Accepted`):

```json
{"ok": true, "id": "c7a8b9e0-1234-5678-9abc-def012345678", "status": "queued"}
```

#### 2. Poll the result: `GET /api/full-access/jobs/<job_id>`

Poll every 0.3–0.5 s until `status` reaches a terminal value (`done`, `error`, `timeout`,
`cancelled`):

```json
{
  "id": "c7a8b9e0-1234-5678-9abc-def012345678",
  "status": "done",
  "return_code": 0,
  "output": "On branch main\nnothing to commit, working tree clean\n"
}
```

---

### Step 3 — platform notes

* **🐧 Linux:** shell `bash`; the usual GNU/Linux stack, `apt`, `systemctl`, `journalctl`.
* **🪟 Windows:** shells `powershell` (recommended) or `cmd`; PowerShell cmdlets (`Get-ChildItem`,
  `Get-Process`, `dotnet build`) work. WSL is available as `wsl` / `wsl-bash`.
* **📱 Android (Termux):** shells `bash`, `zsh`, `sh`; package manager `pkg`
  (`pkg install <pkg>`); device storage at `/sdcard` or `~/storage/shared/`; hardware APIs through
  `termux-battery-status`, `termux-vibrate`, `termux-toast` (with Termux:API installed); `tsu`/`su`
  work when the device is rooted.

---

### Step 4 — work with project files (`/api/workspace/*`)

* **List:** `POST /api/workspace/list` with `{"path": "."}`
* **Read:** `POST /api/workspace/read` with `{"path": "src/main.py"}`
* **Write:** `POST /api/workspace/write` with `{"path": "src/main.py", "content": "..."}`
  (the previous version is backed up automatically)

The workspace endpoints are locked until the project sandbox (YOLO) or full access is unlocked.

---

### Step 5 — ask what this machine can do (`/api/skills`, `/api/tools`)

Before starting a reverse-engineering or forensics job, ask the bridge instead of guessing:

```bash
curl -H "Authorization: Bearer <TOKEN>" https://<TUNNEL_URL>/api/skills?state=ready
curl -H "Authorization: Bearer <TOKEN>" https://<TUNNEL_URL>/api/tools
```

```json
{
  "skills": [
    {"id": "binary-triage", "state": "ready", "missing": [],
     "tools": ["objdump", "strings"], "summary": "What a file is before you run it"}
  ],
  "summary": {"total": 12, "by_state": {"ready": 3, "partial": 2, "blocked": 7}}
}
```

`state` is `ready`, `partial` or `blocked`, computed from what is actually installed. `GET
/api/skills/<id>` returns the body **and** that verdict: follow a `ready` skill, start a `partial`
one only up to the point where its `missing` tools are needed, and do not start a `blocked` one —
say what is missing instead. `GET /api/tools/plan?id=<tool>` says whether a one-press download
exists; if it does, tell the user to press it (or run
`python3 -m nerveforge.toolkit --install <tool>`), and do not try to install anything yourself.

Skills are standard `SKILL.md` files (`skills/<id>/SKILL.md`), so they also work outside this
bridge: `GET /api/skills/<id>/SKILL.md` returns the same file as `text/markdown` with generated
front matter, and `GET /api/skills/bundle` returns all of them for writing into
`.agents/skills/`. Do not hand the `body` field to another agent when the file is what it needs —
the file carries `name`, `description` and the tool list in the shape a client reads.

### Step 6 — use an MCP server, if one is configured

`GET /api/mcp` lists sessions and `GET /api/mcp/presets` names what blocks each bridge. Call a tool
with:

```json
{"id": "ghidra-mcp", "tool": "decompile_function", "arguments": {"address": "0x401000"}}
```

A tool whose name suggests a change (`rename_`, `patch_`, `run_*`, …) is refused with `409`
`"changes state"`; resend with `"allow_mutating": true` **only after the user has approved it in
the panel**. Ask for `allow_mutating` on a read is a bug, not a shortcut.

### Step 7 — fast uploads (no token)

When you only need to create a new text file in the workspace root:

* `POST /api/public/scripts` — creates a `.cs` file: `{"filename": "Player.cs", "content": "..."}`
* `POST /api/public/assets` — creates a file with an allowlisted extension:
  `{"filename": "deploy.sh", "content": "..."}`

Both are create-only: an existing file is never overwritten (`409`).

---

## 3. Ready-to-run Python client

```python
import json
import ssl
import time
import urllib.request

TOKEN = "YOUR_TOKEN"
BASE = "https://YOUR-TUNNEL.trycloudflare.com"
CTX = ssl.create_default_context()


def run_cmd(command: str, timeout: int = 60, cwd: str | None = None) -> tuple[int, str]:
    """Queue a command on the target machine and poll it to completion."""
    payload = {"command": command, "timeout_seconds": timeout}
    if cwd:
        payload["cwd"] = cwd
    req = urllib.request.Request(
        f"{BASE}/api/full-access/run",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, context=CTX, timeout=15) as resp:
        job_id = json.loads(resp.read().decode("utf-8"))["id"]

    start = time.time()
    while time.time() - start < timeout + 5:
        poll = urllib.request.Request(
            f"{BASE}/api/full-access/jobs/{job_id}",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        with urllib.request.urlopen(poll, context=CTX, timeout=15) as resp:
            job = json.loads(resp.read().decode("utf-8"))
        if job.get("status") in ("done", "error", "failed", "timeout", "cancelled"):
            return job.get("return_code", -1), job.get("output", "")
        time.sleep(0.4)
    return -1, "Timeout polling command execution"


exit_code, output = run_cmd("uname -a || systeminfo")
print(f"Exit code: {exit_code}\nOutput:\n{output}")
```

---

## 4. When the bridge is an MCP server

An operator can also run `python3 -m nerveforge.toolkit --serve` so that *this* bridge is an MCP
server for another agent. It offers `list_skills`, `read_skill`, `list_tools`, `docs`,
`workspace_list`, `workspace_read`, `workspace_write`, `run_command` and `mcp_servers`. Write and
run are absent unless it was started with `--allow-write`, and `run_command` additionally needs
armed full access — a `403` there means "ask the user to enable it", not "retry".

`docs` answers from **Context7** (`https://mcp.context7.com/mcp`), the one MCP client preset that
is hosted and always on: no install, no token. Use it for a third-party library's API instead of
remembering one — the tool name is discovered at call time, so a `get-library-docs` /
`query-docs` rename cannot break it.

## 5. Built-in self-documentation

* `GET /api/docs` or `GET /llms.txt` — open Markdown manual for agents.
* `GET /api/agent-prompt` — structured JSON with the system prompt and the endpoint map.
* [docs/API.md](docs/API.md) — the full route reference (generated from the code).
