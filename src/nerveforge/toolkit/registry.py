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
import re
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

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
# -- what a stored entry promises, and whether it can keep the promise --------

class EntryProblem(NamedTuple):
    """One reason a stored entry cannot be started here, and what to do about it."""

    code: str
    detail: str
    fix: str


def problems(entry: dict) -> list[EntryProblem]:
    """Everything that would make ``connect`` fail, checked *before* it runs.

    The failure this exists for is the one an operator causes by editing: a
    command that was right on their laptop, an `npx` that is not installed, a URL
    with a typo. Without this the symptom is a child process that starts, prints
    nothing, and dies — which reads as "the bridge is broken", not "this entry is
    wrong". A check up front turns it into a sentence with a fix.
    """
    found: list[EntryProblem] = []
    transport = str(entry.get("transport") or "stdio").lower()
    if transport not in ("stdio", "http"):
        return [EntryProblem("transport", f"unknown transport {transport!r}",
                             "use transport \"stdio\" or \"http\"")]
    if transport == "http":
        url = str(entry.get("url") or "")
        if not url.startswith(("http://", "https://")):
            found.append(EntryProblem(
                "url", "the url must be absolute and start with http:// or https://",
                "edit the entry and give the full endpoint, including the path"))
        return found

    command = entry.get("command") or []
    if isinstance(command, str):
        command = _split_command(command)
    if not command:
        found.append(EntryProblem(
            "command", "a stdio server needs a command",
            "edit the entry and give the argv, for example: npx -y some-mcp-server"))
        return found
    binary = str(command[0])
    # An absolute path must exist; a bare name is looked up in PATH. Both are the
    # same question — "would exec find it" — asked in the way the OS asks it.
    resolved = shutil.which(binary)
    if resolved is None:
        hint = (f"install {binary}, or edit the entry to use an absolute path"
                if not os.path.isabs(binary)
                else f"the file {binary} is not there; reinstall it or fix the path")
        code = "missing_binary"
        if binary in ("npx", "node"):
            hint = ("Node.js is not on PATH; install Node.js, or point the entry at "
                    "the server's own binary instead of running it through npx")
            code = "missing_runtime"
        elif binary in ("uvx", "uv"):
            hint = ("uv is not on PATH; install uv, or point the entry at an "
                    "absolute path to the server binary")
            code = "missing_runtime"
        found.append(EntryProblem(code, f"{binary} was not found", hint))
    return found


def health_rows(entries: dict, presets: list[dict]) -> list[dict]:
    """The health verdicts for a panel listing: stored entries *and* presets.

    The panel lists presets, not the config file, so a report keyed only by stored
    id would say nothing about nine of the ten rows a person sees. Presets that
    are not configured are checked in the state they would be installed in, which
    is exactly the question "will connect work if I press it".
    """
    rows = {row["id"]: row for row in health(entries)["servers"]}
    for preset in presets:
        if preset.get("id") in rows:
            continue
        sample = {"id": preset.get("id"), "title": preset.get("title") or preset.get("id"),
                  "transport": preset.get("transport"), "url": preset.get("url"),
                  "command": preset.get("command") or [], "kind": preset.get("kind")}
        issues = problems(sample)
        rows[sample["id"]] = {
            "id": sample["id"], "title": sample["title"], "kind": sample["kind"],
            "transport": sample["transport"], "enabled": False,
            "configured": False, "ok": not issues,
            "problems": [issue._asdict() for issue in issues],
        }
    for row in rows.values():
        row.setdefault("configured", True)
    return sorted(rows.values(), key=lambda row: str(row["id"]))


def health(entries: dict | None = None) -> dict:
    """One verdict per stored server: usable, or why not.

    Reported as a whole because the interesting failures are correlated: a
    machine without Node.js has three broken entries at once, and seeing them
    together says "install Node" instead of "fix this one, now this one".
    """
    entries = load() if entries is None else entries
    rows = []
    for server_id, entry in sorted(entries.items()):
        issues = problems(entry)
        rows.append({
            "id": server_id,
            "title": entry.get("title") or server_id,
            "kind": entry.get("kind") or "custom",
            "transport": entry.get("transport"),
            "enabled": bool(entry.get("enabled", True)),
            "ok": not issues,
            "problems": [issue._asdict() for issue in issues],
        })
    broken = [row for row in rows if not row["ok"]]
    return {"servers": rows, "total": len(rows), "broken": len(broken),
            "ok": not broken}


def config_path() -> Path:
    return paths.config_dir() / "mcp" / "servers.json"


#: Every read-modify-write of `servers.json` holds this. The HTTP server is
#: threaded, and two panel actions at once (enable one server, update another)
#: each loaded the file, changed their entry and saved — the later save erased
#: the earlier change.
_LOCK = threading.RLock()


def _locked(func):
    def wrapper(*args, **kwargs):
        with _LOCK:
            return func(*args, **kwargs)
    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    wrapper.__wrapped__ = func
    return wrapper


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
    if not servers:
        # Removing the last server should leave the install as it was found: an
        # empty `servers.json` is a file nobody asked for, and it is the first
        # thing a person sees when they check whether the uninstall worked.
        # `load()` already treats a missing file as "no servers", so this loses
        # nothing — including on the next read.
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    # Entries carry `headers` and `env`, which is where API keys go: the file is
    # created 0600 instead of being chmod-ed after it was written at the umask.
    paths.write_secret(path, json.dumps({"servers": servers}, ensure_ascii=False, indent=2))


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


@_locked
def upsert(entry: dict) -> dict:
    """Insert or replace one server, keeping the parts of its identity.

    A second write for the same id is how an *update* happens: the operator
    changes `pkg@1` to `pkg@2`. Replacing the object wholesale silently reset
    `created_at` and, when the caller did not repeat it, the `preset` it came
    from — so the panel lost the line back to the catalogue and every update made
    the server look new. Those two fields belong to the entry, not to the write.
    """
    servers = load()
    previous = servers.get(entry["id"]) or {}
    merged = dict(entry)
    merged["created_at"] = previous.get("created_at") or entry.get("created_at") or time.time()
    if not merged.get("preset") and previous.get("preset"):
        merged["preset"] = previous["preset"]
    servers[merged["id"]] = merged
    save(servers)
    return merged


@_locked
def remove(server_id: str) -> bool:
    servers = load()
    if server_id not in servers:
        return False
    del servers[server_id]
    save(servers)
    return True


# -- update and delete: the two operations that leave a mess when they fail ----

def backup_path(server_id: str) -> Path:
    """Where the previous version of an entry is kept.

    One file per id, next to the config, because an entry is a dozen fields and
    not a project: a directory tree of backups for it would be noise. The suffix
    is `.prev` and not `.bak` so it is obvious in a listing that this is one
    previous generation, not an accumulating pile.
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", server_id)[:80] or "server"
    return config_path().parent / f"{safe}.prev.json"


@_locked
def update(server_id: str, spec: dict) -> dict:
    """Replace an entry in place, keeping a copy of what was there.

    Updating is the operation that can quietly turn a working configuration into
    a broken one — a new package version, a moved binary, a changed URL. So it
    writes the old entry to ``.prev.json`` first and reports what changed; a
    caller that dislikes the result can call :func:`rollback` and get exactly the
    previous bytes back.
    """
    servers = load()
    previous = servers.get(server_id)
    if previous is None:
        raise KeyError(server_id)
    candidate = from_spec({**spec, "id": server_id}, preset=previous.get("preset"))
    # Identity is not the caller's to change in an update: the id is the key, and
    # created_at/preset describe where it came from. upsert() already keeps them,
    # but a caller that passed a different `preset` would be re-homing the entry.
    path = backup_path(server_id)
    paths.write_secret(path, json.dumps(previous, ensure_ascii=False, indent=2))
    # Compare after the merge, not before: upsert() normalises created_at and
    # preset, and comparing the candidate would report a change that did not
    # happen ("created_at" on every update, which reads as noise).
    saved = upsert(candidate)
    changed = sorted(key for key in set(previous) | set(saved)
                     if previous.get(key) != saved.get(key))
    return {"ok": True, "changed": changed, "server": saved, "backup": str(path),
            "previous": previous}


@_locked
def rollback(server_id: str) -> dict:
    """Put the previous version back, and say what it was."""
    path = backup_path(server_id)
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KeyError(server_id) from None
    if not isinstance(previous, dict) or previous.get("id") != server_id:
        raise KeyError(server_id)
    saved = upsert(previous)
    return {"ok": True, "server": saved, "restored_from": str(path)}


@_locked
def remove_with_backup(server_id: str) -> dict:
    """Delete an entry and keep the last version, so deletion is reversible.

    A delete that leaves nothing behind is a delete nobody can undo by accident —
    which is the wrong way round for a file a person can only edit by hand.
    """
    servers = load()
    entry = servers.get(server_id)
    if entry is None:
        raise KeyError(server_id)
    path = backup_path(server_id)
    paths.write_secret(path, json.dumps(entry, ensure_ascii=False, indent=2))
    remove(server_id)
    return {"ok": True, "id": server_id, "backup": str(path)}


@_locked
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
        # A package preset has no argv of its own: it runs from the bridge's
        # interpreter (`<python> -m serena ...`). Reporting `command: []` for it
        # was the panel's blind spot — the row said nothing about how the server
        # would start, and the health check read an empty argv as "no command".
        "command": list(preset.command) or list(_package_argv(preset)),
        "package": preset.package,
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


def _package_argv(preset: Preset) -> tuple[str, ...]:
    """How a package preset starts, computed here rather than at connect time.

    It has to be the same answer in both places: the interpreter that will run
    the child is `sys.executable`, so the argv shown to the operator and the argv
    actually spawned agree, and pip-installing into that interpreter is enough.
    """
    if not preset.package:
        return ()
    entry = preset.package_entry or preset.package.replace("-", "_")
    executable = getattr(preset, "interpreter", None) or sys.executable
    return (executable, "-m", entry, *preset.package_args)


def preset_list() -> list[dict]:
    return [probe(preset) for preset in PRESETS]


def preset_for(server_id: str) -> dict | None:
    preset = PRESETS_BY_ID.get(server_id)
    return None if preset is None else {
        "id": preset.id, "title": preset.title, "transport": preset.transport,
        "kind": preset.kind, "summary": preset.summary,
        # A package preset (serena) has no argv of its own; an empty one made
        # `POST /api/mcp/config {"preset": ...}` fail with "command must be a
        # non-empty list" for a preset the panel connects without trouble.
        "command": list(preset.command) or list(_package_argv(preset)),
        "url": preset.url, "requires": list(preset.requires),
        "mutating": preset.mutating, "homepage": preset.homepage,
        "extra_env": dict(preset.extra_env),
    }
