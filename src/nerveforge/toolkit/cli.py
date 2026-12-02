"""Command line for the toolbox, kept separate from the tunnel's CLI.

Two jobs that have nothing to do with a tunnel but belong to the same install:

* ``--serve`` runs NerveForge *as* an MCP server, so an IDE-side agent (or a
  Ghidra session) can talk to this machine. stdio is the transport every MCP
  client speaks; it is also the one that needs no port and no auth token,
  because the client is the process that started us.
* ``--install <tool>`` fetches one tool from the catalogue, verified, into the
  data directory. Same rules as the panel button.

Everything else lives in `python -m nerveforge.tunnel`, which is also what
``nerveforge`` on PATH runs.
"""
from __future__ import annotations

import argparse
import sys

from . import mcp, mcpserver, tools


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m nerveforge.toolkit",
        description="NerveForge toolbox: MCP server, tool installs, skills")
    parser.add_argument("--serve", action="store_true",
                        help="run as an MCP server on stdio (for IDA, Ghidra, Claude Desktop)")
    parser.add_argument("--list-skills", action="store_true",
                        help="print the skill catalogue with readiness on this machine")
    parser.add_argument("--list-tools", action="store_true",
                        help="print the tool registry and what is installed")
    parser.add_argument("--install", metavar="TOOL",
                        help="download a tool from its GitHub releases into the data dir")
    parser.add_argument("--http", metavar="HOST:PORT",
                        help="with --serve: listen on Streamable HTTP instead of stdio "
                             "(e.g. 127.0.0.1:8765, or 0.0.0.0:8765 to share on the LAN)")
    parser.add_argument("--allow-write", action="store_true",
                        help="with --serve: allow workspace_write and run_command")
    return parser.parse_args(argv)


def list_skills() -> int:
    from . import skilldoc
    for row in skilldoc.listing():
        missing = f" (missing: {', '.join(row['missing'])})" if row["missing"] else ""
        print(f"{row['state']:8} {row['id']:22} {row['title']}{missing}")
    return 0


def list_tools() -> int:
    for row in tools.status():
        marker = "+" if row["available"] else "-"
        how = f" {row['via']}: {row['path']}" if row["path"] else ""
        print(f"{marker} {row['id']:16} {row['label']}{how}")
    return 0


def install_tool(tool_id: str) -> int:
    from . import installer
    spec = tools.BY_ID.get(tool_id)
    if spec is None:
        print(f"unknown tool: {tool_id}", file=sys.stderr)
        return 2
    print(f"Downloading {spec.label}…", flush=True)
    try:
        report = installer.install(spec)
    except installer.ToolInstallError as exc:
        print(f"Cannot install {tool_id}: {exc}", file=sys.stderr)
        print(f"Packages: {json_packages(spec.packages)}", file=sys.stderr)
        return 1
    print(f"Installed {report['version']} at {report['path']} (SHA-256 checked)")
    return 0


def json_packages(packages: dict) -> str:
    return ", ".join(f"{manager}: {name}" for manager, name in sorted(packages.items())) or "none known"


def _parse_bind(value: str) -> tuple[str, int]:
    """`host:port` to a pair, with the errors a person actually makes named."""
    host, _, port_text = value.rpartition(":")
    if not host or not port_text:
        raise SystemExit(f"--http wants HOST:PORT, got {value!r}")
    try:
        port = int(port_text)
    except ValueError:
        raise SystemExit(f"--http port must be a number, got {port_text!r}") from None
    if not 0 < port < 65536:
        raise SystemExit(f"--http port out of range: {port}")
    return host, port


def serve(allow_write: bool, http: str | None = None) -> int:
    """JSON-RPC on stdio, or on a socket when `--http` asked for one."""
    from .mcpserver import Toolbox

    box = Toolbox(allow_writes=allow_write)
    if allow_write:
        # run_command needs an armed session in the receiver; this process has
        # no receiver, so say so once instead of failing on the first call.
        print("note: run_command needs a running receiver with full access armed",
              file=sys.stderr, flush=True)
    else:
        print("workspace_write and run_command are disabled; pass --allow-write",
              file=sys.stderr, flush=True)
    if http:
        host, port = _parse_bind(http)

        def ready(bound_host: str, bound_port: int) -> None:
            print(f"MCP server on http://{bound_host}:{bound_port}/mcp "
                  f"({mcp.PROTOCOL_VERSION}, also speaks {mcp.LEGACY_PROTOCOL_VERSION})",
                  file=sys.stderr, flush=True)

        return mcpserver.serve_http(box, host, port, ready=ready)
    return mcpserver.serve_stdio(box)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.serve:
        return serve(args.allow_write, args.http)
    if args.list_skills:
        return list_skills()
    if args.list_tools:
        return list_tools()
    if args.install:
        return install_tool(args.install)
    print("nothing to do: pass --serve, --list-skills, --list-tools or --install TOOL",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
