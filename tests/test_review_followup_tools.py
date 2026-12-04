"""Review follow-up 3: whole-archive tools (jadx), pip in a venv, skill files."""
import hashlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import installer, skillrank, skillsource, tools  # noqa: E402
from nerveforge.tunnel import install as tunnel_install  # noqa: E402

SKILL = "---\nname: my-skill\ndescription: Does X.\n---\n\n# Steps\n\n1. the real procedure\n"


def zip_blob(members: dict, executable=()) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, body in members.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = ((0o755 if name in executable else 0o644) | stat.S_IFREG) << 16
            bundle.writestr(info, body)
    return buffer.getvalue()


class DataDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        patcher = mock.patch("nerveforge.paths.data_dir", return_value=self.data)
        patcher.start()
        self.addCleanup(patcher.stop)

    def release(self, name, blob):
        return tunnel_install.Release(tag="v1.0", name=name, url="https://x.test/a",
                                      sha256=hashlib.sha256(blob).hexdigest(), size=len(blob))

    def download(self, blob):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()
                return False

        return mock.patch.object(tunnel_install.urllib.request, "urlopen",
                                 side_effect=lambda *a, **k: Response(blob))


JADX_SCRIPT = '#!/bin/sh\ncat "$(dirname "$0")/../lib/jadx-all.jar"\n'


class WholeArchiveTests(DataDirCase):
    def jadx(self, jar=b"JAR-1.0"):
        return zip_blob({"bin/jadx": JADX_SCRIPT, "bin/jadx.bat": "@echo off\r\n",
                         "lib/jadx-all.jar": jar, "README.md": "x"},
                        executable={"bin/jadx"})

    def test_jadx_is_installed_with_its_jars_and_runs(self):
        blob = self.jadx()
        with self.download(blob):
            report = installer.install(tools.BY_ID["jadx"],
                                       repo_release=self.release("jadx-1.0.zip", blob))
        home = self.data / "tools" / "jadx"
        self.assertTrue((home / "lib" / "jadx-all.jar").is_file())
        expected = home / ("bin/jadx.bat" if os.name == "nt" else "bin/jadx")
        self.assertEqual(Path(report["path"]), expected)
        self.assertEqual(tools.find_binary(tools.BY_ID["jadx"]), str(expected))
        self.assertTrue(tools.detect(tools.BY_ID["jadx"])["available"])
        if os.name != "nt":
            ran = subprocess.run([report["path"]], capture_output=True, timeout=10)
            self.assertEqual(ran.stdout, b"JAR-1.0")

    def test_a_reinstall_replaces_the_folder(self):
        old = zip_blob({"bin/jadx": JADX_SCRIPT, "bin/jadx.bat": "x",
                        "lib/jadx-all.jar": b"old", "lib/stale.jar": b"x"})
        with self.download(old):
            installer.install(tools.BY_ID["jadx"], repo_release=self.release("jadx-0.9.zip", old))
        new = self.jadx(b"new")
        with self.download(new):
            installer.install(tools.BY_ID["jadx"], repo_release=self.release("jadx-1.0.zip", new))
        lib = self.data / "tools" / "jadx" / "lib"
        self.assertEqual(sorted(p.name for p in lib.iterdir()), ["jadx-all.jar"])
        self.assertEqual((lib / "jadx-all.jar").read_bytes(), b"new")
        self.assertEqual([p.name for p in (self.data / "tools").iterdir()], ["jadx"])

    def test_an_archive_cannot_write_outside_the_folder(self):
        blob = zip_blob({"bin/jadx": "x", "bin/jadx.bat": "x", "../escaped": "x"})
        with self.download(blob):
            with self.assertRaises(installer.ToolInstallError):
                installer.install(tools.BY_ID["jadx"],
                                  repo_release=self.release("jadx-1.0.zip", blob))
        self.assertFalse((self.data / "escaped").exists())
        self.assertFalse((self.data / "tools" / "jadx").exists())

    def test_a_wrapping_folder_is_stripped(self):
        # radare2's Windows zip: radare2-<v>-w64/bin/radare2.exe plus its DLLs.
        blob = zip_blob({"radare2-6.0-w64/bin/radare2.exe": b"MZ",
                         "radare2-6.0-w64/bin/r_core.dll": b"MZ"})
        archive = self.data / "a.zip"
        archive.write_bytes(blob)
        entry = tools.BY_ID["radare2"].archive_entry("windows")
        self.assertEqual(entry, "bin/radare2.exe")
        root = installer._tree_root(installer.extract_tree(archive, self.data / "t"), entry)
        self.assertTrue((root / "bin" / "r_core.dll").is_file())

    def test_the_plan_names_the_launcher(self):
        plan = installer.plan(tools.BY_ID["jadx"])
        self.assertTrue(plan["target"].replace("\\", "/").endswith(
            "tools/jadx/bin/jadx" + (".bat" if os.name == "nt" else "")))


class PipInstallTests(DataDirCase):
    spec = tools.BY_ID["volatility3"]

    def run_install(self, prefix, base_prefix):
        done = subprocess.CompletedProcess(["pip"], 0, "Successfully installed volatility3\n", "")
        with mock.patch.object(installer.sys, "prefix", prefix), \
                mock.patch.object(installer.sys, "base_prefix", base_prefix), \
                mock.patch.object(installer.subprocess, "run", return_value=done) as run, \
                mock.patch.object(installer, "_make_importable") as importable:
            report = installer.install_pip(self.spec)
        return run.call_args[0][0], report, importable

    def test_a_virtualenv_gets_no_user_flag(self):
        argv, report, _ = self.run_install("/opt/nerveforge/venv", "/usr")
        self.assertNotIn("--user", argv)
        self.assertNotEqual(report["path"], str(self.data / "tools"))

    def test_a_system_interpreter_installs_into_the_user_site(self):
        import site
        argv, report, importable = self.run_install("/usr", "/usr")
        self.assertIn("--user", argv)
        self.assertEqual(report["path"], site.getusersitepackages())
        importable.assert_called_once_with(site.getusersitepackages())


class SkillFileTests(DataDirCase):
    candidate = skillrank.Candidate(repository="o/r", path="skills/my-skill/SKILL.md")

    def test_install_leaves_no_temp_files_and_keeps_both_files_private(self):
        skillsource.install(self.candidate, SKILL)
        folder = self.data / "skills" / "my-skill"
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["SKILL.md", "SOURCE"])
        if os.name != "nt":
            for name in ("SKILL.md", "SOURCE"):
                self.assertEqual(stat.S_IMODE((folder / name).stat().st_mode), 0o600)

    def test_remove_clears_what_a_failed_write_left(self):
        skillsource.install(self.candidate, SKILL)
        folder = self.data / "skills" / "my-skill"
        (folder / ".SKILL.md.tmp").write_text("x", encoding="utf-8")
        (folder / ".nerveforge-abc123").write_text("x", encoding="utf-8")
        self.assertTrue(skillsource.remove("my-skill"))
        self.assertFalse(folder.exists())

    def test_remove_keeps_a_file_it_did_not_write(self):
        skillsource.install(self.candidate, SKILL)
        folder = self.data / "skills" / "my-skill"
        (folder / "notes.txt").write_text("mine", encoding="utf-8")
        self.assertTrue(skillsource.remove("my-skill"))
        self.assertEqual([p.name for p in folder.iterdir()], ["notes.txt"])


if __name__ == "__main__":
    unittest.main()
