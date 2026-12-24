"""Reading podcast feeds, including damaged downloads.

Run: uv run python -m unittest discover tests
"""
import gzip
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ.setdefault("MONOLISTEN_DATA", tempfile.mkdtemp())

import httpx  # noqa: E402

from monolisten import sources  # noqa: E402

ITEMS = "".join(
    f'<item><title>Episode {i}</title><guid>ep-{i}</guid><description>Notes {i * 7919}</description>'
    f'<enclosure url="https://example.com/{i}.mp3" type="audio/mpeg" length="1"/></item>'
    for i in range(200))
FEED = ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>Café Show</title>{ITEMS}</channel></rss>").encode()
GOOD = gzip.compress(FEED)
# Damaged inside the compressed data ("Error -3 while decompressing data").
BROKEN = GOOD[:10] + b"\xff" * 40 + GOOD[50:]
# Decompresses, but the checksum at the end doesn't match.
BAD_CHECKSUM = GOOD[:-8] + b"\0" * 8


class Feeds(unittest.TestCase):
    def setUp(self):
        test = self
        self.status, self.gzipped, self.asked = 200, GOOD, []

        class Host(BaseHTTPRequestHandler):
            def do_GET(self):
                accepts = self.headers.get("Accept-Encoding", "")
                test.asked.append(accepts)
                body = test.gzipped if "gzip" in accepts else FEED
                self.send_response(test.status)
                self.send_header("Content-Type", "application/xml; charset=utf-8")
                if "gzip" in accepts:
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        host = HTTPServer(("127.0.0.1", 0), Host)
        threading.Thread(target=host.serve_forever, daemon=True).start()
        self.addCleanup(host.server_close)
        self.addCleanup(host.shutdown)
        self.url = f"http://127.0.0.1:{host.server_port}/feed"

    def check_show(self):
        show = sources.podcast_show(self.url)
        self.assertEqual(show.title, "Café Show")
        # Bare ids are resolved against the feed's address; changing that would make
        # episodes the server already knows look new.
        self.assertEqual([e.guid for e in show.episodes],
                         [self.url.replace("/feed", f"/ep-{i}") for i in range(200)])

    def test_good_feed_is_fetched_once_compressed(self):
        self.check_show()
        self.assertEqual(self.asked, ["gzip, deflate"])

    def test_damaged_gzip_falls_back_to_uncompressed(self):
        for name, body in (("broken data", BROKEN), ("bad checksum", BAD_CHECKSUM)):
            with self.subTest(name):
                self.gzipped, self.asked = body, []
                with self.assertLogs("monolisten", "WARNING"):
                    self.check_show()
                self.assertEqual(self.asked, ["gzip, deflate", "identity"])

    def test_http_error_is_reported_as_itself(self):
        self.status = 503
        with self.assertRaisesRegex(httpx.HTTPStatusError, "503"):
            sources.podcast_show(self.url)


if __name__ == "__main__":
    unittest.main()
