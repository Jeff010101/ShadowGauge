import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge.context_report import READS, WRITES
from shadowgauge.core import digest
from shadowgauge.observe import PILOT, summaries

READ, WRITE = min(READS), min(WRITES)
SID, PROMPT = "raw-session-1234", "secret prompt text xyz"


def ts(s):
    return f"2024-05-01T10:00:{s:02d}+00:00"


def ev(typ, s, data=None, eid=None):
    e = {"type": typ, "timestamp": ts(s), "data": data or {}}
    if eid is not None:
        e["id"] = eid
    return json.dumps(e)


class ObserveTest(unittest.TestCase):
    def setUp(self):
        self._a, self._b = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.root, self.state = Path(self._a.name), Path(self._b.name)

    def tearDown(self):
        self._a.cleanup()
        self._b.cleanup()

    def start(self, cwd=None, sid=SID):
        return ev(
            "session.start",
            0,
            {
                "sessionId": sid,
                "selectedModel": "gpt-x",
                "reasoningEffort": "high",
                "context": {"cwd": str(cwd or self.root)},
            },
            "s",
        )

    def write(self, lines, name="a", tail=""):
        d = self.state / name
        d.mkdir()
        (d / "events.jsonl").write_text("\n".join(lines) + "\n" + tail, encoding="utf-8")

    def run_(self, since=0):
        return list(summaries(self.root, since, state_dir=self.state))

    def full(self):
        return [
            self.start(),
            ev("user.message", 1, {"content": PROMPT}, "u1"),
            ev("user.message", 1, {"content": PROMPT}, "u1"),
            ev(
                "hook.end",
                1,
                {"success": True, "output": {"additionalContext": PILOT + " ctx"}},
                "h",
            ),
            ev("assistant.turn_start", 2, {}, "t1"),
            ev("tool.execution_start", 3, {"toolCallId": "c1", "toolName": READ}, "r1"),
            ev(
                "tool.execution_complete",
                4,
                {
                    "toolCallId": "c1",
                    "toolTelemetry": {"metrics": {"result_token_count": 50}},
                },
                "r2",
            ),
            ev("tool.execution_start", 5, {"toolCallId": "c2", "toolName": WRITE}, "w1"),
            ev("assistant.turn_end", 6, {}, "e1"),
            ev("user.message", 7, {"content": PROMPT}, "u2"),
            ev("assistant.turn_start", 8, {}, "t2"),
            ev("assistant.turn_end", 11, {}, "e2"),
            ev(
                "session.shutdown",
                12,
                {
                    "totalNanoAiu": 7,
                    "modelMetrics": {
                        "gpt-x": {
                            "usage": {
                                "inputTokens": 10,
                                "outputTokens": 5,
                                "reasoningTokens": -1,
                            }
                        }
                    },
                },
                "z",
            ),
        ]

    def test_multi_turn_timing_packet_dedup_metrics(self):
        self.write(self.full())
        [s] = self.run_()
        self.assertEqual((s["messages"], s["turns"]), (2, 2))
        self.assertTrue(s["complete"])
        self.assertFalse(s["interrupted"])
        self.assertEqual(s["wall_s"], 10.0)
        self.assertEqual(s["first_edit_s"], 4.0)
        self.assertTrue(s["packet"])
        self.assertEqual((s["reads"], s["read_tokens"], s["writes"]), (1, 50, 1))
        self.assertEqual(s["copilot_nano_aiu"], 7)
        self.assertEqual(s["copilot_usage"], {"inputTokens": 10, "outputTokens": 5})
        self.assertEqual((s["model"], s["effort"]), ("gpt-x", "high"))
        self.assertFalse(s["model_changed"])
        self.assertEqual((s["errors"], s["questions"]), (0, 0))

    def test_privacy(self):
        self.write(self.full())
        [s] = self.run_()
        self.assertEqual(s["session"], digest(SID))
        blob = json.dumps(s)
        for bad in (PROMPT, SID, str(self.root), str(self.state)):
            self.assertNotIn(bad, blob)

    def test_wrong_cwd_and_date(self):
        self.write([self.start(cwd=self.state)] + self.full()[1:])
        self.assertEqual(self.run_(), [])
        self.write(self.full(), name="new")
        self.assertEqual(self.run_(since=4102444800), [])
        self.assertEqual(len(self.run_()), 1)

    def test_incomplete_and_partial(self):
        self.write(self.full()[:5], tail='{"type": "assistant.turn_end", "timest')
        [s] = self.run_()
        self.assertFalse(s["complete"])
        self.assertFalse(s["interrupted"])
        self.assertIsNone(s["wall_s"])
        self.assertEqual(s["turns"], 1)

    def test_missing_usage(self):
        self.write(self.full()[:-1])
        [s] = self.run_()
        self.assertIsNone(s["copilot_usage"])
        self.assertIsNone(s["copilot_nano_aiu"])

    def test_no_user_message_skipped(self):
        self.write([self.start()])
        self.assertEqual(self.run_(), [])


if __name__ == "__main__":
    unittest.main()
