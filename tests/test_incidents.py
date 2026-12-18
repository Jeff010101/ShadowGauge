import json
import unittest

from shadowgauge.pilot_report import incidents

SECRET = "SECRET-prompt /home/alice/private.py"
GROUPS = {
    "http_429": "rate_limit",
    "http_500": "upstream",
    "timeout": "transport",
    "connection_error": "transport",
    "invalid_format": "response",
    "invalid_anchors": "response",
    "stale": "local",
    "started": "unknown",
}


def call(status, **extra):
    return {
        "kind": "edit",
        "status": status,
        "error": SECRET,
        "path": SECRET,
        "prompt": SECRET,
        **extra,
    }


class IncidentsTest(unittest.TestCase):
    def test_status_groups(self):
        rows = [{"session": "s1", "calls": [call(s) for s in GROUPS]}]
        out = incidents(rows)
        self.assertIsInstance(out, list)
        self.assertEqual([i["status"] for i in out], list(GROUPS))
        self.assertEqual([i["group"] for i in out], list(GROUPS.values()))

    def test_skips_non_failures_and_empty_rows(self):
        rows = [{"session": "s1", "calls": [call("proposed"), call("advice")]}, {"session": "s2"}]
        self.assertEqual(incidents(rows), [])

    def test_fields(self):
        sid = "abcdefghijklmnopqrstuvwxyz"
        rows = [{"session": sid, "calls": [call("timeout", ms=42, model="m1"), call("stale")]}]
        first, second = incidents(rows)
        self.assertEqual(
            first,
            {
                "session": sid[:12],
                "kind": "edit",
                "status": "timeout",
                "group": "transport",
                "ms": 42,
                "model": "m1",
            },
        )
        self.assertEqual(second["session"], "abcdefghijkl")
        self.assertNotIn("ms", second)
        self.assertNotIn("model", second)

    def test_private_text_omitted(self):
        rows = [
            {
                "session": "s1",
                "prompt": SECRET,
                "path": SECRET,
                "calls": [call(s, ms=1) for s in GROUPS],
            }
        ]
        out = incidents(rows)
        self.assertEqual(len(out), len(GROUPS))
        self.assertNotIn("SECRET", json.dumps(out, ensure_ascii=False))
        self.assertNotIn("/home/alice", json.dumps(out))
        for item in out:
            self.assertTrue(set(item) <= {"session", "kind", "status", "group", "ms", "model"})


if __name__ == "__main__":
    unittest.main()
