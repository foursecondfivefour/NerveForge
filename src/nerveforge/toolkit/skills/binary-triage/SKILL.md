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

# Binary triage

The first ten minutes decide whether the next two hours are wasted. Do not open
a decompiler yet.

## Order of steps

1. **Hash it and stat it.** `sha256sum`, size, mtime. A file nobody hashed is a
   file nobody can compare against a second copy.
2. **Identify, don't guess.** `file` for the container, then the header:
   `xxd -l 64`. A `MZ` that says "data" is usually a packed or overlay file.
3. **Ask what it links.** `readelf -d` (ELF) or `objdump -p` (PE) for imports.
   Few imports plus a large file is the classic packing signal; a single
   `LoadLibrary`/`dlopen` import is the same signal.
4. **Sections.** `readelf -S` / `objdump -h`. Entropy per section above ~7.0,
   or a section whose name is not a name, means unpacking comes first.
5. **Strings, but read them as evidence.** `strings -n 6` and look for: URLs,
   file paths, registry keys, error messages, library versions. Compiler
   messages tell you the toolchain; a version banner tells you the era.
6. **Only now** decide: static reversing, dynamic tracing, or unpacking.

## What people get wrong

- Running it "just to see". On a hostile sample that is the whole analysis,
  decided by accident. A skill that says `malware-static` says it for a reason.
- Trusting `file`. It reads the magic, not the meaning; a `.dll` renamed to
  `.so` is still a PE.
- Ignoring the build path. `/home/builder/src/foo` in a stripped binary names
  the project and often the exact commit.

## Definition of done

You can state, in one paragraph: what the file is, what it was built with,
whether it is packed, and which of the next skills applies. If you cannot say
"packed" or "not packed" with a reason, you are not done.

## With the tools here

`strings` and `objdump` are enough for steps 1–4. `binwalk` finds embedded
members; `yara` turns your findings into a reusable rule; `lief` reads headers
from Python when you want a table rather than a wall of output.
