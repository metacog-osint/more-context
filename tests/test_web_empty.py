"""web/empty.js: an empty list or a zero says whether its sources were read (tic-doctrine, docs/empty-results.md).

The module is plain JavaScript with no DOM; these tests run it in Node, as tests/test_web_score.py does.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
NODE = shutil.which("node")

RUNNER = """
import * as m from "./empty.mjs";
let raw = "";
process.stdin.on("data", (c) => { raw += c; });
process.stdin.on("end", () => {
  process.stdout.write(JSON.stringify(JSON.parse(raw).map(([fn, args]) => m[fn](...args))));
});
"""

NOW = int(datetime(2026, 12, 31, 4, 0, tzinfo=timezone.utc).timestamp() * 1000)
INGEST = {"last_run": "2026-12-31T03:50:25Z",
          "gdelt_through": {"english": "20261231034500", "translation": "20261231033000"},
          "feeds": {"fresh": 68, "late": 24, "stale": 6}}
BUILT = {"built_at": "2026-12-20T03:21:23Z", "partial": False}


def run(calls: list) -> list:
    with tempfile.TemporaryDirectory() as tmp:
        js = (WEB / "empty.js").read_text(encoding="utf-8").replace("./tic-doctrine.js", "./tic-doctrine.mjs")
        (Path(tmp) / "empty.mjs").write_text(js, encoding="utf-8")
        shutil.copyfile(WEB / "tic-doctrine.js", Path(tmp) / "tic-doctrine.mjs")
        (Path(tmp) / "run.mjs").write_text(RUNNER, encoding="utf-8")
        p = subprocess.run([NODE, "run.mjs"], cwd=tmp, input=json.dumps(calls), capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        if p.returncode:
            raise AssertionError(p.stderr)
        return json.loads(p.stdout)


class PageCopyTest(unittest.TestCase):
    def test_page_serves_the_kit_copy(self):
        kit = (ROOT / "doctrine" / "kit" / "js" / "tic-doctrine.js").read_text(encoding="utf-8")
        self.assertEqual((WEB / "tic-doctrine.js").read_text(encoding="utf-8"), kit,
                         "copy doctrine/kit/js/tic-doctrine.js to web/ after a kit sync")


@unittest.skipUnless(NODE, "node is not installed")
class EmptyStateTest(unittest.TestCase):
    def states(self, calls):
        return [r["state"] for r in run(calls)]

    def test_country_lists(self):
        got = self.states([
            ["countriesEmpty", [{"partial": False}, "2026-12-20T03:21:23Z", "countries", NOW]],
            ["countriesEmpty", [{"partial": True}, "2026-12-20T03:21:23Z", "countries", NOW]],
            ["countriesEmpty", [{"partial": False}, None, "countries", NOW]],
        ])
        self.assertEqual(got, ["nothing_found", "not_read", "not_read"])

    def test_flagged_days(self):
        got = self.states([
            ["relationsEmpty", [{"complete": [True, True]}, INGEST, "flagged days", NOW]],
            ["relationsEmpty", [{"complete": [True, False]}, INGEST, "flagged days", NOW]],
            ["relationsEmpty", [{"complete": [False]}, INGEST, "flagged days", NOW]],
            ["relationsEmpty", [{"complete": [True]}, {}, "flagged days", NOW]],
            ["relationsEmpty", [{"complete": [True]}, {"last_run": "2026-12-25T00:00:00Z"}, "flagged days", NOW]],
        ])
        self.assertEqual(got, ["nothing_found", "partly_read", "not_read", "not_read", "not_read"])

    def test_zone_stories_with_a_source_down(self):
        today = {"day": "2026-12-31", "today": "2026-12-31", "built": False, "summary": None}
        down = {**INGEST, "gdelt_through": {"english": "20261231034500", "translation": "20261229000000"}}
        past = {"day": "2026-12-20", "today": "2026-12-31", "built": True, "summary": BUILT, "ingest": INGEST}
        got = run([
            ["storiesEmpty", [{**today, "ingest": INGEST}, "stories", NOW]],
            ["storiesEmpty", [{**today, "ingest": down}, "stories", NOW]],
            ["storiesEmpty", [{**today, "ingest": {}}, "stories", NOW]],
            ["storiesEmpty", [past, "stories", NOW]],
            ["storiesEmpty", [{**past, "summary": {**BUILT, "partial": True}}, "stories", NOW]],
            ["storiesEmpty", [{**past, "built": False, "summary": None}, "stories", NOW]],
        ])
        self.assertEqual([r["state"] for r in got],
                         ["nothing_found", "partly_read", "not_read", "nothing_found", "partly_read", "not_read"])
        self.assertIn("no current data from GDELT's translated articles", got[1]["sentence"])
        self.assertIn("An empty list here does not mean that nothing happened.", got[1]["sentence"])

    def test_feeds(self):
        today = {"day": "2026-12-31", "today": "2026-12-31"}
        got = self.states([
            ["feedsEmpty", [{**today, "ingest": INGEST}, "feed items", NOW]],
            ["feedsEmpty", [{**today, "ingest": {**INGEST, "feeds": {"fresh": 9, "failing": 1}}}, "feed items", NOW]],
            ["feedsEmpty", [{**today, "ingest": {**INGEST, "feeds": {"failing": 3}}}, "feed items", NOW]],
        ])
        self.assertEqual(got, ["nothing_found", "partly_read", "not_read"])


class FeedEmptyCheckTest(unittest.TestCase):
    """The kit's `tic.py empty` check on a built feed, with and without one source down."""

    def test_built_feed_passes(self):
        sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))
        from tic_doctrine import empty

        from pipeline import feed_v2
        from tests.test_feed_v2 import NOW as BUILT_NOW, countries, summary

        for ctry in (countries(), None):
            fc = feed_v2.build(summary(), ctry, now=BUILT_NOW)
            self.assertEqual(empty.check_json(fc), [])
            self.assertEqual(empty.check_json({**fc, "features": []}), [])
