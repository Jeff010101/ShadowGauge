import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import tomllib

from shadowgauge import demo
from shadowgauge.core import Engine
from shadowgauge.integrations import (
    install,
    install_worktree,
    load,
    profile,
    session_start,
    uninstall,
)

ENTRY = Path(__file__).resolve().parents[1] / "sg.py"
TASK = "Explain what clamp does and list its edge cases."
KEY = re.compile(r"opportunity[= ]([0-9a-f]{16})\b")
ORIGINAL = {"AGENTS.md": "# Team rules\n", "CLAUDE.md": "# Claude rules\n"}


def no_network(*_a, **_k):
    raise AssertionError("unapproved network access")


class PairedClientMixin:
    CLIENT = None
    CLI = False

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "scale.py").write_text(demo.BASE, encoding="utf-8")
        for name, text in ORIGINAL.items():
            (self.root / name).write_text(text, encoding="utf-8")
        cfg = {
            "root": str(self.root),
            "b": {
                "url": "http://127.0.0.1/chat/completions",
                "key_env": "SG_TEST",
                "model": "fixture",
                "timeout": 600,
            },
        }
        cfg.update(client=self.CLIENT, paired=True, all_tasks=True, allow=["*"], limit=0, hook=True)
        if self.CLI:
            cfg["cursor_cli"] = True
        self.folder = profile(base, self.root, self.CLIENT)
        install(self.folder, ENTRY, cfg, True)
        self.engine = Engine(load(self.folder), self.folder)
        self.enterContext(patch("shadowgauge.core.timed_request", side_effect=no_network))
        self.enterContext(patch("shadowgauge.core.api_key", return_value="fixture-key"))

    def event(self, sid, text):
        if self.CLIENT == "cursor":
            return {
                "hook_event_name": "beforeSubmitPrompt",
                "conversation_id": sid,
                "workspace_roots": [str(self.root)],
                "prompt": text,
            }
        return {
            "hook_event_name": "UserPromptSubmit",
            "cwd": str(self.root),
            "session_id": sid,
            "prompt": text,
        }

    def prompt(self, sid, text="Review scale.py"):
        return session_start(self.folder, self.event(sid, text), followup=True)

    def start(self, sid):
        if self.CLIENT == "cursor":
            ev = self.event(sid, "")
            ev["hook_event_name"] = "sessionStart"
            self.assertIn("additional_context", session_start(self.folder, ev))
        match = KEY.search(json.dumps(self.prompt(sid)))
        self.assertIsNotNone(match)
        return match.group(1)

    def managed_text(self):
        return {p: (self.root / p).read_text("utf-8") for p in load(self.folder)["manifest"]}

    def test_rendered_files(self):
        files = self.managed_text()
        self.assertTrue(files)
        joined = "\n".join(files.values())
        self.assertIn("shadowgauge", joined)
        self.assertIn("sg_prepare", joined)
        self.assertIn("pair-prompt", joined)
        self.assertIn("pair-tool", joined)
        for path in files:
            self.assertFalse(Path(path).is_absolute())
            self.assertNotIn("..", Path(path).parts)
        for path, text in files.items():
            if path.endswith(".json"):
                json.loads(text)

    def test_hook_response_and_reminder(self):
        a = self.start("s1")
        event = self.event("s1", "")
        cursor = self.CLIENT == "cursor"
        event.update(tool_name="Read", hook_event_name="postToolUse" if cursor else "PostToolUse")
        out = session_start(self.folder, event, tool=True)
        self.assertIn(a, json.dumps(out))
        self.assertEqual(session_start(self.folder, event, tool=True), {})
        again = self.prompt("s1", "Review the updated files")
        self.assertIn(a, json.dumps(again))
        if cursor:
            self.assertEqual(set(again), {"additional_context"})
        else:
            self.assertEqual(again["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn(a, json.dumps(session_start(self.folder, event, tool=True)))

    def test_complete_pair_and_model_evidence(self):
        self.start("s1")
        key = KEY.search(json.dumps(self.prompt("s1", "Explain the test case")))[1]
        with patch("shadowgauge.core.secrets.randbits", return_value=1):
            info = self.engine.prepare(kind="answer", task=TASK, opportunity=key)
        ticket = info["ticket"]
        self.assertIn("sg_dispatch", info["next"])
        choice = self.engine.dispatch(ticket, models=["fixture-s", "fixture-t"], model="fixture-t")
        self.assertEqual(choice["task_args"], {"model": "fixture-t"})
        with patch(
            "shadowgauge.core.timed_request", return_value={"status": "ok", "content": "alpha"}
        ):
            pair = self.engine.worker(ticket)["pair"]
            self.engine.worker(pair, content="beta", context="shared_only")
        cursor = self.CLIENT == "cursor"

        def evidence(sid, tool, model, nested=False):
            ev = self.event(sid, "")
            ev.update(
                hook_event_name="postToolUse" if cursor else "PostToolUse",
                tool_name=("MCP:shadowgauge:" if cursor else "mcp__shadowgauge__") + tool,
                tool_input={("ref" if tool == "sg_worker" else "pair"): pair},
                model=model,
            )
            if nested:
                ev["agent_id"] = "child"
            session_start(self.folder, ev, tool=True)

        evidence("wrong", "sg_worker", "wrong", True)
        evidence("s1", "sg_worker", "auto", True)
        self.assertNotIn("model", self.engine.store.metrics()[0][0]["a"])
        evidence("s1", "sg_worker", "fixture-s", True)
        candidates = self.engine.review(pair)["candidates"]
        label = next(x for x, v in candidates.items() if v["content"] == "alpha")
        self.engine.choose(pair, label, "good", alignment="matched")
        evidence("s1", "sg_choose", "fixture-r")
        row = self.engine.store.metrics()[0][0]
        self.assertEqual(row["stage"], "decided")
        self.assertEqual(row["selected"], "b")
        self.assertEqual(row["judge_model"], "fixture-r")
        self.assertEqual(row["a"]["model"], "fixture-s")
        self.assertEqual(row["worker_choice"], "fixture-t")
        self.assertTrue(row["score_eligible"])

    def test_artifact_comparison_with_two_local_outputs(self):
        key = self.start("art")
        with patch("shadowgauge.core.secrets.randbits", return_value=0):
            ticket = self.engine.prepare(
                kind="artifact",
                artifacts=["result.json"],
                task="Generate result.json",
                opportunity=key,
            )["ticket"]
        with patch(
            "shadowgauge.core.timed_request",
            return_value={"status": "ok", "content": "# B", "ms": 1},
        ):
            pair = self.engine.worker(ticket)["pair"]
            self.engine.worker(pair, content="# A", context="shared_only")
        candidates = self.engine.review(pair)["candidates"]
        for label, candidate in candidates.items():
            (Path(candidate["workspace"]) / "result.json").write_text(json.dumps(label))
        self.engine.inspect(pair)
        self.engine.choose(pair, "X", "matches", alignment="matched")
        (self.root / "result.json").write_text(json.dumps("X"))
        self.assertTrue(self.engine.confirm(pair)["verified"])

    def test_upgrade_preserves_since_and_can_restore(self):
        from shadowgauge.control import migrate, restore

        cfg = load(self.folder)
        keys = ("client", "paired", "all_tasks", "allow", "limit", "b", "root", "cursor_cli")
        new = {k: cfg[k] for k in keys if k in cfg}
        new["verbose"] = True
        before = self.managed_text()
        migrate(self.folder, ENTRY, new, True)
        updated = load(self.folder)
        self.assertEqual(updated["since"], cfg["since"])
        self.assertTrue(updated["verbose"])
        restore(self.folder, self.root, updated)
        self.assertEqual(self.managed_text(), before)

    def test_prompt_yields_opportunity_and_prepare(self):
        key = self.start("s1")
        self.assertIn("ticket", self.engine.prepare(kind="answer", task=TASK, opportunity=key))

    def test_opt_out_blocks_prepare(self):
        key = self.start("s1")
        self.assertIsNone(
            KEY.search(json.dumps(self.prompt("s1", "Do not use shadowgauge pairing for this")))
        )
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task=TASK, opportunity=key)

    def test_multi_turn_and_session_isolation(self):
        a, b = self.start("s1"), self.start("s2")
        self.assertNotEqual(a, b)
        ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=a)["ticket"]
        self.prompt("s2", "Skip pairing")
        self.assertIn("ticket", self.engine.prepare(kind="answer", task=TASK, opportunity=a))
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task=TASK, opportunity=b)
        self.prompt("s1", "Now a different request")
        with self.assertRaises(ValueError):
            self.engine.begin(ticket)

    def test_foreign_workspace_and_nested_agents_ignored(self):
        ev = self.event("s1", "Review scale.py")
        foreign = dict(ev, cwd=str(self.root.parent), workspace_roots=[str(self.root.parent)])
        self.assertEqual(session_start(self.folder, foreign, followup=True), {})
        self.assertEqual(session_start(self.folder, dict(ev, agent_id="child"), followup=True), {})

    def test_missing_prompt_or_foreign_root_revokes_previous_turn(self):
        for sid in ("empty", "foreign"):
            key = self.start(sid)
            ev = self.event(sid, "" if sid == "empty" else "Other workspace")
            if sid == "foreign":
                ev.update(cwd=str(self.root.parent), workspace_roots=[str(self.root.parent)])
            self.assertEqual(session_start(self.folder, ev, followup=True), {})
            with self.assertRaises(ValueError):
                self.engine.prepare(kind="answer", task=TASK, opportunity=key)

    def test_no_prompt_text_persisted(self):
        self.start("s1")
        self.prompt("s1", "secret marker zebra42")
        self.assertNotIn(b"zebra42", self.engine.store.path.read_bytes())

    def test_uninstall_restores_originals(self):
        uninstall(self.folder, self.root)
        for name, text in ORIGINAL.items():
            self.assertEqual((self.root / name).read_text("utf-8"), text)
        self.assertFalse((self.folder / "settings.json").exists())

    def test_uninstall_refuses_after_tamper(self):
        path = next(iter(load(self.folder)["manifest"]))
        before = {p: (self.root / p).read_bytes() for p in load(self.folder)["manifest"]}
        (self.root / path).write_text("edited by user\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            uninstall(self.folder, self.root)
        self.assertTrue((self.folder / "settings.json").exists())
        for p, data in before.items():
            if p != path:
                self.assertEqual((self.root / p).read_bytes(), data)


class CodexPairedTest(PairedClientMixin, unittest.TestCase):
    CLIENT = "codex"

    def test_worktree_scope_and_separate_records(self):
        base = Path(self.tmp.name)
        target = base / "linked"
        target.mkdir()
        key = self.start("one")
        origin = (self.folder / "settings.json").read_bytes()
        with (
            patch("shadowgauge.observe._linked_worktrees", return_value=(target,)),
            patch("shadowgauge.provider.api_key", return_value="fixture-key"),
            patch("builtins.print") as output,
        ):
            install_worktree(base, ENTRY, self.CLIENT, self.root, target, True)
            self.assertIn("Preview only", str(output.call_args_list))
            self.assertNotIn("fixture-key", str(output.call_args_list))
            self.assertEqual(list(target.iterdir()), [])
            install_worktree(base, ENTRY, self.CLIENT, self.root, target, False)
        other = profile(base, target, self.CLIENT)
        cfg = load(other)
        self.assertEqual(cfg["root"], str(target))
        for k in ("allow", "b", "all_tasks", "limit"):
            self.assertEqual(cfg[k], load(self.folder)[k])
        with self.assertRaises(ValueError):
            Engine(cfg, other).prepare(kind="answer", task=TASK, opportunity=key)
        self.assertEqual((self.folder / "settings.json").read_bytes(), origin)
        uninstall(other, target)

    def test_worktree_rejects_unrelated_or_paused_or_missing_credential(self):
        base = Path(self.tmp.name)
        target = base / "linked"
        target.mkdir()
        for linked, key in [((), "test"), ((target,), None), ((target,), "test")]:
            if linked and key:
                (self.folder / "paused").touch()
            with (
                patch("shadowgauge.observe._linked_worktrees", return_value=linked),
                patch("shadowgauge.provider.api_key", return_value=key),
                self.assertRaises(ValueError),
            ):
                install_worktree(base, ENTRY, self.CLIENT, self.root, target, False)
            self.assertEqual(list(target.iterdir()), [])

    def test_tool_deadline_includes_candidate_wait(self):
        data = tomllib.loads(self.managed_text()[".codex/config.toml"])
        self.assertGreater(data["mcp_servers"]["shadowgauge"]["tool_timeout_sec"], 600)


class ClaudePairedTest(PairedClientMixin, unittest.TestCase):
    CLIENT = "claude"

    def test_claude_background_completion_keeps_turn_and_opt_out(self):
        notification = (
            "<task-notification>\n<task-id>abc</task-id>"
            "<result>Review the changes</result></task-notification>"
        )
        key = self.start("s1")
        ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=key)["ticket"]
        self.assertEqual(self.prompt("s1", notification), {})
        self.assertEqual(len(self.engine.store.metrics()[1]), 1)
        with patch(
            "shadowgauge.core.timed_request", return_value={"status": "ok", "content": "OK"}
        ):
            rid = self.engine.begin(ticket)["pair"]
            self.engine.submit(rid, "OK", "shared_only")
        self.prompt("s1", "Skip pairing")
        self.assertEqual(self.prompt("s1", notification), {})
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task=TASK, opportunity=key)
        self.assertIn("opportunity=", json.dumps(self.prompt("s1", notification + " explain this")))

    def test_claude_named_parent_after_changing_directory(self):
        child = self.root / "src"
        child.mkdir()
        ev = dict(self.event("cli", "Add tests"), cwd=str(child), agent_type="engineer")
        with patch.object(os, "environ", {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}):
            self.assertIn("opportunity=", json.dumps(session_start(self.folder, ev, followup=True)))
            for changed in ({"agent_id": "worker"}, {"cwd": str(self.root.parent)}):
                self.assertEqual(session_start(self.folder, {**ev, **changed}, followup=True), {})
        with patch.object(
            os, "environ", {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root.parent)}
        ):
            self.assertEqual(session_start(self.folder, ev, followup=True), {})


class CursorDesktopPairedTest(PairedClientMixin, unittest.TestCase):
    CLIENT = "cursor"

    @unittest.skipUnless(os.name == "nt", "Cursor desktop uses /C:/... on Windows")
    def test_windows_uri_path(self):
        ev = self.event("desktop", "Add unit tests")
        ev["workspace_roots"] = ["/" + self.root.as_posix()]
        response = session_start(self.folder, ev, followup=True)
        self.assertIn("opportunity=", response["additional_context"])
        ev["workspace_roots"] = ["/" + self.root.parent.as_posix()]
        self.assertEqual(session_start(self.folder, ev, followup=True), {})


class CursorCliPairedTest(PairedClientMixin, unittest.TestCase):
    CLIENT = "cursor"
    CLI = True

    def test_session_only_no_fake_opportunity_and_no_replay_after_veto(self):
        ev = self.event("cli", "")
        ev.update(hook_event_name="sessionStart")
        key = KEY.search(json.dumps(session_start(self.folder, ev))).group(1)
        ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=key)["ticket"]
        self.assertEqual(self.engine.store.metrics()[1], [])
        session_start(self.folder, dict(ev, source="resume"))
        with self.assertRaises(ValueError):
            self.engine.begin(ticket)
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task="Skip pairing", opportunity=key)
        self.prompt("cli", "Skip pairing")
        session_start(self.folder, dict(ev, source="resume"))
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task=TASK, opportunity=key)

    def test_session_only_excludes_request_denominator(self):
        from shadowgauge.metrics import paired_summary

        ev = self.event("fresh", "")
        ev["hook_event_name"] = "sessionStart"
        handle = KEY.search(json.dumps(session_start(self.folder, ev)))[1]
        t = self.engine.prepare(kind="answer", task=TASK, opportunity=handle)
        with patch(
            "shadowgauge.core.timed_request", return_value={"status": "ok", "content": "B", "ms": 1}
        ):
            pair = self.engine.worker(t["ticket"])["pair"]
            self.engine.worker(pair, context="shared_only", content="A")
        self.engine.review(pair)
        self.engine.choose(pair, "X", "ok", alignment="matched")
        rows, nudges = self.engine.store.metrics()
        stats = paired_summary(rows, nudges)
        self.assertEqual(stats["session_only_pairs"], 1)
        self.assertEqual(stats["valid_pairs"], 1)
        self.assertIsNone(stats["request_coverage"])
        self.prompt("fresh", "Implement something new")
        self.assertEqual(paired_summary(*self.engine.store.metrics())["request_coverage"], 0)

    def test_detached_worker_link_requires_ticket_session_pair_and_server(self):
        handle = self.start("parent")
        ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=handle)["ticket"]

        def hook(sid, ref, tool="sg_worker", server="shadowgauge", model="worker-real"):
            event = self.event(sid, "")
            event.update(
                hook_event_name="postToolUse",
                tool_name="MCP:" + tool,
                mcp_server_name=server,
                tool_input={("ref" if tool == "sg_worker" else "pair"): ref},
                model=model,
            )
            session_start(self.folder, event, tool=True)

        with patch(
            "shadowgauge.core.timed_request", return_value={"status": "ok", "content": "B", "ms": 1}
        ):
            pair = self.engine.worker(ticket)["pair"]
            hook("parent", ticket)
            hook("other", ticket, server="other")
            hook("child", ticket)
            self.engine.worker(pair, context="shared_only", content="A")
        hook("other", pair)
        hook("child", pair, server="other")
        hook("parent", pair)
        self.assertNotIn("model", self.engine.store.metrics()[0][0]["a"])
        hook("child", pair)
        self.engine.review(pair)
        self.engine.choose(pair, "X", "ok", alignment="matched")
        hook("child", pair, "sg_choose", model="wrong")
        hook("parent", pair, "sg_choose", model="reviewer-real")
        row = self.engine.store.metrics()[0][0]
        self.assertEqual(row["judge_model"], "reviewer-real")
        self.assertEqual(row["a"]["model"], "worker-real")
        self.assertNotIn("worker_session", row)

    def test_cursor_permissions(self):
        cfg = json.loads(self.managed_text()[".cursor/cli.json"])
        self.assertEqual(cfg["permissions"]["deny"], [])
        for action in ["inspect", "dispatch"]:
            self.assertIn(f"Mcp(shadowgauge:sg_{action})", cfg["permissions"]["allow"])


if __name__ == "__main__":
    unittest.main()
