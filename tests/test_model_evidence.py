import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from shadowgauge.core import digest
from shadowgauge.observe import enrich_pairs, paired_models, pending_tools


class ModelsTest(unittest.TestCase):
    def call(self, agent, model, pair):
        name = "sg_worker" if agent else "sg_choose"
        key = "ref" if agent else "pair"
        return (
            "tool.execution_start",
            None,
            {
                "model": model,
                "mcpToolName": name,
                "mcpServerName": "shadowgauge",
                "arguments": {key: pair, "content": "private"},
            },
            agent,
        )

    def test_interleaved_workers_choose_by_pair_and_agent(self):
        x, y = "1" * 24, "2" * 24
        events = [
            (
                "subagent.started",
                None,
                {"modelSelectionSource": "session_inheritance"},
                "a",
            ),
            self.call("a", "large", "0" * 32),
            self.call("b", "small", y),
            self.call("a", "large", x),
            ("subagent.completed", None, {"totalTokens": 587}, "a"),
            self.call(None, "large", x),
            self.call(None, "large", y),
        ]
        result = {pair: (judge, worker) for pair, judge, worker in paired_models(events)}
        self.assertEqual(
            result,
            {
                x: (
                    "large",
                    {
                        "model": "large",
                        "selection_source": "session_inheritance",
                        "host_total_tokens": 587,
                    },
                ),
                y: ("large", {"model": "small"}),
            },
        )
        ambiguous = list(paired_models([self.call("a", "one", x), self.call("b", "two", x)]))
        self.assertEqual(ambiguous, [(x, None, {"model": None})])

    def test_local_evidence_requires_exact_workspace_and_call(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "state" / "test" / "events.jsonl"
            path.parent.mkdir(parents=True)
            pair = "c" * 24
            events = [
                ("session.start", None, {"context": {"cwd": str(root)}}, None),
                self.call("a", "small", pair),
                self.call(None, "large", pair),
            ]
            path.write_text(
                "\n".join(
                    json.dumps(
                        {
                            "type": t,
                            "timestamp": "2026-01-01T00:00:00Z",
                            "agentId": a,
                            "data": d,
                        }
                    )
                    for t, _, d, a in events
                ),
                encoding="utf8",
            )
            r = {
                "id": pair,
                "ts": 0,
                "client": "vscode",
                "mode": "native",
                "a": {"status": "ok"},
                "requested_worker_model": "wrong",
            }
            enrich_pairs(root / "other", [r], root / "state")
            self.assertNotIn("same_model", r)
            enrich_pairs(root, [r], root / "state")
            self.assertFalse(r["same_model"])
            self.assertEqual(r["a"]["model"], "small")
            self.assertEqual(r["judge_model"], "large")
            self.assertNotIn("private", str(r))

    def test_pending_tool_matches_session_and_permission_result(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "state" / "s1" / "events.jsonl"
            path.parent.mkdir(parents=True)

            def add(kind, agent=None, **data):
                with path.open("a", encoding="utf8") as f:
                    print(
                        json.dumps(
                            {
                                "type": kind,
                                "agentId": agent,
                                "timestamp": "2026-01-01T00:00:00Z",
                                "data": data,
                            }
                        ),
                        file=f,
                    )

            add("session.start", sessionId="s1", context={"cwd": str(root)})
            req = {"serverName": "shadowgauge", "toolName": "shadowgauge-sg_prepare"}
            add("permission.requested", requestId="1", permissionRequest=req)
            add(
                "permission.requested",
                requestId="2",
                permissionRequest={**req, "serverName": "other"},
            )
            add(
                "permission.requested",
                agent="child",
                requestId="3",
                permissionRequest={**req, "toolName": "shadowgauge-sg_worker"},
            )
            args = root, digest("s1"), 0, root / "state"
            self.assertEqual(pending_tools(*args), ["sg_prepare", "sg_worker"])
            add("abort", agent="child")
            self.assertIsNone(pending_tools(root, digest("s2"), 0, root / "state"))
            self.assertEqual(pending_tools(*args), ["sg_prepare"])
            self.assertEqual(pending_tools(root, digest("s1"), 3e9, root / "state"), [])
            add("permission.completed", requestId="1")
            self.assertEqual(pending_tools(*args), [])

    def test_requested_model_and_actual_dispatch_are_distinct(self):
        x, y = "c" * 24, "d" * 24
        events = [
            (
                "tool.execution_start",
                None,
                {
                    "toolName": "task",
                    "toolCallId": "ca",
                    "model": "large",
                    "arguments": {
                        "model": "small",
                        "agent_type": "shadowgauge",
                        "prompt": "secret",
                    },
                },
                None,
            ),
            (
                "tool.execution_start",
                None,
                {
                    "toolName": "task",
                    "toolCallId": "cb",
                    "model": "medium",
                    "arguments": {"agent_type": "shadowgauge-light", "prompt": "secret"},
                },
                None,
            ),
            ("subagent.started", None, {"toolCallId": "cb"}, "b"),
            ("subagent.started", None, {"toolCallId": "ca"}, "a"),
            self.call("a", "large", x),
            self.call("b", "other", y),
            self.call(None, "judge", x),
        ]
        result = {p: w for p, _, w in paired_models(events)}
        self.assertEqual(
            result[x],
            {
                "model": "large",
                "dispatch_model": "large",
                "task_model": "small",
                "task_agent": "shadowgauge",
            },
        )
        self.assertEqual(
            result[y],
            {
                "model": "other",
                "dispatch_model": "medium",
                "task_model": None,
                "task_agent": "shadowgauge-light",
            },
        )
