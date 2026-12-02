# Skills, tools and MCP

**English** · [Русский](ru/TOOLKIT.md)

The bridge lets an agent run things. This layer tells the agent what is worth running on
*this* machine, and how to get what is missing without a package manager or root.

Three ideas, deliberately separate:

| Term | What it is | Where it lives |
|---|---|---|
| **Skill** | A written procedure plus the tools it declares | `src/nerveforge/toolkit/skills/<id>/SKILL.md` |
| **Tool** | An external program or Python module, with the release asset a download would use | `src/nerveforge/toolkit/tools.py` |
| **MCP server** | Somebody else's tool server, spoken to over JSON-RPC | `src/nerveforge/toolkit/registry.py` |

A skill is *not* a runner. It cannot execute anything; it tells an agent how to approach a job and
which tools it needs. Execution stays where it already was: the approval queue or full access.

---

## Skills

A skill is a folder whose name is the id, holding a `SKILL.md`
(`skills/binary-triage/SKILL.md`) — the **Agent Skills** layout that Claude Code, Cursor, Codex,
Copilot and the other clients of [agentskills.io](https://agentskills.io) read. The catalogue
(`skillcatalog.CATALOGUE`) carries the tool list; the file carries the YAML front matter and the
prose, and tests check all three against each other. The head of `binary-triage/SKILL.md`:

```
---
name: binary-triage
description: "First ten minutes with an unknown file: what it is, what it links, whether it is packed. Use when working on: reversing, triage, static."
license: MIT
metadata:
  category: re
  tags: reversing, triage, static
  tools: strings, objdump
  optional-tools: binwalk, yara, lief, capstone
---
```

Two of those fields are the standard's: `name` must be the folder, lowercase, and `description` is
the only thing another agent reads before deciding to open the file. The rest live under
`metadata`, where the spec puts anything a client does not interpret — `category`, `tags`, and the
`tools` list that is this bridge's own contract: `GET /api/skills` resolves each name against what
is installed here and reports one of three states.

| State | Meaning | What the agent should do |
|---|---|---|
| `ready` | Every required tool is present | Follow the procedure |
| `partial` | Some are present | Start, and stop where the missing tool is needed |
| `blocked` | None are present | Do not start; say what is missing |

`read_skill` returns the body **and** that verdict together, so an agent that was handed a skill
cannot mistake it for an instruction it can carry out. `skills` exposes the same verdict as a
block an agent can paste into its own context (`GET /api/mcp/server/tools` →
`list_skills`).

Twelve ship:

| Skill | Category | Requires | Optional | Typical use |
|---|---|---|---|---|
| `binary-triage` | re | strings, objdump | binwalk, yara, LIEF, capstone | What is this file, what does it link, what does it print |
| `function-recovery` | re | ghidra | radare2, IDA, Binary Ninja, capstone | Find the interesting functions in a stripped binary |
| `dynamic-tracing` | re | gdb | x64dbg, frida | Follow a program while it runs |
| `native-debugging` | dev | gdb | objdump | Breakpoints, backtraces, memory at a crash |
| `dependency-audit` | dev | — | nmap | What a project pulls in, and which parts are reachable |
| `malware-static` | malware | strings | yara, binwalk, exiftool, ghidra | Indicators without executing anything |
| `protocol-reversing` | protocol | tshark | scapy, strings | Reconstruct a wire format from a capture |
| `android-apk` | mobile | jadx | apktool, adb, frida | Manifest, permissions, Java from an APK |
| `firmware-iot` | forensics | binwalk | strings, ghidra, sleuthkit | Unpack an image, find the root filesystem |
| `disk-forensics` | forensics | sleuthkit | plaso, exiftool | Partitions, deleted files, file carving |
| `memory-forensics` | forensics | volatility3 | yara | Processes, connections, injected code from a dump |
| `yara-authoring` | forensics | yara | strings | Turn indicators into a rule that can be run again |

A skill is ready when **every** tool in `requires` is present; the optional ones only make it
better. `dynamic-tracing` is the clearest case of why the list is not a wish: it names GDB because
that is what the procedure actually uses, and lists Frida as optional rather than pretending either
one can stand in for the other.

Adding a skill is one file plus one entry in `skillcatalog.CATALOGUE`; a test checks that every
declared tool exists in the catalogue and that every file is present and non-trivial.

### Taking a skill somewhere else

The point of following the standard is that the file is not ours alone. A skill can be handed to
another agent as it stands:

| Route | Answers | Use |
|---|---|---|
| `GET /api/skills/<id>` | JSON with `body` (the procedure) and the verdict | This bridge's own screens |
| `GET /api/skills/<id>/SKILL.md` | `text/markdown`, a complete standard file | Drop into `.agents/skills/<id>/` |
| `GET /api/skills/bundle` | Every skill as `{path, content}`, plus the version | Install all of them at once |
| `GET /api/skills/<id>/validate` | `{valid, problems}` against the spec's rules | Before publishing one |

`/skill.md` in lowercase answers the same thing as `/SKILL.md`; the name of the file is a
convention, and an agent holding one spelling should not have to discover the other. The front
matter is generated by `skillcatalog.front_matter()` rather than written into the files, so the
version of the bridge that produced a copy is recorded in it and the two representations cannot
argue about the tool list.

### Skills from GitHub, and which one to take

Twelve skills ship with the bridge. More exist than could ever be written here, so
`GET /api/skills/sources?q=` searches GitHub for `SKILL.md` files and ranks what it finds, and
the panel has the same search on the Skills screen. `POST /api/skills/downloaded` installs one;
it writes `<data>/skills/<name>/SKILL.md`, outside the package, so `pip install --upgrade` does
not replace it and an uninstall does not take the operator's skills with it. A removed one is
gone with `DELETE /api/skills/downloaded/<name>`, which refuses a skill that ships here.

### Keeping a downloaded skill current

A downloaded skill is a copy of a file someone else owns, and that file changes. Two routes and
one rule:

| Route | Effect |
|---|---|
| `GET /api/skills/downloaded/<name>/check-updates` | Compares the local file with the one it came from, by SHA-256. Reads only. |
| `POST /api/skills/downloaded/<name>/update` | Fetches again, validates, replaces. Keeps the previous file as `SKILL.md.bak`. |

**Nothing checks on a timer.** The bridge reaches GitHub when a person presses *Check*, and at no
other time: a receiver that polls a third party while the operator sleeps is a different product.
The check answers one of four states, and each one is a decision the operator can act on:

- `current` — the same bytes as upstream;
- `update` — upstream has a different file that would install;
- `broken` — upstream changed but the new file would not install (a renamed `name`, no
  `description`). Staying on the old version is the right answer and the reason is shown;
- `unknown` — no `SOURCE` was recorded, or GitHub could not be reached. The message says which.

A file is compared by content, never by a version number, because a skill has none. The update
re-fetches rather than reusing the check: the file can change between the two, and a check is not
a licence to write. The old copy is kept for one generation — a procedure may be something a
person edited by hand, and dropping that edit silently is a small data loss.

The ranking (`toolkit/skillrank.py`) is deliberately explainable, because the interesting part
is disagreeing with it. Three things are weighed:

| Signal | Weight | Why |
|---|---|---|
| Repository stars | 6 | The only evidence anyone other than the author has looked at it |
| Author's standing | 4 | Followers, plus a little for how much else they publish |
| Freshness | 3 | A skill is prose about a tool; a year of silence means the tool moved on |

Three rules shape the result, and each exists because of a case that actually happens:

- **The floor is absolute.** Under 100 stars a repository scores zero however famous its
  author. A 100k-follower account with a twenty-star repository is not evidence of anything.
- **The author cannot rescue, only lift.** The exception the operator named — an unknown
  author whose repository is nevertheless well known — is normal here and scores well: a 4,000
  star repository with three followers scores 71, above a 200-star one from an account with
  100k. The author term adds to a real repository; it never supplies one.
- **A giant repository's fame is damped.** 486,000 stars against 15,000 followers means the
  *project* is famous, not the person, and a thousand skills inherit the number. Past twenty
  times the author's following and 10,000 stars, the repository term loses up to a third.

Stars say a source is good; they say nothing about whether it is on topic. So the search reads
the file (at most eight per search — each read is a GitHub call), and a file that does not
mention the query's subject scores zero however famous it is. That one rule is what turned the
first live run's answer from "half a million stars, about REST APIs" into the malware triage
skills the query was actually for.

The verdict travels with the file only as far as `metadata.tools`: another client will read it but
cannot check it, because it does not know what is installed on this machine. That check stays here,
where the answer is real.

---

## Tools

`tools.py` holds 24 `ToolSpec` entries across five categories: `re`, `debug`, `mobile`,
`forensics`, `net`. Each spec records how to *find* the tool (`binaries`, `module`), how to
*describe* installing it otherwise (`packages`), and how a download would *name* the asset
(`github`, `github_asset`, `github_asset_windows`, `github_asset_android`,
`github_archive_member`).

Detection is deliberately cheap and truthful: a local download in `<data dir>/tools/` wins over
anything on `PATH`, so the copy the installer verified is the copy that runs. A Python module counts
as installed when `importlib.util.find_spec` finds it without importing it.

### The installer

`POST /api/tools/install` and `python3 -m nerveforge.toolkit --install <id>` share one code path,
the same one the cloudflared button uses:

1. resolve the newest release through the GitHub API (`tag_name`, assets, `digest`);
2. pick the asset for this platform, falling back to a name match if the project moved the build
   number;
3. stream it to a temporary file, checking the SHA-256 GitHub published in the same response and
   the declared size;
4. unpack one member by basename (a zip or a tarball — never `extractall`), or copy a lone binary;
5. `chmod 0700` into `<data dir>/tools/` and report what was installed.

Any failure — no asset for this platform, missing digest, truncated body, `403` rate limit, a
member that is not in the archive — leaves no file behind and returns `409` with the reason. When a
project publishes no standalone Linux binary the plan says so, names the package managers that do
have it, and the route answers `400` rather than pretending a button exists.

### What is downloadable, and what is not

| Downloadable | Not downloadable (use the package manager) |
|---|---|
| radare2, jadx (zip with a directory inside) | Ghidra, IDA Pro, Binary Ninja, the Sleuth Kit |
| YARA, x64dbg (Windows assets only) | Frida, Volatility, Plaso, capstone, LIEF (pip) |

An asset without a `digest` is refused outright: a download that cannot be verified is a download
that should not happen automatically.

---

## MCP as a client

MCP is JSON-RPC 2.0. The handshake is `initialize` (protocol `2025-06-18`) →
`notifications/initialized` → `tools/list` → `tools/call` → `tools/call` result with
`content: [{type: "text"}]`. Two transports:

- **HTTP** (`transport: "http"`): one POST per message, optionally an SSE stream in the answer,
  `Mcp-Session-Id` kept for the session. This connects to a server **the user already runs** — an
  IDA plugin, a Ghidra extension, a Binary Ninja window.
- **stdio** (`transport: "stdio"`): a child process, line-delimited JSON, stdout carrying nothing
  but protocol, stderr captured for the error message. This starts a process, so it happens only
  when somebody presses connect. Nothing is spawned at startup, and nothing is respawned in the
  background.

Eighteen presets ship with the address or argv each expects, and `probe()` names exactly what
is missing:

| Preset | Transport | Blocked by |
|---|---|---|
| `context7` | http `mcp.context7.com/mcp` (hosted) | nothing: no install, no token |
| `deepwiki` | http `mcp.deepwiki.com/mcp` (hosted) | nothing; public repositories only |
| `serena-mcp` | stdio `pip install serena-agent` | `python3`; install from this screen |
| `github-mcp` | http `127.0.0.1:8082/mcp` | `github-mcp-server` and a token in `headers` |
| `adb-mcp` | stdio `npx -y android-mcp` | `npx`, a connected and authorised phone |
| `ios-mcp` | stdio `npx -y ios-mcp` | `npx`, pymobiledevice3, a trusted pairing |
| `ida-pro-mcp` | http `127.0.0.1:13337/mcp` | IDA 9.4+ and the plugin listening |
| `ghidra-mcp` | http `127.0.0.1:8080/mcp` | a Ghidra window with the extension, a JVM |
| `ghidra-headless-mcp` | stdio `uvx pyghidra-mcp` | `uvx`, Ghidra |
| `radare2-mcp` | stdio `npx -y r2mcp` | `npx`, radare2 |
| `binaryninja-mcp` | http `127.0.0.1:8765/mcp` | Binary Ninja with its MCP server |
| `x64dbg-mcp` | http `127.0.0.1:3000/mcp` | Windows, x64dbg, the plugin |
| `jadx-mcp` | http `127.0.0.1:8650/mcp` | jadx-ai-mcp running |
| `frida-mcp` | stdio `npx -y frida-mcp` | `npx`, `frida-tools` |
| `volatility-mcp` | stdio `uvx volatility3-mcp` | `uvx`, Volatility 3 |
| `tsk-mcp` | stdio `uvx tsk-mcp` | `uvx`, the Sleuth Kit |
| `yara-mcp` | stdio `uvx yara-mcp` | `uvx`, YARA |
| `nmap-mcp` | stdio `npx -y nmap-mcp` | `npx`, nmap |

`probe()` reports three separate blockers, because they need three different fixes: a missing tool
(`tool:ghidra`), a missing runtime (`runtime:uvx`), and a server that is not listening (`server`) —
the last one only applies to HTTP presets that are not **hosted**. A hosted preset points at
somebody else's HTTPS endpoint, so there is no local process to be missing and no blocker to
report.

### Context7: documentation, on by default

`context7` is the one preset that is **always on**. It is hosted
(`https://mcp.context7.com/mcp`, Streamable HTTP), needs no token and no install, and the bridge
opens it when the MCP state is first read rather than waiting for a connect click. Nothing is
spawned — it is one HTTPS request — and the one cost of an offline machine is a failed request
that is reported in `/api/mcp` instead of raised.

Two things follow from "always on", and both are the point:

- **The agent is told to use it, not merely allowed to.** `/llms.txt`, `GET /api/docs` and
  `GET /api/agent-prompt` say that library documentation comes from Context7 before code that
  depends on a third-party API is written, and `docs` is a tool on the bridge's own MCP server,
  so an IDE agent sees it in `tools/list` without being told anything.
- **The tool name is discovered, not hard-coded.** Context7 has shipped both
  `get-library-docs`/`resolve-library-id` and newer names; the `docs` tool asks `tools/list`
  and picks the tool that returns pages over the one that only resolves an id. A name written
  into this file would be a bug waiting for someone else's release.

`GET /api/mcp/docs` lists the server's tools and connects it on first use;
`POST /api/mcp/docs/call` with `{"id": "context7", "tool": "...", "arguments": {...}}` calls one
without a prior listing, which is the call an agent makes after a reconnect when nothing is
cached. A free API key from `context7.com/dashboard` raises the rate limits and is optional; if
configured, it is passed as an `Authorization` header and redacted in the audit log like every
other secret.

### What is audited, and what is refused

Every `tools/call` writes one JSON line to `<data dir>/mcp-audit.jsonl`: time, server, tool,
argument keys with secret-looking values (`token`, `key`, `secret`, `password`, `authorization`,
`cookie`) replaced by `***`, and whether the call succeeded. A failure is logged too, because "it
did not work" is exactly what you want a record of later.

A tool whose **name** suggests a mutation (`rename`, `patch`, `set_`, `write`, `create`, `delete`,
`remove`, `run`, `exec`, `continue`, `breakpoint`, `comment`, `type`, `define`) is refused with
`409` until the request carries `allow_mutating: true`. The panel only sends that after a
confirmation dialog. The heuristic is crude on purpose: MCP has no required "this is a mutation"
flag, and the cost of one extra click is smaller than a renamed function in someone's database.

Results are truncated at 64 KiB with a flag, so a decompiler that returns a megabyte cannot take
the panel down.

---

## MCP as a server

```bash
python3 -m nerveforge.toolkit --serve                # read-only
python3 -m nerveforge.toolkit --serve --allow-write  # adds write and run
```

It speaks `2025-06-18` over stdio and advertises nine tools:

| Tool | Mutating | What it does |
|---|---|---|
| `list_skills`, `read_skill` | no | The catalogue and one skill's body, with its verdict |
| `list_tools` | no | The tool catalogue for this machine |
| `docs` | no | Current library documentation from Context7; tool name and arguments are discovered |
| `workspace_list`, `workspace_read` | no | The workspace, through the same sandbox as the API |
| `workspace_write` | **yes** | Write a file; needs `--allow-write` |
| `run_command` | **yes** | Run a command; needs `--allow-write` **and** armed full access |
| `mcp_servers` | no | Which MCP servers are connected and configured |

Each tool carries `annotations.readOnlyHint`, so a client can tell before calling. The HTTP surface
is the same handler: `GET /api/mcp/server/tools` and `POST /api/mcp/server/call` let the panel
exercise its own MCP tools without starting a second process.

A second flag rather than a flag on the first is the whole point: an agent that can write to the
workspace should have been asked for it explicitly.

---

## Configuration on disk

| Path | Mode | Contents |
|---|---|---|
| `<config>/mcp/servers.json` | `0600` | Configured servers: transport, command or URL, env, headers, enabled |
| `<data>/mcp-audit.jsonl` | `0600` | One line per call, connect and failure |
| `<data>/tools/<name>` | `0700` | Downloaded tools; preferred over `PATH` |

The registry is validated on read and written atomically: a file that is not JSON, a list where an
object belongs, or an entry without an id is treated as an empty registry rather than a crash —
losing configuration is bad, refusing to start is worse.

---

## Routes

`GET /api/skills[?q=&state=]`, `GET /api/skills/<id>`, `GET /api/tools[?category=&q=]`,
`GET /api/tools/plan?id=`, `POST /api/tools/install`, `GET /api/mcp`, `GET /api/mcp/presets`,
`GET /api/mcp/tools?id=`, `GET|POST /api/mcp/config`, `POST /api/mcp/{connect,disconnect,call,enable}`,
`DELETE|POST /api/mcp/delete`, `GET /api/mcp/server/tools`, `POST /api/mcp/server/call`.

The generated reference with request and response shapes is [API.md](API.md). Status codes carry
meaning: `400` a malformed request, `401` no token, `404` a name nobody has, `409` "the machine says
no" (cannot reach the server, disabled, digest mismatch, mutation refused), `429` the server did not
answer in time.
