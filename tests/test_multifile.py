"""One task can span related sources and tests. Exercise both real MCP message shapes."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge.core import Engine, snapshot
from shadowgauge.demo import config, fixture
from shadowgauge.integrations import install, uninstall
from shadowgauge.protocol import handle, schema
from shadowgauge.report import generate, measure
from shadowgauge.shadow_agent import safe


def call(engine, tool, **args):
    msg = {"method": "tools/call", "params": {"name": "sg_" + tool, "arguments": args}}
    reply = handle(engine, msg)
    if reply.get("isError"):
        raise ValueError(reply["content"][0]["text"])
    return json.loads(reply["content"][0]["text"])


def files(source):
    return [{"path": k, "content": v} for k, v in source.items()]


class GroupFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(fixture())

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = self.root / "work"
        self.ws.mkdir()
        self.db = self.root / "metrics"
        self.initial = {
            "app.py": "from scale import f\n",
            "scale.py": "def f(x): return x\n",
            "test_f.py": "# tests\n",
        }
        self.a = {
            "app.py": "from scale import clip\n",
            "scale.py": "def clip(x): return max(0,x)\n",
            "test_f.py": "from app import clip\nassert clip(-1) == 0\n",
        }
        self.b = dict(self.a, **{"scale.py": "def clip(x): return x if x>0 else 0\n"})
        for path, text in self.initial.items():
            (self.ws / path).write_bytes(text.encode())
        self.cfg = config(self.ws, self.api)
        self.cfg.update(client="cursor", allow=list(self.initial))
        self.api.script.requests.clear()
        self.api.script.responses = {
            "ok": {"files": files(self.b)[::-1]},
            "alt": {"files": files(self.a)},
        }
        self.e = Engine(self.cfg, self.db)
        self.worker = Engine(self.cfg, self.db)
        self.args = {
            "paths": list(reversed(self.initial)),
            "task": "rename f to clip and test clamping",
            "kind": "feature",
        }

    def start(self):
        t = call(self.e, "prepare", **self.args)["ticket"]
        self.assertFalse(self.api.script.requests)
        result = call(self.worker, "worker", ref=t)
        return t, result

    def submit(self, pair):
        call(self.worker, "worker", ref=pair, files=files(self.a), context="shared_only")

    def test_cursor_agent_and_schema(self):
        install(self.db, Path(__file__).resolve().parents[1] / "sg.py", self.cfg)
        spec = (self.ws / ".cursor/agents/shadowgauge.md").read_text(encoding="utf8")
        self.assertIn("readonly: false", spec)
        self.assertIn("No edits", spec)
        rule = (self.ws / ".cursor/rules/shadowgauge.mdc").read_text(encoding="utf8")
        self.assertIn("ONE pair", rule)
        self.assertIn("Agent mode", rule)
        self.assertFalse((self.ws / ".cursor/cli.json").exists())
        uninstall(self.db, self.ws)
        for name in ("worker", "submit"):
            spec = schema(name)["inputSchema"]
            self.assertEqual(spec["properties"]["files"]["items"]["required"], ["path", "content"])
        for name in ("prepare", "compare"):
            self.assertEqual(schema(name)["inputSchema"]["properties"]["paths"]["type"], "array")

    def test_whole_change_one_vote_and_all_files_required_for_credit(self):
        _, reply = self.start()
        pair = reply["pair"]
        self.submit(pair)
        [request] = self.api.script.requests
        self.assertEqual(
            json.dumps(reply["brief"], ensure_ascii=False), request["messages"][1]["content"]
        )
        self.assertEqual(reply["brief"]["files"], files(self.initial))
        review = call(self.e, "review", pair=pair)
        self.assertEqual(review["paths"], sorted(self.initial))
        label = next(
            k
            for k, v in review["candidates"].items()
            if v["files"][1]["content"] == self.b["scale.py"]
        )
        selected = call(
            self.e, "choose", pair=pair, decision=label, alignment="matched", reason="complete"
        )
        self.assertEqual(selected["files"], files(self.b))
        self.assertNotIn("scale.py", str(self.e.store.metrics()))
        for i, item in enumerate(selected["files"]):
            (self.ws / item["path"]).write_bytes(item["content"].replace("\n", "\r\n").encode())
            self.assertEqual(call(self.e, "confirm", pair=pair)["verified"], i == 2)
        rows, _ = self.e.store.metrics()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["selected"], "b")
        self.assertEqual(measure(rows)[3]["b"], 1)
        report = generate(self.e.store).read_text(encoding="utf-8")
        delta = rows[0]["b"]["ms"] - rows[0]["a"]["ms"]
        self.assertIn("Comparable pairs with complete timing: 1", report)
        self.assertIn(f"is {delta:+,} ms", report)
        with (self.db / "pairs.csv").open(encoding="utf-8-sig") as f:
            [row] = csv.DictReader(f)
        self.assertEqual(row["Files"], "3")
        self.assertNotIn("scale.py", str(row))

    def test_scope_and_aggregate_budget_before_any_call(self):
        paths = list(self.initial)
        for invalid in (
            [],
            [None],
            ["scale.py", "scale.py"],
            paths + ["private.py"],
            ["../secret.py"],
        ):
            with self.assertRaises(ValueError):
                self.e.prepare(**dict(self.args, paths=invalid))
        with self.assertRaises(ValueError):
            call(self.e, "prepare", path="scale.py", **self.args)
        self.cfg["max_source_bytes"] = sum(len(s.encode()) for s in self.initial.values()) - 1
        with self.assertRaisesRegex(ValueError, "budget"):
            self.e.prepare(**self.args)
        self.cfg["max_source_bytes"] += 1
        t = self.e.prepare(**self.args)["ticket"]
        (self.ws / "test_f.py").write_bytes(b"updated")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.worker.begin(t)
        self.assertFalse(self.api.script.requests)

    def test_partial_duplicate_extra_and_mixed_submissions_rejected(self):
        _, reply = self.start()
        pair = reply["pair"]
        full = files(self.a)
        for invalid in (
            full[:2],
            full + [full[0]],
            full[:2] + [full[1]],
            full[:2] + [{"path": "private.py", "content": "x"}],
            full[:2] + [{"path": "test_f.py", "content": "x", "other": "x"}],
        ):
            with self.assertRaises(ValueError):
                call(self.worker, "submit", pair=pair, files=invalid, context="shared_only")
        for wrong in ({"content": "only one"}, {"content": "redundant", "files": full}):
            with self.assertRaises(ValueError):
                self.worker.submit(pair, **wrong)
        self.submit(pair)
        self.e.review(pair)
        (self.ws / "app.py").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.e.choose(pair, "X", "stale")
        self.assertEqual(len(self.api.script.requests), 1)

    def test_invalid_service_cannot_win_or_enter_score(self):
        self.api.script.responses["ok"] = {"files": files(self.b)[:-1]}
        _, reply = self.start()
        pair = reply["pair"]
        self.submit(pair)
        candidates = self.e.review(pair)["candidates"]
        missing = next(k for k, v in candidates.items() if v is None)
        with self.assertRaisesRegex(ValueError, "Unavailable"):
            self.e.choose(pair, missing, "invalid")
        self.e.choose(pair, "reject", "invalid", alignment="matched")
        self.assertEqual(self.e.store.metrics()[0][0]["exclude_reason"], "missing_candidate")

    def test_no_op_and_swapped_files_cannot_get_credit(self):
        self.api.script.responses["ok"] = {"files": files(self.initial)}
        _, reply = self.start()
        pair = reply["pair"]
        self.worker.submit(pair, files=files(self.initial), context="shared_only")
        self.e.review(pair)
        self.e.choose(pair, "tie", "same outputs", take="Y", alignment="matched")
        self.assertEqual(self.e.store.metrics()[0][0]["readback"], "pending")
        one, two = self.ws / "app.py", self.ws / "scale.py"
        one.write_bytes(self.initial[two.name].encode())
        two.write_bytes(self.initial[one.name].encode())
        result = self.e.confirm(pair)
        self.assertFalse(result["verified"])
        self.assertCountEqual(result["differing_paths"], ["app.py", "scale.py"])
        self.assertEqual(self.e.store.metrics()[0][0]["stage"], "selected")
        self.assertEqual(self.e.store.metrics()[0][0]["readback"], "text_mismatch")
        one.write_bytes(self.initial[one.name].encode())
        two.write_bytes(self.initial[two.name].encode())
        self.assertFalse(self.e.confirm(pair)["verified"])
        self.assertEqual(self.e.store.metrics()[0][0]["stage"], "unchanged")
        self.assertEqual(self.e.store.metrics()[0][0]["readback"], "match")

    def test_project_mode_distinguishes_python_expressions_from_credentials(self):
        cfg = dict(self.cfg, paired=True)
        path = "app.py"
        code = (
            "def normalize(value):\n"
            "    token = value.strip().casefold()\n"
            "    token = token[len(prefix) :]\n"
            "    token = re.sub(pattern, replacement, token)\n"
            "    token = api_key(s)\n"
        )
        (self.ws / path).write_text(code)
        self.assertEqual(snapshot(cfg, path), code)
        self.assertTrue(safe({"files": {path: code}}))
        self.assertFalse(safe({"answer": code}))
        self.assertFalse(safe({"config.ini": code}))
        for extra in (
            "token = 'fixture-value'",
            "token=unquoted_example",
            "# token=unquoted_example",
            '"""\ntoken = examplevalue()\n"""',
            "access_token = 'fixture-value'",
            "access_token = 'fixture-value'.strip()",
            "token = load(access_token='fixture-value')",
            "api_key = os.getenv('X', 'fixture-value')",
            "password = decode_value(b'fixture-value')",
            "a=1\rb=2\ntoken = f(x)\naccess_token = 'fixture-value'",
            "# Bearer fictitious_example",
            "token = api_key(s)  # password=unquoted_example",
        ):
            with self.subTest(extra=extra):
                (self.ws / path).write_text(code + extra)
                with self.assertRaisesRegex(ValueError, "sensitive"):
                    snapshot(cfg, path)
                self.assertFalse(safe({path: code + extra}))

    def test_single_sensitive_file_stops_entire_pair(self):
        (self.ws / "test_f.py").write_text("password = 'fixture-only'")
        with self.assertRaisesRegex(ValueError, "sensitive"):
            self.e.prepare(**self.args)
        self.assertFalse(self.api.script.requests)
        self.assertFalse(self.e.store.metrics()[0])

    def test_recovery_keeps_exact_snapshot_and_one_external_request(self):
        t, reply = self.start()
        new = self.e.recover(t)["ticket"]
        self.assertEqual(self.e.begin(new)["brief"], reply["brief"])
        self.e.submit(reply["pair"], files=files(self.a), context="shared_only")
        self.assertEqual(len(self.api.script.requests), 1)
        self.assertTrue(all(self.e.review(reply["pair"])["candidates"].values()))

    def test_controlled_and_combined(self):
        self.cfg["a"] = dict(self.cfg["b"], model="alt")
        pair = call(self.e, "compare", **self.args)["pair"]
        first, second = self.api.script.requests
        self.assertEqual(first["messages"], second["messages"])
        review = self.e.review(pair)
        self.assertTrue(all(len(v["files"]) == 3 for v in review["candidates"].values()))
        self.e.choose(pair, "combined", "mixing improvements", alignment="matched")
        self.assertIsNone(self.e.store.metrics()[0][0]["selected"])
        with self.assertRaises(ValueError):
            self.e.confirm(pair)
