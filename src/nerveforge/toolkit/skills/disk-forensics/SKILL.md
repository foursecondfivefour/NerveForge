---
name: disk-forensics
description: "Read a disk image without changing it: partitions, timelines, deleted files. Use when working on: forensics, disk, timeline."
license: MIT
metadata:
  category: forensics
  tags: forensics, disk, timeline
  tools: sleuthkit
  optional-tools: plaso, exiftool
---

# Disk and filesystem forensics

Read the disk, never mount it read-write. Every step below is designed so that
the original image is still the original image when you are done.

## Order of steps

1. **Hash, then work from the copy.** `sha256sum image.dd`. If the acquisition
   log says otherwise, the log is your first finding.
2. **Partition layout.** `mmls image.dd` — partition table, offsets, sizes.
   An unexpected partition is not "weird", it is the next thing to examine.
3. **Filesystem inventory.** `fls -r -p -o OFFSET image.dd` for a recursive
   listing with full paths. Note that `fls` shows deleted entries with a `*`;
   those are candidates, not results.
4. **Timeline.** `fls -m / -o OFFSET` piped into `mactime`, or `plaso` when
   you want a body file across many artefacts. A timeline without a question is
   a wall; start from the moment of interest and move outward.
5. **Extract specific files.** `icat -o OFFSET image.dd INODE > out.bin`, then
   hash the extracted file and keep the inode in the report.
6. **Deleted data.** Only after the live filesystem is understood. Recovery is
   `tsk_recover` into a fresh directory; unallocated space is a separate pass.
7. **Report with provenance.** Every claim needs image hash, offset, inode.

## What people get wrong

- Mounting loopback "just to look". Mount changes access times and gives every
  other tool a chance to write.
- Treating `mactime` output as truth for MACB. The four timestamps have
  different reliability per filesystem; say which one your conclusion rests on.
- Chasing deleted files before the live ones. Usually the answer is in files
  that were never deleted.

## Definition of done

A list of files that matter with inode, offset and extracted hash, plus a
timeline slice that supports the narrative — and an original image whose hash
still matches the acquisition.

## With the tools here

The Sleuth Kit (`mmls`, `fls`, `icat`, `tsk_recover`) does the filesystem work.
`plaso` builds the super-timeline when there is more than one artefact source.
`exiftool` for the metadata of anything you extract.
