import hashlib
import io
import os
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.tunnel import install  # noqa: E402

PAYLOAD = b"#!/bin/sh\necho cloudflared\n"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
SIZE = len(PAYLOAD)


def asset(name="cloudflared-linux-amd64", digest=f"sha256:{DIGEST}", size=SIZE):
    entry = {"name": name, "browser_download_url": f"https://example.test/{name}"}
    if digest is not None:
        entry["digest"] = digest
    if size is not None:
        entry["size"] = size
    return entry


def posix_modes(case):
    """Skip on Windows, where chmod only toggles the read-only bit."""
    if os.name == "nt":  # pragma: no cover - the CI runner that needs this
        case.skipTest("Windows has no POSIX mode bits")


def release_payload(*assets, tag="2026.11.2"):
    return {"tag_name": tag, "assets": list(assets) or [asset()]}


class FakeResponse(io.BytesIO):
    """Just enough of ``urlopen``'s return value: a context manager with read."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def serve(body=PAYLOAD):
    return mock.patch.object(install.urllib.request, "urlopen",
                             return_value=FakeResponse(body))


class AssetNameTests(unittest.TestCase):
    def test_linux_and_windows_names(self):
        self.assertEqual(install.asset_name("linux", "x86_64"), "cloudflared-linux-amd64")
        self.assertEqual(install.asset_name("linux", "AMD64"), "cloudflared-linux-amd64")
        self.assertEqual(install.asset_name("linux", "aarch64"), "cloudflared-linux-arm64")
        self.assertEqual(install.asset_name("linux", "armv7l"), "cloudflared-linux-armhf")
        self.assertEqual(install.asset_name("windows", "amd64"), "cloudflared-windows-amd64.exe")
        self.assertEqual(install.asset_name("windows", "i386"), "cloudflared-windows-386.exe")

    def test_darwin_is_a_tarball(self):
        self.assertEqual(install.asset_name("darwin", "arm64"), "cloudflared-darwin-arm64.tgz")

    def test_unknown_pairs_are_refused_by_name(self):
        with self.assertRaises(install.InstallError) as caught:
            install.asset_name("freebsd", "amd64")
        self.assertIn("freebsd", str(caught.exception))
        with self.assertRaises(install.InstallError):
            install.asset_name("windows", "arm64")

    def test_machine_falls_back_to_the_running_host(self):
        with mock.patch.object(install.platform, "system", return_value="Linux"), \
                mock.patch.object(install.platform, "machine", return_value="x86_64"):
            self.assertEqual(install.asset_name(), "cloudflared-linux-amd64")


class PickReleaseTests(unittest.TestCase):
    def test_reads_tag_url_digest_and_size(self):
        picked = install.pick_release(release_payload(), "cloudflared-linux-amd64")
        self.assertEqual(picked.tag, "2026.11.2")
        self.assertEqual(picked.url, "https://example.test/cloudflared-linux-amd64")
        self.assertEqual(picked.sha256, DIGEST)
        self.assertEqual(picked.size, len(PAYLOAD))
        self.assertIsNone(picked.is_archive)

    def test_tarball_assets_are_archives(self):
        picked = install.pick_release(
            release_payload(asset("cloudflared-darwin-arm64.tgz", size=None)),
            "cloudflared-darwin-arm64.tgz")
        self.assertEqual(picked.is_archive, (".tar.gz", ".tgz"))
        self.assertIsNone(picked.size)

    def test_an_asset_without_a_digest_is_refused(self):
        # Anything else would mean installing a 40 MB binary on the say-so of
        # the network alone.
        with self.assertRaises(install.InstallError) as caught:
            install.pick_release(release_payload(asset(digest=None)),
                                 "cloudflared-linux-amd64")
        self.assertIn("SHA-256", str(caught.exception))

    def test_a_bad_digest_string_is_refused(self):
        for bad in ("md5:abc", "sha256:", "sha256:not-hex", "sha256:" + "0" * 63):
            with self.subTest(digest=bad):
                with self.assertRaises(install.InstallError):
                    install.pick_release(release_payload(asset(digest=bad)),
                                         "cloudflared-linux-amd64")

    def test_missing_asset_list(self):
        with self.assertRaises(install.InstallError):
            install.pick_release({}, "cloudflared-linux-amd64")
        with self.assertRaises(install.InstallError):
            install.pick_release({"assets": "nope"}, "cloudflared-linux-amd64")

    def test_the_wanted_asset_must_be_present(self):
        with self.assertRaises(install.InstallError) as caught:
            install.pick_release(release_payload(), "cloudflared-linux-arm64")
        self.assertIn("cloudflared-linux-arm64", str(caught.exception))

    def test_insecure_or_missing_download_url(self):
        bad = asset()
        bad["browser_download_url"] = "http://example.test/cloudflared-linux-amd64"
        with self.assertRaises(install.InstallError):
            install.pick_release(release_payload(bad), "cloudflared-linux-amd64")
        del bad["browser_download_url"]
        with self.assertRaises(install.InstallError):
            install.pick_release(release_payload(bad), "cloudflared-linux-amd64")

    def test_non_dict_entries_are_skipped(self):
        payload = release_payload(asset())
        payload["assets"].insert(0, "junk")
        self.assertEqual(install.pick_release(payload, "cloudflared-linux-amd64").sha256, DIGEST)


class FetchTests(unittest.TestCase):
    def test_fetch_json_parses_the_body(self):
        with serve(b'{"tag_name": "1.0"}'):
            self.assertEqual(install.fetch_json("https://example.test"), {"tag_name": "1.0"})

    def test_fetch_json_reports_network_failures(self):
        with mock.patch.object(install.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("no dns")):
            with self.assertRaises(install.InstallError):
                install.fetch_json("https://example.test")
        with mock.patch.object(install.urllib.request, "urlopen",
                               side_effect=TimeoutError("slow")):
            with self.assertRaises(install.InstallError):
                install.fetch_json("https://example.test")

    def test_fetch_json_explains_a_rate_limit(self):
        # 403 is the one HTTP error with an action attached: waiting helps,
        # so the message says so instead of repeating the status code.
        with mock.patch.object(install.urllib.request, "urlopen",
                               side_effect=urllib.error.HTTPError(
                                   "https://example.test", 403, "rate limited", {}, None)):
            with self.assertRaises(install.InstallError) as caught:
                install.fetch_json("https://example.test")
        self.assertIn("частоту", str(caught.exception))

    def test_fetch_json_reports_a_plain_http_error(self):
        with mock.patch.object(install.urllib.request, "urlopen",
                               side_effect=urllib.error.HTTPError(
                                   "https://example.test", 502, "bad gateway", {}, None)):
            with self.assertRaises(install.InstallError) as caught:
                install.fetch_json("https://example.test")
        self.assertIn("502", str(caught.exception))

    def test_fetch_json_refuses_broken_json_and_oversized_bodies(self):
        with serve(b"not json"):
            with self.assertRaises(install.InstallError):
                install.fetch_json("https://example.test")
        with serve(b"[]"):
            with self.assertRaises(install.InstallError):
                install.fetch_json("https://example.test")
        with serve(b"{" + b" " * (4 * 1024 * 1024)):
            with self.assertRaises(install.InstallError) as caught:
                install.fetch_json("https://example.test")
        self.assertIn("МБ", str(caught.exception))

    def test_resolve_release_asks_for_the_newest(self):
        # The wanted name is whatever this host needs, so the fixture carries
        # the asset for the host instead of assuming Linux.
        wanted = install.asset_name()
        with mock.patch.object(install, "fetch_json",
                               return_value=release_payload(asset(wanted))) as fetch:
            picked = install.resolve_release()
        fetch.assert_called_once_with(install.API_LATEST)
        self.assertEqual(picked.name, wanted)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.target = Path(self.dir.name) / "cloudflared"

    def leftovers(self):
        return sorted(p.name for p in Path(self.dir.name).iterdir())

    def test_a_verified_body_lands_with_mode_0700(self):
        with serve():
            install.download_to("https://example.test", self.target, sha256=DIGEST,
                                expected_size=len(PAYLOAD))
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        self.assertEqual(self.leftovers(), [self.target.name])
        posix_modes(self)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)

    def test_a_hash_mismatch_leaves_nothing_behind(self):
        with serve():
            with self.assertRaises(install.InstallError) as caught:
                install.download_to("https://example.test", self.target, sha256="0" * 64)
        self.assertIn("SHA-256", str(caught.exception))
        self.assertEqual(self.leftovers(), [])

    def test_a_size_mismatch_leaves_nothing_behind(self):
        with serve():
            with self.assertRaises(install.InstallError) as caught:
                install.download_to("https://example.test", self.target, sha256=DIGEST,
                                    expected_size=len(PAYLOAD) + 1)
        self.assertIn("размер", str(caught.exception))
        self.assertEqual(self.leftovers(), [])

    def test_a_truncated_body_never_becomes_the_binary(self):
        class Cut(FakeResponse):
            def read(self, size=-1):
                self.truncated = True
                raise OSError("connection reset")

        with mock.patch.object(install.urllib.request, "urlopen", return_value=Cut(PAYLOAD)):
            with self.assertRaises(install.InstallError):
                install.download_to("https://example.test", self.target, sha256=DIGEST)
        self.assertEqual(self.leftovers(), [])

    def test_http_404_and_url_errors_are_reported(self):
        with mock.patch.object(install.urllib.request, "urlopen",
                               side_effect=urllib.error.HTTPError(
                                   "https://example.test", 404, "Not Found", {}, None)):
            with self.assertRaises(install.InstallError) as caught:
                install.download_to("https://example.test", self.target, sha256=DIGEST)
        self.assertIn("404", str(caught.exception))
        with mock.patch.object(install.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("tls closed")):
            with self.assertRaises(install.InstallError):
                install.download_to("https://example.test", self.target, sha256=DIGEST)
        self.assertEqual(self.leftovers(), [])

    def test_an_oversized_body_is_cut_off(self):
        with mock.patch.object(install, "MAX_DOWNLOAD_BYTES", 8), serve(PAYLOAD):
            with self.assertRaises(install.InstallError) as caught:
                install.download_to("https://example.test", self.target, sha256=DIGEST)
        self.assertIn("больше", str(caught.exception))
        self.assertEqual(self.leftovers(), [])

    def test_a_failed_unlink_is_swallowed(self):
        # The cleanup is best effort: losing the temp file is bad, but masking
        # the real download error with an unlink error is worse.
        with mock.patch.object(install.os, "unlink", side_effect=OSError("busy")), serve():
            with self.assertRaises(install.InstallError):
                install.download_to("https://example.test", self.target, sha256="0" * 64)

    def test_existing_target_survives_a_failed_download(self):
        self.target.write_bytes(b"old binary")
        with serve():
            with self.assertRaises(install.InstallError):
                install.download_to("https://example.test", self.target, sha256="0" * 64)
        self.assertEqual(self.target.read_bytes(), b"old binary")


def make_tar(path, member_name="cloudflared", body=PAYLOAD):
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo(member_name)
        info.size = len(body)
        info.type = tarfile.REGTYPE
        tar.addfile(info, io.BytesIO(body))
    return path


class TarTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.work = Path(self.dir.name)

    def test_the_member_is_unpacked_by_basename(self):
        archive = make_tar(self.work / "asset.tgz", "some/dir/cloudflared")
        target = self.work / "out"
        install._extract_tar_member(archive, "cloudflared", target)
        self.assertEqual(target.read_bytes(), PAYLOAD)

    def test_a_hostile_path_writes_only_inside_the_target(self):
        # `..` in the archive cannot choose the destination: the member is
        # matched by basename and written to the path we chose.
        archive = make_tar(self.work / "asset.tgz", "../../etc/cloudflared")
        target = self.work / "out"
        install._extract_tar_member(archive, "cloudflared", target)
        self.assertEqual(target.read_bytes(), PAYLOAD)
        self.assertEqual({p.name for p in self.work.iterdir()}, {"asset.tgz", "out"})

    def test_a_missing_member_is_reported(self):
        archive = make_tar(self.work / "asset.tgz", "cloudflared")
        with self.assertRaises(install.InstallError) as caught:
            install._extract_tar_member(archive, "cloudflared.exe", self.work / "out")
        self.assertIn("cloudflared.exe", str(caught.exception))

    def test_directories_and_symlinks_are_ignored(self):
        archive = self.work / "asset.tgz"
        with tarfile.open(archive, "w:gz") as tar:
            link = tarfile.TarInfo("cloudflared")
            link.type = tarfile.SYMTYPE
            link.linkname = "/bin/sh"
            tar.addfile(link)
        with self.assertRaises(install.InstallError):
            install._extract_tar_member(archive, "cloudflared", self.work / "out")

    def test_a_member_without_content_is_skipped(self):
        # tar.extractfile returns None for entries that are not files even
        # when isfile() said otherwise; the loop must not blow up on it.
        archive = make_tar(self.work / "asset.tgz", "cloudflared")
        with mock.patch.object(install.tarfile, "open") as opened:
            tar = mock.MagicMock()
            member = mock.MagicMock()
            member.isfile.return_value = True
            member.name = "cloudflared"
            tar.getmembers.return_value = [member]
            tar.extractfile.return_value = None
            opened.return_value.__enter__.return_value = tar
            with self.assertRaises(install.InstallError) as caught:
                install._extract_tar_member(archive, "cloudflared", self.work / "out")
        self.assertIn("cloudflared", str(caught.exception))

    def test_a_corrupt_archive_is_reported(self):
        archive = self.work / "asset.tgz"
        archive.write_bytes(b"not a tarball")
        with self.assertRaises(install.InstallError) as caught:
            install._extract_tar_member(archive, "cloudflared", self.work / "out")
        self.assertIn("распаковать", str(caught.exception))


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.target = Path(self.dir.name) / "bin" / "cloudflared"

    def release(self, name="cloudflared-linux-amd64", url="https://example.test/a"):
        return install.Release(tag="2026.11.2", name=name, url=url, sha256=DIGEST,
                               size=len(PAYLOAD))

    def test_a_plain_binary_is_downloaded_into_place(self):
        with serve():
            report = install.install(target=self.target, release=self.release())
        self.assertEqual(report["path"], str(self.target))
        self.assertEqual(report["version"], "2026.11.2")
        self.assertEqual(report["sha256"], DIGEST)
        self.assertEqual(report["source"], "cloudflared-linux-amd64")
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        posix_modes(self)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)

    def archive_writer(self, archive):
        """Stand-in for download_to: drop a prepared tarball where asked."""
        def write(url, target, **kwargs):
            Path(target).write_bytes(Path(archive).read_bytes())
            return Path(target)
        return mock.patch.object(install, "download_to", side_effect=write)

    def test_an_archive_is_unpacked(self):
        dir_ = Path(self.dir.name)
        archive = make_tar(dir_ / "asset.tgz", "cloudflared", PAYLOAD)
        with self.archive_writer(archive):
            report = install.install(target=self.target,
                                     release=self.release("cloudflared-darwin-arm64.tgz"))
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        self.assertEqual(report["source"], "cloudflared-darwin-arm64.tgz")

    def test_the_windows_suffix_is_kept_when_unpacking(self):
        dir_ = Path(self.dir.name)
        target = dir_ / "cloudflared.exe"
        archive = make_tar(dir_ / "asset.tgz", "cloudflared.exe", PAYLOAD)
        with self.archive_writer(archive):
            install.install(target=target,
                            release=self.release("cloudflared-darwin-arm64.tgz"))
        self.assertEqual(target.read_bytes(), PAYLOAD)

    def test_resolution_happens_only_when_no_release_is_given(self):
        with mock.patch.object(install, "resolve_release",
                               return_value=self.release()) as resolve, serve():
            install.install(target=self.target)
        resolve.assert_called_once_with()
        with serve():
            with mock.patch.object(install, "resolve_release") as unused:
                install.install(target=self.target, release=self.release())
        unused.assert_not_called()


class FindBinaryTests(unittest.TestCase):
    def test_a_downloaded_copy_wins_over_path(self):
        with tempfile.TemporaryDirectory() as dir_:
            local = Path(dir_) / "cloudflared"
            local.write_bytes(PAYLOAD)
            with mock.patch.object(install, "installed_path", return_value=local), \
                    mock.patch.object(install.shutil, "which", return_value="/usr/bin/cloudflared"):
                self.assertEqual(install.find_binary(), str(local))

    def test_path_is_the_fallback(self):
        with tempfile.TemporaryDirectory() as dir_:
            missing = Path(dir_) / "cloudflared"
            with mock.patch.object(install, "installed_path", return_value=missing), \
                    mock.patch.object(install.shutil, "which",
                                      side_effect=lambda n: "/usr/bin/" + n if n == "cloudflared" else None):
                self.assertEqual(install.find_binary(), "/usr/bin/cloudflared")

    def test_nothing_found(self):
        with mock.patch.object(install.shutil, "which", return_value=None):
            self.assertIsNone(install.find_binary())


class StatusTests(unittest.TestCase):
    def test_a_downloaded_copy_is_reported_as_such(self):
        with tempfile.TemporaryDirectory() as dir_:
            local = Path(dir_) / "cloudflared"
            local.write_bytes(PAYLOAD)
            with mock.patch.object(install, "installed_path", return_value=local):
                state = install.status()
        self.assertTrue(state["installed_here"])
        self.assertEqual(state["source"], "downloaded")
        self.assertEqual(state["path"], str(local))

    def test_a_path_copy_is_reported_as_path(self):
        with tempfile.TemporaryDirectory() as dir_:
            missing = Path(dir_) / "cloudflared"
            with mock.patch.object(install, "installed_path", return_value=missing), \
                    mock.patch.object(install.shutil, "which", return_value="/usr/bin/cloudflared"):
                state = install.status()
        self.assertFalse(state["installed_here"])
        self.assertEqual(state["source"], "path")

    def test_an_unsupported_host_reports_no_platform(self):
        # A machine with no published asset still gets a useful answer: where
        # the copy would go, and that this host is not one we can fetch for.
        with mock.patch.object(install.platform, "system", return_value="Plan9"), \
                mock.patch.object(install.shutil, "which", return_value=None):
            state = install.status()
            self.assertFalse(install._supported())
        self.assertIsNone(state["platform"])
        self.assertIsNone(state["source"])

    def test_expected_points_into_the_data_dir(self):
        with mock.patch.object(install.shutil, "which", return_value=None):
            state = install.status()
        self.assertEqual(state["expected"], str(install.installed_path()))


class IsExecutableTests(unittest.TestCase):
    def test_a_regular_file_with_an_execute_bit(self):
        with tempfile.TemporaryDirectory() as dir_:
            path = Path(dir_) / "cloudflared"
            path.write_bytes(PAYLOAD)
            path.chmod(0o700)
            self.assertTrue(install.is_executable_file(path))

    def test_a_missing_file(self):
        with tempfile.TemporaryDirectory() as dir_:
            self.assertFalse(install.is_executable_file(Path(dir_) / "nope"))

    def test_a_non_executable_file(self):
        posix_modes(self)
        with tempfile.TemporaryDirectory() as dir_:
            path = Path(dir_) / "cloudflared"
            path.write_bytes(PAYLOAD)
            path.chmod(0o600)
            self.assertFalse(install.is_executable_file(path))


if __name__ == "__main__":
    unittest.main()
