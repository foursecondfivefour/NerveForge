"""Tool registry: what is installed, and where the download would come from.

The registry is the single answer to "can I actually do this", so it is
deliberately conservative. A tool counts as available only if it can be run:
either a binary is found, or a Python module imports. Finding a file called
`ghidra` on `PATH` is not enough — the point is to stop a skill from claiming a
capability the machine does not have.

Downloads are described, not performed. Each spec carries the release asset
naming for GitHub, the package name for the system managers, and a note, and
`tunnel/install.py` does the fetching. That keeps one downloader in the
codebase instead of one per feature.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths


@dataclass(frozen=True)
class ToolSpec:
    """One external program a skill may name."""

    id: str
    label: str
    category: str                 # re | debug | mobile | forensics | net | net
    binaries: tuple[str, ...] = ()
    module: str | None = None     # a Python package that counts as the tool
    #: GitHub `owner/repo` whose releases ship a standalone binary, if any.
    github: str | None = None
    #: Asset name template for linux/macOS; ``{version}`` is the release tag
    #: with its leading ``v`` removed. Empty means "no asset on this platform".
    github_asset: str = ""
    github_asset_windows: str = ""
    github_asset_android: str = ""
    #: The file to pull out of an archive, when the asset is not the binary.
    github_archive_member: str = ""
    #: Per system (linux | windows | macos | android): the command's path
    #: inside an archive that must be unpacked whole into `tools/<id>/`, because
    #: the command is a launcher that needs the rest (jadx: `bin/jadx` and
    #: `lib/*.jar`; radare2 on Windows: `radare2.exe` and its DLLs). Pulling out
    #: the one file installed a launcher that could not start.
    github_archive_tree: dict[str, str] = field(default_factory=dict)
    #: Package names per manager. `None` means "no package manager knows it".
    packages: dict[str, str] = field(default_factory=dict)
    #: Where to read about installing it by hand.
    homepage: str = ""
    note: str = ""
    privileged: bool = False      # needs administrator/root to be useful

    def archive_entry(self, system: str | None = None) -> str:
        """The command inside a whole-archive install here, or ""."""
        return self.github_archive_tree.get(system or _host_system(), "")

    def download_available(self, system: str | None = None) -> bool:
        template = self.asset_template(system)
        return bool(self.github and template)

    def asset_template(self, system: str | None = None) -> str:
        system = system or _host_system()
        if system == "windows":
            return self.github_asset_windows or self.github_asset
        if system == "android":
            return self.github_asset_android or self.github_asset
        return self.github_asset


#: The catalogue. Kept flat and boring on purpose: it is data, and the panel,
#: the skills and the docs all read the same table.
CATALOGUE: tuple[ToolSpec, ...] = (
    # -- disassemblers and decompilers --------------------------------------
    ToolSpec(
        id="ghidra", label="Ghidra", category="re",
        binaries=("ghidra", "ghidraRun", "analyzeHeadless"),
        homepage="https://ghidra-sre.org/",
        note="Free NSA suite; the headless analyser is what an agent can drive.",
        packages={"apt": "ghidra", "brew": "ghidra", "choco": "ghidra", "winget": "NSA.Ghidra"},
    ),
    ToolSpec(
        id="ida", label="IDA Pro", category="re",
        binaries=("ida", "ida64", "idat", "idat64"),
        homepage="https://hex-rays.com/ida-pro/",
        note="Commercial. The MCP bridge needs IDA 9.4+ and idalib.",
    ),
    ToolSpec(
        id="radare2", label="radare2", category="re",
        binaries=("r2", "radare2", "rizin"),
        github="radareorg/radare2",
        # radare2 ships a zip of a directory, not a bare binary. There is no
        # Linux or macOS build among the release assets (only .deb and .pkg),
        # and the template used to fall back to the Windows zip there: the
        # button installed `radare2.exe` on Linux.
        github_asset_windows="radare2-{version}-w64.zip",
        github_asset_android="radare2-{version}-android-aarch64.tar.gz",
        github_archive_member="radare2.exe",
        github_archive_tree={"windows": "bin/radare2.exe"},
        homepage="https://rada.re/",
        packages={"apt": "radare2", "brew": "radare2", "pkg": "radare2"},
        note="Terminal-first; r2mcp and r2pipe script it from an agent.",
    ),
    ToolSpec(
        id="binaryninja", label="Binary Ninja", category="re",
        binaries=("binaryninja", "binaryninja-python"),
        homepage="https://binary.ninja/",
        note="Commercial; 6.0 ships an MCP server of its own.",
    ),
    ToolSpec(
        id="objdump", label="GNU binutils", category="re",
        binaries=("objdump", "readelf", "nm"),
        packages={"apt": "binutils", "brew": "binutils"},
        note="The fallback that is always there on Linux.",
    ),
    ToolSpec(
        id="capstone", label="Capstone", category="re", module="capstone",
        homepage="https://www.capstone-engine.org/",
        packages={"pip": "capstone"},
        note="Disassembly as a library, for scripts.",
    ),
    ToolSpec(
        id="java", label="Java runtime", category="re",
        binaries=("java",),
        homepage="https://adoptium.net/",
        packages={"apt": "default-jre", "brew": "openjdk", "choco": "temurin", "winget": "EclipseAdoptium.Temurin.21.JRE"},
        note="Ghidra and jadx are JVM programs; without java they cannot start.",
    ),
    # -- dynamic analysis ----------------------------------------------------
    ToolSpec(
        id="gdb", label="GDB", category="debug",
        binaries=("gdb", "gdb-multiarch", "lldb"),
        packages={"apt": "gdb", "brew": "gdb", "pacman": "gdb"},
        note="Linux debugger; scriptable with Python.",
    ),
    ToolSpec(
        id="x64dbg", label="x64dbg", category="debug",
        binaries=("x64dbg", "x32dbg"),
        github="x64dbg/x64dbg",
        homepage="https://x64dbg.com/",
        note="Windows user-mode debugger; most MCP bridges are plugins for it.",
    ),
    ToolSpec(
        id="frida", label="Frida", category="debug", module="frida",
        homepage="https://frida.re/",
        packages={"pip": "frida-tools"},
        note="Hooks a live process, including on mobile.",
    ),
    ToolSpec(
        id="lief", label="LIEF", category="re", module="lief",
        homepage="https://lief.re/",
        packages={"pip": "lief"},
        note="Reads and rewrites ELF/PE/Mach-O; pairs well with capstone.",
    ),
    # -- mobile --------------------------------------------------------------
    ToolSpec(
        id="jadx", label="jadx", category="mobile",
        binaries=("jadx",),
        github="skylot/jadx",
        github_asset="jadx-{version}.zip",
        github_asset_windows="jadx-{version}.zip",
        github_asset_android="jadx-{version}.zip",
        github_archive_tree={"linux": "bin/jadx", "macos": "bin/jadx",
                             "android": "bin/jadx", "windows": "bin/jadx.bat"},
        homepage="https://github.com/skylot/jadx",
        packages={"brew": "jadx", "choco": "jadx"},
        note="APK to Java; jadx-ai-mcp exposes it over MCP.",
    ),
    ToolSpec(
        id="apktool", label="apktool", category="mobile",
        binaries=("apktool",),
        homepage="https://apktool.org/",
        packages={"brew": "apktool", "choco": "apktool"},
        note="Unpacks resources and smali.",
    ),
    # The Android platform tools are one download holding three programs, and
    # they are three different jobs: `adb` drives a running phone, `fastboot`
    # writes to one that is not booted, and `sideload` is the recovery mode in
    # between. They get separate ids so a skill can require exactly the one it
    # needs instead of "the platform tools, somehow".
    ToolSpec(
        id="adb", label="adb (Android Debug Bridge)", category="mobile",
        binaries=("adb",),
        homepage="https://developer.android.com/tools/releases/platform-tools",
        github="lzhiyong/android-sdk-tools",
        # The project publishes static Android builds named by architecture
        # (`android-sdk-tools-static-aarch64.zip`). The old Linux template
        # matched no asset at all, so the download always failed.
        github_asset_android="android-sdk-tools-static-{machine}.zip",
        github_archive_member="adb",
        packages={"apt": "adb", "dnf": "android-tools", "brew": "android-platform-tools",
                  "choco": "adb", "scoop": "adb"},
        note="Talks to a running device or emulator: install, logcat, shell, screenshots.",
    ),
    ToolSpec(
        id="fastboot", label="fastboot", category="mobile",
        binaries=("fastboot",),
        homepage="https://developer.android.com/tools/releases/platform-tools",
        packages={"apt": "fastboot", "dnf": "android-tools", "brew": "android-platform-tools",
                  "choco": "adb", "scoop": "adb"},
        note="Flashes partitions on a device in the bootloader; pairs with `adb reboot bootloader`.",
    ),
    # -- forensics -----------------------------------------------------------
    ToolSpec(
        id="volatility3", label="Volatility 3", category="forensics", module="volatility3",
        binaries=("vol", "volatility3"),
        homepage="https://github.com/volatilityfoundation/volatility3",
        packages={"pip": "volatility3"},
        note="Memory images: processes, connections, injected code.",
    ),
    ToolSpec(
        id="sleuthkit", label="The Sleuth Kit", category="forensics",
        binaries=("fls", "icat", "mmls", "tsk_recover"),
        github="sleuthkit/sleuthkit",
        # Source archives only; the Windows zip needs a C runtime beside it, so
        # this one is left to the package managers.
        homepage="https://www.sleuthkit.org/",
        packages={"apt": "sleuthkit", "brew": "sleuthkit"},
        note="Disk images and filesystems; read-only by design.",
    ),
    ToolSpec(
        id="yara", label="YARA", category="forensics",
        binaries=("yara", "yara64"),
        module="yara",
        github="VirusTotal/yara",
        # YARA publishes Windows binaries only; elsewhere it is a source build
        # or a distro package, and pretending otherwise would give the panel a
        # button that cannot work on Linux.
        github_asset_windows="yara-{version}-2443-win64.zip",
        github_archive_member="yara64.exe",
        homepage="https://virustotal.github.io/yara/",
        packages={"apt": "yara", "brew": "yara", "pip": "yara-python", "choco": "yara"},
        note="Pattern rules; the standard way to say what malware looks like.",
    ),
    ToolSpec(
        id="plaso", label="Plaso", category="forensics", module="plaso",
        homepage="https://github.com/log2timeline/plaso",
        packages={"pip": "plaso"},
        note="Builds a super-timeline out of a disk image.",
    ),
    ToolSpec(
        id="exiftool", label="ExifTool", category="forensics",
        binaries=("exiftool",),
        homepage="https://exiftool.org/",
        packages={"apt": "libimage-exiftool-perl", "brew": "exiftool", "choco": "exiftool"},
        note="Metadata on almost any file; cheap and always useful.",
    ),
    ToolSpec(
        id="binwalk", label="binwalk", category="forensics",
        binaries=("binwalk",),
        homepage="https://github.com/ReFirmLabs/binwalk",
        packages={"apt": "binwalk", "brew": "binwalk", "pip": "binwalk"},
        note="Finds embedded files and firmware headers.",
    ),
    ToolSpec(
        id="strings", label="GNU strings", category="forensics",
        binaries=("strings",),
        packages={"apt": "binutils", "brew": "binutils"},
        note="The oldest first step in any triage.",
    ),
    # -- protocol and network ------------------------------------------------
    ToolSpec(
        id="tshark", label="tshark", category="net",
        binaries=("tshark",),
        homepage="https://www.wireshark.org/",
        packages={"apt": "tshark", "brew": "wireshark", "choco": "wireshark"},
        note="Reads PCAPs and fields from scripts.",
    ),
    ToolSpec(
        id="scapy", label="Scapy", category="net", module="scapy",
        homepage="https://scapy.net/",
        packages={"pip": "scapy"},
        note="Craft and dissect packets in Python.",
    ),
    ToolSpec(
        id="nmap", label="nmap", category="net",
        binaries=("nmap",),
        homepage="https://nmap.org/",
        packages={"apt": "nmap", "brew": "nmap", "choco": "nmap"},
        privileged=True,
        note="Scan targets you own; SYN scans need root.",
    ),
)

BY_ID = {spec.id: spec for spec in CATALOGUE}

#: Host conventions for the GitHub asset templates. Kept next to the catalogue
#: so a mismatch is visible in one place.
_SYSTEM_NAMES = {"linux": "linux", "windows": "windows", "darwin": "macos"}
_MACHINE_NAMES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64",
                  "arm64": "aarch64", "armv7l": "armv7l", "i386": "i686", "i686": "i686"}


def _host_system() -> str:
    from .. import platform_support as host
    return _SYSTEM_NAMES.get(host.system_name(), host.system_name())


def _host_machine() -> str:
    import platform
    raw = (platform.machine() or "").lower()
    return _MACHINE_NAMES.get(raw, raw)


def find_binary(spec: ToolSpec) -> str | None:
    """First match on ``PATH``, or the copy the installer put in the data dir."""
    local = paths.data_dir() / "tools"
    # The installer names the file after the archive member and adds `.exe` on
    # Windows (`installer.binary_name`). Looking only for the bare command name
    # meant a tool installed by the panel on Windows — and radare2 or yara,
    # whose member is not one of their command names — still showed "missing".
    entry = spec.archive_entry()
    if entry and (local / spec.id / entry).is_file():
        return str(local / spec.id / entry)
    names = list(spec.binaries)
    if spec.github_archive_member:
        names.append(spec.github_archive_member)
    if os.name == "nt":
        names += [name + ".exe" for name in names if not name.lower().endswith(".exe")]
    for name in names:
        candidate = local / name
        if candidate.is_file():
            return str(candidate)
    for name in spec.binaries:
        found = shutil.which(name)
        if found:
            return found
    return None


def module_available(module: str) -> bool:
    """True when ``module`` can be imported, without importing it."""
    if module in sys.modules:
        return True
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, AttributeError):
        # A missing parent package raises more than ModuleNotFoundError, and a
        # broken install can raise anything at all. "Cannot tell" means "no".
        return False


def supports(spec: ToolSpec) -> bool:
    """Whether the skill-level question "is this tool usable" is a yes."""
    if spec.module and module_available(spec.module):
        return True
    return find_binary(spec) is not None


def detect(spec: ToolSpec) -> dict:
    """One row of the registry, in the shape the panel and the API share."""
    found = find_binary(spec)
    by_module = bool(spec.module) and module_available(spec.module)
    return {
        "id": spec.id,
        "label": spec.label,
        "category": spec.category,
        "available": found is not None or by_module,
        "via": "binary" if found else ("module" if by_module else None),
        "path": found,
        "module": spec.module,
        "downloadable": spec.download_available(),
        "github": spec.github,
        "packages": dict(spec.packages),
        "homepage": spec.homepage,
        "note": spec.note,
        "privileged": spec.privileged,
    }


def status(ids: list[str] | None = None) -> list[dict]:
    """Registry rows, optionally only for the ids a caller cares about."""
    chosen = CATALOGUE if ids is None else [BY_ID[i] for i in ids if i in BY_ID]
    return [detect(spec) for spec in chosen]


def missing(ids: list[str]) -> list[str]:
    """The ids from ``ids`` that cannot be used here, in catalogue order."""
    wanted = set(ids)
    return [row["id"] for row in status() if row["id"] in wanted and not row["available"]]


def github_asset_for(spec: ToolSpec, version: str | None = None,
                     system: str | None = None) -> str | None:
    """Fill the asset template for this host, or ``None`` if there is none.

    ``version`` is the release tag without a leading ``v``; ``None`` leaves the
    placeholder in place so a caller can see whether the template needs one.
    """
    template = spec.asset_template(system)
    if not template:
        return None
    return template.format(system=_host_system(), machine=_host_machine(),
                           version=version or "{version}")


def match_asset(assets: list[dict], wanted: str) -> dict | None:
    """Pick the asset named ``wanted``; if it is not there, the closest sibling.

    Templates are written against a release convention that projects change
    without warning — a `v` prefix appears, a build number moves. A strict name
    match would turn every such change into a broken button, so the fallback
    ignores the version and accepts a sibling whose project name, platform
    words and extension all agree (`_name_shape`).
    """
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == wanted:
            return asset
    if "{" in wanted:
        return None                       # the version was never resolved
    # Everything but the version must agree: the project name before it, and
    # the platform words and the full extension after it. Comparing only the
    # last extension let `radare2-5.9.9-macos-x86_64.tar.gz` stand in for the
    # wanted `radare2-5.9.8-android-aarch64.tar.gz` — another platform's
    # binary, installed and reported as a success.
    shape = _name_shape(wanted)
    if not shape[0]:
        return None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        if name and _name_shape(name) == shape:
            return asset
    return None


_EXTENSION_RE = re.compile(r"(\.tar\.[a-z0-9]+|\.[a-z0-9]+)$")
_VERSION_PART_RE = re.compile(r"v?\d")


def _name_shape(name: str) -> tuple[str, tuple[str, ...], str]:
    """``(project, platform words, extension)`` of an asset name, lower-case.

    `jadx-1.5.8.zip` → ``("jadx", (), ".zip")``;
    `radare2-5.9.8-android-aarch64.tar.gz` →
    ``("radare2", ("android", "aarch64"), ".tar.gz")``. Version-looking parts
    (a digit, or `v` and a digit) are left out wherever they are, so a moved
    build number does not break the match.
    """
    lowered = name.lower()
    match = _EXTENSION_RE.search(lowered)
    extension = match.group(1) if match else ""
    stem = lowered[: len(lowered) - len(extension)]
    parts = stem.split("-")
    project: list[str] = []
    words: list[str] = []
    seen_version = False
    for part in parts:
        if _VERSION_PART_RE.match(part):
            seen_version = True
        elif seen_version:
            words.append(part)
        else:
            project.append(part)
    return "-".join(project), tuple(words), extension


def search(query: str) -> list[dict]:
    """Case-insensitive match over id, label, note and category."""
    needle = (query or "").strip().lower()
    if not needle:
        return status()
    rows = []
    for spec in CATALOGUE:
        haystack = " ".join((spec.id, spec.label, spec.note, spec.category,
                             " ".join(spec.binaries))).lower()
        if needle in haystack:
            rows.append(detect(spec))
    return rows


def summary() -> dict:
    """Counts for the panel badge: how much of the toolbox is present."""
    rows = status()
    by_category: dict[str, dict[str, int]] = {}
    for row in rows:
        bucket = by_category.setdefault(row["category"], {"total": 0, "available": 0})
        bucket["total"] += 1
        if row["available"]:
            bucket["available"] += 1
    return {
        "total": len(rows),
        "available": sum(1 for row in rows if row["available"]),
        "downloadable": sum(1 for row in rows if row["downloadable"]),
        "by_category": by_category,
    }


def local_dir() -> Path:
    """Where the installer may drop a tool binary."""
    return paths.data_dir() / "tools"
