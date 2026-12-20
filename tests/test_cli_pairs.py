"""Independent CLI worker processes and the delivery cutoff."""

import json
import os
import secrets
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from shadowgauge import (
    cli_pairs,
    continuous,
    followup,
    handoff,
    hosts,
    parallel,
    reliability,
    shadow,
    shadow_review,
)
from shadowgauge.core import Engine, digest

KEY_ENV = "SG_TEST_CANDIDATE_KEY"
BASE = "def f():\n    return 1\n"
CANDIDATE = {"status": "ok", "content": "def f():\n    return 2\n", "ms": 7}
NATIVE = "def f():\n    return 3\n"
JUDGE = {"status": "ok", "content": "tie", "ms": 3, "model": "judge-m"}


def _service():
    return {
        "url": "https://example.invalid/v1/chat/completions",
        "model": "cand-m",
        "timeout": 5,
        "key_env": KEY_ENV,
        "max_tokens": 256,
    }


class CliPairsTest(unittest.TestCase):
    def setUp(self):
        # Restoring the process environment drops empty Git config values on Windows.
        self.enterContext(mock.patch.object(os, "environ", {**os.environ, KEY_ENV: "fixture"}))
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.root = tmp / "repo"
        self.root.mkdir()
        self.folder = tmp / "state"
        (self.root / "app.py").write_text(BASE)
        self.cfg = {
            "root": str(self.root),
            "allow": ["*.py"],
            "paired": True,
            "unified": True,
            "client": "claude",
            "worker_model": "native-m",
            "backup": "bk-1",
            "limit": 0,
            "b": _service(),
        }
        self.calls = []
        self.spawn = mock.Mock(return_value=True)
        self.timed = mock.Mock(side_effect=self._timed)
        load = mock.Mock(side_effect=lambda folder: self.cfg)
        targets = [
            mock.patch.object(shadow, "spawn", self.spawn),
            mock.patch.object(cli_pairs, "load", load),
            mock.patch.object(continuous, "load", load),
            mock.patch("shadowgauge.integrations.load", load),
            mock.patch.object(cli_pairs, "timed_request", self.timed),
            mock.patch("shadowgauge.provider.timed_request", self.timed),
        ]
        for p in targets:
            p.start()
            self.addCleanup(p.stop)
        self.engine = Engine(self.cfg, self.folder)
        self.worker = Engine(self.cfg, self.folder)
        self.handle, self.turn = secrets.token_hex(8), secrets.token_hex(8)
        with self.engine.store.db() as db:
            continuous._init(db)
            db.execute(
                "INSERT INTO pair_sessions VALUES(?,?,?,NULL,0)",
                (digest("sid-1"), self.handle, self.turn),
            )
            db.execute("INSERT INTO nudges VALUES(?,?,'eligible',0)", (self.turn, time.time()))

    def tearDown(self):
        self.tmp.cleanup()

    def _timed(self, service, brief):
        self.calls.append((service, json.loads(json.dumps(brief))))
        return dict(CANDIDATE if len(self.calls) == 1 else JUDGE)

    def test_each_cli_request_has_a_client_specific_delegation_workflow(self):
        for client, tool in (("claude", "mcp__shadowgauge__sg_prepare"), ("codex", "spawn_agent")):
            self.cfg["client"] = client
            event = {
                "sessionId": "sid-1",
                "prompt": "Fix the report and extend the independent reader",
            }
            for _ in range(2):
                msg = continuous.on_event(self.folder, self.cfg, event, True, False)[
                    "additionalContext"
                ]
                self.assertIn(tool, msg)
                self.assertIn("opportunity=" + self.handle, msg)
                self.assertIn("in parallel", msg)
                self.assertIn("confirm the first ready pair before reviewing the next", msg)
                self.assertNotIn(event["prompt"], msg)
                read = {"sessionId": "sid-1", "toolName": "read_file"}
                reminder = continuous.on_event(self.folder, self.cfg, read, False, True)
                self.assertIn("kind=edit", reminder["additionalContext"])
                self.assertIn(tool, reminder["additionalContext"])
                self.assertEqual(continuous.on_event(self.folder, self.cfg, read, False, True), {})
            event["prompt"] = "Keep this work local-only."
            self.assertEqual(continuous.on_event(self.folder, self.cfg, event, True, False), {})

    def test_refused_snapshots_are_events_without_dispatch_or_api_failure(self):
        (self.root / "app.py").write_text(f"token = {secrets.token_hex(8)!r}")
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "sensitive"):
                self._begin()
        by_turn = {}
        counts = followup.skip_counts(self.engine.store, 0, by_turn=by_turn)
        self.assertEqual(counts, {"prepare_sensitive_source": 2})
        self.assertEqual(by_turn, {self.turn: {"prepare_sensitive_source"}})
        self.assertFalse(self.calls)
        self.spawn.assert_not_called()
        self.assertFalse(self.engine.store.metrics()[0])
        (self.root / "app.py").write_text(BASE)
        self.assertTrue(self._begin()[0])

    def _begin(self):
        ticket = self.engine.prepare("app.py", "Return 2 from f.", "fix", self.handle)["ticket"]
        reply = self.worker.worker(ticket)
        return reply["pair"], reply["brief"]

    def _row(self, rid):
        with self.engine.store.edit(rid) as r:
            return json.loads(json.dumps(r))

    def _submit(self, rid):
        return self.worker.worker(rid, content=NATIVE, context="shared_only")

    def _label(self, rid, arm):
        with self.engine.store.edit(rid) as r:
            return next(k for k, v in r["payload"]["map"].items() if v == arm)

    def _spawned(self, rid, *extra):
        return [c for c in self.spawn.call_args_list if c.args[2:] == ("pair-run", rid, *extra)]

    LONG = BASE + "".join(f"# línea {i} ✓ 🙂 naïve café\n" for i in range(780))

    def _paged_setup(self, client="codex"):
        self.cfg["client"] = client
        (self.root / "app.py").write_text(self.LONG, encoding="utf-8")
        self.long_b = self.LONG.replace("return 1", "return 2")
        self.timed.side_effect = lambda *a: dict(CANDIDATE, content=self.long_b)
        return self.engine.prepare("app.py", "Return 2 from f.", "fix", self.handle)["ticket"]

    def _tool(self, name, **arguments):
        from shadowgauge.protocol import handle

        return handle(
            self.worker,
            {"method": "tools/call", "params": {"name": name, "arguments": arguments}},
        )

    def _text(self, reply):
        self.assertFalse(reply.get("isError"), reply)
        [block] = reply["content"]
        return block["text"]

    def _collect(self, first, name, key, rid=None):
        import re

        header, body = first.split("\n", 1)
        found = re.search(r"\b([0-9a-f]{24})\b.*\bpart 1/(\d+)\b", header)
        self.assertIsNotNone(found, header)
        rid = rid or found.group(1)
        self.assertEqual(found.group(1), rid)
        total = int(found.group(2))
        self.assertGreater(total, 1)
        self.assertIn(f'Fetch {name} with the same {key} and part="2"', header)
        self.assertNotIn("sg_choose", header)
        bodies = [body]
        for i in range(2, total + 1):
            head, chunk = self._text(self._tool(name, **{key: rid, "part": str(i)})).split("\n", 1)
            self.assertIn(rid, head)
            self.assertIn(f"part {i}/{total}", head)
            self.assertLess(
                len((head + chunk).encode()), 25000 if self.cfg["client"] == "claude" else 10000
            )
            bodies.append(chunk)
        return rid, total, json.loads("".join(bodies))

    def test_claude_pages_large_briefs_and_reviews_without_relaunch(self):
        self.LONG = (self.LONG * 4).replace("\n", " ")
        ticket = self._paged_setup("claude")
        rid, parts, doc = self._collect(
            self._text(self._tool("sg_worker", ref=ticket)), "sg_worker", "ref"
        )
        self.assertEqual(doc["brief"]["content"], self.LONG)
        cli_pairs.run(self.folder, rid)
        native = self.LONG.replace("return 1", "return 3")
        self._text(self._tool("sg_worker", ref=rid, context="shared_only", content=native))
        _, total, review = self._collect(
            self._text(self._tool("sg_review", pair=rid)), "sg_review", "pair", rid
        )
        self.assertEqual(
            {c["content"] for c in review["candidates"].values()}, {native, self.long_b}
        )
        self.assertEqual(
            self._row(rid)["pages"], {"worker": [parts, parts], "review": [total, total]}
        )
        self.assertEqual(len(self._spawned(rid)), 1)
        self.timed.assert_called_once()

    def test_codex_worker_brief_pages_reconstruct_long_utf8_source(self):
        ticket = self._paged_setup()
        first = self._text(self._tool("sg_worker", ref=ticket))
        rid, total, doc = self._collect(first, "sg_worker", "ref")
        self.assertEqual(doc["pair"], rid)
        self.assertEqual(doc["brief"]["content"], self.LONG)
        self.assertEqual(doc["brief"]["path"], "app.py")
        # Re-reading pages is repeatable and counts each index once.
        _, again, doc2 = self._collect(first, "sg_worker", "ref", rid)
        self.assertEqual((again, doc2), (total, doc))
        self.assertEqual(self._row(rid)["pages"]["worker"], [total, total])
        self.assertEqual(len(self._spawned(rid)), 1)
        self.timed.assert_not_called()
        self.assertEqual(self._row(rid)["stage"], "running")
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), self.LONG)

    def test_review_avoids_paging_derived_diffs_without_losing_content(self):
        from shadowgauge.protocol import _cli_text

        task = "Keep the file boundary. " * 20
        content = "π" * 700
        body = {
            "shared_task": task,
            "candidates": {
                "X": {"files": [{"path": "a.py", "content": content, "diff": "-" * 4000}]},
                "Y": {"content": content + "!", "diff": "+" * 4000},
            },
        }
        self.assertGreater(len(json.dumps(body, ensure_ascii=False).encode()), 9000)
        decoded = json.loads(_cli_text(None, "review", body, None, 9000))
        self.assertEqual(decoded["shared_task"], task)
        self.assertEqual(
            decoded["candidates"]["X"]["files"], [{"path": "a.py", "content": content}]
        )
        self.assertEqual(decoded["candidates"]["Y"], {"content": content + "!"})

    def test_compact_review_and_choice_replay_the_exact_proposal(self):
        from shadowgauge.provider import edited_files

        ticket = self._paged_setup()
        rid, _, _ = self._collect(
            self._text(self._tool("sg_worker", ref=ticket)), "sg_worker", "ref"
        )
        cli_pairs.run(self.folder, rid)
        self._submit_long(rid)
        doc = json.loads(self._text(self._tool("sg_review", pair=rid)))
        self.assertEqual(
            {edited_files(self.LONG, c["edits"], "app.py") for c in doc["candidates"].values()},
            {self.LONG.replace("return 1", "return 3"), self.long_b},
        )
        choice = self._label(rid, "b")
        result = json.loads(
            self._text(
                self._tool(
                    "sg_choose", pair=rid, decision=choice, reason="candidate", alignment="matched"
                )
            )
        )
        self.assertEqual(result["edits"], doc["candidates"][choice]["edits"])
        self.assertNotIn("compact", self._row(rid)["payload"])
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), self.LONG)
        (self.root / "app.py").write_text(
            edited_files(self.LONG, result["edits"], "app.py"), encoding="utf-8"
        )
        self.assertTrue(self.engine.confirm(rid)["verified"])

    def _submit_long(self, rid):
        edit = {"path": "app.py", "old": "return 1", "new": "return 3"}
        self._text(self._tool("sg_worker", ref=rid, context="shared_only", edits=[edit]))

    def test_compact_multi_file_delivery_round_trips_or_falls_back(self):
        from shadowgauge.core import _delivery
        from shadowgauge.provider import edited_files

        run = {"cli_pair": True}
        base = {"x": self.LONG, "y": None, "ref": "unchanged"}
        changed = dict(base, x=self.LONG.replace("return 1", "return 3").rstrip(), y="new")
        doc = _delivery(run, {"base": base}, changed, "a")
        self.assertEqual(edited_files(base, doc["edits"]), changed)
        self.assertNotIn("ref", {e["path"] for e in doc["edits"]})
        repeated = ("same\n" * 9 + "block\n") * 400
        target = repeated.replace("block", "changed", 1)
        data = _delivery(run, {"base": repeated, "file": "x"}, target, "a")
        self.assertEqual(data, {"content": target})

    def test_codex_review_pages_reconstruct_both_long_proposals(self):
        self.LONG = self.LONG.replace("\n", " ")
        ticket = self._paged_setup()
        rid, _, _ = self._collect(
            self._text(self._tool("sg_worker", ref=ticket)), "sg_worker", "ref"
        )
        cli_pairs.run(self.folder, rid)
        edit = {"path": "app.py", "old": "return 1", "new": "return 3"}
        self._text(self._tool("sg_worker", ref=rid, context="shared_only", edits=[edit]))
        first = self._text(self._tool("sg_review", pair=rid))
        _, total, doc = self._collect(first, "sg_review", "pair", rid)
        self.assertEqual(doc["pair"], rid)
        self.assertEqual(
            {c["content"] for c in doc["candidates"].values()},
            {self.LONG.replace("return 1", "return 3"), self.long_b},
        )
        self.assertEqual(self._row(rid)["stage"], "reviewed")
        self.assertEqual(len(self._spawned(rid)), 1)
        self.assertEqual(len(self._spawned(rid, "--review")), 1)
        self.timed.assert_called_once()
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), self.LONG)
        for bad in ("0", str(total + 1), "x", "1.5"):
            self.assertTrue(self._tool("sg_review", pair=rid, part=bad)["isError"])
        choice = self._label(rid, "b")
        delivery = json.loads(
            self._text(
                self._tool(
                    "sg_choose", pair=rid, decision=choice, reason="candidate", alignment="matched"
                )
            )
        )
        self.assertEqual(delivery["decision"], choice)
        self.assertNotIn("content", delivery)
        import csv

        from shadowgauge.report import shadow_section

        observation = cli_pairs.observation(self._row(rid))
        summary = shadow_review.summary([observation])
        page = shadow_section(summary, [observation], self.folder)
        self.assertIn("median API lead at first review", page)
        with (self.folder / "shadow.csv").open(encoding="utf-8-sig", newline="") as f:
            exported = next(csv.DictReader(f))
        self.assertEqual(exported["Review parts served"], f"{total}/{total}")
        self.assertEqual(int(exported["B lead at review ms"]), observation["review_lead_ms"])
        self.assertNotIn(None, exported)
        self.assertTrue(self._row(rid)["score_eligible"])
        self.assertEqual(self._row(rid)["pages"]["review"], [total, total])
        self.assertTrue(self._tool("sg_review", pair=rid, part="2")["isError"])

    def test_missing_pages_keep_adoption_separate_from_blind_scoring(self):
        self.LONG = self.LONG.replace("\n", " ")
        for omitted in ("worker", "review", None):
            with self.subTest(omitted=omitted):
                ticket = self._paged_setup()
                first = self._text(self._tool("sg_worker", ref=ticket))
                rid = first.split("ref=")[1][:24]
                if omitted != "worker":
                    self._collect(first, "sg_worker", "ref", rid)
                cli_pairs.run(self.folder, rid)
                edit = {"path": "app.py", "old": "return 1", "new": "return 3"}
                self._text(self._tool("sg_worker", ref=rid, context="shared_only", edits=[edit]))
                self.assertTrue(self._tool("sg_review", pair=rid, part="2")["isError"])
                self.assertEqual(self._row(rid)["stage"], "ready")
                self._text(self._tool("sg_review", pair=rid))
                total = self._row(rid)["pages"]["review"][1]
                for part in [*range(total, 2 if omitted == "review" else 1, -1), total]:
                    self._text(self._tool("sg_review", pair=rid, part=str(part)))
                self.engine.choose(
                    rid,
                    self._label(rid, "b"),
                    "candidate",
                    alignment="matched",
                    quality="equal",
                    acceptable="both",
                )
                (self.root / "app.py").write_text(self.long_b, encoding="utf-8")
                self.engine.confirm(rid)
                row = self._row(rid)
                obs = cli_pairs.observation(row)
                self.assertTrue(obs["verified"])
                self.assertEqual(obs["selected"], "b")
                self.assertEqual(row["score_eligible"], omitted is None)
                self.assertEqual(obs["parity"], omitted is None)
                self.assertEqual(obs["comparable"], omitted is None)
                self.assertEqual(
                    row["exclude_reason"],
                    {"worker": "partial_brief", "review": "partial_review", None: ""}[omitted],
                )
                self.assertEqual(
                    shadow_review.handoffs([obs])["preference"]["quality_known"],
                    int(omitted is None),
                )
                self.assertNotIn("served", row.get("payload", {}))
                self.assertEqual(len(self._spawned(rid)), 1)

    def test_fresh_worker_must_receive_its_own_pages(self):
        ticket = self._paged_setup()
        first = self._text(self._tool("sg_worker", ref=ticket))
        rid, total, _ = self._collect(first, "sg_worker", "ref")
        retry = self.engine.recover(ticket)["ticket"]
        self._text(self._tool("sg_worker", ref=retry))
        self.assertEqual(self._row(rid)["pages"]["worker"], [1, total])
        self.assertEqual(len(self._spawned(rid)), 1)

    def test_codex_paging_rejects_wrong_stage_and_mixed_reads(self):
        ticket = self._paged_setup()
        self.assertTrue(self._tool("sg_worker", ref=ticket, part="2")["isError"])
        rid, _, _ = self._collect(
            self._text(self._tool("sg_worker", ref=ticket)), "sg_worker", "ref"
        )
        self.assertTrue(self._tool("sg_review", pair=rid, part="2")["isError"])
        edit = {"path": "app.py", "old": "return 1", "new": "return 3"}
        for mixed in (
            {"part": "2", "context": "shared_only", "content": NATIVE},
            {"part": "2", "context": "shared_only", "edits": [edit]},
            {"part": "2", "content": NATIVE},
        ):
            self.assertTrue(self._tool("sg_worker", ref=rid, **mixed)["isError"])
        row = self._row(rid)
        self.assertEqual(row["stage"], "running")
        self.assertIsNone(row["payload"].get("attempts"))
        self._text(self._tool("sg_worker", ref=rid, context="shared_only", edits=[edit]))
        self.assertEqual(self._row(rid)["stage"], "ready")
        self.assertTrue(self._tool("sg_worker", ref=rid, part="2")["isError"])
        self.assertEqual(len(self._spawned(rid)), 1)
        self.timed.assert_not_called()
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), self.LONG)

    def test_launch_spawns_detached_run_without_request(self):
        rid, _ = self._begin()
        self.assertEqual(len(self._spawned(rid)), 1)
        self.timed.assert_not_called()
        self.assertTrue(self._row(rid).get("cli_pair"))

    def test_measure_spawn_and_preserve_provider_latency(self):
        rid, _ = self._begin()
        with self.engine.store.edit(rid) as row:
            row["ts"] -= 1
        cli_pairs.run(self.folder, rid)
        arm = self._row(rid)["b"]
        self.assertEqual(arm["request_ms"], 7)
        self.assertGreaterEqual(arm["ms"], 1007)

    def test_store_error_after_request_keeps_usage_without_offering_content(self):
        def locked(*args):
            self.enterContext(
                mock.patch.object(handoff, "get", side_effect=sqlite3.OperationalError("busy"))
            )
            return dict(CANDIDATE, input=42)

        self.timed.side_effect = locked
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        row = self._row(rid)
        self.assertEqual(row["b"]["input"], 42)
        self.assertNotIn("content", row["b"])
        self.assertNotIn("candidate", row["payload"])

    def test_non_unified_report_keeps_each_cli_execution_once(self):
        from shadowgauge import report

        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        self.engine.review(rid)
        self.engine.choose(rid, self._label(rid, "b"), "candidate", alignment="matched")
        page = report.generate(
            self.engine.store, paired_root=self.root, unified=False, client="claude"
        ).read_text(encoding="utf-8")
        self.assertNotIn("Background evaluation", page)
        self.assertFalse((self.engine.store.folder / "shadow.csv").exists())
        row = self._row(rid)
        self.assertEqual(len(reliability.executions([row], [])), 2)
        self.assertEqual(len(reliability.executions([row], [cli_pairs.observation(row)])), 2)

    def test_unclaimed_codex_alternate_retries_default_but_keeps_intent(self):
        self.cfg.update(client="codex")
        self.cfg.pop("worker_model")
        with mock.patch("shadowgauge.core.secrets.randbits", return_value=1):
            ticket = self.engine.prepare("app.py", "Return 2 from f.", "fix", self.handle)["ticket"]
        first = self.engine.dispatch(ticket, ["alt"], "alt")
        self.assertEqual(first["task_args"], {"model": "alt"})
        retry = self.engine.recover(ticket)
        self.assertNotIn("task_args", retry)
        self.assertIn("client default", retry["next"])
        self.assertIn("agent_type=shadowgauge", retry["next"])
        from shadowgauge.integrations import parent_rules

        self.assertNotIn("general-purpose", parent_rules(self.cfg))
        rid = self.worker.worker(retry["ticket"])["pair"]
        row = self._row(rid)
        self.assertEqual(row["worker_choice"], "alt")
        self.assertTrue(row["choice_withdrawn"])
        self.assertEqual(row["worker_strategy"], "encouraged")
        self.assertNotIn("model", row.get("a", {}))
        self.assertEqual(len(self._spawned(rid)), 1)
        self._submit(rid)
        from shadowgauge.metrics import _worker_results

        row = self._row(rid)
        row["a"]["model"] = "host-m"
        stats = _worker_results([row])
        self.assertEqual(stats["parent_choices"], {"alt": 1})
        self.assertEqual(stats["choices_observed"], 0)
        [entry] = reliability.executions([row], [])
        self.assertIsNone(entry["route"])
        self.assertEqual(entry["model"], "host-m")
        self.assertEqual(entry["redispatches"], 1)
        self.assertGreaterEqual(entry["before_recovery_ms"], 0)
        self.assertGreaterEqual(entry["resume_ms"], 0)

    def test_signature_accuracy_of_captured_brief(self):
        rid, brief = self._begin()
        cli_pairs.run(self.folder, rid)
        self.assertEqual(len(self.calls), 1)
        service, sent = self.calls[0]
        self.assertEqual(service, self.cfg["b"])
        self.assertEqual(sent, brief)
        from shadowgauge.provider import EXACT_EDITS

        self.assertEqual(
            sent,
            {
                "path": "app.py",
                "task": "Return 2 from f.",
                "content": BASE,
                "response_contract": EXACT_EDITS,
            },
        )
        self.assertEqual(
            digest(json.dumps(sent, ensure_ascii=False)), self._row(rid)["brief_sha256"]
        )

    def test_signature_mismatch_blocks_request(self):
        rid, _ = self._begin()
        with self.engine.store.edit(rid) as r:
            r["brief_sha256"] = digest("tampered")
        cli_pairs.run(self.folder, rid)
        self.timed.assert_not_called()

    def test_mixed_new_file_edits_both_arms_without_writes(self):
        from shadowgauge.provider import MIXED_EDITS

        files = {"app.py": NATIVE, "new.py": "y = 1\n"}
        self.timed.side_effect = [dict(CANDIDATE, content=files)]
        self.cfg["all_tasks"] = True
        ticket = self.engine.prepare(
            paths=["app.py", "new.py"], task="Add new.py.", kind="fix", opportunity=self.handle
        )["ticket"]
        reply = self.worker.worker(ticket)
        rid = reply["pair"]
        self.assertEqual(reply["brief"]["response_contract"], MIXED_EDITS)
        cli_pairs.run(self.folder, rid)
        self.assertEqual(self.timed.call_args.args[1], reply["brief"])
        old = {"path": "app.py", "old": "return 1", "new": "return 3"}
        create = {"path": "new.py", "old": "", "new": "y = 1\n"}
        for edits in (
            [old],
            [create, create],
            [dict(create, old="y")],
            [dict(create, new="")],
            [dict(old, old=""), create],
            [{"path": "new.py", "new": "y"}],
            [],
        ):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.worker.worker(rid, context="shared_only", edits=edits)
        with self.assertRaises(ValueError):
            self.worker.worker(rid, context="shared_only", edits=[old, create], content=NATIVE)
        self.worker.worker(rid, context="shared_only", edits=[old, create])
        row = self._row(rid)
        self.assertEqual(row["payload"]["attempts"]["a"], files)
        self.assertEqual(row["payload"]["attempts"]["b"], files)  # identical arms
        self.assertEqual(row["a"]["replacements"], 2)
        review = self.engine.review(rid)
        for c in review["candidates"].values():
            self.assertEqual({f["path"]: f["content"] for f in c["files"]}, files)
        self.assertEqual((self.root / "app.py").read_text(), BASE)
        self.assertFalse((self.root / "new.py").exists())
        self.timed.assert_called_once()

    def test_mixed_new_file_accepts_full_files(self):
        self.cfg["all_tasks"] = True
        ticket = self.engine.prepare(
            paths=["app.py", "new.py"], task="Add new.py.", kind="fix", opportunity=self.handle
        )["ticket"]
        rid = self.worker.worker(ticket)["pair"]
        full = [{"path": "app.py", "content": NATIVE}, {"path": "new.py", "content": "z\n"}]
        self.worker.worker(rid, context="shared_only", files=full)
        self.assertEqual(
            self._row(rid)["payload"]["attempts"]["a"], {"app.py": NATIVE, "new.py": "z\n"}
        )
        self.assertFalse((self.root / "new.py").exists())

    def test_edit_submission_is_atomic_and_review_only_shows_complete_files(self):
        from shadowgauge.protocol import handle

        self.cfg["client"] = "codex"
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        edit = {"path": "app.py", "old": "return 1", "new": "return 3"}

        def call(**kwargs):
            return handle(
                self.worker,
                {
                    "method": "tools/call",
                    "params": {
                        "name": "sg_worker",
                        "arguments": {"ref": rid, "context": "shared_only", **kwargs},
                    },
                },
            )

        for data in (
            {"edits": [edit, edit]},
            {"edits": [edit], "content": NATIVE},
            {"edits": [dict(edit, path="other.py")]},
            {"edits": []},
            {"edits": [{"path": "app.py", "old": "return"}]},
        ):
            self.assertTrue(call(**data)["isError"])
        self.assertFalse(call(edits=[edit]).get("isError"))
        self.assertEqual(self._row(rid)["a"]["replacements"], 1)
        rows = reliability.executions([], [cli_pairs.observation(self._row(rid))])
        self.assertEqual({r["pair_id"] for r in rows}, {rid[:12]})
        native = next(r for r in rows if r["actor"] == "native")
        self.assertEqual(native["invalid_submissions"], 5)
        self.assertEqual(native["replacements"], 1)
        self.assertIsNone(native["retries"])
        self.assertEqual((self.root / "app.py").read_text(), BASE)
        review = self.engine.review(rid)
        self.assertNotIn("replacements", json.dumps(review))
        self.assertEqual(
            {x["content"] for x in review["candidates"].values()}, {NATIVE, CANDIDATE["content"]}
        )
        self.timed.assert_called_once()

    def test_edit_submission_keeps_other_paths_from_the_snapshot(self):
        (self.root / "lib.py").write_text(BASE)
        ticket = self.engine.prepare(
            paths=["app.py", "lib.py"],
            task="Change f in app.py.",
            kind="fix",
            opportunity=self.handle,
        )["ticket"]
        rid = self.worker.worker(ticket)["pair"]
        self.worker.worker(
            rid,
            context="shared_only",
            edits=[
                {"path": "app.py", "old": "return 1", "new": "return 2"},
                {"path": "app.py", "old": "return 2", "new": "return 3"},
            ],
        )
        self.assertEqual(
            self._row(rid)["payload"]["attempts"]["a"], {"app.py": NATIVE, "lib.py": BASE}
        )
        self.assertNotIn("started", self._row(rid))

    def test_early_candidate_is_reviewable(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        row = self._row(rid)
        self.assertEqual(row["payload"]["candidate"]["status"], "ok")
        self.assertNotIn("content", row["b"])
        self.assertEqual(self._spawned(rid, "--review"), [])
        self._submit(rid)
        row = self._row(rid)
        self.assertEqual(row["handoff"], "review")
        self.assertEqual(row["stage"], "ready")
        self.assertEqual(row["payload"]["attempts"]["b"], CANDIDATE["content"])
        self.assertEqual(len(self._spawned(rid, "--review")), 1)
        obs = cli_pairs.observation(row)
        self.assertNotIn("ready", obs)
        self.assertNotIn("presented_first", obs)
        self.assertGreaterEqual(obs["lead_ms"], 0)
        self.engine.review(rid)
        self.assertTrue(cli_pairs.observation(self._row(rid))["ready"])

    def test_never_fetched_delivery_is_not_a_decision(self):
        for path in ("review", "native", "recover"):
            row = {
                "kind": "edit",
                "stage": "ready",
                "handoff": path,
                "evaluation": {"handoff": path},
                "presented_first": "a",
            }
            pending = cli_pairs.observation(row)
            self.assertNotIn("handoff", pending)
            self.assertNotIn("ready", pending)
            stats = shadow_review.handoffs([pending])
            self.assertEqual((stats["delegated"], stats["decisions"], stats["reviews"]), (1, 0, 0))
            row["review_ts"] = 1
            shown = shadow_review.handoffs([cli_pairs.observation(row)])
            self.assertEqual((shown["decisions"], shown["ready"]), (1, int(path != "native")))
            self.assertEqual(shown["paths"], {path: 1})

    def test_first_review_timing_excludes_file_checks_and_rolls_back_on_failure(self):
        from shadowgauge import core

        rid, _ = self._begin()
        self._submit(rid)
        with (
            mock.patch.object(core, "snapshot", side_effect=ValueError("unavailable")),
            self.assertRaises(ValueError),
        ):
            self.engine.review(rid)
        self.assertNotIn("review_ts", self._row(rid))
        clock = mock.Mock(return_value=time.time())
        claim = clock.return_value
        original = core.snapshot

        def read(*args):
            clock.return_value += 7
            return original(*args)

        with mock.patch.object(core.time, "time", clock), mock.patch.object(core, "snapshot", read):
            self.engine.review(rid)
            self.engine.review(rid)
        self.assertEqual(self._row(rid)["review_ts"], claim)

    def test_candidate_arriving_before_first_review_uses_original_blind_order(self):
        rid, _ = self._begin()
        self._submit(rid)
        row = self._row(rid)
        self.assertEqual(row["handoff"], "native")
        self.assertEqual(row["presented_first"], "a")
        self.assertIsNone(row["payload"]["attempts"]["b"])
        labels = row["payload"]["map"]
        cli_pairs.run(self.folder, rid)
        row = self._row(rid)
        self.assertEqual(row["handoff"], "review")
        self.assertEqual(row["presented_first"], labels["X"])
        self.assertEqual(row["payload"]["map"], labels)
        self.assertGreater(row["candidate_finished"], row["cutoff"])
        review = self.engine.review(rid)
        self.assertTrue(all(review["candidates"].values()))
        self.assertEqual(self.engine.review(rid), review)
        self.assertEqual(cli_pairs.observation(self._row(rid))["handoff"], "review")
        self.assertEqual(row["b"]["status"], "ok")
        self.assertNotIn("candidate", row["payload"])
        self.assertIn("candidate_finished", row)
        self.assertIn("evaluation", row)
        self.assertEqual(self._spawned(rid, "--review"), [])

    def test_failed_candidate_is_not_delivered(self):
        self.timed.side_effect = lambda *a: {"status": "http_error", "ms": 2}
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self.timed.assert_called_once()
        self.assertEqual(self._row(rid)["b"]["status"], "http_error")
        self.assertIsNone(handoff.get(self.engine.store, rid).get("b"))
        self._submit(rid)
        self.assertEqual(self._spawned(rid, "--review"), [])

    def test_no_credit_for_fallback(self):
        rid, _ = self._begin()
        self._submit(rid)
        offered = self.engine.review(rid)
        cli_pairs.run(self.folder, rid)
        b_label = self._label(rid, "b")
        review = self.engine.review(rid)
        self.assertEqual(review, offered)
        self.assertEqual(self._row(rid)["handoff"], "native")
        self.assertIsNone(review["candidates"][b_label])
        with self.assertRaises(ValueError):
            self.engine.choose(rid, b_label, "late", alignment="matched")
        a_label = self._label(rid, "a")
        self.engine.choose(rid, a_label, "native only", alignment="matched")
        row = self._row(rid)
        self.assertFalse(row["score_eligible"])
        self.assertEqual(row["exclude_reason"], "missing_candidate")
        obs = cli_pairs.observation(row)
        self.assertFalse(obs["ready"])
        self.assertIsNone(obs["parent_vote"])
        self.assertFalse(obs["verified"])

    def test_duplicate_invocation_is_idempotent(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        first = self._row(rid)["started"]
        cli_pairs.run(self.folder, rid)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self._row(rid)["started"], first)
        cli_pairs.delivered(
            self.engine.store, self.cfg, {"id": rid}, "b", {"status": "ok", "content": "other"}
        )
        self._submit(rid)
        with self.assertRaises(ValueError):
            self._submit(rid)
        self.assertEqual(len(self._spawned(rid, "--review")), 1)
        self.assertEqual(self._row(rid)["payload"]["attempts"]["b"], CANDIDATE["content"])

    def _by_path(self, service, brief):
        self.calls.append((service, json.loads(json.dumps(brief))))
        return dict(CANDIDATE, content=self.outputs[brief["path"]])

    def _open(self, path):
        ticket = self.engine.prepare(path, f"Change f in {path}.", "fix", self.handle)["ticket"]
        return ticket, self.worker.worker(ticket)["pair"]

    def _launched(self, name, message):
        field = "prompt" if name == "Agent" else "message"
        event = {
            "session_id": "sid-1",
            "cwd": str(self.root),
            "hook_event_name": "PostToolUse",
            "tool_name": name,
            "tool_input": {field: message},
        }
        hosts.host_event(self.folder, self.cfg, event, False, True)

    def test_claude_replacement_and_sibling_are_two_delegations(self):
        t = self.engine.prepare("app.py", "Return 2 from f.", "fix", self.handle)["ticket"]
        self._launched("Agent", f"Ticket {t}.")
        retry = self.engine.recover(t)["ticket"]
        self._launched("Agent", f"Ticket {retry}.")
        sibling = self.engine.prepare("app.py", "Add a test.", "test", self.handle)["ticket"]
        self._launched("Agent", f"Ticket {sibling}.")
        self.assertEqual(shadow.counts(self.engine.store, 0), {self.turn: 2})
        self._launched("Agent", "An ordinary job.")
        self._launched("Agent", f"Ticket {t}. Ticket {sibling}.")
        self.assertEqual(shadow.counts(self.engine.store, 0), {self.turn: 4})

    def test_codex_replacement_can_report_first_and_late_original_never_spills(self):
        self.cfg["client"] = "codex"
        t, _ = self._open("app.py")
        retry = self.engine.recover(t)["ticket"]
        self._launched("multi_agent_v1spawn_agent", f"Ticket {retry}.")
        self._launched("spawn_agent", f"Ticket {t}.")
        self.assertEqual(shadow.counts(self.engine.store, 0), {self.turn: 1})
        late = self.engine.prepare("app.py", "Another job.", "fix", self.handle)["ticket"]
        following = secrets.token_hex(8)
        with self.engine.store.db() as db:
            db.execute("UPDATE pair_sessions SET turn=?", (following,))
        self._launched("spawn_agent", f"Ticket {t}.")
        self._launched("spawn_agent", f"Ticket {late}.")
        self._launched("spawn_agent", f"Ticket {secrets.token_hex(16)}.")
        self.assertEqual(shadow.counts(self.engine.store, 0), {self.turn: 2, following: 1})

    def test_ticket_on_a_pre_upgrade_ledger_still_counts(self):
        with self.engine.store.db() as db:
            db.execute("DROP TABLE ticket_dispatches")
        self._launched("Agent", f"Ticket {secrets.token_hex(16)}.")
        self.assertEqual(shadow.counts(self.engine.store, 0), {self.turn: 1})

    def _parallel(self):
        (self.root / "lib.py").write_text(BASE)
        self.outputs = {"app.py": CANDIDATE["content"], "lib.py": "def f():\n    return 5\n"}
        self.timed.side_effect = self._by_path
        return self._open("app.py"), self._open("lib.py")

    def test_recover_after_b_offers_only_candidate_without_credit(self):
        (_, r1), (t2, r2) = self._parallel()
        self.assertNotEqual(r1, r2)
        cli_pairs.run(self.folder, r1)
        cli_pairs.run(self.folder, r2)
        self.assertEqual(sorted(c[1]["path"] for c in self.calls), ["app.py", "lib.py"])

        # Ticket 1: ordinary two-sided review, take B.
        self._submit(r1)
        self.assertEqual(self._row(r1)["handoff"], "review")
        b1 = self._label(r1, "b")
        cands = self.engine.review(r1)["candidates"]
        self.assertEqual(cands[b1]["content"], self.outputs["app.py"])
        self.assertEqual(cands[self._label(r1, "a")]["content"], NATIVE)
        self.engine.choose(r1, b1, "B correct", alignment="matched", quality=b1, acceptable="both")

        # Ticket 2: native interrupted, parent recovers. Only B, held as "recover".
        out = self.engine.recover(t2)
        self.assertEqual(out.get("pair"), r2)
        self.assertNotIn("ticket", out)
        with self.assertRaises(ValueError):
            self._submit(r2)
        self.assertEqual(self.engine.recover(t2)["pair"], r2)
        row = self._row(r2)
        self.assertEqual((row["stage"], row["handoff"]), ("ready", "recover"))
        self.assertIsNone(row["payload"]["attempts"]["a"])
        b2 = self._label(r2, "b")
        cands = self.engine.review(r2)["candidates"]
        self.assertIsNone(cands[self._label(r2, "a")])
        self.assertEqual(cands[b2]["content"], self.outputs["lib.py"])
        self.engine.choose(r2, b2, "only available", alignment="matched", quality=b2)
        row = self._row(r2)
        self.assertFalse(row["score_eligible"])
        self.assertEqual(row["a"]["status"], "interrupted")
        self.assertEqual(row["exclude_reason"], "missing_native")
        self.assertEqual((row["quality"], row["acceptable"]), ("unknown", "unknown"))

        # Apply and confirm both files, each against its own pair.
        (self.root / "app.py").write_text(self.outputs["app.py"])
        (self.root / "lib.py").write_text(self.outputs["lib.py"])
        self.assertTrue(self.engine.confirm(r1)["verified"])
        self.assertTrue(self.engine.confirm(r2)["verified"])

        # No cross-attribution, no second request, no preference or win from ticket 2.
        one, two = self._row(r1), self._row(r2)
        self.assertEqual((one["handoff"], two["handoff"]), ("review", "recover"))
        self.assertEqual((one["selected"], two["selected"]), ("b", "b"))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self._spawned(r2)), 1)
        self.assertEqual(self._spawned(r2, "--review"), [])
        rows = [cli_pairs.observation(r) for r in (one, two)]
        self.assertIsNone(rows[1]["parent_vote"])
        h = shadow_review.handoffs(rows)
        self.assertEqual(h["paths"], {"review": 1, "recover": 1})
        self.assertEqual(h["reviews"], 1)
        self.assertEqual(h["recovered"], 1)
        self.assertEqual(h["adopted"], {"a": 0, "b": 1})
        events = reliability.executions([], rows)
        self.assertEqual(sum(e["group"] == "interrupted" for e in events), 1)

    def test_recover_pending_candidate_resumes_without_duplicate_call(self):
        ticket, rid = self._open("app.py")
        out = self.engine.recover(ticket)
        self.assertEqual(self.worker.worker(out["ticket"])["pair"], rid)
        self.assertEqual(len(self._spawned(rid)), 1)
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        self.assertEqual(self._row(rid)["handoff"], "review")
        self.assertEqual(self.engine.recover(out["ticket"])["pair"], rid)
        self.timed.assert_called_once()
        native = next(
            r for r in reliability.executions([self._row(rid)], []) if r["actor"] == "native"
        )
        self.assertEqual(native["redispatches"], 1)
        self.assertGreaterEqual(native["resume_ms"], 0)

    def test_interrupted_replacement_can_collect_late_b_without_another_dispatch(self):
        original, rid = self._open("app.py")
        replacement = self.engine.recover(original)
        self.assertIn("sg_recover", replacement["next"])
        retry = replacement["ticket"]
        self.worker.worker(retry)
        first = self._row(rid)["recovery_ts"]
        cli_pairs.run(self.folder, rid)
        self.assertNotIn("pair", self.engine.recover(original))
        self.assertEqual(self.engine.recover(retry)["pair"], rid)
        self.assertEqual(self.engine.recover(retry)["pair"], rid)
        row = self._row(rid)
        self.assertEqual((row["handoff"], row["a"]["status"]), ("recover", "interrupted"))
        self.assertEqual(row["recovery_ts"], first)
        self.assertEqual(len(self._spawned(rid)), 1)
        self.timed.assert_called_once()
        with self.assertRaises(ValueError):
            self._submit(rid)
        self.assertEqual(shadow_review.handoffs([cli_pairs.observation(row)])["reviews"], 0)

    def test_failed_replacement_does_not_wait_and_late_b_still_has_a_meter(self):
        original, rid = self._open("app.py")
        retry = self.engine.recover(original)["ticket"]
        self.worker.worker(retry)
        result = self.engine.recover(retry)
        self.assertEqual(set(result), {"next"})
        self.assertEqual(self._row(rid)["stage"], "interrupted")
        cli_pairs.run(self.folder, rid)
        row = self._row(rid)
        self.assertEqual((row["a"]["status"], row["b"]["status"]), ("interrupted", "ok"))
        self.assertNotIn("handoff", row)
        self.assertNotIn("payload", row)
        self.timed.assert_called_once()

    def test_resume_excludes_recovery_delay_from_worker_time_only(self):
        ticket, rid = self._open("app.py")
        self.worker.worker(self.engine.recover(ticket)["ticket"])
        with self.engine.store.edit(rid) as row:
            then = row["ts"]
            row["resumed_ts"] = then + 7
        with mock.patch("time.time", return_value=then + 10):
            self._submit(rid)
        row = self._row(rid)
        self.assertEqual(row["a"]["ms"], 3000)
        self.assertGreaterEqual(row["elapsed_ms"], 10000)
        self.assertEqual(row["cutoff"], then + 10)

    def test_unclaimed_resume_is_not_a_second_worker(self):
        ticket, rid = self._open("app.py")
        retry = self.engine.recover(ticket)["ticket"]
        self.assertNotIn("ticket", self.engine.recover(retry))
        self._submit(rid)
        with self.assertRaises(ValueError):
            self.worker.worker(retry)
        [entry] = reliability.executions([self._row(rid)], [])
        self.assertEqual(entry["redispatches"], 0)
        self.assertGreaterEqual(entry["before_recovery_ms"], 0)
        self.assertIsNone(entry["resume_ms"])

    def test_missing_worker_at_expiry_preserves_redispatch_without_fake_usage(self):
        ticket, rid = self._open("app.py")
        self.worker.worker(self.engine.recover(ticket)["ticket"])
        with self.engine.store.db() as db:
            db.execute("UPDATE runs SET ts=0 WHERE id=?", (rid,))
        Engine(self.cfg, self.folder)
        row = self._row(rid)
        self.assertNotIn("payload", row)
        [entry] = reliability.executions([row], [cli_pairs.observation(row)])
        self.assertEqual(entry["group"], "interrupted")
        self.assertEqual(entry["redispatches"], 1)
        self.assertIsNone(entry["ms"])
        self.assertIsNone(entry["calls"])

    def _shared_reference(self, *, b_edits_reference=False):
        (self.root / "lib.py").write_text(BASE)
        files = {"app.py": NATIVE, "lib.py": BASE}
        cand = {"app.py": CANDIDATE["content"], "lib.py": NATIVE if b_edits_reference else BASE}
        self.timed.side_effect = [dict(CANDIDATE, content=cand)]
        t = self.engine.prepare(
            paths=list(files), task="Use lib in app.", kind="fix", opportunity=self.handle
        )["ticket"]
        rid = self.worker.worker(t)["pair"]
        cli_pairs.run(self.folder, rid)
        self.worker.worker(
            rid, files=[{"path": k, "content": v} for k, v in files.items()], context="shared_only"
        )
        return rid

    def test_shared_reference_drift_never_reverts_a_parallel_edit(self):
        rid = self._shared_reference()
        (self.root / "lib.py").write_text("parallel = 1")
        review = self.engine.review(rid)
        self.assertEqual(review, self.engine.review(rid))
        self.assertEqual(review["changed_references"], ["lib.py"])
        for arm in review["candidates"].values():
            self.assertEqual([f["path"] for f in arm["files"]], ["app.py"])
        self.assertEqual(handoff.get(self.engine.store, rid)["base"]["lib.py"], BASE)
        selected = self.engine.choose(rid, self._label(rid, "a"), "best", alignment="matched")
        self.assertEqual(selected["files"], [{"path": "app.py", "content": NATIVE}])
        (self.root / "lib.py").write_text("parallel = 2")
        (self.root / "app.py").write_text(NATIVE)
        self._hook("Stop")
        self.assertEqual(self._row(rid)["stage"], "verified")
        self.assertEqual((self.root / "lib.py").read_text(), "parallel = 2")

    def test_reference_drift_after_review_does_not_break_explicit_confirmation(self):
        rid = self._shared_reference()
        self.assertNotIn("changed_references", self.engine.review(rid))
        (self.root / "lib.py").write_text("parallel = 1")
        self.engine.choose(rid, self._label(rid, "b"), "best", alignment="matched")
        (self.root / "app.py").write_text(CANDIDATE["content"])
        self.assertTrue(self.engine.confirm(rid)["verified"])

    def test_either_proposal_editing_a_shared_path_retains_the_conflict_guard(self):
        rid = self._shared_reference(b_edits_reference=True)
        (self.root / "lib.py").write_text("parallel = 1")
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.engine.review(rid)

    SRC24 = "".join(f"v{i} = {i}\n" for i in range(1, 25))

    @staticmethod
    def _line(text, n, tag):
        lines = text.splitlines(True)
        lines[n - 1] = f"v{n} = {tag!r}\n"
        return "".join(lines)

    def _siblings(self, second=19, confirm=True, multi=False):
        (self.root / "app.py").write_text(self.SRC24)
        if multi:
            for name in ("lib.py", "extra.py"):
                (self.root / name).write_text(BASE)

        def arm(tag, extra):
            app = self._line(self.SRC24, second, tag)
            return {"app.py": app, "extra.py": extra, "lib.py": BASE} if multi else app

        second_arm = {"a": arm("a", NATIVE), "b": arm("b", CANDIDATE["content"])}
        self.timed.side_effect = [
            dict(CANDIDATE, content=self._line(self.SRC24, 3, "b")),
            dict(CANDIDATE, content=second_arm["b"]),
        ]

        def begin(task, native):
            target = {"paths": list(native)} if isinstance(native, dict) else {"path": "app.py"}
            prepared = self.engine.prepare(task=task, kind="fix", opportunity=self.handle, **target)
            rid = self.worker.worker(prepared["ticket"])["pair"]
            cli_pairs.run(self.folder, rid)
            if isinstance(native, dict):
                files = [{"path": k, "content": v} for k, v in native.items()]
                self.worker.worker(rid, files=files, context="shared_only")
            else:
                self.worker.worker(rid, content=native, context="shared_only")
            return rid

        r1 = begin("Update v3 for task 1.", self._line(self.SRC24, 3, "a"))
        r2 = begin(f"Update v{second} for task 2.", second_arm["a"])
        if confirm:
            self._choose_first(r1)
            self.assertTrue(self.engine.confirm(r1)["verified"])
        return r1, r2

    def _choose_first(self, r1):
        self.engine.review(r1)
        self.engine.choose(r1, self._label(r1, "b"), "first", alignment="matched")
        (self.root / "app.py").write_text(self._line(self.SRC24, 3, "b"))

    def test_second_review_rebases_onto_confirmed_sibling(self):
        r1, r2 = self._siblings()
        merged = self._line(self.SRC24, 3, "b")
        review = self.engine.review(r2)
        self.assertEqual(review, self.engine.review(r2))
        self.assertEqual(review["parallel_changes"], ["app.py"])
        self.assertEqual(
            {c["content"] for c in review["candidates"].values()},
            {self._line(merged, 19, "a"), self._line(merged, 19, "b")},
        )
        self.assertEqual((self.root / "app.py").read_text(), merged)  # review never writes
        out = self.engine.choose(r2, self._label(r2, "b"), "second", alignment="matched")
        both = self._line(merged, 19, "b")
        self.assertEqual(out["content"], both)
        self.assertEqual((self.root / "app.py").read_text(), merged)
        (self.root / "app.py").write_text(both)
        self.assertTrue(self.engine.confirm(r2)["verified"])
        self.assertEqual(self._row(r1)["stage"], "verified")
        self.assertEqual(self._row(r2)["parallel_change_count"], 1)
        self.assertEqual(self.timed.call_count, 2)
        self.assertEqual(handoff.get(self.engine.store, r2)["base"]["app.py"], self.SRC24)

    def _assert_rejected(self, r2, current):
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.engine.review(r2)
        self.assertEqual((self.root / "app.py").read_text(), current)
        self.assertEqual(self._row(r2)["stage"], "ready")

    def test_second_review_preserves_sibling_only_for_the_matching_turn(self):
        _, rid = self._siblings()
        with self.engine.store.db() as db:
            db.execute("UPDATE adopted_files SET turn='other'")
        self._assert_rejected(rid, self._line(self.SRC24, 3, "b"))

    def test_second_review_rejects_unknown_drift(self):
        _, r2 = self._siblings(confirm=False)
        drift = self._line(self.SRC24, 10, "x")
        (self.root / "app.py").write_text(drift)
        self._assert_rejected(r2, drift)

    def test_second_review_waits_for_the_first_sibling_to_be_confirmed(self):
        r1, r2 = self._siblings(confirm=False)
        first = self._line(self.SRC24, 3, "b")
        self._choose_first(r1)
        self._assert_rejected(r2, first)
        self.assertTrue(self.engine.confirm(r1)["verified"])
        review = self.engine.review(r2)
        self.assertEqual(review["parallel_changes"], ["app.py"])
        self.assertEqual(
            {c["content"] for c in review["candidates"].values()},
            {self._line(first, 19, "a"), self._line(first, 19, "b")},
        )
        self.assertEqual((self.root / "app.py").read_text(), first)

    def _concurrent_choices(self):
        first, second = self._siblings(confirm=False)
        for rid, arm in ((first, "b"), (second, "a")):
            self.engine.review(rid)
            self.engine.choose(rid, self._label(rid, arm), "best", alignment="matched")
        joint = self._line(self._line(self.SRC24, 3, "b"), 19, "a")
        (self.root / "app.py").write_text(joint)
        return (first, second), joint

    def test_stop_detects_joint_writes_without_crediting_either_as_a_whole_edit(self):
        ids, joint = self._concurrent_choices()
        for rid in ids:
            self.assertFalse(self.engine.confirm(rid)["verified"])
        self._hook("Stop")
        for rid in ids:
            row = self._row(rid)
            self.assertEqual(row["combined_files"], 1)
            self.assertEqual(row["file_matches"]["other"], 1)
            self.assertEqual(row["readback"], "text_mismatch")
            self.assertNotIn(joint, json.dumps(row))
            self.assertFalse(cli_pairs.observation(row)["verified"])
        self.assertEqual((self.root / "app.py").read_text(), joint)
        (self.root / "app.py").write_text(self._line(joint, 10, "user"))
        self._hook("Stop")
        for rid in ids:
            self.assertNotIn("combined_files", self._row(rid))

    def test_stop_does_not_infer_joint_writes_from_an_unselected_proposal(self):
        ids, joint = self._concurrent_choices()
        (self.root / "app.py").write_text(self._line(joint, 3, "a"))
        self._hook("Stop")
        for rid in ids:
            self.assertNotIn("combined_files", self._row(rid))

    def test_a_single_whole_proposal_can_explain_an_apparent_combination(self):
        ids, joint = self._concurrent_choices()
        handoff.save(
            self.engine.store,
            "third",
            digest("sid-1"),
            self.turn,
            {
                "source": "delegate",
                "settled": True,
                "base": {"app.py": self.SRC24},
                "a": {"files": {"app.py": joint}},
            },
        )
        self._hook("Stop")
        for rid in ids:
            self.assertNotIn("combined_files", self._row(rid))

    def test_second_review_rejects_overlapping_sibling(self):
        _, r2 = self._siblings(second=3)
        self._assert_rejected(r2, self._line(self.SRC24, 3, "b"))

    def test_two_reviews_add_independent_tests_at_the_same_class_boundary(self):
        original = (
            "class Suite:\n    def test_before(self): pass\n\n    def test_after(self): pass\n"
        )

        def insert(source, n, tag):
            method = f"    def test_case_{n}_{tag}(self): pass\n\n"
            return source.replace("    def test_after", method + "    def test_after")

        with mock.patch.object(self, "SRC24", original), mock.patch.object(self, "_line", insert):
            _, rid = self._siblings()
        review = self.engine.review(rid)
        first = insert(original, 3, "b")
        self.assertEqual(review["parallel_changes"], ["app.py"])
        self.assertEqual((self.root / "app.py").read_text(), first)
        for side in ("a", "b"):
            result = review["candidates"][self._label(rid, side)]
            self.assertEqual(result["content"], insert(first, 19, side))

    def test_same_position_preserves_each_method_and_its_helpers(self):
        base = "class T:\n    def test_before(self): pass\n"
        helper = "    def rows(self): return [1]\n    def test_rows(self): assert self.rows()\n"
        new = "    def test_other(self): assert False\n    def test_next(self): pass\n"
        merge = parallel._parallel_definitions
        self.assertEqual(merge("t.py", base, base + helper, base + new), base + helper + new)
        self.assertIsNone(merge("t.py", base, base + helper.rstrip() + "  # end", base + new))
        self.assertIsNone(merge("t.py", base, base + helper, base + "    def rows(self): pass\n"))

    def test_same_position_does_not_resolve_conflicts_or_order_sensitive_code(self):
        base = "def test_existing(): pass\n"
        first = base + "def test_new(): pass\n"
        for extra in (
            "def test_new(): return 1",
            "def test_existing(): pass",
            "x = 1",
            "@register\ndef test_next(): pass",
            "def helper(value=register()): pass",
            "def test_next():",
            "def test_next(): pass\nx = 1",
        ):
            with self.subTest(extra=extra):
                self.assertIsNone(
                    parallel._parallel_definitions("test.py", base, first, base + extra)
                )
        other = base + "def test_next(): pass\n"
        self.assertIsNone(parallel._parallel_definitions("notes.txt", base, first, other))
        start = "from lib import load as test_new\n"
        self.assertIsNone(
            parallel._parallel_definitions("test.py", start + base, start + first, start + other)
        )
        self.assertEqual(
            parallel._parallel_definitions("test.py", base, first, other),
            first + other[len(base) :],
        )

    def test_second_review_rejects_inconsistent_user_change(self):
        _, r2 = self._siblings()
        user = self._line(self._line(self.SRC24, 3, "b"), 10, "user")
        (self.root / "app.py").write_text(user)
        self._assert_rejected(r2, user)

    def test_multi_file_review_preserves_sibling_and_omits_changed_reference(self):
        _, rid = self._siblings(multi=True)
        (self.root / "lib.py").write_text("parallel = 1")
        review = self.engine.review(rid)
        self.assertEqual(review["parallel_changes"], ["app.py"])
        self.assertEqual(review["changed_references"], ["lib.py"])
        first = self._line(self.SRC24, 3, "b")
        for arm, extra in (("a", NATIVE), ("b", CANDIDATE["content"])):
            proposal = review["candidates"][self._label(rid, arm)]
            self.assertEqual(
                {f["path"]: f["content"] for f in proposal["files"]},
                {"app.py": self._line(first, 19, arm), "extra.py": extra},
            )
        out = self.engine.choose(rid, self._label(rid, "a"), "second", alignment="matched")
        for file in out["files"]:
            (self.root / file["path"]).write_text(file["content"])
        self.assertTrue(self.engine.confirm(rid)["verified"])
        self.assertEqual((self.root / "lib.py").read_text(), "parallel = 1")

    def _two_file_pair(self):
        (self.root / "lib.py").write_text(BASE)
        native = {"app.py": NATIVE, "lib.py": "def f():\n    return 4\n"}
        cand = {"app.py": CANDIDATE["content"], "lib.py": "def f():\n    return 5\n"}
        self.timed.side_effect = [dict(CANDIDATE, content=cand)]
        ticket = self.engine.prepare(
            paths=list(native), task="Change f in both.", kind="fix", opportunity=self.handle
        )["ticket"]
        rid = self.worker.worker(ticket)["pair"]
        cli_pairs.run(self.folder, rid)
        self.worker.worker(
            rid, files=[{"path": k, "content": v} for k, v in native.items()], context="shared_only"
        )
        self.engine.review(rid)
        return rid, native, cand

    def test_claude_stop_records_combined_files_without_win_and_keeps_first_evidence(self):
        import csv

        from shadowgauge.report import shadow_section

        os.environ["ANTHROPIC_BASE_URL"] = "https://EXAMPLE.invalid:443/private-route"
        rid, native, cand = self._two_file_pair()
        self.engine.choose(rid, "combined", "mix both", alignment="matched")
        # The displayed alternatives are sealed at decision time. Background
        # evaluator copies may disappear before the hook runs.
        with self.engine.store.db() as db:
            db.execute("UPDATE units SET data=json_remove(data,'$.b') WHERE id=?", (rid,))
        (self.root / "app.py").write_text(native["app.py"])
        (self.root / "lib.py").write_text(cand["lib.py"])
        self._hook("Stop")
        row = self._row(rid)
        obs = cli_pairs.observation(row)
        self.assertEqual(row["stage"], "decided")
        self.assertNotIn("payload", row)
        self.assertNotIn("private-route", json.dumps(row))
        shadow_section(shadow_review.summary([obs]), [obs], self.folder)
        with (self.folder / "shadow.csv").open(encoding="utf-8-sig", newline="") as f:
            record = next(csv.DictReader(f))
        self.assertEqual(record["Readback"], "observed")
        self.assertEqual(record["CLI configured origin vs B"], "same")
        self.assertEqual(
            obs["file_matches"], {"a": 1, "b": 1, "same": 0, "unchanged": 0, "other": 0}
        )
        self.assertFalse(obs["verified"])
        h = shadow_review.handoffs([obs])
        self.assertEqual(h["adopted"], {"a": 0, "b": 0})
        self.assertEqual(h["primary_adopted"], {"a": 0, "b": 0})
        (self.root / "lib.py").write_text("x=9\n")
        self._hook("Stop")
        again = self._row(rid)
        self.assertEqual(again["file_matches"], row["file_matches"])
        self.assertEqual(again["stage"], "decided")

    def test_cli_origin_hint_only_compares_valid_explicit_origins(self):
        self.cfg["client"] = "codex"
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(cli_pairs.configured_origin(self.cfg))
            for url, expected in (
                ("https://example.invalid/v1", "same"),
                ("https://other.invalid", "different"),
                ("https://example.invalid:8443", "different"),
                ("http://example.invalid", "different"),
                ("https://user@example.invalid/v1", None),
                ("https://example.invalid:invalid", None),
                ("https://[", None),
                ("file:///tmp", None),
            ):
                os.environ["OPENAI_BASE_URL"] = url
                self.assertEqual(cli_pairs.configured_origin(self.cfg), expected)

    def test_codex_stop_confirms_forgotten_selected_choice_on_exact_match(self):
        self.cfg["client"] = "codex"
        rid, _, cand = self._two_file_pair()
        self.engine.choose(rid, self._label(rid, "b"), "candidate", alignment="matched")
        self.assertEqual(self._row(rid)["stage"], "selected")
        for name, text in cand.items():
            (self.root / name).write_text(text)
        self._hook("Stop", turn_id="current")
        row = self._row(rid)
        self.assertEqual(row["stage"], "verified")
        obs = cli_pairs.observation(row)
        self.assertTrue(obs["verified"])
        self.assertEqual(obs["selected"], "b")
        self.assertEqual(obs["file_matches"]["b"], 2)

    def test_claude_stop_with_no_edits_after_tie_without_take_is_not_adoption(self):
        rid, _, _ = self._two_file_pair()
        self.engine.choose(rid, "tie", "either", alignment="matched")
        self._hook("Stop")
        row = self._row(rid)
        self.assertNotEqual(row["stage"], "verified")
        obs = cli_pairs.observation(row)
        self.assertFalse(obs["verified"])
        self.assertNotIn(obs.get("selected"), ("a", "b"))
        self.assertEqual(shadow_review.handoffs([obs])["adopted"], {"a": 0, "b": 0})
        self.assertEqual((self.root / "app.py").read_text(), BASE)
        self.assertEqual((self.root / "lib.py").read_text(), BASE)
        self.assertEqual(obs["file_matches"]["unchanged"], 2)

    def test_stop_never_attributes_another_turn_or_an_unreadable_file(self):
        rid, native, _ = self._two_file_pair()
        self.engine.choose(rid, "combined", "mix both", alignment="matched")
        (self.root / "lib.py").write_bytes(b"\0")
        self._hook("Stop")
        self.assertNotIn("file_matches", self._row(rid))
        with self.engine.store.db() as db:
            db.execute("UPDATE units SET turn=? WHERE id=?", ("previous", rid))
        for name, text in native.items():
            (self.root / name).write_text(text)
        self._hook("Stop")
        self.assertNotIn("file_matches", self._row(rid))

    def test_stop_confirmation_respects_drift_and_completed_evidence(self):
        rid, native, cand = self._two_file_pair()
        self.engine.choose(rid, self._label(rid, "b"), "best", alignment="matched")
        (self.root / "app.py").write_text(native["app.py"])
        self._hook("Stop")
        self.assertEqual(self._row(rid)["readback"], "text_mismatch")
        for name, text in cand.items():
            (self.root / name).write_text(text)
        self.assertTrue(self.engine.confirm(rid)["verified"])
        (self.root / "lib.py").write_text("revision")
        self._hook("Stop")
        self.assertEqual(self._row(rid)["file_matches"]["b"], 2)

    def test_review_records_only_closed_input_gap_labels(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        self.engine.review(rid)
        args = {"pair": rid, "decision": "X", "reason": "PRIVATE", "alignment": "different"}
        self.assertTrue(
            self._tool("sg_choose", **args, alignment_issue="private detail")["isError"]
        )
        self._text(self._tool("sg_choose", **args, alignment_issue="missing_criteria"))
        row = self._row(rid)
        self.assertFalse(row["score_eligible"])
        self.assertEqual(row["alignment_issue"], "missing_criteria")
        self.assertNotIn("PRIVATE", str(row))
        obs = cli_pairs.observation(row)
        self.assertFalse(obs["parity"])
        self.assertEqual(obs["input_gaps"], ["missing_criteria"])

    def test_worker_and_parent_evidence_stay_distinct(self):
        row = {
            "kind": "test",
            "stage": "selected",
            "handoff": "review",
            "review_ts": 1,
            "decision": "a",
            "alignment": "different",
            "a": {"context": "extra"},
        }
        self.assertEqual(
            cli_pairs.observation(row)["input_gaps"], ["parent_different", "native_extra"]
        )
        row.update(alignment="matched", pages={"worker": [1, 2]})
        row["a"].update(reported_context="shared_only", extra_sources=True)
        obs = cli_pairs.observation(row)
        self.assertEqual(obs["input_gaps"], ["partial_brief", "observed_tools"])
        self.assertFalse(obs["parity"])
        row.update(a={"context": "shared_only"}, pages={})
        obs = cli_pairs.observation(row)
        self.assertTrue(obs["parity"])
        self.assertEqual(obs["input_gaps"], [])
        row.update(alignment="unknown", a={})
        self.assertEqual(
            cli_pairs.observation(row)["input_gaps"], ["parent_unknown", "native_unknown"]
        )
        row.pop("decision")
        self.assertNotIn("input_gaps", cli_pairs.observation(row))

    def test_readback_requires_an_edit_checkpoint(self):
        row = {
            "kind": "answer",
            "stage": "decided",
            "selected": "b",
            "handoff": "review",
        }
        self.assertNotIn("selected", cli_pairs.observation(row))
        row.update(kind="fix", stage="unchanged", readback="match")
        self.assertEqual(cli_pairs.observation(row)["selected"], "unchanged")

    def test_multi_file_readback_counts_only_changes_and_replaces_pending_evidence(self):
        names = ["app.py", "cfg.py", "lib.py", "context.py"]
        for name in names[1:]:
            (self.root / name).write_text(BASE)
        native = dict(zip(names, [NATIVE, "n=1", "same=1", BASE]))
        candidate = dict(zip(names, [CANDIDATE["content"], "n=2", "same=1", BASE]))
        self.timed.side_effect = [dict(CANDIDATE, content=candidate)]
        ticket = self.engine.prepare(
            paths=names, task="Change f and configuration.", kind="fix", opportunity=self.handle
        )["ticket"]
        rid = self.worker.worker(ticket)["pair"]
        cli_pairs.run(self.folder, rid)
        self.worker.worker(
            rid, files=[{"path": k, "content": v} for k, v in native.items()], context="shared_only"
        )
        self.engine.review(rid)
        self.engine.choose(rid, self._label(rid, "b"), "candidate", alignment="matched")
        for name, text in candidate.items():
            (self.root / name).write_text("n=7" if name == "cfg.py" else text)
        self.assertFalse(self.engine.confirm(rid)["verified"])
        obs = cli_pairs.observation(self._row(rid))
        self.assertEqual(
            obs["file_matches"], {"a": 0, "b": 1, "same": 1, "other": 1, "unchanged": 0}
        )
        self.assertFalse(obs["verified"])
        (self.root / "cfg.py").write_text(candidate["cfg.py"])
        self.assertTrue(self.engine.confirm(rid)["verified"])
        obs = cli_pairs.observation(self._row(rid))
        self.assertEqual(
            obs["file_matches"], {"a": 0, "b": 2, "same": 1, "other": 0, "unchanged": 0}
        )
        self.assertTrue(obs["verified"])
        self.assertNotIn("payload", self._row(rid))

    def test_candidate_choice_verifies_adoption(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        b_label = self._label(rid, "b")
        self.engine.review(rid)
        out = self.engine.choose(rid, b_label, "candidate correct", alignment="matched")
        self.assertEqual(out["content"], CANDIDATE["content"])
        (self.root / "app.py").write_text(CANDIDATE["content"])
        self.assertTrue(self.engine.confirm(rid)["verified"])
        row = self._row(rid)
        self.assertEqual(row["selected"], "b")
        self.assertEqual(row["readback"], "match")
        obs = cli_pairs.observation(row)
        self.assertTrue(obs["verified"])
        self.assertEqual(obs["parent_vote"], "b")
        self.assertEqual(obs["selected"], "b")

    def test_mismatched_direct_edit_gets_no_credit(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        b_label = self._label(rid, "b")
        self.engine.review(rid)
        self.engine.choose(rid, b_label, "candidate", alignment="matched")
        pending = cli_pairs.observation(self._row(rid))
        self.assertEqual(pending["parent_vote"], "b")
        self.assertNotIn("selected", pending)
        (self.root / "app.py").write_text("def f():\n    return 99\n")
        self.assertFalse(self.engine.confirm(rid)["verified"])
        self.assertEqual(self._row(rid)["readback"], "text_mismatch")
        obs = cli_pairs.observation(self._row(rid))
        self.assertFalse(obs["verified"])
        self.assertEqual(obs["parent_vote"], "b")
        self.assertEqual(obs["selected"], "unmatched")

    def test_pause_during_request_keeps_usage_without_sending_for_review(self):
        rid, _ = self._begin()
        self._submit(rid)

        def pause(*args):
            (self.folder / "paused").touch()
            continuous.revoke(self.folder)
            return dict(CANDIDATE, input=12, output=4)

        self.timed.side_effect = pause
        cli_pairs.run(self.folder, rid)
        self.assertEqual(self._row(rid)["b"]["output"], 4)
        self.assertIsNone(handoff.get(self.engine.store, rid))
        self.timed.assert_called_once()

    def test_quality_and_selected_arm_are_distinct(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        self.assertNotIn("handoff", cli_pairs.observation(self._row(rid)))
        self.engine.review(rid)
        self.engine.choose(
            rid,
            "tie",
            "Both work",
            take=self._label(rid, "b"),
            alignment="matched",
            quality="equal",
            acceptable="both",
        )
        runs, _ = self.engine.store.metrics()
        observations = shadow.records(self.engine.store, 0, runs)
        stats = shadow_review.summary(observations, {self.turn: 1})
        self.assertEqual(stats["observed"], 1)
        self.assertEqual(stats["handoff"]["ratings"]["all"]["choices_when_both_equal"], {"b": 1})
        self.assertEqual(len(reliability.executions(runs, observations)), 2)
        self.assertEqual(shadow.records(self.engine.store, time.time() + 1, runs), [])
        self.assertNotIn("payload", observations[0])

    def test_identical_proposals_do_not_prove_exclusive_adoption(self):
        import csv

        from shadowgauge.report import shadow_section

        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self.worker.worker(rid, content=CANDIDATE["content"], context="shared_only")
        self.engine.review(rid)
        self.engine.choose(
            rid,
            "tie",
            "identical",
            alignment="matched",
            take=self._label(rid, "b"),
            quality="equal",
            acceptable="both",
        )
        (self.root / "app.py").write_text(CANDIDATE["content"])
        self.engine.confirm(rid)
        outcome = cli_pairs.observation(self._row(rid))
        self.assertFalse(outcome["verified"])
        self.assertEqual(outcome["selected"], "same")
        summary = shadow_review.summary([outcome])
        live = summary["handoff"]
        self.assertEqual(live["ratings"]["all"]["choices_when_both_equal"], {"same": 1})
        self.assertEqual(live["preference"]["quality_known"], 1)
        for group in ("by_model", "by_first"):
            self.assertFalse(any(live["preference"][group].values()))
        shadow_section(summary, [outcome], self.folder)
        with (self.folder / "shadow.csv").open(encoding="utf-8-sig", newline="") as f:
            record = next(csv.DictReader(f))
        self.assertEqual(record["Parent decision"], "tie")
        self.assertEqual(record["Parent choice"], "b")
        self.assertEqual(record["Identical proposals"], "True")
        self.assertEqual(record["Readback"], "same")

    def test_preapplied_edit_is_a_verified_match_but_not_a_free_choice(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        self.engine.review(rid)
        (self.root / "app.py").write_text(CANDIDATE["content"])
        label = self._label(rid, "b")
        self.engine.choose(
            rid, label, "already applied", alignment="matched", quality=label, acceptable="both"
        )
        row = self._row(rid)
        row["judge_model"] = "parent"
        row["a"]["model"], row["b"]["model"] = "worker", "other"
        obs = cli_pairs.observation(row)
        self.assertTrue(obs["verified"] and obs["ready"])
        self.assertEqual(obs["selected"], "b")
        self.assertIsNone(obs["parent_vote"])
        h = shadow_review.handoffs([obs])
        self.assertEqual((h["reviews"], h["applied_before_choice"]), (1, 1))
        self.assertEqual(h["adopted"]["b"], 0)
        self.assertEqual(h["primary_adopted"]["b"], 0)
        self.assertEqual(h["ratings"]["all"]["reviews"], 0)
        self.assertEqual(h["preference"]["quality_known"], 0)

    def test_already_applied_cli_files_require_exact_match_to_explicit_label(self):
        (self.root / "extra.py").write_text(BASE)
        files = {"app.py": NATIVE, "extra.py": "x=2"}
        ticket = self.engine.prepare(
            paths=list(files), task="Update both functions.", kind="fix", opportunity=self.handle
        )["ticket"]
        rid = self.worker.worker(ticket)["pair"]
        self.worker.worker(
            rid, files=[{"path": k, "content": v} for k, v in files.items()], context="shared_only"
        )
        self.engine.review(rid)
        a = self._label(rid, "a")
        (self.root / "app.py").write_text(NATIVE)
        (self.root / "extra.py").write_text(files["extra.py"])
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.engine.choose(rid, "reject", "skip", alignment="matched")
        result = self.engine.choose(rid, a, "chosen", alignment="matched")
        self.assertTrue(result["verified"])
        self.assertNotIn("files", result)
        row = self._row(rid)
        self.assertNotIn("payload", row)
        self.assertEqual(row["file_matches"]["a"], 2)
        self.assertTrue(row["applied_before_choice"])
        self.assertFalse(row["score_eligible"])
        self.assertIsNone(cli_pairs.observation(row)["parent_vote"])

    def test_late_cli_rating_preserves_partial_readback_without_delivering_a_stale_patch(self):
        rid, native, _ = self._two_file_pair()
        (self.root / "app.py").write_text(NATIVE)
        a = self._label(rid, "a")
        reply = self.engine.choose(
            rid, a, "partial", alignment="matched", quality=a, acceptable="both"
        )
        self.assertFalse(reply["verified"])
        self.assertFalse({"content", "files", "edits"} & reply.keys())
        self.assertIn("Do not apply", reply["next"])
        row = self._row(rid)
        self.assertNotIn("payload", row)
        self.assertEqual((row["quality"], row["acceptable"]), ("a", "both"))
        self.assertEqual((row["file_matches"]["a"], row["file_matches"]["unchanged"]), (1, 1))
        self.assertFalse(row["score_eligible"])
        obs = cli_pairs.observation(row)
        self.assertIsNone(obs["parent_vote"])
        self.assertEqual(obs["selected"], "unmatched")
        h = shadow_review.handoffs([obs])
        self.assertEqual((h["adopted"]["a"], h["ratings"]["all"]["reviews"]), (0, 0))
        (self.root / "lib.py").write_text(native["lib.py"])
        self._hook("Stop")
        self.assertEqual(self._row(rid)["readback"], "text_mismatch")

    def test_other_edits_before_choice_never_receive_a_replacement(self):
        rid, _, _ = self._two_file_pair()
        (self.root / "lib.py").write_text("other=1")
        reply = self.engine.choose(rid, self._label(rid, "a"), "other", alignment="matched")
        self.assertFalse(reply["verified"])
        self.assertNotIn("files", reply)
        self.assertEqual(self._row(rid)["file_matches"]["other"], 1)
        self.assertEqual((self.root / "lib.py").read_text(), "other=1")

    def test_launch_failure_is_not_a_missed_delegation(self):
        self.spawn.return_value = False
        rid, _ = self._begin()
        obs = cli_pairs.observation(self._row(rid))
        stats = shadow_review.funnel([obs], {}, [(0, "eligible", 1, self.turn)])
        self.assertEqual(stats["reasons"], {"launch_failed": 1})

    def _adopt_for_followup(self):
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        self.engine.review(rid)
        self.engine.choose(rid, self._label(rid, "a"), "native", alignment="matched")
        (self.root / "app.py").write_text(NATIVE)
        self.assertTrue(self.engine.confirm(rid)["verified"])
        return rid

    def _hook(self, kind, **kwargs):
        event = {"session_id": "sid-1", "cwd": str(self.root), "hook_event_name": kind}
        return hosts.host_event(
            self.folder,
            self.cfg,
            {**event, **kwargs},
            kind == "UserPromptSubmit",
            kind != "UserPromptSubmit",
        )

    def test_claude_followup_separates_failed_tests_from_failed_launches(self):
        rid = self._adopt_for_followup()
        check = {"tool_name": "Bash", "tool_input": {"command": "python3 -m unittest discover"}}
        done = {"stdout": "PRIVATE", "stderr": "", "interrupted": False}
        self._hook("PostToolUse", **check, tool_response=done)
        self.assertNotIn("later_validation", self._row(rid))
        self._hook("UserPromptSubmit", prompt="Change f in app.py and verify tests")
        self._hook("PostToolUse", **check, tool_response=dict(done, interrupted=True))
        self._hook("PostToolUseFailure", **check, error="Permission denied")
        self._hook("PostToolUseFailure", **check, error="Exit code 127")
        self._hook("PostToolUse", **check, tool_response=done, agent_id="child")
        self.assertNotIn("later_validation", self._row(rid))
        self._hook("PostToolUse", **check, tool_response=dict(done, hiddenRunFailure="tests"))
        self.assertEqual(self._row(rid)["later_validation"], "fail")
        target = self.root / "app.py"
        target.write_text(BASE)
        edit = {
            "tool_name": "Edit",
            "tool_input": {"file_path": str(target)},
            "tool_response": {"filePath": str(target)},
        }
        self._hook("PostToolUse", **edit, agent_id="child")
        self.assertNotIn("followup_seen", self._row(rid))
        self._hook("PostToolUse", **edit)
        self._hook("PostToolUse", **check, tool_response=done)
        row = cli_pairs.observation(self._row(rid))
        self.assertEqual((row["later_validation"], row["later_failure"]), ("pass", 1))
        self.assertEqual((row["later_changed"], row["later_restored"]), (1, 1))
        self.assertNotIn("PRIVATE", json.dumps(row))
        self.assertEqual(shadow_review.handoffs([row])["followup"]["a"]["later_failure"], 1)
        with self.engine.store.db() as db:
            self.assertNotIn("app.py", str(list(db.execute("SELECT * FROM adopted_files"))))

    def test_identical_followup_supersedes_previous_owner_without_editor_event(self):
        first = self._adopt_for_followup()
        self._hook("UserPromptSubmit", prompt="Update f and verify the new rule.")
        with self.engine.store.db() as db:
            self.handle = db.execute(
                "SELECT handle FROM pair_sessions WHERE session=?", (digest("sid-1"),)
            ).fetchone()[0]
        self.timed.side_effect = [dict(CANDIDATE)]
        second, _ = self._begin()
        cli_pairs.run(self.folder, second)
        self.worker.worker(second, content=CANDIDATE["content"], context="shared_only")
        self.engine.review(second)
        self.engine.choose(second, "tie", "same", take="X", alignment="matched")
        (self.root / "app.py").write_text(CANDIDATE["content"])
        self.engine.confirm(second)
        self.assertEqual(self._row(first)["later_changed"], 1)
        self._hook("UserPromptSubmit", prompt="Verify the current implementation")
        self._hook(
            "PostToolUse",
            tool_name="Bash",
            tool_input={"command": "pytest"},
            tool_response={"interrupted": False, "stdout": "", "stderr": ""},
        )
        self.assertNotIn("later_validation", self._row(first))
        current = cli_pairs.observation(self._row(second))
        self.assertEqual(current["later_validation"], "pass")
        self.assertEqual(current["selected"], "same")
        self.assertFalse(current["verified"])

    def test_claude_stop_matches_choice_and_preserves_configured_alias(self):
        rid = self._adopt_for_followup()
        home = self.root.parent
        parent = home / "projects" / "repo" / "sid-1.jsonl"
        parent.parent.mkdir(parents=True)
        parent.touch()
        name = "mcp__shadowgauge__sg_choose"
        self._hook(
            "PostToolUse",
            tool_name=name,
            model="configured",
            tool_input={"pair": rid},
            tool_use_id="call-1",
            transcript_path=str(parent),
        )

        def response(call, model):
            block = {"type": "tool_use", "name": name, "input": {"pair": rid}, "id": call}
            return (
                json.dumps(
                    {
                        "type": "assistant",
                        "sessionId": "sid-1",
                        "message": {"model": model, "content": [block]},
                    }
                )
                + "\n"
            )

        with mock.patch.object(os, "environ", {**os.environ, "CLAUDE_CONFIG_DIR": str(home)}):
            parent.write_text(response("call-2", "other"))
            self._hook("Stop", transcript_path=str(parent))
            self.assertEqual(self._row(rid)["judge_model"], "configured")
            parent.write_text(response("call-2", "other") + response("call-1", "actual"))
            self._hook("Stop", transcript_path=str(parent))
        result = self._row(rid)
        self.assertEqual(
            (result["host_judge_model"], result["judge_model"], result["judge_model_source"]),
            ("configured", "actual", "response"),
        )
        self.assertNotIn("judge_call_hash", result)

    def test_claude_subagent_stop_needs_matching_local_file_and_submitted_pair(self):
        rid, _ = self._begin()
        self._submit(rid)
        home = self.root.parent
        parent = home / "projects" / "repo" / "sid-1.jsonl"
        child = parent.with_suffix("") / "subagents" / "agent-child.jsonl"
        child.parent.mkdir(parents=True)
        parent.touch()
        tool = {"type": "tool_use", "name": "mcp__shadowgauge__sg_worker", "input": {"ref": rid}}
        usage = {
            "input_tokens": 7,
            "cache_creation_input_tokens": 3,
            "cache_read_input_tokens": 4,
            "output_tokens": 6,
        }
        msg = {
            "model": "reported",
            "id": "msg",
            "usage": usage,
            "content": [tool, {"type": "text", "text": rid}],
        }
        child.write_text(
            json.dumps(
                {"type": "assistant", "sessionId": "sid-1", "agentId": "child", "message": msg}
            )
        )
        event = {"transcript_path": str(parent), "agent_id": "child", "last_assistant_message": rid}
        with mock.patch.object(os, "environ", {**os.environ, "CLAUDE_CONFIG_DIR": str(home)}):
            self._hook("SubagentStop", **event, agent_transcript_path=str(parent))
            self.assertNotIn("usage_source", self._row(rid)["a"])
            with self.engine.store.edit(rid) as run:
                run["a"].update(model_conflict=True, host_total_tokens=6)
            self._hook("SubagentStop", **event, agent_transcript_path=str(child))
        result = self._row(rid)["a"]
        self.assertEqual(
            (result["input"], result["output"], result["host_reported_tokens"]), (14, 6, 6)
        )
        self.assertTrue(result["model_incomplete"])
        self.assertNotIn("model", result)

    def test_missing_usage_does_not_hide_proven_extra_context(self):
        from shadowgauge import native_usage

        rid, _ = self._begin()
        self._submit(rid)
        with (
            mock.patch.object(native_usage, "_completed", return_value=[(None, "child", rid)]),
            mock.patch.object(native_usage, "_claude", return_value={"extra_sources": True}),
        ):
            native_usage.collect(self.folder, "claude", {"session_id": "sid-1"})
        row = self._row(rid)
        self.assertEqual(
            (row["a"]["reported_context"], row["a"]["context"]), ("shared_only", "extra")
        )
        self.assertNotIn("usage_source", row["a"])
        self.assertNotIn("host_total_tokens", row["a"])
        self.assertFalse(cli_pairs.observation(row)["parity"])

    def test_usage_rejects_ambiguous_worker_receipts(self):
        from shadowgauge.native_usage import _receipt

        rid = "a" * 24
        self.assertEqual(_receipt(rid), rid)
        self.assertEqual(_receipt(f"Ref {rid}\nsubmitted {rid}."), rid)
        for value in (None, 12, "a" * 32, rid + "0", "z" + rid, rid + " / " + "b" * 24):
            self.assertIsNone(_receipt(value))

    def test_codex_stop_collects_async_worker_usage_once(self):
        self.cfg.update(client="codex")
        rid, _ = self._begin()
        cli_pairs.run(self.folder, rid)
        self._submit(rid)
        sid, agent = "sid-1", "0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
        sessions = self.root.parent / "sessions"
        sessions.mkdir()

        def rows(*items):
            return "\n".join(json.dumps({"type": k, "payload": p}) for k, p in items) + "\n"

        reply = f"Submitted edits for {rid}. A short summary follows."
        note = json.dumps({"agent_path": agent, "status": {"completed": reply}})
        parent = sessions / f"rollout-2025-01-01T00-00-00-{sid}.jsonl"
        parent.write_text(
            rows(
                ("turn_context", {"turn_id": "current"}),
                (
                    "response_item",
                    {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": f"<subagent_notification>{note}</subagent_notification>",
                            }
                        ],
                    },
                ),
            )
        )
        (sessions / f"rollout-2025-01-01T00-00-01-{agent}.jsonl").write_text(
            rows(
                ("session_meta", {"id": agent, "session_id": sid, "parent_thread_id": sid}),
                ("event_msg", {"type": "task_started", "turn_id": "w1"}),
                (
                    "response_item",
                    {
                        "type": "function_call",
                        "namespace": "mcp__shadowgauge",
                        "name": "sg_worker",
                        "arguments": json.dumps({"ref": rid}),
                    },
                ),
                (
                    "token_usage_record",
                    {
                        "turn_id": "w1",
                        "thread_id": agent,
                        "session_id": sid,
                        "usage": {"input_tokens": 120, "output_tokens": 30},
                        "turn_token_usage": {
                            "input_tokens": 120,
                            "output_tokens": 30,
                            "total_tokens": 150,
                            "cached_input_tokens": 40,
                        },
                    },
                ),
                (
                    "event_msg",
                    {"type": "task_complete", "turn_id": "w1", "last_agent_message": reply},
                ),
            )
        )
        with mock.patch.object(os, "environ", {**os.environ, "CODEX_HOME": str(self.root.parent)}):
            self._hook("Stop", turn_id="old", transcript_path=str(parent))
            self.assertNotIn("usage_source", self._row(rid)["a"])
            with self.engine.store.db() as db:
                db.execute("UPDATE pair_sessions SET turn='next'")
                db.execute("INSERT INTO nudges VALUES('next',?,'eligible',0)", (time.time(),))
                db.execute("UPDATE units SET session='other' WHERE id=?", (rid,))
            self._hook("Stop", turn_id="current", transcript_path=str(parent))
            self.assertNotIn("usage_source", self._row(rid)["a"])
            with self.engine.store.db() as db:
                db.execute("UPDATE units SET session=? WHERE id=?", (digest(sid), rid))
            for _ in range(2):
                self._hook("Stop", turn_id="current", transcript_path=str(parent))
        arm = self._row(rid)["a"]
        self.assertEqual((arm["usage_source"], arm["usage_calls"]), ("codex_turn", 1))
        self.assertEqual((arm["input"], arm["output"], arm["cache_read"]), (120, 30, 40))
        self.assertEqual(arm["host_total_tokens"], 150)
        self.assertNotIn("short summary", json.dumps(self._row(rid)))
        self.assertNotIn(agent, json.dumps(self._row(rid)))
        self.assertNotIn(str(sessions), json.dumps(self._row(rid)))

    def test_codex_links_only_this_turn_and_real_exit_headers(self):
        self.cfg.update(client="codex")
        rid = self._adopt_for_followup()
        self._hook("UserPromptSubmit", prompt="Update f in app.py and check it again.")
        path = self.root.parent / "sessions" / "rollout-test-sid-1.jsonl"
        path.parent.mkdir(parents=True)
        data = []

        def add(kind, **payload):
            data.append(json.dumps({"type": kind, "payload": payload}))

        def check(cmd, output, reply="call"):
            add(
                "response_item",
                type="function_call",
                call_id="call",
                name="exec_command",
                arguments=json.dumps({"cmd": cmd}),
            )
            add("response_item", type="function_call_output", call_id=reply, output=output)

        header = "Chunk ID: 578abc\nWall time: 0.113 seconds\nProcess exited with code {}\nOriginal token count: 11\nOutput:\n"
        add("turn_context", turn_id="previous")
        check("pytest", header.format(1))
        add("turn_context", turn_id="current")
        check("pytest | tail", header.format(1))
        check("pytest", header.format(127))
        check("pytest", header.format(1), "different")
        check("pytest", "untrusted stdout\n" + header.format(1))

        def stop():
            path.write_text("\n".join(data) + "\n{")
            with mock.patch.object(
                os, "environ", {**os.environ, "CODEX_HOME": str(self.root.parent)}
            ):
                self._hook("Stop", turn_id="current", transcript_path=str(path))

        stop()
        self.assertNotIn("later_validation", self._row(rid))
        check("python3 -m unittest discover", header.format(0) + "Process exited with code 1")
        stop()
        self.assertEqual(self._row(rid)["later_failure"], 0)
        check("pytest", header.format(1))
        stop()
        self.assertEqual(self._row(rid)["later_validation"], "fail")
        (self.root / "app.py").write_text("x=12")
        patch = {
            "tool_name": "Bash",
            "tool_input": {
                "command": "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: app.py\n*** End Patch\nEOF"
            },
        }
        self._hook("PostToolUse", **patch, tool_response="patch failed")
        self.assertNotIn("later_changed", self._row(rid))
        self._hook(
            "PostToolUse", **patch, tool_response="Success. Updated the following files:\nM app.py"
        )
        result = self._row(rid)
        self.assertEqual((result["later_changed"], result["later_restored"]), (1, 0))
        self.assertNotIn("pytest", json.dumps(result))

    def test_client_direct_edits_frozen_before_write_and_grouped(self):
        for client, name, args in (
            ("claude", "Edit", {"file_path": str(self.root / "app.py")}),
            (
                "codex",
                "Bash",
                {
                    "command": "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: app.py\n*** End Patch\nEOF"
                },
            ),
            (
                "codex",
                "apply_patch",
                {"command": "*** Begin Patch\n*** Update File: app.py\n*** End Patch"},
            ),
        ):
            with self.subTest(client=client):
                self.cfg["client"] = client
                self.spawn.reset_mock()
                event = {"session_id": client + name, "cwd": str(self.root)}

                def hook(kind, event=event, **extra):
                    return hosts.host_event(
                        self.folder,
                        self.cfg,
                        dict(event, hook_event_name=kind, **extra),
                        kind == "UserPromptSubmit",
                        kind != "UserPromptSubmit",
                    )

                hook("UserPromptSubmit", prompt="Change f in app.py")
                with self.engine.store.db() as db:
                    turn = db.execute(
                        "select turn from pair_sessions where session=?", (digest(client + name),)
                    ).fetchone()[0]
                rid = digest(turn + "\0parent")
                hook("PreToolUse", tool_name=name, tool_input=args, agent_id="child")
                self.assertIsNone(handoff.get(self.engine.store, rid))
                hook("PreToolUse", tool_name=name, tool_input=args)
                (self.root / "app.py").write_text(NATIVE)
                hook("PreToolUse", tool_name=name, tool_input=args)
                hook("Stop")
                hook("Stop")
                self.spawn.assert_called_once_with(self.folder, self.cfg, "unit-run", rid)
                unit = handoff.get(self.engine.store, rid)
                self.assertEqual(unit["base"]["app.py"], BASE)
                self.assertEqual(unit["a"]["files"]["app.py"], NATIVE)
                (self.root / "app.py").write_text(BASE)

    def test_codex_stop_records_unwaited_worker_error_once(self):
        self.cfg.update(client="codex")
        agent, other = (
            "0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
            "0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4aff",
        )
        message = "unsupported_reasoning_context secret-fragment"
        path = self.root.parent / "sessions" / "rollout-2025-01-01T00-00-00-sid-1.jsonl"
        path.parent.mkdir()

        def note(name, status):
            text = json.dumps({"agent_path": name, "status": status})
            block = {
                "type": "input_text",
                "text": f"<subagent_notification>{text}</subagent_notification>",
            }
            return {"type": "message", "role": "user", "content": [block]}

        items = [
            ("turn_context", {"turn_id": "old"}),
            ("response_item", note(other, {"errored": "stale"})),
            ("turn_context", {"turn_id": "current"}),
            ("response_item", note(agent, {"errored": message})),
            ("response_item", note("done", {"completed": "x"})),
        ]
        path.write_text("\n".join(json.dumps({"type": k, "payload": p}) for k, p in items) + "\n")
        with mock.patch.object(os, "environ", {**os.environ, "CODEX_HOME": str(self.root.parent)}):
            for _ in range(2):
                self._hook("Stop", turn_id="current", transcript_path=str(path))
        self.assertEqual(len(reliability.collect_host(self.engine.store, None, 0)), 1)
        # Parent waits later on the same child: must not add a second failure.
        self._hook(
            "PostToolUse",
            tool_name="wait_agent",
            tool_response=json.dumps({"status": {agent: {"errored": message}}}),
        )
        host = reliability.collect_host(self.engine.store, None, 0)
        self.assertEqual(set(host), {digest(digest("sid-1") + "\0" + agent)})
        text = json.dumps(host)
        self.assertNotIn("secret-fragment", text)
        self.assertNotIn(agent, text)
        [row] = reliability.executions([], [], host)
        self.assertEqual(
            (row["group"], row["parameter"], row["pair_id"]),
            ("compatibility", "reasoning.context", None),
        )

    def test_claude_interrupt_flag_is_not_a_worker_failure(self):
        agent = {"tool_name": "Agent", "tool_input": {"prompt": "Work"}}
        stop = "[Request interrupted by user for tool use]"
        self._hook("PostToolUseFailure", **agent, tool_use_id="c1", error=stop, is_interrupt=True)
        self._hook(
            "PostToolUseFailure", **agent, tool_use_id="c2", error=stop
        )  # text alone: failure
        self._hook("PostToolUseFailure", **agent, tool_use_id="c3", error=stop, is_interrupt="true")
        self._hook("PostToolUseFailure", **agent, tool_use_id="c4", is_interrupt=True)
        self._hook("PostToolUseFailure", **agent, tool_use_id="c1", error="HTTP 500")  # same call
        host = reliability.collect_host(self.engine.store, None, 0)
        stats = reliability.summarize(reliability.executions([], [], host))["host_worker"]
        self.assertEqual((stats["interrupted"], stats["failures"]), (2, 2))
        self.assertNotIn("by user", json.dumps(host))

    def _agent_reply(self, text, prompt, call="call-1"):
        self._hook(
            "PostToolUse",
            tool_name="Agent",
            tool_use_id=call,
            tool_input={"prompt": prompt},
            tool_response={"content": [{"type": "text", "text": text}]},
        )

    def test_claude_exact_unavailable_or_denied_reply_is_one_worker_outcome(self):
        ticket, rid = self._open("app.py")
        for _ in range(2):
            self._agent_reply("unavailable", f"Ticket {ticket}.")
        host = reliability.collect_host(self.engine.store, None, 0)
        self.assertEqual(len(host), 1)
        self.assertEqual(shadow.counts(self.engine.store, 0), {self.turn: 1})
        stats = reliability.summarize(reliability.executions([], [], host))["host_worker"]
        self.assertEqual((stats["failures"], stats["interrupted"]), (1, 0))
        self.assertIn("native_finished", self._row(rid))
        self.assertNotIn("call-1", json.dumps(host))
        self.assertNotIn(ticket, json.dumps(host))
        second, _ = self._open("app.py")
        self._agent_reply("denied", f"Ticket {second}.", "call-2")
        host = reliability.collect_host(self.engine.store, None, 0)
        stats = reliability.summarize(reliability.executions([], [], host))["host_worker"]
        self.assertEqual((stats["failures"], stats["interrupted"]), (1, 1))

    def test_claude_worker_outcome_uses_only_explicit_host_counters(self):
        for n, tokens in enumerate((0, 47, True, -3, None)):
            ticket = self.engine.prepare("app.py", f"Change f {n}.", "fix", self.handle)["ticket"]
            self._hook(
                "PostToolUse",
                tool_name="Agent",
                tool_use_id=f"call-{n}",
                tool_input={"prompt": f"Ticket {ticket}."},
                tool_response={
                    "content": [{"type": "text", "text": "unavailable"}],
                    "totalTokens": tokens,
                },
            )
        host = reliability.collect_host(self.engine.store, None, 0)
        rows = reliability.executions([], [], host)
        self.assertEqual(len(rows), 5)
        self.assertEqual(
            reliability.summarize(rows)["host_worker"]["non_success_tokens"],
            {"claude_host": {"attempts": 2, "tokens": 47}},
        )

    def test_claude_refusal_ignores_near_matches_and_ordinary_agents(self):
        ticket, _ = self._open("app.py")
        for text in ("Unavailable", "unavailable.", "denied ", "not denied"):
            self._agent_reply(text, f"Ticket {ticket}.")
        self._agent_reply("unavailable", "An ordinary job.", "call-3")
        self._agent_reply("denied", "Ordinary", "call-4")
        self.assertEqual(reliability.collect_host(self.engine.store, None, 0), {})

        self._agent_reply("unavailable", f"Ticket {'0' * 32}.", "call-5")
        reliability.worker_outcome(self.folder, digest("another"), ticket, "call-6", "unavailable")
        self.assertEqual(reliability.collect_host(self.engine.store, None, 0), {})

    def test_unavailable_reply_does_not_count_a_delivered_proposal_as_missing(self):
        ticket, rid = self._open("app.py")
        self._submit(rid)
        self._agent_reply("unavailable", f"Ticket {ticket}.")
        self.assertFalse(reliability.collect_host(self.engine.store, None, 0))

    def test_worker_receipt_respects_ticket_rotation_and_recovery(self):
        first, rid = self._open("app.py")
        self._agent_reply("unavailable", f"Ticket {first}.")
        self.assertIn("native_finished", self._row(rid))
        retry = self.engine.recover(first)["ticket"]
        self.assertNotIn("native_finished", self._row(rid))
        self.assertEqual(self.worker.worker(retry)["pair"], rid)
        self._agent_reply("unavailable", f"Ticket {first}.")
        self.assertNotIn("native_finished", self._row(rid))
        cli_pairs.run(self.folder, rid)
        self._agent_reply("denied", f"Ticket {retry}.", "call-2")
        obs = cli_pairs.observation(self._row(rid))
        self.assertEqual(shadow_review.handoffs([obs])["candidate_pending_native"], 0)
        events = reliability.executions(
            [], [obs], reliability.collect_host(self.engine.store, None, 0)
        )
        self.assertCountEqual([e["group"] for e in events], ["delivery", "interrupted", "success"])
        self.assertTrue(all(e["pair_id"] == rid[:12] for e in events))
        self.assertEqual(len(self._spawned(rid)), 1)

    def test_claude_interrupted_bash_is_not_a_failed_check(self):
        rid = self._adopt_for_followup()
        self._hook("UserPromptSubmit", prompt="Change f in app.py and verify tests")
        check = {"tool_name": "Bash", "tool_input": {"command": "pytest"}, "error": "Exit code 130"}
        self._hook("PostToolUseFailure", **check, is_interrupt=True)
        self.assertNotIn("later_validation", self._row(rid))
        self._hook("PostToolUseFailure", **check)
        self.assertEqual(self._row(rid)["later_validation"], "fail")

    def test_claude_powershell_has_the_same_single_discovery_hint_as_read(self):
        self._hook("UserPromptSubmit", prompt="Review app.py for regressions and propose a fix.")
        hint = self._hook("PostToolUse", tool_name="PowerShell", tool_input={"command": "private"})
        self.assertIn("sg_prepare", str(hint))
        self.assertNotIn("private", str(hint))
        self.assertEqual(self._hook("PostToolUse", tool_name="Read"), {})

    def test_codex_failure_receipts_follow_the_attempt_and_ignore_ordinary_replies(self):
        self.cfg["client"] = "codex"
        ticket, rid = self._open("app.py")

        def spawn(ticket, child):
            self._hook(
                "PostToolUse",
                tool_name="spawn_agent",
                tool_input={"message": f"Ticket {ticket}."},
                tool_response={"agent_id": child},
            )

        def wait(child, reply):
            self._hook(
                "PostToolUse",
                tool_name="wait_agent",
                tool_response={"status": {child: {"completed": reply}}},
            )

        spawn(ticket, "first")
        wait("ordinary", "denied")
        wait("first", "unavailable.")
        self.assertFalse(reliability.collect_host(self.engine.store, None, 0))
        wait("first", "unavailable")
        self.assertIn("native_finished", self._row(rid))
        retry = self.engine.recover(ticket)["ticket"]
        wait("first", "unavailable")
        self.assertNotIn("native_finished", self._row(rid))
        spawn(retry, "second")
        self.assertEqual(self.worker.worker(retry)["pair"], rid)
        cli_pairs.run(self.folder, rid)
        for _ in range(2):
            wait("second", "denied")
        obs = cli_pairs.observation(self._row(rid))
        self.assertEqual(shadow_review.handoffs([obs])["candidate_pending_native"], 0)
        host = reliability.collect_host(self.engine.store, None, 0)
        self.assertCountEqual([r["status"] for r in host.values()], ["unavailable", "interrupted"])
        self.assertNotIn("second", json.dumps(host))
        self.assertNotIn(ticket, json.dumps(host))
        self.assertEqual(len(self._spawned(rid)), 1)

    def test_late_failures_only_follow_the_original_tickets(self):
        self.cfg["client"] = "codex"
        first, rid = self._open("app.py")
        second, sibling = self._open("app.py")
        result = {"status": {"one": {"errored": "HTTP 400 unsupported_model"}}}
        self._hook("PostToolUse", tool_name="wait_agent", tool_response=result)
        for ticket, child in [(first, "one"), (second, "two")]:
            self._hook(
                "PostToolUse",
                tool_name="spawn_agent",
                tool_input={"message": f"Ticket {ticket}."},
                tool_response={"agent_id": child},
            )
        continuous.invalidate(self.folder, "sid-1")
        result["status"]["two"] = {"errored": "HTTP 400 unsupported_input_item"}
        result["status"]["unrelated"] = {"errored": "HTTP 429"}
        self._hook("PostToolUse", tool_name="wait_agent", tool_response=result)
        host = reliability.collect_host(self.engine.store, None, 0)
        rows = reliability.executions([self._row(sibling), self._row(rid)], [], host)
        self.assertEqual(len(host), 2)
        self.assertEqual(
            {r["pair_id"]: r["reason"] for r in rows if r["actor"] == "host_worker"},
            {rid[:12]: "unsupported_model", sibling[:12]: "unsupported_parameter"},
        )

    def test_recovered_claude_failure_belongs_to_its_pair_once(self):
        ticket, rid = self._open("app.py")
        cli_pairs.run(self.folder, rid)
        for _ in range(2):
            self._hook(
                "PostToolUseFailure",
                tool_name="Agent",
                tool_use_id="private-call",
                tool_input={"prompt": f"Ticket {ticket}."},
                error="HTTP 400 unsupported_model private-echo retried 3 times",
            )
        self.assertEqual(self.engine.recover(ticket)["pair"], rid)
        host = reliability.collect_host(self.engine.store, None, 0)
        row = self._row(rid)
        events = reliability.executions([row], [cli_pairs.observation(row)], host)
        self.assertEqual(len(events), 2)
        native = next(e for e in events if e["actor"] == "native")
        self.assertEqual(native["pair_id"], rid[:12])
        self.assertEqual(native["group"], "compatibility")
        self.assertEqual(native["reason"], "unsupported_model")
        self.assertEqual(native["retries"], 3)
        self.assertIsNone(native["ms"])
        self.assertGreaterEqual(native["before_recovery_ms"], 0)
        self.assertEqual(shadow.counts(self.engine.store, 0), {self.turn: 1})
        for secret in ("private-call", "private-echo", ticket):
            self.assertNotIn(secret, json.dumps([host, events]))

    def _failed_rollout(self, agent):
        sessions = self.root.parent / "sessions"
        sessions.mkdir(exist_ok=True)
        parent = sessions / "rollout-2025-01-01T00-00-00-sid-1.jsonl"
        parent.touch()
        usage = {"input_tokens": 120, "output_tokens": 30}
        items = [
            ("session_meta", {"id": agent, "session_id": "sid-1", "parent_thread_id": "sid-1"}),
            ("event_msg", {"type": "task_started", "turn_id": "w1"}),
            (
                "token_usage_record",
                {
                    "turn_id": "w1",
                    "thread_id": agent,
                    "session_id": "sid-1",
                    "usage": usage,
                    "turn_token_usage": dict(usage, total_tokens=150),
                },
            ),
        ]
        (sessions / f"rollout-2025-01-01T00-00-01-{agent}.jsonl").write_text(
            "".join(json.dumps({"type": k, "payload": p}) + "\n" for k, p in items)
        )
        return parent

    def test_codex_failed_first_attempt_and_successful_retry_have_same_pair(self):
        self.cfg["client"] = "codex"
        t = self.engine.prepare("app.py", "Change f.", "fix", self.handle)["ticket"]
        agent = "0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
        self._hook(
            "PostToolUse",
            tool_name="spawn_agent",
            tool_input={"message": f"Ticket {t}."},
            tool_response=json.dumps({"agent_id": agent}),
        )
        parent = self._failed_rollout(agent)
        with mock.patch.object(os, "environ", {**os.environ, "CODEX_HOME": str(self.root.parent)}):
            rollout = next(parent.parent.glob(f"*-{agent}.jsonl"))
            initial = rollout.read_text()
            for attempt in range(3):
                if attempt == 1:
                    late = json.loads(initial.splitlines()[-1])
                    late["payload"].update(
                        usage={"input_tokens": 10, "output_tokens": 5},
                        turn_token_usage={
                            "input_tokens": 130,
                            "output_tokens": 35,
                            "total_tokens": 165,
                        },
                    )
                    rollout.write_text(initial + json.dumps(late) + "\n")
                if attempt == 2:
                    rollout.write_text(initial)
                self._hook(
                    "PostToolUse",
                    tool_name="wait_agent",
                    transcript_path=str(parent),
                    tool_response={
                        "status": {agent: {"errored": "HTTP 400 unsupported_input_item"}}
                    },
                )
        ticket = self.engine.recover(t)["ticket"]
        rid = self.worker.worker(ticket)["pair"]
        self._submit(rid)
        host = reliability.collect_host(self.engine.store, None, 0)
        events = reliability.executions([self._row(rid)], [], host)
        (failed,) = [e for e in events if e["actor"] == "host_worker"]
        self.assertEqual((failed["pair_id"], failed["parameter"]), (rid[:12], "input"))
        self.assertEqual((failed["observed_tokens"], failed["token_source"]), (165, "codex_turn"))
        self.assertNotIn("host_total_tokens", self._row(rid)["a"])
        self.assertNotIn(str(parent), json.dumps(host))
        (native,) = [e for e in events if e["actor"] == "native"]
        self.assertEqual((native["status"], native["redispatches"]), ("ok", 1))
        self.assertNotIn(agent, json.dumps([events, host]))

    def test_worker_failure_is_content_free_and_deduplicated(self):
        message = "unsupported_reasoning_context secret-fragment"
        event = {"tool_response": json.dumps({"status": {"worker": {"errored": message}}})}
        for _ in range(2):
            reliability.cli_failure(self.folder, digest("sid-1"), event)
        host = reliability.collect_host(self.engine.store, None, 0)
        self.assertEqual(len(host), 1)
        self.assertNotIn("secret-fragment", json.dumps(host))
        result = reliability.executions([], [], host)[0]
        self.assertEqual(
            (result["group"], result["parameter"]), ("compatibility", "reasoning.context")
        )

    def test_agent_usage_requires_same_session_ticket_and_pair(self):
        result = self.engine.prepare("app.py", "Change f.", "fix", self.handle)
        rid = self.worker.worker(result["ticket"])["pair"]
        self._submit(rid)
        event = {
            "tool_input": {"prompt": result["worker_message"]},
            "tool_response": {"content": [{"type": "text", "text": rid}], "totalTokens": 1234},
        }
        hosts._agent_result(self.folder, digest("another"), event)
        self.assertNotIn("host_reported_tokens", self._row(rid)["a"])
        hosts._agent_result(self.folder, digest("sid-1"), event)
        self.assertEqual(self._row(rid)["a"]["host_reported_tokens"], 1234)
        self.assertNotIn("host_total_tokens", self._row(rid)["a"])

    def test_legacy_host_counter_does_not_enter_aggregate_usage(self):
        rid, _ = self._begin()
        self._submit(rid)
        with self.engine.store.edit(rid) as row:
            row["a"]["host_total_tokens"] = 42
        [row], _ = self.engine.store.metrics()
        self.assertNotIn("host_total_tokens", row["a"])
        self.assertEqual(row["a"]["host_reported_tokens"], 42)
        self.assertIsNone(
            shadow_review.summary([cli_pairs.observation(row)])["by_arm"]["a"]["total_tokens"]
        )


if __name__ == "__main__":
    unittest.main()
