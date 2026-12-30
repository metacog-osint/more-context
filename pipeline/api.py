"""Public read API for Watchfloor (working name MORE CONTEXT), with on-view coding under the monthly AI cap.

    GET  /status                         AI on/off, this month's spend against the cap, last ingest run
    GET  /entities                       zones and topics: id, name, profile
    GET  /days                           built days, newest first
    GET  /summary?day=<date>             one built day's per-entity measures (newest built day by default)
    GET  /zone?entity=<id>&day=<date>&filter=terms|all
                                         top stories for one zone or topic and day, with any cached codings;
                                         filter=terms (default) keeps stories whose headline names the zone
    POST /code {"entity", "day", "filter"}  code the stories /zone shows that are not coded yet (anyone; capped)
    GET  /countries?day=<date>           every country's attention and violence against its own normal, with the
                                         Rising and Elevated lists and sample headlines (GDELT Events)
    GET  /violent?day=<date>&zone=<id>|cc=<FIPS>
                                         violent events placed in a zone's countries (or one country), for the map:
                                         `events` holds at most MAX_VIOLENT, those with the most sources first,
                                         `shown` is their number and `total` every event that qualifies
    GET  /feed?day=<date>                one built day in feed contract v2 (tic-feed/2, GeoJSON) for COP and other
                                         programs, from the same data as /summary and /countries (pipeline/feed_v2.py)
    GET  /relations?zone=<id>&day=<date>&days=<14-120>&detail=1
                                         relations between the zone's pairs of countries from GDELT Events:
                                         articles each way, conflict share, Goldstein, tone, z against their own
                                         normal, flagged days (pipeline/relations.py); without zone, the pairs
    GET  /suite?entity=<id>              what the suite's other programs report now for a zone or topic (Cordon,
                                         Noisefloor, Elements, Vigil, Verdict), linked to them, never counted here
                                         (pipeline/suite.py; doctrine kit tips)
    GET  /feeds/<path>                   Atom and JSON Feed files of the newest /feed, by kind, zone, topic and
                                         country, and the page listing them (pipeline/site_feeds.py; not JSON, so
                                         served by feeds_file, not handle)

Anyone may call it (26 Oct 2026). Spending is bounded by the ledger (pipeline/budget.py): $5 a month,
on-view work at most $0.50 a day and never the last $1 (kept for alarms). A request codes at most 25 stories
that Watchfloor already stored; callers cannot send their own text to the model.
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone

from . import countries as countries_mod
from . import measures, ondemand, statestore
from .budget import BudgetExceeded, Ledger
from .match import load_catalog
from .relevance import TermMatcher
from .stories import title_from_url

MAX_AGE_DAYS = 120
STORY_FIELDS = ("story_id", "title", "first_seen", "articles", "outlets", "languages", "groups", "killed_articles")
FEED_FIELDS = ("story_id", "title", "first_seen", "articles", "outlets", "outlet_names", "groups")
MAX_FEED_STORIES = 20
MAX_VIOLENT = 400
VIOLENT_FIELDS = ("id", "day", "code", "a1", "a2", "place", "cc", "adm1", "lat", "lon", "root", "sources", "articles", "url")
CODING_FIELDS = ("relevance", "belongs_to", "event_type", "quad", "direction", "source_actor", "target_actor",
                 "place", "country", "killed", "wounded", "casualty_source", "indicator_ids", "frame",
                 "confidence", "gist", "model", "coded_at", "source")
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "3600"}
CACHE_MAX = 256  # units. Callers choose the keys (day, zone, country), so the cache drops its least recently used
#                  entries past this. Most entries are one unit (a few KB to about 0.3 MB); the large kinds weigh
#                  more (CACHE_WEIGHT), so the whole stays near 100 MB of the instance's 512 whatever is asked for.
#                  One /feed alone uses about 38 small entries (35 days of tiers), which a smaller cap would churn.
CACHE_WEIGHT = {"countries": 8, "relations_series": 8, "violent": 2, "feeds": 8}  # by the key's first part
CODE_WAIT_S = 60  # how long a coding request waits for the one before it, well inside the 120 s request limit
ZONE_TTL_OPEN, ZONE_TTL_BUILT = 600, 3600
FEEDS_TTL = 900  # /feeds/: rebuilt at most every 15 minutes, from the newest built day  # /zone: today and yesterday still change; an older day is built
_CACHE: OrderedDict[str, tuple[float, object]] = OrderedDict()
_CACHE_LOCK = threading.Lock()  # guards _CACHE itself
_FILL_LOCKS: dict[str, threading.Lock] = {}  # one per key: requests for the same miss share one read, and a slow
#                                              miss never holds up a different key
_CODE_LOCK = threading.Lock()  # one coding request at a time: two at once could send the same stories twice
_MATCHER: TermMatcher | None = None


class BadRequest(ValueError):
    pass


def _fresh(key: str, ttl: float):
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < ttl:
            _CACHE.move_to_end(key)
            return hit
    return None


def _cached(key: str, ttl: float, fn):
    """`fn()` kept for `ttl` seconds under `key`, in a cache of at most CACHE_MAX entries (least recently used
    out first). Safe when requests run in threads: a miss is computed once, under that key's own lock. `fn` must
    not ask for the same key again."""
    hit = _fresh(key, ttl)
    if hit:
        return hit[1]
    with _fill_lock(key):
        hit = _fresh(key, ttl)  # another request filled it while this one waited
        if hit:
            return hit[1]
        value = fn()
        if value is not None:  # a day asked for before it is built must not stay "not found" for the ttl
            with _CACHE_LOCK:
                _CACHE[key] = (time.time(), value)
                _CACHE.move_to_end(key)
                while len(_CACHE) > 1 and sum(_weight(k) for k in _CACHE) > CACHE_MAX:
                    _CACHE.popitem(last=False)
    return value


def _weight(key: str) -> int:
    return CACHE_WEIGHT.get(key.split(":", 1)[0], 1)


def _fill_lock(key: str) -> threading.Lock:
    with _CACHE_LOCK:
        if len(_FILL_LOCKS) > 4 * CACHE_MAX:  # callers choose the keys: start again rather than grow. A lock
            _FILL_LOCKS.clear()               # dropped while held costs one repeated read at worst.
        return _FILL_LOCKS.setdefault(key, threading.Lock())


def _forget(key: str) -> None:
    with _CACHE_LOCK:
        _CACHE.pop(key, None)


def _matcher() -> TermMatcher:
    global _MATCHER
    if _MATCHER is None:
        _MATCHER = TermMatcher()
    return _MATCHER


def _entity(value, catalog) -> str:
    ids = {e["id"] for e in catalog["zones"] + catalog["topics"]}
    if value not in ids:
        raise BadRequest("unknown entity")
    return value


def _day(value, today: date) -> date:
    try:
        d = date.fromisoformat(value) if value else today
    except (TypeError, ValueError):
        raise BadRequest("day must be YYYY-MM-DD")
    if d > today or d < today - timedelta(days=MAX_AGE_DAYS):
        raise BadRequest(f"day must be within the last {MAX_AGE_DAYS} days")
    return d


def _filter(value) -> bool:
    if value in (None, "", "terms"):
        return True
    if value == "all":
        return False
    raise BadRequest("filter must be terms or all")


def _story(s: dict, coding: dict | None, passes: bool) -> dict:
    out = {k: s.get(k) for k in STORY_FIELDS}
    out["sample_urls"] = [u for u in (s.get("sample_urls") or [])[:3] if u.startswith(("http://", "https://"))]
    out["passes_filter"] = passes
    out["coding"] = {k: coding.get(k) for k in CODING_FIELDS} if coding else None
    return out


def _feed(s: dict) -> dict:
    out = {k: s.get(k) for k in FEED_FIELDS}
    out["sample_urls"] = [u for u in (s.get("sample_urls") or [])[:3] if u.startswith(("http://", "https://"))]
    return out


def built_days(sink) -> list[str]:
    keys = sink.list("stories/")
    days = {k[len("stories/"):len("stories/") + 10].replace("/", "-") for k in keys if k.endswith("/summary.json")}
    return sorted(days, reverse=True)


def zone_stories(sink, eid: str, d: date, filtered: bool, stories: list[dict] | None = None) -> list[tuple[dict, bool]]:
    """The stories /zone shows and /code codes: up to 25, largest first, optionally headline-filtered."""
    m = _matcher()
    out = []
    for s in (ondemand.day_stories(sink, eid, d) if stories is None else stories):
        passes = m.hit(eid, s.get("title") or "")
        if passes or not filtered:
            out.append((s, passes))
        if len(out) == ondemand.MAX_STORIES:
            break
    return out


def zone_view(sink, eid: str, d: date, filtered: bool, today: date) -> tuple[list[tuple[dict, bool]], list[dict]]:
    """(the stories /zone shows and /code codes, the feed stories /zone lists) for one zone or topic and day, from
    one read of the day and then kept: 10 minutes for today and yesterday, an hour for an older, built day. Only
    the stories shown are kept (at most 25 and 20), never the day. Codings are not part of it: they are read on
    every request, so a story coded a moment ago shows as coded."""
    def load():
        stories, feeds = ondemand.day_both(sink, eid, d)
        return zone_stories(sink, eid, d, filtered, stories), feeds[:MAX_FEED_STORIES]
    ttl = ZONE_TTL_OPEN if d >= today - timedelta(days=1) else ZONE_TTL_BUILT
    return _cached(_zone_key(eid, d, filtered), ttl, load)


def _zone_key(eid: str, d: date, filtered: bool) -> str:
    return f"zone:{eid}:{d}:{'terms' if filtered else 'all'}"


def _summary(sink, d: str, catalog) -> dict | None:
    s = sink.read_json(f"stories/{d[:4]}/{d[5:7]}/{d[8:10]}/summary.json")
    if not s:
        return None
    names = {e["id"]: e["name"] for e in catalog["zones"] + catalog["topics"]}
    ctry = sink.read_json(f"stories/{d[:4]}/{d[5:7]}/{d[8:10]}/countries.json")
    zone_violence = (ctry or {}).get("zones") or {}
    ents = {}
    for eid, e in measures.with_zero_entities(s, ctry).items():
        ents[eid] = {
            "name": names.get(eid, eid), "articles": e.get("articles"), "stories": e.get("stories"),
            "filtered_stories": e.get("filtered_stories"), "filtered_articles": e.get("filtered_articles"),
            "inflation": e.get("inflation"), "attention": e.get("attention"),
            "alarms": e.get("alarms") or [], "feed_stories": (s.get("feed_stories") or {}).get(eid),
            "by_group": e.get("by_group"), "top": (e.get("top") or [])[:5],
            "violence": zone_violence.get(eid),
        }
    return {"day": s["day"], "partial": s.get("partial"), "backfill": bool(s.get("backfill")),
            "built_at": s.get("built_at"), "gdelt_articles": s.get("gdelt_articles"), "rss_items": s.get("rss_items"),
            "entities": ents}


def country_days(sink) -> list[str]:
    keys = sink.list("stories/")
    return sorted({k[len("stories/"):len("stories/") + 10].replace("/", "-") for k in keys
                   if k.endswith("/countries.json")}, reverse=True)


def _slug_title(url: str) -> str:
    """Words from the link, or "" when they are mostly ID fragments ("article 996e 5b84 bc04")."""
    t = title_from_url(url)
    words = t.split()
    return "" if not words or sum(any(ch.isdigit() for ch in w) for w in words) * 2 >= len(words) else t


def _tier_history(sink, d: str, days: list[str], catalog: dict, feed_v2) -> list[tuple[str, dict]] | None:
    """Comparable tiers of the built days before `d`, newest first, for the feed's last_change. Read only, each day
    cached for a day. None if any read fails, so the feed then states no last_change rather than a wrong one."""
    def load(day: str):
        stem = f"stories/{day[:4]}/{day[5:7]}/{day[8:10]}"
        s = sink.read_json(f"{stem}/summary.json")
        if not s:
            return None
        c = sink.read_json(f"{stem}/countries.json")
        zones = (c or {}).get("zones") or {}
        lean = {"partial": s.get("partial"), "entities": {
            eid: {"alarms": e.get("alarms") or [], "violence": zones.get(eid)}
            for eid, e in measures.with_zero_entities(s, c).items()}}
        # {"state": None} is a real answer (a day that cannot be compared); _cached does not keep a bare None.
        return {"state": feed_v2.day_states(lean, c, catalog, fips)}

    out = []
    try:
        fips = feed_v2._load("catalog/fips_iso.json")["codes"]
        for day in [x for x in days if x < d][:feed_v2.LOOKBACK_DAYS]:
            hit = _cached(f"tiers:{day}", 86400, lambda: load(day))
            if hit is None:
                return None
            if hit["state"] is not None:
                out.append((day, hit["state"]))
    except Exception:  # the feed must still be served
        return None
    return out


VIOLENT_SAMPLES = 2


def violent_samples(rows: list[dict], ccs: set[str], n: int = VIOLENT_SAMPLES) -> dict[str, list[dict]]:
    """Example headlines for the violence rows: per country, the articles of the day's placed violent events there
    (the events the map shows), lead-paragraph events first, then by sources and articles. Only links whose words
    read as a headline are kept, and one headline is shown once."""
    best: dict[str, dict[str, tuple]] = {}
    for r in rows:
        cc, url = r.get("cc"), str(r.get("url") or "")
        if cc not in ccs or r.get("lat") is None or r.get("lon") is None or not url.startswith(("http://", "https://")):
            continue
        key = (1 if r.get("root") else 0, r.get("sources") or 0, r.get("articles") or 0)
        b = best.setdefault(cc, {})
        if url not in b or key > b[url]:
            b[url] = key
    out = {}
    for cc, b in best.items():
        picked, seen = [], set()
        for url, _ in sorted(b.items(), key=lambda kv: (tuple(-x for x in kv[1]), kv[0])):
            title = _slug_title(url)
            if title and title.lower() not in seen:
                seen.add(title.lower())
                picked.append({"url": url, "title": title})
                if len(picked) == n:
                    break
        out[cc] = picked
    return out


def _countries(sink, d: str) -> dict | None:
    stem = f"stories/{d[:4]}/{d[5:7]}/{d[8:10]}"
    c = sink.read_json(f"{stem}/countries.json")
    if not c:
        return None
    samples = {cc: [{"url": u, "title": _slug_title(u)} for u in urls if u.startswith(("http://", "https://"))]
               for cc, urls in (c.get("samples") or {}).items()}
    lists = c.get("lists") or {}
    vccs = {cc for l in (lists.get("violent") or {}).values() for cc in (l or [])}
    vsamples = {}
    if vccs:
        try:
            rows = sink.read_lines(f"{stem}/violent.jsonl") if sink.exists(f"{stem}/violent.jsonl") else []
            vsamples = {cc: [] for cc in vccs} | violent_samples(rows, vccs)
        except Exception:  # the counts must still be served; the page then falls back to any-topic examples
            vsamples = None
    return {"day": c["day"], "partial": c.get("partial"), "files": c.get("files"), "scored": c.get("scored"),
            "lists": lists, "countries": c.get("countries") or {}, "samples": samples,
            "violent_samples": vsamples}


def _violent(sink, d: date, ccs: set[str], zones: list[str] | None = None) -> dict:
    """Placed violent events in `ccs`; for zones, the same events the zone violence measure counts (the zone's
    violence scope, and a headline that names the zone). `events` stops at MAX_VIOLENT, most sources first (then
    most articles); `total` counts them all."""
    rows = sink.read_lines(f"stories/{d:%Y/%m/%d}/violent.jsonl") if sink.exists(f"stories/{d:%Y/%m/%d}/violent.jsonl") else []
    rows = [r for r in rows if r.get("lat") is not None and r.get("lon") is not None
            and str(r.get("url", "")).startswith(("http://", "https://"))]
    if zones:
        scopes, m = countries_mod.violence_scopes(), _matcher()
        rows = [r for r in rows if any((r.get("cc") in scopes[z][0] or r.get("adm1") in scopes[z][1])
                                       and m.hit(z, title_from_url(r["url"])) for z in zones)]
    else:
        rows = [r for r in rows if r.get("cc") in ccs]
    rows.sort(key=lambda r: (-(r.get("sources") or 0), -(r.get("articles") or 0)))
    events = [{k: r.get(k) for k in VIOLENT_FIELDS} for r in rows[:MAX_VIOLENT]]
    return {"events": events, "shown": len(events), "total": len(rows)}


def _ingest_status(read_state) -> dict:
    st = read_state() or {}
    lr = st.get("last_run") or {}
    fh = st.get("feed_health") or {}
    counts: dict[str, int] = {}
    for p in fh.get("sources", []):
        counts[p.get("status", "?")] = counts.get(p.get("status", "?"), 0) + 1
    return {"last_run": lr.get("run_at"), "rows_written": (lr.get("written") or {}).get("rows"),
            "gdelt_through": {k: (v or {}).get("through") for k, v in (lr.get("gdelt") or {}).items()},
            "feeds": counts, "first_data_day": st.get("first_data_day"),
            "last_story_day": (st.get("stories") or {}).get("last_day")}


def handle(method: str, path: str, params: dict, body: dict | None, sink, *, ai_on: bool | None = None,
           ledger: Ledger | None = None, code=ondemand.code_entity_day, catalog: dict | None = None,
           today: date | None = None, read_state=None) -> tuple[int, dict]:
    """(HTTP status, JSON body). Pure function of its inputs, so it is tested without a server. `read_state`
    returns the ingest state (statestore.py); by default the sink's `state/state.json`."""
    catalog = catalog or load_catalog()
    read_state = read_state or (lambda: sink.read_json(statestore.STATE_KEY))
    ledger = ledger or Ledger(sink)
    ai_on = ondemand.ai_enabled() if ai_on is None else ai_on
    today = today or datetime.now(timezone.utc).date()
    path = "/" + path.strip("/")
    try:
        if method == "GET" and path == "/status":
            return 200, {"ai": "on" if ai_on else "off", "budget": ledger.status(),
                         "ingest": _cached("ingest", 60, lambda: _ingest_status(read_state))}
        if method == "GET" and path == "/entities":
            return 200, {k: [{"id": e["id"], "name": e["name"], "profile": e.get("profile", ""),
                              **({"map": e["map"]} if e.get("map") else {}),
                              **({"countries": e["countries"]} if e.get("countries") else {})} for e in catalog[k]]
                         for k in ("zones", "topics")}
        if method == "GET" and path == "/days":
            return 200, {"days": _cached("days", 300, lambda: built_days(sink)), "today": today.isoformat()}
        if method == "GET" and path == "/summary":
            days = _cached("days", 300, lambda: built_days(sink))
            d = params.get("day") or (days[0] if days else None)
            if not d:
                return 404, {"error": "no day built yet"}
            d = _day(d, today).isoformat()
            out = _cached(f"summary:{d}", 3600, lambda: _summary(sink, d, catalog))
            if out and not any(e.get("violence") for e in out["entities"].values()):
                _forget(f"summary:{d}")  # country counts land seconds after the stories: look again next time
            return (200, out) if out else (404, {"error": f"no summary for {d}"})
        if method == "GET" and path == "/zone":
            eid, d = _entity(params.get("entity"), catalog), _day(params.get("day"), today)
            filtered = _filter(params.get("filter"))
            shown, feeds = zone_view(sink, eid, d, filtered, today)
            cached = ondemand.load_codings(sink, eid, d)
            return 200, {"entity": eid, "day": d.isoformat(), "filter": "terms" if filtered else "all",
                         "stories": [_story(s, cached.get(s["story_id"]), p) for s, p in shown],
                         "coded": sum(1 for s, _ in shown if s["story_id"] in cached),
                         "feeds": [_feed(s) for s in feeds]}
        if method == "POST" and path == "/code":
            body = body or {}
            eid, d = _entity(body.get("entity"), catalog), _day(body.get("day"), today)
            filtered = _filter(body.get("filter"))
            if not ai_on:
                return 503, {"error": "AI coding is switched off", "budget": ledger.status()}
            ids = [s["story_id"] for s, _ in zone_view(sink, eid, d, filtered, today)[0]]
            if not _CODE_LOCK.acquire(timeout=CODE_WAIT_S):
                return 429, {"error": "another coding request is still running; try again in a minute",
                             "budget": ledger.status()}
            try:
                r = code(sink, eid, d, "view", ledger=ledger, story_ids=ids)
            except BudgetExceeded:
                return 429, {"error": "AI budget for now is used up; stories stay readable without coding",
                             "budget": ledger.status()}
            finally:
                _CODE_LOCK.release()
            if r["stories"] < len(ids):  # the day was regrouped since the page was kept: show it afresh next time
                _forget(_zone_key(eid, d, filtered))
            return 200, {k: r[k] for k in ("entity", "day", "stories", "already_coded", "coded", "cost_usd")}
        if method == "GET" and path == "/countries":
            days = _cached("country_days", 300, lambda: country_days(sink))
            d = params.get("day") or (days[0] if days else None)
            if not d:
                return 404, {"error": "no country day built yet"}
            d = _day(d, today).isoformat()
            out = _cached(f"countries:{d}", 3600, lambda: _countries(sink, d))
            return (200, {**out, "days": days}) if out else (404, {"error": f"no country counts for {d}"})
        if method == "GET" and path == "/violent":
            d = _day(params.get("day"), today)
            zones = None
            if params.get("zone") == "all":
                zones = [z["id"] for z in catalog["zones"]]
                ccs = {cc for z in catalog["zones"] for cc in z.get("countries", [])}
            elif params.get("zone"):
                eid = _entity(params.get("zone"), catalog)
                zone = next((z for z in catalog["zones"] if z["id"] == eid), None)
                if not zone:
                    raise BadRequest("violent events are for zones, not topics")
                zones, ccs = [eid], set(zone.get("countries", []))
            elif params.get("cc"):
                cc = str(params.get("cc")).upper()
                if not (len(cc) == 2 and cc.isalpha()):
                    raise BadRequest("cc must be a two-letter FIPS code")
                ccs = {cc}
            else:
                raise BadRequest("give zone or cc")
            key = f"violent:{d}:{','.join(zones or sorted(ccs))}"
            return 200, {"day": d.isoformat(), "countries": sorted(ccs),
                         **_cached(key, 3600, lambda: _violent(sink, d, ccs, zones))}
        if method == "GET" and path == "/feed":
            from . import feed_v2  # imported here so a doctrine-kit problem can only affect this route
            days = _cached("days", 300, lambda: built_days(sink))
            d = params.get("day") or (days[0] if days else None)
            if not d:
                return 404, {"error": "no day built yet"}
            d = _day(d, today).isoformat()
            summary = _cached(f"summary:{d}", 3600, lambda: _summary(sink, d, catalog))
            if not summary:
                return 404, {"error": f"no summary for {d}"}
            if not any(e.get("violence") for e in summary["entities"].values()):
                _forget(f"summary:{d}")  # country counts land seconds after the stories
            ctry = _cached(f"countries:{d}", 3600, lambda: _countries(sink, d))
            return 200, feed_v2.build(summary, ctry, catalog=catalog,
                                      history=_tier_history(sink, d, days, catalog, feed_v2))
        if method == "GET" and path == "/relations":
            from . import relations
            cat = relations.catalog()
            if not params.get("zone"):
                return 200, {"zones": cat.get("zones", {}), "names": cat.get("names", {}),
                             "version": cat.get("version"), "method": relations.method()}
            eid = _entity(params.get("zone"), catalog)
            end = _day(params.get("day"), today) if params.get("day") else None
            try:
                n = min(max(int(params.get("days") or 90), 14), relations.SERIES_DAYS)
            except ValueError:
                raise BadRequest("days must be a number")
            series = _cached("relations_series", 1800, lambda: sink.read_json(relations.SERIES_KEY))
            if not series:
                return 404, {"error": "no relations built yet"}
            detail = params.get("detail") in ("1", "true")
            if detail or n != 90:  # only the page's own view is kept; the rest is worked out from the kept series
                out = relations.zone_view(series, eid, end, n, detail=detail)
            else:
                out = _cached(f"relations:{eid}:{end}", 1800, lambda: relations.zone_view(series, eid, end, n))
            return (200, out) if out else (404, {"error": "no pairs of countries named for this zone"})
        if method == "GET" and path == "/suite":
            from . import suite  # imported here so a doctrine-kit or network problem can only affect this route
            eid = _entity(params.get("entity"), catalog)
            return 200, suite.for_entity(eid, suite.snapshot())
        return 404, {"error": "not found"}
    except BadRequest as e:
        return 400, {"error": str(e)}


def feeds_file(path: str, sink, *, catalog: dict | None = None, today: date | None = None) -> tuple[int, str, str]:
    """(HTTP status, body, content type) for GET /feeds/<path>: one of the files site_feeds.build makes from the
    newest /feed, kept for FEEDS_TTL. Only names that build made are served."""
    rel = path.strip("/")
    if rel != "feeds" and not rel.startswith("feeds/"):
        return 404, json.dumps({"error": "not found"}), "application/json"
    rel = rel[len("feeds"):].strip("/")
    catalog = catalog or load_catalog()

    def load():
        from . import site_feeds  # imported here so a doctrine-kit problem can only affect this route
        st, feed = handle("GET", "/feed", {}, None, sink, ai_on=False, catalog=catalog, today=today)
        return site_feeds.build(feed, catalog) if st == 200 else None

    files = _cached("feeds", FEEDS_TTL, load)
    if files is None:
        return 503, json.dumps({"error": "no day built yet"}), "application/json"
    hit = files.get(rel)
    if hit is None:
        return 404, json.dumps({"error": "no such feed; see /feeds/"}), "application/json"
    return 200, hit[0], hit[1]
