"""A cut-off tar asset fails Archive.restore() with ArchiveError, not a raw tarfile or zlib error."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tic_archive as ta  # noqa: E402


class TruncatedTarTests(unittest.TestCase):
    def test_truncated_tar_raises_archive_error(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / "src"
            src.mkdir()
            (src / "a.txt").write_text("x" * 5000, encoding="utf-8")
            store = ta.DirStore(td / "store")
            arch = ta.Archive(store, "testprog", "raw")
            arch.put(src)
            tar = next(p for p in (td / "store").rglob("*.tar.gz"))
            data = tar.read_bytes()
            tar.write_bytes(data[: len(data) // 2])
            with self.assertRaises(ta.ArchiveError):
                arch.restore(td / "bad")


if __name__ == "__main__":
    unittest.main()
