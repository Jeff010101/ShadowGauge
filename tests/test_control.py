import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from shadowgauge import demo, handoff, integrations
from shadowgauge.control import migrate, restore
from shadowgauge.core import Engine
from shadowgauge.integrations import install, load, managed, session_start, uninstall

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

    def test_guidance_refresh_retains_active_units_and_can_be_restored(self):
        target = dict(
            self.cfg, paired=True, unified=True, shadow=True, all_tasks=True, allow=["*"], limit=0
        )
        migrate(self.folder, ENTRY, target, True)
        old = load(self.folder)
        engine = Engine(old, self.folder)
        event = {
            "cwd": str(self.root),
            "sessionId": "s1",
            "source": "new",
            "initialPrompt": "Fix scale.py",
        }
        session_start(self.folder, event)
        unit = {"backup": old["backup"], "source": "delegate"}
        handoff.save(engine.store, "rid", "s1", "turn", unit)
        before = self.tree()
        with patch.object(integrations, "GUIDE", "Current instructions"):
            migrate(self.folder, ENTRY, target, True, preview=True)
            self.assertEqual(self.tree(), before)
            migrate(self.folder, ENTRY, target, True)
            new = load(self.folder)
            self.assertEqual(old["backup"], new["backup"])
            self.assertEqual(old["since"], new["since"])
            self.assertIn(
                "Current instructions",
                (self.root / ".github/copilot-instructions.md").read_text("utf8"),
            )
            self.assertEqual(handoff.get(engine.store, "rid")["backup"], new["backup"])
            with engine.store.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM pair_sessions").fetchone()[0], 1)
            migrate(self.folder, ENTRY, target, True)
            self.assertEqual(load(self.folder), new)
        restore(self.folder, self.root, new)
        self.assertEqual(self.tree(), before)
        self.custom_kept()
        migrate(self.folder, ENTRY, dict(target, limit=10), True)
        self.assertNotEqual(load(self.folder)["backup"], old["backup"])

    def test_versioned_vscode_upgrade_keeps_live_binding_and_restores_old_path(self):
        from zipfile import ZipFile

        old, new = (self.folder / name for name in ("old.pyz", "next.pyz"))
        for path in (old, new):
            with ZipFile(path, "w") as z:
                z.writestr("__main__.py", "pass")
        target = dict(
            self.cfg, paired=True, unified=True, shadow=True, all_tasks=True, allow=["*"], limit=0
        )
        migrate(self.folder, old, target, True)
        state = load(self.folder)
        store = Engine(state, self.folder).store
        session_start(
            self.folder,
            {
                "cwd": str(self.root),
                "sessionId": "s1",
                "source": "new",
                "initialPrompt": "Fix scale.py",
            },
        )
        handoff.save(store, "rid", "s1", "turn", {"backup": state["backup"], "source": "delegate"})
        before = self.tree()
        migrate(self.folder, new, target, True, preview=True)
        self.assertEqual(before, self.tree())
        migrate(self.folder, new, target, True)
        active = load(self.folder)
        self.assertEqual(active["entry"], str(new.resolve()))
        for field in ("since", "backup", "b"):
            self.assertEqual(active[field], state[field])
        self.assertEqual(handoff.get(store, "rid")["backup"], state["backup"])
        with store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pair_sessions").fetchone()[0], 1)
        self.custom_kept()
        for name in (".vscode/mcp.json", ".github/hooks/shadowgauge.json"):
            self.assertIn("next.pyz", managed(self.root, name).read_text("utf8"))
        restore(self.folder, self.root, active)
        self.assertEqual(before, self.tree())
        self.assertEqual(load(self.folder)["entry"], str(old.resolve()))

    def test_guidance_write_failure_reverts_files_and_profile(self):
        target = dict(
            self.cfg, paired=True, unified=True, shadow=True, all_tasks=True, allow=["*"], limit=0
        )
        migrate(self.folder, ENTRY, target, True)
        before, state = self.tree(), load(self.folder)
        with (
            patch.object(integrations, "GUIDE", "Current instructions"),
            patch.object(Path, "replace", side_effect=OSError("failed swap")),
            self.assertRaisesRegex(OSError, "failed swap"),
        ):
            migrate(self.folder, ENTRY, target, True)
        self.assertEqual(self.tree(), before)
        self.assertEqual(load(self.folder), state)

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
