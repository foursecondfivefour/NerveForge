---
name: dependency-audit
description: "What a project actually pulls in, which version has a known hole, and what a fix would break. Use when working on: supply-chain, audit, dependencies."
license: MIT
metadata:
  category: dev
  tags: supply-chain, audit, dependencies
  optional-tools: nmap
---

# Dependency and supply-chain audit

The question is not "is this package popular". It is "which of these things runs
in my build, at which version, and what would a compromise look like".

## Order of steps

1. **Build the real list.** The lockfile, not the manifest. `pip freeze`,
   `npm ls --all`, `cargo tree`, `go list -m all`. Transitive dependencies are
   most of the surface and none of the attention.
2. **Pin what you report.** Version, resolved URL, and the hash if the tool
   records one. A finding without a version is not reproducible.
3. **Check for known holes against a source you name.** The advisory database
   and its date; "probably fine" is not a result.
4. **Look at what changed recently.** A dependency that was stable for two
   years and shipped three releases this month is a different risk from one
   that has not moved — including the risk of an abandoned package being taken
   over.
5. **Ask what it can reach.** A build-time dependency that runs arbitrary code
   in CI is a different finding from a runtime library that parses your input.
6. **Write the fix with its blast radius.** Upgrade, replace, or pin-and-wait;
   and what breaks if you do.

## What people get wrong

- Auditing only direct dependencies.
- Trusting a version range. `>=1.0` in a manifest resolves to whatever was
  newest at build time, which is not the thing you tested.
- Ignoring the install scripts. `postinstall` and `build.rs` run before your
  first line of code does.

## Definition of done

A table of dependencies with version and advisory status, the two or three that
actually matter ranked by reachability, and a concrete upgrade plan with what
it would break.

## With the tools here

No dedicated tool is required; the package managers do the listing. This skill
is the procedure. `nmap` is listed only because an audit sometimes ends with
"and what is actually exposed on the box that runs it".
