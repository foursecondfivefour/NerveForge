---
name: dynamic-tracing
description: "Watch a program do the thing: breakpoints, syscall traces, and what to record while it runs. Use when working on: debugging, runtime."
license: MIT
metadata:
  category: re
  tags: debugging, runtime
  tools: gdb
  optional-tools: x64dbg, frida
---

# Dynamic tracing

Static analysis tells you what the code can do. Running it tells you what it
does. The gap between the two is where most bugs and most secrets are.

## Order of steps

1. **Decide what you are looking for before you run anything.** One question,
   written down: "which function decides the exit code", "where does this key
   become that ciphertext". Tracing without a question produces a log nobody
   reads.
2. **Set the smallest breakpoint that answers it.** A breakpoint on the
   writer, the syscall or the comparison — not on `main` "to warm up".
3. **Record, don't watch.** Use a command list (`gdb -x`) or a script so the
   run is repeatable and the output is a file. A session you cannot replay is
   an anecdote.
4. **Move outward only when stuck.** If the breakpoint never fires, the branch
   you assumed was taken is not taken — that is information, not failure.
5. **Capture the state at the boundary.** Registers, stack, and the memory the
   pointer points at, saved at the moment of interest. Later questions should
   be answerable from the dump.
6. **Re-read the disassembly with the trace in hand.** The dynamic run is how
   you choose which static function matters.

## What people get wrong

- Single-stepping through library code. Step over, or set the breakpoint past
  it; the standard library is not your target.
- Debugging a release build without symbols and calling the result noise. Build
  with symbols when you can; when you cannot, breakpoint on imports instead.
- Forgetting that the trace changes the program. Anti-debug checks, timing
  checks and race behaviour all notice a debugger.

## Definition of done

You can point at a specific address and say: this is where the value I care
about is computed, here is its input, here is its output. A saved log backs it.

## With the tools here

`gdb` on Linux, `x64dbg` on Windows. `frida` is the right tool when the target
is already running (or is a mobile app) and you want to hook a function rather
than stop the world. The x64dbg MCP servers expose breakpoints and memory to an
agent, so the loop above can run from the panel.
