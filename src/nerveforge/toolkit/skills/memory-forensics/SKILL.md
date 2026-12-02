---
name: memory-forensics
description: "Processes, network connections and injected code out of a RAM image, in that order. Use when working on: forensics, memory, dfir."
license: MIT
metadata:
  category: forensics
  tags: forensics, memory, dfir
  tools: volatility3
  optional-tools: yara
---

# Memory forensics

A RAM image is the only place where "what was running" is a fact rather than an
inference. It is also the most fragile evidence you will touch.

## Order of steps

1. **Hash the image before analysis**, and work from a copy. Every tool writes
   caches; a changed image is a contested image.
2. **Identify the image.** `vol -f image.raw windows.info` / `linux.info` (or
   `banners`). Symbols matter: without them most plugins will refuse, and a
   guessed profile is worse than no answer.
3. **Processes before everything else.** `pslist`, then `pstree`, then
   `psscan`. The three disagree for a reason — `psscan` finds terminated and
   unlinked processes, and the difference between the lists is the finding.
4. **Network second.** `netscan` / `netstat`. Match listening ports to the
   process that should own them; a listener with no matching process is what a
   rootkit looks like from here.
5. **Injected code.** `malfind` and `vadinfo`. A region that is executable and
   private and has no file backing it deserves a dump and a look.
6. **Persistence and credentials** last, because they are noisy: services,
   startup entries, loaded modules.
7. **Timeline what you found.** Order is the argument; a list of artefacts is
   not an incident.

## What people get wrong

- Running `strings` first. It buries the process table in noise and teaches you
  nothing about execution order.
- Trusting one plugin. Cross-view (list vs scan, with vs without) is the
  method; a single clean `pslist` does not mean a clean machine.
- Forgetting that memory is a snapshot of a changing system. Two images taken
  a minute apart are not two views of the same state.

## Definition of done

A process tree with the suspicious ones marked, network connections tied to
processes, and a short narrative that a second analyst could check against the
image without redoing the discovery.

## With the tools here

Volatility 3 is the engine. `yara` on dumped regions is how you go from
"suspicious" to "this family". For a disk image alongside this one, see
`disk-forensics`; the two timelines should agree.
