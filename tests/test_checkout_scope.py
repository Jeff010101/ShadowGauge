import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from shadowgauge import handoff
from shadowgauge.checkouts import Checkouts
from shadowgauge.continuous import _init, on_event
from shadowgauge.core import Store, digest
from shadowgauge.shadow import _claim, records
from shadowgauge.shadow_agent import CONTRACT


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = home / "main"
        self.link = home / "other checkout"
        self.root.mkdir()
        self.link.mkdir()
        self.main = self.root / "a.py"
        self.other = self.link / "a.py"
        self.main.write_text("main", encoding="utf8")
        self.other.write_text("linked", encoding="utf8")
        self.store = Store(home / "profile")
        self.folder = self.store.folder
        self.cfg = {
            "root": str(self.root),
            "unified": True,
            "paired": True,
            "allow": ["*.py"],
            "include_worktrees": True,
            "backup": "install",
            "limit": 0,
        }
        self.sid = "test"
        self.session = digest(self.sid)
        with self.store.db() as db:
            _init(db)
            db.execute("INSERT INTO nudges VALUES('tag',?,'eligible',0)", (time.time() - 1,))
            db.execute("INSERT INTO pair_sessions VALUES(?,'test','tag',NULL,0)", (self.session,))
        self.registry = self.enterContext(
            patch("shadowgauge.observe._linked_worktrees", return_value=(self.link,))
        )
        self.common = self.enterContext(
            patch("shadowgauge.checkouts._common", return_value=self.root / ".git")
        )
        events = home / "events.jsonl"
        events.touch()
        self.enterContext(patch.object(handoff, "_session", return_value=events))
        self.enterContext(patch.object(handoff, "_request", return_value="Edit the module"))
        self.spawn = self.enterContext(patch("shadowgauge.shadow.spawn"))

    def edit(self, target):
        handoff.capture(
            self.folder,
            self.cfg,
            self.session,
            {"sessionId": self.sid, "toolName": "edit", "toolArgs": {"path": str(target)}},
        )

    def checkpoint(self):
        handoff.checkpoint(self.folder, self.cfg, self.session)

    def enroll(
        self,
        paths,
        guard="No external actions. No network access and no writes. No external assets.",
    ):
        args = {
            "agent_type": "sg-developer",
            "prompt": "Update the function. "
            + guard
            + "\nSG_FILES "
            + json.dumps([str(p) for p in paths]),
        }
        with patch.object(handoff, "_call", return_value=("call", "parent")):
            return handoff.enroll(self.folder, self.cfg, self.session, args)

    def test_direct_edits_split_same_name_and_keep_first_base(self):
        self.edit(self.main)
        self.edit(self.other)
        self.other.write_text("middle", encoding="utf8")
        self.edit(self.other)
        self.main.write_text("main 2", encoding="utf8")
        self.other.write_text("linked 2", encoding="utf8")
        self.checkpoint()
        self.checkpoint()
        self.assertEqual(self.spawn.call_count, 2)
        units = handoff._units(self.store, self.session, "tag")
        self.assertEqual(len(units), 2)
        self.assertEqual(
            {unit["base"]["a.py"]: unit["a"]["files"]["a.py"] for unit in units.values()},
            {"main": "main 2", "linked": "linked 2"},
        )
        self.assertNotIn(str(self.link), json.dumps(units))

    def test_observer_launch_failure_leaves_native_and_later_edits_alone(self):
        from shadowgauge.continuous import _capture_event
        from shadowgauge.followup import skip_counts

        self.cfg["shadow"] = True
        args = {"agent_type": "sg-developer", "prompt": 'Update the function.\nSG_FILES ["a.py"]'}
        self.spawn.side_effect = [False, OSError("could not start")]
        for _ in range(2):
            with patch.object(handoff, "_call", return_value=("call", "parent")):
                reply = _capture_event(
                    self.folder, self.cfg, self.session, "delegate", handoff.enroll, args
                )
            self.assertEqual(reply, {})
            self.assertFalse(handoff._units(self.store, self.session, "tag"))
        self.assertEqual(skip_counts(self.store, 0), {"delegate_launch_failed": 2})
        self.spawn.side_effect = None
        self.edit(self.main)
        self.main.write_text("native", encoding="utf8")
        self.checkpoint()
        parent = handoff.get(self.store, digest("tag\0parent"))
        self.assertEqual(parent["a"]["files"], {"a.py": "native"})

    def test_temporarily_unreadable_checkout_preserves_unverified_native_only(self):
        from shadowgauge.shadow import _evaluate

        self.enroll([self.other])
        rid = digest(self.session + "\0call")
        row = {"id": rid}
        with patch.object(Checkouts, "verify", side_effect=OSError()):
            _evaluate(self.store, self.cfg, row, "", [], "call", "worker", lambda: True)
        self.assertEqual(row["stage"], "skipped")
        self.assertEqual(handoff.get(self.store, rid)["child"], "worker")
        handoff.publish(
            self.store, rid, {"status": "ok", "content": {"files": {"a.py": "candidate"}}}
        )
        event = {"sessionId": self.sid, "agentId": "worker", "response": "native answer"}
        with patch.object(handoff, "_readback", side_effect=OSError()):
            result = handoff.deliver(self.folder, self.cfg, event)["modifiedResponse"]
        self.assertIn("native answer", result)
        self.assertNotIn("candidate", result)
        self.assertIn("unverified", result)
        handoff.finish(self.store, self.cfg, row, None, lambda: True)
        self.assertEqual((row["stage"], row["reason"]), ("unscored", "source_unavailable"))

    def mixed_dispatch(self, paths):
        self.cfg.update(client="vscode", shadow=True, all_tasks=True)
        args = {
            "agent_type": "sg-developer",
            "prompt": "Use the dependency to implement the tests.\nSG_FILES "
            + json.dumps([str(p) for p in paths]),
        }
        event = {"toolName": "task", "sessionId": self.sid, "toolArgs": args}
        before = json.dumps(event)
        with patch.object(handoff, "_call", return_value=("call", "parent")):
            result = on_event(self.folder, self.cfg, event, False, True)
        self.assertEqual(result, {})
        self.assertEqual(json.dumps(event), before)

    def test_mixed_inputs_preserve_project_preimages_for_script_writes(self):
        from shadowgauge import followup, shadow_review

        scratch = self.root.parent / "private-probe.py"
        scratch.write_text("external dependency content", encoding="utf8")
        context = self.link / "context.py"
        context.write_text("context", encoding="utf8")
        new = self.link / "test_new.py"
        self.mixed_dispatch([scratch, self.other, context, new])
        self.assertEqual(followup.skip_counts(self.store, 0), {"delegate_outside_checkout": 1})
        self.spawn.assert_not_called()
        self.other.write_text("after script", encoding="utf8")
        self.edit(self.other)
        new.write_text("new test", encoding="utf8")
        self.checkpoint()
        self.checkpoint()
        self.spawn.assert_called_once()
        rid = self.spawn.call_args.args[-1]
        unit = handoff.get(self.store, rid)
        self.assertEqual(unit["source"], "parent")
        self.assertTrue(unit["partial_inputs"])
        self.assertEqual(
            unit["base"], {"a.py": "linked", "context.py": "context", "test_new.py": None}
        )
        self.assertEqual(unit["outputs"], ["a.py", "test_new.py"])
        self.assertEqual(unit["a"]["files"], {"a.py": "after script", "test_new.py": "new test"})
        self.assertNotIn(scratch.name, json.dumps(unit))
        self.assertNotIn("external dependency content", json.dumps(unit))
        self.assertNotIn("Use the dependency", unit["task"])
        with (
            patch("shadowgauge.integrations.load", return_value=self.cfg),
            patch("shadowgauge.shadow_agent.agent", return_value={"status": "timeout"}),
        ):
            row = handoff.run_unit(self.folder, rid)
        self.assertFalse(row["comparable"])
        self.assertTrue(row["partial_inputs"])
        stats = shadow_review.summary([row], {"tag": 1})
        self.assertEqual(stats["parent"]["partial_inputs"], 1)
        self.assertEqual((stats["started"], stats["primary"]), (0, 0))

    def test_external_only_or_unchanged_project_files_never_start_work(self):
        scratch = self.root.parent / "scratch.py"
        self.mixed_dispatch([scratch])
        self.assertFalse(handoff._units(self.store, self.session, "tag"))
        self.mixed_dispatch([self.other, scratch])
        self.checkpoint()
        self.spawn.assert_not_called()

    def test_mixed_dispatch_after_direct_edit_retains_the_first_snapshot(self):
        self.edit(self.other)
        self.other.write_text("new", encoding="utf8")
        self.mixed_dispatch([self.other, self.root.parent / "scratch.py"])
        self.checkpoint()
        self.spawn.assert_called_once()
        unit = handoff.get(self.store, self.spawn.call_args.args[-1])
        self.assertTrue(unit["partial_inputs"])
        self.assertEqual(unit["base"], {"a.py": "linked"})

    def test_a_binary_or_private_input_does_not_drop_the_script_targets(self):
        binary = self.link / "asset.py"
        binary.write_bytes(b"data\x00")
        private = self.link / ".env"
        private.write_text("not shared", encoding="utf8")
        self.mixed_dispatch([self.root.parent / "scratch.py", binary, private, self.other])
        self.other.write_text("new", encoding="utf8")
        self.checkpoint()
        self.spawn.assert_called_once()
        unit = handoff.get(self.store, self.spawn.call_args.args[-1])
        self.assertEqual(unit["base"], {"a.py": "linked"})
        self.assertNotIn("not shared", repr(unit))
        linked = {**self.cfg, "root": str(self.link)}
        with self.assertRaises(ValueError):
            handoff.snapshot(linked, ["a.py", "asset.py"])
        with self.assertRaises(ValueError):
            handoff.snapshot(linked, ["a.py", "asset.py"], verification=True, partial=True)

    def test_mixed_context_does_not_duplicate_a_delegated_write(self):
        self.enroll([self.other])
        self.mixed_dispatch([self.root.parent / "scratch.py", self.other, self.main])
        self.other.write_text("delegated", encoding="utf8")
        self.checkpoint()
        self.spawn.assert_not_called()

    def replay(self, prompt):
        args = {"agent_type": "sg-developer", "prompt": prompt}
        with patch.object(handoff, "_call", return_value=("again", "parent")):
            return handoff.enroll(self.folder, self.cfg, self.session, args)

    def test_replayed_worktree_uses_fresh_files_and_preserves_new_outputs(self):
        existing = self.link / "only_here.py"
        existing.write_text("before", encoding="utf8")
        prompt = self.enroll([existing, self.link / "new.py"])["modifiedArgs"]["prompt"]
        existing.write_text("after", encoding="utf8")
        replay = self.replay(prompt)["modifiedArgs"]["prompt"]
        self.assertEqual(
            json.loads(replay[len(CONTRACT) :])["sources"],
            {"only_here.py": "after", "new.py": None},
        )
        unit = handoff.get(self.store, digest(self.session + "\0again"))
        self.assertEqual(Checkouts(self.cfg).scope(unit["tree"])["root"], str(self.link))
        self.assertNotIn("before", replay)

    def test_new_subset_identifies_only_the_complete_linked_checkout(self):
        exclusive = self.link / "only.py"
        exclusive.write_text("fresh", encoding="utf8")
        self.enroll([self.other, exclusive, self.link / "extra.py"])
        doc = handoff.brief(
            "Update the module", {"a.py": "old", "only.py": "copy", "new.py": None}, {}
        )
        replay = self.replay(CONTRACT + "\n" + json.dumps(doc))["modifiedArgs"]["prompt"]
        self.assertEqual(
            json.loads(replay[len(CONTRACT) :])["sources"],
            {"a.py": "linked", "only.py": "fresh", "new.py": None},
        )

    def test_new_set_rejects_ambiguity_even_if_copied_text_matches(self):
        doc = handoff.brief("Edit module", {"a.py": "linked"}, {})
        with self.assertRaisesRegex(ValueError, "Ambiguous checkout"):
            self.replay(CONTRACT + "\n" + json.dumps(doc))
        self.spawn.assert_not_called()

    def test_missing_source_cannot_cross_unapproved_worktree(self):
        (self.link / "only.py").write_text("only in linked checkout", encoding="utf8")
        doc = handoff.brief("Edit module", {"only.py": "copy"}, {})
        self.cfg["include_worktrees"] = False
        with self.assertRaises(FileNotFoundError):
            self.replay(CONTRACT + "\n" + json.dumps(doc))
        self.spawn.assert_not_called()

    def test_replayed_mixed_checkout_preserves_original_mounts(self):
        prompt = self.enroll([self.main, self.other])["modifiedArgs"]["prompt"]
        self.other.write_text("updated", encoding="utf8")
        replay = self.replay(prompt)["modifiedArgs"]["prompt"]
        self.assertEqual(
            json.loads(replay[len(CONTRACT) :])["sources"],
            {"checkout1/a.py": "main", "checkout2/a.py": "updated"},
        )

    def test_replay_after_creation_keeps_the_linked_target(self):
        created = self.link / "new.py"
        prompt = self.enroll([created])["modifiedArgs"]["prompt"]
        created.write_text("now exists", encoding="utf8")
        replay = self.replay(prompt)["modifiedArgs"]["prompt"]
        self.assertEqual(json.loads(replay[len(CONTRACT) :])["sources"], {"new.py": "now exists"})

    def test_replay_never_turns_an_unavailable_input_into_a_new_file(self):
        doc = handoff.brief("Edit a missing file", {"missing.py": "copied text"}, {})
        with self.assertRaises(FileNotFoundError):
            self.replay(CONTRACT + "\n" + json.dumps(doc))
        self.assertFalse(self.spawn.called)
        self.assertIsNone(handoff.get(self.store, digest(self.session + "\0again")))

    def test_replay_never_guesses_between_two_checkouts(self):
        prompt = self.enroll([self.other])["modifiedArgs"]["prompt"]
        handoff.save(
            self.store,
            "root",
            self.session,
            "tag",
            {"tree": "", "source": "delegate", "base": {"a.py": "main"}},
        )
        with self.assertRaisesRegex(ValueError, "Ambiguous checkout"):
            self.replay(prompt)

    def test_linked_delegation_delivery_and_exact_readback(self):
        result = self.enroll([self.other])
        brief = json.loads(result["modifiedArgs"]["prompt"][len(CONTRACT) :])
        self.assertEqual(brief["sources"], {"a.py": "linked"})
        self.assertIn("No network access", brief["task"])
        rid = digest(self.session + "\0call")
        handoff.put(self.store, rid, child="worker")
        handoff.publish(
            self.store,
            rid,
            {"status": "ok", "content": {"files": {"a.py": "proposed"}, "answer": ""}},
        )
        self.main.write_text("different", encoding="utf8")
        response = handoff.deliver(
            self.folder,
            self.cfg,
            {
                "sessionId": self.sid,
                "agentId": "worker",
                "response": json.dumps({"action": "finish", "files": {"a.py": "native"}}),
            },
        )
        self.assertIn("Compare X and Y", response["modifiedResponse"])
        _claim(self.store, {"id": rid, "ts": time.time(), "stage": "offered"}, 0)
        self.edit(self.other)
        self.edit(self.main)
        self.main.write_text("native", encoding="utf8")
        self.other.write_text("proposed", encoding="utf8")
        self.checkpoint()
        row = records(self.store, 0)[0]
        self.assertEqual((row["selected"], row["verified"]), ("b", True))
        self.spawn.assert_called_once()
        parent = handoff.get(self.store, digest("tag\0parent"))
        self.assertEqual(parent["a"]["files"], {"a.py": "native"})

    def test_registered_worktree_avoids_extra_git_calls_and_rechecks_later(self):
        admin = self.root / ".git" / "worktrees" / "linked"
        admin.mkdir(parents=True)
        marker = self.link / ".git"
        marker.write_text("gitdir: " + admin.as_posix() + "\n", encoding="utf8")
        (admin / "gitdir").write_text(marker.as_posix() + "\n", encoding="utf8")
        (admin / "commondir").write_text("../..\n", encoding="utf8")
        (admin / "HEAD").write_text("ref: refs/heads/demo\n", encoding="utf8")
        self.common.side_effect = ValueError("cannot verify")
        trees = Checkouts(self.cfg)
        key = next(iter(trees.group([str(self.other)])))
        self.assertEqual(trees.scope(key)["root"], str(self.link))
        self.common.assert_not_called()
        self.registry.return_value = ()
        self.assertRaises(ValueError, Checkouts(self.cfg).group, [str(self.other)])
        self.registry.return_value = (self.link,)
        trees = Checkouts(self.cfg)
        key = next(k for k in trees.roots if k)
        (admin / "gitdir").write_text("unrelated", encoding="utf8")
        with self.assertRaises(ValueError):
            trees.scope(key)
        self.common.assert_called_once()

    def test_unregistered_moved_and_other_repository_do_not_cross_scope(self):
        with self.assertRaises(ValueError):
            Checkouts({**self.cfg, "include_worktrees": False}).group([str(self.other)])
        with self.assertRaises(ValueError):
            self.edit(self.root.parent / "elsewhere" / "a.py")
        self.edit(self.link / ".." / "private.py")
        self.assertFalse(handoff._units(self.store, self.session, "tag"))
        self.edit(self.other)
        self.other.write_text("new", encoding="utf8")
        self.registry.return_value = ()
        self.checkpoint()
        self.registry.return_value = (self.link,)
        self.common.side_effect = lambda root: root / ".git"
        self.checkpoint()
        self.spawn.assert_not_called()

    def test_no_opt_out_bypass(self):
        self.assertFalse(self.enroll([self.other], "No network. Do not send the file."))
        self.assertFalse(self.enroll([self.other], "No external actions. Local only."))
        with self.store.db() as db:
            db.execute("UPDATE pair_sessions SET turn=NULL")
        self.assertFalse(self.enroll([self.other]))
        self.edit(self.other)
        self.assertFalse(handoff._units(self.store, self.session, "tag"))

    def test_mixed_checkouts_share_one_proposal_and_one_verified_vote(self):
        msg = self.enroll([self.main, self.other, self.main])
        brief = json.loads(msg["modifiedArgs"]["prompt"][len(CONTRACT) :])
        one, two = "checkout1/a.py", "checkout2/a.py"
        self.assertEqual(brief["sources"], {one: "main", two: "linked"})
        self.assertNotIn(str(self.root.parent), str(brief))
        rid = digest(self.session + "\0call")
        handoff.put(
            self.store,
            rid,
            child="worker",
            b={"files": {one: "B1", two: "B2"}, "answer": ""},
            b_time=time.time() - 1,
        )
        delivery = handoff.deliver(
            self.folder,
            self.cfg,
            {
                "sessionId": self.sid,
                "agentId": "worker",
                "response": json.dumps({"action": "finish", "files": {one: "A1", two: "A2"}}),
            },
        )
        self.assertIn("Compare X and Y", delivery["modifiedResponse"])
        _claim(self.store, {"id": rid, "ts": time.time(), "stage": "offered"}, 0)
        self.edit(self.main)
        self.edit(self.other)
        self.main.write_text("B1", encoding="utf8")
        self.other.write_text("B2", encoding="utf8")
        self.checkpoint()
        row = records(self.store, 0)[0]
        self.assertEqual((row["selected"], row["verified"]), ("b", True))
        from shadowgauge.followup import _name

        key = next(k for k in Checkouts(self.cfg).roots if k)
        with self.store.db() as db:
            paths = {r[0] for r in db.execute("SELECT path FROM adopted_files")}
        self.assertEqual(paths, {_name("a.py"), _name("a.py", key)})
        self.spawn.assert_not_called()

    def test_workspace_text_ignores_git_visibility_only_in_all_tasks_pairing(self):
        import subprocess

        from shadowgauge.core import IgnoredFile, snapshot

        subprocess.run(["git", "init", "-q"], cwd=self.link, check=True)
        (self.link / ".gitignore").write_text("drafts/\n.local-planning/\n", encoding="utf8")
        paths = [".local-planning/draft.md", "drafts/demo.txt", ".other/notes.rst"]
        for file in paths:
            target = self.link / file
            target.parent.mkdir(exist_ok=True)
            target.write_text("data", encoding="utf8")
        self.cfg.update(allow=["*"])
        with self.assertRaises(IgnoredFile):
            self.enroll([self.link / paths[0]])
        self.cfg["all_tasks"] = True
        result = self.enroll([self.link / file for file in paths])
        brief = json.loads(result["modifiedArgs"]["prompt"][len(CONTRACT) :])
        self.assertEqual(brief["sources"], dict.fromkeys(paths, "data"))
        self.edit(self.link / ".local-planning/fresh.md")
        self.assertEqual(len(handoff._units(self.store, self.session, "tag")), 2)
        scoped = {**self.cfg, "root": str(self.link)}
        for blocked in (
            ".git/config",
            ".env",
            ".ssh/id_rsa",
            ".config/sample/key",
            ".config/sample/setup.json",
            ".npmrc",
            ".shadowgauge/session.json",
            "../../out",
            "secrets.yaml",
        ):
            with self.subTest(blocked=blocked), self.assertRaises(ValueError):
                snapshot(scoped, [blocked])
        (self.link / paths[0]).write_text("api_key: example-value", encoding="utf8")
        with self.assertRaises(ValueError):
            snapshot(scoped, [paths[0]])
        with self.assertRaises(ValueError):
            snapshot({**scoped, "allow": ["*.py"]}, paths[1:])

    def test_batch_does_not_drop_independent_text_edit(self):
        self.cfg.update(allow=["*"], all_tasks=True)
        blocked = self.root / ".env"
        event = {
            "sessionId": self.sid,
            "toolName": "multi_replace_string_in_file",
            "toolArgs": {
                "replacements": [
                    {"filePath": str(p)}
                    for p in (blocked, self.main, self.root.parent / "unrelated")
                ]
            },
        }
        handoff.capture(self.folder, self.cfg, self.session, event)
        unit = handoff.get(self.store, digest("tag\0parent"))
        self.assertEqual(unit["base"], {"a.py": "main"})
        self.main.write_text("updated", encoding="utf8")
        self.checkpoint()
        self.spawn.assert_called_once()

    def test_unannotated_delegation_keeps_native_tools_and_starts_passive_observer(self):
        from shadowgauge.continuous import on_event

        cfg = {**self.cfg, "all_tasks": True, "client": "vscode", "shadow": True}
        args = {"agent_type": "sg-developer", "prompt": "Review the design with the project tools"}
        event = {"sessionId": self.sid, "toolName": "task", "toolArgs": args}
        with patch.object(handoff, "sync_steering"):
            self.assertEqual(on_event(self.folder, cfg, event, False, True), {})
        self.spawn.assert_called_once()

    def test_scope_filter_and_budget_follow_actual_checkout(self):
        with self.assertRaises(ValueError):
            self.edit(self.link / "readme.md")
        self.cfg["max_source_bytes"] = 4
        with self.assertRaises(ValueError):
            self.edit(self.other)
        self.edit(self.main)
        self.assertEqual(len(handoff._units(self.store, self.session, "tag")), 1)

    def test_nested_checkout_gets_its_own_scope(self):
        nested = self.root / "nested"
        self.registry.return_value = (nested,)
        trees = Checkouts(self.cfg)
        groups = trees.group(["nested/a.py", "a.py"])
        key = next(k for k in groups if k)
        self.assertEqual(Path(trees.scope(key)["root"]), nested)
        self.assertEqual(groups, {"": ["a.py"], key: ["a.py"]})

    def test_filtered_events_store_counts_only(self):
        from shadowgauge.continuous import on_event
        from shadowgauge.core import IgnoredFile
        from shadowgauge.followup import skip_counts

        cfg = {**self.cfg, "client": "vscode", "shadow": True}
        event = {"sessionId": self.sid, "toolName": "edit", "toolArgs": {"path": str(self.other)}}
        with (
            patch.object(handoff, "sync_steering"),
            patch.object(handoff, "snapshot", side_effect=IgnoredFile("private")),
        ):
            for _ in range(2):
                self.assertEqual(on_event(self.folder, cfg, event, False, True), {})
            rejected = dict(
                event,
                toolName="task",
                toolArgs={"agent_type": "sg-developer", "prompt": "Local only.\nSG_FILES []"},
            )
            self.assertEqual(on_event(self.folder, cfg, rejected, False, True), {})
        turns = {}
        self.assertEqual(
            skip_counts(self.store, 0, by_turn=turns),
            {"edit_git_ignored": 2, "delegate_not_enrolled": 1},
        )
        self.assertEqual(list(turns.values()), [{"edit_git_ignored", "delegate_not_enrolled"}])
        self.assertEqual(records(self.store, 0), [])
        self.spawn.assert_not_called()
