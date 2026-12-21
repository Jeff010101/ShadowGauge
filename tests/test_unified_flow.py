"""Integration tests for shadowgauge.handoff delivery and checkpoint. No network."""

import datetime as dt
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from shadowgauge import handoff, integrations
from shadowgauge.continuous import _init, invalidate, on_event, revoke
from shadowgauge.core import Store, digest

ACTION = json.dumps({"action": "finish", "files": {"a.py": "x=2"}})


class HandoffFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "source"
        self.root.mkdir()
        (self.root / "a.py").write_text("x=1", encoding="utf8")
        self.store = Store(self.home / "profile")
        self.cfg = {
            "root": str(self.root),
            "unified": True,
            "limit": 0,
            "backup": "install",
            "b": {},
            "paired": True,
            "allow": ["*"],
        }
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.sid = "example"
        self.s = digest(self.sid)
        with self.store.db() as db:
            _init(db)
            db.execute("INSERT INTO nudges VALUES('tag',?,'eligible',0)", (time.time() - 1,))
            db.execute("INSERT INTO pair_sessions VALUES(?,'test','tag',NULL,0)", (self.s,))
        base = {"a.py": "x=1"}
        self.rid = "r1"
        unit = {
            "source": "delegate",
            "task": "t",
            "base": base,
            "seed": digest(base),
            "child": "c1",
            "backup": "install",
        }
        self.assertTrue(handoff.save(self.store, self.rid, self.s, "tag", unit))

    def event(self, ts=None, response=ACTION):
        ev = {"agentId": "c1", "sessionId": self.sid, "response": response}
        if ts is not None:
            ev["timestamp"] = ts
        return ev

    def publish_b(self):
        cand = {"status": "ok", "content": {"files": {"a.py": "x=3"}, "answer": ""}}
        handoff.publish(self.store, self.rid, cand)

    def deliver(self, **kw):
        return handoff.deliver(self.store.folder, self.cfg, self.event(**kw))

    def test_parallel_votes_can_explain_a_combined_file_without_adoption(self):
        from shadowgauge.shadow import _claim, records

        base = "class Suite:\n    def test_first(self): pass\n"
        left = "    def test_left(self): pass\n"
        right = "    def test_right(self): pass\n"
        path = self.root / "a.py"
        path.write_text(base)
        for rid, vote, native, candidate in (
            ("left", "a", base + left, base + "# other"),
            ("right", "b", base + "# alternative", base + right),
        ):
            unit = {
                "source": "delegate",
                "task": "t",
                "base": {"a.py": base},
                "child": rid,
                "backup": "install",
            }
            handoff.save(self.store, rid, self.s, "tag", unit)
            handoff.publish(
                self.store, rid, {"status": "ok", "content": {"files": {"a.py": candidate}}}
            )
            event = self.event(response=json.dumps({"action": "finish", "files": {"a.py": native}}))
            event["agentId"] = rid
            handoff.deliver(self.store.folder, self.cfg, event)
            _claim(
                self.store,
                {
                    "id": rid,
                    "ts": time.time(),
                    "stage": "offered",
                    "source": "delegate",
                    "handoff": "review",
                    "parent_vote": vote,
                    "a": {"status": "ok"},
                    "b": {"status": "ok"},
                    "parity": True,
                },
                0,
            )

        for text, count in ((base + right + left, 1), (base + right + left + "# added", None)):
            path.write_text(text)
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
            rows = list(records(self.store, 0))
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertEqual(row["selected"], "unmatched")
                self.assertFalse(row["verified"])
                self.assertEqual(row.get("combined_files"), count)
                self.assertNotIn("test_left", json.dumps(row))

    def test_parallel_edits_share_context_without_sharing_adoption(self):
        from shadowgauge.shadow import _claim, records
        from shadowgauge.shadow_review import handoffs

        base = {"a.py": "x=1", "b.py": "y=1", "c.py": "z=1"}
        for path, value in base.items():
            (self.root / path).write_text(value)
        for rid, native, candidate in (
            ("left", {"a.py": "x=2", "b.py": "y=2"}, {"a.py": "x=3", "b.py": "y=3"}),
            ("right", {"c.py": "z=2"}, {"c.py": "z=3", "b.py": "y=1"}),
        ):
            unit = {
                "source": "delegate",
                "task": "t",
                "base": base,
                "child": rid,
                "backup": "install",
            }
            handoff.save(self.store, rid, self.s, "tag", unit)
            handoff.publish(self.store, rid, {"status": "ok", "content": {"files": candidate}})
            event = self.event(response=json.dumps({"action": "finish", "files": native}))
            event["agentId"] = rid
            handoff.deliver(self.store.folder, self.cfg, event)
            self.assertEqual(handoff.get(self.store, rid)["handoff"], "review")
            row = {
                "id": rid,
                "ts": time.time(),
                "stage": "offered",
                "source": "delegate",
                "handoff": "review",
                "a": {"status": "ok"},
                "b": {"status": "ok"},
                "parity": True,
            }
            _claim(self.store, row, 0)
        (self.root / "a.py").write_text("x=2")
        handoff.checkpoint(self.store.folder, self.cfg, self.s)
        self.assertEqual(handoffs(records(self.store, 0))["adopted"], {"a": 0, "b": 0})
        (self.root / "b.py").write_text("y=2")
        (self.root / "c.py").write_text("z=3")
        with patch("shadowgauge.shadow.spawn") as spawn:
            for _ in range(2):
                handoff.checkpoint(self.store.folder, self.cfg, self.s)
            spawn.assert_not_called()
        self.assertEqual(handoffs(records(self.store, 0))["adopted"], {"a": 1, "b": 1})
        self.assertTrue(all(handoff.get(self.store, rid)["settled"] for rid in ("left", "right")))

    def test_transient_tests_do_not_forfeit_a_ready_pair(self):
        self.publish_b()
        files = {"a.py": "x=4", "test_probe_sandbox.py": "import unittest"}
        with patch("shadowgauge.shadow_agent.check", return_value="pass") as check:
            result = self.deliver(response=json.dumps({"action": "test", "files": files}))
        self.assertEqual(result["decision"], "block")
        check.assert_called_once_with(files)
        unit = handoff.get(self.store, self.rid)
        self.assertEqual(unit["state"]["overlay"], {"a.py": "x=4"})
        result = self.deliver(response=json.dumps({"action": "finish"}))
        self.assertNotIn("test_probe_sandbox.py", result["modifiedResponse"])
        self.assertEqual(handoff.get(self.store, self.rid)["handoff"], "review")

    def test_concurrent_delivery_keeps_first_receipt(self):
        self.publish_b()
        original = handoff.offer

        def race(*args):
            with patch.object(handoff, "offer", original):
                self.first = self.deliver()["modifiedResponse"]
            return original(*args)

        with patch.object(handoff, "offer", race):
            self.assertEqual(self.deliver(), {})
        self.assertIn(handoff.get(self.store, self.rid)["receipt"], self.first)

    def test_bad_native_decode_can_still_recover(self):
        self.publish_b()
        with patch.object(handoff, "decode_action", side_effect=ValueError):
            self.assertIn("modifiedResponse", self.deliver())
        self.assertEqual(handoff.get(self.store, self.rid)["handoff"], "recover")

    def test_unrewritten_prompt_counts_as_local_delivery_gap(self):
        from shadowgauge.reliability import executions
        from shadowgauge.shadow_trace import NativeTrace

        trace = NativeTrace(self.root, {})
        trace.feed("user.message", {"content": handoff.CONTRACT + '{"task":"mention SG_FILES []"}'})
        self.assertFalse(trace.unwrapped)
        trace.feed("user.message", {"content": 'Edit\nSG_FILES ["a.py"]'})
        self.publish_b()
        self.deliver(response="ordinary response")
        row = {"id": self.rid, "ts": time.time(), "a": {"status": "ok"}, "b": {"status": "ok"}}
        handoff.finish(self.store, self.cfg, row, trace, lambda: True)
        self.assertFalse(row["parity"])
        self.assertEqual(row["handoff"], "recover")
        self.assertEqual(row["reason"], "missing_brief")
        native = next(r for r in executions([], [row]) if r["actor"] == "native")
        self.assertEqual(native["group"], "local")

    def test_invalid_native_json_keeps_only_the_parser_category(self):
        from shadowgauge.shadow_trace import NativeTrace

        self.publish_b()
        self.deliver(response='{"answer":"private fragment')
        row = {"id": self.rid, "ts": time.time(), "a": {"status": "ok"}, "b": {"status": "ok"}}
        handoff.finish(self.store, self.cfg, row, NativeTrace(self.root, {}), lambda: True)
        self.assertEqual(row["a"]["json_error"], "unexpected_end")
        self.assertNotIn("finish_reason", row["a"])
        self.assertNotIn("private fragment", json.dumps(row))

    def test_incomplete_action_without_backup_does_not_reach_parent_as_a_patch(self):
        broken = '{"action":"finish","files":{"a.py":"private fragment'
        out = self.deliver(response=broken)
        self.assertIn("No complete proposal", out["modifiedResponse"])
        self.assertNotIn("private fragment", str(out))
        unit = handoff.get(self.store, self.rid)
        self.assertEqual(unit["native_json_error"], "unexpected_end")
        self.assertEqual((unit["handoff"], unit["order"]), ("continue", []))
        self.assertNotIn("a", unit)
        self.assertEqual(self.deliver(response=broken), {})

    def test_incomplete_action_recovery_returns_only_the_ready_proposal(self):
        self.publish_b()
        out = self.deliver(response='{"action":"finish","files":{"a.py":"private fragment')
        self.assertIn("x=3", out["modifiedResponse"])
        self.assertNotIn("private fragment", str(out))
        self.assertEqual(handoff.get(self.store, self.rid)["handoff"], "recover")

    def test_unstructured_native_advice_still_passes_through_without_a_backup(self):
        self.assertEqual(self.deliver(response="Review the import before editing."), {})

    def test_only_file_scoped_captures_omit_narration_in_review(self):
        unit = {
            "task": "Fix and explain",
            "base": {"a.txt": "old"},
            "a": {"files": {"a.txt": "first"}, "answer": "First explanation"},
            "b": {"files": {"a.txt": "second"}, "answer": "Second explanation"},
        }
        with patch("shadowgauge.shadow_review.judge_pair") as judge:
            handoff.evaluate(self.cfg, {}, dict(unit, outputs=["a.txt"]), lambda: True)
            a, b = judge.call_args.args[4:6]
            self.assertEqual((a["answer"], b["answer"]), ("", ""))
            handoff.evaluate(self.cfg, {}, unit, lambda: True)
            a, b = judge.call_args.args[4:6]
            self.assertEqual(
                (a["answer"], b["answer"]), ("First explanation", "Second explanation")
            )

    def test_rejected_native_is_distinct_from_no_response(self):
        self.publish_b()
        self.deliver(response=json.dumps({"action": "finish", "files": {"other.py": "x"}}))
        unit = handoff.get(self.store, self.rid)
        self.assertEqual(unit["native_format"], "outside_snapshot")
        row = {}
        handoff.evaluate(self.cfg, row, unit, lambda: True)
        self.assertEqual(row["reason"], "invalid_native")
        handoff.evaluate(self.cfg, row, {}, lambda: True)
        self.assertEqual(row["reason"], "missing_native")

    def log(self, *events):
        """Write a tiny synthetic JSONL log. Events: (type, ts, data, child_or_None, id)."""
        path = self.home / "synthetic" / "events.jsonl"
        path.parent.mkdir(exist_ok=True)
        lines = [
            json.dumps(
                {
                    "type": k,
                    "timestamp": dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(),
                    "data": d,
                    "agentId": c,
                    "id": i,
                }
            )
            for k, t, d, c, i in events
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf8")
        self.enterContext(patch.object(handoff, "_session", return_value=path))

    def turn(self):
        return self.rows("SELECT turn FROM pair_sessions WHERE session=?", (self.s,))[0][0]

    def steer(self, content, t, mid="m1", child=None, eid="e1"):
        data = {"delivery": "steering", "content": content, "messageId": mid}
        return ("user.message", t, data, child, eid)

    def interaction(self, *, note="Also test zero.", iid="shared", mirror=None):
        t = time.time()
        hook = {"hookType": "userPromptSubmitted", "input": {"sessionId": self.sid, "prompt": TASK}}
        idle = {
            "delivery": "idle",
            "content": mirror or TASK,
            "interactionId": "shared",
            "transformedContent": "private context",
        }
        steering = {"delivery": "steering", "messageId": "n", "content": note, "interactionId": iid}
        self.log(
            ("hook.start", t, hook, None, "h"),
            ("user.message", t + 1, idle, None, "u"),
            ("tool.execution_start", t + 2, {"toolName": "edit"}, None, "e"),
            ("user.message", t + 240, steering, None, "s1"),
            ("user.message", t + 241, dict(steering, content="child text"), "kid", "s2"),
            ("user.message", t + 242, steering, None, "s3"),
        )
        return self.home / "synthetic" / "events.jsonl", t

    def test_steering_retains_one_request_without_copying_context(self):
        path, since = self.interaction()
        for _ in range(2):
            handoff.sync_steering(self.store.folder, self.cfg, self.s, self.sid)
        self.assertEqual(self.turn(), "tag")
        self.assertEqual(len(self.rows("SELECT id FROM nudges")), 1)
        self.assertEqual(handoff._request(path, self.sid, since), TASK + "\n\nAlso test zero.")

    def test_steer_after_capture_preserves_the_original_file(self):
        self.interaction()
        base = {"m.py": "original"}
        handoff.save(
            self.store,
            "direct",
            self.s,
            "tag",
            {
                "task": TASK,
                "source": "parent",
                "base": base,
                "seed": digest(base),
                "backup": "install",
            },
        )
        (self.root / "m.py").write_text("changed")
        with patch("shadowgauge.shadow.spawn") as spawn:
            handoff.sync_steering(self.store.folder, self.cfg, self.s, self.sid)
            # An explicit budget fitting just the original task must not drop the steer.
            limited = dict(self.cfg, max_task_bytes=len(TASK.encode()))
            handoff.checkpoint(self.store.folder, limited, self.s, self.sid)
            spawn.assert_not_called()
            self.assertNotIn("a", handoff.get(self.store, "direct"))
            handoff.checkpoint(self.store.folder, self.cfg, self.s, self.sid)
            spawn.assert_called_once_with(self.store.folder, self.cfg, "unit-run", "direct")
        captured = handoff.get(self.store, "direct")
        self.assertIn(TASK + "\n\nAlso test zero.", captured["task"])
        self.assertEqual(captured["base"], base)
        self.assertEqual(handoff.get(self.store, self.rid)["task"], "t")

    def test_steering_needs_both_interaction_and_prompt_match(self):
        for other in ({"iid": None}, {"iid": "other"}, {"mirror": "another request"}):
            with self.subTest(other=other):
                path, since = self.interaction(**other)
                self.assertEqual(handoff._request(path, self.sid, since), "Also test zero.")

    def test_opt_out_in_a_linked_steer_still_revokes_the_task(self):
        path, since = self.interaction(note="Do not share this code.")
        handoff.sync_steering(self.store.folder, self.cfg, self.s, self.sid)
        self.assertIsNone(self.turn())
        self.assertIsNone(handoff.get(self.store, self.rid))
        self.assertIsNone(handoff._request(path, self.sid, since))

    def test_sync_steering_eligible_duplicate_and_stale(self):
        now = time.time()
        steer = self.steer(TASK, now)
        self.log(
            self.steer(TASK, now - 50, "old", eid="e0"),
            steer,
            steer,
            self.steer(TASK, now, "m1", eid="e2"),
            self.steer(TASK, now + 1, "c", "kid", "e3"),
        )
        nudges = len(self.rows("SELECT id FROM nudges"))
        handoff.sync_steering(self.store.folder, self.cfg, self.s, self.sid)
        handoff.sync_steering(self.store.folder, self.cfg, self.s, self.sid)
        turn = self.turn()
        self.assertNotIn(turn, (None, "tag"))
        self.assertEqual(
            self.rows("SELECT reason FROM nudges WHERE id=?", (turn,)), [("eligible",)]
        )
        self.assertEqual(len(self.rows("SELECT id FROM nudges")), nudges + 1)
        self.assertIsNotNone(handoff.get(self.store, self.rid))

    def test_sync_steering_ignores_earlier_and_purges_on_opt_out(self):
        self.log(self.steer("Do not share this code.", time.time() - 50))
        handoff.sync_steering(self.store.folder, self.cfg, self.s, self.sid)
        self.assertEqual(self.turn(), "tag")
        self.log(self.steer("Do not share this code.", time.time()))
        handoff.sync_steering(self.store.folder, self.cfg, self.s, self.sid)
        self.assertIsNone(self.turn())
        self.assertIsNone(handoff.get(self.store, self.rid))

    def vote_setup(self, *messages):
        from shadowgauge.shadow import _claim

        _claim(self.store, {"id": self.rid, "stage": "captured", "ts": time.time()}, 0)
        unit = {"order": ["b", "a"], "cutoff": time.time() - 5, "read_only": True}
        self.log(
            *[
                (
                    "assistant.message",
                    time.time(),
                    {"content": f"Done.\n\n[sg-{'ab' * 8}]: #{v}"},
                    c,
                    f"v{i}",
                )
                for i, (v, c) in enumerate(messages)
            ]
        )
        handoff._votes(self.store, self.cfg, self.s, {"ab" * 8: (self.rid, unit)})
        vote = self.rows(
            "SELECT json_extract(data,'$.parent_vote') FROM shadows WHERE id=?", (self.rid,)
        )
        self.assertEqual((self.root / "a.py").read_text(encoding="utf8"), "x=1")
        return vote[0][0], handoff.get(self.store, self.rid).get("settled")

    def test_subsequent_edit_revert_and_validation_are_observations(self):
        from shadowgauge.followup import activities
        from shadowgauge.shadow import _claim, records

        self.publish_b()
        self.deliver()
        _claim(
            self.store,
            {
                "id": self.rid,
                "ts": time.time(),
                "stage": "offered",
                "handoff": "review",
                "source": "delegate",
            },
            0,
        )
        source = self.root / "a.py"
        source.write_text("x=2", encoding="utf8")
        handoff.checkpoint(self.store.folder, self.cfg, self.s)
        self.assertTrue(records(self.store, 0)[0]["verified"])
        raw = self.rows("select * from adopted_files")
        self.assertTrue(raw)
        self.assertNotIn("a.py", str(raw))
        self.assertNotIn("x=1", str(raw))
        self.assertIn("additionalContext", self.prompt("Add tests to a.py"))
        t = time.time()
        self.log(
            (
                "tool.execution_start",
                t,
                {"toolName": "edit", "arguments": {"path": "a.py"}},
                None,
                "change",
            ),
            (
                "tool.execution_start",
                t,
                {
                    "toolName": "powershell",
                    "toolCallId": "test",
                    "arguments": {"command": "python -m unittest"},
                },
                None,
                "check",
            ),
            (
                "tool.execution_complete",
                t,
                {"toolCallId": "test", "toolTelemetry": {"metrics": {"exit_code": 1}}},
                None,
                "result",
            ),
        )
        source.write_text("x=7", encoding="utf8")
        handoff.checkpoint(self.store.folder, self.cfg, self.s, self.sid)
        after = records(self.store, 0)[0]
        self.assertEqual(activities(self.store, 0)[self.turn()], "editor_change")
        self.assertEqual(after["later_changed"], 1)
        self.assertEqual(after["later_restored"], 0)
        self.assertEqual(after["later_validation"], "fail")
        source.write_text("x=1", encoding="utf8")
        handoff.checkpoint(self.store.folder, self.cfg, self.s, self.sid)
        final = records(self.store, 0)[0]
        self.assertEqual(final["later_restored"], 1)
        self.assertEqual(final["selected"], "a")
        self.assertNotIn("unittest", str(final))

    def test_votes_parent_counts_child_ignored(self):
        self.assertEqual(self.vote_setup(("X", None), ("Y", "kid")), ("b", 1))

    def test_vote_and_readback_survive_interrupted_followup(self):
        from shadowgauge.shadow import _claim, records

        self.publish_b()
        self.deliver()
        unit = handoff.get(self.store, self.rid)
        _claim(self.store, {"id": self.rid, "stage": "offered", "ts": time.time()}, 0)
        label = "XY"[unit["order"].index("b")]
        answer = f"[sg-{unit['receipt']}]: #{label}-both-equal"
        self.log(("assistant.message", time.time(), {"content": answer}, None, "vote"))
        (self.root / "a.py").write_text("x=3", encoding="utf8")
        with (
            patch("shadowgauge.followup.observe", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            handoff.checkpoint(self.store.folder, self.cfg, self.s, self.sid)
        row = records(self.store, 0)[0]
        self.assertEqual((row["parent_vote"], row["quality"], row["selected"]), ("b", "equal", "b"))
        self.assertTrue(row["verified"])

    def test_partial_changes_are_evidence_without_whole_unit_credit(self):
        from shadowgauge.shadow import _claim, _save, records
        from shadowgauge.shadow_review import handoffs

        row = {
            "id": self.rid,
            "ts": time.time(),
            "stage": "captured",
            "source": "delegate",
            "a": {"status": "ok"},
            "b": {"status": "ok"},
            "parity": True,
        }
        _claim(self.store, row, 0)
        unit = {
            "base": {
                "f": "old",
                "g": None,
                "h": "orig",
                "i": "0",
                "j": "unchanged",
                "doc": "context",
            },
            "order": ["b", "a"],
            "a": {"files": {"f": "A", "g": "X", "h": "both\n", "i": "1", "j": "new"}},
            "b": {"files": {"f": "Y", "g": "B", "h": "both\n", "i": "2", "doc": "context"}},
        }
        current = dict(unit["base"], f="A", g="B", h="both\r\n", i="manual")
        self.assertEqual(handoff.record_readback(self.store, self.rid, unit, current), "unmatched")
        _save(self.store, dict(row, handoff="review"))
        saved = records(self.store, 0)[0]
        self.assertFalse(saved["verified"])
        counts = {"a": 1, "b": 1, "same": 1, "unchanged": 1, "other": 1}
        self.assertEqual(saved["file_matches"], counts)
        self.assertEqual(handoffs([saved])["file_matches"], counts)
        self.assertEqual(handoffs([saved])["adopted"], {"a": 0, "b": 0})
        unit["order"] = ["a"]
        handoff.record_readback(self.store, self.rid, unit, current)
        saved = records(self.store, 0)[0]
        self.assertEqual(
            saved["file_matches"], {"a": 2, "b": 0, "same": 0, "unchanged": 1, "other": 2}
        )
        self.assertIsNone(handoffs([dict(saved, handoff="native")])["file_matches"])

    def test_ratings_follow_blind_order_and_do_not_decide_adoption(self):
        from shadowgauge.shadow import _claim, records
        from shadowgauge.shadow_review import handoffs

        self.publish_b()
        with patch("shadowgauge.handoff.secrets.randbits", return_value=1):
            self.deliver()
        unit = handoff.get(self.store, self.rid)
        r = {
            "id": self.rid,
            "stage": "offered",
            "source": "delegate",
            "ts": time.time(),
            "handoff": "review",
            "parity": True,
            "parent_model": "m1",
            "a": {"status": "ok", "model": "m1"},
            "b": {"status": "ok", "model": "m2"},
            "tests": {"a": "pass/pass", "b": "pass/pass"},
        }
        _claim(self.store, r, 0)
        answer = f"Done.\n\n[sg-{unit['receipt']}]: #X-both-equal"
        self.log(("assistant.message", time.time(), {"content": answer}, None, "v1"))
        handoff.checkpoint(self.store.folder, self.cfg, self.s)
        first = records(self.store, 0)[0]
        self.assertEqual(
            (first["parent_vote"], first["acceptable"], first["quality"]), ("b", "both", "equal")
        )
        self.assertFalse(first["verified"])
        (self.root / "a.py").write_text("x=2", encoding="utf8")
        handoff.checkpoint(self.store.folder, self.cfg, self.s)
        h = handoffs(records(self.store, 0))
        self.assertEqual(h["adopted"], {"a": 1, "b": 0})
        # The decision message carried no model, so the dispatch ID cannot prove a match.
        self.assertEqual(h["ratings"]["unknown"]["choices_when_both_equal"], {"b": 1})
        self.assertEqual(h["ratings"]["different"]["reviews"], 0)
        self.assertEqual(h["edit_checks"]["pass"], 1)

    def test_repeated_vote_with_conflicting_reviewer_models_keeps_only_the_choice(self):
        from shadowgauge.shadow import _claim, records

        self.publish_b()
        self.deliver()
        unit = handoff.get(self.store, self.rid)
        _claim(
            self.store,
            {
                "id": self.rid,
                "stage": "offered",
                "source": "delegate",
                "ts": time.time(),
                "handoff": "review",
                "parent_model": "dispatch",
            },
            0,
        )
        vote = f"[sg-{unit['receipt']}]: #X-both-equal"
        self.log(
            *[
                ("assistant.message", time.time(), {"content": vote, "model": model}, None, str(i))
                for i, model in enumerate(("first", "second", "first"))
            ]
        )
        handoff.checkpoint(self.store.folder, self.cfg, self.s)
        (saved,) = records(self.store, 0)
        self.assertEqual(saved["parent_vote"], unit["order"][0])
        self.assertNotIn("review_model", saved)

    def test_review_model_can_differ_from_dispatch_and_is_exported(self):
        import csv

        from shadowgauge.report import shadow_section
        from shadowgauge.shadow import _claim, records
        from shadowgauge.shadow_review import summary

        self.publish_b()
        self.deliver()
        unit = handoff.get(self.store, self.rid)
        _claim(
            self.store,
            {
                "id": self.rid,
                "stage": "offered",
                "source": "delegate",
                "ts": time.time(),
                "handoff": "review",
                "parity": True,
                "parent_model": "m1",
                "a": {"status": "ok", "model": "m1"},
                "b": {"status": "ok", "model": "m2", "models": ["m2", "m3"], "calls": 2},
            },
            0,
        )
        message = {"content": f"Private.\n\n[sg-{unit['receipt']}]: #X-both-equal", "model": "m4"}
        self.log(("assistant.message", time.time(), message, None, "vote"))
        handoff.checkpoint(self.store.folder, self.cfg, self.s)
        rows = records(self.store, 0)
        stats = summary(rows)
        self.assertEqual(stats["handoff"]["ratings"]["different"]["reviews"], 1)
        shadow_section(stats, rows, self.store.folder)
        with (self.store.folder / "shadow.csv").open(encoding="utf-8-sig", newline="") as f:
            row = next(csv.DictReader(f))
        self.assertEqual(row["Main model"], "m1")
        self.assertEqual(row["Review model"], "m4")
        self.assertEqual(row["Model group"], "different")
        self.assertEqual(row["B reported models"], "m2, m3")
        self.assertEqual(row["B calls"], "2")
        self.assertEqual(row["Files unchanged"], "1")
        self.assertEqual(row["Files b"], "0")
        self.assertEqual(row["Quality"], "equal")
        self.assertEqual(row["Verified"], "False")
        self.assertNotIn("Private", str(row))

    def test_ratings_are_optional_and_remapped(self):
        from shadowgauge.shadow import records

        self.assertEqual(self.vote_setup(("Y-X-X", None)), ("a", 1))
        row = records(self.store, 0)[0]
        self.assertEqual((row["acceptable"], row["quality"]), ("b", "b"))

    def test_votes_conflict_fails_closed(self):
        self.assertEqual(self.vote_setup(("X", None), ("Y", None)), (None, None))

    def test_offered_adoptions_stay_attributable_after_later_turn(self):
        (self.root / "b.py").write_text("b=1", encoding="utf8")
        (self.root / "c.py").write_text("c=1", encoding="utf8")
        (self.root / "d.py").write_text("d=1", encoding="utf8")
        for rid, child, out in (("t1", "k1", "b.py"), ("t2", "k2", "c.py")):
            base = {"a.py": "x=1", out: out[0] + "=1"}
            unit = {
                "source": "delegate",
                "task": "t",
                "base": base,
                "seed": digest(base),
                "child": child,
                "backup": "install",
            }
            self.assertTrue(handoff.save(self.store, rid, self.s, "tag", unit))
            handoff.publish(
                self.store,
                rid,
                {"status": "ok", "content": {"files": {out: out[0] + "=3"}, "answer": ""}},
            )
            ev = {
                "agentId": child,
                "sessionId": self.sid,
                "timestamp": (time.time() + 5) * 1000,
                "response": json.dumps({"action": "finish", "files": {out: out[0] + "=2"}}),
            }
            self.assertIn("modifiedResponse", handoff.deliver(self.store.folder, self.cfg, ev))
        self.prompt(f"{TASK} Also update d.py.")
        ((turn,),) = self.rows("SELECT turn FROM pair_sessions WHERE session=?", (self.s,))
        later = {"a.py": "x=1", "e.py": None}
        handoff.save(
            self.store,
            "t3",
            self.s,
            turn,
            {
                "source": "delegate",
                "task": "t",
                "base": later,
                "seed": digest(later),
                "backup": "install",
            },
        )
        note = {"d.py": "d=1"}
        handoff.save(
            self.store,
            digest(turn + "\0parent"),
            self.s,
            turn,
            {
                "source": "parent",
                "task": TASK,
                "base": note,
                "seed": digest(note),
                "backup": "install",
            },
        )
        (self.root / "b.py").write_text("b=3", encoding="utf8")
        (self.root / "c.py").write_text("c=2", encoding="utf8")
        (self.root / "d.py").write_text("d=2", encoding="utf8")
        with patch("shadowgauge.handoff.record_readback") as rb, patch("shadowgauge.shadow.spawn"):
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
        seen = {c.args[1]: c.args[3] for c in rb.call_args_list}
        self.assertEqual(seen.get("t1"), {"a.py": "x=1", "b.py": "b=3"})
        self.assertEqual(seen.get("t2"), {"a.py": "x=1", "c.py": "c=2"})
        for rid in ("t1", "t2"):
            self.assertFalse(handoff.get(self.store, rid).get("settled"))

    def test_new_parent_capture_after_abandoned_proposal(self):
        (self.root / "b.py").write_text("b=1", encoding="utf8")
        base = {"a.py": "x=1", "b.py": "b=1"}
        unit = {
            "source": "delegate",
            "task": "t",
            "base": base,
            "seed": digest(base),
            "child": "k1",
            "backup": "install",
        }
        self.assertTrue(handoff.save(self.store, "t1", self.s, "tag", unit))
        ev = {
            "agentId": "k1",
            "sessionId": self.sid,
            "response": json.dumps({"action": "finish", "files": {"b.py": "b=2"}}),
        }
        self.assertIn("modifiedResponse", handoff.deliver(self.store.folder, self.cfg, ev))
        request = "Change b.py so that b holds 5 instead."
        self.prompt(request)
        ((turn,),) = self.rows("SELECT turn FROM pair_sessions WHERE session=?", (self.s,))
        edit = {"sessionId": self.sid, "toolArgs": json.dumps({"path": "b.py"})}
        with (
            patch.object(handoff, "_session", return_value=self.home / "events.jsonl"),
            patch.object(handoff, "_request", return_value=request),
        ):
            handoff.capture(self.store.folder, self.cfg, self.s, edit)
        parent = handoff.get(self.store, digest(turn + "\0parent"))
        self.assertIsNotNone(parent)
        self.assertEqual(parent["source"], "parent")
        self.assertIn("b.py", parent["base"])

    def test_anonymous_skip_for_external_edits_including_mixed_batch(self):
        from shadowgauge.followup import skip_counts

        cfg = {**self.cfg, "client": "vscode", "all_tasks": True}
        external = str(self.root.parent / "private-probe.py")
        event = {"sessionId": self.sid, "toolName": "edit", "toolArgs": {"path": external}}
        with patch.object(handoff, "snapshot") as snap:
            on_event(self.store.folder, cfg, event, False, True)
            event.update(
                toolName="multi_replace_string_in_file",
                toolArgs={"replacements": [{"filePath": "a.py"}, {"filePath": external}]},
            )
            on_event(self.store.folder, cfg, event, False, True)
            snap.assert_not_called()
        self.assertEqual(skip_counts(self.store, 0), {"edit_outside_checkout": 2})
        self.assertNotIn("private-probe", repr(self.rows("SELECT * FROM hook_skips")))

    def test_copilot_raw_patch_freezes_project_files(self):
        cfg = {**self.cfg, "client": "vscode"}
        raw = "*** Begin Patch\n*** Update File: b.py\n@@\n-x=1\n+x=2\n*** End Patch"
        (self.root / "b.py").write_text("x=1", "utf8")
        event = {"sessionId": self.sid, "toolName": "apply_patch"}
        for arg in (raw, json.dumps(raw), raw.replace("\n", "\r\n"), {"input": raw}):
            self.assertEqual(handoff.edit_paths(dict(event, toolArgs=arg)), ["b.py"])
        for bad in ("run " + raw, raw + "\ncommand", raw.split("*** End")[0]):
            self.assertEqual(handoff.edit_paths(dict(event, toolArgs=bad)), [])
        with (
            patch.object(handoff, "_session", return_value=self.home / "events.jsonl"),
            patch.object(handoff, "_request", return_value="Fix b.py"),
            patch.object(handoff, "sync_steering"),
        ):
            on_event(self.store.folder, cfg, dict(event, toolArgs=raw), False, True)
        parent = handoff.get(self.store, digest("tag\0parent"))
        self.assertEqual(parent["base"], {"b.py": "x=1"})

    def test_inline_manifest_at_end_of_delegation(self):
        args = {"agent_type": "sg-developer"}

        def enroll(prompt):
            return handoff.enroll(self.store.folder, self.cfg, self.s, dict(args, prompt=prompt))

        mark = 'SG_FILES ["a.py"]'
        with (
            patch.object(handoff, "_session", return_value=True),
            patch.object(handoff, "_call", return_value=("inline", "main")),
        ):
            self.assertEqual(enroll("Fix it. " + mark + " later"), {})
            self.assertEqual(enroll("Fix it. " + mark + " " + mark), {})
            self.assertEqual(enroll("Fix it. " + mark + '"'), {})
            result = enroll("Return the corrected implementation. " + mark)
        self.assertIn("modifiedArgs", result)
        prompt = result["modifiedArgs"]["prompt"]
        packet = json.loads(prompt[len(handoff.CONTRACT) :])
        self.assertEqual(packet, handoff.brief(packet["task"], {"a.py": "x=1"}, {}))
        self.assertIn("complete updated files", packet["response_contract"])
        unit = handoff.get(self.store, digest(self.s + "\0inline"))
        self.assertEqual(unit["task"], "Return the corrected implementation.")
        self.assertEqual(unit["base"], {"a.py": "x=1"})

    def test_successful_background_launch_explains_the_transformed_prompt(self):
        from shadowgauge.shadow import counts

        cfg = {**self.cfg, "client": "vscode", "shadow": True}
        args = {
            "agent_type": "sg-developer",
            "mode": "background",
            "prompt": handoff.CONTRACT
            + "\n"
            + json.dumps(handoff.brief("private task", {"a.py": "private source"}, {})),
        }

        def post(result="success", **change):
            event = {
                "sessionId": self.sid,
                "toolName": "task",
                "toolArgs": {**args, **change},
                "toolResult": {"resultType": result},
            }
            return on_event(self.store.folder, cfg, event, False, True)

        for _ in range(2):
            message = post()["additionalContext"]
            self.assertIn("SG_FILES", message)
            self.assertIn("read_agent", message)
            self.assertNotIn("private", message)
        self.assertEqual(post("error"), {})
        self.assertEqual(counts(self.store, 0), {"tag": 2})
        self.assertEqual(post(mode="sync"), {})
        self.assertEqual(post(agent_type="general-purpose"), {})
        self.assertEqual(post(prompt="unmodified"), {})
        with self.store.db() as db:
            db.execute("UPDATE pair_sessions SET turn=NULL WHERE session=?", (self.s,))
        self.assertEqual(post(), {})

    def test_expanded_followup_refreezes_sources(self):
        def enroll(doc):
            args = {
                "agent_type": "sg-developer",
                "prompt": handoff.CONTRACT + "\n" + json.dumps(doc),
            }
            with (
                patch.object(handoff, "_session", return_value=True),
                patch.object(handoff, "_call", return_value=("fresh", "main")),
            ):
                return handoff.enroll(self.store.folder, self.cfg, self.s, args)

        brief = handoff.brief("Implement a.py", {"a.py": "stale copy"}, {})
        self.assertEqual(enroll(dict(brief, history=["old"])), {})
        self.assertEqual(enroll(dict(brief, changes={"a.py": "new"})), {})
        self.assertEqual(enroll(dict(brief, task="do not upload")), {})
        with self.assertRaises(ValueError):
            enroll(dict(brief, sources={"../outside.py": None}))
        result = enroll(brief)["modifiedArgs"]["prompt"]
        self.assertNotIn("stale copy", result)
        self.assertIn("x=1", result)
        unit = handoff.get(self.store, digest(self.s + "\0fresh"))
        self.assertEqual((unit["base"], unit["task"]), ({"a.py": "x=1"}, "Implement a.py"))

    def test_stale_prepare_for_code_redirects_to_delegation_before_confirmation(self):
        cfg = {**self.cfg, "shadow": True, "client": "vscode"}
        ev = {
            "sessionId": self.sid,
            "toolName": "shadowgauge-sg_prepare",
            "toolArgs": json.dumps({"kind": "fix", "paths": ["a.py"]}),
        }
        result = on_event(self.store.folder, cfg, ev, False, True)
        self.assertEqual(result["permissionDecision"], "deny")
        self.assertIn("sg-developer", result["permissionDecisionReason"])
        self.assertIn("SG_FILES", result["permissionDecisionReason"])
        with patch("shadowgauge.observe.ordinary_background_active", return_value=False):
            ev["toolArgs"] = {"kind": "artifact"}
            self.assertEqual(on_event(self.store.folder, cfg, ev, False, True), {})

    def test_invalid_sg_dispatch_never_enters_ordinary_monitor(self):
        cfg = {**self.cfg, "shadow": True, "client": "vscode"}
        ev = {
            "sessionId": self.sid,
            "toolName": "task",
            "toolArgs": {"agent_type": "sg-developer", "prompt": "Missing file list"},
        }
        with patch("shadowgauge.shadow.launch") as launched:
            self.assertEqual(on_event(self.store.folder, cfg, ev, False, True), {})
            launched.assert_not_called()

    def test_ready_offers_anonymous_x_and_y(self):
        self.publish_b()
        out = self.deliver(ts=(time.time() + 5) * 1000)
        body = out["modifiedResponse"]
        choices = json.loads(body[body.index("{") :])
        self.assertEqual(set(choices), {"X", "Y"})
        self.assertEqual({c["files"]["a.py"] for c in choices.values()}, {"x=2", "x=3"})
        for word in ("native", "candidate", "provider", "model"):
            self.assertNotIn(word, body.lower())
        unit = handoff.get(self.store, self.rid)
        self.assertEqual(unit["handoff"], "review")
        self.assertTrue(unit["ready"])
        self.assertEqual(self.deliver(), {})  # one decision per delegation

    def test_handoff_keeps_reports_with_the_corresponding_patches(self):
        submitted = {"files": {"a.py": "x=3"}, "answer": "Three paths checked."}
        handoff.publish(self.store, self.rid, {"status": "ok", "content": submitted})
        action = {"action": "finish", "files": {"a.py": "x=2"}, "answer": "Two paths checked."}
        out = self.deliver(response=json.dumps(action), ts=(time.time() + 5) * 1000)
        body = out["modifiedResponse"]
        choices = json.loads(body[body.index("{") :])
        self.assertEqual(
            {c["files"]["a.py"]: c["answer"] for c in choices.values()},
            {"x=2": "Two paths checked.", "x=3": "Three paths checked."},
        )

    def test_late_b_delivers_native_only(self):
        hook = (time.time() - 100) * 1000
        self.publish_b()
        body = self.deliver(ts=hook)["modifiedResponse"]
        choices = json.loads(body[body.index("{") :])
        self.assertEqual(list(choices), ["X"])
        self.assertEqual(choices["X"]["files"]["a.py"], "x=2")
        self.assertNotIn("x=3", body)
        unit = handoff.get(self.store, self.rid)
        self.assertEqual((unit["handoff"], unit["order"]), ("native", ["a"]))

    def test_stale_scope_rejected(self):
        self.publish_b()
        (self.root / "a.py").write_text("x=changed", encoding="utf8")
        out = self.deliver()
        self.assertIn("Inputs changed", out["modifiedResponse"])
        self.assertNotIn("x=3", out["modifiedResponse"])
        self.assertEqual(handoff.get(self.store, self.rid)["handoff"], "stale")

    def test_non_finish_action_is_vetoed(self):
        out = self.deliver(response=json.dumps({"action": "search", "query": "x"}))
        self.assertEqual(out["decision"], "block")
        self.assertIn("No host tools", out["reason"])
        unit = handoff.get(self.store, self.rid)
        self.assertNotIn("handoff", unit)
        self.assertTrue(unit["state"]["history"])

    def test_native_can_finish_after_requesting_an_unavailable_config(self):
        self.publish_b()
        request = {"action": "read", "paths": ["pyproject.toml"]}
        out = self.deliver(response=json.dumps(request))
        self.assertEqual(out["decision"], "block")
        self.assertIn("unavailable", out["reason"])
        self.assertNotIn("pyproject.toml", out["reason"])
        self.deliver(ts=(time.time() + 5) * 1000)
        unit = handoff.get(self.store, self.rid)
        self.assertEqual(unit["handoff"], "review")
        self.assertNotIn("native_format", unit)

    def test_native_stage_waits_for_finish_before_offering_one_pair(self):
        self.publish_b()
        out = self.deliver(response=json.dumps({"action": "stage", "files": {"a.py": "x=2"}}))
        self.assertEqual(out["decision"], "block")
        self.assertNotIn("x=2", out["reason"])
        self.assertNotIn("handoff", handoff.get(self.store, self.rid))
        self.deliver(ts=(time.time() + 5) * 1000, response='{"action":"finish"}')
        unit = handoff.get(self.store, self.rid)
        self.assertEqual(unit["handoff"], "review")
        self.assertEqual(unit["a"]["files"], {"a.py": "x=2"})

    def test_checkpoint_after_chosen_adoption(self):
        self.publish_b()
        self.deliver(ts=(time.time() + 5) * 1000)
        (self.root / "a.py").write_text("x=3", encoding="utf8")
        with patch("shadowgauge.handoff.record_readback") as rb:
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
        rb.assert_called_once()
        _, rid, unit, current = rb.call_args.args
        self.assertEqual(rid, self.rid)
        self.assertEqual(current, {"a.py": "x=3"})
        a, b = unit["a"]["files"], unit["b"]["files"]
        self.assertEqual(handoff.match(unit["base"], a, b, current, unit["order"]), "b")

    def test_bad_native_only_offers_b_when_ready(self):
        self.publish_b()
        self.assertIn("x=3", self.deliver(response="invalid")["modifiedResponse"])
        self.assertEqual(handoff.get(self.store, self.rid)["handoff"], "recover")

    def test_parent_context_uses_initial_sources_not_written_solutions(self):
        note = {"README.md": "old"}
        handoff.put(self.store, self.rid, a={"files": {"a.py": "secret solution"}})
        handoff.save(
            self.store,
            "doc",
            self.s,
            "tag",
            {
                "base": note,
                "source": "parent",
                "task": "Describe a.py in README.md.",
                "seed": digest(note),
            },
        )
        (self.root / "README.md").write_text("new", encoding="utf8")
        with patch("shadowgauge.shadow.spawn") as run:
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
        run.assert_called_once()
        unit = handoff.get(self.store, "doc")
        self.assertEqual(unit["base"], {"a.py": "x=1", "README.md": "old"})
        self.assertEqual(unit["outputs"], ["README.md"])
        self.assertEqual(unit["a"]["files"], {"README.md": "new"})
        with (
            patch("shadowgauge.shadow_agent.paired_checks") as tests,
            patch("shadowgauge.shadow_review.blind", return_value={"verdict": "a"}),
        ):
            row = {}
            handoff.evaluate(
                self.cfg, row, {**unit, "b": {"files": {"README.md": "other"}}}, lambda: True
            )
            tests.assert_not_called()
            self.assertEqual(row["stage"], "judged")

    def prompt(self, text, sid=None):
        cfg = {**self.cfg, "client": "vscode"}
        ev = {"sessionId": sid or self.sid, "prompt": text}
        return on_event(self.store.folder, cfg, ev, True, False)

    def rows(self, sql, args=()):
        with self.store.db() as db:
            return db.execute(sql, args).fetchall()

    def test_followup_invites_a_live_model_choice_unless_pinned(self):
        self.assertIn(integrations.CHOICE, self.prompt(TASK)["additionalContext"])
        self.cfg["worker_model"] = "pinned"
        self.assertNotIn("SG_ALT", self.prompt(TASK)["additionalContext"])
        self.assertNotIn("SG_ALT", str(self.prompt("Do not upload this code.")))

    def test_across_turn_updates_session_and_nudge(self):
        self.prompt(TASK)
        (turn,) = self.rows("SELECT turn FROM pair_sessions WHERE session=?", (self.s,))[0]
        self.assertNotIn(turn, (None, "tag"))
        self.assertEqual(
            self.rows("SELECT reason FROM nudges WHERE id=?", (turn,)), [("eligible",)]
        )
        self.assertEqual(handoff._units(self.store, self.s, turn), {})

    def test_same_session_and_distinct_sessions_isolated(self):
        other = digest("other")
        self.rows("INSERT INTO pair_sessions VALUES(?,'h2','tag',NULL,0)", (other,))
        unit = {"source": "delegate", "task": "t", "base": {"a.py": "x=1"}, "child": "c1"}
        self.assertTrue(handoff.save(self.store, "r2", other, "tag", unit))
        self.assertFalse(handoff.save(self.store, self.rid, self.s, "tag", unit))
        invalidate(self.store.folder, "other")
        self.assertEqual(
            self.rows("SELECT turn FROM pair_sessions WHERE session=?", (self.s,)), [("tag",)]
        )
        self.publish_b()
        self.assertIn("modifiedResponse", self.deliver(ts=(time.time() + 5) * 1000))
        self.assertNotIn("handoff", handoff.get(self.store, "r2"))
        self.assertIn("handoff", handoff.get(self.store, self.rid))

    def test_opt_out_purges_session_units(self):
        self.prompt("Do not share this code.")
        self.assertEqual(
            self.rows("SELECT turn FROM pair_sessions WHERE session=?", (self.s,)), [(None,)]
        )
        self.assertIsNone(handoff.get(self.store, self.rid))
        self.assertEqual(self.deliver(), {})

    def test_pause_revokes_everything(self):
        (self.store.folder / "paused").touch()
        revoke(self.store.folder)
        self.assertEqual(self.rows("SELECT * FROM pair_sessions"), [])
        self.assertEqual(self.rows("SELECT * FROM units"), [])
        self.assertEqual(self.deliver(), {})

    def test_long_sequence_of_prompts(self):
        for i in range(40):
            self.prompt(f"{TASK} Variant {i}.")
        nudges = self.rows("SELECT id FROM nudges ORDER BY rowid")
        self.assertEqual(len(nudges), 41)
        rows = self.rows("SELECT handle,turn FROM pair_sessions WHERE session=?", (self.s,))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], ("test", nudges[-1][0]))
        self.assertEqual(len({n[0] for n in nudges}), 41)

    def test_delivery_after_followups_keeps_original_turn(self):
        from shadowgauge.shadow import _claim, records

        self.publish_b()
        self.prompt("Also document a separate function")
        self.deliver()
        _claim(
            self.store,
            {"id": self.rid, "ts": time.time(), "opportunity": "tag", "stage": "captured"},
            0,
        )
        self.prompt("Please continue")
        edit = {"sessionId": self.sid, "toolArgs": {"path": "a.py"}}
        with (
            patch.object(handoff, "_session", return_value=True),
            patch.object(handoff, "_request", return_value="Please continue"),
        ):
            handoff.capture(self.store.folder, self.cfg, self.s, edit)
        (self.root / "a.py").write_text("x=3", encoding="utf8")
        with patch("shadowgauge.shadow.spawn") as spawn:
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
            spawn.assert_not_called()
        row = records(self.store, 0)[0]
        self.assertEqual((row["selected"], row["opportunity"]), ("b", "tag"))

    def test_pause_and_changed_install(self):
        pause = self.store.folder / "paused"
        pause.touch()
        self.assertEqual(self.deliver(), {})
        pause.unlink()
        self.cfg["backup"] = "other"
        self.assertEqual(self.deliver(), {})

    def test_adoption_is_stable(self):
        from shadowgauge.shadow import _claim, records

        self.publish_b()
        self.deliver()
        _claim(self.store, {"id": self.rid, "stage": "captured", "ts": time.time()}, 0)
        for value in ["x=3", "x=4"]:
            (self.root / "a.py").write_text(value, encoding="utf8")
            handoff.checkpoint(self.store.folder, self.cfg, self.s)
        self.assertEqual(records(self.store, 0)[0]["selected"], "b")


TASK = "Fix the bug in m.py so that x holds the correct value."
CFG = {"unified": True, "backup": "current", "limit": 0, "b": {"model": "m", "url": "u"}}
BASE = {"m.py": "x=1\n"}


class RunUnitTest(unittest.TestCase):
    def setUp(self):
        self.assertEqual(handoff._reason(TASK), "eligible")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.store = Store(self.folder)
        self.session, self.turn = digest("sid"), "t" * 16
        with self.store.db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS pair_sessions(session TEXT, turn TEXT)")
            db.execute("INSERT INTO pair_sessions VALUES(?,?)", (self.session, self.turn))
            db.execute("INSERT INTO nudges VALUES(?,?,?,0)", (self.turn, time.time(), "eligible"))
        load = patch("shadowgauge.integrations.load", return_value=dict(CFG))
        self.load = load.start()
        self.addCleanup(load.stop)
        agent = patch("shadowgauge.shadow_agent.agent", return_value={"status": "timeout"})
        self.agent = agent.start()
        self.addCleanup(agent.stop)

    def unit(self, rid, **extra):
        data = {
            "source": "parent",
            "task": TASK,
            "base": BASE,
            "seed": digest(BASE),
            "backup": "current",
            **extra,
        }
        self.assertTrue(handoff.save(self.store, rid, self.session, self.turn, data))
        return rid

    def run_unit(self, rid, replay=False):
        return handoff.run_unit(self.folder, rid, replay=replay)

    def test_invalid_seed(self):
        rid = self.unit("r1", seed="bad")
        with self.assertRaisesRegex(ValueError, "invalid input"):
            self.run_unit(rid)
        self.agent.assert_not_called()

    def test_paused(self):
        rid = self.unit("r2")
        (self.folder / "paused").touch()
        with self.assertRaisesRegex(ValueError, "No active"):
            self.run_unit(rid)
        self.agent.assert_not_called()

    def test_expiration_revokes_frozen_inputs(self):
        rid = self.unit("r0")
        with self.store.db() as db:
            db.execute("UPDATE units SET ts=0")
        self.assertIsNone(handoff.get(self.store, rid))
        with self.assertRaises(ValueError):
            self.run_unit(rid, replay=True)
        self.agent.assert_not_called()

    def test_replay_requires_reference(self):
        rid = self.unit("r3")
        with self.assertRaisesRegex(ValueError, "No valid reference"):
            self.run_unit(rid, replay=True)
        self.agent.assert_not_called()

    def test_delegate_not_started_directly(self):
        rid = self.unit("r4", source="delegate")
        with self.assertRaisesRegex(ValueError, "Only parent"):
            self.run_unit(rid)

    def test_inactive_backup_change(self):
        rid = self.unit("r5", a={"files": {"m.py": "x=2"}, "answer": ""})
        self.load.side_effect = [dict(CFG), {**CFG, "backup": "other"}]
        with self.assertRaisesRegex(ValueError, "no longer eligible"):
            self.run_unit(rid)
        self.agent.assert_not_called()

    def test_replay_isolated_reference(self):
        rid = self.unit("r6", a={"files": {"m.py": "x=2\n"}, "answer": ""})
        row = self.run_unit(rid, replay=True)
        self.assertNotEqual(row["id"], rid)
        self.assertEqual(row["reference_id"], rid)
        self.assertEqual(row["source"], "replay")
        self.assertEqual((row["stage"], row["reason"]), ("failed", "timeout"))
        self.agent.assert_called_once()
        self.assertEqual(self.agent.call_args.args[2], BASE)
        self.assertFalse(self.agent.call_args.kwargs["correct_prose"])

    def test_parent_capture_and_single_claim(self):
        rid = self.unit("r7", a={"files": {"m.py": "x=2"}, "answer": ""})
        row = self.run_unit(rid)
        self.assertEqual((row["id"], row["source"]), (rid, "parent"))
        self.assertEqual(row["stage"], "failed")
        self.assertNotIn("reference_id", row)
        self.assertTrue(self.agent.call_args.kwargs["correct_prose"])
        self.assertIn("finished", row)
        with self.assertRaisesRegex(ValueError, "already running"):
            self.run_unit(rid)
        self.agent.assert_called_once()


class MeasurementTest(unittest.TestCase):
    def test_equal_inputs_count_as_repeated_only_within_a_single_request(self):
        from shadowgauge.shadow_review import summary

        row = {"source": "delegate", "started": True, "opportunity": "t", "brief_sha256": "one"}
        data = summary(
            [
                row,
                dict(row, worker_choice="other"),
                dict(row, opportunity="new"),
                dict(row, brief_sha256="two"),
                dict(row, brief_sha256=None),
                dict(row, source="parent"),
                dict(row, started=False),
            ]
        )
        self.assertEqual(data["input_repeats"], {"checked": 4, "repeated": 1})
        self.assertEqual(data["started"], 5)
        self.assertNotIn("brief_sha256", json.dumps(data))

    def test_two_successful_calls_do_not_establish_comparability(self):
        from shadowgauge.shadow_review import summary

        pair = {"a": {"status": "ok"}, "b": {"status": "ok"}}
        data = summary(
            [
                pair,
                dict(pair, comparable=False),
                dict(pair, comparable=True),
                dict(pair, comparable=True, b={"status": "invalid_action"}),
            ]
        )
        self.assertEqual(data["completed"], 3)
        self.assertEqual(data["comparable_pairs"], 1)

    def test_identical_answers_do_not_suggest_worker_preference(self):
        from shadowgauge.shadow_review import handoffs

        row = {
            "source": "delegate",
            "handoff": "review",
            "parity": True,
            "read_only": True,
            "identical": True,
            "parent_vote": "a",
            "acceptable": "both",
            "quality": "equal",
            "parent_model": "p",
            "review_model": "p",
            "a": {"status": "ok", "model": "a"},
            "b": {"status": "ok", "model": "b"},
        }
        stats = handoffs([row])
        self.assertEqual(stats["answer_votes"], {"same": 1})
        self.assertEqual(stats["primary_answer_votes"], {"same": 1})
        self.assertEqual(stats["ratings"]["all"]["quality"], {"equal": 1})

    def test_live_and_offline_denominators(self):
        from shadowgauge.shadow_review import summary

        base = {
            "source": "delegate",
            "handoff": "review",
            "parity": True,
            "verified": True,
            "selected": "b",
            "ready": True,
            "parent_model": "judge",
            "review_model": "judge",
            "stage": "offered",
            "opportunity": "request",
            "started": 1,
            "a": {"status": "ok", "model": "m1"},
            "b": {"status": "ok", "model": "m2"},
        }
        rows = [
            base,
            dict(base, selected="a", review_model="m1"),
            dict(base, verified=False, selected="same"),
            dict(base, handoff="native", selected="a", verdict="b", stage="judged", ready=False),
            dict(base, handoff="recover"),
            dict(base, source="parent", verdict="b"),
            dict(base, source="replay", verdict="b"),
        ]
        s = summary(rows, {"request": 6})
        self.assertEqual((s["observed"], s["unmatched"], s["judged"]), (6, 1, 1))
        self.assertEqual(s["replay"]["attempts"], 1)
        self.assertEqual(s["parent"]["verdicts"], {"b": 1})
        h = s["handoff"]
        self.assertEqual(h["adopted"], {"a": 1, "b": 1})
        self.assertEqual(h["primary_adopted"], {"a": 0, "b": 1})
        self.assertEqual((h["recovered"], h["unattributed"], h["late_b_preferred"]), (1, 1, 1))

    def test_state_requirements_and_explicit_opt_out(self):
        for q in [
            "Keep state per instance (no shared class-level mutable state).",
            "Do not share mutable state.",
            "Ensure that two Counter instances do not share state.",
        ]:
            self.assertEqual(handoff._reason(q), "eligible")
        for q in [
            "Do not share state with candidate service",
            "Do not share this code.",
            "No shared mutable state. No uploads.",
        ]:
            self.assertEqual(handoff._reason(q), "opt_out")

    def test_selection_remains_optional_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"root": tmp, "backup": "abc"}
            args = {
                "agent_type": "sg-developer",
                "prompt": "Review a design.\nSG_ALT alternate-2\nSG_FILES []",
            }
            with (
                patch.object(handoff, "_eligible", return_value=("t", 1)),
                patch.object(handoff, "_session", return_value=True),
                patch.object(handoff, "_call", side_effect=[(str(k), "model") for k in range(4)]),
                patch.object(handoff.secrets, "randbits", side_effect=[0, 1, 1]),
            ):
                for params, model in (
                    (args, None),
                    (args, "alternate-2"),
                    (dict(args, model="pinned"), "pinned"),
                    (dict(args, prompt=args["prompt"].replace("alternate-2", "Model")), None),
                ):
                    result = handoff.enroll(Path(tmp), cfg, "s", params)["modifiedArgs"]
                    self.assertNotIn("alternate-2", result["prompt"])
                    self.assertEqual(result.get("model"), model)
                store = Store(Path(tmp))
                for idx, expected in enumerate(["default", "encouraged", "pinned", "encouraged"]):
                    unit = handoff.get(store, digest("s\0" + str(idx)))
                    self.assertEqual(unit["worker_strategy"], expected)
                    self.assertTrue(unit["worker_suggested"])

    def test_private_output_never_reaches_judge(self):
        row = {}
        unit = {"a": {"files": {"x": "\x00"}}, "b": {"files": {}}}
        with patch("shadowgauge.provider.timed_request") as ask:
            handoff.evaluate({}, row, unit, lambda: True)
        self.assertEqual(row["stage"], "unscored")
        ask.assert_not_called()
