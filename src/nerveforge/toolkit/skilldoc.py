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
        # The Agent Skills name, which the standard requires to match the
        # folder and which other clients will look for.
        "name": skill.id,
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
        "body_available": skillcatalog.skill_path(skill).is_file(),
        # Downloaded skills are the operator's own additions: the panel marks
        # them so they can be removed again without touching the shipped ones.
        "source": "downloaded" if skill.category == "downloaded" else "shipped",
    }
    row["note"] = _advice(row)
    return row


def listing() -> list[dict]:
    return [readiness(skill) for skill in skillcatalog.all_skills()]


def get(skill_id: str) -> dict | None:
    """One skill with its full text, or ``None`` when the id is unknown."""
    skill = skillcatalog.find(skill_id)
    if skill is None:
        return None
    row = readiness(skill)
    # The procedure, not the YAML: the verdict and the tool list are already
    # fields here, and a second copy of them is a second thing to drift.
    row["body"] = skillcatalog.skill_body(skill)
    row["note"] = _advice(row)
    return row


def document(skill_id: str, *, version: str = "") -> str | None:
    """A complete `SKILL.md` for one skill, ready to be written to disk.

    This is the portable artefact: drop it into `.agents/skills/<id>/SKILL.md`
    or `.claude/skills/<id>/SKILL.md` and another agent has the same procedure,
    with the same name, description and declared tools.
    """
    skill = skillcatalog.find(skill_id)
    if skill is None:
        return None
    return skillcatalog.document(skill, version=version)


def documents(*, version: str = "") -> list[dict]:
    """Every skill as a `SKILL.md`, for a one-shot export."""
    return [{"id": skill.id, "path": f"{skill.id}/SKILL.md",
             "content": skillcatalog.document(skill, version=version)}
            for skill in skillcatalog.all_skills()]


def validate(skill_id: str) -> list[str]:
    """What stops this skill from loading in another agent, if anything.

    The spec's rules are few and mechanical, which is exactly why they are
    worth checking: a name with a capital letter, a description over 1024
    characters or a folder that disagrees with the name means the file is
    rejected silently by the client that was supposed to read it.
    """
    skill = skillcatalog.find(skill_id)
    if skill is None:
        return [f"unknown skill: {skill_id}"]
    problems = []
    if not skillcatalog.name_is_valid(skill.id):
        problems.append("name must be 1-64 lowercase letters, digits or single hyphens")
    if len(skillcatalog.description(skill)) > 1024:
        problems.append("description is longer than 1024 characters")
    path = skillcatalog.skill_path(skill)
    if not path.is_file():
        problems.append("no SKILL.md on disk")
    elif path.parent.name != skill.id:
        problems.append(f"folder {path.parent.name!r} does not match the name {skill.id!r}")
    return problems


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
    needle = (query or "").strip().lower()
    rows = [readiness(skill) for skill in skillcatalog.all_skills()]
    if not needle:
        return rows
    return [row for row in rows
            if needle in " ".join((row["id"], row["title"], row["summary"],
                                   " ".join(row.get("tags") or []),
                                   row["category"])).lower()]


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
