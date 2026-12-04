"""Review stage 8 (tunnel): panel switches, status files, archive installs."""
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import installer, tools  # noqa: E402
from nerveforge.tunnel import cli, commands  # noqa: E402
from nerveforge.tunnel import install as tunnel_install  # noqa: E402
from nerveforge.tunnel.manager import TunnelManager  # noqa: E402


class TempDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class PanelSwitchTests(TempDirCase):
    """`poll_requests` against a real TunnelManager, providers stubbed."""

    def manager(self):
        manager = TunnelManager(self.dir)
        manager._cloudflared = mock.MagicMock()
        manager._cloudflared.start.return_value = "https://abc.trycloudflare.com"
        manager._tailscale = mock.MagicMock()
        return manager

    def test_switching_to_cloudflared_reports_the_url(self):
        manager = self.manager()
        commands.write_request(self.dir, "cloudflared")
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(cli, "record_error_file") as record:
            cli.poll_requests(manager, 8766)
        record.assert_not_called()
        self.assertIn("https://abc.trycloudflare.com", out.getvalue())
        self.assertEqual(commands.read_status(self.dir)["url"], "https://abc.trycloudflare.com")

    def test_switching_to_local_only_works(self):
        manager = self.manager()
        commands.write_request(self.dir, "none")
        out = io.StringIO()
        with redirect_stdout(out):
            cli.poll_requests(manager, 8766)
        self.assertIn("локально", out.getvalue())
        self.assertEqual(commands.read_status(self.dir)["mode"], "none")

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_the_status_file_is_written_0600_and_atomically(self):
        manager = self.manager()
        modes = []
        real = os.replace

        def spy(src, dst):
            modes.append(stat.S_IMODE(os.stat(src).st_mode))
            return real(src, dst)

        with mock.patch("os.replace", side_effect=spy):
            manager.start("cloudflared", 8766)
        self.assertEqual(modes, [0o600])


class StatusFileShapeTests(TempDirCase):
    def test_wrong_shapes_read_as_local_only(self):
        for text in ("[]", "1", "null"):
            with self.subTest(text=text):
                commands.status_path(self.dir).write_text(text, encoding="utf-8")
                self.assertEqual(commands.read_status(self.dir)["mode"], "none")
                (self.dir / commands.ERROR_NAME).write_text(text, encoding="utf-8")
                self.assertIsNone(commands.read_error_file(self.dir))

    def test_a_bad_expiry_is_not_an_exception(self):
        (self.dir / commands.ERROR_NAME).write_text(
            json.dumps({"message": "x", "expires_at": "soon"}), encoding="utf-8")
        self.assertIsNone(commands.read_error_file(self.dir))
        commands.request_path(self.dir).write_text(
            json.dumps({"mode": "none", "expires_at": "soon"}), encoding="utf-8")
        self.assertIsNone(commands.read_request(self.dir))


class ArchiveTests(TempDirCase):
    def tarball(self, mode: str, suffix: str) -> Path:
        archive = self.dir / f"pkg{suffix}"
        payload = b"#!/bin/sh\necho ok\n"
        with tarfile.open(archive, mode) as tar:
            info = tarfile.TarInfo("pkg/bin/tool")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        return archive

    def test_xz_bz2_and_plain_tar_members_are_extracted(self):
        for mode, suffix in (("w:xz", ".tar.xz"), ("w:bz2", ".tar.bz2"), ("w", ".tar"),
                             ("w:gz", ".tar.gz")):
            with self.subTest(suffix=suffix):
                target = self.dir / f"out{suffix}"
                installer.extract(self.tarball(mode, suffix), "tool", target)
                self.assertEqual(target.read_bytes(), b"#!/bin/sh\necho ok\n")

    def test_a_bare_tar_is_recognised_as_an_archive(self):
        self.assertEqual(installer.archive_suffix("tool-1.0.tar"), ".tar")

    def test_cloudflared_archive_is_staged_next_to_the_target(self):
        target = self.dir / "bin" / "cloudflared"
        release = tunnel_install.Release(tag="1", name="cloudflared-darwin-arm64.tgz",
                                         url="https://x/c.tgz", sha256="0" * 64)
        seen = {}

        def fake_download(url, dest, sha256, expected_size=None):
            seen["work"] = Path(dest).parent
            Path(dest).write_bytes(b"tgz")
            return Path(dest)

        def fake_extract(archive, member, staged):
            Path(staged).write_bytes(b"bin")
            return staged

        with mock.patch.object(tunnel_install, "download_to", side_effect=fake_download), \
             mock.patch.object(tunnel_install, "_extract_tar_member", side_effect=fake_extract):
            tunnel_install.install(target, release)
        self.assertEqual(seen["work"].parent, target.parent)
        self.assertEqual(target.read_bytes(), b"bin")


class CatalogueAssetTests(unittest.TestCase):
    def test_radare2_offers_no_windows_build_to_linux_or_macos(self):
        spec = tools.BY_ID["radare2"]
        for system in ("linux", "macos"):
            self.assertFalse(spec.download_available(system), system)
        self.assertTrue(spec.download_available("windows"))

    def test_the_adb_template_matches_a_published_asset(self):
        spec = tools.BY_ID["adb"]
        published = [{"name": "android-sdk-tools-static-aarch64.zip"},
                     {"name": "android-sdk-tools-static-x86_64.zip"}]
        with mock.patch.object(tools, "_host_machine", return_value="aarch64"):
            wanted = tools.github_asset_for(spec, "37.0.0", system="android")
        self.assertEqual(tools.match_asset(published, wanted)["name"],
                         "android-sdk-tools-static-aarch64.zip")
        self.assertFalse(spec.download_available("linux"))


if __name__ == "__main__":
    unittest.main()
