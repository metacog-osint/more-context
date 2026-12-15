"""Example headlines for the Rising page's violence rows (`pipeline/api.py` `violent_samples`, `_countries`)."""
import tempfile
import unittest
from pathlib import Path

from pipeline.api import _countries, violent_samples
from pipeline.sinks import LocalSink


def ev(cc, url, root=False, sources=1, articles=1, lat=1.0, lon=2.0):
    return {"cc": cc, "url": url, "root": root, "sources": sources, "articles": articles, "lat": lat, "lon": lon}


class ViolentSamplesTest(unittest.TestCase):
    def test_lead_paragraph_events_first_then_sources(self):
        rows = [
            ev("SO", "https://a.example/news/clan-militia-clashes-near-kismayo", sources=9),
            ev("SO", "https://b.example/2026/12/07/fighting-in-baidoa-kills-residents", root=True, sources=1),
            ev("SO", "https://c.example/hospital-hit-by-crossfire-in-baidoa", sources=4),
        ]
        got = violent_samples(rows, {"SO"})["SO"]
        self.assertEqual([x["url"] for x in got], ["https://b.example/2026/12/07/fighting-in-baidoa-kills-residents",
                                                   "https://a.example/news/clan-militia-clashes-near-kismayo"])
        self.assertEqual(got[0]["title"], "fighting in baidoa kills residents")

    def test_only_listed_countries_placed_events_and_web_links(self):
        rows = [
            ev("PK", "https://a.example/mine-attack-kills-workers-in-balochistan"),
            ev("AF", "https://a.example/airstrike-hits-nimroz-province"),
            ev("PK", "https://a.example/unplaced-shooting-report", lat=None),
            ev("PK", "ftp://a.example/old-file-transfer-report"),
        ]
        got = violent_samples(rows, {"PK"})
        self.assertEqual(set(got), {"PK"})
        self.assertEqual([x["title"] for x in got["PK"]], ["mine attack kills workers in balochistan"])

    def test_unreadable_links_and_repeated_headlines_left_out(self):
        rows = [
            ev("CO", "https://a.example/article/996e-5b84-bc04-7d1a", root=True, sources=9),
            ev("CO", "https://a.example/drone-attack-targets-president", sources=5),
            ev("CO", "https://b.example/world/drone-attack-targets-president", sources=4),
            ev("CO", "https://c.example/helicopter-attacked-near-pasto", sources=1),
        ]
        got = violent_samples(rows, {"CO"})["CO"]
        self.assertEqual([x["title"] for x in got], ["drone attack targets president", "helicopter attacked near pasto"])

    def test_one_url_keeps_its_best_event(self):
        rows = [
            ev("ET", "https://a.example/probe-into-war-crimes-in-tigray", sources=1),
            ev("ET", "https://a.example/probe-into-war-crimes-in-tigray", root=True, sources=1),
            ev("ET", "https://b.example/clashes-reported-in-amhara", sources=8),
        ]
        got = violent_samples(rows, {"ET"})["ET"]
        self.assertEqual(got[0]["url"], "https://a.example/probe-into-war-crimes-in-tigray")
        self.assertEqual(len(got), 2)


class CountriesRouteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sink = LocalSink(Path(self.tmp.name))
        self.stem = "stories/2026/12/07"
        self.sink.write_json(f"{self.stem}/countries.json", {
            "day": "2026-12-07", "lists": {"violent": {"rising": ["SO"], "elevated": ["MU"]},
                                           "urls": {"rising": ["JA"], "elevated": []}},
            "countries": {"SO": {"name": "Somalia"}}, "samples": {"SO": ["https://x.example/somali-media-dialogue"]}})

    def tearDown(self):
        self.tmp.cleanup()

    def test_violence_rows_get_violent_examples(self):
        self.sink.write_lines(f"{self.stem}/violent.jsonl", [
            ev("SO", "https://a.example/fighting-in-baidoa-kills-residents", root=True),
            ev("JA", "https://a.example/stabbing-in-osaka-station"),
        ])
        out = _countries(self.sink, "2026-12-07")
        self.assertEqual(out["violent_samples"], {
            "SO": [{"url": "https://a.example/fighting-in-baidoa-kills-residents",
                    "title": "fighting in baidoa kills residents"}],
            "MU": []})
        self.assertEqual(out["samples"]["SO"][0]["title"], "somali media dialogue")  # attention rows unchanged

    def test_missing_events_file_gives_empty_lists(self):
        out = _countries(self.sink, "2026-12-07")
        self.assertEqual(out["violent_samples"], {"SO": [], "MU": []})

    def test_no_violence_rows_sends_empty(self):
        self.sink.write_json(f"{self.stem}/countries.json", {"day": "2026-12-07", "lists": {}, "countries": {}})
        self.assertEqual(_countries(self.sink, "2026-12-07")["violent_samples"], {})


if __name__ == "__main__":
    unittest.main()
