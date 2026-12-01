import io
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge.tunnel.providers import CloudflaredProvider


class TunnelUrlDetectionTests(unittest.TestCase):
    """Only the URL Cloudflare prints AFTER the creation line is accepted."""

    def _provider(self, text):
        provider = CloudflaredProvider()
        provider._stream(Mock(stdout=io.StringIO(text)))
        return provider

    def test_api_endpoint_in_request_error_is_not_treated_as_tunnel(self):
        provider = self._provider(
            "failed to request quick Tunnel: Post https://api.trycloudflare.com/tunnel: timeout\n"
        )
        self.assertIsNone(provider.url)
        self.assertFalse(provider._ready.is_set())

    def test_only_url_after_creation_message_is_accepted(self):
        provider = self._provider(
            "INF Requesting new quick Tunnel on trycloudflare.com...\n"
            "INF | Your quick Tunnel has been created! Visit it at:\n"
            "INF | https://sample-123.trycloudflare.com |\n"
        )
        self.assertTrue(provider._ready.is_set())
        self.assertEqual(provider.url, "https://sample-123.trycloudflare.com")

    def test_hostname_before_creation_message_is_not_accepted(self):
        provider = self._provider(
            "https://sample-123.trycloudflare.com\n"
            "INF Requesting new quick Tunnel on trycloudflare.com...\n"
        )
        self.assertIsNone(provider.url)
        self.assertFalse(provider._ready.is_set())


if __name__ == "__main__":
    unittest.main()
