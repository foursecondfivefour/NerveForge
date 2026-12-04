"""Review stage 10 (deployment): paths from the environment, image, compose, Ansible."""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge import paths  # noqa: E402


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


class EnvironmentPathTests(unittest.TestCase):
    def test_data_and_config_dirs_follow_the_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, config = Path(tmp) / "data", Path(tmp) / "data" / "config"
            with mock.patch.dict(os.environ, {"NERVEFORGE_DATA_DIR": str(data),
                                              "NERVEFORGE_CONFIG_DIR": str(config)}):
                self.assertEqual(paths.data_dir(), data)
                self.assertEqual(paths.config_dir(), config)

    def test_relative_or_empty_values_are_ignored(self):
        with mock.patch.dict(os.environ, {"NERVEFORGE_DATA_DIR": "relative/dir",
                                          "NERVEFORGE_CONFIG_DIR": "  "}):
            self.assertTrue(paths.data_dir().is_absolute())
            self.assertNotIn("relative", str(paths.data_dir()))
            self.assertTrue(paths.config_dir().is_absolute())

    def test_the_token_follows_the_config_dir(self):
        # The bridge keeps the token in paths.config_dir(); in the image that is
        # now /data/config, on the volume.
        source = read("src/nerveforge/bridge.py")
        self.assertIn("CONFIG_DIR = paths.config_dir()", source)


class ImageTests(unittest.TestCase):
    def test_the_state_lives_on_the_data_volume(self):
        dockerfile, compose = read("docker/Dockerfile"), read("docker/docker-compose.yml")
        self.assertIn("NERVEFORGE_CONFIG_DIR=/data/config", dockerfile)
        self.assertIn("NERVEFORGE_CONFIG_DIR: /data/config", compose)

    def test_cloudflared_is_verified(self):
        dockerfile = read("docker/Dockerfile")
        self.assertIn("sha256sum -c -", dockerfile)
        for arch in ("AMD64", "ARM64"):
            self.assertRegex(dockerfile, rf"ARG CLOUDFLARED_SHA256_{arch}=[0-9a-f]{{64}}")

    def test_build_args_are_spelled_the_way_they_are_used(self):
        dockerfile = read("docker/Dockerfile")
        declared = set(re.findall(r"^ARG (\w+)", dockerfile, re.M))
        used = set(re.findall(r"\$\{?(NERVEFORGE_\w+|CLOUDFLARED_\w+)", dockerfile))
        build_args = {name for name in used if name.endswith(("_UID", "_GID"))}
        self.assertTrue(build_args <= declared, build_args - declared)
        self.assertNotIn("NERVEForge", dockerfile)

    def test_the_bootstrap_port_is_not_published_to_nowhere(self):
        # The admin listener binds the container's loopback; a host mapping
        # cannot reach it, so publishing it only pretended to work.
        self.assertIn('("127.0.0.1", LOCAL_ADMIN_PORT)', read("src/nerveforge/bridge.py"))
        compose = read("docker/docker-compose.yml")
        self.assertNotRegex(compose, r'(?m)^\s+- "[^"]*8767:8767"')
        self.assertNotIn("panel's own proxy", read("docker/Dockerfile"))

    def test_compose_does_not_weaken_the_image_healthcheck(self):
        self.assertNotRegex(read("docker/docker-compose.yml"), r"(?m)^\s+healthcheck:")


class AnsibleTests(unittest.TestCase):
    role = "ansible/roles/nerveforge"

    def test_every_variable_the_role_uses_is_defined(self):
        defaults = read(f"{self.role}/defaults/main.yml")
        defined = set(re.findall(r"(?m)^(nf_\w+):", defaults))
        used = set()
        for name in ("tasks/main.yml", "handlers/main.yml",
                     "templates/nerveforge.env.j2", "templates/nerveforge.service.j2"):
            used |= set(re.findall(r"\b(nf_[a-z_]+)\b", read(f"{self.role}/{name}")))
        registered = set(re.findall(r"register: (nf_\w+)", read(f"{self.role}/tasks/main.yml")))
        self.assertEqual(sorted(used - defined - registered), [])

    def test_the_health_check_does_not_depend_on_the_tunnel(self):
        tasks = read(f"{self.role}/tasks/main.yml")
        block = tasks[tasks.index("Wait for the health endpoint"):]
        self.assertNotIn("nf_tunnel", block)

    def test_the_default_version_is_a_tag_that_exists_in_this_shape(self):
        defaults = read(f"{self.role}/defaults/main.yml")
        self.assertRegex(defaults, r'nf_version: "v\d+\.\d+\.\d+"')

    def test_config_and_data_are_inside_the_writable_path(self):
        env = read(f"{self.role}/templates/nerveforge.env.j2")
        self.assertIn("NERVEFORGE_DATA_DIR={{ nf_data_dir }}/", env)
        self.assertIn("NERVEFORGE_CONFIG_DIR={{ nf_data_dir }}/", env)
        self.assertIn("ReadWritePaths={{ nf_data_dir }}",
                      read(f"{self.role}/templates/nerveforge.service.j2"))


if __name__ == "__main__":
    unittest.main()
