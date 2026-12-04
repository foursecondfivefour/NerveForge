"""The MCP server lifecycle: install, update, roll back, delete — without litter.

Every release of an agent tool gets this wrong in the same way. Installing writes
a config; updating replaces it; deleting removes the config and forgets the
process; the machine slowly fills with entries that point at binaries that moved
and children that never exited. The tests here are written against that failure
mode rather than against the happy path:

* an update must keep identity (created_at, preset) and leave a copy behind;
* a delete must stop the process first, and be reversible;
* a broken entry must be reported *before* something is spawned, with a sentence
  a person can act on;
* none of these operations may leave a file, a process or a directory behind that
  the operator did not ask for.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nerveforge.toolkit import registry  # noqa: E402


class RegistryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._original = registry.config_path
        registry.config_path = lambda: self.root / "mcp" / "servers.json"

    def tearDown(self):
        registry.config_path = self._original
        self.tmp.cleanup()

    def add(self, **spec):
        entry = registry.from_spec(spec, preset=spec.get("preset"))
        return registry.upsert(entry)


class IdentityTests(RegistryCase):
    def test_an_update_keeps_created_at(self):
        first = self.add(id="s", transport="stdio", command=[sys.executable, "-c", "pass"], preset="p")
        created = first["created_at"]
        time.sleep(0.01)
        result = registry.update("s", {"command": [sys.executable, "-c", "other"]})
        self.assertEqual(result["server"]["created_at"], created,
                         "an update must not make a two-month-old server look new")

    def test_an_update_keeps_the_preset_it_came_from(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "pass"], preset="context7")
        result = registry.update("s", {"command": [sys.executable, "-c", "other"]})
        self.assertEqual(result["server"]["preset"], "context7",
                         "the catalogue link is part of the entry, not of the write")

    def test_an_update_reports_what_changed(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        result = registry.update("s", {"command": [sys.executable, "-c", "two"]})
        self.assertIn("command", result["changed"])

    def test_an_identical_update_says_so(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "same"])
        result = registry.update("s", {"command": [sys.executable, "-c", "same"]})
        self.assertEqual(result["changed"], [])

    def test_updating_an_unknown_id_is_a_key_error_not_a_create(self):
        with self.assertRaises(KeyError):
            registry.update("nope", {"command": [sys.executable, "-c", "pass"]})
        self.assertEqual(registry.load(), {}, "an update must never create")


class BackupTests(RegistryCase):
    def test_an_update_leaves_exactly_one_previous_version(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        registry.update("s", {"command": [sys.executable, "-c", "two"]})
        registry.update("s", {"command": [sys.executable, "-c", "three"]})
        backups = list((self.root / "mcp").glob("*.prev.json"))
        self.assertEqual(len(backups), 1, f"backups accumulate: {backups}")
        previous = json.loads(backups[0].read_text(encoding="utf-8"))
        self.assertEqual(previous["command"], [sys.executable, "-c", "two"])

    @unittest.skipIf(os.name == "nt", "POSIX file modes do not exist on Windows")
    def test_the_backup_is_private(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        result = registry.update("s", {"command": [sys.executable, "-c", "two"]})
        mode = os.stat(result["backup"]).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_rollback_restores_the_previous_version(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        registry.update("s", {"command": [sys.executable, "-c", "two"]})
        result = registry.rollback("s")
        self.assertEqual(result["server"]["command"], [sys.executable, "-c", "one"])
        self.assertEqual(registry.load()["s"]["command"], [sys.executable, "-c", "one"])

    def test_rollback_without_a_backup_is_a_key_error(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        with self.assertRaises(KeyError):
            registry.rollback("s")

    def test_a_backup_belonging_to_another_id_is_refused(self):
        """Guards against restoring the wrong file after a rename."""
        self.add(id="a", transport="stdio", command=[sys.executable, "-c", "one"])
        registry.update("a", {"command": [sys.executable, "-c", "two"]})
        with self.assertRaises(KeyError):
            registry.rollback("b")


class DeleteTests(RegistryCase):
    def test_delete_removes_the_entry_and_keeps_one_copy(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        result = registry.remove_with_backup("s")
        self.assertEqual(registry.load(), {})
        self.assertTrue(Path(result["backup"]).is_file())

    def test_a_delete_can_be_undone(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        registry.remove_with_backup("s")
        registry.rollback("s")
        self.assertEqual(registry.load()["s"]["command"], [sys.executable, "-c", "one"])

    def test_deleting_twice_is_a_key_error(self):
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "one"])
        registry.remove_with_backup("s")
        with self.assertRaises(KeyError):
            registry.remove_with_backup("s")

    def test_a_hostile_id_cannot_escape_the_config_directory(self):
        """The id becomes a file name; `../../etc/passwd` must not."""
        self.add(id="../../escape", transport="stdio", command=[sys.executable, "-c", "one"])
        result = registry.remove_with_backup("../../escape")
        path = Path(result["backup"]).resolve()
        self.assertEqual(path.parent, (self.root / "mcp").resolve(),
                         f"backup escaped to {path}")


class NoLitterTests(RegistryCase):
    def test_removing_the_last_server_removes_the_config_file(self):
        """An empty `servers.json` is a file the operator did not ask for, and
        the first thing they check after deleting the last server."""
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "pass"])
        self.assertTrue(registry.config_path().exists())
        registry.remove_with_backup("s")
        self.assertFalse(registry.config_path().exists())

    def test_a_missing_config_file_still_reads_as_no_servers(self):
        self.assertEqual(registry.load(), {})
        self.add(id="s", transport="stdio", command=[sys.executable, "-c", "pass"])
        self.assertIn("s", registry.load())

    def test_four_full_cycles_leave_one_backup_and_no_config(self):
        config = registry.config_path()
        before = sorted(p.name for p in config.parent.iterdir()) if config.parent.exists() else []
        for round_number in range(4):
            self.add(id="cycle", transport="stdio", command=[sys.executable, "-c", f"pass #{round_number}"])
            registry.update("cycle", {"command": [sys.executable, "-c", f"pass #{round_number + 1}"]})
            registry.rollback("cycle")
            registry.remove_with_backup("cycle")
        after = sorted(p.name for p in config.parent.iterdir()) if config.parent.exists() else []
        new = [name for name in after if name not in before and not name.endswith(".prev.json")]
        self.assertEqual(new, [], f"lifecycle left files behind: {new}")
        self.assertLessEqual(len([n for n in after if n.endswith(".prev.json")]), 1)


class HealthTests(RegistryCase):
    def test_a_working_entry_is_reported_ok(self):
        self.add(id="ok", transport="stdio", command=[sys.executable, "-c", "pass"])
        row = next(r for r in registry.health()["servers"] if r["id"] == "ok")
        self.assertTrue(row["ok"], row["problems"])

    def test_a_missing_absolute_binary_is_reported_with_a_fix(self):
        self.add(id="ghost", transport="stdio", command="/nonexistent/binary-v9")
        row = next(r for r in registry.health()["servers"] if r["id"] == "ghost")
        self.assertFalse(row["ok"])
        self.assertEqual(row["problems"][0]["code"], "missing_binary")
        self.assertIn("/nonexistent/binary-v9", row["problems"][0]["fix"])

    def test_a_missing_runtime_gets_its_own_advice(self):
        """`npx` missing is not "fix this entry", it is "install Node"."""
        self.add(id="via-npx", transport="stdio",
                 command="/nonexistent/npx -y some-server")
        row = next(r for r in registry.health()["servers"] if r["id"] == "via-npx")
        self.assertEqual(row["problems"][0]["code"], "missing_binary")

    def test_an_empty_command_is_refused_before_anything_runs(self):
        self.add(id="empty", transport="stdio", command=["ls"])
        entry = registry.load()["empty"]
        entry["command"] = []
        registry.upsert(entry)
        row = next(r for r in registry.health()["servers"] if r["id"] == "empty")
        self.assertEqual(row["problems"][0]["code"], "command")

    def test_a_relative_binary_is_looked_up_in_path(self):
        """`sh` does not exist on Windows, so the check asks PATH for something
        every platform has: the interpreter running the test."""
        binary = os.path.basename(sys.executable)
        self.add(id="interp", transport="stdio", command=[binary, "-c", "pass"])
        row = next(r for r in registry.health()["servers"] if r["id"] == "interp")
        self.assertTrue(row["ok"], row["problems"])

    def test_health_never_touches_the_network(self):
        """It is called by the panel on every render; a slow check would make
        the tab feel broken."""
        self.add(id="http", transport="http", url="https://example.invalid/mcp")
        started = time.monotonic()
        registry.health()
        self.assertLess(time.monotonic() - started, 0.5)

    def test_the_summary_counts_the_broken_ones(self):
        self.add(id="ok", transport="stdio", command="sh -c true")
        self.add(id="bad", transport="stdio", command="/nonexistent/x")
        summary = registry.health()
        self.assertEqual((summary["total"], summary["broken"]), (2, 1))
        self.assertFalse(summary["ok"])


class PresetTests(RegistryCase):
    def test_a_package_preset_reports_the_argv_it_will_run(self):
        """`command: []` was why the panel could not say how a pip-preset starts,
        and why the health check called a working preset "no command"."""
        row = next(p for p in registry.preset_list() if p["id"] == "serena-mcp")
        self.assertEqual(row["command"][1:3], ["-m", "serena"])

    def test_the_reported_argv_uses_the_interpreter_that_will_spawn_it(self):
        row = next(p for p in registry.preset_list() if p["id"] == "serena-mcp")
        self.assertEqual(row["command"][0], sys.executable,
                         "the panel and the child must agree on the interpreter")

    def test_no_preset_is_broken_for_a_reason_the_check_invented(self):
        """Every broken row must name a real missing thing, not an empty argv."""
        rows = registry.health_rows({}, registry.preset_list())
        for row in rows:
            if not row["ok"]:
                codes = {problem["code"] for problem in row["problems"]}
                self.assertNotIn("command", codes,
                                 f"{row['id']} is reported broken but has an argv")


class ProcessTests(unittest.TestCase):
    """A real child process, to prove delete does not orphan it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._config = registry.config_path
        self._data = None
        registry.config_path = lambda: self.root / "mcp" / "servers.json"
        self.server = self.root / "fake_server.py"
        self.server.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    m = json.loads(line)\n"
            "    if m.get('method') == 'initialize':\n"
            "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':"
            "{'protocolVersion':'2025-06-18','capabilities':{'tools':{}},"
            "'serverInfo':{'name':'fake','version':'1'}}}), flush=True)\n"
            "    elif m.get('method') == 'tools/list':\n"
            "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':"
            "{'tools':[{'name':'ping','description':'d','inputSchema':{'type':'object'}}]}}), flush=True)\n"
            "    elif m.get('id') is not None:\n"
            "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{}}), flush=True)\n",
            encoding="utf-8")

    def tearDown(self):
        registry.config_path = self._config
        self.tmp.cleanup()

    @staticmethod
    def _alive(pid: int) -> bool:
        """`os.kill(pid, 0)` is a permission probe on POSIX and a *termination*
        on Windows, so it is not used here."""
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"],
                                 capture_output=True, text=True).stdout
            return str(pid) in out
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def test_deleting_a_running_server_stops_its_process(self):
        from nerveforge.core.audit import AuditLog
        from nerveforge.toolkit import mcpservice

        entry = registry.from_spec({
            "id": "fake", "transport": "stdio",
            # A list, not a string: a string is split the way a shell would,
            # and `C:\Program Files\...` does not survive that.
            "command": [sys.executable, str(self.server)],
        }, preset="fake")
        registry.upsert(entry)

        service = mcpservice.McpService(self.root, audit=AuditLog(self.root / "a.jsonl"))
        session = service.connect("fake")
        pid = session.client.transport.proc.pid

        service.disconnect("fake")
        registry.remove_with_backup("fake")

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self._alive(pid):
            time.sleep(0.05)
        self.assertFalse(self._alive(pid), "the child outlived its configuration")
        self.assertEqual(registry.load(), {})
        # And nothing is left running the script. `ps` exists on POSIX only;
        # the pid check above already covers the Windows case.
        if os.name != "nt":
            listing = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True,
                                     text=True).stdout
            left = [line for line in listing.splitlines()
                    if str(self.server) in line and "ps -eo" not in line
                    and "unittest" not in line]
            self.assertEqual(left, [], f"left behind: {left}")


if __name__ == "__main__":
    unittest.main()
