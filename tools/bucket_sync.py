#!/usr/bin/env python3
"""bucket_sync.py: bring a local copy of a Cloud Storage bucket up to date with a listing, fetching only what changed.

The weekly backup restores the previous snapshot of the bucket from the private archive into the local folder first
(a download from GitHub, which costs nothing), then runs this with the fresh listing:
  - a local file whose bytes match the listed object (size and MD5) is kept;
  - any other listed object is fetched as stored (gzip kept: no decompressive transcoding) and its MD5 checked;
  - a local file the listing does not name is removed (the object is gone from the bucket; the archive keeps it).
So the folder ends identical to what a full copy would give, while the bucket serves only new and changed objects.

    python -I tools/bucket_sync.py --bucket NAME --listing objects.json --dest work/bucket/objects

The listing is `gcloud storage objects list --format=json(name,size,md5_hash,...)` (gcloud storage names the
fields in snake case; the JSON API's md5Hash is read too). Logs of a public repo are public:
this prints counts and bytes only, never object names.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote

API = "https://storage.googleapis.com/storage/v1/b/{bucket}/o/{name}?alt=media"


def md5_b64(p: Path) -> str:
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return base64.b64encode(h.digest()).decode("ascii")


def md5_of(obj: dict) -> str | None:
    return obj.get("md5_hash") or obj.get("md5Hash")


def matches(p: Path, obj: dict) -> bool:
    """True when the local file holds exactly the listed object's bytes. An object with no MD5 (a composite) never
    matches, so it is always fetched."""
    if not p.is_file() or p.stat().st_size != int(obj["size"]) or not md5_of(obj):
        return False
    return md5_b64(p) == md5_of(obj)


def fetch(session, bucket: str, obj: dict, dest: Path, tries: int = 4) -> int:
    """Download one object's stored bytes to dest (via a temporary name) and check size and MD5. Returns the bytes."""
    url = API.format(bucket=quote(bucket, safe=""), name=quote(obj["name"], safe=""))
    tmp = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for attempt in range(tries):
        try:
            # Accept-Encoding gzip: Cloud Storage then serves a gzip-encoded object as stored, and reading the raw
            # stream with decode_content=False keeps those bytes rather than letting requests unzip them.
            r = session.get(url, headers={"Accept-Encoding": "gzip"}, stream=True, timeout=120)
            if r.status_code != 200:
                raise OSError(f"HTTP {r.status_code}")
            h, n = hashlib.md5(), 0
            with open(tmp, "wb") as f:
                for b in iter(lambda: r.raw.read(1 << 20, decode_content=False), b""):
                    f.write(b)
                    h.update(b)
                    n += len(b)
            if n != int(obj["size"]):
                raise OSError(f"got {n} bytes, listing says {obj['size']}")
            if md5_of(obj) and base64.b64encode(h.digest()).decode("ascii") != md5_of(obj):
                raise OSError("MD5 mismatch")
            os.replace(tmp, dest)
            return n
        except Exception as e:      # network, HTTP or check failure: try again, then give up loudly
            last = e
            tmp.unlink(missing_ok=True)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed after {tries} tries: {type(last).__name__}: {last}")


def sync(session, bucket: str, listing: list[dict], dest: Path) -> dict:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    wanted = {}
    for obj in listing:
        p = (dest / obj["name"]).resolve()
        if root not in p.parents:
            raise RuntimeError("refusing an object name outside the destination folder")
        wanted[p] = obj
    removed = 0
    for p in sorted(root.rglob("*"), reverse=True):
        if p.is_file() and p not in wanted:
            p.unlink()
            removed += 1
        elif p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    kept = fetched = fetched_bytes = 0
    for p, obj in wanted.items():
        if matches(p, obj):
            kept += 1
            continue
        fetched_bytes += fetch(session, bucket, obj, p)
        fetched += 1
    return {"listed": len(wanted), "kept": kept, "fetched": fetched, "fetched_bytes": fetched_bytes,
            "removed": removed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--listing", required=True, help="JSON list of objects (name, size, md5_hash)")
    ap.add_argument("--dest", required=True)
    a = ap.parse_args(argv)
    listing = json.loads(Path(a.listing).read_text(encoding="utf-8"))
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/devstorage.read_only"])
    try:
        s = sync(AuthorizedSession(creds), a.bucket, listing, Path(a.dest))
    except Exception as e:
        print(f"::error::bucket-sync: {e}", file=sys.stderr)
        return 1
    print(f"bucket-sync: {s['listed']} listed, {s['kept']} kept from the archive, {s['fetched']} fetched "
          f"({s['fetched_bytes']:,} bytes from the bucket), {s['removed']} removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
