---
name: native-debugging
description: "From a crash to the line that caused it: cores, symbols, and the checklist that finds the frame. Use when working on: debugging, crash, c."
license: MIT
metadata:
  category: dev
  tags: debugging, crash, c
  tools: gdb
  optional-tools: objdump
---

# Crash and native debugging

A crash is a question the program asked and the OS answered by killing it. The
job is to turn the answer back into a question.

## Order of steps

1. **Read the signal first, not the stack.** `SIGSEGV` at address `0x0` and
   `SIGABRT` after a `free()` are different stories. `dmesg | tail` has the
   faulting address and often the offset.
2. **Get symbols or get offsets.** A core without symbols still has frames;
   `bt` gives you addresses, `addr2line` and the build's `.debug` file turn
   them into lines. Reproduce with `-g -O0` if you build the target yourself.
3. **Find the first bad frame, working up.** The frame that crashed is usually
   innocent; the one that passed a bad pointer is the culprit.
4. **Print the invariants.** For the suspected frame: the pointer, whether it
   is NULL/freed/overwritten, and when it was last valid. A watchpoint answers
   "when did this change" faster than stepping.
5. **Reduce to a minimal reproduction.** Fewer inputs, fewer threads, fewer
   features. A crash you cannot reproduce on demand is not fixed, only
   postponed.
6. **Then fix, and add the test that would have caught it.** The test is part
   of the fix.

## What people get wrong

- Rebuilding with optimisations changed and calling it the same bug. `-O2`
  inlining moves the fault; keep the original build for the diagnosis.
- Reading the stack top-down as if the top frame were the cause.
- Debugging threads by pausing them. A data race that disappears under a
  debugger was still a data race.

## Definition of done

A reproduction command, the frame and line at fault, the value that was wrong
and why, plus a test that fails before the fix and passes after.

## With the tools here

`gdb` for cores and live sessions; `objdump` when you need to look at the
instruction the faulting address lands in. For Windows binaries, the same
method applies with `x64dbg` — see `dynamic-tracing`.
