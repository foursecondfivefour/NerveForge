"""Fetch a tool binary from GitHub releases, verified, into the data directory.

This is the cloudflared downloader applied to a whole catalogue. The rules did
not change — SHA-256 from the same API response, temp file, verify, rename,
mode 0700 — because those rules are what make an automatic download acceptable
in the first place. What changed is the shape of the answer: some projects ship
a bare binary (radare2), some a `.zip` with a directory inside (jadx), some a
`.tar.gz` whose single member is the binary. All three are handled by choosing
the member by basename and writing it where we decided, never by extracting an
archive's own paths.

A tool that publishes no standalone asset is not downloaded at all. Guessing at
a `.deb` or a package manager is a different kind of decision, and the panel
tells the operator which command to run instead.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .. import paths
from ..tunnel import install as tunnel_install
from . import tools


class ToolInstallError(RuntimeError):
    """The download could not be completed or verified."""


def install_dir() -> Path:
    return tools.local_dir()


def _extract_zip(archive: Path, member_name: str, target: Path) -> Path:
    """One member out of a zip, matched by basename and written to ``target``."""
    try:
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                if info.is_dir() or Path(info.filename).name != member_name:
                    continue
                with bundle.open(info) as source, open(target, "wb") as handle:
                    while True:
                        chunk = source.read(1024 * 256)
                        if not chunk:
                            break
                        handle.write(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
                return target
    except (zipfile.BadZipFile, OSError) as exc:
        raise ToolInstallError(f"cannot unpack {archive.name}: {exc}") from exc
    raise ToolInstallError(f"{archive.name} does not contain {member_name}")


def _extract_tar(archive: Path, member_name: str, target: Path) -> Path:
    """The tarball case; the tunnel installer already does this correctly."""
    try:
        return tunnel_install._extract_tar_member(archive, member_name, target)
    except tunnel_install.InstallError as exc:
        raise ToolInstallError(str(exc)) from exc


#: Limits for a whole-archive install: jadx is ~60 MB unpacked, radare2 ~40 MB.
MAX_TREE_BYTES = 1024 * 1024 * 1024
MAX_TREE_FILES = 20000


def _tree_member_path(name: str) -> PurePosixPath | None:
    """The relative path an archive member may take, or ``None`` to skip it.

    Refused outright: absolute names, drive letters and `..`, which would let
    the archive choose where it writes. That is the reason this is written out
    instead of calling `extractall`.
    """
    clean = name.replace("\\", "/")
    path = PurePosixPath(clean)
    if clean.startswith("/") or (path.parts and ":" in path.parts[0]) or ".." in path.parts:
        raise ToolInstallError(f"archive member escapes the install folder: {name!r}")
    parts = [part for part in path.parts if part not in ("", ".")]
    return PurePosixPath(*parts) if parts else None


def _write_member(source, destination: Path, executable: bool, budget: list[int]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with open(destination, "wb") as handle:
        while True:
            chunk = source.read(1024 * 256)
            if not chunk:
                break
            budget[0] -= len(chunk)
            if budget[0] < 0:
                raise ToolInstallError("the archive unpacks to more than 1 GiB")
            handle.write(chunk)
    paths.secure_chmod(destination, 0o700 if executable else 0o600)


def extract_tree(archive: Path, destination: Path) -> Path:
    """Unpack every regular file of ``archive`` under ``destination``.

    Links, devices and directories-as-entries are skipped: a regular file is
    all a tool needs, and a symlink is the other way an archive escapes.
    """
    budget = [MAX_TREE_BYTES]
    count = 0
    try:
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as bundle:
                for info in bundle.infolist():
                    mode = info.external_attr >> 16
                    if info.is_dir() or stat.S_ISLNK(mode):
                        continue
                    relative = _tree_member_path(info.filename)
                    if relative is None:
                        continue
                    count += 1
                    if count > MAX_TREE_FILES:
                        raise ToolInstallError("the archive has too many files")
                    with bundle.open(info) as source:
                        _write_member(source, destination.joinpath(*relative.parts),
                                      bool(mode & 0o111), budget)
        else:
            with tarfile.open(archive, "r:*") as bundle:
                for member in bundle:
                    if not member.isfile():
                        continue
                    relative = _tree_member_path(member.name)
                    if relative is None:
                        continue
                    count += 1
                    if count > MAX_TREE_FILES:
                        raise ToolInstallError("the archive has too many files")
                    source = bundle.extractfile(member)
                    if source is None:
                        continue
                    with source:
                        _write_member(source, destination.joinpath(*relative.parts),
                                      bool(member.mode & 0o111), budget)
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as exc:
        raise ToolInstallError(f"cannot unpack {archive.name}: {exc}") from exc
    return destination


def _tree_root(unpacked: Path, entry: str) -> Path:
    """The folder in which ``entry`` exists: the top, or its single subfolder.

    jadx zips its files at the top; radare2 wraps them in `radare2-<v>-w64/`.
    """
    if (unpacked / entry).is_file():
        return unpacked
    children = list(unpacked.iterdir())
    if len(children) == 1 and children[0].is_dir() and (children[0] / entry).is_file():
        return children[0]
    raise ToolInstallError(f"the archive does not contain {entry}")


def _install_tree(spec: tools.ToolSpec, release, entry: str) -> dict:
    destination = install_dir() / spec.id
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nf-tool-", dir=destination.parent) as workdir:
        work = Path(workdir)
        archive = work / ("asset" + archive_suffix(release.name))
        try:
            tunnel_install.download_to(release.url, archive, sha256=release.sha256)
        except tunnel_install.InstallError as exc:
            raise ToolInstallError(str(exc)) from exc
        root = _tree_root(extract_tree(archive, work / "tree"), entry)
        paths.secure_chmod(root / entry, 0o700)
        # Swap whole folders: the old version is moved aside first, so a
        # reader never sees a mixture, and it is removed with the work dir.
        if destination.exists():
            os.replace(destination, work / "previous")
        os.replace(root, destination)
    command = destination / entry
    return {"ok": True, "id": spec.id, "path": str(command), "version": release.tag,
            "sha256": release.sha256, "asset": release.name}


# The same list as `tunnel.install.Release.is_archive`; a bare `.tar` was
# missing here, so it was saved as `asset.bin` and copied out as the binary.
ARCHIVE_SUFFIXES = ((".tar.gz", ".tgz"), (".tar.xz", ".txz"), (".tar.bz2",), (".zip",),
                    (".tar",))


def archive_suffix(name: str) -> str:
    """The full extension of an asset, including the compound ones."""
    for suffixes in ARCHIVE_SUFFIXES:
        for suffix in suffixes:
            if name.endswith(suffix):
                return suffix
    return ""


def extract(archive: Path, member_name: str, target: Path) -> Path:
    """Dispatch on the archive type, or copy a lone binary into place."""
    suffixes = next((s for s in ARCHIVE_SUFFIXES if archive.name.endswith(s)), None)
    if suffixes is None:
        # Some assets are the binary itself but were saved under a generic name
        # by the downloader; treat it as bytes to copy.
        target.write_bytes(archive.read_bytes())
        return target
    if suffixes == (".zip",):
        return _extract_zip(archive, member_name, target)
    return _extract_tar(archive, member_name, target)


def binary_name(spec: tools.ToolSpec) -> str:
    """The executable we expect inside an archive, per host conventions.

    `github_archive_member` wins when the project names it differently from the
    command (radare2 ships `radare2.exe`, the command is `r2`).
    """
    if spec.github_archive_member:
        return spec.github_archive_member
    name = spec.binaries[0] if spec.binaries else spec.id
    return name + (".exe" if os.name == "nt" else "")


def plan(spec: tools.ToolSpec) -> dict:
    """What a download would do, without doing it.

    The panel shows this before the button is meaningful: which asset, from
    which repo, and whether GitHub publishes a digest for it at all.
    """
    if pip_available(spec):
        return {"id": spec.id, "downloadable": True, "via": "pip",
                "package": spec.packages["pip"], "target": str(install_dir()),
                "reason": "a Python package; installed with pip into the user site",
                "homepage": spec.homepage or "https://pypi.org/project/"
                                              + spec.packages["pip"] + "/"}
    if not spec.download_available():
        return {"id": spec.id, "downloadable": False,
                "reason": "no standalone release asset; install it with a package manager",
                "packages": dict(spec.packages), "homepage": spec.homepage}
    entry = spec.archive_entry()
    if entry:
        return {"id": spec.id, "downloadable": True, "repo": spec.github,
                "asset": tools.github_asset_for(spec), "binary": entry,
                "target": str(install_dir() / spec.id / entry), "homepage": spec.homepage}
    return {
        "id": spec.id,
        "downloadable": True,
        "repo": spec.github,
        "asset": tools.github_asset_for(spec),
        "binary": binary_name(spec),
        "target": str(install_dir() / binary_name(spec)),
        "homepage": spec.homepage,
    }


def pip_available(spec: tools.ToolSpec) -> bool:
    """True when the tool is a Python package this bridge could install."""
    return bool(spec.module) and "pip" in spec.packages and not spec.download_available()


def install_pip(spec: tools.ToolSpec, *, target: Path | None = None) -> dict:
    """`pip install --user` a Python tool, then say where it landed.

    Only for a tool whose whole identity is a Python package (`volatility3`,
    `pymobiledevice3`): a binary tool would come back as something the bridge
    cannot run. The install goes into the bridge's own user site, so it is
    undone with `pip uninstall` and does not touch the system interpreter.
    """
    if not pip_available(spec):
        raise ToolInstallError(f"{spec.id} is not a pip package")
    target = Path(target or install_dir())
    target.mkdir(parents=True, exist_ok=True)
    # `--user` is refused inside a virtualenv ("User site-packages are not
    # visible"), which is exactly how the Ansible role runs the bridge; there
    # the environment itself is the bridge's own.
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    command = [sys.executable, "-m", "pip", "install", "--upgrade",
               *(() if in_venv else ("--user",)), str(spec.packages["pip"])]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=900,
                              check=False)      # noqa: S603 — argv, not a shell
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolInstallError(f"pip failed for {spec.id}: {exc}") from exc
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
        raise ToolInstallError(f"pip refused {spec.id}: " + " / ".join(tail))
    location = _site_dir(in_venv)
    _make_importable(location)
    return {"ok": True, "id": spec.id, "via": "pip", "package": spec.packages["pip"],
            "path": location, "output": (done.stdout or "").strip().splitlines()[-1:]}


def _site_dir(in_venv: bool) -> str:
    """Where pip put the package. The report used to name the tools folder."""
    import site
    import sysconfig

    if in_venv:
        return sysconfig.get_paths()["purelib"]
    return site.getusersitepackages()


def _make_importable(location: str) -> None:
    """Let this process see a package installed a moment ago.

    A user site that did not exist when the interpreter started is not on
    `sys.path`, so the tool stayed "missing" in the panel until a restart.
    """
    import importlib
    import site

    if location and Path(location).is_dir() and location not in sys.path:
        site.addsitedir(location)
    importlib.invalidate_caches()


def install(spec: tools.ToolSpec, *, repo_release=None) -> dict:
    """Download, verify and place one tool; returns a small report."""
    if pip_available(spec):
        # A Python tool has no release asset to verify; the package index is
        # the distribution channel, so the install is the package manager.
        return install_pip(spec, target=install_dir())
    if not spec.download_available():
        raise ToolInstallError(
            f"{spec.id} publishes no standalone binary; use a package manager "
            f"({', '.join(sorted(spec.packages)) or 'none known'}) or {spec.homepage}")
    target = install_dir() / binary_name(spec)
    try:
        release = repo_release or _resolve(spec)
    except tunnel_install.InstallError as exc:
        raise ToolInstallError(str(exc)) from exc
    if not release.name:
        raise ToolInstallError(f"no release asset for {spec.id} on this host")
    if spec.archive_entry() and release.is_archive:
        return _install_tree(spec, release, spec.archive_entry())
    # Stage next to the target: `os.replace` cannot cross filesystems, and with
    # /tmp on tmpfs (Fedora, Arch, Debian 13) every archive install ended in
    # an uncaught "Invalid cross-device link" after a verified download.
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nf-tool-", dir=target.parent) as workdir:
        work = Path(workdir)
        if release.is_archive:
            # The compound suffix matters: `jadx-1.0.tar.gz` saved as `asset.gz`
            # would be copied out as if it were the binary rather than unpacked.
            archive = work / ("asset" + archive_suffix(release.name)
                              if archive_suffix(release.name) else "asset.bin")
            try:
                tunnel_install.download_to(release.url, archive, sha256=release.sha256)
            except tunnel_install.InstallError as exc:
                raise ToolInstallError(str(exc)) from exc
            staged = work / binary_name(spec)
            try:
                extract(archive, binary_name(spec), staged)
            except ToolInstallError:
                # A zip of one binary that is named differently is common;
                # fall back to the spec's own id before giving up.
                extract(archive, spec.id, staged)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, target)
        else:
            try:
                tunnel_install.download_to(release.url, target, sha256=release.sha256,
                                           expected_size=release.size)
            except tunnel_install.InstallError as exc:
                raise ToolInstallError(str(exc)) from exc
    paths.secure_chmod(target, 0o700)
    return {"ok": True, "id": spec.id, "path": str(target), "version": release.tag,
            "sha256": release.sha256, "asset": release.name}


def _resolve(spec: tools.ToolSpec) -> tunnel_install.Release:
    """Find this host's asset in the newest release, by template then by shape."""
    template = tools.github_asset_for(spec)
    if not template:
        raise ToolInstallError(f"{spec.id} has no release asset for this platform")
    api = f"https://api.github.com/repos/{spec.github}/releases/latest"
    payload = tunnel_install.fetch_json(api)
    tag = str(payload.get("tag_name") or "")
    version = tag[1:] if tag[:1] in ("v", "V") else tag
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise tunnel_install.InstallError(f"{spec.github} has no release assets")
    wanted = tools.github_asset_for(spec, version)
    asset = tools.match_asset(assets, wanted or "")
    if asset is None:
        raise tunnel_install.InstallError(
            f"{spec.github} {tag} has no asset like {wanted}")
    return tunnel_install.pick_release({"tag_name": tag, "assets": [asset]},
                                       str(asset.get("name")))


def status() -> list[dict]:
    """The registry rows, each with its install plan attached."""
    rows = tools.status()
    by_id = {spec.id: spec for spec in tools.CATALOGUE}
    for row in rows:
        row["install_plan"] = plan(by_id[row["id"]])
    return rows
