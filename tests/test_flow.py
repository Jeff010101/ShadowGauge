import io
import json
import os
import secrets
import shlex
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import tomllib

from shadowgauge.core import Engine, Store, read_allowed, service_label
from shadowgauge.demo import BASE, BOTH, BRIEF, KEY, LOW, TASK, config, fixture
from shadowgauge.integrations import CLIENTS, classify, install, load, nudge, uninstall
from shadowgauge.protocol import handle, serve
from shadowgauge.provider import endpoint
from shadowgauge.report import generate, measure, pct

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "sg.py"


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ctx = fixture()
        cls.server = ctx.__enter__()
        cls.addClassCleanup(ctx.__exit__, None, None, None)

    def setUp(self):
        parent = (ROOT / ".shadowgauge" / "checks").resolve()
        self.root = parent / secrets.token_hex(12)
        self.ws = self.root / "project with spaces"
        self.ws.mkdir(parents=True)
        self.store = self.root / "state"
        self.code = self.ws / "scale.py"
        self.code.write_text(BASE, encoding="utf8")
        self.cfg = config(self.ws, self.server)
        self.e = Engine(self.cfg, self.store)

    def tearDown(self):
        self.assertEqual(self.root.resolve().parent, (ROOT / ".shadowgauge/checks").resolve())
        self.assertRegex(self.root.name, "^[0-9a-f]{24}$")
        shutil.rmtree(self.root)

    def begin(self, **kwargs):
        return self.e.begin(self.e.prepare(**kwargs)["ticket"])

    def ready(self):
        rid = self.begin(**BRIEF)["pair"]
        self.e.submit(rid, LOW, "shared_only")
        return rid

    def test_matching_take_is_redundant_but_conflicting_votes_fail(self):
        rid = self.ready()
        self.e.review(rid)
        with self.assertRaises(ValueError):
            self.e.choose(rid, "X", "conflict", take="Y", alignment="matched")
        self.e.choose(rid, "Y", "one winner", take="Y", alignment="matched")
        rows, _ = self.e.store.metrics()
        self.assertIn(rows[0]["decision"], ("a", "b"))
        self.assertEqual(rows[0]["decision"], rows[0]["selected"])
        self.assertTrue(rows[0]["score_eligible"])

    def test_blind_parent_does_not_write(self):
        rid = self.ready()
        parent = Engine(self.cfg, self.store)
        out = parent.review(rid)
        opts = out["candidates"]
        self.assertEqual(set(opts), {"X", "Y"})
        self.assertNotIn("demo-ok", json.dumps(out))
        label = next(k for k in opts if opts[k]["content"] == BOTH)
        chosen = parent.choose(rid, label, "clips both ends", alignment="matched")
        self.assertEqual(chosen["content"], BOTH)
        self.assertEqual(self.code.read_text(), BASE)
        self.assertFalse(parent.confirm(rid)["verified"])
        with self.assertRaises(ValueError):
            parent.choose(rid, label, "second vote")
        self.code.write_text(chosen["content"])
        self.assertTrue(parent.confirm(rid)["verified"])
        rows, _ = parent.store.metrics()
        judged, valid, counts, verified = measure(rows)
        self.assertEqual((judged, valid, counts["b"], verified["b"]), (1, 1, 1, 1))
        with self.e.store.db() as db:
            raw = db.execute("SELECT data FROM runs").fetchone()[0]
        for item in ("scale.py", "clamp", "clips both ends", "payload", os.environ[KEY]):
            self.assertNotIn(item, raw)

    def test_replay_and_stale_snapshot(self):
        rid = self.ready()
        self.assertRaises(ValueError, self.e.submit, rid, BOTH)
        self.assertRaises(ValueError, self.e.choose, rid, "X", "no prior review")
        self.e.review(rid)
        self.code.write_text("current\n")
        self.assertRaises(ValueError, self.e.choose, rid, "X", "stale")
        self.assertEqual(self.code.read_text(), "current\n")

    def test_identical_explicit_pair_keeps_readback_without_worker_credit(self):
        rid = self.begin(**BRIEF)["pair"]
        self.e.submit(rid, BOTH, "shared_only")
        self.e.review(rid)
        self.e.choose(rid, "X", "same", alignment="matched")
        self.code.write_text(BOTH)
        self.assertTrue(self.e.confirm(rid)["verified"])
        rows, _ = self.e.store.metrics()
        self.assertTrue(rows[0]["identical"])
        self.assertEqual(measure(rows), (1, 1, {"same": 1}, {"same": 1}))

    def test_one_sided_failure_not_a_win(self):
        self.cfg["b"]["model"] = "unavailable"
        rid = self.ready()
        opts = self.e.review(rid)["candidates"]
        absent = next(k for k in opts if not opts[k])
        self.assertRaises(ValueError, self.e.choose, rid, absent, "bad")
        self.assertRaises(ValueError, self.e.choose, rid, "tie", "bad")
        self.e.choose(rid, next(k for k in opts if opts[k]), "fallback")
        rows, _ = self.e.store.metrics()
        self.assertEqual(rows[0]["b"]["status"], "http_429")
        self.assertEqual(measure(rows)[:2], (1, 0))
        self.assertEqual(pct(0, 0), "—")

    def test_timeout_bounds_native_wait(self):
        self.cfg["b"].update(model="delay", timeout=1)
        t = time.monotonic()
        rid = self.ready()
        self.assertLess(time.monotonic() - t, 1.35)
        self.assertEqual(self.e.store.metrics()[0][0]["b"]["status"], "timeout")
        self.assertEqual(len([v for v in self.e.review(rid)["candidates"].values() if v]), 1)

    def test_expired_response_does_not_reopen_sqlite(self):
        from shadowgauge.core import start_request

        with (
            patch("shadowgauge.core.time.monotonic", side_effect=[20.0, 21.1]),
            patch("shadowgauge.core.timed_request", return_value={"status": "timeout"}),
            patch.object(self.e, "_save_candidate") as save,
        ):
            job = start_request({"timeout": 1}, {}, save)
            self.assertEqual(job.result(timeout=2)["status"], "timeout")
            save.assert_not_called()

    def test_tie_combined_reject(self):
        for decision in ("tie", "combined", "reject"):
            rid = self.ready()
            self.e.review(rid)
            res = self.e.choose(
                rid, decision, "judge", alignment="matched", take="Y" if decision == "tie" else ""
            )
            self.assertEqual("content" in res, decision == "tie")
        rows, _ = self.e.store.metrics()
        self.assertEqual(measure(rows)[2], {"tie": 1, "combined": 1, "reject": 1})

    def test_true_overlapping_attempts(self):
        started, allowed = threading.Event(), threading.Event()

        def mock_request(s, brief):
            self.assertEqual(brief["content"], BASE)
            started.set()
            self.assertTrue(allowed.wait(2))
            return {"status": "ok", "content": BOTH, "ms": 50}

        with patch("shadowgauge.core.timed_request", mock_request):
            rid = self.begin(**BRIEF)["pair"]
            self.assertTrue(started.wait(1))
            allowed.set()
            self.e.submit(rid, LOW, "shared_only")
        self.assertEqual(self.e.store.metrics()[0][0]["b"]["status"], "ok")

    def test_controlled_api_pair(self):
        svc = {**self.cfg["b"], "model": "native-api"}
        self.cfg["a"] = dict(svc, price=[1, 2])
        rid = self.e.compare(**BRIEF)["pair"]
        self.assertEqual(
            {p["content"] for p in self.e.review(rid)["candidates"].values()}, {BOTH, LOW}
        )
        metrics = self.e.store.metrics()[0][0]
        self.assertEqual(metrics["mode"], "api")
        self.assertEqual(metrics["a"]["input"], metrics["b"]["input"])
        self.assertGreater(metrics["a"]["estimated_usd"], 0)
        names = {t["name"] for t in handle(self.e, {"method": "tools/list"})["tools"]}
        self.assertEqual(names, {"sg_compare", "sg_review", "sg_choose", "sg_confirm"})
        self.assertRaises(
            ValueError, handle, self.e, {"method": "tools/call", "params": {"name": "sg_begin"}}
        )

    def test_guardrails(self):
        for url in (
            "http://example.com/v1/chat/completions",
            "https://a:b@localhost/chat/completions",
            "https://example.org/chat/completions?token=private",
            "https://example.org/v1",
        ):
            self.assertRaises(ValueError, endpoint, url)
        for path in (
            "/etc/passwd",
            ".env",
            "other.py",
            "a/../scale.py",
            r"..\scale.py",
            "C:/scale.py",
        ):
            self.assertRaises(ValueError, read_allowed, self.cfg, path)
        self.cfg["max_source_bytes"] = 12000
        for raw in ("token='veryprivatevalue'", "x" * 12_001, "x\0"):
            self.code.write_text(raw)
            self.assertRaises(ValueError, self.begin, **BRIEF)
        self.code.write_text(BASE)
        self.cfg["b"]["key_env"] = "SG_NO_KEY_EXPECTED"
        self.assertRaises(ValueError, self.begin, **BRIEF)
        self.assertEqual(self.e.store.metrics()[0], [])

    def test_budget_shared_across_workers(self):
        self.cfg["limit"] = 1
        self.ready()
        self.assertRaises(
            ValueError, Engine(self.cfg, self.store).begin, self.e.prepare(**BRIEF)["ticket"]
        )

    def test_nudge_and_privacy(self):
        for q in [
            "不要使用 subagent 来实现",
            "只讨论如何开发",
            "Fix typo",
            "How to implement it?",
            "修改密码",
            "hello",
        ]:
            self.assertNotEqual(classify(q), "eligible", q)
        for q in ["修复范围处理，并补充测试", "Implement the CSV reader", "重构解析逻辑"]:
            self.assertEqual(classify(q), "eligible")
        event = {"hook_event_name": "UserPromptSubmit", "prompt": TASK}
        self.assertFalse(nudge(self.store, {**event, "agent_id": "nested"}))
        msg = nudge(self.store, event)["hookSpecificOutput"]["additionalContext"]
        tag = msg.split()[2].rstrip(".")
        self.cfg["b"]["model"] = "<script>invalid</script>"
        rid = self.begin(**BRIEF, opportunity=tag)["pair"]
        self.e.submit(rid, LOW, "shared_only")
        stats = self.e.store.metrics()
        self.assertEqual(stats[1][0][2], 1)
        report = generate(self.e.store).read_text(encoding="utf-8")
        self.assertNotIn("<script>", report)
        self.assertNotIn("clamp", report)
        self.assertNotIn("scale.py", report)
        self.assertIn("Local simulated data", report)

    def test_installer_round_trip(self):
        files = {
            ".codex/config.toml": b"model = 'example'\r\n",
            "AGENTS.md": b"Original\r\n",
            ".vscode/mcp.json": b'{"servers":{"keep":{}}}',
            ".cursor/mcp.json": b"{}",
        }
        for path, raw in files.items():
            dest = self.ws / path
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(raw)
        for client in CLIENTS:
            self.cfg.update(client=client, paired=client == "claude")
            paths = install(self.store, ENTRY, self.cfg, hook=client in ("codex", "claude"))
            self.assertEqual(load(self.store)["client"], client)
            for path in paths:
                text = (self.ws / path).read_text(encoding="utf-8")
                self.assertNotIn(os.environ[KEY], text)
                if path.endswith(".toml"):
                    tomllib.loads(text)
                if path.endswith(".json"):
                    json.loads(text)
                if path.endswith("hooks.json"):
                    data = json.loads(text)
                    self.assertIn("UserPromptSubmit", data["hooks"])
            self.assertRaises(ValueError, install, self.store, ENTRY, self.cfg)
            uninstall(self.store, self.ws)
            for path, raw in files.items():
                self.assertEqual((self.ws / path).read_bytes(), raw)
            for path in set(paths) - set(files):
                self.assertFalse((self.ws / path).exists())

    def test_installer_leaves_edited_config_alone(self):
        install(self.store, ENTRY, self.cfg)
        doc = self.ws / "AGENTS.md"
        doc.write_text("manually changed")
        self.assertRaises(ValueError, uninstall, self.store, self.ws)
        self.assertEqual(doc.read_text(), "manually changed")

    def test_paired_mcp_slow_worker_does_not_block_ping_or_other_submissions(self):
        slow, fast = [self.begin(**BRIEF)["pair"] for _ in range(2)]
        self.e.cfg["paired"] = True
        started, release = threading.Event(), threading.Event()
        submit = self.e.submit

        def gated(pair, *args, **kwargs):
            if pair == slow:
                started.set()
                if not release.wait(5):
                    raise RuntimeError("Reader blocked")
            return submit(pair, *args, **kwargs)

        class Output(io.BytesIO):
            def write(self, buf):
                size = super().write(buf)
                if json.loads(buf)["id"] == "fast":
                    release.set()
                return size

        def request(rid, name, **args):
            return json.dumps(
                {
                    "id": rid,
                    "method": "tools/call",
                    "params": {
                        "name": name,
                        "arguments": {**args, "content": LOW, "context": "shared_only"},
                    },
                }
            ).encode()

        def requests():
            yield request("slow", "sg_worker", ref=slow)
            self.assertTrue(started.wait(5))
            yield b'{"method":"notifications/initialized"}'
            yield b'{"method":"ping","id":0}'
            yield request("fast", "sg_submit", pair=fast)

        out = Output()
        with patch.object(self.e, "submit", gated):
            serve(self.e, reader=requests(), writer=out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [0, "fast", "slow"])
        self.assertEqual(replies[0]["result"], {})
        for reply, pair in zip(replies[1:], (fast, slow)):
            self.assertEqual(json.loads(reply["result"]["content"][0]["text"])["pair"], pair)

    def test_mcp_subprocess_for_every_client(self):
        for client in CLIENTS:
            self.cfg.update(client=client, paired=client == "claude")
            install(self.store, ENTRY, self.cfg, hook=client == "claude")
            if client == "codex":
                spec = tomllib.loads((self.ws / ".codex/config.toml").read_text())["mcp_servers"][
                    "shadowgauge"
                ]
            else:
                filename = ".mcp.json" if client == "claude" else f".{client}/mcp.json"
                spec = json.loads((self.ws / filename).read_text())[
                    "servers" if client == "vscode" else "mcpServers"
                ]["shadowgauge"]
            requests = [
                {"method": "initialize", "id": 1, "params": {"protocolVersion": "2025-06-18"}},
                {"method": "notifications/initialized"},
                {"method": "tools/list", "id": 2},
            ]
            raw = "".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests)
            proc = subprocess.run(
                [spec["command"], *spec["args"]],
                input=raw,
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
                cwd=self.ws,
            )
            result = list(map(json.loads, proc.stdout.splitlines()))
            self.assertEqual(result[0]["result"]["protocolVersion"], "2025-06-18")
            names = {t["name"] for t in result[1]["result"]["tools"]}
            self.assertEqual(
                names,
                {
                    "sg_prepare",
                    "sg_recover",
                    "sg_begin",
                    "sg_submit",
                    "sg_worker",
                    "sg_review",
                    "sg_choose",
                    "sg_confirm",
                }
                | ({"sg_dispatch", "sg_inspect"} if client == "claude" else set()),
            )
            uninstall(self.store, self.ws)

    def test_expiry(self):
        self.ready()
        with self.e.store.db() as db:
            db.execute("UPDATE runs SET ts=0")
        with Store(self.store).db() as db:
            data = db.execute("SELECT data FROM runs").fetchone()[0]
        self.assertNotIn("payload", data)

    def test_installed_prompt_hook(self):
        install(self.store, ENTRY, self.cfg, hook=True)
        config_file = self.ws / ".codex/hooks.json"
        command = json.loads(config_file.read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0][
            "command"
        ]
        for text, expected in (
            ("修复两个模块，然后补充测试。", True),
            ("只讨论，不要改代码", False),
        ):
            event = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": text})
            proc = subprocess.run(
                command if os.name == "nt" else shlex.split(command),
                cwd=self.ws,
                input=event,
                text=True,
                capture_output=True,
                check=True,
                timeout=8,
            )
            self.assertEqual("hookSpecificOutput" in json.loads(proc.stdout), expected)
        self.assertEqual(len(self.e.store.metrics()[1]), 2)
        self.assertNotIn("修复".encode(), self.e.store.path.read_bytes())

    def test_service_identity_is_separate_from_model(self):
        self.cfg["fixture"] = False
        self.cfg["a"] = dict(self.cfg["b"], url="https://other.invalid/v1/chat/completions")
        self.assertNotEqual(service_label(self.cfg, "a"), service_label(self.cfg, "b"))
        self.assertNotIn("other.invalid", service_label(self.cfg, "a"))

    def test_two_independent_delegations(self):
        self.cfg["allow"].append("second.py")
        (self.ws / "second.py").write_text(BASE)
        one = self.begin(**BRIEF)["pair"]
        two = self.begin(path="second.py", task=TASK, kind="test")["pair"]
        self.e.submit(two, BOTH)
        self.e.submit(one, LOW)
        self.assertEqual(self.e.review(one)["path"], "scale.py")
        self.assertEqual(self.e.review(two)["path"], "second.py")
        self.assertEqual(len(self.e.store.metrics()[0]), 2)


if __name__ == "__main__":
    unittest.main()
