"""Subscribable feeds: pipeline/site_feeds.py and GET /feeds/<path>. Offline; uses the vendored doctrine kit."""
import json
import tempfile
import unittest
from datetime import date

from pipeline import api, site_feeds
from pipeline.match import load_catalog
from pipeline.sinks import LocalSink
from tests.test_feed_v2 import DAY, countries, summary


def write_day(sink):
    d = date.fromisoformat(DAY)
    raw = summary()
    sink.write_json(f"stories/{d:%Y/%m/%d}/summary.json", {
        "day": DAY, "built_at": raw["built_at"],
        "entities": {k: {kk: vv for kk, vv in v.items() if kk != "violence"} for k, v in raw["entities"].items()}})
    sink.write_json(f"stories/{d:%Y/%m/%d}/countries.json", {
        **countries(), "zones": {k: v["violence"] for k, v in raw["entities"].items() if "violence" in v}})


class Route(unittest.TestCase):
    def setUp(self):
        api._CACHE.clear()
        self.td = tempfile.TemporaryDirectory()
        self.sink = LocalSink(self.td.name)
        write_day(self.sink)

    def tearDown(self):
        api._CACHE.clear()
        self.td.cleanup()

    def get(self, path):
        return api.feeds_file(path, self.sink, today=date(2026, 10, 22))

    def test_main_feed_and_groups(self):
        st, body, ctype = self.get("/feeds/feed.xml")
        self.assertEqual((st, ctype), (200, site_feeds.TYPES[".xml"]))
        self.assertIn("<title>Watchfloor: new items and level changes</title>", body)
        self.assertIn("watchfloor:zone:15_Cuba", body)
        st, body, ctype = self.get("/feeds/zone/cuba.xml")
        self.assertEqual(st, 200)
        self.assertIn("watchfloor:zone:15_Cuba", body)
        self.assertNotIn("03_Korea_Peninsula", body)
        self.assertIn('href="https://watchfloor.theintelligence.company/#/zone/15_Cuba?day=2026-10-21"', body)
        st, body, _ = self.get("/feeds/topic/gps-jamming-counterspace.json")
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["items"][0]["id"].endswith("watchfloor:topic:T4_GNSS_Counterspace/routine"))
        self.assertEqual(self.get("/feeds/country/cu.xml")[0], 200)
        self.assertEqual(self.get("/feeds/kind/country.xml")[0], 200)
        self.assertEqual(self.get("/feeds/anomalies.json")[0], 200)

    def test_every_zone_topic_and_country_has_a_file(self):
        st, body, ctype = self.get("/feeds/index.json")
        self.assertEqual((st, ctype), (200, site_feeds.INDEX_TYPE))
        paths = {f["path"] for f in json.loads(body)["feeds"]}
        cat = load_catalog()
        self.assertEqual(len([z for z in cat["zones"]]), len([p for p in paths if p.startswith("feeds/zone/") and p.endswith(".xml")]))
        self.assertEqual(len(cat["topics"]), len([p for p in paths if p.startswith("feeds/topic/") and p.endswith(".xml")]))
        for p in ("feeds/zone/ukraine-conflict.xml", "feeds/zone/drc-rwanda-m23.xml", "feeds/country/ua.json",
                  "feeds/kind/summary.xml"):
            self.assertIn(p, paths)

    def test_every_file_validates(self):
        api._CACHE.clear()
        st, feed = api.handle("GET", "/feed", {}, None, self.sink, ai_on=False, today=date(2026, 10, 22))
        self.assertEqual(st, 200)
        self.assertEqual(site_feeds.problems(site_feeds.build(feed, load_catalog())), [])

    def test_page_and_unknown_paths(self):
        for path in ("/feeds", "/feeds/", "/feeds/index.html"):
            st, body, ctype = self.get(path)
            self.assertEqual((st, ctype), (200, site_feeds.PAGE_TYPE))
            self.assertIn('href="https://watchfloor.theintelligence.company/feeds/feed.xml"', body)
        for path in ("/feeds/nope.xml", "/feeds/../main.py", "/feeds/zone/", "/feedsx"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_a_tier_change_is_a_new_entry(self):
        st, feed = api.handle("GET", "/feed", {}, None, self.sink, ai_on=False, today=date(2026, 10, 22))
        cuba = next(f for f in feed["features"] if f["properties"]["subject_id"] == "watchfloor:zone:15_Cuba")
        before = site_feeds.build(feed, load_catalog())["zone/cuba.json"][0]
        cuba["properties"]["tier"] = "routine" if cuba["properties"]["tier"] != "routine" else "anomaly"
        after = site_feeds.build(feed, load_catalog())["zone/cuba.json"][0]
        self.assertNotEqual(json.loads(before)["items"][0]["id"], json.loads(after)["items"][0]["id"])

    def test_no_day_built(self):
        api._CACHE.clear()
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(api.feeds_file("/feeds/feed.xml", LocalSink(td), today=date(2026, 10, 22))[0], 503)


if __name__ == "__main__":
    unittest.main()
