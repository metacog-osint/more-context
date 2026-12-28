"""Search engines may index the website: no noindex anywhere, a sitemap and canonical links."""
import json
import unittest
from pathlib import Path

from pipeline import site_feeds

ROOT = Path(__file__).resolve().parents[1]


class Indexing(unittest.TestCase):
    def test_nothing_hides_the_site(self):
        for p in [*(ROOT / "web").glob("*.html"), ROOT / "firebase.json", ROOT / "pipeline" / "site_feeds.py"]:
            self.assertNotIn("noindex", p.read_text(encoding="utf-8").lower(), p.name)
        json.loads((ROOT / "firebase.json").read_text(encoding="utf-8"))

    def test_sitemap_and_canonical(self):
        robots = (ROOT / "web" / "robots.txt").read_text(encoding="utf-8")
        self.assertIn(f"Sitemap: {site_feeds.SITE}/sitemap.xml", robots)
        self.assertNotIn("Disallow", robots)
        sitemap = (ROOT / "web" / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn(f"<loc>{site_feeds.SITE}/</loc>", sitemap)
        home = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'<link rel="canonical" href="{site_feeds.SITE}/">', home)
