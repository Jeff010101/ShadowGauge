import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import build

GUIDES = ("quickstart.md", "quickstart.zh-CN.md")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


class TrialPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.root = Path(cls._tmp.name)
        cls.path = build.bundle(cls.root / "trial.zip")
        with ZipFile(cls.path) as archive:
            cls.names = sorted(archive.namelist())
            archive.extractall(cls.root / "unpacked")
        cls.unpacked = cls.root / "unpacked"

    def guide(self, name):
        return (self.unpacked / name).read_text(encoding="utf-8")

    def test_exact_files(self):
        self.assertEqual(self.names, sorted(("ShadowGauge.pyz",) + GUIDES))

    def test_executable_contains_only_source(self):
        with ZipFile(self.unpacked / "ShadowGauge.pyz") as package:
            names = package.namelist()
        self.assertIn("__main__.py", names)
        for name in names:
            self.assertTrue(
                name == "__main__.py" or re.fullmatch(r"shadowgauge/[^/]+\.py", name), name
            )

    def test_bundle_is_new_file_only(self):
        with self.assertRaises(FileExistsError):
            build.bundle(self.path)

    def test_executable_runs_standalone(self):
        result = subprocess.run(
            [sys.executable, "-I", "ShadowGauge.pyz", "--help"],
            cwd=self.unpacked,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_local_links_resolve_inside_bundle(self):
        for guide in GUIDES:
            targets = LINK.findall(self.guide(guide))
            self.assertTrue(targets, guide)
            for target in targets:
                if re.match(r"[a-z][a-z0-9+.-]*:", target, re.IGNORECASE):
                    continue
                local = target.split("#", 1)[0]
                self.assertIn(local, self.names, f"{guide}: {target}")

    def test_guides_preview_before_install(self):
        for guide in GUIDES:
            lines = self.guide(guide).splitlines()
            for marker in ("@setup", "${setup[@]}"):
                commands = [line for line in lines if marker in line and "-I" in line]
                self.assertGreaterEqual(len(commands), 2, (guide, marker))
                self.assertIn("--dry-run", commands[0], (guide, marker))
                for command in commands[1:]:
                    self.assertNotIn("--dry-run", command, (guide, marker))


if __name__ == "__main__":
    unittest.main()
