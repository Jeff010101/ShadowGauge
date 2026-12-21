import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from concurrent.futures import Future
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from shadowgauge import continuous
from shadowgauge import outcome_watch as ow
from shadowgauge.core import digest

SID = "5b7e2c1a-3f4d-4e8a-9c21-7d6e5f4a3b2c"
OLD, CURRENT, SECOND = "Explain old.py", "Review a.py", "Review b.py"
OPT_OUT = "Fix b.py without shadowgauge"


def epoch(sec):
    return datetime.fromisoformat(f"2025-01-01T00:00:{sec:02d}+00:00").timestamp()


class Pool:
    def submit(self, fn, *args):
        result = Future()
        result.set_result(fn(*args))
        return result

    def shutdown(self, **kwargs):
        pass


class AutomaticSessionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "project"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        for name in ("a.py", "b.py"):
            path = self.root / name
            path.write_text("original", encoding="utf8")
            os.utime(path, (1, 1))
        self.folder = self.dir / "profile"
        self.folder.mkdir()
        self.events = self.dir / ".copilot/session-state" / SID / "events.jsonl"
        self.events.parent.mkdir(parents=True)

    def emit(self, kind, sec, **data):
        with self.events.open("a", encoding="utf8") as out:
            row = {"type": kind, "data": data, "id": f"e{sec}"}
            row["timestamp"] = f"2025-01-01T00:00:{sec:02d}Z"
            out.write(json.dumps(row) + "\n")

    def turn(self, sec, text, finish=True):
        self.emit("user.message", sec, delivery="idle", content=text)
        if finish:
            self.emit("assistant.message", sec + 1, content="done", apiCallId=f"c{sec}")
            self.emit("session.usage_checkpoint", sec + 2)

    def test_hook_enrolls_current_and_later_requests_only(self):
        self.emit("session.start", 1, sessionId=SID, context={"cwd": str(self.root)})
        self.turn(2, OLD)
        # The host persisted the current request before the prompt hook started.
        self.turn(10, CURRENT, finish=False)
        launch = epoch(11)
        step = 0

        def tick(_):
            nonlocal step
            step += 1
            if step == 1:
                self.emit("assistant.message", 12, content="done", apiCallId="c10")
                self.emit("session.usage_checkpoint", 13)
                self.turn(20, SECOND)
            elif step == 2:
                self.turn(30, OPT_OUT)
            elif step >= 5:
                raise KeyboardInterrupt

        cfg = {"root": str(self.root), "allow": ["*"], "b": {"model": "b"}}
        cfg.update(outcomes=True, since=epoch(1))
        plan = {"products": {"review": "substantiated"}, "paths": [], "context_missing": False}
        args = SimpleNamespace(
            client="vscode",
            session=SID,
            launch=launch,
            prompt=digest(CURRENT),
            scope=None,
            checkout=None,
            watch=True,
            send=True,
            since=None,
        )
        reply = {"status": "ok", "content": {"answer": "other", "files": {}}}
        with (
            mock.patch.object(Path, "home", return_value=self.dir),
            mock.patch.object(ow, "_profile", return_value=cfg),
            mock.patch.object(ow, "ThreadPoolExecutor", Pool),
            mock.patch.object(ow, "time", SimpleNamespace(time=lambda: launch, sleep=tick)),
            mock.patch.object(ow, "structured", return_value=(plan, {"status": "ok"})) as planner,
            mock.patch.object(ow, "agent", return_value=reply) as candidate,
            mock.patch.object(ow, "assess", return_value={"status": "paired"}) as judge,
            redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            ow.run(args, self.folder, self.root)
        requests = [c.args[2]["request"] for c in planner.call_args_list]
        self.assertEqual(requests, [CURRENT, SECOND])
        self.assertEqual([c.args[1] for c in candidate.call_args_list], [CURRENT, SECOND])
        sent = repr((planner.call_args_list, candidate.call_args_list, judge.call_args_list))
        self.assertNotIn(OLD, sent)
        self.assertNotIn(OPT_OUT, sent)
        db = sqlite3.connect(self.folder / "outcomes.sqlite")
        self.addCleanup(db.close)
        rows = [json.loads(r) for (r,) in db.execute("SELECT row FROM outcomes")]
        statuses = sorted(r["status"] for r in rows)
        self.assertEqual(statuses, ["opt_out", "reviewed", "reviewed"])
        self.assertNotIn(digest(OLD), json.dumps(rows))
        self.assertEqual((self.root / "a.py").read_text(encoding="utf8"), "original")

    def test_clarification_reuses_only_the_original_files(self):
        self._clarification(interrupted=False)

    def test_abort_before_clarification_defers_planning_but_preserves_the_files(self):
        self._clarification(interrupted=True)

    def _clarification(self, interrupted):
        self.emit("session.start", 1, sessionId=SID, context={"cwd": str(self.root)})
        self.turn(10, CURRENT, finish=False)
        if interrupted:
            self.emit("abort", 11)
        launch = epoch(11)
        step = 0

        def tick(_):
            nonlocal step
            step += 1
            if step == 1:
                (self.root / "a.py").write_text("later edit")
                self.emit("user.message", 12, delivery="steering", content="clarified")
                self.emit("assistant.message", 13, content="done")
                self.emit("session.usage_checkpoint", 14)
            elif step >= 4:
                raise KeyboardInterrupt

        cfg = {
            "client": "vscode",
            "root": str(self.root),
            "allow": ["*"],
            "b": {"model": "b"},
            "outcomes": True,
            "since": epoch(1),
        }
        plan = {"products": {"review": "answer"}, "paths": ["a.py"], "context_missing": False}
        plans = [(plan, {"status": "ok"})]
        if not interrupted:
            plans.insert(0, (dict(plan, context_missing=True), {"status": "ok"}))
        with (
            mock.patch.object(Path, "home", return_value=self.dir),
            mock.patch.object(ow, "_profile", return_value=cfg),
            mock.patch.object(ow, "ThreadPoolExecutor", Pool),
            mock.patch.object(ow, "time", SimpleNamespace(time=lambda: launch, sleep=tick)),
            mock.patch("shadowgauge.integrations.load", return_value=cfg),
            mock.patch.object(ow, "structured", side_effect=plans) as planner,
            mock.patch.object(ow, "finish", return_value={"status": "reviewed"}) as finish,
            redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            ow.automatic(self.folder, SID, launch, digest(CURRENT))
        self.assertEqual(planner.call_count, len(plans))
        finish.assert_called_once()
        self.assertEqual(finish.call_args.args[2][2], {"a.py": "original"})

    def test_prompt_hook_launches_only_enabled_eligible_requests(self):
        for outcomes, text, launched in (
            (True, CURRENT, True),
            (False, CURRENT, False),
            (True, OPT_OUT, False),
        ):
            with self.subTest(outcomes=outcomes, text=text):
                folder = self.dir / f"hook-{outcomes}-{launched}"
                folder.mkdir()
                cfg = {"client": "vscode", "outcomes": outcomes, "root": str(self.root)}
                event = {"sessionId": SID, "prompt": text}
                with mock.patch("shadowgauge.shadow.spawn") as spawn:
                    continuous.on_event(folder, cfg, event, True, False)
                self.assertEqual(spawn.called, launched)
                if launched:
                    folder_arg, _, action, sid, _, prompt = spawn.call_args.args
                    self.assertEqual((folder_arg, action, sid), (folder, "outcome-run", SID))
                    self.assertEqual(prompt, digest(text))


if __name__ == "__main__":
    unittest.main()
