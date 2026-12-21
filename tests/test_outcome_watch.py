import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from shadowgauge import outcome_watch as ow
from shadowgauge.outcomes import Work


def work(**kw):
    w = Work("k1", "fix bug in src/a.py", 100.0)
    for k, v in kw.items():
        setattr(w, k, v)
    return w


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)


class DelegatedTest(Base):
    def make_db(self, rows, tables=("units", "shadows")):
        db = sqlite3.connect(self.dir / "metrics.sqlite")
        if "units" in tables:
            db.execute("CREATE TABLE units(id TEXT, session TEXT, ts REAL, data TEXT)")
        if "shadows" in tables:
            db.execute("CREATE TABLE shadows(id TEXT, data TEXT)")
        for key, ts, item, proof in rows:
            db.execute("INSERT INTO units VALUES (?,?,?,?)", (key, "tok", ts, json.dumps(item)))
            db.execute("INSERT INTO shadows VALUES (?,?)", (key, json.dumps(proof)))
        db.commit()
        db.close()

    def item(self, **kw):
        d = {
            "source": "delegate",
            "child": "c1",
            "tree": "",
            "a": {"answer": "x"},
            "b": {"answer": "y"},
            "base": {"src/a.py": "old"},
            "receipt": "r1",
        }
        d.update(kw)
        return d

    def proof(self, **kw):
        d = {"comparable": True, "parity": True}
        d.update(kw)
        return d

    def unit(self, **kw):
        return work(delegates={"c1"}, started=100.0, ended=200.0, **kw)

    def test_delegate_names_a_preexisting_document_outside_git_inventory(self):
        path = self.dir / ".planning" / "design.md"
        path.parent.mkdir()
        path.write_text("original", encoding="utf-8")
        name = ".planning/design.md"
        cfg = {"root": str(self.dir), "paired": True, "all_tasks": True, "allow": ["*"]}
        self.make_db([("u1", 150.0, self.item(base={name: "original"}), self.proof())])

        def lookup(scope=None, listed=(), profile=cfg):
            inventory = ow.Inventory({}, listed, scope)
            return ow.delegated(self.dir, "tok", "", self.unit(), inventory, cfg=profile)

        self.assertIsNone(lookup())  # The live file is newer than the request.
        os.utime(path, (90, 90))
        self.assertIsNotNone(lookup())
        self.assertIsNone(lookup(scope="src"))
        self.assertIsNone(lookup(listed=[name]))
        self.assertIsNone(lookup(profile=dict(cfg, all_tasks=False)))
        path.write_text("different", encoding="utf-8")
        os.utime(path, (90, 90))
        self.assertIsNone(lookup())

    def test_genuine_pair(self):
        self.make_db([("u1", 150.0, self.item(), self.proof())])
        got = ow.delegated(self.dir, "tok", "", self.unit(receipts={"r1"}), {"src/a.py": "old"})
        self.assertEqual(got[0], "u1")
        self.assertEqual(got[1]["child"], "c1")

    def test_missing_file_or_tables(self):
        self.assertIsNone(ow.delegated(self.dir, "tok", "", self.unit(), {}))
        self.make_db([], tables=("units",))
        self.assertIsNone(ow.delegated(self.dir, "tok", "", self.unit(), {}))

    def test_self_contained_answer_needs_no_checkout_files(self):
        self.make_db([("u1", 150.0, self.item(base={}), self.proof())])
        hit = ow.delegated(self.dir, "tok", "linked", self.unit(), {})
        self.assertEqual(hit[0], "u1")

    def test_worker_can_name_a_new_file_after_the_start(self):
        path = "src/new.py"
        item = self.item(base={path: None}, a={"files": {path: "x"}}, b={"files": {path: "y"}})
        self.make_db([("u1", 150.0, item, self.proof())])
        for inventory, expected in (
            (ow.Inventory({}, [], Path("src")), True),
            (ow.Inventory({}, [path], Path("src")), False),
            (ow.Inventory({}, [], Path("other")), False),
            ({}, False),
        ):
            hit = ow.delegated(self.dir, "tok", "", self.unit(), inventory)
            self.assertEqual(bool(hit), expected)
        for name in ("src/../other.py", "/src/new.py", "src//a.py", "src/./a.py"):
            self.assertFalse(ow.Inventory({}, [], Path("src")).allows_new(name))

    def test_rejections(self):
        cases = [
            (self.item(source="parent"), self.proof()),
            (self.item(mounts=["m"]), self.proof()),
            (self.item(base={"src/a.py": "edited"}), self.proof()),
            (self.item(), self.proof(parity=False)),
            (self.item(), self.proof(attribution_uncertain=True)),
            (self.item(receipt="other"), self.proof()),
        ]
        for item, proof in cases:
            with self.subTest(item=item, proof=proof):
                (self.dir / "metrics.sqlite").unlink(missing_ok=True)
                self.make_db([("u1", 150.0, item, proof)])
                self.assertIsNone(
                    ow.delegated(
                        self.dir, "tok", "", self.unit(receipts={"r1"}), {"src/a.py": "old"}
                    )
                )

    def test_outside_window_or_ambiguous(self):
        self.make_db([("u1", 50.0, self.item(), self.proof())])
        self.assertIsNone(ow.delegated(self.dir, "tok", "", self.unit(), {"src/a.py": "old"}))
        (self.dir / "metrics.sqlite").unlink()
        self.make_db(
            [("u1", 150.0, self.item(), self.proof()), ("u2", 160.0, self.item(), self.proof())]
        )
        self.assertIsNone(ow.delegated(self.dir, "tok", "", self.unit(), {"src/a.py": "old"}))

    def test_requires_single_delegate(self):
        self.make_db([("u1", 150.0, self.item(), self.proof())])
        w = work(delegates={"c1", "c2"}, ended=200.0)
        self.assertIsNone(ow.delegated(self.dir, "tok", "", w, {"src/a.py": "old"}))


class PrepareTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {"b": {"url": "http://planner.invalid", "model": "m"}}
        self.initial = {"src/a.py": "print(1)\n", "src/b.py": "x = 2\n"}

    def call(self, plan, task="fix src/a.py", active=lambda: True, cfg=None):
        with (
            mock.patch.object(ow, "structured", return_value=(plan, {"status": "ok"})) as s,
            mock.patch.object(ow, "safe", return_value=True),
        ):
            return ow.prepare(cfg or self.cfg, task, self.initial, active), s

    def test_original_tests_require_an_explicit_boolean(self):
        plan = {"products": {"fix": "works"}, "paths": [], "context_missing": False}
        for value in (True, False, "yes", None):
            (row, _, _), _ = self.call(dict(plan, check_unittest=value))
            self.assertEqual(bool(row.get("check_unittest")), value is True)

    def test_planned_includes_named_files(self):
        (row, goals, base), s = self.call(
            {"products": {"fix": "works"}, "paths": ["src/b.py"], "context_missing": False}
        )
        self.assertEqual(row["status"], "planned")
        self.assertEqual(goals, ["fix — works"])
        self.assertEqual(set(base), {"src/a.py", "src/b.py"})
        self.assertEqual(s.call_args.args[2]["inventory"], ["src/a.py", "src/b.py"])

    def test_named_files_do_not_add_unrelated_substrings(self):
        self.initial.update({"a.py": "other", "data.py": "chosen", "LICENSE": "terms"})
        plan = {"products": {"fix": "works"}, "paths": [], "context_missing": False}
        for task in ("Fix data.py and check LICENSE.", "修复./data.py并检查LICENSE。"):
            (_, _, base), _ = self.call(plan, task=task)
            self.assertEqual(base, {"data.py": "chosen", "LICENSE": "terms"})

    def test_revision_requires_an_explicit_quote_and_one_prior_goal(self):
        prior = ("hashed_ref", "Release times for two requests")
        task = "Redo those times with one slot"
        plan = {"products": {"times": "all releases"}, "paths": [], "context_missing": False}
        for quote, previous, expected in (
            ("Redo those times", prior, True),
            ("guess", prior, False),
            ("Redo those times", None, False),
            ("  ", prior, False),
        ):
            with (
                self.subTest(quote=quote, prior=previous),
                mock.patch.object(
                    ow,
                    "structured",
                    return_value=(dict(plan, revision_quote=quote), {"status": "ok"}),
                ) as send,
            ):
                row, _, _ = ow.prepare(self.cfg, task, self.initial, lambda: True, previous)
                self.assertEqual("revises" in row, expected)
                self.assertEqual("previous_goal" in send.call_args.args[2], bool(previous))
                self.assertNotIn(task, json.dumps(row))
                self.assertNotIn(prior[1], json.dumps(row))
                self.assertNotIn("Redo those times", json.dumps(row))
                send.assert_called_once()

    def test_audit_separates_independent_products_only(self):
        plan = {
            "products": {"table": "costs", "decision": "feasibility"},
            "paths": [],
            "context_missing": False,
        }
        for verdict, count in ((True, 2), (False, 1), (None, 1)):
            with (
                self.subTest(verdict=verdict),
                mock.patch.object(
                    ow,
                    "structured",
                    side_effect=[(plan, {}), ({"independent": verdict}, {"ms": 2})],
                ) as ask,
            ):
                row, goals, _ = ow.prepare(self.cfg, "Review the plan", self.initial, lambda: True)
                self.assertEqual(len(goals), count)
                self.assertEqual(len(row["goals"]), count)
                self.assertEqual(row["boundary_check"], {"ms": 2})
                self.assertEqual(set(ask.call_args.args[2]), {"request", "products"})
                self.assertIn("costs", goals[0])
                self.assertIn("feasibility", goals[-1])

    def test_invalid_plan(self):
        for plan in (
            {},
            {"products": {}, "paths": [], "context_missing": False},
            {"products": {"fix": "g"}, "paths": ["nope.py"], "context_missing": False},
            {"products": {"fix": "g"}, "paths": [], "context_missing": "no"},
        ):
            with self.subTest(plan=plan):
                (row, goals, base), _ = self.call(plan)
                self.assertEqual((row["status"], goals, base), ("unresolved_plan", [], {}))

    def test_context_missing_and_budget(self):
        plan = {"products": {"fix": "g"}, "paths": [], "context_missing": True}
        self.assertEqual(self.call(plan)[0][0]["status"], "context_missing")
        plan["context_missing"] = False
        row = self.call(plan, cfg={**self.cfg, "max_source_bytes": 3})[0][0]
        self.assertEqual(row["status"], "source_budget")

    def test_paused_and_sensitive_skip_network(self):
        (row, _, _), s = self.call({}, active=lambda: False)
        self.assertEqual(row["status"], "paused")
        s.assert_not_called()
        (row, _, _), s = self.call({}, task="")
        self.assertEqual(row["status"], "sensitive")
        s.assert_not_called()


class DeliveryTest(Base):
    def setUp(self):
        super().setUp()
        (self.dir / "src").mkdir()
        self.file = self.dir / "src" / "a.py"
        self.file.write_text("old\n")
        self.cfg = {"root": str(self.dir)}
        self.base = {"src/a.py": "old\n"}

    def snap(self, cfg, paths, partial=False):
        return {p: (self.dir / p).read_text() if (self.dir / p).exists() else None for p in paths}

    def edit(self, text, mtime):
        self.file.write_text(text)
        os.utime(self.file, (mtime, mtime))

    def test_actual_change(self):
        now = time.time()
        self.edit("new\n", now)
        w = work(started=now - 10, ended=now + 10, edits={"src/a.py"}, answer="done")
        with mock.patch.object(ow, "snapshot", side_effect=self.snap):
            gap, native = ow.delivery(self.cfg, w, self.base)
        self.assertEqual(gap, "")
        self.assertEqual(native, {"answer": "done", "files": {"src/a.py": "new\n"}})

    def test_fresh_paths_can_be_created_independently(self):
        inventory = ow.Inventory(self.base, self.base, Path("src"))
        now = time.time()
        (self.dir / "src/new.py").write_text("native")
        w = work(started=now - 1, ended=now + 1, edits={"src/new.py"})
        with mock.patch.object(ow, "snapshot", side_effect=self.snap):
            gap, native = ow.delivery(self.cfg, w, {}, inventory)
        self.assertFalse(gap)
        self.assertEqual(native["files"], {"src/new.py": "native"})
        base = {}

        def generate(service, payload):
            self.assertNotIn("new.py", json.dumps(payload))
            self.assertEqual(payload["available_paths"], ["src/a.py"])
            return {
                "content": {
                    "action": "finish",
                    "files": {
                        "src/b.py": "other",
                        "src/a.py": "unread",
                        "../bad": "bad",
                        ".env": "private",
                    },
                }
            }

        ow.reader(self.cfg, base, inventory, generate)({}, {"response_contract": ""})
        self.assertEqual(base, {"src/b.py": None})
        self.assertEqual(inventory, self.base)

    def test_answer_only(self):
        w = work(ended=time.time(), answer="explanation")
        with mock.patch.object(ow, "snapshot", side_effect=self.snap):
            self.assertEqual(
                ow.delivery(self.cfg, w, self.base), ("", {"answer": "explanation", "files": {}})
            )

    def test_root_search_excludes_only_intact_generated_hooks(self):
        from shadowgauge.integrations import sha

        name = ".vscode/mcp.json"
        path = self.dir / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"generated")
        cfg = {**self.cfg, "manifest": {name: {"hash": sha(b"generated"), "backup": None}}}
        with (
            mock.patch.object(ow, "_tracked", return_value=[name]),
            mock.patch.object(ow, "snapshot", return_value={}),
        ):
            inventory = ow.freeze(cfg, None)
            self.assertTrue(inventory.covers_directory("."))
            self.assertNotIn(name, inventory)
            self.assertFalse(inventory.allows_new(name))
            cfg["manifest"][name]["backup"] = "user-config"
            self.assertFalse(ow.freeze(cfg, None).covers_directory("."))
            cfg["manifest"][name]["backup"] = None
            path.write_bytes(b"modified")
            self.assertFalse(ow.freeze(cfg, None).covers_directory("."))

    def test_directory_search_uses_only_complete_unchanged_inventory(self):
        inventory = ow.Inventory(self.base, self.base, Path("src"))
        w = work(ended=time.time(), answer="review")
        w.observe({"toolName": "grep", "arguments": {"paths": str(self.dir / "src")}})
        w.observe({"toolName": "glob", "arguments": {"paths": ["src", "src/a.py"]}})
        w.observe({"toolName": "view", "arguments": {"path": "src"}})
        reply = {"status": "ok", "content": {"answer": "other"}}
        with (
            mock.patch.object(ow, "snapshot", side_effect=self.snap),
            mock.patch.object(ow, "freeze", return_value=inventory) as freeze,
            mock.patch.object(ow, "agent", return_value=reply),
            mock.patch.object(ow, "assess", return_value={"status": "paired"}) as judge,
        ):
            planned = ({"status": "planned"}, ["g"], {})
            row = ow.finish(self.cfg, w, planned, None, lambda: True, inventory)
            self.assertEqual(row["status"], "reviewed")
            self.assertEqual(judge.call_args.args[1]["available_paths"], ["src/a.py"])
            self.assertEqual(judge.call_args.args[2], self.base)
            changed = self.base | {"src/new.py": "unexpected"}
            freeze.return_value = ow.Inventory(changed, changed, Path("src"))
            self.assertEqual(ow.delivery(self.cfg, w, {}, inventory)[0], "drift")
            excluded = ow.Inventory(self.base, changed, Path("src"))
            self.assertEqual(ow.delivery(self.cfg, w, {}, excluded)[0], "missing_source")
            w.observe({"toolName": "grep", "arguments": {"path": "."}})
            self.assertEqual(ow.delivery(self.cfg, w, {}, inventory)[0], "missing_source")

    def test_shell_requires_an_attributed_edit_and_a_full_inventory_check(self):
        now = time.time()
        self.edit("new\n", now)
        active = work(started=now - 1, ended=now + 1, edits={"src/a.py"}, tools={"powershell"})
        after = {"src/a.py": "new\n"}
        scope = Path("src")
        inventory = ow.Inventory(self.base, self.base, scope)
        with (
            mock.patch.object(ow, "snapshot", side_effect=self.snap),
            mock.patch.object(ow, "freeze", return_value=after) as freeze,
        ):
            gap, content = ow.delivery(self.cfg, active, self.base, inventory)
            self.assertEqual((gap, content["files"]), ("", after))
            freeze.assert_called_once_with(self.cfg, scope)
            for change in ({"src/a.py": "later"}, {"src/hide.py": "untracked"}):
                freeze.return_value = after | change
                self.assertEqual(ow.delivery(self.cfg, active, self.base, inventory)[0], "drift")
            active.edits.clear()
            self.assertEqual(
                ow.delivery(self.cfg, active, self.base, inventory)[0], "unverified_tools"
            )

    def test_drift_outside_window_or_unlisted(self):
        now = time.time()
        self.edit("new\n", now - 1000)
        w = work(started=now - 10, ended=now + 10, edits={"src/a.py"})
        with mock.patch.object(ow, "snapshot", side_effect=self.snap):
            self.assertEqual(ow.delivery(self.cfg, w, self.base)[0], "drift")
            self.edit("new\n", now)
            self.assertEqual(
                ow.delivery(self.cfg, work(started=now - 10, ended=now + 10), self.base)[0], "drift"
            )

    def test_gaps(self):
        with mock.patch.object(ow, "snapshot", side_effect=self.snap):
            self.assertEqual(
                ow.delivery(self.cfg, work(gap="attachment"), self.base)[0], "attachment"
            )
            self.assertEqual(
                ow.delivery(self.cfg, work(adopted=True), self.base)[0], "existing_pair"
            )
            self.assertEqual(
                ow.delivery(self.cfg, work(reads={"src/z.py"}), self.base)[0], "missing_source"
            )
            self.assertEqual(
                ow.delivery(self.cfg, work(tools={"bash"}), self.base)[0], "unverified_tools"
            )
            self.assertEqual(ow.delivery(self.cfg, work(answer="x"), self.base)[0], "no_delivery")


class FinishTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {"root": "/nonexistent", "b": {"url": "http://b.invalid"}}
        self.base = {"src/a.py": "old\n"}

    def planned(self, status="planned"):
        return {"status": status, "planner": {}}, ["g1", "g2"], dict(self.base)

    def test_worker_finds_unopened_frozen_files_without_opening_them(self):
        inventory = ow.Inventory(
            {**self.base, "src/b.py": "x\nhit\n", "src/c.py": "hit too large\n"},
            [*self.base, "src/b.py", "src/c.py", "src/excluded.py"],
            Path("src"),
        )
        cfg = {**self.cfg, "max_source_bytes": 10, "unified": True}
        cfg["b"]["timeout"] = 10
        actions = iter(
            [
                {"action": "stage", "files": {"src/a.py": "hit\n"}},
                {"action": "search", "query": "hit"},
                {"action": "read", "paths": ["src/b.py"]},
                {"action": "finish", "files": {}},
            ]
        )

        def ask(service, payload):
            action = next(actions)
            if action["action"] == "read":
                self.assertEqual(
                    payload["history"][-1]["result"], {"src/a.py": [1], "src/b.py": [2]}
                )
                self.assertEqual(payload["sources"], self.base)
                self.assertNotIn("too large", repr(payload))
            if action["action"] == "finish":
                self.assertEqual(payload["sources"]["src/b.py"], "x\nhit\n")
            return {"status": "ok", "content": action}

        reader = ow.reader
        with (
            mock.patch.object(ow, "delivery", return_value=("", {"files": {"src/a.py": "x"}})),
            mock.patch.object(ow, "reader", side_effect=lambda *args: reader(*args, ask=ask)),
            mock.patch.object(ow, "assess", return_value={"status": "paired"}),
        ):
            row = ow.finish(cfg, work(ended=1), self.planned(), None, lambda: True, inventory)
        self.assertEqual(row["status"], "reviewed")
        self.assertEqual(row["candidate"]["calls"], 4)
        self.assertNotIn("hit", json.dumps(row))
        self.assertEqual(inventory["src/a.py"], "old\n")

    def test_background_route(self):
        native = {"answer": "", "files": {"src/a.py": "new\n"}}
        reply = {"status": "ok", "content": {"answer": "", "files": {"src/a.py": "alt\n"}}}
        with (
            mock.patch.object(ow, "delivery", return_value=("", native)),
            mock.patch.object(ow, "agent", return_value=reply) as ag,
            mock.patch.object(ow, "assess", return_value={"status": "paired"}) as asx,
        ):
            row = ow.finish(self.cfg, work(ended=1.0), self.planned(), None, lambda: True)
        self.assertEqual(row["status"], "reviewed")
        self.assertEqual(row["route"], "background")
        self.assertEqual(len(row["reviews"]), 2)
        self.assertEqual(ag.call_args.args[1], "fix bug in src/a.py")
        self.assertTrue(ag.call_args.args[0]["unified"])
        self.assertEqual(asx.call_args_list[0].args[1]["criterion"], "g1")

    def test_one_frozen_suite_for_all_criteria(self):
        plan = self.planned()
        plan[0]["check_unittest"] = True
        plan[2]["test_a.py"] = "original"
        checks = {"base": "fail", "a": "pass", "b": "fail"}
        native = {"files": {"src/a.py": "A"}}

        def submit(cfg, task, sources, *args, **kwargs):
            sources["test_more.py"] = "opened after planning"
            return {"status": "ok", "content": {"files": {"src/a.py": "B"}}}

        with (
            mock.patch.object(ow, "delivery", return_value=("", native)),
            mock.patch.object(ow, "agent", side_effect=submit),
            mock.patch.object(ow, "initial_checks", return_value=checks) as runner,
            mock.patch.object(ow, "assess", return_value={"status": "inconclusive"}) as judge,
        ):
            row = ow.finish(self.cfg, work(tools={"bash"}), plan, None, lambda: True)
        runner.assert_called_once()
        self.assertNotIn("test_more.py", runner.call_args.args[0])
        self.assertTrue(row["artifact_only"])
        self.assertEqual(row["initial_tests"], checks)
        self.assertEqual([c.kwargs["checks"] for c in judge.call_args_list], [checks, checks])

    def test_shell_artifact_is_labelled_without_disclosing_the_arm(self):
        with (
            mock.patch.object(ow, "delivery", return_value=("", {"files": {"x": "1"}})),
            mock.patch.object(
                ow, "agent", return_value={"status": "ok", "content": {"files": {"x": "2"}}}
            ),
            mock.patch.object(ow, "assess", return_value={"status": "paired"}) as judge,
        ):
            row = ow.finish(self.cfg, work(tools={"bash"}), self.planned(), None, lambda: True)
        self.assertTrue(row["artifact_only"])
        self.assertIn("unmatched", judge.call_args.args[1]["evidence"])
        self.assertNotIn("artifact_only", judge.call_args.args[3])

    def test_identical_proposals_keep_the_raw_choice_out_of_exclusive_vote_counts(self):
        from shadowgauge.outcomes import summary

        files = {"src/a.py": "same edit"}
        item = {"base": self.base, "task": "fix", "a": {"files": files}, "b": {"files": files}}
        proof = {"parent_vote": "a", "identical": True}
        unit = work(adopted=True, edits={"src/a.py"})
        with (
            mock.patch.object(ow, "snapshot", return_value=files) as read,
            mock.patch.object(ow, "assess", return_value={"status": "inconclusive"}),
        ):
            for current in (files, {"src/a.py": "further changes"}):
                read.return_value = current
                row = ow.finish(self.cfg, unit, self.planned(), ("key", item, proof), lambda: True)
                score = summary([dict(row, actor="mixed", started=1, ended=2)], 3)
                self.assertEqual(score["parent_votes"], {"same": 1})
                self.assertEqual(score["verified_choices"], {})
                self.assertEqual(proof["parent_vote"], "a")

    def test_later_edits_cannot_be_scored_as_the_original_pair(self):
        pair = (
            "key",
            {
                "base": self.base,
                "task": "fix",
                "a": {"files": {"src/a.py": "A"}},
                "b": {"files": {"src/a.py": "B"}},
            },
            {"parent_vote": "a", "verified": True},
        )
        with (
            mock.patch.object(ow, "snapshot", return_value={"src/a.py": "A"}) as read,
            mock.patch.object(ow, "assess", return_value={"status": "paired"}) as judge,
            mock.patch.object(ow, "agent") as worker,
        ):
            unit = work(adopted=True, edits={"src/a.py"})

            def run():
                return ow.finish(self.cfg, unit, self.planned(), pair, lambda: True)

            self.assertTrue(run()["verified"])
            read.return_value = {"src/a.py": "B"}
            switched = run()
            self.assertEqual(switched["status"], "reviewed")
            self.assertEqual(switched["parent_vote"], "a")
            self.assertEqual(switched["file_match"], "b")
            self.assertFalse(switched["verified"])
            from shadowgauge.outcomes import summary

            score = summary([dict(switched, actor="mixed", started=1, ended=2)], 3)
            self.assertEqual(score["verified_choices"], {})
            self.assertEqual(score["file_matches"], {"b": 1})
            judge.reset_mock()
            read.return_value = {"src/a.py": "parent revision"}
            row = run()
            self.assertEqual(row["status"], "diverged_delivery")
            self.assertEqual(row["parent_vote"], "a")
            self.assertNotIn("verified", row)
            unit.edits.add("another.py")
            read.reset_mock()
            self.assertEqual(run()["status"], "diverged_delivery")
            read.assert_not_called()
            judge.assert_not_called()
            worker.assert_not_called()
            unit.adopted = False
            # An explicit vote survives a missing final receipt.
            self.assertEqual(run()["status"], "diverged_delivery")
            pair[2].clear()
            with mock.patch.object(ow, "delivery", return_value=("drift", {})) as capture:
                self.assertEqual(run()["status"], "drift")
                capture.assert_called_once()

    def test_shell_writes_recheck_the_complete_proposal_after_early_readback(self):
        pair = (
            "key",
            {
                "base": self.base,
                "task": "fix",
                "a": {"files": {"src/a.py": "A"}},
                "b": {"files": {"src/a.py": "B"}},
            },
            {"parent_vote": "a", "verified": True, "selected": "a"},
        )
        initial = ow.Inventory(self.base, self.base, Path("src"))
        unit = work(adopted=True, tools={"powershell"})
        with (
            mock.patch.object(ow, "snapshot", return_value={"src/a.py": "B"}) as read,
            mock.patch.object(ow, "freeze", return_value={"src/a.py": "B"}) as freeze,
            mock.patch.object(ow, "assess", return_value={"status": "paired"}) as judge,
            mock.patch.object(ow, "agent") as worker,
        ):

            def run():
                return ow.finish(self.cfg, unit, self.planned(), pair, lambda: True, initial)

            switched = run()
            self.assertEqual((switched["parent_vote"], switched["file_match"]), ("a", "b"))
            self.assertFalse(switched["verified"])
            read.assert_called_once_with(self.cfg, ["src/a.py"], verification=True)
            judge.reset_mock()
            for change in ({"src/b.py": "new"}, {"src/a.py": "later"}):
                freeze.return_value = {"src/a.py": "B", **change}
                self.assertEqual(run()["status"], "diverged_delivery")
            judge.assert_not_called()
            worker.assert_not_called()

    def test_delegate_route(self):
        item = {"task": "brief", "base": self.base, "a": {"answer": "x"}, "b": {"answer": "y"}}
        proof = {"quality": 1, "a": {"model": "m"}, "delivery_ms": 17}
        with (
            mock.patch.object(ow, "agent") as ag,
            mock.patch.object(ow, "delivery") as dv,
            mock.patch.object(ow, "assess", return_value={"status": "paired"}) as asx,
        ):
            row = ow.finish(self.cfg, work(), self.planned(), ("u1", item, proof), lambda: True)
        ag.assert_not_called()
        dv.assert_not_called()
        self.assertEqual((row["route"], row["pair"], row["worker_model"]), ("delegate", "u1", "m"))
        self.assertEqual(row["delivery_ms"], 17)
        unit = work(copilot_usage={"premium_requests": 1}, delegate_usage={"calls": 2})
        self.assertEqual(ow.record(unit)["copilot_usage"], unit.copilot_usage)
        self.assertEqual(ow.record(unit)["delegate_usage"], unit.delegate_usage)
        self.assertEqual(asx.call_args.args[1]["delegated_brief"], "brief")

    def test_failures(self):
        with (
            mock.patch.object(ow, "delivery", return_value=("drift", {})),
            mock.patch.object(ow, "agent") as ag,
        ):
            self.assertEqual(
                ow.finish(self.cfg, work(), self.planned(), None, lambda: True)["status"], "drift"
            )
            ag.assert_not_called()
        with (
            mock.patch.object(ow, "delivery", return_value=("", {"answer": "a", "files": {}})),
            mock.patch.object(ow, "agent", return_value={"status": "timeout"}),
        ):
            self.assertEqual(
                ow.finish(self.cfg, work(), self.planned(), None, lambda: True)["status"],
                "candidate_failed",
            )
        with (
            mock.patch.object(ow, "delivery", return_value=("", {"files": {"x": "1"}})),
            mock.patch.object(
                ow, "agent", return_value={"status": "ok", "content": {"answer": "a"}}
            ),
            mock.patch.object(ow, "assess") as asx,
        ):
            self.assertEqual(
                ow.finish(self.cfg, work(), self.planned(), None, lambda: True)["status"],
                "missing_artifact",
            )
            asx.assert_not_called()

    def test_paused_and_unplanned(self):
        self.assertEqual(
            ow.finish(self.cfg, work(), self.planned(), None, lambda: False)["status"], "paused"
        )
        self.assertEqual(
            ow.finish(self.cfg, work(), self.planned("source_budget"), None, lambda: True)[
                "status"
            ],
            "source_budget",
        )
        self.assertEqual(
            ow.finish(self.cfg, work(gap="interrupted"), self.planned(), None, lambda: True)[
                "status"
            ],
            "interrupted",
        )


class ObserverTest(Base):
    def test_explicit_project_text_keeps_scope_and_drift_checks(self):
        import subprocess

        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        (self.dir / ".gitignore").write_text("notes/\n", encoding="utf8")
        (self.dir / "notes").mkdir()
        plan = self.dir / "notes/plan.md"
        plan.write_text("plan", encoding="utf8")
        (self.dir / "notes/other.md").write_text("other", encoding="utf8")
        cfg = {"root": str(self.dir), "paired": True, "all_tasks": True, "allow": ["*"]}
        query = "follow notes/plan.md"
        started = time.time() + 1
        initial = ow.start(cfg, query, None, started, {})
        self.assertEqual(initial["notes/plan.md"], "plan")
        self.assertNotIn("notes/other.md", initial)
        self.assertTrue(ow._scope_matches(cfg, initial, set(), {}))
        again = ow.start(cfg, query, None, started, initial)
        self.assertEqual(initial, again)
        for profile, scope in ((cfg, Path("src")), (dict(cfg, all_tasks=False), None)):
            self.assertNotIn("notes/plan.md", ow.start(profile, query, scope, started, {}))
        plan.write_text("changed", encoding="utf8")
        self.assertFalse(ow._scope_matches(cfg, initial, set(), {}))
        os.utime(plan, (started + 5, started + 5))
        raced = ow.start(cfg, query, None, started, initial)
        self.assertNotIn("notes/plan.md", raced)
        self.assertFalse(raced.allows_new("notes/plan.md"))
        plan.write_text("password = 'private-content-test'", encoding="utf8")
        hidden = ow.start(cfg, query, None, time.time() + 1, {})
        self.assertNotIn("notes/plan.md", hidden)
        self.assertFalse(hidden.allows_new("notes/plan.md"))
        plan.unlink()
        missing = ow.start(cfg, query, None, started, initial)
        self.assertNotIn("notes/plan.md", missing)
        self.assertFalse(missing.allows_new("notes/plan.md"))

    def test_enrollment_does_not_reuse_stale_bytes_from_a_previous_turn(self):
        (self.dir / "file.py").write_text("later", encoding="utf8")
        with mock.patch.object(
            ow, "freeze", return_value=ow.Inventory({"file.py": "later"}, ["file.py"], None)
        ):
            initial = ow.start(
                {"root": str(self.dir)}, "read file.py", None, 1, {"file.py": "earlier turn"}
            )
        self.assertEqual(initial, {})

    def test_steering_keeps_charges_but_never_an_obsolete_verdict(self):
        from concurrent.futures import Future

        from shadowgauge.outcomes import summary

        retiring = {}
        pending = Future()
        pending.set_running_or_notify_cancel()
        old = {
            "planner": {"input": 31},
            "status": "reviewing",
            "goals": ["old"],
            "revises": "prior",
        }
        row = ow.revise(work(ended=120), old, pending, retiring)
        ow.collect_usage(row, retiring)
        self.assertTrue(retiring)
        self.assertNotIn("revises", row)
        self.assertNotIn("goals", row)
        pending.set_result(
            dict(
                old,
                actual="obsolete",
                alternative="wrong",
                candidate={"input": 10},
                reviews=[{"status": "paired", "verdict": "a", "judge": {"input": 11}}],
            )
        )
        ow.collect_usage(row, retiring)
        ow.collect_usage(row, retiring)
        self.assertFalse(retiring)
        score = summary([row], 130)
        self.assertEqual(score["usage"]["planner"]["input"], 31)
        self.assertEqual(score["usage"]["candidate"]["input"], 10)
        self.assertEqual(score["usage"]["judge"]["input"], 11)
        self.assertEqual(score["coverage"]["all"]["paired"], 0)
        self.assertEqual(score["offline"], {})
        self.assertNotIn("obsolete", json.dumps(row))
        self.assertNotIn("verdict", json.dumps(row))

    def test_abandoned_plan_collects_only_usage(self):
        from concurrent.futures import Future

        plan = Future()
        plan.set_result(({"planner": {"input": 5}}, ["private goal"], {"a": "private text"}))
        retiring = {}
        row = ow.revise(work(), {}, plan, retiring)
        ow.collect_usage(row, retiring)
        self.assertEqual(row["prior_usage"], [("planner", {"input": 5})])
        self.assertNotIn("private", json.dumps(row))

    def test_shares_only_frozen_sources_and_deduplicates_restarts(self):
        import io
        from concurrent.futures import Future
        from contextlib import redirect_stdout
        from types import SimpleNamespace

        class Pool:
            def submit(self, fn, *args):
                result = Future()
                result.set_result(fn(*args))
                return result

            def shutdown(self, **kwargs):
                pass

        root = self.dir / "project"
        root.mkdir()
        folder = self.dir / "profile"
        folder.mkdir()
        sid = "21003234-8d30-4bb8-bcc8-c56c86fb2646"
        events = self.dir / ".copilot/session-state" / sid / "events.jsonl"
        events.parent.mkdir(parents=True)

        def emit(kind, sec, **data):
            with events.open("a", encoding="utf8") as out:
                out.write(
                    json.dumps(
                        {
                            "type": kind,
                            "data": data,
                            "id": str(sec),
                            "timestamp": f"2025-01-01T00:00:{sec:02d}Z",
                        }
                    )
                    + "\n"
                )

        emit("session.start", 1, sessionId=sid, context={"cwd": str(root)})
        emit(
            "user.message",
            2,
            delivery="idle",
            content="Review a.py",
            parentAgentTaskId="also-on-parent",
        )
        hidden = "NEVER-SHARE-REASONING"
        actual = "ACTUAL-FINAL-DELIVERY"
        step = 0

        def tick(_):
            nonlocal step
            step += 1
            if step == 1:
                emit(
                    "assistant.message", 3, content=actual, apiCallId="native", reasoningText=hidden
                )
                emit("session.usage_checkpoint", 4)
            if step >= 3:
                raise KeyboardInterrupt

        args = SimpleNamespace(
            session=sid, watch=True, send=True, since=None, checkout=root, scope=None
        )
        cfg = {"root": str(root), "allow": ["*"], "b": {"model": "b"}}
        src = {"a.py": "original"}
        (root / "a.py").write_text("original", encoding="utf8")
        out = io.StringIO()
        with (
            mock.patch.object(Path, "home", return_value=self.dir),
            mock.patch.object(ow, "_profile", return_value=cfg),
            mock.patch.object(ow, "ThreadPoolExecutor", Pool),
            mock.patch.object(ow, "freeze", return_value=src),
            mock.patch.object(ow, "start", return_value=src),
            mock.patch.object(ow, "time", SimpleNamespace(time=lambda: 100, sleep=tick)),
            mock.patch.object(
                ow,
                "structured",
                return_value=(
                    {
                        "products": {"review": "must be substantiated"},
                        "paths": ["a.py"],
                        "context_missing": False,
                    },
                    {"status": "ok"},
                ),
            ) as planner,
            mock.patch.object(
                ow,
                "agent",
                return_value={"status": "ok", "content": {"answer": "OTHER-DELIVERY", "files": {}}},
            ) as candidate,
            mock.patch.object(
                ow, "assess", return_value={"status": "paired", "verdict": "b"}
            ) as judge,
            redirect_stdout(out),
        ):
            for _ in range(2):
                with self.assertRaises(KeyboardInterrupt):
                    ow.run(args, folder, root)
        db = sqlite3.connect(folder / "outcomes.sqlite")
        self.addCleanup(db.close)
        [(raw,)] = db.execute("SELECT row FROM outcomes")
        self.assertEqual(json.loads(raw)["status"], "reviewed")
        candidate.assert_called_once()
        judge.assert_called_once()
        self.assertEqual(candidate.call_args.args[1:3], ("Review a.py", src))
        self.assertNotIn(actual, repr((candidate.call_args, planner.call_args)))
        self.assertNotIn(hidden, repr(judge.call_args))
        for value in (actual, hidden, "OTHER-DELIVERY", "original", "Review a.py"):
            self.assertNotIn(value, raw + out.getvalue())
        self.assertEqual((root / "a.py").read_bytes(), b"original")

    def test_reader_can_only_open_frozen_inventory(self):
        base = {"one.py": "start"}

        def ask(service, payload):
            self.assertEqual(payload["available_paths"], ["two.py"])
            return {"content": {"action": "read", "paths": ["two.py", "absent.py"]}}

        reader = ow.reader({}, base, dict(base, **{"two.py": "old bytes"}), ask)
        reader({}, {"response_contract": "test"})
        self.assertEqual(base, {"one.py": "start", "two.py": "old bytes"})


if __name__ == "__main__":
    unittest.main()
