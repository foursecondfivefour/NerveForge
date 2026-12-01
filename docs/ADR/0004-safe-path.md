# 0004. One path-containment primitive

**English** · [Русский](../ru/ADR/0004-safe-path.md)

**Status:** accepted (7.0.8)

## Context

Three modules validated "path inside a root" independently: `workspace_manager`, `config_manager`
and `admin_helper`. The rules drifted: one allowed `~`, another allowed symlinks, a third permitted
nested files where only a direct child was expected. Every fix required three coordinated edits,
and once they did drift apart.

## Decision

`core/safe_path.py` is the only primitive:

- `PathPolicy(relative_only, forbid_symlinks, require_exists, must_be_file, reject_home)`;
- `resolve_within(raw, root, policy)` raises `PathEscape(ValueError)`;
- `contains_escape`, `is_within`, `same_device`.

Modules keep their own error wording (tests and UX depend on it) but take the rules from the policy.
`admin_helper` additionally requires a direct child and an extension allowlist for units.

## Consequences

- New code must use `resolve_within`, not `Path.resolve()`.
- `~` and Windows absolute forms are rejected on every OS: expanding `~` makes behaviour depend on
  the process `$HOME`, which already caused a bypass.
