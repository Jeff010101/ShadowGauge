"""Opt-in whole-workspace pairing. No real provider or credentials."""

import csv
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from shadowgauge.core import Engine
from shadowgauge.demo import config, fixture
from shadowgauge.integrations import classify, install, load, session_start, uninstall
from shadowgauge.protocol import handle
from shadowgauge.report import generate


class AllTasks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(fixture())

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = root / "workspace"
        self.ws.mkdir()
        self.db = root / "profile"
        self.cfg = config(self.ws, self.api)
        self.cfg.update(client="vscode", all_tasks=True, allow=["*"], limit=0)
        self.api.script.requests.clear()
        self.api.script.responses = {"ok": {"content": "route answer"}}
        self.e = Engine(self.cfg, self.db)

    def call(self, tool, **args):
        data = handle(
            self.e, {"method": "tools/call", "params": {"name": "sg_" + tool, "arguments": args}}
        )
        self.assertNotIn("isError", data, data)
        return json.loads(data["content"][0]["text"])

    def start(self, kind="answer", **kwargs):
        p = self.call("prepare", task="Please review.", kind=kind, **kwargs)
        return self.call("worker", ref=p["ticket"])

    def decide(self, pair, text):
        review = self.call("review", pair=pair)
        label = next(k for k, v in review["candidates"].items() if v.get("content") == text)
        return self.call("choose", pair=pair, decision=label, alignment="matched", reason="correct")

    def test_no_file_answer_and_file_adoption_have_separate_denominators(self):
        answer = self.start()
        pair = answer["pair"]
        self.assertEqual(
            answer["brief"], {"task": "Please review.", "mode": "answer", "sources": []}
        )
        self.call("worker", ref=pair, content="native answer", context="shared_only")
        [sent] = self.api.script.requests
        self.assertIn("Answer the task", sent["messages"][0]["content"])
        self.assertEqual(json.loads(sent["messages"][1]["content"]), answer["brief"])
        self.assertTrue(all("diff" not in v for v in self.e.review(pair)["candidates"].values()))
        result = self.decide(pair, "route answer")
        self.assertEqual(result["answer"], "route answer")
        self.assertNotIn("content", result)
        with self.assertRaises(ValueError):
            self.e.confirm(pair)
        self.assertFalse(list(self.ws.iterdir()))
        self.assertNotIn("route answer", str(self.e.store.metrics()))

        file = self.ws / "README.md"
        first = self.start("edit", path=file.name)
        self.assertIsNone(first["brief"]["content"])
        pair = first["pair"]
        self.call("worker", ref=pair, content="native doc", context="shared_only")
        choice = self.decide(pair, "route answer")
        self.assertFalse(self.e.confirm(pair)["verified"])
        file.write_text(choice["content"])
        self.assertTrue(self.e.confirm(pair)["verified"])
        report = generate(self.e.store).read_text(encoding="utf8")
        self.assertIn("1 / 1 decided edits", report)
        self.assertIn("2 / 2 valid dual-arm reviews", report)
        self.assertNotIn("route answer", report)
        with (self.db / "pairs.csv").open(encoding="utf-8-sig") as csvfile:
            rows = {r["Type"]: r for r in csv.DictReader(csvfile)}
        self.assertEqual(rows["answer"]["Choice"], "B")
        self.assertEqual(rows["answer"]["File status"], "decided")
        self.assertEqual(rows["edit"]["File status"], "verified")

    def test_read_only_context_is_frozen_across_retry_and_review(self):
        doc = self.ws / "design.md"
        doc.write_text("rules")
        ticket = self.e.prepare(path=doc.name, task="Explain this design", kind="answer")["ticket"]
        start = self.e.worker(ticket)
        again = self.e.worker(self.e.recover(ticket)["ticket"])
        self.assertEqual(start["brief"], again["brief"])
        self.assertEqual(start["brief"]["sources"], [{"path": doc.name, "content": "rules"}])
        with self.assertRaises(ValueError):
            self.e.worker(
                start["pair"], files=[{"path": doc.name, "content": "no"}], context="shared_only"
            )
        self.e.worker(start["pair"], "answer", "shared_only")
        self.assertEqual(len(self.api.script.requests), 1)
        doc.write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.e.review(start["pair"])
        with self.assertRaises(ValueError):
            self.e.prepare(path="missing.md", task="Explain", kind="answer")

    def test_existing_and_new_text_are_one_verified_change(self):
        (self.ws / "Dockerfile").write_text("FROM scratch\n")
        names = [
            "Dockerfile",
            "docs/usage.md",
            ".github/workflows/ci.yml",
            "example.json",
            "run.ps1",
        ]
        files = [{"path": n, "content": "new " + n} for n in names]
        self.api.script.responses["ok"] = {"files": files}
        t = self.e.prepare(paths=names, task="Update", kind="edit")["ticket"]
        (self.ws / "run.ps1").touch()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.e.begin(t)
        self.assertFalse(self.api.script.requests)
        start = self.start("edit", paths=names)
        pair = start["pair"]
        self.assertEqual(sum(f["content"] is None for f in start["brief"]["files"]), 3)
        self.e.worker(pair, files=files, context="shared_only")
        [sent] = self.api.script.requests
        self.assertEqual(json.loads(sent["messages"][1]["content"]), start["brief"])
        self.assertTrue(
            all(len(v["files"]) == len(names) for v in self.e.review(pair)["candidates"].values())
        )
        result = self.e.choose(pair, "tie", "same", take="X", alignment="matched")
        for i, item in enumerate(result["files"]):
            target = self.ws / item["path"]
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text(item["content"])
            self.assertEqual(self.e.confirm(pair)["verified"], i == len(names) - 1)

    def test_ignored_secret_and_binary_files_stop_the_entire_pair(self):
        subprocess.run(["git", "init", "-q"], cwd=self.ws, check=True)
        (self.ws / ".gitignore").write_text("local/\n")
        (self.ws / "settings.json").write_text('{"api_key":"example-secret"}')
        (self.ws / "asset.bin").write_bytes(b"not\0text")
        (self.ws / "doc.md").write_text("ok")
        self.e.prepare(paths=["doc.md", ".gitignore", "scripts/run.sh"], task="ok", kind="edit")
        for path in (
            "local/a.txt",
            "../outside",
            ".git/config",
            ".env",
            "settings.json",
            "credentials.yaml",
            "asset.bin",
            "service.pem",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.e.prepare(paths=["doc.md", path], task="update", kind="edit")
        with self.assertRaises(ValueError):
            self.e.prepare(kind="answer", task="password: example-value")
        self.assertFalse(self.api.script.requests)

    def test_active_local_profile_is_excluded_as_a_directory(self):
        from shadowgauge.core import snapshot
        from shadowgauge.outcome_watch import freeze

        subprocess.run(["git", "init", "-q"], cwd=self.ws, check=True)
        cfg = dict(self.cfg, paired=True, b={"key_source": "sample"})
        private = ".config/sample/"
        other = ".config/tool/settings.json"
        for name in (private + "key", private + "setup.json", private + "cache.json", other):
            file = self.ws / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("sample")
            if name != other:
                with self.assertRaises(ValueError):
                    snapshot(cfg, [name])
        inventory = freeze(cfg, None)
        self.assertEqual(inventory[other], "sample")
        self.assertFalse(inventory.allows_new(private + "other.json"))

    def test_scoped_subdirectory_honors_parent_git_exclusions(self):
        from shadowgauge.core import IgnoredFile, snapshot
        from shadowgauge.indexer import _tracked

        subprocess.run(["git", "init", "-q"], cwd=self.ws, check=True)
        sub = self.ws / "package"
        sub.mkdir()
        (self.ws / ".gitignore").write_text("package/local.py\n")
        (sub / "local.py").write_text("private")
        (sub / "main.py").write_text("public")
        cfg = dict(self.cfg, root=str(sub), paired=True, all_tasks=False, allow=["*.py"])
        with self.assertRaises(IgnoredFile):
            snapshot(cfg, ["main.py", "local.py"])
        self.assertEqual(_tracked(sub, None, untracked=True), ["main.py"])
        self.assertEqual(snapshot(cfg, ["main.py"]), {"main.py": "public"})
        self.assertEqual(snapshot(dict(cfg, all_tasks=True), ["local.py"]), {"local.py": "private"})

    def test_scoped_profiles_keep_their_original_contract(self):
        self.cfg.pop("all_tasks")
        (self.ws / "doc.md").write_text("ok")
        for kind in ("answer", "fix", "edit"):
            with self.assertRaises(ValueError):
                self.e.prepare(path="doc.md", task="ok", kind=kind)
        with self.assertRaises(FileNotFoundError):
            self.e.prepare(path="missing.py", task="ok", kind="feature")
        specs = handle(self.e, {"method": "tools/list"})["tools"]
        prep = next(tool for tool in specs if tool["name"] == "sg_prepare")
        self.assertNotIn("answer", prep["inputSchema"]["properties"]["kind"]["enum"])
        self.assertEqual(classify("Explain this"), "opt_out")

    def test_rules_and_scoped_uninstall(self):
        (self.ws / "AGENTS.md").write_text("Follow project policy.")
        install(self.db, Path(__file__).resolve().parents[1] / "sg.py", self.cfg, hook=True)
        rules = (self.ws / ".github/copilot-instructions.md").read_text(encoding="utf8")
        self.assertIn("../AGENTS.md", rules)
        self.assertIn("every independent unit", rules)
        self.assertTrue(load(self.db)["all_tasks"])
        start = session_start(self.db, {"source": "new", "cwd": str(self.ws)})["additionalContext"]
        self.assertIn("every independently reviewable unit", start)
        self.assertNotIn("Skip trivial", start)
        self.assertIn("answer", start)
        for task in ("Explain this", "只读分析一下", "改个错别字"):
            self.assertEqual(classify(task, True), "eligible")
        self.assertEqual(classify("不要使用 ShadowGauge", True), "opt_out")
        self.assertEqual(classify("Don't use subagents", True), "opt_out")
        for text in (
            "Don’t use ShadowGauge",
            "Do not pair this change",
            "Don't use the ShadowGauge tools",
        ):
            self.assertEqual(classify(text, True), "opt_out")
        self.assertEqual(classify("Handle the case with no pair found", True), "eligible")
        uninstall(self.db, self.ws)
        self.assertEqual((self.ws / "AGENTS.md").read_text(), "Follow project policy.")

    def test_controlled_read_only_accepts_only_text(self):
        self.cfg["a"] = dict(self.cfg["b"], model="alt")
        self.api.script.responses["alt"] = {"files": [], "content": "bad"}
        pair = self.call("compare", kind="answer", task="Review")["pair"]
        self.assertEqual(len(self.api.script.requests), 2)
        self.assertEqual(
            self.api.script.requests[0]["messages"], self.api.script.requests[1]["messages"]
        )
        self.assertIn(None, self.e.review(pair)["candidates"].values())
        self.e.choose(pair, "reject", "incomplete", alignment="matched")
        [row] = self.e.store.metrics()[0]
        self.assertEqual(row["exclude_reason"], "missing_candidate")
