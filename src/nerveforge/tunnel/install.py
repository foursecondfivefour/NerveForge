"""Fetch the cloudflared binary on demand, without touching PATH.

The tunnel used to need a system-wide install: the provider called
``shutil.which`` and gave up if the binary was not already there. That is a bad
trade for a program whose whole point is a one-command start — the user has to
find the release page, pick the right asset, unpack it, and put it somewhere the
service can see.

This module keeps one copy under the user's data directory instead. It is
per-user, so no root, no PATH edit and no upgrade of somebody else's package,
and it is verified against the SHA-256 that GitHub publishes for the asset, so
the download is not trusted merely because it came over HTTPS.

What it deliberately does not do:

* it never runs on its own — a 40-55 MB download happens only when a person
  asks for it;
* it never installs into ``PATH`` or a system directory;
* it refuses an archive whose digest does not match, and leaves nothing behind
  when it does.

Network access is confined to ``download_to``, so every decision above can be
tested without a socket.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import stat
import tarfile
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .. import paths

#: The release feed, newest tag first. `latest` is a redirect to the newest
#: non-prerelease; the JSON form names the same release and adds the digests.
API_LATEST = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"
#: Used only when the API is rate-limited or blocked; the redirect still names
#: the tag, but without a digest there is nothing to verify against, so the
#: download is refused rather than run unchecked.
RELEASES_PAGE = "https://github.com/cloudflare/cloudflared/releases/latest"

#: Where the binary lands when nobody says otherwise.
BINARY_NAME = "cloudflared"
#: Release assets are ~40 MB (Linux) to ~55 MB (Windows). A body far past that
#: is not the asset, whatever the headers claim.
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
USER_AGENT = "NerveForge-cloudflared-installer"
TIMEOUT_SECONDS = 120


class InstallError(RuntimeError):
    """A cloudflared download or install could not be completed."""


@dataclass(frozen=True)
class Release:
    """One downloadable asset and the digest GitHub publishes for it."""

    tag: str
    name: str           # asset file name, e.g. cloudflared-linux-amd64
    url: str
    sha256: str         # lowercase hex, no "sha256:" prefix
    size: int | None = None

    @property
    def is_archive(self) -> tuple[str, ...] | None:
        """The archive suffixes this asset carries, if it is one.

        ``True``/``False`` would have been enough until the tool installer
        needed `.zip` and `.tar.xz`; returning the suffixes keeps the check and
        the extraction choice in one place.
        """
        for suffixes in ((".tar.gz", ".tgz"), (".tar.xz", ".txz"), (".tar.bz2",),
                         (".zip",), (".tar",)):
            if self.name.endswith(suffixes):
                return suffixes
        return None


def bin_dir() -> Path:
    """Where the downloaded binary lives: inside the user's data directory."""
    return paths.data_dir() / "bin"


def installed_path() -> Path:
    """The absolute path a downloaded copy would occupy on this host."""
    suffix = ".exe" if os.name == "nt" else ""
    return bin_dir() / (BINARY_NAME + suffix)


# -- platform selection ------------------------------------------------------
def _machine(raw: str | None = None) -> str:
    """The CPU family, normalised the way the release names use it.

    ``platform.machine`` disagrees across systems for the same hardware
    ("x86_64", "AMD64", "aarch64", "arm64"), so the comparison is done once
    here rather than in the table. An explicit value goes through the same
    normalisation, so a test can pass "x86_64" and mean amd64.
    """
    raw = (raw if raw is not None else platform.machine() or "").lower()
    return {
        "x86_64": "amd64", "amd64": "amd64",
        "aarch64": "arm64", "arm64": "arm64",
        "armv7l": "armhf", "armv6l": "armhf", "armhf": "armhf",
        "i386": "386", "i686": "386", "x86": "386",
    }.get(raw, raw)


def asset_name(system: str | None = None, machine: str | None = None) -> str:
    """The release asset for this host, or raise for one Cloudflare omits.

    The list is deliberately explicit: guessing an asset name that does not
    exist produces a 404 from the CDN, which reads like a network problem.
    """
    system = (system or platform.system()).lower()
    machine = _machine(machine)
    if system == "linux":
        table = {"amd64": "cloudflared-linux-amd64", "arm64": "cloudflared-linux-arm64",
                 "armhf": "cloudflared-linux-armhf", "arm": "cloudflared-linux-arm",
                 "386": "cloudflared-linux-386"}
    elif system == "windows":
        # Only amd64/386 are published; arm64 Windows would run the 386 build
        # under emulation, which is not the same thing and is not chosen here.
        table = {"amd64": "cloudflared-windows-amd64.exe", "386": "cloudflared-windows-386.exe"}
    elif system == "darwin":
        table = {"amd64": "cloudflared-darwin-amd64.tgz", "arm64": "cloudflared-darwin-arm64.tgz"}
    else:
        raise InstallError(f"cloudflared не публикуется для {system or 'неизвестной системы'}")
    name = table.get(machine)
    if not name:
        raise InstallError(
            f"cloudflared не публикуется для {system}/{machine}; "
            f"доступны: {', '.join(sorted(table))}")
    return name


# -- network ---------------------------------------------------------------
def _request(url: str):
    return urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json, application/octet-stream",
    })


def _label(url: str) -> str:
    """What is being downloaded, for messages: the GitHub repository name.

    The downloader serves the tool installer too, and every failure used to say
    "cloudflared" — a jadx checksum error read as a tunnel problem.
    """
    from urllib.parse import urlsplit

    try:
        parts = [part for part in urlsplit(url).path.split("/") if part]
    except ValueError:
        return "файл"
    if len(parts) >= 2 and urlsplit(url).hostname in ("github.com", "api.github.com"):
        return parts[2] if parts[0] == "repos" and len(parts) > 2 else parts[1]
    return "файл"


def _read_body(response, limit: int) -> bytes:
    """Read at most ``limit`` bytes, refusing a body that is clearly not it."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(1024 * 256)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise InstallError(f"ответ больше {limit // (1024 * 1024)} МБ; это не ответ GitHub")
        chunks.append(chunk)
    return b"".join(chunks)


def fetch_json(url: str, timeout: int = 30) -> dict:
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            body = _read_body(response, 4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise InstallError("GitHub API ограничил частоту запросов; повторите позже") from exc
        raise InstallError(f"GitHub API ответил {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise InstallError(f"нет связи с GitHub: {exc}") from exc
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise InstallError("GitHub API вернул не JSON") from exc
    if not isinstance(payload, dict):
        raise InstallError("GitHub API вернул не объект")
    return payload


def _digest(asset: dict) -> str:
    """The per-asset digest, if GitHub published one for this release."""
    raw = asset.get("digest")
    if not isinstance(raw, str) or not raw.strip():
        # Releases before the field existed have only the combined checksum file;
        # the caller decides whether that is good enough.
        raise InstallError("у этого релиза нет SHA-256 у ассета; скачивание без проверки запрещено")
    value = raw.strip().lower()
    if value.startswith("sha256:"):
        value = value[len("sha256:"):]
    if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
        raise InstallError(f"GitHub вернул некорректный SHA-256: {raw}")
    return value


def pick_release(payload: dict, name: str) -> Release:
    """Extract the one asset we want from a ``releases/latest`` answer."""
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise InstallError("в ответе GitHub нет списка файлов релиза")
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("name") != name:
            continue
        url = asset.get("browser_download_url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise InstallError("GitHub не дал адрес для скачивания ассета")
        return Release(
            tag=str(payload.get("tag_name") or "unknown"),
            name=name,
            url=url,
            sha256=_digest(asset),
            size=asset.get("size") if isinstance(asset.get("size"), int) else None,
        )
    raise InstallError(f"в последнем релизе нет файла {name}")


def resolve_release(name: str | None = None, repo: str = "cloudflare/cloudflared") -> Release:
    """Look up the newest release and the asset for this host.

    ``repo`` exists for the tool installer: the same release-json shape, the
    same digest rule and the same refusal when a digest is missing, applied to
    radare2 or jadx instead of cloudflared. One downloader, several callers.
    """
    wanted = name or asset_name()
    api = API_LATEST if repo == "cloudflare/cloudflared" else \
        f"https://api.github.com/repos/{repo}/releases/latest"
    return pick_release(fetch_json(api), wanted)


def download_to(url: str, target: Path, *, sha256: str, expected_size: int | None = None,
                timeout: int = TIMEOUT_SECONDS) -> Path:
    """Stream ``url`` into ``target``, verifying the digest before the rename.

    The bytes are written next to the destination and only moved into place
    after the hash matches, so a truncated or replaced body never becomes a
    working binary. ``target`` is created with mode 0600 and then, once it
    verified, 0700.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    label = _label(url)
    digest = hashlib.sha256()
    written = 0
    tmp_name: str | None = None
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            limit = MAX_DOWNLOAD_BYTES
            fd, tmp_name = tempfile.mkstemp(prefix=f".{label}-", dir=str(target.parent))
            try:
                with os.fdopen(fd, "wb") as handle:
                    while True:
                        chunk = response.read(1024 * 256)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > limit:
                            raise InstallError(
                                f"файл больше {limit // (1024 * 1024)} МБ; это не {label}")
                        digest.update(chunk)
                        handle.write(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                # The handle is closed; unlinking here is what keeps a partial
                # file from being mistaken for the binary.
                raise
        actual = digest.hexdigest()
        if actual != sha256:
            raise InstallError(
                f"{label}: SHA-256 не совпал: ожидался {sha256}, получен {actual}")
        if expected_size is not None and written != expected_size:
            raise InstallError(
                f"размер не совпал: ожидалось {expected_size} байт, получено {written}")
        if tmp_name is None:  # pragma: no cover - the body always opens the temp file
            raise InstallError("файл не был записан")
        os.replace(tmp_name, target)
        tmp_name = None
    except urllib.error.HTTPError as exc:
        raise InstallError(f"скачивание {label}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise InstallError(f"скачивание {label}: {exc}") from exc
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    paths.secure_chmod(target, 0o700)
    return target


def _extract_tar_member(archive: Path, member_name: str, target: Path) -> Path:
    """Unpack one file out of a ``.tgz`` without trusting the archive's paths.

    The member is found by name and written by hand rather than through
    ``extractall``: an archive is external input, and a name with ``..`` in it
    would otherwise pick its own destination.
    """
    try:
        # "r:*", not "r:gz": the tool installer sends `.tar.xz` and `.tar.bz2`
        # here as well, and those failed with "not a gzip file".
        with tarfile.open(archive, "r:*") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                if Path(member.name).name != member_name:
                    continue
                source = tar.extractfile(member)
                if source is None:
                    continue
                with source, open(target, "wb") as handle:
                    shutil.copyfileobj(source, handle)
                    handle.flush()
                    os.fsync(handle.fileno())
                return target
    except (tarfile.TarError, OSError) as exc:
        raise InstallError(f"не удалось распаковать архив {Path(archive).name}: {exc}") from exc
    raise InstallError(f"в архиве нет {member_name}")


def install(target: Path | None = None, release: Release | None = None) -> dict:
    """Download, verify and place the binary; return a small report.

    Idempotent in effect — the file that ends up at ``target`` is the verified
    one either way — but it always re-downloads, because the caller asked for
    the newest release and a cached copy could be older than the release that
    was just resolved.
    """
    target = Path(target) if target else installed_path()
    release = release or resolve_release()
    # Staged next to the target so `_place` is a rename, not a cross-device move.
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nf-cloudflared-", dir=target.parent) as workdir:
        work = Path(workdir)
        if release.is_archive:
            archive = download_to(release.url, work / "asset.tgz", sha256=release.sha256)
            staged = work / (BINARY_NAME + (".exe" if target.suffix == ".exe" else ""))
            _extract_tar_member(archive, staged.name, staged)
            _place(staged, target)
        else:
            download_to(release.url, target, sha256=release.sha256, expected_size=release.size)
    return {"ok": True, "path": str(target), "version": release.tag,
            "sha256": release.sha256, "source": release.name}


def _place(staged: Path, target: Path) -> None:
    """Move a verified file into place, replacing an older copy atomically."""
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staged, target)
    paths.secure_chmod(target, 0o700)


# -- what the rest of the program asks --------------------------------------
def find_binary() -> str | None:
    """The binary to run: a downloaded copy first, then ``PATH``.

    The downloaded copy wins on purpose. If someone asked NerveForge to install
    it, running a different, older copy from ``PATH`` would make the button look
    like it did nothing.
    """
    local = installed_path()
    if local.is_file():
        return str(local)
    return shutil.which(BINARY_NAME) or shutil.which(BINARY_NAME + ".exe")


def status() -> dict:
    """What the panel needs to draw the install control."""
    local = installed_path()
    found = find_binary()
    return {
        "installed_here": local.is_file(),
        "path": found,
        "source": "downloaded" if local.is_file() else ("path" if found else None),
        "expected": str(local),
        "platform": asset_name() if _supported() else None,
    }


def _supported() -> bool:
    try:
        asset_name()
    except InstallError:
        return False
    return True


def is_executable_file(path: Path) -> bool:
    """A cheap sanity check after install: present, regular, executable."""
    try:
        mode = path.stat().st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode) and bool(mode & (stat.S_IXUSR if os.name != "nt" else 0o444))
