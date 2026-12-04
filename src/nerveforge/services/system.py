"""System, tunnel, docs and limits views shared by GET endpoints."""
from __future__ import annotations

import shutil
from pathlib import Path

from .. import paths
from .. import platform_support as host
from .. import workspace_manager as ws
from .._version import __version__
from ..http.routes.public_upload import public_kinds
from ..tunnel import install
from ..tunnel.commands import TunnelCommands

AGENT_DOCS_MARKDOWN = """# NerveForge AI Agent Gateway

NerveForge bridges AI agents on Arena.ai (Agent Mode) to a local terminal on any host:
Linux, macOS, Windows (PowerShell/CMD/WSL) and Android (Termux).

## Quick Start for AI Agents

1. **Authentication:**
   Include header in all protected requests: `Authorization: Bearer <TOKEN>`

2. **Discover Host & Status:**
   `GET /api/quick`
   Returns OS, every available shell (`shells`), default shell, full access status, tunnel URL,
   upload allowlist and data limits. Use the `shell` id from this list when dispatching commands.

3. **Execute Shell Commands (Full Access):**
   `POST /api/full-access/run`
   Body: `{"command": "echo hello", "timeout_seconds": 30, "shell": "bash", "cwd": "/optional/path"}`
   Response: `{"ok": true, "id": "<job_id>", "status": "queued"}`

   Poll result:
   `GET /api/full-access/jobs/<job_id>`
   Wait until `status` is 'done' or 'error', then read `output` and `return_code`.

4. **Stop Running Processes (Emergency Kill Switch):**
   `POST /api/full-access/stop`
   Terminates all running child process trees immediately.

5. **File Operations in Workspace:**
   - `POST /api/workspace/list` with `{"path": "."}`
   - `POST /api/workspace/read` with `{"path": "config.yaml"}`
   - `POST /api/workspace/write` with `{"path": "config.yaml", "content": "..."}`

6. **Public Drop Box (no token, create-only):**
   - `POST /api/public/assets` with `{"filename": "deploy.sh", "content": "..."}`
   - `POST /api/public/scripts` with `{"filename": "Player.cs", "content": "..."}`
   - Extension allowlist and limits: see `GET /api/quick` → `capabilities.public_upload`.

7. **Dynamic Limits & Tunnel Control:**
   - `GET /api/limits` / `POST /api/limits` with `{"max_command_mb": 40, "max_output_mb": 50}`
   - `POST /api/tunnel/config` with `{"mode": "tailscale"|"cloudflared"|"none"}`
     Returns 202: the switch is queued and applied by the tunnel process.

8. **Current Library Documentation (use this every time):**
   Before writing code against a library, framework, SDK or CLI you know only from
   training data, ask the bridge for its current documentation instead of guessing:

   `POST /api/mcp/docs/call`
   Body: `{"id": "context7", "tool": "<tool from GET /api/mcp/docs>",
           "arguments": {"libraryName": "fastapi", "query": "dependency injection"}}`

   `GET /api/mcp/docs` lists the available tools and connects the server on first
   use. Context7 is a hosted HTTP endpoint that needs no token and no local
   install, and the bridge keeps it connected, so there is nothing to set up and
   no reason to skip it. Versions, defaults and deprecated calls drift between
   releases; the model's memory of them does not. Treat a signature you have not
   confirmed here as a guess, and say so if the lookup fails.

9. **Skills: procedures with a verdict, and with a portable file:**
   `GET /api/skills` lists the procedures this machine can actually run (reverse engineering,
   forensics, mobile, protocol work), each as `ready`, `partial` or `blocked` based on the
   tools installed here; `GET /api/skills/<id>` returns the body together with that verdict,
   so a skill whose tools are missing says so before you start it.

   The files follow the Agent Skills standard (`SKILL.md`), so the same text works in other
   clients: `GET /api/skills/<id>/SKILL.md` answers `text/markdown` with generated front
   matter, and `GET /api/skills/bundle` returns all of them as `{path, content}` for writing
   into `.agents/skills/`. Read a skill before a reversing or forensics task instead of
   improvising the order of steps.
"""


def get_agent_prompt() -> dict:
    return {
        "system_instruction": (
            "You are connected to the user's machine via the NerveForge bridge. You can run shell "
            "commands in any installed shell (bash/zsh/sh/fish, PowerShell/CMD, WSL), edit files and "
            "build/compile projects. Use POST /api/full-access/run to dispatch commands and "
            "GET /api/full-access/jobs/<id> to poll output. Write files using POST /api/workspace/write. "
            "For library and framework documentation, always use the built-in Context7 server "
            "(GET /api/mcp/docs, then POST /api/mcp/docs/call) instead of relying on remembered "
            "APIs: it is hosted, needs no token, and is connected for you. Check it before you "
            "write code that depends on a third-party API, not only when a call fails. "
            "If a capability is missing, do not write an ad-hoc client: search the public MCP "
            "registry with GET /api/mcp/catalogue?q=<words> — it returns only servers this machine "
            "can actually start, each with the argv or URL already validated — then "
            "POST /api/mcp/catalogue/add {\"name\": \"...\"} to write it into the operator's list and "
            "POST /api/mcp/connect {\"id\": \"...\"} to start it. The same applies to phones and "
            "devices: `adb`, `fastboot` and the platform tools are in the tool registry "
            "(GET /api/tools, then POST /api/tools/install {\"id\": \"adb\"}), so installing the "
            "bridge is a request, not a scavenger hunt."
        ),
        "version": __version__,
        "base_headers": {
            "Authorization": "Bearer <TOKEN>",
            "Content-Type": "application/json",
        },
        "endpoints": {
            "quick_status": "GET /api/quick",
            "docs": "GET /api/docs",
            "run_command": "POST /api/full-access/run",
            "get_job": "GET /api/full-access/jobs/<id>",
            "stop_processes": "POST /api/full-access/stop",
            "workspace_list": "POST /api/workspace/list",
            "workspace_read": "POST /api/workspace/read",
            "workspace_write": "POST /api/workspace/write",
            "public_upload": "POST /api/public/assets",
            "public_script": "POST /api/public/scripts",
            "public_media": "POST /api/public/media",
            "public_docs": "POST /api/public/docs",
            "public_archive": "POST /api/public/archive",
            "limits": "GET/POST /api/limits",
            "tunnel_switch": "POST /api/tunnel/config",
            "docs_tools": "GET /api/mcp/docs",
            "docs_lookup": "POST /api/mcp/docs/call",
            "docs_server": "context7",
            "skills": "GET /api/skills",
            "skill": "GET /api/skills/<id>",
            "skill_document": "GET /api/skills/<id>/SKILL.md",
            "skills_bundle": "GET /api/skills/bundle",
            "mcp_catalogue": "GET /api/mcp/catalogue?q=<words>",
            "mcp_catalogue_add": "POST /api/mcp/catalogue/add",
            "mcp_connect": "POST /api/mcp/connect",
            "mcp_presets": "GET /api/mcp/presets",
            "tools": "GET /api/tools",
            "tool_install": "POST /api/tools/install",
        },
        # The passphrase is never part of a public answer. It is printed in the
        # terminal at startup and delivered to the local panel over loopback
        # only: GET 127.0.0.1:8767/bootstrap. An agent that needs it asks the
        # operator, who already has it in front of them.
        "full_access_phrase_hint": (
            "Ask the operator: the passphrase is printed in the terminal that runs "
            "NerveForge. It is never returned by a public endpoint."
        ),    }


# Single source of truth for the loopback panel listener.
LOCAL_ADMIN_PORT = 8767


class SystemService:
    def __init__(self, state, config_monitor, data_dir: Path | None = None,
                 tunnel_commands: TunnelCommands | None = None):
        self.state = state
        self.monitor = config_monitor
        self.data_dir = Path(data_dir or paths.data_dir())
        # The phrase is per installation and lives in services/phrase.py. This
        # service never caches it: a cached copy is how the value drifted into a
        # public answer once already.
        self.tunnel_commands = tunnel_commands or TunnelCommands(self.data_dir)

    def docs(self) -> str:
        return AGENT_DOCS_MARKDOWN

    def limits(self) -> dict:
        return self.state.get_limits()

    def tunnel(self) -> dict:
        """Current provider, plus the reason the last switch failed, if any.

        The switch itself happens in the tunnel process, so its only channel
        back to the panel is this payload. Without ``error`` the panel can see
        that ``mode`` stayed ``none`` but not why — which reads as "the button
        does nothing".
        """
        data = self.tunnel_commands.status()
        error = self.tunnel_commands.errors().get("last")
        data["error"] = error.get("message") if error else None
        return data

    def switch_tunnel(self, mode: str) -> dict:
        """Queue a provider switch for the tunnel process and report status."""
        status = self.tunnel_commands.request(mode)
        status["status"] = self.tunnel()
        return status

    def provider_problem(self, mode: str) -> str | None:
        """Why ``mode`` cannot run on this machine, or ``None`` if it can.

        Checked before queueing: the tunnel process reports the same thing, but
        only after the panel has already waited on it. The binaries are looked
        up exactly as the providers do, so the two cannot disagree.
        """
        if mode == "cloudflared" and not install.find_binary():
            return "cloudflared не найден: скачайте его в панели или установите в PATH"
        if mode == "tailscale" and not (shutil.which("tailscale")
                                        or shutil.which("tailscale.exe")):
            return "tailscale не найден в PATH"
        return None

    def events(self) -> list[dict]:
        return self.state.recent_events()

    def requests_view(self, limit: int = 200) -> list[dict]:
        return self.state.requests(limit)

    def quick(self) -> dict:
        local_admin_port = LOCAL_ADMIN_PORT
        platform_data = host.platform_info()
        platform_data["workspace_root"] = str(ws.ROOT)
        pending = sum(1 for c in self.state.commands.values() if c.get("status") == "pending")
        return {
            "version": __version__,
            "platform": platform_data,
            "tunnel": self.tunnel(),
            "full_access": self.state.uzhas_state(),
            "pending": pending,
            "capabilities": {
                "tailscale": bool(shutil.which("tailscale") or shutil.which("tailscale.exe")),
                "cloudflared": bool(install.find_binary()),
                "bubblewrap": bool(shutil.which("bwrap")),
                "public_upload": {
                    # The JSON drop box is unchanged; the streaming endpoints
                    # carry large files and advertise their own classes below.
                    "max_bytes": ws.PUBLIC_UPLOAD_MAX_BYTES,
                    "extensions": ws.public_upload_suffixes(),
                    "env_extra": "NERVEFORGE_PUBLIC_UPLOAD_EXTRA",
                    "streaming": public_kinds(),
                },
            },
            "limits": self.limits(),
            "local_admin_url": f"http://127.0.0.1:{local_admin_port}",
            "local_admin_port": local_admin_port,
        }

    def state_view(self, local_ui: bool = False) -> dict:
        from .approval import public_command
        self.state.commands.evict_finished(keep=100)
        with self.state.lock:
            ordered = sorted(self.state.commands.values(),
                             key=lambda c: c.get("created_at", 0), reverse=True)[:30]
            platform_data = host.platform_info()
            platform_data["workspace_root"] = str(ws.ROOT)
            return {"active": self.state.active_id,
                    "yolo_enabled": self.state.yolo_enabled,
                    "platform": platform_data,
                    "commands": [public_command(c, local_ui) for c in ordered]}

    def system_report(self) -> dict:
        from .. import config_manager as cfg
        return cfg.system_report()

    def configs(self) -> dict:
        return self.monitor.state()
