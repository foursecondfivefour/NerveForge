"""The container probe must be able to tell a working bridge from a broken one.

8.9.0 shipped an image whose healthcheck asked only "did /api/health answer
200". That is true of a bridge whose panel directory is missing — the exact
failure the same release fixed — so the probe could report healthy while the
operator saw an empty page. These tests pin the three conditions that make the
bridge useful, and the fact that a failure in any of them reaches `ok`.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.http.routes import system as system_routes  # noqa: E402
from nerveforge.services.full_access import FULL_ACCESS_PHRASE  # noqa: E402


class _Handler:
    def __init__(self, ctx):
        self.app = ctx
        self.sent = []

    def send_json(self, obj, status=200):
        self.sent.append((obj, status))
        return status


def _ctx(tmp: Path, *, panel: bool = True, token: str = "t" * 48,
         data_dir: Path | None = None) -> MagicMock:
    static = tmp / "static"
    if panel:
        static.mkdir(parents=True, exist_ok=True)
        (static / "index.html").write_text("<html></html>", encoding="utf-8")
    if data_dir is None:
        data = tmp / "data"
        data.mkdir(parents=True, exist_ok=True)
    else:
        # A caller asking for a *missing* directory must get one that is
        # missing; creating it here made the test pass for the wrong reason.
        data = data_dir
    ctx = MagicMock()
    ctx.state.data_dir = data
    ctx.static_dir = static
    ctx.token = token
    ctx.state.uzhas_state.return_value = {"armed": False}
    return ctx


class HealthProbeTests(unittest.TestCase):
    def call(self, ctx) -> dict:
        handler = _Handler(ctx)
        system_routes.get_health(handler, "/api/health")
        return handler.sent[0][0]

    def test_a_healthy_bridge_passes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            body = self.call(_ctx(Path(tmp)))
        self.assertTrue(body["ok"])
        self.assertEqual(set(body["checks"]), {"panel", "data_dir", "data_writable", "token_loaded"})
        self.assertTrue(all(body["checks"].values()))

    def test_a_missing_panel_fails_the_probe(self):
        """This is the 8.9.0 packaging bug: the process is up, the panel is not
        there. A probe that only checks the status code cannot see it."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            body = self.call(_ctx(Path(tmp), panel=False))
        self.assertFalse(body["ok"])
        self.assertFalse(body["checks"]["panel"])

    def test_a_missing_token_fails_the_probe(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            body = self.call(_ctx(Path(tmp), token=""))
        self.assertFalse(body["ok"])
        self.assertFalse(body["checks"]["token_loaded"])

    def test_a_missing_data_directory_fails_the_probe(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            body = self.call(_ctx(Path(tmp), data_dir=Path(tmp) / "absent"))
        self.assertFalse(body["ok"])
        self.assertFalse(body["checks"]["data_dir"])

    def test_the_answer_is_safe_to_publish(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            body = self.call(_ctx(Path(tmp)))
        wire = json.dumps(body)
        self.assertNotIn(FULL_ACCESS_PHRASE, wire)
        self.assertNotIn("t" * 48, wire)
        self.assertNotIn(str(tmp), wire, "the data path is not a public fact")

    def test_uptime_is_monotonic_and_not_a_wall_clock(self):
        """A container's clock can jump; a probe that reads it would report an
        uptime that goes backwards."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            first = self.call(_ctx(Path(tmp)))["uptime_seconds"]
            second = self.call(_ctx(Path(tmp)))["uptime_seconds"]
        self.assertGreaterEqual(second, first)
        self.assertGreaterEqual(first, 0.0)


class DockerProbeTests(unittest.TestCase):
    """The Dockerfile's probe and the route it reads must agree."""

    def setUp(self):
        root = Path(__file__).resolve().parent.parent
        self.dockerfile = (root / "docker" / "Dockerfile").read_text(encoding="utf-8")

    def test_the_healthcheck_reads_ok_not_only_the_status(self):
        self.assertIn("HEALTHCHECK", self.dockerfile)
        self.assertIn("get('ok') is True", self.dockerfile,
                      "a 200 alone passes for a bridge with no panel")

    def test_the_image_carries_audit_labels(self):
        for label in ("org.opencontainers.image.title",
                      "org.opencontainers.image.version",
                      "org.opencontainers.image.revision",
                      "org.opencontainers.image.licenses",
                      "org.opencontainers.image.source",
                      "org.opencontainers.image.created"):
            self.assertIn(label, self.dockerfile)


if __name__ == "__main__":
    unittest.main()
