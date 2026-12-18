"""Protocol v2 regression tests. No real models, keys or project data."""

import csv
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import tomllib

from shadowgauge.core import Engine
from shadowgauge.demo import BASE, BOTH, BRIEF, LOW, config, fixture
from shadowgauge.integrations import classify, install, load, session_start, uninstall
from shadowgauge.protocol import handle
from shadowgauge.provider import request
from shadowgauge.report import exclusion, generate, measure

ENTRY = Path(__file__).resolve().parents[1] / "sg.py"
QUOTA = (
    """给这个小项目加一个带上限的多租户配额功能。给 scale.py 增加 allocate_capped(weights, caps, total)。
只给正权重分配，先分满达到上限的租户，反复重算，再按最大余数法取整。
上限和权重必须等长，布尔值、负数或小数均抛 ValueError。不能修改输入。"""
    + ("使用精确整数运算，保留原有接口和所有边界行为。\n" * 40)
    + "分不完的额度可以剩下。([1, 1], [3, 4], 100) 应返回 [3, 4]，余额 93。"
)


def call(e, tool, **args):
    return handle(e, {"method": "tools/call", "params": {"name": "sg_" + tool, "arguments": args}})


def body(result):
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


class TicketFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(fixture())

    def setUp(self):
        parent = (ENTRY.parent / ".shadowgauge" / "checks").resolve()
        tmp = parent / secrets.token_hex(12)
        tmp.mkdir(parents=True)
        self.assertEqual(tmp.resolve().parent, parent)
        self.addCleanup(shutil.rmtree, tmp)
        self.store = tmp / "metrics"
        self.ws = tmp / "test app"
        self.ws.mkdir()
        self.file = self.ws / "scale.py"
        self.file.write_text(BASE)
        self.cfg = config(self.ws, self.api)
        self.cfg["client"] = "vscode"
        self.main = Engine(self.cfg, self.store)
        self.worker = Engine(self.cfg, self.store)
        self.api.script.requests.clear()

    def prepare(self, task=QUOTA):
        return body(call(self.main, "prepare", path="scale.py", kind="feature", task=task))[
            "ticket"
        ]

    def test_quota_brief_is_byte_identical_on_wire_and_in_mcp(self):
        source = BASE + "# hello\n" * 3000
        self.file.write_text(source)
        self.assertGreater(len(QUOTA.encode()), 2123)
        ticket = self.prepare()
        self.assertEqual(self.api.script.requests, [])
        self.assertTrue(call(self.worker, "begin", ticket=ticket, task="simplified")["isError"])
        received = body(call(self.worker, "begin", ticket=ticket))
        pair = received["pair"]
        body(
            call(
                self.worker,
                "submit",
                pair=pair,
                content=source + "# result\n",
                context="shared_only",
            )
        )
        [request_data] = self.api.script.requests
        wire = request_data["messages"][1]["content"]
        self.assertEqual(json.dumps(received["brief"], ensure_ascii=False), wire)
        self.assertEqual(json.loads(wire), {"path": "scale.py", "content": source, "task": QUOTA})
        self.assertNotIn("max_tokens", request_data)
        review = body(call(self.main, "review", pair=pair))
        self.assertEqual(review["shared_task"], QUOTA)
        self.assertTrue(
            call(self.main, "choose", pair=pair, decision="X", reason="missing alignment")[
                "isError"
            ]
        )
        selected = body(
            call(
                self.main, "choose", pair=pair, decision="X", reason="fixture", alignment="matched"
            )
        )
        self.file.write_text(selected["content"])
        self.assertTrue(body(call(self.main, "confirm", pair=pair))["verified"])
        [row], _ = self.main.store.metrics()
        self.assertEqual(row["brief_sha256"], hashlib.sha256(wire.encode()).hexdigest())
        self.assertTrue(row["score_eligible"])
        self.assertEqual(measure([row])[:2], (1, 1))
        self.assertNotIn(QUOTA.encode(), self.main.store.path.read_bytes())
        with self.main.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tickets").fetchone()[0], 0)

    def test_once_expiry_stale_and_no_mixed_inputs(self):
        ticket = self.prepare()
        self.file.write_text("changed")
        self.assertRaisesRegex(ValueError, "Source changed", self.worker.begin, ticket)
        self.file.write_text(BASE)
        self.assertRaisesRegex(ValueError, "already claimed", self.worker.begin, ticket)
        ticket = self.prepare()
        with self.main.store.db() as db:
            db.execute("UPDATE tickets SET ts=0")
        self.assertRaisesRegex(ValueError, "expired", self.worker.begin, ticket)
        self.assertFalse(self.api.script.requests)
        ticket = self.prepare()
        pair = self.worker.begin(ticket)["pair"]
        self.assertRaises(ValueError, self.main.begin, ticket)
        self.worker.submit(pair, LOW, "shared_only")
        self.assertEqual(len(self.api.script.requests), 1)

    def test_discovery_recovery_is_atomic_bounded_and_blind(self):
        prepared = body(call(self.main, "prepare", path="scale.py", kind="feature", task=QUOTA))
        ticket = prepared["ticket"]
        message = prepared["worker_message"]
        self.assertIn("shadowgauge-sg_worker", message)
        self.assertNotIn("sg_submit", message)
        self.assertIn(ticket, message)
        self.assertNotIn(QUOTA, message)
        self.assertNotIn(BASE, message)
        with self.main.store.db() as db:
            issued = db.execute("SELECT ts FROM tickets").fetchone()[0]
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(
                pool.map(lambda engine: engine.recover(ticket), [self.main, self.worker])
            )
        [retry] = [a["ticket"] for a in attempts if "ticket" in a]
        self.assertNotEqual(ticket, retry)
        self.assertNotIn("ticket", body(call(self.main, "recover", ticket=retry)))
        with self.main.store.db() as db:
            self.assertEqual(db.execute("SELECT ts FROM tickets").fetchall(), [(issued,)])
        self.assertRaises(ValueError, self.worker.begin, ticket)
        self.assertFalse(self.api.script.requests)
        result = self.worker.begin(retry)
        self.assertEqual(result["brief"]["task"], QUOTA)
        self.assertNotIn("ticket", self.main.recover(retry))
        self.worker.submit(result["pair"], LOW, "shared_only")
        recovered = body(call(self.main, "recover", ticket=retry))
        self.assertEqual(set(recovered), {"pair", "next"})
        self.assertEqual(recovered["pair"], result["pair"])
        self.assertEqual(len(self.api.script.requests), 1)
        self.assertTrue(self.main.store.metrics()[0][0]["retried"])
        self.main.review(result["pair"])
        self.main.choose(result["pair"], "reject", "fixture", alignment="matched")
        self.assertNotIn("pair", self.main.recover(retry))

    def test_recovery_never_reopens_claimed_expired_or_changed_source(self):
        ticket = self.prepare()
        with self.main.store.db() as db:
            db.execute("UPDATE tickets SET ts=0")
        self.assertNotIn("ticket", self.main.recover(ticket))
        self.assertRaises(ValueError, self.main.recover, "invalid")
        retry = self.main.recover(self.prepare())["ticket"]
        self.file.write_text("changed")
        self.assertRaisesRegex(ValueError, "Source changed", self.worker.begin, retry)
        self.assertNotIn("ticket", self.main.recover(retry))
        self.assertFalse(self.api.script.requests)

    def test_one_worker_tool_can_resume_after_begin_without_second_request(self):
        self.cfg["limit"] = 1
        ticket = self.prepare()
        self.assertTrue(call(self.worker, "worker", ref=ticket, content=LOW)["isError"])
        original = body(call(self.worker, "worker", ref=ticket))
        self.assertNotIn("sg_submit", original["next"])
        retry = body(call(self.main, "recover", ticket=ticket))
        self.assertNotIn("ticket", self.main.recover(ticket))
        self.assertNotIn("ticket", self.main.recover(retry["ticket"]))
        other_process = Engine(self.cfg, self.store)
        resumed = body(call(other_process, "worker", ref=retry["ticket"]))
        self.assertEqual(resumed, original)
        pair = resumed["pair"]
        self.assertTrue(call(other_process, "worker", ref=pair, content=LOW)["isError"])
        body(call(other_process, "worker", ref=pair, content=LOW, context="shared_only"))
        self.assertRaises(ValueError, self.worker.submit, pair, LOW, "shared_only")
        self.assertEqual(self.main.recover(retry["ticket"])["pair"], pair)
        review = self.main.review(pair)
        self.assertEqual({c["content"] for c in review["candidates"].values()}, {LOW, BOTH})
        self.assertEqual(len(self.api.script.requests), 1)
        [row], _ = self.main.store.metrics()
        self.assertTrue(row["retried"])
        self.assertNotIn(BOTH, str(row))
        self.assertEqual(row["b"]["status"], "ok")

    def test_interrupted_worker_cannot_resume_if_source_changes(self):
        ticket = self.prepare()
        pair = self.worker.worker(ticket)["pair"]
        retry = self.main.recover(ticket)["ticket"]
        self.file.write_text("another change")
        self.assertRaises(ValueError, self.main.worker, retry)
        self.file.write_text(BASE)
        self.assertRaises(ValueError, self.main.worker, retry)
        self.worker.worker(pair, LOW, "shared_only")
        self.assertEqual(len(self.api.script.requests), 1)

    def test_client_specific_delegation(self):
        for name in ("codex", "cursor", "vscode"):
            self.cfg["client"] = name
            install(self.store, ENTRY, self.cfg)
            msg = self.main.prepare(**BRIEF)
            rules = {
                "codex": "AGENTS.md",
                "cursor": ".cursor/rules/shadowgauge.mdc",
                "vscode": ".github/copilot-instructions.md",
            }[name]
            body_text = (self.ws / rules).read_text(encoding="utf-8")
            self.assertIn("sg_recover", body_text)
            if name == "codex":
                self.assertIn("fork_turns=none", body_text)
                self.assertEqual(msg["worker_message"], msg["ticket"])
            else:
                self.assertIn(msg["ticket"], msg["worker_message"])
                self.assertIn("sg_worker", msg["worker_message"])
            self.assertNotIn(BRIEF["task"], msg["worker_message"])
            uninstall(self.store, self.ws)

    def test_model_is_scoped_to_named_worker_and_labeled_as_requested(self):
        for client, worker, rules in (
            ("codex", ".codex/agents/shadowgauge.toml", "AGENTS.md"),
            ("cursor", ".cursor/agents/shadowgauge.md", ".cursor/rules/shadowgauge.mdc"),
            ("vscode", ".github/agents/shadowgauge.agent.md", ".github/copilot-instructions.md"),
        ):
            model = "sample-sol" if client != "vscode" else "Example Sonnet (vendor)"
            self.cfg.update(client=client, worker_model=model)
            install(self.store, ENTRY, self.cfg)
            spec = (self.ws / worker).read_text(encoding="utf-8")
            if client == "codex":
                self.assertEqual(tomllib.loads(spec)["model"], model)
                self.assertNotIn(model, (self.ws / ".codex/config.toml").read_text())
            else:
                self.assertIn("model: " + json.dumps(model), spec)
                if client == "vscode":
                    self.assertIn("model-policy: required", spec)
            policy = (self.ws / rules).read_text(encoding="utf-8")
            self.assertNotIn("general-purpose", policy)
            self.assertNotIn(model, policy)
            self.assertIn("Never substitute models", policy)
            replacement = self.main.recover(self.prepare())
            if client == "codex":
                self.assertEqual(replacement["worker_message"], replacement["ticket"])
            else:
                self.assertIn("sg_worker", replacement["worker_message"])
            self.assertNotIn(model, replacement["worker_message"])
            uninstall(self.store, self.ws)
        pair = self.worker.begin(self.prepare())["pair"]
        self.worker.submit(pair, LOW, "shared_only")
        [run], _ = self.main.store.metrics()
        self.assertEqual(run["requested_worker_model"], model)
        self.assertIn("requested", run["baseline"])
        self.assertNotIn("model", run["a"])
        self.assertNotIn(model, str(self.main.review(pair)))
        self.assertNotIn(model, str(self.api.script.requests))

    def test_cursor_cli_task_permissions_and_restore(self):
        path = self.ws / ".cursor/cli.json"
        path.parent.mkdir()
        original = b'{"permissions":{"allow":["Read(*.py)","Mcp(shadowgauge:sg_worker)"],"deny":["Shell(*)"]}}'
        path.write_bytes(original)
        self.cfg.update(client="cursor", cursor_cli=True, worker_model="gpt-6.1-sol-high")
        install(self.store, ENTRY, self.cfg)
        rules = (self.ws / ".cursor/rules/shadowgauge.mdc").read_text(encoding="utf-8")
        self.assertIn("general-purpose Task", rules)
        self.assertIn('Task model argument to "gpt-6.1-sol-high"', rules)
        self.assertNotIn("named shadowgauge", rules)
        self.assertFalse((self.ws / ".cursor/agents/shadowgauge.md").exists())
        permissions = json.loads(path.read_text())["permissions"]
        self.assertEqual(permissions["deny"], ["Shell(*)"])
        self.assertCountEqual(
            permissions["allow"],
            ["Read(*.py)"]
            + [
                f"Mcp(shadowgauge:sg_{tool})"
                for tool in ("prepare", "worker", "review", "choose", "recover", "confirm")
            ],
        )
        prepared = self.main.prepare(**BRIEF)
        for msg in (prepared, self.main.recover(prepared["ticket"])):
            self.assertNotIn("named shadowgauge", msg["next"])
            self.assertNotIn("gpt-6.1-sol-high", msg["worker_message"])
            self.assertIn("sg_worker", msg["worker_message"])
        uninstall(self.store, self.ws)
        self.assertEqual(path.read_bytes(), original)

    def test_cursor_cli_permissions_are_opt_in_and_validate_before_writing(self):
        self.cfg.update(cursor_cli=True)
        self.assertRaises(ValueError, install, self.store, ENTRY, self.cfg)
        self.cfg.update(client="cursor")
        path = self.ws / ".cursor/cli.json"
        path.parent.mkdir()
        path.write_text('{"permissions":{"allow":"invalid"}}')
        self.assertRaises(ValueError, install, self.store, ENTRY, self.cfg)
        self.assertFalse((self.ws / ".cursor/mcp.json").exists())
        self.cfg.pop("cursor_cli")
        install(self.store, ENTRY, self.cfg)
        self.assertNotIn(".cursor/cli.json", load(self.store)["manifest"])
        self.assertEqual(path.read_text(), '{"permissions":{"allow":"invalid"}}')
        uninstall(self.store, self.ws)

    def test_invalid_worker_model_or_controlled_mode_conflict(self):
        for model in ("", "   ", "my-model\ntools: [edit]", "inherit"):
            self.cfg.update(worker_model=model)
            self.assertRaises(ValueError, install, self.store, ENTRY, self.cfg)
        self.cfg.update(worker_model="test-sol", a=self.cfg["b"].copy())
        self.assertRaises(ValueError, install, self.store, ENTRY, self.cfg)

    def test_unfair_wins_excluded_but_adoptions_retained(self):
        for context, alignment in (
            ("extra", "matched"),
            ("unknown", "matched"),
            ("shared_only", "different"),
            ("shared_only", "unknown"),
        ):
            self.file.write_text(BASE)
            rid = self.worker.begin(self.prepare())["pair"]
            self.worker.submit(rid, LOW, context)
            review = self.main.review(rid)
            key = next(k for k, v in review["candidates"].items() if v["content"] == BOTH)
            self.main.choose(rid, key, "fixture", alignment=alignment)
            self.file.write_text(BOTH)
            self.main.confirm(rid)
        rows, _ = self.main.store.metrics()
        self.assertEqual(measure(rows), (4, 0, {}, {"b": 4}))
        self.assertTrue(all(exclusion(r) for r in rows))
        legacy = {k: v for k, v in rows[0].items() if k not in ("score_eligible", "exclude_reason")}
        self.assertEqual(exclusion(legacy), "legacy_unverified")
        page = generate(self.main.store).read_text(encoding="utf-8")
        self.assertNotIn(QUOTA, page)
        with (self.store / "pairs.csv").open(encoding="utf-8-sig") as file:
            data = list(csv.DictReader(file))
        self.assertEqual(len(data), 4)
        self.assertTrue(
            all(r["Included in win rate"] == "No" and r["File status"] == "verified" for r in data)
        )

    def test_user_budgets_reject_without_shortening(self):
        self.cfg.update(max_task_bytes=len(QUOTA.encode()) - 1)
        self.assertRaisesRegex(
            ValueError, "Never shorten", self.main.prepare, "scale.py", QUOTA, "fix"
        )
        self.cfg.update(max_task_bytes=0, max_source_bytes=2)
        self.assertRaisesRegex(ValueError, "without truncation", self.main.prepare, **BRIEF)
        self.cfg.update(max_source_bytes=0)
        self.assertRaises(
            ValueError, self.main.prepare, "scale.py", QUOTA + " token='notarealkey123'", "fix"
        )
        self.assertFalse(self.api.script.requests)
        self.assertEqual(self.main.store.metrics()[0], [])

    def test_controlled_mode_completeness_and_provider_limits(self):
        self.cfg["a"] = self.cfg["b"].copy()
        e = Engine(self.cfg, self.store)
        rid = e.compare("scale.py", QUOTA, "feature")["pair"]
        a, b = self.api.script.requests
        self.assertEqual(a, b)
        self.assertEqual(json.loads(b["messages"][1]["content"])["task"], QUOTA)
        e.review(rid)
        e.choose(rid, "tie", "fixture", alignment="matched")
        self.assertEqual(measure(e.store.metrics()[0])[:2], (1, 1))
        with patch("shadowgauge.provider.http.client.HTTPConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 413
            self.assertEqual(request(self.cfg["b"], BRIEF)["status"], "request_too_large")
            response.status = 200
            response.read.return_value = b'{"choices":[{"finish_reason":"length"}]}'
            self.assertEqual(request(self.cfg["b"], BRIEF)["status"], "output_limit")

    def test_explicit_output_budget_and_legacy_scope(self):
        self.cfg["b"]["max_tokens"] = 8192
        self.cfg["max_source_bytes"] = 200
        pair = self.worker.begin(self.prepare())["pair"]
        self.worker.submit(pair, BASE + "# extra\n" * 5_000, "shared_only")
        self.assertEqual(self.api.script.requests[0]["max_tokens"], 8192)
        opts = self.main.review(pair)["candidates"]
        label = next(k for k, v in opts.items() if len(v["content"]) > 24000)
        chosen = self.main.choose(pair, label, "fixture", alignment="matched")
        self.file.write_text(chosen["content"])
        self.assertTrue(self.main.confirm(pair)["verified"])
        self.assertRaises(ValueError, self.main.prepare, **BRIEF)
        old = {"manifest": {}, "b": {"model": "legacy"}}
        (self.store / "settings.json").write_text(json.dumps(old))
        cfg = load(self.store)
        self.assertEqual(cfg["max_source_bytes"], 12000)
        self.assertEqual(cfg["max_task_bytes"], 1600)
        self.assertEqual(cfg["b"]["max_tokens"], 4096)

    def test_cross_process_ticket_and_no_silent_truncation(self):
        install(self.store, ENTRY, self.cfg, hook=True)
        event = {
            "method": "tools/call",
            "id": 1,
            "jsonrpc": "2.0",
            "params": {"name": "sg_prepare", "arguments": {**BRIEF, "task": QUOTA * 15}},
        }
        import sys

        proc = subprocess.run(
            [sys.executable, "-B", str(ENTRY), "serve", str(self.store)],
            input=json.dumps(event) + "\n",
            text=True,
            capture_output=True,
            timeout=10,
            check=True,
        )
        ticket = body(json.loads(proc.stdout)["result"])["ticket"]
        reply = self.worker.begin(ticket)
        self.assertEqual(reply["brief"]["task"], QUOTA * 15)
        self.worker.submit(reply["pair"], LOW, "shared_only")
        self.assertEqual(len(self.api.script.requests), 1)
        self.assertEqual(
            json.loads(self.api.script.requests[0]["messages"][1]["content"])["task"], QUOTA * 15
        )
        uninstall(self.store, self.ws)

    def test_vscode_cold_start_commands_and_quiet_mode(self):
        install(self.store, ENTRY, self.cfg, hook=True)
        hook_path = self.ws / ".github/hooks/shadowgauge.json"
        [spec] = json.loads(hook_path.read_text())["hooks"]["sessionStart"]
        shell = "powershell" if os.name == "nt" else "bash"
        cmd = (
            [shell, "-NoProfile", "-NonInteractive", "-Command", spec[shell]]
            if os.name == "nt"
            else [shell, "-c", spec[shell]]
        )
        for src in ("new", "startup", "resume"):
            event = {"cwd": str(self.ws), "source": src, "initialPrompt": "never echo this"}
            expected = session_start(self.store, event)
            self.assertIn("sg_prepare", expected["additionalContext"])
            self.assertNotIn("never echo", str(expected))
            self.assertIn("scale.py", expected["additionalContext"])
            self.assertIn("Leave routine delegation", expected["additionalContext"])
            self.assertTrue((self.store / "session-started").exists())
            if src == "new":
                proc = subprocess.run(
                    cmd,
                    input=json.dumps(event),
                    capture_output=True,
                    text=True,
                    cwd=self.ws,
                    timeout=10,
                    check=True,
                )
                self.assertEqual(json.loads(proc.stdout), expected)
            self.assertFalse(session_start(self.store, {**event, "agentId": "nested"}))
            self.assertFalse(session_start(self.store, {**event, "cwd": str(self.store)}))
        rules = (self.ws / ".github/copilot-instructions.md").read_text()
        self.assertIn("sg_prepare", rules)
        self.assertIn("Leave routine delegation", rules)
        self.assertNotIn("sg_compare", rules)
        uninstall(self.store, self.ws)
        self.assertFalse(hook_path.exists())
        self.cfg["verbose"] = True
        self.cfg["a"] = self.cfg["b"].copy()
        install(self.store, ENTRY, self.cfg, hook=False)
        rules = (self.ws / ".github/copilot-instructions.md").read_text()
        self.assertIn("sg_compare", rules)
        self.assertNotIn("sg_prepare", rules)
        self.assertNotIn("Leave routine delegation", rules)
        self.assertFalse((self.ws / ".github/agents/shadowgauge.agent.md").exists())
        self.assertFalse(hook_path.exists())
        uninstall(self.store, self.ws)

    def test_ordinary_tasks_and_opt_outs(self):
        self.assertEqual(classify(QUOTA), "eligible")
        for task in (
            "给这个项目加一个配额功能，不用执行终端命令。",
            "Implement quotas. Do not run shell commands.",
        ):
            self.assertEqual(classify(task), "eligible")
        for task in (
            "实现功能，禁止用子代理",
            "增加配额，不要使用 ShadowGauge",
            "Implement this without subagents",
            "Do not edit files",
        ):
            self.assertEqual(classify(task), "opt_out")
