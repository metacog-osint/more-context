import tempfile
import unittest
from datetime import date, datetime, timezone

from pipeline import api, daily, events, match, measures
from pipeline.sinks import LocalSink


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def g(url, title, published, labels=("01_Ukraine_Conflict",), group=None, domain="x.com"):
    r = {"kind": "gdelt", "url": url, "title": title, "published": published, "labels": list(labels),
         "domain": domain, "lang": "eng"}
    if group:
        r["group"] = group
    return r


class DaysTests(unittest.TestCase):
    def test_waits_for_build_delay(self):
        self.assertEqual(daily.days_to_build(None, utc(2026, 10, 27, 2, 0), date(2026, 10, 26)), [])
        self.assertEqual(daily.days_to_build(None, utc(2026, 10, 27, 3, 20), date(2026, 10, 26)), [date(2026, 10, 26)])

    def test_catches_up_two_days_per_run(self):
        self.assertEqual(daily.days_to_build("2026-10-26", utc(2026, 10, 30, 4, 0), None),
                         [date(2026, 10, 27), date(2026, 10, 28)])

    def test_nothing_without_data(self):
        self.assertEqual(daily.days_to_build(None, utc(2026, 10, 30, 4, 0), None), [])


class BuildDayTests(unittest.TestCase):
    def test_build_day(self):
        with tempfile.TemporaryDirectory() as d:
            sink = LocalSink(d)
            sink.write_lines("cycles/2026/10/26/120500.jsonl", [
                g("https://a.com/1", "Strike on Kharkiv injures six - A News", "2026-10-26T11:00:00Z", group="western_wire", domain="a.com"),
                g("https://b.com/1", "Strike on Kharkiv injures six | B Times", "2026-10-26T11:30:00Z", group="russian_state", domain="b.com"),
                g("https://c.com/1", "Old story from the day before", "2026-10-25T23:50:00Z"),
                {"kind": "rss", "url": "https://r.com/1", "title": "Talks resume in Geneva", "published": "2026-10-26T09:00:00Z",
                 "source": "bbc_world", "group": "western_public", "lang": "eng"},
            ])
            # Written after midnight but published on the 26th: still counts for the 26th
            sink.write_lines("cycles/2026/10/27/010500.jsonl", [
                g("https://d.com/1", "Late file: drone strike reported in Odesa region", "2026-10-26T23:40:00Z", domain="d.com"),
            ])
            sink.write_lines("cycles/2026/10/27/050500.jsonl", [
                g("https://e.com/1", "Read too late to count", "2026-10-26T23:59:00Z"),
            ])
            out = daily.build_day(sink, date(2026, 10, 26))
            self.assertEqual(out["gdelt_articles"], 3)
            self.assertEqual(out["rss_items"], 1)
            summary = sink.read_json("stories/2026/10/26/summary.json")
            ukr = summary["entities"]["01_Ukraine_Conflict"]
            self.assertEqual((ukr["articles"], ukr["stories"]), (3, 2))
            self.assertEqual(ukr["by_group"], {"western_wire": 1, "russian_state": 1})
            top = ukr["top"][0]
            self.assertEqual((top["articles"], top["groups"]), (2, {"western_wire": 1, "russian_state": 1}))
            self.assertEqual(summary["first_cycle"], "cycles/2026/10/26/120500.jsonl")
            rows = sink.read_lines("stories/2026/10/26/stories.jsonl")
            self.assertEqual(sum(1 for r in rows if r["kind"] == "rss"), 1)
            self.assertTrue(all(len(r["story_id"]) == 16 for r in rows))

    def test_rows_repeated_across_cycle_files_load_once(self):
        # 28 Oct 2026: runs that died re-read the same slots, so one record sat in many cycle files.
        with tempfile.TemporaryDirectory() as d:
            sink = LocalSink(d)
            a = {**g("https://a.com/1", "Strike on Kharkiv", "2026-10-26T11:00:00Z", group="western_wire"),
                 "record_id": "20261026110000-1"}
            item = {"kind": "rss", "url": "https://r.com/1", "title": "Talks resume", "published": "2026-10-26T09:00:00Z",
                    "source": "bbc_world"}
            search = {**item, "source": "gn_01_ukraine_conflict"}  # same link from a saved search: kept
            reused = {**a, "url": "https://b.com/2", "group": None}  # GDELT reused the record id: kept
            sink.write_lines("cycles/2026/10/26/120500.jsonl", [a, a, item])
            # Events records share the cycle file since 30 Oct 2026; the story build leaves them to countries.py.
            ev = events.as_row({"stamp": "20261026120000", "stream": "english", "rows": 1, "countries": {},
                                "samples": {}, "violent": [], "published": "2026-10-26T12:00:00Z"})
            sink.write_lines("cycles/2026/10/26/122000.jsonl", [a, item, search, reused, ev])
            rows, _ = daily.load_day_rows(sink, date(2026, 10, 26))
            self.assertEqual(len(rows), 4)
            summary = daily.build_day(sink, date(2026, 10, 26))
            self.assertEqual(summary["gdelt_articles"], 2)
            ukr = sink.read_json("stories/2026/10/26/summary.json")["entities"]["01_Ukraine_Conflict"]
            self.assertEqual(ukr["by_group"], {"western_wire": 1})

    def test_the_midnight_file_read_the_evening_before_counts_for_its_own_day(self):
        # GDELT posts the file stamped 00:00 at about 23:48, so the 23:50 run stores it under the day before.
        with tempfile.TemporaryDirectory() as d:
            sink = LocalSink(d)
            first = {**g("https://a.com/1", "Drone strike on Kharkiv power plant", "2026-10-27T00:00:00Z"),
                     "record_id": "20261027000000-1"}
            sink.write_lines("cycles/2026/10/26/235000.jsonl", [
                g("https://b.com/1", "Last file of the day before", "2026-10-26T23:45:00Z"), first,
                {"kind": "rss", "url": "https://r.com/1", "title": "Dated ahead of its fetch",
                 "published": "2026-10-27T00:00:00Z", "source": "x"}])
            sink.write_lines("cycles/2026/10/26/232000.jsonl", [  # too early to hold the next day's first file
                g("https://c.com/1", "Not read for the 27th", "2026-10-27T00:00:00Z")])
            sink.write_lines("cycles/2026/10/27/000500.jsonl", [
                first,  # read again by a later run: counted once
                g("https://d.com/1", "Talks open in Istanbul", "2026-10-27T00:15:00Z")])
            rows, keys = daily.load_day_rows(sink, date(2026, 10, 27))
            self.assertEqual(sorted(r["url"] for r in rows), ["https://a.com/1", "https://d.com/1"])
            self.assertEqual(keys[0], "cycles/2026/10/27/000500.jsonl")
            before, _ = daily.load_day_rows(sink, date(2026, 10, 26))
            self.assertEqual([r["url"] for r in before], ["https://b.com/1"])  # never in both days
            daily.build_day(sink, date(2026, 10, 27))
            s = sink.read_json("stories/2026/10/27/summary.json")
            self.assertEqual((s["gdelt_articles"], s["partial"], s["first_cycle"]),
                             (2, False, "cycles/2026/10/27/000500.jsonl"))


class ZeroTests(unittest.TestCase):
    """No story on a complete day is a count of 0; a partial or empty day gives no reading."""
    T4 = "T4_GNSS_Counterspace"

    def build(self, sink, first="000500", rows=None):
        rows = [g("https://a.com/1", "Strike on Kharkiv injures six", "2026-10-26T11:00:00Z")] if rows is None else rows
        sink.write_lines(f"cycles/2026/10/26/{first}.jsonl", rows)
        daily.build_day(sink, date(2026, 10, 26))
        return sink.read_json("stories/2026/10/26/summary.json")

    def test_complete_day_records_zero_for_every_zone_and_topic(self):
        with tempfile.TemporaryDirectory() as d:
            sink = LocalSink(d)
            for i in range(1, 29):  # 28 complete days of 1 story each: enough for a score
                day = date.fromordinal(date(2026, 10, 26).toordinal() - i)
                sink.write_json(f"stories/{day:%Y/%m/%d}/summary.json",
                                {"day": day.isoformat(), "partial": False, "entities": {self.T4: {"filtered_stories": 1}}})
            s = self.build(sink)
            cat = match.load_catalog()
            self.assertEqual(set(s["entities"]), {e["id"] for e in cat["zones"] + cat["topics"]})
            e = s["entities"][self.T4]
            self.assertEqual((e["stories"], e["filtered_stories"], e["alarms"]), (0, 0, []))
            hist = {date.fromordinal(date(2026, 10, 26).toordinal() - i): 1 for i in range(1, 29)}
            self.assertEqual(e["attention"], measures.attention_anomaly(hist, date(2026, 10, 26), 0))
            self.assertIsNone(s["entities"]["15_Cuba"]["attention"])  # no history: a count, and no score
            self.assertEqual(daily.history(sink, date(2026, 10, 27))[self.T4][date(2026, 10, 26)], 0)

    def test_partial_or_empty_day_records_no_zero(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertNotIn(self.T4, self.build(LocalSink(d), first="120500")["entities"])
        with tempfile.TemporaryDirectory() as d:
            s = self.build(LocalSink(d), rows=[{"kind": "rss", "url": "https://r.com/1", "title": "Talks resume",
                                                "published": "2026-10-26T09:00:00Z", "source": "bbc_world"}])
            self.assertEqual(s["entities"], {})

    def test_api_fills_days_stored_without_their_zeros(self):
        def served(partial=False, countries_partial=False, countries=True):
            api._CACHE.clear()
            with tempfile.TemporaryDirectory() as d:
                sink = LocalSink(d)
                sink.write_json("stories/2026/10/26/summary.json", {
                    "day": "2026-10-26", "partial": partial, "entities": {"13_Sudan": {"stories": 5, "filtered_stories": 4}}})
                if countries:
                    sink.write_json("stories/2026/10/26/countries.json", {
                        "day": "2026-10-26", "partial": countries_partial, "countries": {},
                        "zones": {"13_Sudan": {"named": 4}, "15_Cuba": {"named": 1}}})
                _, body = api.handle("GET", "/summary", {"day": "2026-10-26"}, None, sink, ai_on=False,
                                     today=date(2026, 10, 28))
            api._CACHE.clear()
            return body["entities"]
        ents = served()
        self.assertEqual((ents[self.T4]["filtered_stories"], ents[self.T4]["attention"]), (0, None))
        self.assertEqual((ents["15_Cuba"]["stories"], ents["15_Cuba"]["violence"]), (0, {"named": 1}))
        self.assertEqual(ents["13_Sudan"]["filtered_stories"], 4)
        self.assertNotIn("01_Ukraine_Conflict", ents)  # the day's own record does not list it as watched
        for kw in ({"partial": True}, {"countries_partial": True}, {"countries": False}):
            with self.subTest(**kw):
                self.assertEqual(set(served(**kw)), {"13_Sudan"})

    def test_first_topics_are_in_the_catalog(self):
        self.assertLessEqual(set(measures.FIRST_TOPICS), {t["id"] for t in match.load_catalog()["topics"]})


if __name__ == "__main__":
    unittest.main()
