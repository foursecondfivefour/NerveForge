---
name: function-recovery
description: "Rebuild a function map from a stripped binary, then name things until the code reads. Use when working on: reversing, decompiler, symbols."
license: MIT
metadata:
  category: re
  tags: reversing, decompiler, symbols
  tools: ghidra
  optional-tools: radare2, ida, binaryninja, capstone
---

# Function and symbol recovery

A stripped binary is not unreadable, it is unnamed. The work is to name things
until the code explains itself.

## Order of steps

1. **Let the decompiler do its pass first.** Import, run auto-analysis, and
   only then look. Reading a half-analysed database is how people conclude the
   binary is obfuscated when it was merely not analysed.
2. **Start from the edges, not the middle.** Imports tell you what the program
   touches; strings tell you what it says. Find the functions that reference
   them — those are the boundary with the outside world and always have a
   meaning you can name.
3. **Name as you go, in the program's vocabulary.** `read_config`,
   `verify_license`, `decrypt_blob`. A renamed function is a docstring that
   compilers cannot strip. Resist `sub_401000 → do_stuff`.
4. **Type the data, not just the code.** A `char*` that is always 16 bytes long
   is a hash. Re-type it and the surrounding code usually simplifies.
5. **Follow the call graph down.** From the entry points inward, breadth
   first. Depth first on a large binary is how a day disappears into one
   function's bit tricks.
6. **Write the map down.** Function, purpose, evidence. It is what a reviewer
   reads and what you will need tomorrow.

## What people get wrong

- Starting at `main`. It is often the least interesting function: a dispatcher.
- Ignoring the C++ runtime. `std::string` and `std::vector` shapes repeat;
  learn them once and hundreds of functions become readable.
- Renaming without evidence. A wrong name is worse than `sub_...`, because the
  next person believes it.

## Definition of done

The three or four functions that carry the logic have names, types and a
one-line purpose each, and you can narrate the program's flow from entry to
output without opening the disassembly again.

## With the tools here

`ghidra` gives you the decompiler and the database. `radare2` is the terminal
route and scripts well when you want to batch-rename. The MCP bridges
(`ida-pro-mcp`, `GhidraMCP`) let an agent drive the same database directly —
see the MCP tab, and prefer them for the rename-heavy middle of the work.
