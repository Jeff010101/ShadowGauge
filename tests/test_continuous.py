import io
import json
import re
import shutil
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from shadowgauge import demo
from shadowgauge.continuous import manage_paired
from shadowgauge.core import Engine, files_wire
from shadowgauge.integrations import install, load, session_start
from shadowgauge.metrics import paired_summary
from shadowgauge.protocol import handle

ENTRY = Path(__file__).resolve().parents[1] / "sg.py"
TASK = "Explain what clamp does and list its edge cases."


class ContinuousPairingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "scale.py").write_text(demo.BASE, encoding="utf-8")
        self.api = self.enterContext(demo.fixture())
        cfg = demo.config(self.root, self.api)
        cfg.update(
            client="vscode",
            paired=True,
            all_tasks=True,
            allow=["*"],
            limit=0,
            hook=True,
        )
        self.folder = base / "profile"
        install(self.folder, ENTRY, cfg, True)
        self.engine = Engine(load(self.folder), self.folder)

    def event(self, sid, **extra):
        return {"cwd": str(self.root), "sessionId": sid, **extra}

    def start(self, sid):
        out = session_start(
            self.folder, self.event(sid, source="new", initialPrompt="Review scale.py")
        )
        match = re.search(r"opportunity=([0-9a-f]{16})\b", out.get("additionalContext", ""))
        self.assertIsNotNone(match, out)
        return match.group(1)

    def prompt(self, sid, text="Now explain clamp"):
        return session_start(self.folder, self.event(sid, prompt=text), True)

    def test_tool_reminder_once_per_prompt(self):
        self.start("s1")
        self.prompt("s1")
        view = self.event("s1", toolName="view")
        self.assertTrue(session_start(self.folder, view, tool=True))
        self.assertEqual(session_start(self.folder, view, tool=True), {})
        self.assertEqual(session_start(self.folder, view, tool=True), {})
        self.prompt("s1", "Another question")
        self.assertTrue(session_start(self.folder, view, tool=True))
        self.assertEqual(session_start(self.folder, view, tool=True), {})

    def test_sessions_are_independent(self):
        a, b = self.start("s1"), self.start("s2")
        self.assertNotEqual(a, b)
        for key in (a, b):
            self.assertIn("ticket", self.engine.prepare(kind="answer", task=TASK, opportunity=key))

    def test_nested_events_are_ignored(self):
        for field in ("agent_id", "agentId", "parent_agent_id"):
            nested = self.event("s1", source="new", initialPrompt="x", **{field: "child"})
            self.assertEqual(session_start(self.folder, nested), {})
            self.assertEqual(session_start(self.folder, nested, True), {})
            self.assertEqual(session_start(self.folder, nested, tool=True), {})

    def test_copilot_background_defer_is_local_idempotent_and_not_a_quota(self):
        key = self.start("parallel")
        self.start("other")
        args = {"mode": "background", "agent_type": "general-purpose", "prompt": "private sample"}
        launched = self.event(
            "parallel",
            toolName="task",
            toolArgs=json.dumps(args),
            toolResult={"resultType": "success"},
        )
        view = self.event("parallel", toolName="view")
        self.assertTrue(session_start(self.folder, view, tool=True))
        with ThreadPoolExecutor(3) as pool:
            replies = list(
                pool.map(lambda _: session_start(self.folder, launched, tool=True), range(3))
            )
        messages = [r["additionalContext"] for r in replies if r]
        self.assertEqual(len(messages), 1)
        self.assertIn("defer", messages[0])
        self.assertNotIn("private sample", messages[0])
        self.assertNotIn("sg_prepare", messages[0])
        self.assertFalse(session_start(self.folder, dict(view, toolName="edit"), tool=True))
        self.assertTrue(session_start(self.folder, dict(view, sessionId="other"), tool=True))
        self.assertIn("ticket", self.engine.prepare(kind="answer", task=TASK, opportunity=key))
        self.prompt("parallel", "A fresh independent question")
        self.assertTrue(session_start(self.folder, view, tool=True))

    def test_background_nudge_skips_sync_nested_worker_and_opted_out_requests(self):
        self.start("main")
        task = self.event(
            "main",
            toolName="task",
            toolResult={},
            toolArgs={"mode": "background", "agent_type": "general-purpose"},
        )
        for change in (
            {"agentId": "child"},
            {"toolArgs": {"mode": "sync", "agent_type": "general-purpose"}},
            {"toolArgs": {"mode": "background", "agent_type": "shadowgauge"}},
            {"toolArgs": None},
        ):
            self.assertFalse(session_start(self.folder, {**task, **change}, tool=True))
        self.assertTrue(session_start(self.folder, self.event("main", toolName="view"), tool=True))
        self.prompt("main", "No candidate service")
        self.assertFalse(session_start(self.folder, task, tool=True))

    def test_vscode_defers_only_new_evaluations_during_ordinary_background_tasks(self):
        key = self.start("main")
        home = self.folder.parent
        path = home / ".copilot/session-state/main/events.jsonl"
        path.parent.mkdir(parents=True)
        prepare = self.event("main", toolName="shadowgauge-sg_prepare")

        def append(kind, agent=None, **data):
            with path.open("a", encoding="utf8") as f:
                print(
                    json.dumps(
                        {
                            "type": kind,
                            "timestamp": "2026-01-01T00:00:00Z",
                            "data": data,
                            "agentId": agent,
                        }
                    ),
                    file=f,
                )

        def result(**change):
            return session_start(self.folder, {**prepare, **change}, tool=True)

        with patch.object(Path, "home", return_value=home):
            self.assertEqual(result(), {})
            append("session.start", sessionId="main", context={"cwd": str(self.root)})
            append(
                "subagent.started", "worker", executionMode="background", agentName="shadowgauge"
            )
            append("subagent.started", "sync", executionMode="sync", agentName="general-purpose")
            self.assertEqual(result(), {})
            append("subagent.started", "a", executionMode="background", agentName="general-purpose")
            append("subagent.started", "b", executionMode="background", agentName="general-purpose")
            self.assertEqual(result()["permissionDecision"], "deny")
            for change in (
                {"toolName": "shadowgauge-sg_worker"},
                {"sessionId": "other"},
                {"toolName": "task"},
                {"agentId": "child"},
                {"toolResult": {}},
            ):
                self.assertEqual(result(**change), {})
            append("subagent.completed", "a")
            self.assertEqual(result()["permissionDecision"], "deny")
            append("subagent.cancelled", "b")
            self.assertEqual(result(), {})
            append("subagent.started", "c", executionMode="background", agentName="general-purpose")
            append("abort")
            self.assertEqual(result(), {})
            path.write_text(path.read_text("utf8").replace("main", "other"), "utf8")
            append("subagent.started", "d", executionMode="background", agentName="general-purpose")
            self.assertEqual(result(), {})
        self.assertIn("ticket", self.engine.prepare(kind="answer", task=TASK, opportunity=key))

    def test_missing_opportunity_never_requires_a_user_decision(self):
        instructions = (self.root / ".github/copilot-instructions.md").read_text("utf8")
        self.assertIn("Never ask for a code", instructions)
        self.assertIn("If approval is uncertain, defer", instructions)
        self.prompt("s", "Do not use a shell, network, external files or install packages.")
        self.assertFalse(
            session_start(self.folder, self.event("s", source="new", initialPrompt="review"))
        )
        self.assertFalse(session_start(self.folder, self.event("s", toolName="view"), tool=True))
        self.assertEqual([n[1] for n in self.engine.store.metrics()[1]], ["opt_out"])
        self.assertEqual(self.engine.store.metrics()[0], [])

    def test_opt_out_blocks_prepare(self):
        key = self.start("s1")
        self.assertEqual(self.prompt("s1", "Do not use shadowgauge pairing for this"), {})
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task=TASK, opportunity=key)

    def test_unknown_session_key_rejected(self):
        self.start("s1")
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task=TASK, opportunity="0123456789abcdef")

    def test_multiple_deliverables_and_turns_in_one_chat(self):
        key = self.start("s1")
        self.prompt("s1", "Review scale.py")  # Also present in sessionStart.
        self.assertEqual(len(self.engine.store.metrics()[1]), 1)
        worker = Engine(self.engine.cfg, self.folder)
        for i in range(8):
            if i >= 2:
                self.prompt("s1", f"Review the revision {i}")
            if i % 2 == 0:
                other = "candidate analysis"
                native = {"content": "native analysis"}
                args = {"kind": "answer", "paths": ["scale.py"]}
            else:
                other = {"scale.py": demo.BOTH, "test.py": f"assert {i} > 0\n"}
                native = {"files": files_wire({"scale.py": demo.LOW, "test.py": "assert True\n"})}
                args = {"kind": "fix", "paths": list(other)}
            frozen = self.engine.prepare(task=f"Independent unit {i}", opportunity=key, **args)
            with patch(
                "shadowgauge.core.timed_request",
                return_value={"content": other, "status": "ok", "ms": 1},
            ):
                pair = worker.worker(frozen["ticket"])["pair"]
                worker.worker(pair, context="shared_only", **native)
            candidates = self.engine.review(pair)["candidates"]
            self.assertEqual(set(candidates), {"X", "Y"})

            def value(v):
                return (
                    {f["path"]: f["content"] for f in v["files"]} if "files" in v else v["content"]
                )

            label = next(k for k, v in candidates.items() if value(v) == other)
            result = self.engine.choose(pair, label, "correct", alignment="matched")
            if isinstance(other, dict):
                for file in result["files"]:
                    (self.root / file["path"]).write_text(file["content"], "utf8")
                self.assertTrue(self.engine.confirm(pair)["verified"])
            else:
                self.assertEqual(result["answer"], other)
        stats = paired_summary(*self.engine.store.metrics())
        self.assertEqual(stats["observed_requests"], 7)
        self.assertEqual(stats["requests_with_valid_pairs"], 7)
        self.assertEqual(stats["valid_pairs"], 8)
        self.assertEqual(stats["valid_by_kind"], {"answer": 4, "fix": 4})
        self.assertEqual(stats["verified_edits"], {"b": 4})
        self.assertEqual(stats["verdicts"], {"b": 8})

    def test_old_ticket_cannot_start_after_opt_out_or_new_request(self):
        key = self.start("s1")
        for prompt in (
            "Local only",
            "sk-abcdefghijklmnopqrstuv",
            "Only review the tests",
        ):
            self.prompt("s1", "Explain clamp")
            ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=key)["ticket"]
            self.prompt("s1", prompt)
            with self.assertRaises(ValueError):
                self.engine.begin(ticket)
        self.assertEqual(self.engine.store.metrics()[0], [])

    def test_reminders_do_not_leak_or_forward_data(self):
        key = self.start("s1")
        ev = self.event("s1", toolName="view", toolResult="private data")
        self.assertFalse(session_start(self.folder, dict(ev, cwd=str(self.root.parent)), tool=True))
        self.assertFalse(session_start(self.folder, dict(ev, agentId="worker"), tool=True))
        self.assertFalse(session_start(self.folder, dict(ev, toolName="sg_worker"), tool=True))
        msg = session_start(self.folder, ev, tool=True)["additionalContext"]
        self.assertIn(key, msg)
        self.assertNotIn("private", msg)
        self.assertNotIn("scale.py", msg)
        self.assertNotIn(b"Review scale.py", self.engine.store.path.read_bytes())

    def test_schema_and_controlled_migration(self):
        specs = handle(self.engine, {"method": "tools/list"})["tools"]
        prepare = next(s for s in specs if s["name"] == "sg_prepare")
        self.assertIn("opportunity", prepare["inputSchema"]["required"])
        hooks = json.loads((self.root / ".github/hooks/shadowgauge.json").read_text("utf8"))[
            "hooks"
        ]
        self.assertEqual(
            set(hooks), {"sessionStart", "preToolUse", "postToolUse", "userPromptSubmitted"}
        )
        matcher = hooks["preToolUse"][0]["matcher"]
        self.assertRegex("task", matcher)
        self.assertRegex("shadowgauge-sg_prepare", matcher)
        self.assertNotRegex("other-sg_prepare", matcher)
        self.assertNotRegex("shadowgauge-sg_worker", matcher)
        self.assertRegex("task", hooks["postToolUse"][0]["matcher"])
        self.assertFalse(any("pilot" in str(h) for h in hooks.values()))
        self.assertIsNone(paired_summary([], [])["request_coverage"])

    def test_prompt_first_and_repeated_identical_turns(self):
        self.prompt("s", "Review scale.py")
        self.assertEqual(self.engine.store.metrics()[1], [])
        key = self.start("s")
        self.prompt("s", "Review scale.py")
        self.assertEqual(len(self.engine.store.metrics()[1]), 2)
        self.assertIn("ticket", self.engine.prepare(kind="answer", task=TASK, opportunity=key))
        self.assertEqual(self.prompt("s", "<system_notification>done"), {})
        self.assertEqual(len(self.engine.store.metrics()[1]), 2)
        self.assertEqual(self.prompt("s", "No candidate service"), {})
        session_start(
            self.folder,
            self.event("s", source="resume", initialPrompt="Review scale.py"),
        )
        with self.assertRaises(ValueError):
            self.engine.prepare(kind="answer", task=TASK, opportunity=key)

    def test_status_shows_repeated_inputs_without_printing_local_fingerprints(self):
        cfg = {**self.engine.cfg, "unified": True, "shadow": True}
        row = {
            "source": "delegate",
            "opportunity": "turn",
            "started": True,
            "stage": "running",
            "brief_sha256": "private-hash",
        }
        rows = [dict(row, id=str(i), ts=i) for i in (1, 2)]
        with (
            patch("shadowgauge.shadow.records", return_value=rows),
            redirect_stdout(io.StringIO()) as output,
        ):
            manage_paired(self.folder, cfg, "status")
        stats = json.loads(output.getvalue())
        self.assertEqual(stats["shadow"]["input_repeats"], {"checked": 2, "repeated": 1})
        self.assertEqual(len(stats["latest"]), 2)
        self.assertNotIn("private-hash", output.getvalue())
        self.assertIn("brief_sha256", rows[0])

    def test_pause_invalidates_prepared_work_and_status_keeps_usage_unknown(self):
        key = self.start("pause")
        ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=key)["ticket"]
        cfg = self.engine.cfg
        with redirect_stdout(io.StringIO()):
            manage_paired(self.folder, cfg, "pause")
            self.assertFalse(
                session_start(
                    self.folder,
                    self.event("s", source="new", initialPrompt="Review scale.py"),
                )
            )
            manage_paired(self.folder, cfg, "resume")
        with self.assertRaises(ValueError):
            self.engine.begin(ticket)
        self.assertNotEqual(key, self.start("pause"))
        with redirect_stdout(io.StringIO()) as output:
            manage_paired(self.folder, cfg, "status")
        stats = json.loads(output.getvalue())
        self.assertEqual(stats["pairs_started"], 0)
        self.assertIsNone(stats["by_arm"]["a"]["input_tokens"])
        self.assertEqual(stats["observed_requests"], 2)

    def test_unfinished_native_worker_and_duplicate_notification_do_not_inflate_scores(
        self,
    ):
        key = self.start("s")
        self.prompt("s", "Review scale.py")
        ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=key)["ticket"]
        with patch(
            "shadowgauge.core.timed_request",
            return_value={
                "content": "private",
                "status": "ok",
                "input": 30,
                "output": 5,
                "ms": 2,
            },
        ):
            pair = self.engine.begin(ticket)["pair"]
            self.engine.pending[pair][1].result(timeout=5)
        rows, nudges = self.engine.store.metrics()
        self.assertNotIn("private", str(rows))
        stats = paired_summary(rows, nudges)
        self.assertEqual(stats["pairs_started"], 1)
        self.assertEqual(stats["valid_pairs"], 0)
        self.assertEqual(stats["by_arm"]["b"]["output_tokens"], 5)
        self.assertEqual(stats["by_arm"]["a"]["attempts"], 0)
        self.assertEqual(stats["requests_with_pairs"], 1)
        self.assertEqual(stats["requests_with_valid_pairs"], 0)
        self.assertEqual(stats["request_coverage"], 1)
        self.assertFalse(session_start(self.folder, self.event("s", toolName="view"), tool=True))

    def test_parallel_reads_only_emit_one_reminder(self):
        event = self.event("parallel", toolName="view")
        self.assertFalse(session_start(self.folder, event, tool=True))
        key = self.start("parallel")
        with ThreadPoolExecutor(6) as pool:
            results = list(
                pool.map(lambda _: session_start(self.folder, event, tool=True), range(12))
            )
        messages = [o["additionalContext"] for o in results if o]
        self.assertEqual(len(messages), 1)
        self.assertIn(key, messages[0])
        self.assertFalse(self.engine.store.metrics()[0])

    def test_early_opt_out_cannot_be_cancelled_by_generic_session_start(self):
        self.prompt("s", "Do not send anything externally")
        self.assertFalse(
            session_start(
                self.folder,
                self.event("s", source="startup", initialPrompt="Review the project"),
            )
        )
        self.assertEqual([r[1] for r in self.engine.store.metrics()[1]], ["opt_out"])
        self.assertFalse(session_start(self.folder, self.event("s", toolName="view"), tool=True))
        self.prompt("s", "Review tests")
        self.assertTrue(session_start(self.folder, self.event("s", toolName="view"), tool=True))

    def artifact_pair(self, key, native="# A"):
        frozen = self.engine.prepare(
            kind="artifact",
            artifacts=["result.json"],
            task="Write result.json via render.py",
            opportunity=key,
        )
        worker = Engine(self.engine.cfg, self.folder)
        with patch(
            "shadowgauge.core.timed_request",
            return_value={"status": "ok", "ms": 1, "content": "# B"},
        ):
            pair = worker.worker(frozen["ticket"])["pair"]
            worker.worker(pair, context="shared_only", content=native)
        candidates = self.engine.review(pair)["candidates"]
        self.assertEqual(set(candidates), {"X", "Y"})
        spaces = {k: Path(v["workspace"]) for k, v in candidates.items()}
        for space in spaces.values():
            self.assertTrue(space.is_absolute())
            self.assertNotEqual(space.resolve(), self.root.resolve())
        return pair, spaces

    def write_artifacts(self, spaces):
        for label, space in spaces.items():
            (space / "result.json").write_text(json.dumps({"label": label}), "utf8")

    def test_equal_generators_require_equal_artifacts_for_identical_credit(self):
        pair, spaces = self.artifact_pair(self.start("art"), native="# B")
        self.write_artifacts(spaces)
        self.engine.inspect(pair)
        self.assertFalse(self.engine.store.metrics()[0][0]["identical"])
        shutil.copyfile(spaces["X"] / "result.json", spaces["Y"] / "result.json")
        self.engine.inspect(pair)
        self.assertTrue(self.engine.store.metrics()[0][0]["identical"])

    def test_artifact_happy_path_copies_winner_then_confirms(self):
        key = self.start("art")
        pair, spaces = self.artifact_pair(key)
        self.assertFalse((self.root / "render.py").exists())
        self.write_artifacts(spaces)
        self.engine.inspect(pair)
        self.engine.choose(pair, "X", "correct", alignment="matched")
        shutil.copyfile(spaces["X"] / "result.json", self.root / "result.json")
        self.assertTrue(self.engine.confirm(pair)["verified"])

    def test_unified_artifacts_reuse_the_isolated_render_and_confirm_flow(self):
        self.folder = self.root.parent / "unified"
        cfg = demo.config(self.root, self.api)
        cfg.update(
            client="vscode",
            paired=True,
            shadow=True,
            unified=True,
            allow=["*"],
            all_tasks=True,
            limit=0,
            hook=True,
        )
        other = self.root.parent / "fresh"
        other.mkdir()
        self.root = other
        cfg["root"] = str(other)
        files = install(self.folder, ENTRY, cfg, True)
        self.engine = Engine(load(self.folder), self.folder)
        self.assertIn(".github/agents/sg-developer.agent.md", files)
        self.assertIn(".github/agents/shadowgauge.agent.md", files)
        self.assertIn(".vscode/mcp.json", files)
        specs = handle(self.engine, {"method": "tools/list"})["tools"]
        prepare = next(s for s in specs if s["name"] == "sg_prepare")
        self.assertEqual(prepare["inputSchema"]["properties"]["kind"]["enum"], ["artifact"])
        self.assertIn("artifacts", prepare["inputSchema"]["required"])
        self.assertIn("sg-developer", prepare["description"])
        self.test_artifact_happy_path_copies_winner_then_confirms()
        from shadowgauge.shadow import records

        self.assertFalse(records(self.engine.store, 0))

    def test_choose_requires_inspect(self):
        key = self.start("art")
        pair, spaces = self.artifact_pair(key)
        self.write_artifacts(spaces)
        with self.assertRaises(ValueError):
            self.engine.choose(pair, "X", "correct", alignment="matched")

    def test_missing_artifact_rejected(self):
        key = self.start("art")
        pair, spaces = self.artifact_pair(key)
        (spaces["X"] / "result.json").write_text("{}", "utf8")
        result = self.engine.inspect(pair)
        self.assertFalse(result["candidates"]["Y"]["complete"])
        with self.assertRaises(ValueError):
            self.engine.choose(pair, "Y", "incomplete", alignment="matched")
        self.engine.choose(pair, "X", "complete", alignment="matched")
        self.assertFalse(self.engine.store.metrics()[0][0]["score_eligible"])

    def test_mutation_after_inspect_before_choose_rejected(self):
        key = self.start("art")
        pair, spaces = self.artifact_pair(key)
        self.write_artifacts(spaces)
        self.engine.inspect(pair)
        (spaces["X"] / "result.json").write_text('{"tampered": true}', "utf8")
        with self.assertRaises(ValueError):
            self.engine.choose(pair, "X", "correct", alignment="matched")

    def test_confirm_requires_winner_output_in_root(self):
        key = self.start("art")
        pair, spaces = self.artifact_pair(key)
        self.write_artifacts(spaces)
        self.engine.inspect(pair)
        self.engine.choose(pair, "X", "correct", alignment="matched")
        self.assertFalse(self.engine.confirm(pair)["verified"])
        self.assertEqual(self.engine.store.metrics()[0][0]["readback"], "artifact_mismatch")
        shutil.copyfile(spaces["Y"] / "result.json", self.root / "result.json")
        self.assertFalse(self.engine.confirm(pair)["verified"])

    def test_artifact_prepare_blocked_after_opt_out(self):
        key = self.start("art")
        self.assertEqual(self.prompt("art", "Do not use shadowgauge pairing for this"), {})
        with self.assertRaises(ValueError):
            self.engine.prepare(
                kind="artifact",
                artifacts=["result.json"],
                task="render",
                opportunity=key,
            )

    def test_artifact_path_traversal_rejected(self):
        key = self.start("art")
        for bad in ("../result.json", "/tmp/result.json", "a/../../x.json"):
            with self.assertRaises(ValueError):
                self.engine.prepare(
                    kind="artifact", artifacts=[bad], task="render", opportunity=key
                )

    def test_local_asset_not_transmitted_and_mixed_output_confirmation(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("optional Pillow")
        key = self.start("image")
        raw = b"\x00binary data not to be sent"
        (self.root / "input.dat").write_bytes(raw)
        task = {
            "task": "Build with the local data",
            "artifacts": ["preview.png", "n.json"],
            "kind": "artifact",
            "assets": ["input.dat"],
            "opportunity": key,
            "paths": ["script.py"],
        }
        ticket = self.engine.prepare(**task)["ticket"]
        with patch(
            "shadowgauge.core.timed_request",
            return_value={"content": {"script.py": "# b"}, "status": "ok", "ms": 1},
        ) as send:
            frozen = self.engine.worker(ticket)
            pair = frozen["pair"]
            self.engine.worker(pair, files=files_wire({"script.py": "# a"}), context="shared_only")
            self.assertEqual(send.call_args.args[1], frozen["brief"])
            self.assertNotIn("binary data", str(frozen))
        spaces = self.engine.review(pair)["candidates"]
        for label, entry in spaces.items():
            space = Path(entry["workspace"])
            self.assertEqual((space / "input.dat").read_bytes(), raw)
            Image.new("RGB", (10, 5), "blue" if label == "X" else "red").save(space / "preview.png")
            (space / "n.json").write_text("[1]", encoding="utf8")
        result = handle(
            self.engine,
            {
                "method": "tools/call",
                "params": {"name": "sg_inspect", "arguments": {"pair": pair}},
            },
        )["content"]
        self.assertEqual([v["type"] for v in result], ["text", "text", "image", "text", "image"])
        self.assertEqual({json.loads(result[i]["text"])["candidate"] for i in (1, 3)}, {"X", "Y"})
        self.assertNotIn("_preview", result[0]["text"])
        win = self.engine.choose(pair, "Y", "better", alignment="matched")
        for name in win["artifacts"]:
            shutil.copyfile(Path(win["workspace"]) / name, self.root / name)
        self.assertFalse(self.engine.confirm(pair)["verified"])
        (self.root / "script.py").write_text(win["files"][0]["content"], encoding="utf8")
        (self.root / "input.dat").write_bytes(b"updated")
        self.assertFalse(self.engine.confirm(pair)["verified"])
        (self.root / "input.dat").write_bytes(raw)
        self.assertTrue(self.engine.confirm(pair)["verified"])
        self.assertFalse(Path(win["workspace"]).exists())
        stats = paired_summary(*self.engine.store.metrics())
        self.assertEqual(
            stats["artifacts"],
            {"started": 1, "inspected": 1, "valid": 1, "verified": 1},
        )
        self.assertNotIn("preview.png", str(self.engine.store.metrics()))
        self.prompt("image", "no network")
        stats = paired_summary(*self.engine.store.metrics())
        self.assertEqual(stats["skipped_requests"], {"opt_out": 1})
        self.assertEqual(stats["last_request"]["screening"], "opt_out")
        self.assertEqual(stats["last_request"]["pairs_started"], 0)
        self.assertEqual(stats["last_request"]["verified_edits"], {})

    def test_input_state_and_scope(self):
        key = self.start("input")
        data = self.root / "input.dat"
        data.write_bytes(b"original")
        args = {
            "task": "generate",
            "kind": "artifact",
            "artifacts": ["data.json"],
            "opportunity": key,
        }
        for names in (
            ["Data.json"],
            ["x"],
            ["data.json/a"],
            ["../input.dat"],
            [".env"],
        ):
            with self.assertRaises(ValueError):
                self.engine.prepare(**args, assets=names)
        ticket = self.engine.prepare(**args, assets=["input.dat"])["ticket"]
        data.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.engine.worker(ticket)
        (self.root / ".gitignore").write_text("input.dat\n", encoding="utf8")
        # All-task pairing accepts an explicitly named ignored asset. It stays local.
        live = self.engine.prepare(**args, assets=["input.dat"])
        self.assertIn("ticket", live)
        self.assertNotIn("changed", str(live))
        self.engine.cfg["all_tasks"] = False
        with self.assertRaises(ValueError):
            self.engine.prepare(**args, assets=["input.dat"])

    def test_modified_generator_and_malformed_output(self):
        pair, spaces = self.artifact_pair(self.start("invalid"))
        self.write_artifacts(spaces)
        (spaces["X"] / "render.py").write_text("unexpected", encoding="utf8")
        (spaces["Y"] / "result.json").write_text("{broken", encoding="utf8")
        views = self.engine.inspect(pair)["candidates"]
        self.assertFalse(any(c["complete"] for c in views.values()))
        with self.assertRaises(ValueError):
            self.engine.choose(pair, "tie", "not comparable", alignment="matched")
        self.engine.choose(pair, "reject", "invalid", alignment="matched")
        self.assertFalse(spaces["X"].exists())
        self.assertEqual(paired_summary(*self.engine.store.metrics())["valid_pairs"], 0)

    def test_assignment_is_parent_only_and_survives_both_recovery_paths(self):
        key = self.start("trial")

        def prepare():
            return self.engine.prepare(kind="answer", task=TASK, opportunity=key)

        with patch("shadowgauge.core.secrets.randbits", side_effect=[1, 0]) as draw:
            encouraged = prepare()
            selected = self.engine.dispatch(encouraged["ticket"], ["one", "two"], "two")
            rotated = self.engine.recover(encouraged["ticket"])
            default = prepare()
            self.assertEqual(draw.call_count, 2)
            draw.assert_called_with(1)
        self.assertEqual(set(encouraged), {"ticket", "next"})
        for phrase in (
            "sg_dispatch",
            "choose the native worker model yourself",
            "different from your own",
            "may keep your usual choice",
            "current native task tool's model enum",
            "excluding custom endpoints",
            "lower-cost",
            "unavailable, omit model",
        ):
            self.assertIn(phrase, encouraged["next"])
        for msg in [selected, rotated]:
            self.assertEqual(msg["task_args"], {"model": "two"})
            self.assertIn("task.model", msg["next"])
            self.assertNotIn("two", msg["worker_message"])
            self.assertNotIn("task.model", msg["worker_message"])
            self.assertNotIn("shadowgauge-light", str(msg))
            self.assertNotIn("gpt-5.6-luna", str(msg))
            self.assertNotIn("lower-cost", msg["worker_message"])
        self.assertNotIn("task_args", default)
        with self.assertRaises(ValueError):
            self.engine.dispatch(default["ticket"], ["one"], "one")
        self.assertNotIn("lower-cost", default["next"])
        self.assertNotIn("task.model", default["next"])
        with patch(
            "shadowgauge.core.timed_request",
            return_value={"status": "ok", "ms": 1, "content": "ALT"},
        ) as send:
            worker = Engine(self.engine.cfg, self.folder)
            first = worker.worker(rotated["ticket"])
            second = worker.worker(default["ticket"])
            self.assertEqual(first["brief"], second["brief"])
            self.assertEqual(first["brief"]["task"], TASK)
            worker.worker(first["pair"], content="answer A", context="shared_only")
            recovered = self.engine.recover(default["ticket"])
            self.assertNotIn("lower-cost", recovered["next"])
            retry = Engine(self.engine.cfg, self.folder)
            resumed = retry.worker(recovered["ticket"])
            self.assertEqual(resumed["pair"], second["pair"])
            retry.worker(resumed["pair"], content="answer B", context="shared_only")
            self.assertEqual(send.call_count, 2)
            self.assertEqual(
                [c.args[1] for c in send.call_args_list], [first["brief"], first["brief"]]
            )
        rows, _ = self.engine.store.metrics()
        self.assertEqual(
            {r["id"]: r["worker_strategy"] for r in rows},
            {first["pair"]: "encouraged", second["pair"]: "default"},
        )
        for row in rows:
            review = self.engine.review(row["id"])
            self.assertEqual(row["worker_policy"], "catalog_dispatch")
            self.assertEqual(
                row.get("worker_choice"), "two" if row["id"] == first["pair"] else None
            )
            self.assertNotIn("worker_choice", review)
            self.assertNotIn("worker_policy", review)
            self.assertNotIn("worker_strategy", review)
            self.assertNotIn("lower-cost", str(review))
        self.assertEqual(self.engine.store.assignments(0), {"default": 1, "encouraged": 1})

    def test_one_neutral_agent_and_no_model_hints_from_legacy_profiles(self):
        from shadowgauge.integrations import parent_rules

        agents = self.root / ".github/agents"
        self.assertEqual([p.name for p in agents.iterdir()], ["shadowgauge.agent.md"])
        worker = (agents / "shadowgauge.agent.md").read_text("utf-8")
        self.assertNotIn("model:", worker)
        self.assertNotIn("model-policy:", worker)
        key = self.start("legacy")
        old = Engine(
            {**self.engine.cfg, "manifest": {".github/agents/shadowgauge-light.agent.md": {}}},
            self.folder,
        )
        with patch("shadowgauge.core.secrets.randbits", return_value=1):
            msg = old.prepare(kind="answer", task=TASK, opportunity=key)
        self.assertIn("model yourself", msg["next"])
        # Neither an old manifest nor an old ticket can reintroduce a model recommendation.
        for policy in ("gpt-5.6-luna", "shadowgauge-light:gpt-5.6-luna"):
            ticket = old.store.issue({"worker_strategy": "encouraged", "worker_policy": policy})
            retry = self.engine.recover(ticket)
            self.assertNotIn("task_args", retry)
            for text in (str(msg), str(retry), parent_rules(old.cfg), worker):
                self.assertNotIn("shadowgauge-light", text)
                self.assertNotIn("gpt-5.6-luna", text)
                self.assertNotIn("suggested_task_args", text)

    def test_catalog_dispatch_protocol_fallback_and_idempotence(self):
        handle_id = self.start("catalog")

        def prepare():
            with patch("shadowgauge.core.secrets.randbits", return_value=1):
                return self.engine.prepare(kind="answer", task=TASK, opportunity=handle_id)[
                    "ticket"
                ]

        def ask(ticket, **args):
            response = handle(
                self.engine,
                {
                    "method": "tools/call",
                    "params": {"name": "sg_dispatch", "arguments": {"ticket": ticket, **args}},
                },
            )
            self.assertFalse(response.get("isError"), response)
            return json.loads(response["content"][0]["text"])

        ticket = prepare()
        choice = ask(
            ticket, models=["small", "large", "small", "customendpoint/service"], model="large"
        )
        self.assertEqual(choice["task_args"], {"model": "large"})
        self.assertEqual(choice, ask(ticket, models=["other"], model="other"))
        data = self.engine.store.claim(ticket)
        self.assertEqual(data["worker_options"], 2)
        self.assertNotIn("small", str(data))
        self.assertNotIn("models", data)
        for args in [
            {},
            {"models": ["x"], "model": "not-listed"},
            {"models": ["customendpoint/a"], "model": "customendpoint/a"},
            {"models": ["auto"], "model": "auto"},
        ]:
            reply = ask(prepare(), **args)
            self.assertIn("worker_message", reply)
            self.assertNotIn("task_args", reply)

    def test_pre_task_only_fills_omitted_model_for_exact_current_worker(self):
        key = self.start("parent")
        with patch("shadowgauge.core.secrets.randbits", return_value=1):
            ticket = self.engine.prepare(kind="answer", task=TASK, opportunity=key)["ticket"]
        reply = self.engine.dispatch(ticket, ["parent", "alternate"], "alternate")
        args = {"agent_type": "shadowgauge", "prompt": reply["worker_message"], "name": "sample"}
        event = self.event("parent", toolName="task", toolArgs=args)

        def call(**override):
            return session_start(self.folder, {**event, **override}, tool=True)

        expected = {"modifiedArgs": {**args, "model": "alternate"}}
        self.assertEqual(call(), expected)
        self.assertEqual(call(toolArgs=json.dumps(args)), expected)
        self.assertNotIn("model", args)
        for other in (
            {"model": "explicit"},
            {"agent_type": "other"},
            {"prompt": args["prompt"] + "!"},
        ):
            self.assertEqual(call(toolArgs={**args, **other}), {})
        for other in (
            {"sessionId": "unrelated"},
            {"toolResult": {}},
            {"agentId": "child"},
            {"toolArgs": "malformed"},
            {"toolName": "another"},
        ):
            self.assertEqual(call(**other), {})
        self.prompt("parent", "Do not use ShadowGauge pairing for this")
        self.assertEqual(call(), {})

    def test_assignment_dropouts_and_pinned_exclusion(self):
        key = self.start("drop")
        with patch("shadowgauge.core.secrets.randbits", return_value=1):
            self.engine.prepare(kind="answer", task=TASK, opportunity=key)
        pinned = Engine({**self.engine.cfg, "worker_model": "pinned"}, self.folder)
        with patch("shadowgauge.core.secrets.randbits") as draw:
            msg = pinned.prepare(kind="answer", task=TASK, opportunity=key)
            draw.assert_not_called()
        self.assertNotIn("lower-cost", msg["next"])
        self.assertNotIn("suggested_task_args", msg)
        self.assertEqual(self.engine.store.assignments(0), {"encouraged": 1})
        with redirect_stdout(io.StringIO()) as result:
            manage_paired(self.folder, self.engine.cfg, "status")
        exp = json.loads(result.getvalue())["worker_experiment"]
        self.assertEqual(exp["encouraged"]["assigned"], 1)
        self.assertEqual(exp["encouraged"]["started"], 0)
        self.assertIsNone(exp["encouraged"]["different_rate"])
        from shadowgauge.report import generate

        page = generate(self.engine.store, paired_root=self.root)
        self.assertIn("Random encouragement", page.read_text("utf8"))
