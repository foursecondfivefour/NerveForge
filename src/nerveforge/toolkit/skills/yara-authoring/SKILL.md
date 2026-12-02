---
name: yara-authoring
description: "A rule that catches the family without catching the operating system. Use when working on: yara, detection."
license: MIT
metadata:
  category: forensics
  tags: yara, detection
  tools: yara
  optional-tools: strings
---

# Writing YARA rules

A rule has two jobs: match the family, and not match everything else. Most
published rules do the first and skip the second.

## Order of steps

1. **Collect, don't invent.** Strings come from samples you have (`strings
   -n 6`), not from your imagination of what malware would say.
2. **Prefer structure to text.** Section names, import combinations, a
   distinctive sequence of API calls, a size range. Text changes between
   builds; structure survives recompilation.
3. **Pick the strongest few, not the most many.** Three good strings beat
   thirty ordinary ones; the ordinary ones are what create false positives.
4. **Write the condition in the language of your intent.** `2 of them and
   filesize < 2MB` says something; `any of them` says "I hope".
5. **Test against a corpus you did not write the rule on.** Clean system files
   first, then the family, then a near-miss (a different version, a packer).
6. **Name and date it.** `Family_Behaviour_YYYYMMDD`. A rule without a date is
   a rule nobody can maintain.

## What people get wrong

- `$s1 = "http://"`. That is a rule for the internet.
- Wide strings on a sample that only uses ASCII, or the reverse. `.wide` and
  `ascii` are cheap; say which one you mean.
- Ignoring performance. A rule with unbounded regex over a whole disk image
  costs the analyst an hour per run; anchor and bound the pattern.

## Definition of done

The rule fires on every sample from the family you have, fires on none of your
clean corpus, states which strings are load-bearing, and comes with a one-line
note on how someone would extend it.

## With the tools here

`yara` runs the rules; `strings` feeds them. When the rule is meant to catch a
memory-resident implant rather than a file, test it against `malfind` dumps
from `memory-forensics`.
