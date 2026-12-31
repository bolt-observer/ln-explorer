import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from explorer.app import create_app
from explorer.config import Settings
from explorer.store import Store
from explorer.tests.test_api import PUB_A, PUB_B, sample_graph

UNKNOWN = "02" + "ff" * 32
SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


class SeoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(str(Path(self.tmp.name) / "explorer.sqlite"))
        self.store.open()
        self.store.install_graph(sample_graph(), "test", "fixture")
        self.store.recompute_metrics(samples=3)
        self.client = self.make_client()

    def make_client(self, **overrides):
        import dataclasses

        settings = dataclasses.replace(
            Settings(
                data_dir=self.tmp.name,
                mempool_api="",
                disable_refresh=True,
                web_dir=str(Path(__file__).resolve().parents[2] / "web"),
                refresh_seconds=0,
            ),
            **overrides,
        )
        return create_app(settings, store=self.store, start_background=False).test_client()

    def test_robots(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.mimetype.startswith("text/plain"))
        body = response.get_data(as_text=True)
        self.assertIn("User-agent: *\n", body)
        self.assertIn("Allow: /\n", body)
        self.assertIn("Sitemap: https://bolt.observer/sitemap.xml\n", body)

    def test_sitemap(self):
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("xml", response.mimetype)
        root = ET.fromstring(response.data)
        locs = [el.text for el in root.findall("sm:url/sm:loc", SITEMAP_NS)]
        for path in ("/", "/nodes", "/rankings", "/stats"):
            self.assertIn("https://bolt.observer" + path, locs)
        self.assertIn(f"https://bolt.observer/node/{PUB_A}", locs)
        self.assertIn(f"https://bolt.observer/node/{PUB_B}", locs)
        self.assertTrue(all(loc.startswith("https://bolt.observer/") for loc in locs))

    def test_canonical_origin_is_configurable(self):
        client = self.make_client(canonical_origin="https://example.test/")
        self.assertIn(
            "Sitemap: https://example.test/sitemap.xml",
            client.get("/robots.txt").get_data(as_text=True),
        )
        html = client.get("/nodes").get_data(as_text=True)
        self.assertIn('<link rel="canonical" href="https://example.test/nodes" />', html)

    def test_canonical_and_links_in_raw_html(self):
        cases = {
            "/": "https://bolt.observer/",
            "/nodes": "https://bolt.observer/nodes",
            "/nodes/": "https://bolt.observer/nodes",
            "/stats?range=30d": "https://bolt.observer/stats",
            f"/node/{PUB_A.upper()}": f"https://bolt.observer/node/{PUB_A}",
            "/channel/0x0x100": "https://bolt.observer/channel/100",
        }
        for path, canonical in cases.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertEqual(html.count('rel="canonical"'), 1)
                self.assertIn(f'<link rel="canonical" href="{canonical}" />', html)
                for href in ("/", "/nodes", "/rankings", "/stats"):
                    self.assertIn(f'<a href="https://bolt.observer{href}">', html)
                self.assertIn('id="view"', html)
                self.assertIn('src="/static/app.js"', html)

    def test_home_links_top_nodes(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn(f'<a href="https://bolt.observer/node/{PUB_A}">Alpha</a>', html)

    def test_titles(self):
        node = self.client.get(f"/node/{PUB_A}").get_data(as_text=True)
        self.assertIn("<title>Alpha · Lightning node · bolt.observer</title>", node)
        self.assertIn(PUB_A, node.split('name="description"')[1].split(">")[0])
        channel = self.client.get("/channel/100").get_data(as_text=True)
        self.assertIn("<title>Channel 0x0x100 · bolt.observer</title>", channel)
        stats = self.client.get("/stats").get_data(as_text=True)
        self.assertIn("<title>Network stats · bolt.observer</title>", stats)
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("<title>bolt.observer — Lightning Network explorer</title>", home)

    def test_plausible_still_injected(self):
        src = "https://analytics.example.org/js/pa-ZAEnhs3fPiuWt2fJQS5S9.js"
        client = self.make_client(plausible_src=src)
        html = client.get("/nodes").get_data(as_text=True)
        self.assertIn(f'<script async src="{src}"></script>', html)
        self.assertIn("plausible.init()", html)
        self.assertNotIn("<!--PLAUSIBLE-->", html)

    def test_missing_pages_are_404_with_spa_body(self):
        for path in (
            "/node/notakey",
            f"/node/{UNKNOWN}",
            "/node",
            f"/node/{PUB_A}/extra",
            "/channel/notachannel",
            "/channel/999999",
            "/channel",
            "/nodes/extra",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404, path)
                html = response.get_data(as_text=True)
                self.assertIn('src="/static/app.js"', html)
                self.assertIn('id="view"', html)
                self.assertNotIn('rel="canonical"', html)
                self.assertIn('content="noindex"', html)

    def test_valid_pages_stay_200(self):
        for path in ("/", "/nodes", "/rankings", "/stats", "/search", "/route",
                     f"/node/{PUB_A}", f"/node/{PUB_A.upper()}", "/channel/100",
                     "/channel/0x0x100"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)
        self.assertEqual(self.client.get("/no-such-page").status_code, 404)

    def test_api_404_unchanged(self):
        missing = self.client.get("/api/nodes/" + UNKNOWN)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.get_json(), {"error": "node not found"})
        bad = self.client.get("/api/nodes/not-a-key")
        self.assertEqual(bad.status_code, 400)
        channel = self.client.get("/api/channels/999999")
        self.assertEqual(channel.status_code, 404)
        self.assertEqual(channel.get_json(), {"error": "channel not found"})
        unknown = self.client.get("/api/does-not-exist")
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(unknown.get_json(), {"error": "not found"})

    def test_www_redirects_to_apex(self):
        for base in ("https://www.bolt.observer", "https://bolt.observer"):
            with self.subTest(base=base):
                headers = {} if "www" in base else {"X-Forwarded-Host": "www.bolt.observer"}
                response = self.client.get(
                    "/nodes?sort=capacity&dir=desc", base_url=base, headers=headers
                )
                self.assertEqual(response.status_code, 301)
                self.assertEqual(
                    response.headers["Location"],
                    "https://bolt.observer/nodes?sort=capacity&dir=desc",
                )
        robots = self.client.get("/robots.txt", base_url="http://www.bolt.observer")
        self.assertEqual(robots.status_code, 301)
        self.assertEqual(robots.headers["Location"], "https://bolt.observer/robots.txt")
        port = self.client.get("/", base_url="https://bolt.observer",
                               headers={"X-Forwarded-Host": "WWW.bolt.observer:443"})
        self.assertEqual(port.status_code, 301)

    def test_other_hosts_are_not_redirected(self):
        for base, headers in (
            ("https://bolt.observer", {}),
            ("https://bolt.observer", {"X-Forwarded-Host": "bolt.observer"}),
            ("https://bolt-explorer.exe.xyz", {"X-Forwarded-Host": "bolt-explorer.exe.xyz"}),
            ("http://localhost:8000", {}),
            ("http://127.0.0.1:8000", {}),
        ):
            with self.subTest(base=base, headers=headers):
                self.assertEqual(self.client.get("/", base_url=base, headers=headers).status_code, 200)

    def test_health_check_not_redirected(self):
        response = self.client.get(
            "/api/health", base_url="http://127.0.0.1:8000",
            headers={"X-Forwarded-Host": "www.bolt.observer"},
        )
        self.assertEqual(response.status_code, 200)
