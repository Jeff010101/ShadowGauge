import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from shadowgauge.outcome_lock import owner

ROOT = Path(__file__).resolve().parents[1]

HOLDER = """
import sys
from pathlib import Path
from shadowgauge.outcome_lock import owner

with owner(Path(sys.argv[1]), "s") as got:
    print(got, flush=True)
    sys.stdin.readline()
"""


class OutcomeLockTests(unittest.TestCase):
    def test_exclusive_per_session_and_reusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with owner(folder, "a") as first:
                self.assertTrue(first)
                with owner(folder, "a") as second:
                    self.assertFalse(second)
                with owner(folder, "b") as other:
                    self.assertTrue(other)
            locks = list(folder.glob("*.lock"))
            self.assertEqual(len(locks), 2)
            with owner(folder, "a") as again:
                self.assertTrue(again)

    def test_other_process_excludes_and_crash_releases(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            child = subprocess.Popen(
                [sys.executable, "-c", HOLDER, str(folder)],
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            try:
                self.assertEqual(child.stdout.readline().strip(), "True")
                with owner(folder, "s") as got:
                    self.assertFalse(got)
                child.kill()
                child.wait()
                with owner(folder, "s") as got:
                    self.assertTrue(got)
            finally:
                child.kill()
                child.wait()
                child.stdin.close()
                child.stdout.close()


if __name__ == "__main__":
    unittest.main()
