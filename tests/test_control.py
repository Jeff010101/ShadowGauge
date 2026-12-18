import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from shadowgauge import demo
from shadowgauge.control import migrate, restore
from shadowgauge.integrations import install, load, managed, uninstall

ENTRY = Path(__file__).resolve().parents[1] / "sg.py"
CUSTOM = {"servers": {"custom": {"command": "my-tool", "args": ["--x"]}}}


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".vscode").mkdir()
        (self.root / ".vscode" / "mcp.json").write_text(json.dumps(CUSTOM), "utf-8")
        self.api = self.enterContext(demo.fixture())
        self.cfg = demo.config(self.root, self.api)
        self.cfg.update(client="vscode")
        self.folder = Path(self.cfg.get("folder", self.root / ".git" / "shadowgauge"))
        self.folder.mkdir(parents=True, exist_ok=True)
        self.hook = True
        install(self.folder, ENTRY, dict(self.cfg), self.hook)
        self.m1 = {p: managed(self.root, p).read_bytes() for p in load(self.folder)["manifest"]}
        self.pilot = dict(self.cfg)
        self.pilot.update(pilot="compare", budget=3, wait=12, strategy="execute")

    def tearDown(self):
        self.tmp.cleanup()

    def tree(self):
        return {
            p: p.read_bytes()
            for p in self.root.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(self.root).parts
        }

    def custom_kept(self):
        data = json.loads((self.root / ".vscode" / "mcp.json").read_text("utf-8-sig"))
        self.assertEqual(data["servers"]["custom"], CUSTOM["servers"]["custom"])

    def test_dry_run_changes_nothing(self):
        before, state = self.tree(), (self.folder / "settings.json").read_bytes()
        paths = migrate(self.folder, ENTRY, self.pilot, self.hook, preview=True)
        self.assertTrue(paths)
        self.assertEqual(self.tree(), before)
        self.assertEqual((self.folder / "settings.json").read_bytes(), state)

    def test_migrate_then_restore_is_exact(self):
        self.assertEqual(len(self.m1), 4)
        migrate(self.folder, ENTRY, self.pilot, self.hook)
        current = load(self.folder)
        migrate(self.folder, ENTRY, self.pilot, self.hook)
        self.assertEqual(load(self.folder), current)
        self.assertTrue(load(self.folder).get("pilot"))
        self.custom_kept()
        restore(self.folder, self.root, load(self.folder))
        self.assertFalse(load(self.folder).get("pilot"))
        for p, body in self.m1.items():
            self.assertEqual(managed(self.root, p).read_bytes(), body, p)
        self.custom_kept()

    def test_changed_file_refuses_preflight(self):
        path = next(iter(self.m1))
        dest = managed(self.root, path)
        dest.write_bytes(dest.read_bytes() + b"\n# edited\n")
        before = self.tree()
        with self.assertRaises(ValueError):
            migrate(self.folder, ENTRY, self.pilot, self.hook)
        with self.assertRaises(ValueError):
            migrate(self.folder, ENTRY, self.pilot, self.hook, preview=True)
        self.assertEqual(self.tree(), before)
        self.assertFalse(load(self.folder).get("pilot"))

    def test_uninstall_keeps_custom_config(self):
        migrate(self.folder, ENTRY, self.pilot, self.hook)
        uninstall(self.folder, self.root)
        self.custom_kept()

    def test_pilot_to_continuous_and_restore(self):
        migrate(self.folder, ENTRY, self.pilot, self.hook)
        (self.folder / "paused").touch()
        pilot_state = load(self.folder)
        pilot_files = {p: managed(self.root, p).read_bytes() for p in pilot_state["manifest"]}
        target = dict(self.cfg, paired=True)
        self.assertTrue(migrate(self.folder, ENTRY, target, self.hook, preview=True))
        migrate(self.folder, ENTRY, target, self.hook)
        state = load(self.folder)
        self.assertFalse(state.get("pilot"))
        self.assertTrue(state.get("paired"))
        self.assertTrue((self.folder / "paused").exists())
        self.custom_kept()
        migrate(self.folder, ENTRY, target, self.hook)
        self.assertEqual(load(self.folder), state)
        restore(self.folder, self.root, load(self.folder))
        back = load(self.folder)
        self.assertEqual(back.get("pilot"), "compare")
        self.assertTrue((self.folder / "paused").exists())
        for p, body in pilot_files.items():
            self.assertEqual(managed(self.root, p).read_bytes(), body, p)
        self.custom_kept()


if __name__ == "__main__":
    unittest.main()
