import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from pipeline import api, budget, cycle, measures, ondemand
from pipeline.sinks import LocalSink

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def ledger(sink, clock=None, **kw):
    return budget.Ledger(sink, cap_usd=kw.get("cap", 5.0), alarm_reserve=kw.get("reserve", 1.0),
                         view_daily=kw.get("daily", 0.5), now=clock or Clock())


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sink = LocalSink(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_reserve_settle_counts_actual(self):
        led = ledger(self.sink)
        rid = led.reserve(0.10, "view")
        self.assertEqual(led.status()["held_usd"], 0.1)
        led.settle(rid, 0.04)
        st = led.status()
        self.assertEqual((st["spent_usd"], st["held_usd"]), (0.04, 0.0))
        self.assertEqual(st["left_usd"], 4.96)

    def test_view_daily_limit_and_alarm_reserve(self):
        clock = Clock()
        led = ledger(self.sink, clock)
        led.settle(led.reserve(0.45, "view"), 0.45)
        with self.assertRaises(budget.BudgetExceeded):
            led.reserve(0.10, "view")  # $0.55 > $0.50 today
        led.reserve(0.10, "alarm")  # alarms are not bound by the daily view limit
        # Fill the month to $3.88 over earlier days (+ the $0.10 alarm hold, counted as spent once stale = $3.98);
        # view work must leave the last $1 for alarms
        for i in range(1, 8):
            clock.t = NOW - timedelta(days=i)
            led.settle(led.reserve(0.49, "view"), 0.49)
        clock.t = NOW + timedelta(days=1)
        with self.assertRaises(budget.BudgetExceeded):
            led.reserve(0.10, "view")
        led.settle(led.reserve(0.80, "alarm"), 0.80)  # alarms may use the reserve: $4.78 spent
        with self.assertRaises(budget.BudgetExceeded):
            led.reserve(0.30, "alarm")  # but never pass the $5 cap ($5.08)
        led.reserve(0.20, "alarm")  # $4.98 still fits

    def test_new_month_starts_fresh(self):
        clock = Clock()
        led = ledger(self.sink, clock)
        led.settle(led.reserve(4.9, "alarm"), 4.9)
        clock.t = datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc)
        self.assertEqual(led.status()["spent_usd"], 0.0)
        led.reserve(0.2, "view")

    def test_stale_reservation_counts_as_spent(self):
        clock = Clock()
        led = ledger(self.sink, clock)
        led.reserve(0.30, "view")  # never settled
        clock.t = NOW + timedelta(minutes=20)
        st = led.status()
        led.reserve(0.01, "alarm")  # any update expires it
        st = led.status()
        self.assertEqual((st["spent_usd"], st["held_usd"]), (0.3, 0.01))

    def test_compare_and_swap_retries(self):
        class Flaky(LocalSink):
            fails = 2

            def write_json_if(self, key, obj, version):
                if self.fails:
                    self.fails -= 1
                    return False
                return super().write_json_if(key, obj, version)

        led = ledger(Flaky(self.tmp.name))
        led.settle(led.reserve(0.05, "view"), 0.05)
        self.assertEqual(led.status()["spent_usd"], 0.05)


def coding_for(sid, entity):
    return {"story_id": sid, "entity": entity, "relevance": "on", "event_type": "ASSAULT", "quad": "material_conflict",
            "direction": "escalating", "indicator_ids": [], "frame": "military_action", "confidence": "moderate",
            "gist": "x", "model": "fake"}


class FakeCoder:
    calls = 0

    def __init__(self, model=None, spend_cap_usd=None):
        self.spent = 0.0

    def run(self, plan, pause_s=0):
        for req in plan.requests:
            FakeCoder.calls += 1
            self.spent += 0.003
            yield req, [coding_for(s, req["entity"]) for s in req["story_ids"]], []


def write_day(sink, day, entity="13_Sudan", n=30):
    rows = [{"day": day.isoformat(), "entity": entity, "kind": "gdelt", "story_id": f"s{i:02d}", "title": f"t{i}",
             "articles": 1, "outlets": 1, "languages": ["eng"], "groups": {}, "sample_urls": [f"https://a/{i}"]}
            for i in range(n)]
    sink.write_lines(f"stories/{day:%Y/%m/%d}/stories.jsonl", rows)


class OnDemandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sink = LocalSink(self.tmp.name)
        self.day = date(2026, 11, 19)
        write_day(self.sink, self.day)
        FakeCoder.calls = 0

    def tearDown(self):
        self.tmp.cleanup()

    def test_codes_top_25_once_and_caches(self):
        led = ledger(self.sink)
        r = ondemand.code_entity_day(self.sink, "13_Sudan", self.day, "view", ledger=led, coder_factory=FakeCoder)
        self.assertEqual((r["stories"], r["coded"], r["already_coded"]), (25, 25, 0))
        self.assertEqual(FakeCoder.calls, 1)
        again = ondemand.code_entity_day(self.sink, "13_Sudan", self.day, "view", ledger=led, coder_factory=FakeCoder)
        self.assertEqual((again["coded"], again["already_coded"], FakeCoder.calls), (0, 25, 1))
        self.assertEqual(led.status()["spent_usd"], 0.003)
        self.assertEqual(len(ondemand.load_codings(self.sink, "13_Sudan", self.day)), 25)

    def test_budget_refusal_sends_nothing(self):
        led = ledger(self.sink, cap=0.0001, reserve=0.0)
        with self.assertRaises(budget.BudgetExceeded):
            ondemand.code_entity_day(self.sink, "13_Sudan", self.day, "view", ledger=led, coder_factory=FakeCoder)
        self.assertEqual(FakeCoder.calls, 0)
        self.assertFalse(self.sink.exists(ondemand.codings_key("13_Sudan", self.day)))

    def test_unbuilt_day_reads_cycles(self):
        d = date(2026, 11, 20)
        self.sink.write_lines("cycles/2026/11/20/100500.jsonl", [
            {"kind": "gdelt", "url": "https://a.com/1", "title": "RSF drones hit power station in Kassala",
             "published": "2026-11-20T10:00:00Z", "labels": ["13_Sudan"], "domain": "a.com", "lang": "eng"}])
        stories = ondemand.day_stories(self.sink, "13_Sudan", d)
        self.assertEqual(len(stories), 1)


class AlarmTests(unittest.TestCase):
    def test_alarm_reasons(self):
        e = {"stories": 10, "attention": {"z": 2.4}, "casualty": {"anomaly": {"z": 9.0}}}  # old field: ignored
        self.assertEqual(measures.alarm_reasons(e), ["attention z 2.4"])
        self.assertEqual(measures.alarm_reasons({**e, "stories": 3}), [])
        h = {date(2026, 11, 19) - timedelta(days=i): 0.10 + (i % 2) * 0.01 for i in range(20)}
        self.assertGreater(measures.share_anomaly(h, date(2026, 11, 19), 0.30)["z"], 2)

    def test_run_alarms_queue_and_budget(self):
        state, summary = {}, {"stories_built": [{"day": "2026-11-19", "alarms": {"13_Sudan": ["attention z 3"],
                                                                                  "01_Ukraine_Conflict": ["x"],
                                                                                  "02_Taiwan_Strait": ["y"]}}]}
        cycle.run_alarms(None, state, summary, False, None)  # AI off: queued only
        self.assertEqual(len(state["ai"]["pending"]), 3)
        calls = []

        def code(sink, eid, day, source):
            calls.append((eid, source))
            if eid == "01_Ukraine_Conflict":
                raise budget.BudgetExceeded("cap")
            return {"entity": eid, "day": day.isoformat(), "coded": 25, "already_coded": 0, "cost_usd": 0.005}

        summary2 = {}
        cycle.run_alarms(None, state, summary2, True, code)
        self.assertEqual(len(calls), 2)  # MAX_ALARMS_PER_RUN
        self.assertEqual(calls[0][1], "alarm")
        self.assertEqual(len(state["ai"]["pending"]), 1)
        self.assertEqual(summary2["ai_alarms"][1]["skipped"], "budget")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sink = LocalSink(self.tmp.name)
        self.day = date(2026, 11, 19)
        write_day(self.sink, self.day)
        self.led = ledger(self.sink)
        FakeCoder.calls = 0
        api._CACHE.clear()  # /zone keeps what it showed; every test here starts from its own files

    def tearDown(self):
        self.tmp.cleanup()
        api._CACHE.clear()

    def call(self, method, path, params=None, body=None, ai_on=True):
        def code(sink, eid, day, source, ledger, story_ids=None):
            return ondemand.code_entity_day(sink, eid, day, source, ledger=ledger, coder_factory=FakeCoder,
                                            story_ids=story_ids)
        return api.handle(method, path, params or {}, body, self.sink, ai_on=ai_on, ledger=self.led, code=code,
                          today=date(2026, 11, 20))

    def test_zone_then_code_then_zone(self):
        st, out = self.call("GET", "/zone", {"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"})
        self.assertEqual((st, len(out["stories"]), out["coded"]), (200, 25, 0))
        self.assertIsNone(out["stories"][0]["coding"])
        st, out = self.call("POST", "/code", body={"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"})
        self.assertEqual((st, out["coded"]), (200, 25))
        st, out = self.call("GET", "/zone", {"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"})
        self.assertEqual(out["stories"][0]["coding"]["event_type"], "ASSAULT")
        st, out = self.call("GET", "/status")
        self.assertEqual((out["ai"], out["budget"]["spent_usd"]), ("on", 0.003))

    def test_zone_lists_feed_stories_apart(self):
        rows = self.sink.read_lines("stories/2026/11/19/stories.jsonl")
        rows.append({"day": "2026-11-19", "entity": "13_Sudan", "kind": "feed", "story_id": "f1", "title": "RSF shells El Fasher",
                     "first_seen": "2026-11-19T09:00:00Z", "articles": 2, "outlets": 2, "outlet_names": ["AP News", "BBC"],
                     "groups": {"search": 2}, "sample_urls": ["https://news.google.com/x", "javascript:alert(1)"]})
        self.sink.write_lines("stories/2026/11/19/stories.jsonl", rows)
        st, out = self.call("GET", "/zone", {"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"})
        self.assertEqual(len(out["stories"]), 25)  # feed stories never mix into the GDELT list
        self.assertEqual([(f["story_id"], f["outlet_names"], f["sample_urls"]) for f in out["feeds"]],
                         [("f1", ["AP News", "BBC"], ["https://news.google.com/x"])])

    def test_zone_reads_a_built_day_once_and_keeps_it(self):
        reads = []
        real = self.sink.read_lines
        self.sink.read_lines = lambda key: (reads.append(key), real(key))[1]
        ask = {"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"}
        first = self.call("GET", "/zone", ask)[1]
        self.assertEqual(reads.count("stories/2026/11/19/stories.jsonl"), 1)  # it was read twice, once per list
        again = self.call("GET", "/zone", ask)[1]
        self.assertEqual(reads.count("stories/2026/11/19/stories.jsonl"), 1)  # and again on every request
        self.assertEqual(first, again)

    def test_zone_reads_an_unbuilt_day_once_for_every_zone(self):
        self.sink.write_lines("cycles/2026/11/20/100500.jsonl", [
            {"kind": "gdelt", "url": "https://a.com/1", "title": "RSF drones hit power station in Kassala",
             "published": "2026-11-20T10:00:00Z", "labels": ["13_Sudan"], "domain": "a.com", "lang": "eng"},
            {"kind": "gdelt", "url": "https://a.com/2", "title": "Missile strike on Kharkiv",
             "published": "2026-11-20T11:00:00Z", "labels": ["01_Ukraine_Conflict"], "domain": "a.com", "lang": "eng"}])
        reads = []
        real = self.sink.read_lines
        self.sink.read_lines = lambda key: (reads.append(key), real(key))[1]
        out = self.call("GET", "/zone", {"entity": "13_Sudan", "filter": "all"})[1]  # today: no stories file yet
        self.assertEqual((out["day"], [s["title"] for s in out["stories"]]),
                         ("2026-11-20", ["RSF drones hit power station in Kassala"]))
        self.assertEqual(len(reads), 1)  # the cycle file was read twice for one request
        out = self.call("GET", "/zone", {"entity": "01_Ukraine_Conflict", "filter": "all"})[1]
        self.assertEqual([s["title"] for s in out["stories"]], ["Missile strike on Kharkiv"])
        self.assertEqual(len(reads), 1)  # another zone, the same kept rows
        # the kept rows expire, and only one day is ever kept
        ondemand._ROWS["at"] -= ondemand.ROWS_TTL + 1
        ondemand.unbuilt_rows(self.sink, date(2026, 11, 20))
        self.assertEqual(len(reads), 2)
        ondemand.unbuilt_rows(self.sink, date(2026, 11, 21))
        self.assertEqual(ondemand._ROWS["day"], date(2026, 11, 21))

    def test_cache_is_capped_and_drops_the_least_recently_used(self):
        for i in range(api.CACHE_MAX + 10):
            api._cached(f"k{i}", 60, lambda i=i: i)
            api._cached("k0", 60, lambda: "recomputed")  # in use throughout: never the one dropped
        self.assertEqual(len(api._CACHE), api.CACHE_MAX)
        self.assertEqual(api._cached("k0", 60, lambda: "recomputed"), 0)
        self.assertNotIn("k1", api._CACHE)
        self.assertIn(f"k{api.CACHE_MAX + 9}", api._CACHE)

    def test_large_kinds_weigh_more_in_the_cache(self):
        for i in range(60):
            api._cached(f"countries:2026-01-{i:02d}", 60, lambda: {"a": 1})
        self.assertEqual(len(api._CACHE), api.CACHE_MAX // api.CACHE_WEIGHT["countries"])
        api._cached("tiers:x", 60, lambda: 1)
        self.assertIn("tiers:x", api._CACHE)

    def test_a_slow_miss_does_not_hold_up_another_key(self):
        import threading
        started, release, got = threading.Event(), threading.Event(), []

        def slow():
            started.set()
            release.wait(5)
            return "slow"
        t = threading.Thread(target=lambda: got.append(api._cached("slow-key", 60, slow)))
        t.start()
        self.assertTrue(started.wait(5))
        self.assertEqual(api._cached("other-key", 60, lambda: "quick"), "quick")  # returned while slow-key is held
        self.assertEqual(got, [])
        release.set()
        t.join()
        self.assertEqual(got, ["slow"])

    def test_a_second_coding_request_is_turned_away_not_queued_for_ever(self):
        api.CODE_WAIT_S, kept = 0.01, api.CODE_WAIT_S
        api._CODE_LOCK.acquire()
        try:
            st, out = self.call("POST", "/code", body={"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"})
        finally:
            api._CODE_LOCK.release()
            api.CODE_WAIT_S = kept
        self.assertEqual((st, FakeCoder.calls), (429, 0))
        self.assertIn("another coding request", out["error"])
        st, out = self.call("POST", "/code", body={"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"})
        self.assertEqual((st, out["coded"]), (200, 25))  # the lock was given back

    def test_a_miss_is_computed_once_when_requests_arrive_together(self):
        import threading
        import time as clock
        calls, out = [], []

        def slow():
            calls.append(1)
            clock.sleep(0.05)
            return "value"
        threads = [threading.Thread(target=lambda: out.append(api._cached("together", 60, slow))) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((len(calls), out), (1, ["value"] * 8))

    def test_headline_filter_and_code_match(self):
        rows = self.sink.read_lines("stories/2026/11/19/stories.jsonl")
        for i in (3, 7, 28):
            rows[i]["title"] = f"RSF drone strike in Sudan number {i}"
        self.sink.write_lines("stories/2026/11/19/stories.jsonl", rows)
        st, out = self.call("GET", "/zone", {"entity": "13_Sudan", "day": "2026-11-19"})
        self.assertEqual([s["story_id"] for s in out["stories"]], ["s03", "s07", "s28"])
        self.assertTrue(all(s["passes_filter"] for s in out["stories"]))
        st, out = self.call("POST", "/code", body={"entity": "13_Sudan", "day": "2026-11-19"})
        self.assertEqual(out["coded"], 3)  # codes what the page shows, not the unfiltered top 25
        self.assertEqual(self.call("GET", "/zone", {"entity": "13_Sudan", "filter": "x"})[0], 400)

    def test_days_summary_entities(self):
        self.sink.write_json("stories/2026/11/19/summary.json", {
            "day": "2026-11-19", "partial": False, "gdelt_articles": 10, "rss_items": 2,
            "entities": {"13_Sudan": {"articles": 10, "stories": 8, "attention": {"z": 2.5}, "alarms": ["attention z 2.5"],
                                      "casualty": {"killed_share": 0.2, "wounded_share": 0.1}, "top": []}}})
        api._CACHE.clear()
        st, out = self.call("GET", "/days")
        self.assertEqual(out["days"], ["2026-11-19"])
        st, out = self.call("GET", "/summary")
        e = out["entities"]["13_Sudan"]
        self.assertEqual((st, e["name"], e["alarms"]), (200, "Sudan", ["attention z 2.5"]))
        self.assertNotIn("killed_share", e)
        self.assertEqual(self.call("GET", "/summary", {"day": "2026-11-18"})[0], 404)
        st, out = self.call("GET", "/entities")
        self.assertEqual(len(out["zones"]) + len(out["topics"]), 21)
        st, out = self.call("GET", "/status")
        self.assertIn("ingest", out)

    def test_errors(self):
        self.assertEqual(self.call("GET", "/zone", {"entity": "nope"})[0], 400)
        self.assertEqual(self.call("GET", "/zone", {"entity": "13_Sudan", "day": "2026-11-21"})[0], 400)
        self.assertEqual(self.call("GET", "/zone", {"entity": "13_Sudan", "day": "2025-01-01"})[0], 400)
        self.assertEqual(self.call("GET", "/elsewhere")[0], 404)
        self.assertEqual(self.call("POST", "/code", body={"entity": "13_Sudan", "day": "2026-11-19"}, ai_on=False)[0], 503)
        self.led.cap = 0.0001
        self.led.alarm_reserve = 0.0
        st, out = self.call("POST", "/code", body={"entity": "13_Sudan", "day": "2026-11-19", "filter": "all"})
        self.assertEqual(st, 429)
        self.assertEqual(FakeCoder.calls, 0)


if __name__ == "__main__":
    unittest.main()
