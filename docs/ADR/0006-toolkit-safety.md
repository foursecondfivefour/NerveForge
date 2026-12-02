# 0006. The toolbox never wins an argument with the machine

**English** · [Русский](../ru/ADR/0006-toolkit-safety.md)

**Status:** accepted (8.2.0)

## Context

Skills, a tool installer and MCP all reach outside the process: they name programs that may not
exist, download binaries from the internet, start child processes, and call tools on somebody
else's server. Each of those is an opportunity to fail in a way that looks like success — a
procedure that runs halfway, a download that was never verified, a "read-only" call that renamed
a function.

## Decision

Four rules, applied consistently:

1. **A skill reports what it cannot do here.** Readiness is computed from the machine, not
   declared in the file. `read_skill` returns the verdict with the body, so a skill cannot be
   used as an instruction when its tools are absent.
2. **Nothing is downloaded that cannot be verified.** The installer only uses assets whose
   SHA-256 came in the same API response that named the release, writes into the data directory
   with mode `0700`, and touches neither `PATH` nor the system. A project without a standalone
   Linux binary is reported as such; the route does not offer a button that would fail.
3. **A process starts only when somebody asks.** HTTP presets connect to a server the user runs;
   stdio presets spawn on connect and never at startup. There is no background reconnect.
4. **Mutations are refused by default.** MCP has no required "this changes state" flag, so a
   tool whose name suggests a change requires `allow_mutating`, and the server half requires
   `--allow-write` even to expose `workspace_write` and `run_command`. Every call is audited with
   secret-looking arguments redacted.

## Consequences

- A blocked skill is an ordinary answer, not an error. On a bare container seven of twelve are
  blocked, and that is the correct output rather than a gap to be papered over.
- Some genuinely read-only MCP tools are gated because of their names (`set_` in a getter). One
  extra confirmation is the accepted cost.
- The installer is useless without a network, by design: a local cache would need its own
  verification story, and "it was already there" is not one.
- The MCP server half cannot be quietly widened: a second flag is a second decision, visible in
  the command that started it.
