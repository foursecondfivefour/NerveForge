---
name: firmware-iot
description: "Find the filesystem inside a firmware blob, then the interesting binaries inside that. Use when working on: firmware, iot, embedded."
license: MIT
metadata:
  category: forensics
  tags: firmware, iot, embedded
  tools: binwalk
  optional-tools: strings, ghidra, sleuthkit
---

# Firmware and embedded images

A firmware blob is usually a bootloader, a compressed kernel, a filesystem, and
some vendor code, glued together without an index. You are rebuilding the index.

## Order of steps

1. **Identify the container.** `binwalk firmware.bin` for signatures: U-Boot,
   squashfs, JFFS2, cramfs, LZMA, gzip. The header tells you where the pieces
   start; it does not tell you where they end.
2. **Extract, then check the extraction.** `binwalk -e` writes a directory per
   match. Open the largest result first — that is usually the filesystem.
3. **Filesystem first, binaries second.** Inside, `etc/init.d`, `etc/passwd`,
   `etc/shadow`, dropbear keys, web roots. Vendors ship secrets in images far
   more often than in apps.
4. **Architecture census.** `file` on every binary in `/bin` and `/usr/bin`.
   MIPS, ARM little and big endian, and a stray x86 binary are all common; the
   odd one out is often the newest code and the least tested.
5. **Find the update path.** How does the device accept firmware? Signed or
   not, checksummed or not. This is where the interesting findings live.
6. **Hardcoded keys and backdoors** — search for private keys, hardcoded SSH
   credentials, and debug endpoints switched on in the release build.
7. **Only then decompile** one or two binaries, starting with the web server or
   the update daemon.

## What people get wrong

- Trusting `binwalk -e` output size. Extraction can fail quietly on truncated
  images; compare offsets to the original blob.
- Assuming the root filesystem is the whole story. There is usually a second
  partition — user data or a recovery image — with the older, weaker code.
- Running `emulation "to see the UI"` on your own network. A device that boots
  under QEMU is a device making network calls; isolate it first.

## Definition of done

A list of the partitions and filesystems with offsets, the architecture map,
and the update mechanism's trust decision explained in one paragraph.

## With the tools here

`binwalk` for discovery and extraction, `strings` for fast sweeps, `ghidra` for
the binaries you chose to look at. `sleuthkit` when the extracted piece is a
real filesystem with deleted files in it.
