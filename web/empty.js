// What an empty list or a zero on the page means: nothing found, or sources that were not read (tic-doctrine,
// docs/empty-results.md). Each function turns what the API already sends into the kit's health record and returns the
// kit's state and sentence. No DOM, so the tests run it in Node.
import { emptyResult } from "./tic-doctrine.js";

const FRESH_HOURS = 6; // GDELT publishes every 15 minutes; a newest file older than this is out of date

const read = (at) => ({ state: "fresh", checked_at: at, last_ok: at });
const unread = (at) => ({ state: "failing", checked_at: at, last_ok: null });
const iso = (s) => (s ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}T${s.slice(8, 10)}:${s.slice(10, 12)}:00Z` : null);

// One stored day: `builtAt` is when it was read, so the record is judged as of then, however long ago that was.
function stored(lanes, health, what, builtAt, now) {
  return emptyResult(health, lanes, what, builtAt || now);
}

/** A list of countries for one built day (/countries). A partial day has no scores, so its lists are empty. */
export function countriesEmpty({ partial }, builtAt, what, now = Date.now()) {
  const lanes = { events: partial ? "GDELT's event files for all of that day" : "GDELT's event files" };
  const at = builtAt || null;
  return stored(lanes, { events: partial || !at ? unread(at) : read(at) }, what, at, now);
}

/** The flagged days of a zone's relations (/relations): incomplete days are never flagged. */
export function relationsEmpty({ complete = [] }, ingest, what, now = Date.now()) {
  const done = complete.filter(Boolean).length;
  const gaps = complete.length - done;
  const last = (ingest && ingest.last_run) || null;
  const lanes = {}, health = {};
  if (done || !gaps) {
    lanes.done = `GDELT's event files for ${done} complete ${done === 1 ? "day" : "days"}`;
    health.done = last ? read(last) : unread(null);
  }
  if (gaps) {
    lanes.gaps = `GDELT's event files for ${gaps} incomplete ${gaps === 1 ? "day" : "days"}`;
    health.gaps = unread(last);
  }
  return emptyResult(health, lanes, what, now);
}

// A day that is not today: built from a whole day, from part of one, or not built at all.
function pastDay(source, { built, summary }, what, now) {
  const at = (summary && summary.built_at) || null;
  if (!built || !at) return emptyResult({ day: unread(null) }, { day: `${source} for that day` }, what, now);
  if (summary.partial) {
    return stored({ rest: `${source} for part of that day`, gap: `${source} for the rest of it` },
      { rest: read(at), gap: unread(at) }, what, at, now);
  }
  return stored({ day: source }, { day: read(at) }, what, at, now);
}

/** A zone's GDELT stories for one day. `ingest` is /status's ingest, `summary` is /summary for a built day. */
export function storiesEmpty({ day, today, built, summary, ingest }, what, now = Date.now()) {
  if (day !== today) return pastDay("GDELT's articles", { built, summary }, what, now);
  const through = (ingest && ingest.gdelt_through) || {};
  const last = (ingest && ingest.last_run) || null;
  const lanes = { english: "GDELT's English articles", translation: "GDELT's translated articles" };
  const health = {};
  for (const k of Object.keys(lanes)) {
    const at = iso(through[k]);
    if (!at) health[k] = unread(last);
    else health[k] = { state: now - Date.parse(at) <= FRESH_HOURS * 3600000 ? "fresh" : "stale", checked_at: last, last_ok: at };
  }
  return emptyResult(health, lanes, what, now);
}

/** A zone's feed and search items for one day. Today, feeds that are failing are named as not read. */
export function feedsEmpty({ day, today, built, summary, ingest }, what, now = Date.now()) {
  const name = "Watchfloor's feeds and searches";
  if (day !== today) return pastDay(name, { built, summary }, what, now);
  const counts = (ingest && ingest.feeds) || {};
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const down = (counts.failing || 0) + (counts.never || 0);
  const last = (ingest && ingest.last_run) || null;
  const lanes = {}, health = {};
  if (total > down || !total) {
    lanes.up = name;
    health.up = total && last ? read(last) : unread(last);
  }
  if (down) {
    lanes.down = `${down} failing ${down === 1 ? "feed" : "feeds"}`;
    health.down = unread(last);
  }
  return emptyResult(health, lanes, what, now);
}
