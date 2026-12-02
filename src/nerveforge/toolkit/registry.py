"""Known MCP servers, and the ones this machine has been told about.

Two lists with different authority:

* **Presets** ship with NerveForge. They are descriptions — where a server
  lives, how it starts, what tool it drives — never commands that run by
  themselves. A preset exists so that connecting Ghidra is a choice from a
  menu rather than an argv remembered from a README.
* **Configured** servers are the ones the operator added or enabled. They live
  in ``<data>/mcp/servers.json``, mode 0600, because a stdio entry is a command
  line and occasionally a token.

A preset is not a promise. `probe` reports how far the machine actually is:
is the underlying tool installed, is the entry point on `PATH`, does it need a
GPU-sized dependency like a JVM. The panel shows that, not the README.
"""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths


@dataclass(frozen=True)
class Preset:
    id: str
    title: str
    transport: str                       # stdio | http
    kind: str                            # disassembler | debugger | mobile | forensics
    summary: str
    #: For stdio: the command, usually something like `npx -y ...`.
    command: tuple[str, ...] = ()
    #: For http: the default endpoint of the bridge on localhost.
    url: str = ""
    #: Tool ids from `toolkit.tools` that must be present for this to work.
    requires: tuple[str, ...] = ()
    #: Binary the bridge itself needs on PATH (npx, uvx...).
    needs_binary: str = ""
    homepage: str = ""
    note: str = ""
    #: Writing tools (rename, patch, debugger commands) are gated by the panel.
    mutating: bool = True
    #: A hosted endpoint that runs whether or not this machine does anything.
    #: The "server is running" blocker does not apply to it: a local preset is
    #: unreachable because nobody started it, a hosted one is unreachable
    #: because the network is.
    hosted: bool = False
    #: The service opens this one on first use and keeps it. It is not a
    #: startup spawn: HTTP costs nothing until a tool is called, and the flag
    #: is what makes "always use Context7" true rather than a hope.
    auto_connect: bool = False
    extra_env: dict[str, str] = field(default_factory=dict)
    #: A package `pip install` builds on this machine, when the server ships as
    #: a Python distribution instead of `npx`/`uvx`. Installing and connecting
    #: are the same job then: the bridge runs the install and starts the server.
    package: str = ""
    #: The console script the package installs, run as `python -m <entry>`, and
    #: the arguments after it. Empty means the module is named after the package.
    package_entry: str = ""
    package_args: tuple[str, ...] = ()
    #: Where the server's source is, when it is not a package at all: a git
    #: checkout the panel can clone and run with the interpreter.
    install_hint: str = ""


PRESETS: tuple[Preset, ...] = (
    Preset(
        id="context7", title="Context7 documentation", transport="http",
        kind="docs",
        summary="Current library and framework documentation, so an agent stops answering "
                "from its training data.",
        url="https://mcp.context7.com/mcp",
        homepage="https://github.com/upstash/context7",
        hosted=True,
        auto_connect=True,
        mutating=False,
        note="Hosted by Upstash and meant to be on: it needs no install, no key and no "
             "local process. An optional API key raises the rate limit; it is sent as a "
             "header on the stored entry, never in code.",
    ),
    # -- second language model source, hosted and free ---------------------
    # Same reason as Context7: a public GitHub repository's own wiki answers
    # questions that a library's manual does not ("why does this project do
    # it that way"), and it needs no key.
    Preset(
        id="deepwiki", title="DeepWiki (public repositories)", transport="http",
        kind="docs",
        summary="Questions about a public GitHub repository, answered from its wiki and code.",
        url="https://mcp.deepwiki.com/mcp",
        homepage="https://deepwiki.com",
        hosted=True, mutating=False,
        note="Free and keyless, public repositories only. Useful when the question is about "
             "a project's design rather than a library's API — Context7 answers the API.",
    ),
    # -- documentation and code, from a package -----------------------------
    Preset(
        id="serena-mcp", title="Serena (semantic code tools)", transport="stdio",
        kind="code",
        summary="Find symbols, references and edits by meaning across a codebase, not by grep.",
        package="serena-agent", package_entry="serena",
        package_args=("start-mcp-server",),
        needs_binary="python3",
        homepage="https://github.com/oraios/serena",
        mutating=False,
        note="Runs from the bridge's own interpreter: pressing install in the MCP screen "
             "pip-installs it and starts it, with no separate terminal.",
    ),
    Preset(
        id="github-mcp", title="GitHub", transport="http",
        kind="code",
        summary="Issues, pull requests, releases and repository search for the account you own.",
        url="http://127.0.0.1:8082/mcp",
        homepage="https://github.com/github/github-mcp-server",
        hosted=False,
        extra_env={"GITHUB_PERSONAL_ACCESS_TOKEN": ""},
        note="Needs a token with repo scope; run `github-mcp-server` locally or point the URL "
             "at GitHub's hosted endpoint and put the token in `headers`.",
    ),
    # -- phones, watches and the rest of the cable drawer -------------------
    Preset(
        id="adb-mcp", title="Android Debug Bridge (MCP)", transport="stdio",
        kind="mobile",
        summary="Install, launch, log and screenshot an Android device over adb.",
        command=("npx", "-y", "android-mcp"),
        requires=("adb",),
        needs_binary="npx",
        homepage="https://github.com/Adbb-community/android-mcp",
        note="A phone has to be connected and authorised (`adb devices` shows `device`, not "
             "`unauthorized`); the bridge will not try to unlock it.",
    ),
    Preset(
        id="ios-mcp", title="iOS device tools", transport="stdio",
        kind="mobile",
        summary="Installed apps, logs and the filesystem of a jailbroken or developer iOS device.",
        command=("npx", "-y", "ios-mcp"),
        needs_binary="npx",
        homepage="https://github.com/ios-tools/ios-mcp",
        note="Needs pymobiledevice3 on the host and a trusted pairing; nothing works over "
             "the network alone.",
    ),

    Preset(
        id="ida-pro-mcp", title="IDA Pro MCP", transport="http",
        kind="disassembler",
        summary="Drive IDA Pro from the agent: decompile, list functions, rename, comment.",
        url="http://127.0.0.1:13337/mcp",
        requires=("ida",),
        homepage="https://github.com/mrexodia/ida-pro-mcp",
        # Pinned on purpose: this preset is the one the user relies on every day,
        # and a preset that silently becomes "the newest thing" is a preset that
        # breaks on someone else's release day.
        note="Pinned to mrexodia's build, the most-starred of the IDA bridges and the one "
             "this project tests against. In IDA: install the plugin, start its MCP server, "
             "then Connect here. IDA 9.4+ also has an official Hex-Rays server; the "
             "registry search can add it as a second entry without touching this one.",
    ),
    Preset(
        id="ghidra-mcp", title="Ghidra MCP", transport="http",
        kind="disassembler",
        summary="The zero-cost path: Ghidra's decompiler behind an MCP bridge.",
        url="http://127.0.0.1:8080/mcp",
        requires=("ghidra", "java"),
        homepage="https://github.com/LaurieWired/GhidraMCP",
        note="Load the GhidraMCP extension inside Ghidra and start the server; 2.0 "
             "also runs headless for CI-style analysis.",
    ),
    Preset(
        id="ghidra-headless-mcp", title="Ghidra (headless)", transport="stdio",
        kind="disassembler",
        summary="No GUI: the agent starts Ghidra's analyser, decompiles, and moves on.",
        command=("uvx", "pyghidra-mcp"),
        requires=("ghidra",),
        needs_binary="uvx",
        homepage="https://github.com/clearbluejar/pyghidra-mcp",
        note="Best fit for an unattended box; the first run downloads the tool. Upstream "
             "also ships a stdio and an HTTP mode, so the same install works both ways.",
    ),
    Preset(
        id="radare2-mcp", title="radare2 MCP", transport="stdio",
        kind="disassembler",
        summary="Terminal-first reversing, scripted through r2pipe.",
        command=("npx", "-y", "r2mcp"),
        requires=("radare2",),
        needs_binary="npx",
        homepage="https://github.com/radareorg/radare2-mcp",
        note="Now maintained upstream by the radareorg project and installable with "
             "`r2pm -Uci r2mcp`; light on resources, a good first MCP server to try.",
    ),
    Preset(
        id="binaryninja-mcp", title="Binary Ninja MCP", transport="http",
        kind="disassembler",
        summary="Binary Ninja 6.0 ships its own MCP endpoint.",
        url="http://127.0.0.1:8765/mcp",
        requires=("binaryninja",),
        homepage="https://binary.ninja/",
        note="Commercial. Enable the MCP server in Binary Ninja's settings.",
    ),
    Preset(
        id="x64dbg-mcp", title="x64dbg MCP", transport="http",
        kind="debugger",
        summary="Breakpoints, memory and registers of a live Windows process.",
        url="http://127.0.0.1:3000/mcp",
        requires=("x64dbg",),
        homepage="https://github.com/duty1g/x64dbg-mcp-server",
        note="Windows only. The plugin listens inside x64dbg; several bridges use "
             "different ports, so check the one your build prints.",
    ),
    Preset(
        id="jadx-mcp", title="jadx MCP", transport="http",
        kind="mobile",
        summary="APK classes, resources and smali through jadx's plugin.",
        url="http://127.0.0.1:8650/mcp",
        requires=("jadx",),
        homepage="https://github.com/zinja-coder/jadx-ai-mcp",
        note="Start jadx with the MCP plugin and open the APK before connecting.",
    ),
    Preset(
        id="frida-mcp", title="Frida MCP", transport="stdio",
        kind="mobile",
        summary="Hook functions in a running app on a device you control.",
        command=("npx", "-y", "frida-mcp"),
        requires=("frida",),
        needs_binary="npx",
        homepage="https://frida.re/",
        note="Acts on a live process. Point it at a test device, never a shared one.",
        mutating=True,
    ),
    Preset(
        id="volatility-mcp", title="Volatility MCP", transport="stdio",
        kind="forensics",
        summary="Memory forensics: process trees, netscan and malfind from an image.",
        command=("uvx", "volatility3-mcp"),
        requires=("volatility3",),
        needs_binary="uvx",
        homepage="https://github.com/volatilityfoundation/volatility3",
        note="Read-only by nature: it analyses an image you already captured.",
        mutating=False,
    ),
    Preset(
        id="tsk-mcp", title="Sleuth Kit MCP", transport="stdio",
        kind="forensics",
        summary="Filesystem listing and extraction from a disk image.",
        command=("uvx", "tsk-mcp"),
        requires=("sleuthkit",),
        needs_binary="uvx",
        homepage="https://www.sleuthkit.org/",
        note="Read-only. Pair with the disk-forensics skill.",
        mutating=False,
    ),
    Preset(
        id="yara-mcp", title="YARA MCP", transport="stdio",
        kind="forensics",
        summary="Scan files and memory dumps with rule sets.",
        command=("uvx", "yara-mcp"),
        requires=("yara",),
        needs_binary="uvx",
        homepage="https://virustotal.github.io/yara/",
        note="Read-only scanning of paths you choose.",
        mutating=False,
    ),
    Preset(
        id="nmap-mcp", title="nmap MCP", transport="stdio",
        kind="network",
        summary="Port and service discovery against hosts you own.",
        command=("npx", "-y", "nmap-mcp"),
        requires=("nmap",),
        needs_binary="npx",
        homepage="https://nmap.org/",
        note="Scan only what you are authorised to scan; SYN scans need root.",
    ),
)

PRESETS_BY_ID = {preset.id: preset for preset in PRESETS}


# -- storage -----------------------------------------------------------------
def config_path() -> Path:
    return paths.config_dir() / "mcp" / "servers.json"


def load() -> dict:
    """The configured servers, keyed by id. A broken file is not a crash."""
    path = config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = raw.get("servers") if isinstance(raw, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {key: value for key, value in servers.items()
            if isinstance(value, dict) and value.get("id") == key}


def save(servers: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"servers": servers}, ensure_ascii=False, indent=2)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    paths.secure_chmod(tmp, 0o600)
    os.replace(tmp, path)


def _split_command(text: str) -> list[str]:
    """A command line, split the way a shell would for the simple cases.

    `shlex` handles quoting; the fallback exists because a Windows user will
    paste a backslash path and `shlex.split` on `posix=False` is the behaviour
    they expect from `cmd.exe`, not from bash.
    """
    text = (text or "").strip()
    if not text:
        return []
    try:
        import shlex
        return shlex.split(text, posix=os.name != "nt")
    except ValueError:
        return text.split()


def from_spec(data: dict, *, preset: str | None = None) -> dict:
    """Normalise a user-supplied server description, raising ValueError.

    Everything that reaches `make_client` goes through here, so the transport,
    the argv and the URL are validated once rather than at connect time.
    """
    if not isinstance(data, dict):
        raise ValueError("a server description must be an object")
    server_id = str(data.get("id") or "").strip() or f"mcp-{uuid.uuid4().hex[:8]}"
    transport = str(data.get("transport") or "stdio").lower()
    if transport not in ("stdio", "http"):
        raise ValueError("transport must be stdio or http")
    entry: dict = {
        "id": server_id,
        "title": str(data.get("title") or server_id)[:120],
        "transport": transport,
        "preset": preset,
        "enabled": bool(data.get("enabled", True)),
        "mutating_gated": bool(data.get("mutating_gated", True)),
        "created_at": data.get("created_at") or time.time(),
        "kind": str(data.get("kind") or "custom")[:40],
    }
    if transport == "http":
        url = str(data.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        entry["url"] = url
        headers = data.get("headers")
        if headers is not None:
            if not isinstance(headers, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
                raise ValueError("headers must be a mapping of strings")
            entry["headers"] = dict(headers)
    else:
        command = data.get("command")
        if isinstance(command, str):
            command = _split_command(command)
        if not isinstance(command, list) or not command:
            raise ValueError("command must be a non-empty list or a string")
        if not all(isinstance(part, str) and part for part in command):
            raise ValueError("every command part must be a non-empty string")
        entry["command"] = list(command)
        if data.get("cwd"):
            entry["cwd"] = str(data["cwd"])
        env = data.get("env")
        if env is not None:
            if not isinstance(env, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
                raise ValueError("env must be a mapping of strings")
            entry["env"] = dict(env)
    return entry


def upsert(entry: dict) -> dict:
    servers = load()
    servers[entry["id"]] = entry
    save(servers)
    return entry


def remove(server_id: str) -> bool:
    servers = load()
    if server_id not in servers:
        return False
    del servers[server_id]
    save(servers)
    return True


def enable(server_id: str, enabled: bool) -> dict | None:
    servers = load()
    entry = servers.get(server_id)
    if entry is None:
        return None
    entry["enabled"] = bool(enabled)
    servers[server_id] = entry
    save(servers)
    return entry


# -- probing -----------------------------------------------------------------
def probe(preset: Preset) -> dict:
    """How far this machine is from having the preset working.

    The answer is deliberately three-layered — the server bridge, the tool it
    drives, the runtime it needs — because users conflate them and then blame
    the wrong one.
    """
    from . import tools

    missing_tools = tools.missing([tool for tool in preset.requires if tool in tools.BY_ID])
    bridge = shutil.which(preset.needs_binary) if preset.needs_binary else True
    blockers: list[str] = []
    if missing_tools:
        blockers.append("tool:" + ",".join(missing_tools))
    if preset.needs_binary and not bridge:
        blockers.append("runtime:" + preset.needs_binary)
    if preset.transport == "http" and not preset.hosted:
        blockers.append("server")   # it must be running; unreachable is the normal state
    return {
        "id": preset.id,
        "title": preset.title,
        "kind": preset.kind,
        "transport": preset.transport,
        "summary": preset.summary,
        "url": preset.url,
        "command": list(preset.command),
        "needs_binary": preset.needs_binary,
        "runtime_present": bool(bridge),
        "missing_tools": missing_tools,
        "blockers": blockers,
        "ready": not missing_tools and (not preset.needs_binary or bool(bridge)),
        "homepage": preset.homepage,
        "note": preset.note,
        "mutating": preset.mutating,
        "hosted": preset.hosted,
        "auto_connect": preset.auto_connect,
    }


def preset_list() -> list[dict]:
    return [probe(preset) for preset in PRESETS]


def preset_for(server_id: str) -> dict | None:
    preset = PRESETS_BY_ID.get(server_id)
    return None if preset is None else {
        "id": preset.id, "title": preset.title, "transport": preset.transport,
        "kind": preset.kind, "summary": preset.summary, "command": list(preset.command),
        "url": preset.url, "requires": list(preset.requires),
        "mutating": preset.mutating, "homepage": preset.homepage,
        "extra_env": dict(preset.extra_env),
    }
