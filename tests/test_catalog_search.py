"""The MCP store search: relevant servers first, not the registry's alphabet.

The registry matches a case-insensitive substring of the *name* and nothing
else, sorted by name. Names look like `io.github.<owner>/<repo>`, so a search
for "github" matched nearly the whole registry and the panel showed the first
twenty alphabetically; a search for two words ("postgres database") matched
nothing, because no name contains the phrase. The fake registry below behaves
the same way, so these tests fail on the old single-request search.
"""
import json
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nerveforge.toolkit import catalog  # noqa: E402


def server(name, description="", title=None, remote=True):
    record = {"name": name, "version": "1.0.0", "description": description}
    if title:
        record["title"] = title
    if remote:
        slug = name.replace("/", "-").replace(".", "-")
        record["remotes"] = [{"type": "streamable-http", "url": f"https://{slug}.example/mcp"}]
    return {"server": record,
            "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True}}}


#: Forty unrelated servers that all live under io.github, sorted before the
#: ones a person searching for GitHub wants.
FILLER = [server(f"io.github.aaa{i:02d}/thing-{i}", "Does something unrelated.")
          for i in range(40)]
REGISTRY = FILLER + [
    server("io.github.github/github-mcp-server",
           "GitHub's official MCP server: issues, pull requests and code search.",
           title="GitHub"),
    server("io.github.someone/gh-helper", "Small helper for GitHub notifications."),
    server("io.github.dbtools/postgres-mcp", "Query a PostgreSQL database with read-only SQL."),
    server("io.github.acme/database-tools", "Generic helpers for SQL servers."),
    server("io.github.modelcontextprotocol/filesystem",
           "Read and write files in allowed directories.", title="Filesystem"),
    server("com.slack/slack-mcp", "Post and read Slack messages.", title="Slack"),
    server("io.github.zed/zzz-browser", "Drive a headless browser."),
]


class FakeRegistry:
    """`GET /v0.1/servers` with the real search semantics and cursors."""

    def __init__(self, records, page_cap=100, fail_on=()):
        self.records = sorted(records, key=lambda r: r["server"]["name"])
        self.page_cap = page_cap
        self.fail_on = set(fail_on)
        self.queries = []

    def __call__(self, request, timeout=None):
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request.full_url).query))
        term = params.get("search", "")
        self.queries.append(term)
        if term in self.fail_on:
            raise OSError("no route to host")
        rows = [r for r in self.records if term.lower() in r["server"]["name"].lower()]
        start = int(params.get("cursor") or 0)
        size = min(int(params.get("limit", 30)), self.page_cap)
        page = rows[start:start + size]
        nxt = str(start + size) if start + size < len(rows) else None
        body = json.dumps({"servers": page, "metadata": {"nextCursor": nxt, "count": len(page)}})
        answer = mock.MagicMock()
        answer.__enter__.return_value = answer
        answer.read.return_value = body.encode()
        return answer


class FindTests(unittest.TestCase):
    def setUp(self):
        catalog.clear_cache()
        self.addCleanup(catalog.clear_cache)

    def find(self, query, registry=None, **kwargs):
        registry = registry or FakeRegistry(REGISTRY)
        with mock.patch.object(catalog.urllib.request, "urlopen", side_effect=registry):
            entries, error = catalog.find(query, **kwargs)
        self.registry = registry
        return [entry.name for entry in entries], error

    def test_github_finds_github_servers_not_everything_hosted_there(self):
        names, error = self.find("github")
        self.assertEqual(error, "")
        self.assertEqual(names[0], "io.github.github/github-mcp-server")
        self.assertIn("io.github.someone/gh-helper", names)   # by its description
        self.assertFalse([n for n in names if "/thing-" in n], names)

    def test_two_words_are_searched_one_by_one(self):
        names, _ = self.find("postgres database")
        self.assertEqual(names[0], "io.github.dbtools/postgres-mcp")
        # The other database server matches one word of two, so it comes after.
        self.assertIn("io.github.acme/database-tools", names)
        self.assertLess(names.index("io.github.dbtools/postgres-mcp"),
                        names.index("io.github.acme/database-tools"))
        # The phrase as one string is in no name, which is all the old single
        # request ever asked for.
        self.assertIn("postgres", self.registry.queries)
        self.assertIn("database", self.registry.queries)

    def test_stop_words_do_not_pull_in_every_server(self):
        names, _ = self.find("mcp server for slack")
        self.assertEqual(names, ["com.slack/slack-mcp"])
        self.assertNotIn("mcp", self.registry.queries)

    def test_a_russian_query_finds_the_english_entry(self):
        names, _ = self.find("файлы")
        self.assertEqual(names[0], "io.github.modelcontextprotocol/filesystem")
        names, _ = self.find("браузер")
        self.assertEqual(names, ["io.github.zed/zzz-browser"])

    def test_a_match_beyond_the_first_page_is_found(self):
        registry = FakeRegistry(REGISTRY, page_cap=20)
        names, _ = self.find("github", registry=registry)
        self.assertEqual(names[0], "io.github.github/github-mcp-server")

    def test_nothing_relevant_is_an_empty_list_not_filler(self):
        names, error = self.find("kubernetes")
        self.assertEqual((names, error), ([], ""))

    def test_one_failed_request_still_returns_the_rest(self):
        registry = FakeRegistry(REGISTRY, fail_on={"/postgres"})
        names, error = self.find("postgres", registry=registry)
        self.assertEqual(error, "")
        self.assertEqual(names, ["io.github.dbtools/postgres-mcp"])

    def test_no_network_at_all_is_reported(self):
        with mock.patch.object(catalog.urllib.request, "urlopen", side_effect=OSError("down")):
            entries, error = catalog.find("github")
        self.assertEqual(entries, [])
        self.assertIn("registry unavailable", error)

    def test_the_limit_is_kept(self):
        names, _ = self.find("github", limit=1)
        self.assertEqual(names, ["io.github.github/github-mcp-server"])

    def test_an_empty_query_lists_the_registry(self):
        names, _ = self.find("", limit=5)
        self.assertEqual(len(names), 5)


class RelevanceTests(unittest.TestCase):
    def entry(self, name, title="", description=""):
        return catalog.CatalogEntry(name=name, title=title or name.split("/")[-1],
                                    description=description, version="1", transport="http")

    def test_the_hosting_prefix_counts_for_nothing(self):
        self.assertEqual(catalog.relevance(self.entry("io.github.aaa/thing"), ["github"]), (0, 0))

    def test_the_vendors_own_server_beats_a_mention(self):
        own = catalog.relevance(self.entry("io.github.github/github-mcp-server"), ["github"])
        mention = catalog.relevance(self.entry("io.github.x/helper", description="uses GitHub"),
                                    ["github"])
        self.assertGreater(own[1], mention[1])

    def test_terms_drop_stop_words_and_translate(self):
        self.assertEqual(catalog.query_terms("MCP server for Postgres"), ["postgres"])
        self.assertEqual(catalog.query_terms("база данных"), ["database"])
        self.assertEqual(catalog.query_terms("mcp"), ["mcp"])
        self.assertEqual(catalog.query_terms("гитхаб"), ["github"])
        self.assertEqual(catalog.query_terms("картинки"), ["image"])
        self.assertLessEqual(len(catalog.query_terms("a b1 c2 d3 e4 f5 g6")), catalog.MAX_TERMS)


if __name__ == "__main__":
    unittest.main()
