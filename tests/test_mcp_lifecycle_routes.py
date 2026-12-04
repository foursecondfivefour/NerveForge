"""The MCP lifecycle as the panel reaches it: health, update, rollback, delete.

The registry tests prove the rules; these prove the door. A route that forgets to
stop the old session after an update, or that reports success for a delete that
did not happen, undoes the guarantees no matter how right the registry is.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.http.routes import toolkit  # noqa: E402
from nerveforge.toolkit import registry  # noqa: E402


class BadRequest(Exception):
    pass


class NotFound(Exception):
    pass


class Handler:
    def __init__(self, payload=None, app=None):
        self.app = app or MagicMock()
        self.payload = payload if payload is not None else {}
        self.sent = None
        self.status = None
        self.path = "/"

    def read_json(self):
        return self.payload

    def send_json(self, body, status=200):
        self.sent, self.status = body, status
        return body


class RouteCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._config = registry.config_path
        registry.config_path = lambda: self.root / "mcp" / "servers.json"
        self._bad, self._notfound = toolkit.BadRequest, toolkit.NotFound
        toolkit.BadRequest, toolkit.NotFound = BadRequest, NotFound
        self.service = MagicMock()
        self.service.disconnect.return_value = True
        self.app = MagicMock(mcp=self.service)

    def tearDown(self):
        toolkit.BadRequest, toolkit.NotFound = self._bad, self._notfound
        registry.config_path = self._config
        self.tmp.cleanup()

    def add(self, **spec):
        registry.upsert(registry.from_spec(spec, preset=spec.get("preset")))


class DeleteRouteTests(RouteCase):
    def test_delete_stops_the_process_before_removing_the_config(self):
        self.add(id="s", transport="stdio", command="python3 -c pass")
        handler = Handler({"id": "s"}, self.app)
        toolkit.delete_mcp_server(handler, "/api/mcp/delete")
        self.service.disconnect.assert_called_once_with("s")
        self.assertEqual(registry.load(), {})

    def test_delete_reports_that_it_closed_the_session(self):
        self.add(id="s", transport="stdio", command="python3 -c pass")
        handler = Handler({"id": "s"}, self.app)
        toolkit.delete_mcp_server(handler, "/api/mcp/delete")
        self.assertTrue(handler.sent["session_closed"])

    def test_delete_keeps_a_way_back(self):
        self.add(id="s", transport="stdio", command="python3 -c pass")
        handler = Handler({"id": "s"}, self.app)
        toolkit.delete_mcp_server(handler, "/api/mcp/delete")
        self.assertTrue(Path(handler.sent["backup"]).is_file())
        registry.rollback("s")
        self.assertIn("s", registry.load())

    def test_deleting_an_unknown_server_is_404(self):
        handler = Handler({"id": "ghost"}, self.app)
        with self.assertRaises(NotFound):
            toolkit.delete_mcp_server(handler, "/api/mcp/delete")

    def test_delete_without_an_id_is_400(self):
        with self.assertRaises(BadRequest):
            toolkit.delete_mcp_server(Handler({}, self.app), "/api/mcp")


class UpdateRouteTests(RouteCase):
    def test_update_changes_the_entry_and_closes_the_old_session(self):
        self.add(id="s", transport="stdio", command="python3 -c one")
        handler = Handler({"id": "s", "command": "python3 -c two"}, self.app)
        toolkit.post_mcp_update(handler, "/api/mcp/update")
        self.assertEqual(registry.load()["s"]["command"], ["python3", "-c", "two"])
        self.service.disconnect.assert_called_once_with("s")

    def test_update_says_what_changed(self):
        self.add(id="s", transport="stdio", command="python3 -c one")
        handler = Handler({"id": "s", "command": "python3 -c two"}, self.app)
        toolkit.post_mcp_update(handler, "/api/mcp/update")
        self.assertIn("command", handler.sent["changed"])

    def test_an_unchanged_update_says_so_rather_than_pretending(self):
        self.add(id="s", transport="stdio", command="python3 -c same")
        handler = Handler({"id": "s", "command": "python3 -c same"}, self.app)
        toolkit.post_mcp_update(handler, "/api/mcp/update")
        self.assertIn("note", handler.sent)

    def test_update_of_an_unknown_server_is_404_not_a_create(self):
        handler = Handler({"id": "ghost", "command": "python3 -c pass"}, self.app)
        with self.assertRaises(NotFound):
            toolkit.post_mcp_update(handler, "/api/mcp/update")
        self.assertEqual(registry.load(), {})

    def test_update_without_an_id_is_400(self):
        with self.assertRaises(BadRequest):
            toolkit.post_mcp_update(Handler({"command": "x"}, self.app),
                                    "/api/mcp/update")

    def test_update_with_nothing_to_change_is_400(self):
        self.add(id="s", transport="stdio", command="python3 -c one")
        with self.assertRaises(BadRequest):
            toolkit.post_mcp_update(Handler({"id": "s"}, self.app), "/api/mcp/update")

    def test_a_bad_command_is_400_and_leaves_the_entry_alone(self):
        self.add(id="s", transport="stdio", command="python3 -c one")
        with self.assertRaises(BadRequest):
            toolkit.post_mcp_update(Handler({"id": "s", "transport": "carrier-pigeon"},
                                            self.app), "/api/mcp/update")
        self.assertEqual(registry.load()["s"]["command"], ["python3", "-c", "one"])


class RollbackRouteTests(RouteCase):
    def test_rollback_restores_after_an_update(self):
        self.add(id="s", transport="stdio", command="python3 -c one")
        registry.update("s", {"command": "python3 -c two"})
        handler = Handler({"id": "s"}, self.app)
        toolkit.post_mcp_rollback(handler, "/api/mcp/rollback")
        self.assertEqual(registry.load()["s"]["command"], ["python3", "-c", "one"])

    def test_rollback_without_a_previous_version_is_404(self):
        with self.assertRaises(NotFound):
            toolkit.post_mcp_rollback(Handler({"id": "s"}, self.app), "/api/mcp/rollback")

    def test_rollback_refuses_extra_fields(self):
        with self.assertRaises(BadRequest):
            toolkit.post_mcp_rollback(Handler({"id": "s", "force": True}, self.app),
                                      "/api/mcp/rollback")


class HealthRouteTests(RouteCase):
    def test_health_reports_each_stored_entry(self):
        self.add(id="ok", transport="stdio", command="sh -c true")
        self.add(id="bad", transport="stdio", command="/nonexistent/x")
        handler = Handler({}, self.app)
        toolkit.get_mcp_health(handler, "/api/mcp/health")
        rows = {row["id"]: row for row in handler.sent["servers"]}
        self.assertTrue(rows["ok"]["ok"])
        self.assertFalse(rows["bad"]["ok"])
        self.assertTrue(rows["ok"]["configured"])

    def test_health_covers_presets_that_are_not_installed_yet(self):
        """The panel lists presets; a report covering only the config file would
        be silent about the row the operator is looking at."""
        handler = Handler({}, self.app)
        toolkit.get_mcp_health(handler, "/api/mcp/health")
        rows = {row["id"]: row for row in handler.sent["servers"]}
        self.assertTrue(rows, "presets must appear even with an empty config")
        self.assertTrue(all(row["configured"] is False for row in rows.values()))

    def test_health_needs_no_service(self):
        """It is a pure read of the config; it must not depend on the MCP
        service being up, or the panel reports nothing when things are wrong."""
        handler = Handler({}, MagicMock(mcp=None))
        toolkit.get_mcp_health(handler, "/api/mcp/health")
        self.assertEqual(handler.sent["total"], len(handler.sent["servers"]))


if __name__ == "__main__":
    unittest.main()
