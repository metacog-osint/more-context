import base64
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import bucket_sync


def md5(b: bytes) -> str:
    return base64.b64encode(hashlib.md5(b).digest()).decode("ascii")


class FakeRaw:
    def __init__(self, data: bytes):
        self.buf = io.BytesIO(data)

    def read(self, n, decode_content=True):
        assert decode_content is False, "stored bytes must be read without decoding"
        return self.buf.read(n)


class FakeResp:
    def __init__(self, data: bytes, status=200):
        self.status_code, self.raw = status, FakeRaw(data)


class FakeSession:
    def __init__(self, objects: dict[str, bytes], corrupt: set[str] = frozenset()):
        self.objects, self.corrupt, self.calls = objects, set(corrupt), []

    def get(self, url, headers=None, stream=False, timeout=None):
        assert headers and headers.get("Accept-Encoding") == "gzip"
        name = next(n for n in self.objects if url.endswith("/o/" + bucket_sync.quote(n, safe="") + "?alt=media"))
        self.calls.append(name)
        data = self.objects[name]
        return FakeResp(data[:-1] + b"X" if name in self.corrupt else data)


def listing(objects):
    return [{"name": n, "size": len(b), "md5_hash": md5(b)} for n, b in objects.items()]


@mock.patch.object(bucket_sync.time, "sleep", lambda s: None)
class BucketSyncTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dest = Path(self.td.name) / "objects"
        self.addCleanup(self.td.cleanup)

    def write(self, name, data):
        p = self.dest / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def test_fetches_only_new_and_changed_and_removes_gone(self):
        objs = {"stories/2026/12/01/a.json.gz": b"same", "stories/2026/12/02/b.json.gz": b"new bytes",
                "state/state.json": b"changed"}
        self.write("stories/2026/12/01/a.json.gz", b"same")
        self.write("state/state.json", b"old")
        self.write("cycles/gone.json", b"deleted from the bucket")
        s = FakeSession(objs)
        out = bucket_sync.sync(s, "bkt", listing(objs), self.dest)
        self.assertEqual(sorted(s.calls), ["state/state.json", "stories/2026/12/02/b.json.gz"])
        self.assertEqual(out, {"listed": 3, "kept": 1, "fetched": 2, "fetched_bytes": 16, "removed": 1})
        for n, b in objs.items():
            self.assertEqual((self.dest / n).read_bytes(), b)
        self.assertFalse((self.dest / "cycles").exists())

    def test_same_size_different_bytes_is_fetched(self):
        objs = {"x.gz": b"abcd"}
        self.write("x.gz", b"abce")
        s = FakeSession(objs)
        bucket_sync.sync(s, "bkt", listing(objs), self.dest)
        self.assertEqual(s.calls, ["x.gz"])
        self.assertEqual((self.dest / "x.gz").read_bytes(), b"abcd")

    def test_object_without_md5_is_always_fetched(self):
        objs = {"c.bin": b"composite"}
        self.write("c.bin", b"composite")
        s = FakeSession(objs)
        lst = [{"name": "c.bin", "size": "9"}]
        bucket_sync.sync(s, "bkt", lst, self.dest)
        self.assertEqual(s.calls, ["c.bin"])

    def test_md5_mismatch_fails_and_leaves_no_part_file(self):
        objs = {"bad.gz": b"payload"}
        s = FakeSession(objs, corrupt={"bad.gz"})
        with self.assertRaises(RuntimeError):
            bucket_sync.sync(s, "bkt", listing(objs), self.dest)
        self.assertEqual(len(s.calls), 4)
        self.assertEqual(list(self.dest.rglob("*")), [])

    def test_json_api_field_name_is_read_too(self):
        objs = {"k.gz": b"kept"}
        self.write("k.gz", b"kept")
        s = FakeSession(objs)
        bucket_sync.sync(s, "bkt", [{"name": "k.gz", "size": "4", "md5Hash": md5(b"kept")}], self.dest)
        self.assertEqual(s.calls, [])

    def test_refuses_name_outside_dest(self):
        with self.assertRaises(RuntimeError):
            bucket_sync.sync(FakeSession({}), "bkt", [{"name": "../x", "size": "1", "md5Hash": "a"}], self.dest)


if __name__ == "__main__":
    unittest.main()
