"""The skill catalogue: what the toolbox knows how to do, and with what.

A skill here is *knowledge plus a dependency list*, not an executable recipe.
It tells the agent how this kind of work is actually done — the order of steps,
the thing people forget, the point where a result becomes trustworthy — and
names the tools that work needs. `skilldoc` then intersects that list with what
is installed, so the agent is told what it can do *here* rather than what a
blog post did on someone else's machine.

Skills live as Markdown files next to this module. They are data: adding one is
a file plus a row, with no code to touch.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SkillSpec:
    id: str
    title: str
    category: str            # re | forensics | malware | mobile | protocol | dev
    summary: str
    tools: tuple[str, ...] = ()   # ids from toolkit.tools
    tags: tuple[str, ...] = ()
    #: A skill with no required tool still works; one whose required tools are
    #: missing must say so instead of pretending.
    optional_tools: tuple[str, ...] = ()

    @property
    def file(self) -> str:
        return f"{self.id}.md"


#: Ordered roughly the way an investigation runs: identify, take apart,
#: explain, then write it down.
CATALOGUE: tuple[SkillSpec, ...] = (
    SkillSpec(
        id="binary-triage",
        title="Binary triage",
        category="re",
        summary="First ten minutes with an unknown file: what it is, what it links, whether it is packed.",
        tools=("strings", "objdump"),
        optional_tools=("binwalk", "yara", "lief", "capstone"),
        tags=("reversing", "triage", "static"),
    ),
    SkillSpec(
        id="function-recovery",
        title="Function and symbol recovery",
        category="re",
        summary="Rebuild a function map from a stripped binary, then name things until the code reads.",
        tools=("ghidra",),
        optional_tools=("radare2", "ida", "binaryninja", "capstone"),
        tags=("reversing", "decompiler", "symbols"),
    ),
    SkillSpec(
        id="dynamic-tracing",
        title="Dynamic tracing",
        category="re",
        summary="Watch a program do the thing: breakpoints, syscall traces, and what to record while it runs.",
        tools=("gdb",),
        optional_tools=("x64dbg", "frida"),
        tags=("debugging", "runtime"),
    ),
    SkillSpec(
        id="protocol-reversing",
        title="Protocol reversing",
        category="protocol",
        summary="Turn captured traffic into a message grammar, then into a client that can speak it.",
        tools=("tshark",),
        optional_tools=("scapy", "strings"),
        tags=("network", "protocol", "pcap"),
    ),
    SkillSpec(
        id="android-apk",
        title="Android APK analysis",
        category="mobile",
        summary="Unpack an APK, read the manifest and smali, hook the parts that only work on a device.",
        tools=("jadx",),
        optional_tools=("apktool", "adb", "frida"),
        tags=("mobile", "android", "apk"),
    ),
    SkillSpec(
        id="malware-static",
        title="Malware static analysis",
        category="malware",
        summary="IOCs and behaviour from a sample without running it — and the rules that keep it that way.",
        tools=("strings",),
        optional_tools=("yara", "binwalk", "exiftool", "ghidra"),
        tags=("malware", "ioc", "static"),
    ),
    SkillSpec(
        id="memory-forensics",
        title="Memory forensics",
        category="forensics",
        summary="Processes, network connections and injected code out of a RAM image, in that order.",
        tools=("volatility3",),
        optional_tools=("yara",),
        tags=("forensics", "memory", "dfir"),
    ),
    SkillSpec(
        id="disk-forensics",
        title="Disk and filesystem forensics",
        category="forensics",
        summary="Read a disk image without changing it: partitions, timelines, deleted files.",
        tools=("sleuthkit",),
        optional_tools=("plaso", "exiftool"),
        tags=("forensics", "disk", "timeline"),
    ),
    SkillSpec(
        id="yara-authoring",
        title="Writing YARA rules",
        category="forensics",
        summary="A rule that catches the family without catching the operating system.",
        tools=("yara",),
        optional_tools=("strings",),
        tags=("yara", "detection"),
    ),
    SkillSpec(
        id="firmware-iOT",
        title="Firmware and embedded images",
        category="forensics",
        summary="Find the filesystem inside a firmware blob, then the interesting binaries inside that.",
        tools=("binwalk",),
        optional_tools=("strings", "ghidra", "sleuthkit"),
        tags=("firmware", "iot", "embedded"),
    ),
    SkillSpec(
        id="native-debugging",
        title="Crash and native debugging",
        category="dev",
        summary="From a crash to the line that caused it: cores, symbols, and the checklist that finds the frame.",
        tools=("gdb",),
        optional_tools=("objdump",),
        tags=("debugging", "crash", "c"),
    ),
    SkillSpec(
        id="dependency-audit",
        title="Dependency and supply-chain audit",
        category="dev",
        summary="What a project actually pulls in, which version has a known hole, and what a fix would break.",
        tools=(),
        optional_tools=("nmap",),
        tags=("supply-chain", "audit", "dependencies"),
    ),
)

BY_ID = {skill.id: skill for skill in CATALOGUE}
SKILLS_DIR = Path(__file__).with_name("skills")


def body(skill: SkillSpec) -> str:
    """The Markdown body of a skill, or a plain refusal when it is missing."""
    path = SKILLS_DIR / skill.file
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        # A skill without its text is still listed: hiding it would leave the
        # agent wondering why a name it was given does not resolve.
        return f"# {skill.title}\n\n{skill.summary}\n"


def categories() -> dict[str, int]:
    counts: dict[str, int] = {}
    for skill in CATALOGUE:
        counts[skill.category] = counts.get(skill.category, 0) + 1
    return counts


def search(query: str) -> list[SkillSpec]:
    needle = (query or "").strip().lower()
    if not needle:
        return list(CATALOGUE)
    return [skill for skill in CATALOGUE
            if needle in " ".join((skill.id, skill.title, skill.summary,
                                   " ".join(skill.tags), skill.category)).lower()]
