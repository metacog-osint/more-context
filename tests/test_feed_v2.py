"""Feed contract v2: pipeline/feed_v2.py and GET /feed. Offline; uses the vendored doctrine kit."""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from pipeline import api, feed_v2
from pipeline.sinks import LocalSink

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "doctrine" / "kit" / "python"))
from tic_doctrine import contract, lint, registers  # noqa: E402

DAY = "2026-10-21"
NOW = datetime(2026, 10, 22, 4, 0, tzinfo=timezone.utc)


def summary(partial=False, cuba_alarm=True):
    return {"day": DAY, "partial": partial, "built_at": "2026-10-22T03:22:00Z", "entities": {
        "15_Cuba": {"attention": {"z": 3.36, "ratio": 2.87}, "alarms": ["attention z 3.36"] if cuba_alarm else [],
                    "filtered_stories": 40, "violence": {"named": 6, "named_score": {"z": 1.1, "ratio": 3.1}}},
        "03_Korea_Peninsula": {"attention": {"z": 0.4, "ratio": 1.3}, "alarms": [],
                               "violence": {"named": 28, "named_score": {"z": 2.19, "ratio": 9.2}}},
        "13_Sudan": {"attention": {"z": 0.3, "ratio": 1.1}, "alarms": [],
                     "violence": {"named": 3, "named_score": {"z": 4.0, "ratio": 5.0}}},  # too few articles
        "T4_GNSS_Counterspace": {"attention": {"z": 0.2, "ratio": 1.2}, "alarms": []},
    }}


def countries():
    row = lambda z: {"urls": 100, "violent": 20, "urls_score": {"z": z, "ratio": 2.0},  # noqa: E731
                     "violent_score": {"z": z, "ratio": 2.0, "ratio90": 3.0}}
    return {"day": DAY, "files": 180, "partial": False,
            "lists": {"violent": {"rising": ["KS", "BR", "PG"], "elevated": ["KS", "ET", "GP"]},
                      "urls": {"rising": ["CD"]}},
            "countries": {cc: row(2.6) for cc in ("KS", "BR", "ET", "GP", "CD", "PG")}}


def by_id(fc):
    return {f["properties"]["id"].split(":", 2)[2]: f for f in fc["features"]}


class Revision21(unittest.TestCase):
    """Contract revision 2.1 fields (ideas#183)."""

    def feed(self, **kw):
        return feed_v2.build(summary(), countries(), now=NOW, **kw)

    def test_header_and_every_item_state_the_fields(self):
        fc = self.feed(history=[])
        self.assertEqual(fc["contract_rev"], "2.2")
        self.assertEqual(fc["dropped"], [])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "feed.geojson"
            path.write_text(json.dumps(fc), encoding="utf-8")
            self.assertTrue(lint.print_report(lint.lint_files([str(path)], str(feed_v2.DOCTRINE))))
        for f in fc["features"]:
            p = f["properties"]
            self.assertNotIn(DAY, p["subject_id"])
            self.assertEqual((p["event_start"], p["event_time_precision"]), (f"{DAY}T00:00:00Z", "day"))
            self.assertNotIn("event_end", p)
            self.assertIn("last_change", p)
            if p["tier"] == "anomaly":
                self.assertIsInstance(p["signal"]["value"], (int, float), p["id"])

    def test_subject_ids_are_stable_and_use_iso(self):
        one = {f["properties"]["subject_id"] for f in self.feed()["features"]}
        later = summary()
        later["day"] = "2026-10-22"
        two = {f["properties"]["subject_id"] for f in feed_v2.build(later, countries(), now=NOW)["features"]}
        self.assertEqual(one, two)
        self.assertIn("watchfloor:summary:daily", one)
        self.assertIn("watchfloor:zone:15_Cuba", one)
        self.assertIn("watchfloor:country:KR:violence", one)  # FIPS KS is ISO KR
        self.assertNotIn("watchfloor:country:KS:violence", one)

    def test_signal_is_the_test_that_tripped(self):
        items = by_id(self.feed())
        self.assertEqual(items["zone:15_Cuba"]["properties"]["signal"]["name"], "headline-matched stories")
        self.assertEqual(items["zone:15_Cuba"]["properties"]["signal"]["value"], 40)
        self.assertEqual(items["zone:03_Korea_Peninsula"]["properties"]["signal"]["value"], 28)

    def test_last_change_finds_the_most_recent_move(self):
        s = "watchfloor:zone:15_Cuba"
        hist = [("2026-10-20", {s: "anomaly"}), ("2026-10-19", {s: "routine"}), ("2026-10-18", {s: "routine"})]
        self.assertEqual(feed_v2.last_change(s, "anomaly", DAY, hist), ("raised", "2026-10-20T00:00:00Z"))
        self.assertEqual(feed_v2.last_change(s, "routine", DAY, hist), ("lowered", f"{DAY}T00:00:00Z"))
        self.assertEqual(feed_v2.last_change(s, "anomaly", DAY, hist[:1]), ("none", None))
        self.assertEqual(feed_v2.last_change(s, "routine", DAY, [("2026-10-20", {})]), ("new", f"{DAY}T00:00:00Z"))
        c = "watchfloor:country:SY:violence"
        self.assertEqual(feed_v2.last_change(c, "anomaly", DAY, [("2026-10-20", {})]), ("raised", f"{DAY}T00:00:00Z"))

    def test_a_partial_day_does_not_read_as_lowered(self):
        s = "watchfloor:zone:15_Cuba"
        hist = [("2026-10-20", {s: "anomaly"}), ("2026-10-19", {s: "routine"})]
        fc = feed_v2.build(summary(partial=True), countries(), now=NOW, history=hist)
        p = by_id(fc)["zone:15_Cuba"]["properties"]
        self.assertEqual((p["tier"], p["last_change"], p["last_change_at"]), ("routine", "raised", "2026-10-20T00:00:00Z"))

    def test_partial_days_are_not_comparable(self):
        cat = {"zones": [], "topics": []}
        self.assertIsNone(feed_v2.day_states({"partial": True, "entities": {}}, {"lists": {}}, cat, {}))
        self.assertIsNone(feed_v2.day_states({"entities": {}}, None, cat, {}))

    def test_health_follows_the_age_of_the_day(self):
        fresh = self.feed()["health"]
        self.assertEqual({k: v["state"] for k, v in fresh.items()}, {"gdelt-gkg": "fresh", "gdelt-events": "fresh"})
        old = feed_v2.build(summary(), None, now=datetime(2026, 10, 25, 4, 0, tzinfo=timezone.utc))["health"]
        self.assertEqual((old["gdelt-gkg"]["state"], old["gdelt-events"]["state"]), ("stale", "failing"))
        self.assertIsNone(old["gdelt-events"]["last_ok"])

    def test_without_history_no_last_change_is_guessed(self):
        for f in self.feed()["features"]:
            self.assertNotIn("last_change", f["properties"])


class Build(unittest.TestCase):
    def test_every_item_passes_the_kit_linter(self):
        fc = feed_v2.build(summary(), countries(), now=NOW)
        self.assertEqual(fc["dropped"], [])
        regs = registers.ids(feed_v2.DOCTRINE)
        for f in fc["features"]:
            errs = [p for p in contract.check(f, regs) if p[1] == "error"]
            self.assertEqual(errs, [], f["properties"]["id"])
        self.assertEqual((fc["contract"], fc["program"], fc["generated_at"]), ("tic-feed/2", "watchfloor", "2026-10-22T04:00:00Z"))

    def test_items_are_date_only(self):
        """A whole UTC day carries data_as_of_precision "day" and midnight UTC, so no page shows "5:59 PM" (16 Nov 2026)."""
        fc = feed_v2.build(summary(), countries(), now=NOW)
        self.assertTrue(fc["features"])
        for f in fc["features"]:
            p = f["properties"]
            self.assertEqual((p["data_as_of_precision"], p["data_as_of"]), ("day", f"{DAY}T00:00:00Z"), p["id"])
        kinds = {f["properties"]["id"].split(":")[2] for f in fc["features"]}
        self.assertTrue({"zone", "topic", "country", "summary"} <= kinds, kinds)

    def test_zone_tiers_follow_the_alarm_rules(self):
        items = by_id(feed_v2.build(summary(), countries(), now=NOW))
        cuba, korea, sudan = (items[f"zone:{z}"]["properties"] for z in ("15_Cuba", "03_Korea_Peninsula", "13_Sudan"))
        self.assertEqual((cuba["tier"], cuba["indicator_id"], cuba["direction"]), ("anomaly", "WF-IND-1", "neutral"))
        self.assertEqual((korea["tier"], korea["indicator_id"], korea["direction"]), ("anomaly", "WF-IND-2", "supports"))
        self.assertEqual(korea["countries"], ["KP", "KR"])
        self.assertEqual(sudan["tier"], "routine")  # z 4.0 but only 3 articles
        self.assertEqual(items["zone:01_Ukraine_Conflict"]["properties"]["tier"], "routine")  # no data: no alarm
        self.assertEqual(items["zone:15_Cuba"]["geometry"], {"type": "Point", "coordinates": [-82.37, 23.11]})

    def test_a_member_spike_makes_the_zone_an_anomaly_and_is_named(self):
        s = summary()
        s["entities"]["11_Iran_Red_Sea"] = {"attention": {"z": 0.5, "ratio": 1.2}, "alarms": [], "violence": {
            "named": 203, "named_score": {"z": 1.45, "ratio": 1.3},
            "members": {"BA": {"name": "Bahrain", "named": 8,
                               "named_score": {"z": 3.69, "ratio": 16.0, "ratio_shown": 2.67, "floored": True}},
                        "SA": {"name": "Saudi Arabia", "named": 40, "named_score": {"z": 0.2, "ratio": 1.0}}},
            "spikes": ["BA"]}}
        items = by_id(feed_v2.build(s, countries(), now=NOW))
        p = items["zone:11_Iran_Red_Sea"]["properties"]
        self.assertEqual((p["tier"], p["indicator_id"], p["direction"]), ("anomaly", "WF-IND-2", "supports"))
        self.assertIn("spike in Bahrain: 8 articles, at 8, usually 3 or fewer (z 3.7)", p["title"])
        self.assertNotIn("Saudi", p["title"])
        s["partial"] = True
        p = by_id(feed_v2.build(s, countries(), now=NOW))["zone:11_Iran_Red_Sea"]["properties"]
        self.assertEqual(p["tier"], "routine")
        self.assertNotIn("spike", p["title"])

    def test_topics_have_no_place_but_a_page_and_functions(self):
        p = by_id(feed_v2.build(summary(), countries(), now=NOW))["topic:T4_GNSS_Counterspace"]
        self.assertIsNone(p["geometry"])
        self.assertEqual(p["properties"]["visual"]["type"], "page")
        self.assertEqual(p["properties"]["ncf"], ["provide_pnt", "provide_satellite_access"])

    def test_countries_in_zones_link_to_the_zone_and_others_go_to_review(self):
        items = by_id(feed_v2.build(summary(), countries(), now=NOW))
        ks = items["country:KS:violence"]["properties"]
        self.assertEqual((ks["warning_problem_id"], ks["countries"]), ("WF-WP-Z03", ["KR"]))
        # The country count is not filtered to the zone: no hypothesis, no direction (16 Nov 2026).
        for k in ("hypothesis_id", "direction", "indicator_id", "indicator_state"):
            self.assertNotIn(k, ks)
        self.assertNotIn("country:KS:violence:elevated", items)  # rising wins; one violence item per country
        et = items["country:ET:violence"]["properties"]
        self.assertEqual((et["warning_problem_id"], et["baseline_ref"]["id"]), ("WF-WP-Z18", "wf-90d-median"))
        self.assertNotIn("hypothesis_id", et)
        br = items["country:BR:violence"]["properties"]
        self.assertTrue(br["review_queue"])
        self.assertNotIn("indicator_id", br)
        self.assertEqual(items["country:CD:attention"]["properties"]["countries"], ["TD"])  # FIPS CD is Chad
        self.assertNotIn("country:PG:violence", items)  # Spratly Islands: no ISO country
        gp = items["country:GP:violence"]  # Guadeloupe: ISO code, no label point
        self.assertIsNone(gp["geometry"])
        self.assertEqual(gp["properties"]["visual"]["type"], "map")

    def test_partial_day_raises_no_anomaly(self):
        fc = feed_v2.build(summary(partial=True), countries(), now=NOW)
        zones = [f["properties"] for f in fc["features"] if ":zone:" in f["properties"]["id"]]
        self.assertTrue(all(p["tier"] == "routine" and p["partial_day"] for p in zones))
        self.assertIn("partial day", fc["features"][0]["properties"]["title"])

    def test_titles_floor_the_ratio_and_say_plain_z(self):
        c = countries()
        c["countries"]["KS"]["violent"] = 15
        c["countries"]["KS"]["violent_score"] = {"z": 2.7, "ratio": 79.3, "ratio_shown": 5.0, "floored": True,
                                                 "z_method": "robust-1"}
        c["countries"]["BR"]["violent_score"] = {"z": 3.1, "ratio": 4.2, "ratio_shown": 3.5, "floored": False,
                                                 "z_method": "robust-1"}
        items = by_id(feed_v2.build(summary(), c, now=NOW))
        self.assertIn("violent-event articles at 15, usually 3 or fewer (z 2.7), on the Rising list",
                      items["country:KS:violence"]["properties"]["title"])
        self.assertIn("3.5x normal (z 3.1)", items["country:BR:violence"]["properties"]["title"])
        self.assertFalse(any("calibrated" in f["properties"]["title"] for f in feed_v2.build(summary(), c, now=NOW)["features"]))
        # a score without ratio_shown keeps its own ratio
        self.assertIn("2.0x normal (z 2.6)", items["country:CD:attention"]["properties"]["title"])

    def test_title_ratio_beside_a_z_is_the_one_the_z_was_tested_on(self):
        # Israel, 6 Dec 2026: 1,652 articles against 914.8 expected (ratio 1.81, z 2.9, on the Rising list) and a
        # 90-day median of 1,622. ratio_shown divides by the median, so the title read "1.0x normal (z 2.9)".
        c = countries()
        c["countries"]["BR"]["violent_score"] = {"z": 2.9, "expected": 914.8, "ratio": 1.81, "median90": 1622,
                                                 "ratio90": 1.02, "ratio_shown": 1.02, "floored": False,
                                                 "z_method": "robust-1"}
        title = by_id(feed_v2.build(summary(), c, now=NOW))["country:BR:violence"]["properties"]["title"]
        self.assertIn("1.8x its last 28 days (z 2.9), 1.0x its 90-day median, on the Rising list", title)
        self.assertNotIn("normal", title)
        # the median below the expected count: one baseline for both, and the wording stays
        c["countries"]["BR"]["violent_score"].update(median90=600, ratio_shown=1.81)
        title = by_id(feed_v2.build(summary(), c, now=NOW))["country:BR:violence"]["properties"]["title"]
        self.assertIn("1.8x normal (z 2.9)", title)
        # nothing expected over the last 28 days: only the median ratio can be given, and it is named
        self.assertEqual(feed_v2._times({"z": 6.0, "expected": 0.0, "ratio": None, "median90": 4, "ratio_shown": 2.5,
                                         "floored": False}, 10), "2.5x its 90-day median (z 6.0)")

    def test_missing_country_data_is_partial_not_quiet(self):
        fc = feed_v2.build(summary(), None, now=NOW)
        head = fc["features"][0]["properties"]
        self.assertIn("no country data", head["title"])
        self.assertNotIn("countries rising", head["title"])
        self.assertTrue(head["partial_day"])
        self.assertEqual(fc["dropped"], [])
        cuba = by_id(fc)["zone:15_Cuba"]["properties"]
        self.assertEqual(cuba["tier"], "anomaly")  # the stories' attention alarm still stands

    def test_summary_item_counts(self):
        head = feed_v2.build(summary(), countries(), now=NOW)["features"][0]["properties"]
        self.assertEqual(head["id"], f"watchfloor:{DAY}:summary")
        self.assertIn("1 of 21 zones and topics above normal attention", head["title"])
        self.assertIn("1 of 16 zones with violence above normal", head["title"])
        self.assertEqual(head["coverage_fraction"], 0.938)  # 180 of 192 files

    def test_a_failing_item_is_dropped_not_fatal(self):
        s = summary()
        s["built_at"] = "22 Oct 2026"  # not UTC ISO 8601: every item fails
        fc = feed_v2.build(s, countries(), now=NOW)
        self.assertEqual(fc["features"], [])
        self.assertTrue(fc["dropped"] and all(d["errors"] for d in fc["dropped"]))


class ZeroCount(unittest.TestCase):
    """A complete day with no story is a reading of 0; a partial day, or an entity the day does not hold, is not."""

    def title(self, entity, partial=False):
        s = summary(partial=partial)
        s["entities"].pop("T4_GNSS_Counterspace")
        if entity:
            s["entities"]["T4_GNSS_Counterspace"] = entity
        fc = feed_v2.build(s, countries(), now=NOW)
        self.assertEqual(fc["dropped"], [])
        p = by_id(fc)["topic:T4_GNSS_Counterspace"]["properties"]
        return p["title"].split(": ", 1)[1], p["measures"]["stories"], p["tier"]

    def test_unscored_zero_reads_as_zero(self):
        zero = {"attention": None, "alarms": [], "filtered_stories": 0}
        self.assertEqual(self.title(zero), ("news attention at 0 stories", 0, "routine"))

    def test_scored_zero_keeps_its_score(self):
        zero = {"attention": {"z": -1.71, "expected": 1.9, "ratio": 0.0, "ratio_shown": 0.0, "floored": True},
                "alarms": [], "filtered_stories": 0}
        self.assertEqual(self.title(zero)[0], "news attention at 0, usually 3 or fewer (z -1.7)")

    def test_partial_and_missing_still_read_as_missing(self):
        zero = {"attention": None, "alarms": [], "filtered_stories": 0}
        self.assertEqual(self.title(zero, partial=True)[0], "news attention no score yet")
        self.assertEqual(self.title(None)[:2], ("news attention no score yet", None))


class Route(unittest.TestCase):
    def test_get_feed(self):
        api._CACHE.clear()
        with tempfile.TemporaryDirectory() as td:
            sink = LocalSink(td)
            d = date.fromisoformat(DAY)
            raw = summary()
            sink.write_json(f"stories/{d:%Y/%m/%d}/summary.json", {
                "day": DAY, "built_at": raw["built_at"],
                "entities": {k: {kk: vv for kk, vv in v.items() if kk != "violence"} for k, v in raw["entities"].items()}})
            sink.write_json(f"stories/{d:%Y/%m/%d}/countries.json", {
                **countries(), "zones": {k: v["violence"] for k, v in raw["entities"].items() if "violence" in v}})
            st, body = api.handle("GET", "/feed", {"day": DAY}, None, sink, ai_on=False, today=date(2026, 10, 22))
            self.assertEqual((st, body["type"], body["dropped"]), (200, "FeatureCollection", []))
            self.assertEqual(by_id(body)["zone:03_Korea_Peninsula"]["properties"]["indicator_id"], "WF-IND-2")
            st, _ = api.handle("GET", "/feed", {"day": "2026-10-20"}, None, sink, ai_on=False, today=date(2026, 10, 22))
            self.assertEqual(st, 404)
        api._CACHE.clear()


if __name__ == "__main__":
    unittest.main()


class Origins(unittest.TestCase):
    def test_country_items_carry_origins_and_name_one_big_story(self):
        c = countries()
        c["countries"]["KS"]["origins"] = {"violent": {"origins": 12, "largest": 8}, "urls": {"origins": 90, "largest": 3}}
        c["countries"]["CD"]["origins"] = {"urls": {"origins": 95, "largest": 3}}
        items = by_id(feed_v2.build(summary(), c, now=NOW))
        ks = items["country:KS:violence"]["properties"]
        self.assertEqual((ks["measures"]["origins"], ks["measures"]["largest_origin"]), (12, 8))
        self.assertIn("one story is at least 8 of its 20 articles", ks["title"])
        cd = items["country:CD:attention"]["properties"]
        self.assertEqual(cd["measures"]["origins"], 95)
        self.assertNotIn("one story", cd["title"])
        self.assertNotIn("origins", items["country:BR:violence"]["properties"]["measures"])
