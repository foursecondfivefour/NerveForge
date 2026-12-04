"""Review stage 7 (toolkit skills, tools, installer)."""
import errno
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import installer, skillcatalog, skilldoc, skillrank, skillsource, tools  # noqa: E402
from nerveforge.tunnel import install as tunnel_install  # noqa: E402

SKILL = "---\nname: my-skill\ndescription: Does X.\n---\n\n# Steps\n\n1. the real procedure\n"


class DataDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        patcher = mock.patch("nerveforge.paths.data_dir", return_value=self.data)
        patcher.start()
        self.addCleanup(patcher.stop)


class DownloadedSkillBodyTests(DataDirCase):
    def test_the_downloaded_procedure_is_what_gets_read(self):
        folder = self.data / "skills" / "my-skill"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(SKILL, encoding="utf-8")
        skill = skillcatalog.find("my-skill")
        self.assertEqual(skillcatalog.skill_path(skill), folder / "SKILL.md")
        self.assertIn("the real procedure", skilldoc.get("my-skill")["body"])
        self.assertTrue(skilldoc.readiness(skill)["body_available"])

    def test_shipped_skills_still_come_from_the_package(self):
        shipped = skillcatalog.CATALOGUE[0]
        self.assertTrue(str(skillcatalog.skill_path(shipped)).startswith(
            str(skillcatalog.SKILLS_DIR.parent)))


class SkillFileTests(DataDirCase):
    candidate = skillrank.Candidate(repository="o/r", path="skills/my-skill/SKILL.md")

    def test_crlf_skill_is_current_after_install(self):
        text = SKILL.replace("\n", "\r\n")
        skillsource.install(self.candidate, text)
        with mock.patch.object(skillsource, "fetch_document", return_value=text):
            self.assertEqual(skillsource.check_updates("my-skill")["state"], "current")
            self.assertFalse(skillsource.update("my-skill")["changed"])

    def test_a_failed_write_during_update_restores_the_old_file(self):
        skillsource.install(self.candidate, SKILL)
        newer = SKILL.replace("real", "newer")
        local = self.data / "skills" / "my-skill" / "SKILL.md"
        with mock.patch.object(skillsource, "fetch_document", return_value=newer), \
             mock.patch.object(skillsource, "install", side_effect=OSError(errno.ENOSPC, "full")):
            with self.assertRaises(OSError):
                skillsource.update("my-skill")
        self.assertEqual(local.read_bytes().decode(), SKILL)

    def test_remove_refuses_names_that_are_not_skill_names(self):
        victim = self.data / "SKILL.md"
        victim.write_text("keep", encoding="utf-8")
        (self.data / "skills").mkdir()
        for name in ("..", "..\\..", "../x", "My-Skill"):
            with self.subTest(name=name):
                self.assertFalse(skillsource.remove(name))
        self.assertTrue(victim.is_file())


class FindBinaryTests(DataDirCase):
    def test_an_installed_archive_member_is_found(self):
        spec = tools.ToolSpec(id="yara", label="YARA", category="forensics",
                              binaries=("yara", "yara64"), github_archive_member="yara64.exe")
        local = self.data / "tools"
        local.mkdir()
        (local / "yara64.exe").write_bytes(b"x")
        with mock.patch.object(tools.shutil, "which", return_value=None):
            self.assertEqual(tools.find_binary(spec), str(local / "yara64.exe"))

    def test_windows_exe_suffix_is_found(self):
        spec = tools.ToolSpec(id="jadx", label="jadx", category="mobile", binaries=("jadx",))
        local = self.data / "tools"
        local.mkdir()
        (local / "jadx.exe").write_bytes(b"x")
        with mock.patch.object(tools.os, "name", "nt"), \
             mock.patch.object(tools.shutil, "which", return_value=None):
            self.assertEqual(tools.find_binary(spec), str(local / "jadx.exe"))


class InstallerStagingTests(DataDirCase):
    def test_archives_are_staged_on_the_target_filesystem(self):
        spec = tools.ToolSpec(id="demo", label="Demo", category="re", binaries=("demo",),
                              github="o/demo", github_asset="demo-{version}.zip")
        release = mock.MagicMock(name="release", is_archive=True, url="https://x/demo.zip",
                                 sha256="0" * 64, tag="v1", size=1)
        release.name = "demo-1.zip"
        seen = {}

        def fake_download(url, dest, sha256=None, expected_size=None):
            seen["dir"] = Path(dest).parent.parent
            Path(dest).write_bytes(b"zip")

        def fake_extract(archive, member, staged):
            Path(staged).write_bytes(b"bin")
            return staged

        with mock.patch.object(tunnel_install, "download_to", side_effect=fake_download), \
             mock.patch.object(installer, "extract", side_effect=fake_extract):
            report = installer.install(spec, repo_release=release)
        target = Path(report["path"])
        self.assertEqual(seen["dir"], target.parent)
        self.assertEqual(target.read_bytes(), b"bin")
        self.assertEqual([p.name for p in target.parent.iterdir()], [target.name])


if __name__ == "__main__":
    unittest.main()
