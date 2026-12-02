"""Skills joined with the tool registry: what can be done here, right now.

The join is the whole point. A skill that names `ghidra` is advice; a skill
that names `ghidra` on a machine *with* ghidra is a capability. Everything the
panel and the agent see comes from this module so there is one answer, not two.

Three states, not two:

- ``ready`` — every required tool is present;
- ``partial`` — a required tool is missing, the rest can still be done;
- ``blocked`` — nothing the skill needs is installed.

That third state exists because "blocked" and "partial" lead to different
advice: "install Ghidra" versus "you can start triage and stop before the
decompiler".
"""
from __future__ import annotations

from . import skillcatalog, tools


def readiness(skill: skillcatalog.SkillSpec) -> dict:
    """How far a skill can be taken on this host, and why."""
    required = tools.status(list(skill.tools)) if skill.tools else []
    optional = tools.status(list(skill.optional_tools)) if skill.optional_tools else []
    missing_required = [row["id"] for row in required if not row["available"]]
    present_required = [row["id"] for row in required if row["available"]]
    if not skill.tools or not missing_required:
        state = "ready"
    elif present_required:
        state = "partial"
    else:
        state = "blocked"
    row = {
        "id": skill.id,
        "title": skill.title,
        "category": skill.category,
        "summary": skill.summary,
        "tags": list(skill.tags),
        "state": state,
        "required": required,
        "optional": optional,
        "missing": missing_required,
        # A skill whose only blocker is a downloadable tool is one click away;
        # saying so is the difference between a menu and a dead end.
        "installable": bool(missing_required) and all(
            row["downloadable"] for row in required if row["id"] in missing_required),
        "body_available": (skillcatalog.SKILLS_DIR / skill.file).is_file(),
    }
    row["note"] = _advice(row)
    return row


def listing() -> list[dict]:
    return [readiness(skill) for skill in skillcatalog.CATALOGUE]


def get(skill_id: str) -> dict | None:
    """One skill with its full text, or ``None`` when the id is unknown."""
    skill = skillcatalog.BY_ID.get(skill_id)
    if skill is None:
        return None
    row = readiness(skill)
    row["body"] = skillcatalog.body(skill)
    row["note"] = _advice(row)
    return row


def _advice(row: dict) -> str:
    """One sentence the agent can act on, in the skill's own terms."""
    if row["state"] == "ready":
        return "All required tools are installed here."
    names = ", ".join(row["missing"])
    if row["state"] == "partial":
        return (f"Can be started; {names} is missing, so stop where the skill needs it. "
                f"Install it from the Tools tab to go further.")
    if row["installable"]:
        return (f"Nothing it needs is installed. {names} can be downloaded from the "
                f"Tools tab without a package manager.")
    return (f"Nothing it needs is installed. {names} must be installed from the "
            f"vendor or a package manager.")


def search(query: str) -> list[dict]:
    return [readiness(skill) for skill in skillcatalog.search(query)]


def summary() -> dict:
    rows = listing()
    by_state: dict[str, int] = {}
    for row in rows:
        by_state[row["state"]] = by_state.get(row["state"], 0) + 1
    return {"total": len(rows), "by_state": by_state,
            "categories": skillcatalog.categories()}


def agent_block() -> str:
    """A compact Markdown section for AGENTS.md-style documentation.

    Only ready and partial skills are listed as usable; blocked ones are named
    with their missing tool, because an agent that tries a blocked skill wastes
    a turn discovering what this paragraph could have told it.
    """
    rows = listing()
    ready = [row for row in rows if row["state"] == "ready"]
    blocked = [row for row in rows if row["state"] == "blocked"]
    lines = ["## Skills and tools on this machine", ""]
    if ready:
        lines.append("Ready now:")
        lines += [f"- `{row['id']}` — {row['summary']}" for row in ready]
    partial = [row for row in rows if row["state"] == "partial"]
    if partial:
        lines.append("")
        lines.append("Partly available (missing tool named):")
        lines += [f"- `{row['id']}` — missing {', '.join(row['missing'])}" for row in partial]
    if blocked:
        lines.append("")
        lines.append("Not available here (do not attempt):")
        lines += [f"- `{row['id']}` — needs {', '.join(row['missing'])}" for row in blocked]
    return "\n".join(lines) + "\n"
