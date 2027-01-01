"""Code stories only when they are needed, and never twice.

The caller is a free alarm in the daily build (`source="alarm"`). The ledger also knows `source="view"`, for stories
that a person asks for; no deployed function uses it. Each call codes at most the top MAX_STORIES stories of one
zone or topic for one UTC day, in one Vertex request, after reserving the estimated cost in the monthly ledger.

Codings are cached at `codings/YYYY/MM/DD/<entity>.jsonl`; stories already there are never sent again.
Stories come from the daily build (`stories/YYYY/MM/DD/stories.jsonl`) or, for a day not built yet, from
that day's cycle files.
"""
from __future__ import annotations

import os
import threading
import time
import weakref
from datetime import date, datetime, timezone

from . import feedlabels, vertex
from .budget import Ledger
from .daily import load_day_rows
from .match import load_catalog
from .stories import build_stories

MAX_STORIES = 25
SAFETY = 1.5  # reservation = estimate x 1.5 (estimator is +-20%; thinking tokens are not estimated)
MODEL = os.environ.get("MC_AI_MODEL", vertex.DEFAULT_MODEL)
ROWS_TTL = 600  # seconds an unbuilt day's rows are kept: ingest adds to the day every 15 minutes
_ROWS: dict = {}  # the one unbuilt day kept: {"sink": weak reference, "day", "at", "rows"}
_ROWS_LOCK = threading.Lock()


def codings_key(entity: str, day: date) -> str:
    return f"codings/{day:%Y/%m/%d}/{entity}.jsonl"


def ai_enabled() -> bool:
    """Cloud switch: Vertex calls from the deployed functions happen only with MC_AI=on."""
    return os.environ.get("MC_AI", "off").lower() == "on"


def load_codings(sink, entity: str, day: date) -> dict[str, dict]:
    key = codings_key(entity, day)
    if not sink.exists(key):
        return {}
    return {c["story_id"]: c for c in sink.read_lines(key)}


def unbuilt_rows(sink, day: date) -> list[dict]:
    """The labelled GDELT rows and the feed rows of a day that has no stories file yet, from its cycle files.

    Reading them is three listings and about a hundred object reads (27 s for one zone page, measured 9 Dec 2026), so
    one copy is kept for ROWS_TTL seconds and serves every zone and topic. Only one day is kept, the last one asked
    for, so a caller cannot fill memory by asking for many days; the lock makes requests that arrive together wait
    for one read instead of each starting their own."""
    with _ROWS_LOCK:
        kept_sink = _ROWS.get("sink")
        if (kept_sink is not None and kept_sink() is sink and _ROWS.get("day") == day
                and time.time() - _ROWS["at"] < ROWS_TTL):
            return _ROWS["rows"]
        _ROWS.clear()  # drop the old day before reading the new one: never two days in memory
        rows, _ = load_day_rows(sink, day)
        rows = [r for r in rows if r.get("kind") == "rss" or (r.get("kind") == "gdelt" and r.get("labels"))]
        _ROWS.update(sink=weakref.ref(sink), day=day, at=time.time(), rows=rows)
        return rows


def day_both(sink, entity: str, day: date) -> tuple[list[dict], list[dict]]:
    """(GDELT stories, feed stories) of one entity and day, each largest first, from one read: the daily build's
    stories file, else the day's cycle files (`unbuilt_rows`)."""
    key = f"stories/{day:%Y/%m/%d}/stories.jsonl"
    if sink.exists(key):
        mine = [r for r in sink.read_lines(key) if r.get("entity") == entity]
        return ([r for r in mine if r.get("kind") == "gdelt"], [r for r in mine if r.get("kind") == "feed"])
    rows = unbuilt_rows(sink, day)
    arts = [r for r in rows if r.get("kind") == "gdelt" and entity in r.get("labels", [])]
    items = feedlabels.prepared([r for r in rows if r.get("kind") == "rss"]).get(entity, [])
    return build_stories(arts), build_stories(items)


def day_stories(sink, entity: str, day: date) -> list[dict]:
    """The entity's stories for `day`, largest first: from the daily build, else built from cycle files."""
    key = f"stories/{day:%Y/%m/%d}/stories.jsonl"
    if sink.exists(key):
        return [r for r in sink.read_lines(key) if r.get("entity") == entity and r.get("kind") == "gdelt"]
    arts = [r for r in unbuilt_rows(sink, day) if r.get("kind") == "gdelt" and entity in r.get("labels", [])]
    return build_stories(arts)


def day_feed_stories(sink, entity: str, day: date) -> list[dict]:
    """The entity's news-feed and saved-search stories for `day`, largest first (pipeline/feedlabels.py)."""
    key = f"stories/{day:%Y/%m/%d}/stories.jsonl"
    if sink.exists(key):
        return [r for r in sink.read_lines(key) if r.get("entity") == entity and r.get("kind") == "feed"]
    items = feedlabels.prepared([r for r in unbuilt_rows(sink, day) if r.get("kind") == "rss"]).get(entity, [])
    return build_stories(items)


def code_entity_day(sink, entity: str, day: date, source: str, ledger: Ledger | None = None,
                    coder_factory=vertex.Coder, top: int = MAX_STORIES, catalog: dict | None = None,
                    story_ids: list[str] | None = None) -> dict:
    """Code the top `top` uncached stories of one entity-day (or the given `story_ids` of that day, at most
    MAX_STORIES). Raises budget.BudgetExceeded when the cap says no."""
    catalog = catalog or load_catalog()
    if entity not in {e["id"] for e in catalog["zones"] + catalog["topics"]}:
        raise ValueError(f"unknown entity {entity}")
    ledger = ledger or Ledger(sink)
    stories = day_stories(sink, entity, day)
    if story_ids is not None:
        wanted = set(story_ids[:MAX_STORIES])
        stories = [s for s in stories if s["story_id"] in wanted]
    stories = stories[:min(top, MAX_STORIES)]
    cached = load_codings(sink, entity, day)
    todo = [s for s in stories if s["story_id"] not in cached]
    out = {"entity": entity, "day": day.isoformat(), "source": source, "stories": len(stories),
           "already_coded": len(stories) - len(todo), "coded": 0, "cost_usd": 0.0, "problems": []}
    if not todo:
        out["codings"] = [cached[s["story_id"]] for s in stories if s["story_id"] in cached]
        return out
    plan = vertex.plan_coding([{**s, "entity": entity} for s in todo], catalog, per_request=MAX_STORIES)
    tin, tout = plan.tokens()
    estimate = vertex.cost(tin, tout, MODEL) * SAFETY
    rid = ledger.reserve(estimate, source)
    coder = coder_factory(model=MODEL, spend_cap_usd=estimate)
    new: list[dict] = []
    try:
        for _req, codings, problems in coder.run(plan, pause_s=0):
            new += codings
            out["problems"] += problems
    finally:
        ledger.settle(rid, coder.spent)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for c in new:
        c.update(day=day.isoformat(), coded_at=stamp, source=source)
        cached[c["story_id"]] = c
    if new:
        sink.write_lines(codings_key(entity, day), list(cached.values()))
    out.update(coded=len(new), cost_usd=round(coder.spent, 6),
               codings=[cached[s["story_id"]] for s in stories if s["story_id"] in cached])
    return out
