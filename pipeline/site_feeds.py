"""Subscribable feeds for Watchfloor: Atom and JSON Feed files built from the /feed document by the doctrine kit's
feeds builder (doctrine/kit/python/tic_doctrine/feeds.py), served by mc-api at /feeds/<path> and on the website
through a Hosting rewrite of /feeds/**.

    /feeds/                       a page listing every feed
    /feeds/index.json             every file (format tic-feeds/1), for the sitecheck
    /feeds/feed.xml, feed.json    every item: each new item and each change in its tier
    /feeds/anomalies.xml, .json   anomaly items only
    /feeds/kind/<kind>.xml        zone, topic, country or summary items
    /feeds/zone/<zone>.xml        one zone (every zone has a file, even with no entry this day)
    /feeds/topic/<topic>.xml      one topic
    /feeds/country/<iso>.xml      items naming one country (ISO 3166-1 alpha-2, lower case)

Nothing is stored: the files are rebuilt from the newest built day when the /feed document changes. An entry's id is
made from the item's subject_id and its tier, so a reader sees a zone's move from routine to anomaly as a new entry.
"""
from __future__ import annotations

import html
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))
from tic_doctrine import feeds as kit_feeds  # noqa: E402

SITE = "https://watchfloor.theintelligence.company"
TITLE = "Watchfloor"
FOLDER = "feeds"  # served at <SITE>/feeds/
KINDS = ["zone", "topic", "country", "summary"]
TYPES = {".xml": "application/atom+xml; charset=utf-8", ".json": "application/feed+json; charset=utf-8"}
PAGE_TYPE = "text/html; charset=utf-8"
INDEX_TYPE = "application/json; charset=utf-8"


def _names(catalog: dict) -> tuple[dict, dict]:
    zones = {z["id"]: z.get("name") or z["id"] for z in catalog.get("zones") or []}
    topics = {t["id"]: t.get("name") or t["id"] for t in catalog.get("topics") or []}
    return zones, topics


def _iso_codes() -> list[str]:
    codes = json.loads((ROOT / "catalog" / "fips_iso.json").read_text(encoding="utf-8"))["codes"]
    return sorted({v["iso"] for v in codes.values() if v.get("iso")})


def _labelled(feed: dict, zones: dict, topics: dict) -> dict:
    """A copy of the feed whose zone and topic items carry their name under _feeds, for grouping, and whose entries
    link to the item's own page. Country codes go lower case in file names (country/ua.xml) through the kit's
    slug. The /feed document itself is not changed."""
    out = dict(feed)
    feats = []
    for f in feed.get("features") or []:
        p = dict((f or {}).get("properties") or {})
        parts = str(p.get("subject_id") or "").split(":")
        if len(parts) >= 3 and parts[1] == "zone" and parts[2] in zones:
            p["_feeds"] = {"zone": zones[parts[2]]}
        elif len(parts) >= 3 and parts[1] == "topic" and parts[2] in topics:
            p["_feeds"] = {"topic": topics[parts[2]]}
        if p.get("link"):  # the kit links an entry to visual.url; the item's own page (its zone, its day) is better
            p["visual"] = {**(p.get("visual") if isinstance(p.get("visual"), dict) else {}), "url": p["link"]}
        feats.append({**f, "properties": p})
    out["features"] = feats
    return out


def page(index: dict) -> str:
    """The /feeds/ page: every feed, Atom linked by its title, JSON Feed beside it."""
    return ("<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<meta name=\"robots\" content=\"noindex, nofollow\">"
            f"<title>{TITLE} feeds</title><link rel=\"stylesheet\" href=\"/style.css\">\n"
            + kit_feeds.alternate_links(index, SITE) + "\n</head><body><main class=\"wrap\">\n"
            f"<h1>{TITLE} feeds</h1>\n<p>Subscribe in any feed reader. Each feed carries a new entry when an item "
            "first appears and each time its tier changes. Items are measurements of news attention and violence "
            "against their own normal, from the newest built day; an anomaly is unusual for that zone or country, "
            "not a warning.</p>\n" + kit_feeds.subscribe_html(index, SITE)
            + f"\n<p><a href=\"/\">Back to {html.escape(TITLE)}</a></p>\n</main></body></html>\n")


def build(feed: dict, catalog: dict) -> dict[str, tuple[str, str]]:
    """Every feed file for one /feed document: {path under /feeds/: (body, content type)}."""
    zones, topics = _names(catalog)
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / FOLDER
        index = kit_feeds.build(
            _labelled(feed, zones, topics), out, site=SITE, title=TITLE,
            by=[("kind", "id:2"), ("zone", "_feeds.zone"), ("topic", "_feeds.topic"), ("country", "countries")],
            views=[("anomalies", "tier", ["anomaly", "warning"])],
            known={"kind": KINDS, "zone": list(zones.values()), "topic": list(topics.values()),
                   "country": _iso_codes()})
        files = {}
        for f in index["feeds"]:
            rel = f["path"].split("/", 1)[1]
            files[rel] = ((out / rel).read_text(encoding="utf-8"), TYPES[Path(rel).suffix])
        files["index.json"] = ((out / "index.json").read_text(encoding="utf-8"), INDEX_TYPE)
    files[""] = (page(index), PAGE_TYPE)
    files["index.html"] = files[""]
    return files


def problems(files: dict[str, tuple[str, str]]) -> list[str]:
    """What the kit's checks find wrong with the built files (empty when every feed is valid)."""
    bad = []
    for rel, (body, ctype) in files.items():
        if rel.endswith(".xml"):
            bad += [f"{rel}: {p}" for p in kit_feeds.check_atom(body)]
        elif rel.endswith(".json") and rel != "index.json":
            bad += [f"{rel}: {p}" for p in kit_feeds.check_jsonfeed(json.loads(body))]
    return bad
