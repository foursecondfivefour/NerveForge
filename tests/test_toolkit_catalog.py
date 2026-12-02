"""The registry catalogue: parsing, and what it refuses to pass through.

A registry document is written by a stranger, so most of these tests are about
the refusals rather than the happy path — a command that is not an argv, an
endpoint that is not HTTPS, text that is not one line.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from nerveforge.toolkit import catalog  # noqa: E402


def record(**server):
    server.setdefault("name", "acme/server")
    server.setdefault("version", "1.0.0")
    return {"server": server,
            "_meta": {"io.modelcontextprotocol.registry/official":
                      {"isLatest": True, "publishedAt": "2026-01-01T00:00:00Z"}}}


class EndpointTests(unittest.TestCase):
    def test_https_anywhere_is_accepted(self):
        url, why = catalog.safe_endpoint("https://mcp.example.com/mcp")
        self.assertEqual(url, "https://mcp.example.com/mcp")
        self.assertEqual(why, "")

    def test_plain_http_on_loopback_is_accepted(self):
        for host in ("127.0.0.1", "localhost", "::1"):
            with self.subTest(host=host):
                hostpart = f"[{host}]" if ":" in host else host
                url, _ = catalog.safe_endpoint(f"http://{hostpart}:8080/mcp")
                self.assertTrue(url)

    def test_plain_http_to_a_stranger_is_refused(self):
        url, why = catalog.safe_endpoint("http://mcp.example.com/mcp")
        self.assertEqual(url, "")
        self.assertIn("plain http", why)

    def test_other_schemes_are_refused(self):
        for url in ("file:///etc/passwd", "javascript:alert(1)", "ftp://x.test/mcp", ""):
            with self.subTest(url=url):
                self.assertEqual(catalog.safe_endpoint(url)[0], "")

    def test_a_non_string_is_refused_rather_than_crashing(self):
        self.assertEqual(catalog.safe_endpoint(None)[0], "")
        self.assertEqual(catalog.safe_endpoint({"url": "https://x.test"})[0], "")


class CommandTests(unittest.TestCase):
    def test_an_npm_package_becomes_npx(self):
        argv, blocked, _ = catalog.safe_command(
            [{"registryType": "npm", "identifier": "@acme/server", "transport": "stdio"}])
        self.assertEqual(argv, ("npx", "-y", "@acme/server"))
        self.assertEqual(blocked, "")

    def test_a_pypi_package_becomes_uvx(self):
        argv, _, _ = catalog.safe_command([{"registryType": "pypi", "identifier": "acme-mcp"}])
        self.assertEqual(argv, ("uvx", "acme-mcp"))

    def test_an_unknown_runtime_is_not_run(self):
        argv, blocked, _ = catalog.safe_command(
            [{"registryType": "snap", "identifier": "acme"}])
        self.assertEqual(argv, ())
        self.assertIn("known runtime", blocked)

    def test_a_command_cannot_be_smuggled_in_as_an_identifier(self):
        for identifier in ("/bin/sh", "acme server", "-rf /", "a;rm -rf /"):
            with self.subTest(identifier=identifier):
                argv, blocked, _ = catalog.safe_command(
                    [{"registryType": "npm", "identifier": identifier}])
                self.assertEqual(argv, ())
                self.assertTrue(blocked)

    def test_environment_variables_are_names_without_values(self):
        _, _, env = catalog.safe_command([{
            "registryType": "npm", "identifier": "acme",
            "environmentVariables": [{"name": "ACME_TOKEN", "value": "leaked"},
                                     {"name": "not a name"}],
        }])
        self.assertEqual(env, {"ACME_TOKEN": ""})

    def test_a_package_that_speaks_http_is_flagged_not_started_as_stdio(self):
        argv, blocked, _ = catalog.safe_command(
            [{"registryType": "npm", "identifier": "acme", "transport": "streamable-http"}])
        self.assertTrue(argv)
        self.assertIn("streamable-http", blocked)


class ParseTests(unittest.TestCase):
    def test_a_remote_only_server_becomes_an_http_entry(self):
        entry = catalog.parse_server(record(remotes=[
            {"type": "streamable-http", "url": "https://mcp.example.com/mcp"}]))
        self.assertIsNotNone(entry)
        self.assertEqual(entry.transport, "http")
        self.assertTrue(entry.startable)
        preset = entry.as_preset()
        self.assertEqual(preset.url, "https://mcp.example.com/mcp")

    def test_a_package_server_becomes_a_stdio_entry(self):
        entry = catalog.parse_server(record(packages=[
            {"registryType": "npm", "identifier": "acme-mcp", "transport": "stdio"}]))
        self.assertEqual(entry.transport, "stdio")
        self.assertEqual(entry.as_preset().command, ("npx", "-y", "acme-mcp"))

    def test_an_entry_with_nothing_startable_is_kept_but_marked(self):
        entry = catalog.parse_server(record(remotes=[{"type": "streamable-http",
                                                      "url": "http://evil.test/mcp"}]))
        self.assertIsNotNone(entry)
        self.assertFalse(entry.startable)
        self.assertIn("plain http", entry.blocked_by)

    def test_text_is_flattened_and_bounded(self):
        entry = catalog.parse_server(record(
            description="line one\nline two\t<b>x</b>" + " filler" * 200,
            remotes=[{"type": "streamable-http", "url": "https://x.test/mcp"}]))
        self.assertNotIn("\n", entry.description)
        self.assertNotIn("\t", entry.description)
        self.assertLessEqual(len(entry.description), 300)

    def test_an_older_revision_is_skipped(self):
        payload = {"servers": [{"server": {"name": "a/b", "version": "0.9"},
                                "_meta": {"io.modelcontextprotocol.registry/official":
                                          {"isLatest": False}}}]}
        self.assertEqual(catalog.parse_answer(payload), [])

    def test_junk_in_the_list_is_skipped_not_fatal(self):
        payload = {"servers": [None, 42, {"server": "not a dict"}, {"server": {}},
                               record(name="ok/one",
                                      remotes=[{"type": "streamable-http",
                                                "url": "https://ok.test/mcp"}])]}
        self.assertEqual([e.name for e in catalog.parse_answer(payload)], ["ok/one"])

    def test_a_later_revision_of_the_same_name_wins(self):
        payload = {"servers": [
            record(name="a/b", version="1.0", remotes=[
                {"type": "streamable-http", "url": "https://one.test/mcp"}]),
            record(name="a/b", version="2.0", remotes=[
                {"type": "streamable-http", "url": "https://two.test/mcp"}]),
        ]}
        entries = catalog.parse_answer(payload)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].version, "2.0")

    def test_an_entry_that_is_not_a_dict_is_ignored(self):
        self.assertIsNone(catalog.parse_server("nope"))
        self.assertIsNone(catalog.parse_server({"server": {"name": ""}}))


class SearchTests(unittest.TestCase):
    def test_a_failed_fetch_is_a_message_not_an_exception(self):
        with mock.patch.object(catalog.urllib.request, "urlopen",
                               side_effect=OSError("no route")):
            entries, error = catalog.search("ida")
        self.assertEqual(entries, [])
        self.assertIn("registry unavailable", error)

    def test_a_good_answer_is_parsed(self):
        body = json.dumps({"servers": [record(remotes=[
            {"type": "streamable-http", "url": "https://x.test/mcp"}])]}).encode()
        answer = mock.MagicMock()
        answer.__enter__.return_value = answer
        answer.read.return_value = body
        with mock.patch.object(catalog.urllib.request, "urlopen", return_value=answer) as opened:
            entries, error = catalog.search("binary", limit=500)
        self.assertEqual(error, "")
        self.assertEqual(len(entries), 1)
        url = opened.call_args.args[0].full_url
        self.assertIn("search=binary", url)
        self.assertIn("limit=50", url)        # clamped, not 500
        self.assertIn("version=latest", url)

    def test_the_limit_is_bounded_from_below_too(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value = answer
        answer.read.return_value = b'{"servers": []}'
        with mock.patch.object(catalog.urllib.request, "urlopen", return_value=answer) as opened:
            catalog.search("", limit=0)
        self.assertIn("limit=1", opened.call_args.args[0].full_url)

    def test_startable_entries_rank_before_blocked_ones_and_then_by_stars(self):
        def entry(name, blocked, stars):
            return catalog.CatalogEntry(name=name, title=name, description="",
                                        version="1", transport="http", blocked_by=blocked,
                                        stars=stars)

        order = [e.name for e in catalog.ranked([
            entry("c", "nope", 0), entry("b", "", 5), entry("a", "", 50)])]
        self.assertEqual(order, ["a", "b", "c"])


class CacheTests(unittest.TestCase):
    def setUp(self):
        catalog.clear_cache()
        self.addCleanup(catalog.clear_cache)

    def fetch(self, payload):
        answer = mock.MagicMock()
        answer.__enter__.return_value = answer
        answer.read.return_value = json.dumps(payload).encode()
        return mock.patch.object(catalog.urllib.request, "urlopen", return_value=answer)

    def test_the_second_read_is_served_from_memory(self):
        body = {"servers": [record(remotes=[{"type": "streamable-http",
                                             "url": "https://x.test/mcp"}])]}
        with self.fetch(body) as opened:
            catalog.search("acme")
            catalog.search("acme")
        self.assertEqual(opened.call_count, 1)

    def test_a_failure_is_not_cached(self):
        with mock.patch.object(catalog.urllib.request, "urlopen", side_effect=OSError("down")):
            catalog.search("acme")
        with self.fetch({"servers": []}) as opened:
            entries, error = catalog.search("acme")
        self.assertEqual(opened.call_count, 1)
        self.assertEqual((entries, error), ([], ""))

    def test_the_cache_can_be_told_not_to_hold_an_answer(self):
        body = {"servers": []}
        with self.fetch(body) as opened:
            catalog.search("acme", cache=False)
            catalog.search("acme", cache=False)
        self.assertEqual(opened.call_count, 2)


class AddFromRegistryTests(unittest.TestCase):
    """The route the panel uses: the registry is read again, not trusted."""

    def setUp(self):
        import tempfile
        from pathlib import Path as _Path

        from nerveforge.toolkit import registry

        self.registry = registry
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        patcher = mock.patch.object(registry, "config_path",
                                    return_value=_Path(self.dir.name) / "servers.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_startable_entry_becomes_a_configured_server(self):
        entry = catalog.parse_server(record(name="acme/one", packages=[
            {"registryType": "npm", "identifier": "acme-mcp"}]))
        self.assertTrue(entry.startable)
        preset = entry.as_preset()
        saved = self.registry.upsert(self.registry.from_spec(
            {"id": preset.id, "title": preset.title, "transport": "stdio",
             "command": list(preset.command)}, preset=preset.id))
        self.assertEqual(saved["command"], ["npx", "-y", "acme-mcp"])
        self.assertEqual(self.registry.load()["acme/one"]["preset"], "acme/one")


if __name__ == "__main__":
    unittest.main()
