import json
import tempfile
import unittest
from pathlib import Path

from shadowgauge.pilot_report import make_report, verify_report


def _rows():
    return [
        {
            "session": "s-native-0001",
            "mode": "compare",
            "policy": "p1",
            "assigned_policy": "p1",
            "arm": "native",
            "category": "fix",
            "complete": True,
            "wall_s": 12.5,
            "messages": 4,
            "started": 1700000000,
        },
        {
            "session": "s-hybrid-0002",
            "mode": "compare",
            "policy": "p1",
            "assigned_policy": "p1",
            "arm": "hybrid",
            "category": "fix",
            "complete": True,
            "wall_s": 9.0,
            "messages": 3,
            "started": 1700000100,
            "calls": [
                {
                    "kind": "fix",
                    "status": "http_429",
                    "model": "m1",
                    "ms": 120,
                    "started": 1700000101,
                },
                {
                    "kind": "fix",
                    "status": "deadline",
                    "model": "m1",
                    "ms": 5000,
                    "started": 1700000102,
                },
                {"kind": "fix", "status": "proposed", "model": "m1"},
            ],
        },
    ]


class ReplayTest(unittest.TestCase):
    def _save(self, rows):
        with tempfile.TemporaryDirectory() as tmp:
            make_report(rows, tmp)
            return json.loads((Path(tmp) / "pilot.json").read_text(encoding="utf-8"))

    def test_failed_calls_produce_incidents_and_verify(self):
        saved = self._save(_rows())
        statuses = {i["status"] for i in saved["incidents"]}
        self.assertIn("http_429", statuses)
        self.assertIn("deadline", statuses)
        self.assertEqual(verify_report(saved), [])

    def test_late_meter_is_separate_from_delivery_and_can_be_recomputed(self):
        rows = _rows()
        call = rows[1]["calls"][1]
        call.update(request_ms=7100, request_status="ok", input=10, output=4)
        saved = self._save(rows)
        late = next(i for i in saved["incidents"] if i["status"] == "deadline")
        self.assertEqual((late["group"], late["ms"]), ("local", 5000))
        self.assertEqual((late["request_status"], late["request_ms"]), ("ok", 7100))
        self.assertEqual(verify_report(saved), [])
        late["request_ms"] += 1
        self.assertIn("incidents", verify_report(saved))
        call.update(request_status="<unknown>", request_ms=-2)
        self.assertNotIn("request_status", json.dumps(self._save(rows)["incidents"]))

    def test_malformed_check_values_remain_in_raw_rows_only(self):
        rows = _rows()
        rows[0].update(independent=None, generated=True)
        rows[1].update(independent="pass", generated="fail")
        rows.append(dict(rows[1], session="another", independent=[], generated={}))
        saved = self._save(rows)
        self.assertEqual(saved["rows"], rows)
        self.assertEqual(verify_report(saved), [])
        total = saved["aggregates"]["total"]
        self.assertEqual(total["independent"], {"pass": 1, "unknown": 2})
        self.assertEqual(total["generated"], {"fail": 1, "unknown": 2})
        self.assertEqual(saved["comparisons"][0]["hybrid"]["independent"]["unknown"], 1)

    def test_unmeasured_comparisons_verify(self):
        rows = [
            {
                "session": "n1",
                "mode": "compare",
                "policy": "p",
                "assigned_policy": "p",
                "arm": "native",
            },
            {
                "session": "h1",
                "mode": "compare",
                "policy": "p",
                "assigned_policy": "p",
                "arm": "hybrid",
            },
        ]
        saved = self._save(rows)
        self.assertEqual(len(saved["comparisons"]), 1)
        difference = saved["comparisons"][0]["difference"]
        self.assertIsNone(difference["parent_tokens"])
        self.assertIsNone(difference["combined_tokens"])
        self.assertEqual(verify_report(saved), [])

        unknown = [{k: v for k, v in r.items() if "policy" not in k} for r in rows]
        saved = self._save(unknown)
        self.assertEqual(saved["comparisons"][0]["policy"], "unknown")
        self.assertTrue(all(v is None for v in saved["comparisons"][0]["difference"].values()))
        self.assertEqual(verify_report(saved), [])

    def test_missing_and_changed_sections_in_report_order(self):
        saved = self._save(_rows())
        for key in ("incidents", "comparisons", "aggregates"):
            broken = saved.copy()
            del broken[key]
            self.assertEqual(verify_report(broken), [key])
        saved["aggregates"]["total"]["sessions"] += 1
        saved["comparisons"] = []
        saved["incidents"] = []
        self.assertEqual(verify_report(saved), ["incidents", "comparisons", "aggregates"])

    def test_only_legacy_reports_can_omit_missing_counts(self):
        saved = self._save([dict(r, block=1, block_size=2) for r in _rows()])
        blocks = saved["comparisons"][0]["blocks"]
        self.assertEqual(saved["report_version"], 4)
        del blocks["by_check"]
        self.assertEqual(verify_report(saved), ["comparisons"])
        saved["report_version"] = 3
        self.assertEqual(verify_report(saved), [])
        del saved["comparisons"][0]["composition"]
        self.assertEqual(verify_report(saved), ["comparisons"])
        saved["report_version"] = 2
        self.assertEqual(verify_report(saved), [])
        blocks["missing_counts"]["combined_tokens"]["both"] += 1
        self.assertEqual(verify_report(saved), ["comparisons"])
        del blocks["missing_counts"]
        self.assertEqual(verify_report(saved), ["comparisons"])
        for version in (5, True, None, 2.0):
            saved["report_version"] = version
            with self.assertRaisesRegex(ValueError, "version"):
                verify_report(saved)
        del saved["report_version"]
        original = json.dumps(saved)
        self.assertEqual(verify_report(saved), [])
        self.assertEqual(json.dumps(saved), original)
        blocks["combined_tokens"]["measured"] += 1
        self.assertEqual(verify_report(saved), ["comparisons"])

    def test_block_composition_recomputes_from_observed_models(self):
        rows = [dict(r, block=1, block_size=2, actual_models=["m1"]) for r in _rows()]
        saved = self._save(rows)
        self.assertEqual(saved["comparisons"][0]["composition"]["same"], 1)
        self.assertEqual(verify_report(saved), [])
        saved["rows"][1]["actual_models"] = ["m2"]
        self.assertEqual(verify_report(saved), ["comparisons"])

    def test_altered_rows_detected(self):
        saved = self._save(_rows())
        saved["rows"][1]["calls"] = []
        self.assertIn("incidents", verify_report(saved))

    def test_counts_keep_their_type_and_key_order_does_not_matter(self):
        saved = self._save([{"complete": True}])
        total = saved["aggregates"]["total"]
        saved["aggregates"]["total"] = dict(reversed(total.items()))
        self.assertEqual(verify_report(saved), [])
        saved["aggregates"]["total"]["completed"] = True
        self.assertEqual(verify_report(saved), ["aggregates"])

    def test_command_preserves_input_and_never_prints_row_content(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch

        import sg

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pilot.json"
            saved = self._save(_rows())
            saved["rows"][0]["session"] = "private-session"
            with (
                patch("sys.argv", ["sg.py", "verify-report", str(path)]),
                redirect_stdout(io.StringIO()) as out,
            ):
                path.write_text(json.dumps(saved), encoding="utf8")
                before = path.read_bytes()
                sg.main()
                self.assertEqual(path.read_bytes(), before)
                self.assertNotIn("private-session", out.getvalue())
                saved["aggregates"] = {}
                path.write_text(json.dumps(saved), encoding="utf8")
                with self.assertRaisesRegex(ValueError, "^Report differs in aggregates$"):
                    sg.main()
                path.write_text("private-session", encoding="utf8")
                with self.assertRaisesRegex(ValueError, "Cannot read session records"):
                    sg.main()

    def test_malformed_rows_raise(self):
        for bad in (
            [],
            None,
            "x",
            {},
            {"rows": None},
            {"rows": {"a": 1}},
            {"rows": "abc"},
            {"rows": [{"session": "a"}, 5]},
            {"rows": [None]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify_report(bad)


if __name__ == "__main__":
    unittest.main()
