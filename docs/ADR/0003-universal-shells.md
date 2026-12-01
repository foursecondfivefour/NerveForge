# 0003. Shells are a type registry, not a chain of name branches

**English** · [Русский](../ru/ADR/0003-universal-shells.md)

**Status:** accepted (7.0.8, replaces the Unity bridge)

## Context

The project had a dedicated Unity bridge (.cs/.shader), and the shell list was hardcoded in
`if shell == "powershell" ... elif shell == "cmd"` branches. Every new shell (zsh, fish, WSL)
required edits in three places, and on Android (Termux) binary paths are entirely different.

## Decision

- `platform_support.SHELL_REGISTRY` is data, not code: `id`, `label`, `kind`
  (`posix` | `powershell` | `cmd` | `wsl`).
- `uzhas_manager.build_argv` branches on the **kind**, not on the name; adding a shell is one
  registry entry.
- The Unity bridge is gone: `/api/public/assets` accepts the extensions of any text artifact (extend
  with `NERVEFORGE_PUBLIC_UPLOAD_EXTRA`), and `/api/public/scripts` remains as a legacy `.cs` route.

## Consequences

- The same code runs on Linux, macOS, Windows (PowerShell/CMD/WSL) and Termux; tests exercise both
  branches through `is_windows()`.
- `wsl` invokes `-e sh -lc` instead of string concatenation, so quoting survives.
