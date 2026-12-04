"""Review follow-up 5: the release tag Ansible clones, and asset fallback by platform."""
import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import tools  # noqa: E402


def load_bump():
    spec = importlib.util.spec_from_file_location("bump_version_followup",
                                                  ROOT / "scripts" / "bump_version.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ANSIBLE_FILES = ("ansible/roles/nerveforge/defaults/main.yml", "ansible/inventory.example.ini",
                 "docs/DEPLOY.md", "docs/ru/DEPLOY.md")


class AnsibleVersionTests(unittest.TestCase):
    """`nf_version` stayed at v8.12.0 after the bump to 8.12.1; nothing checked it."""

    def setUp(self):
        self.bump = load_bump()

    def test_the_check_covers_the_tag_ansible_clones(self):
        covered = {rel for rel, *_ in self.bump.TARGETS}
        for rel in ANSIBLE_FILES:
            self.assertIn(rel, covered)
        versions = self.bump.current_versions()
        source = self.bump.read_source_version()
        for rel in ANSIBLE_FILES:
            self.assertEqual(versions[rel], source, rel)

    def test_a_bump_rewrites_nf_version_with_the_v_prefix(self):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, True)
        for rel in ["VERSION"] + [rel for rel, *_ in self.bump.TARGETS]:
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, work / rel)
        self.bump.ROOT = work
        self.assertEqual(self.bump.main(["9.0.0"]), 0)
        defaults = (work / ANSIBLE_FILES[0]).read_text(encoding="utf-8")
        self.assertIn('nf_version: "v9.0.0"', defaults)
        self.assertIn("# nf_version=v9.0.0", (work / ANSIBLE_FILES[1]).read_text(encoding="utf-8"))
        self.assertEqual(self.bump.main(["--check"]), 0)


class AssetFallbackTests(unittest.TestCase):
    """The fallback compared only the last extension and the project name."""

    def test_another_platforms_tarball_is_not_a_match(self):
        assets = [{"name": "radare2-5.9.9-macos-x86_64.tar.gz"},
                  {"name": "radare2-5.9.9-w64.zip"}]
        self.assertIsNone(tools.match_asset(assets, "radare2-5.9.8-android-aarch64.tar.gz"))

    def test_the_same_platform_with_a_new_version_still_matches(self):
        assets = [{"name": "radare2-5.9.9-macos-x86_64.tar.gz"},
                  {"name": "radare2-5.9.9-android-aarch64.tar.gz"}]
        self.assertEqual(tools.match_asset(assets, "radare2-5.9.8-android-aarch64.tar.gz"),
                         assets[1])

    def test_a_v_prefix_and_a_moved_build_number_are_tolerated(self):
        assets = [{"name": "tool-v2.0-1-linux-amd64.tar.gz"}]
        self.assertEqual(tools.match_asset(assets, "tool-2.0-linux-amd64.tar.gz"), assets[0])

    def test_a_tar_gz_does_not_stand_in_for_a_plain_gz(self):
        self.assertIsNone(tools.match_asset([{"name": "x-1.1-linux.tar.gz"}], "x-1.0-linux.gz"))


if __name__ == "__main__":
    unittest.main()
