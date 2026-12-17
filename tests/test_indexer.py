"""Tests for shadowgauge.indexer.select (Python 3.11 unittest)."""

import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from shadowgauge.indexer import select

FILLER = ("#" + " " * 58 + "\n") * 1000  # 60_000 bytes, no keywords
NEEDLE = "def compute():\n    needle_delta = 1\n    return needle_delta\n"
KEY = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n# needle_delta\n"


def make_repo(root, files):
    for name, data in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        (p.write_bytes if isinstance(data, bytes) else p.write_text)(data)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, stderr=subprocess.PIPE)
    return {"root": str(root), "allow": ["*.py"]}


class SelectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name) / "repo"
        root.mkdir()
        files = {f"a/f{i:03d}.py": FILLER for i in range(72)}  # ~4.3MB before z/
        files.update(
            {
                "z/m.py": NEEDLE,
                "z/blob.py": b"\x00\x01needle_delta\x00" * 10,
                "z/keys.py": KEY,
                "z/ignored.py": NEEDLE,
                ".gitignore": "z/ignored.py\n",
                "helper_tool.py": "x = 1\n",
            }
        )
        cls.cfg = make_repo(root, files)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_initial_scan_finds_late_needle_past_4mb(self):
        stats = {}
        result = select(self.cfg, "where is needle_delta computed", stats=stats)
        self.assertIn("z/m.py", result)
        self.assertNotIn("z/blob.py", result)
        self.assertNotIn("z/keys.py", result)
        self.assertNotIn("z/ignored.py", result)

    def test_cache_hits_and_no_raw_text(self):
        with tempfile.TemporaryDirectory() as folder:
            first = select(self.cfg, "needle_delta usage", folder=folder)
            stats = {}
            second = select(self.cfg, "needle_delta usage", folder=folder, stats=stats)
            self.assertIn("z/m.py", first)
            self.assertEqual(first, second)
            self.assertGreater(stats.get("cache_hits", 0), 0)
            raw = (Path(folder) / "index.sqlite").read_bytes()
            self.assertNotIn(b"needle_delta", raw)
            self.assertNotIn(b"compute", raw)
            rows = sqlite3.connect(Path(folder) / "index.sqlite")
            try:
                dump = "\n".join(rows.iterdump())
            finally:
                rows.close()
            self.assertNotIn("needle_delta", dump)
            self.assertNotIn("z/m.py", dump)

    def test_explicit_basename_in_chinese_prompt(self):
        result = select(self.cfg, "请看helper_tool.py里的逻辑")
        self.assertIn("helper_tool.py", result)

    def test_expired_deadline_returns_empty(self):
        self.assertEqual(select(self.cfg, "needle_delta", deadline=time.monotonic() - 1), {})

    def test_invalidation_on_local_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "r"
            root.mkdir()
            folder = Path(tmp) / "cache"
            folder.mkdir()
            cfg = make_repo(root, {"q/m.py": NEEDLE, "q/other.py": "y = 2\n"})
            self.assertIn("q/m.py", select(cfg, "needle_delta", folder=folder))
            (root / "q/m.py").write_text("def compute():\n    replacement_omega_changed = 2\n")
            self.assertNotIn("q/m.py", select(cfg, "needle_delta", folder=folder))
            self.assertIn("q/m.py", select(cfg, "replacement_omega_changed", folder=folder))


if __name__ == "__main__":
    unittest.main()
