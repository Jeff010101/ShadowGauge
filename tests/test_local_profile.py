"""Exercise the actual installer and provider without using a real home or network."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import sg
from shadowgauge.integrations import load, profile, uninstall
from shadowgauge.provider import api_key, request, timed_request

SAMPLE_URL = "https://provider.example.invalid/v1/chat/completions"
SAMPLE_MODEL = "test-model"


class LocalProfileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = self.root / "workspace"
        self.ws.mkdir()
        self.data = self.root / "state"
        self.home = self.root / "home"
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.file = self.home / ".config" / "sample" / "key"
        self.file.parent.mkdir(parents=True)
        self.setup_file = self.file.with_name("setup.json")
        self.setup_file.write_text(json.dumps({"base_url": "https://provider.example.invalid"}))
        self.secret = "fixture-only-not-a-real-credential"
        self.file.write_text(self.secret + "\n", encoding="utf-8-sig")
        self.service = {
            "key_source": "sample",
            "url": SAMPLE_URL,
            "model": SAMPLE_MODEL,
            "timeout": 10,
        }

    def install(self, *args):
        out = io.StringIO()
        argv = [
            str(Path(sg.__file__)),
            "--data",
            str(self.data),
            "install",
            "vscode",
            str(self.ws),
            "--allow",
            "file.py",
            "--local-profile",
            "sample",
            "--model",
            SAMPLE_MODEL,
            *args,
        ]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(out):
            sg.main()
        return out.getvalue()

    def test_profile_name_and_opt_out_follow_configuration(self):
        from shadowgauge.continuous import _reason
        from shadowgauge.provider import local_endpoint

        for name in ("", ".", "..", "../other", r"other\profile", "/etc", "C:", "one/two"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                local_endpoint(name)
        cfg = {
            "b": dict(
                self.service,
                key_source="fixture",
                model="router/worker",
                url="https://api.vendor.test/v1/chat/completions",
            )
        }
        for prompt in (
            "No fixture",
            "Don’t use Vendor for this",
            "不要使用 router",
            "skip fixture.",
            "Do not send to Vendor",
            "Don’t upload anything",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(_reason(prompt, cfg), "opt_out")
        for prompt in (
            "Add tests with no fixture files",
            "Fix vendor adapter",
            "Do not use fixturelib",
            "No API changes",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(_reason(prompt, cfg), "eligible")

    def test_explicit_service_opt_out_accepts_digits_and_hyphens(self):
        from shadowgauge.continuous import _reason

        for host in ("vendor2", "my-vendor"):
            cfg = {"b": {"url": f"https://{host}.example.test/v1/chat/completions"}}
            self.assertEqual(_reason(f"Don’t use {host} for this", cfg), "opt_out")
            self.assertEqual(_reason("No example.", cfg), "eligible")

    def test_environment_key_whitespace_is_not_a_provider_failure(self):
        service = dict(self.service, key_env="SAMPLE_KEY")
        del service["key_source"]
        with patch.object(os, "environ", {"SAMPLE_KEY": "sample\r\n"}):
            self.assertEqual(api_key(service), "sample")
        for value in (" ", "two lines", "two\nlines", "é"):
            with (
                patch.object(os, "environ", {"SAMPLE_KEY": value}),
                patch("http.client.HTTPSConnection") as https,
            ):
                self.assertEqual(request(service, {}), {"status": "missing_key"})
                https.assert_not_called()

    def test_install_records_only_reference_and_rereads_after_rotation(self):
        output = self.install()
        folder = profile(self.data, self.ws, "vscode")
        cfg = load(folder)
        self.assertEqual(cfg["b"]["model"], SAMPLE_MODEL)
        self.assertEqual(cfg["b"]["key_source"], "sample")
        self.assertNotIn("key_env", cfg["b"])
        self.assertNotIn(self.secret, output)
        self.assertIn("~/.config/sample/key", output)
        for directory in (self.ws, self.data):
            for path in directory.rglob("*"):
                if path.is_file():
                    self.assertNotIn(self.secret.encode(), path.read_bytes())
        # Clearing and restoring the process environment loses empty values on
        # Windows, including Git's inherited configuration for later tests.
        with patch.object(os, "environ", {**os.environ, "SHADOWGAUGE_B_KEY": "different"}):
            self.assertEqual(api_key(cfg["b"]), self.secret)
            self.file.write_text("rotated-value")
            self.assertEqual(api_key(cfg["b"]), "rotated-value")
            self.assertEqual(os.environ["SHADOWGAUGE_B_KEY"], "different")
        uninstall(folder, self.ws)
        self.assertFalse((self.ws / ".vscode/mcp.json").exists())

    def test_missing_setup_leaves_status_readable(self):
        from shadowgauge.provider import key_available

        self.assertTrue(key_available(self.service))
        (self.file.parent / "setup.json").unlink()
        self.assertFalse(key_available(self.service))

    def test_reset_classification_never_includes_error_text(self):
        with patch("http.client.HTTPSConnection") as https:
            https.return_value.request.side_effect = ConnectionResetError(self.secret)
            result = request(self.service, {})
        self.assertEqual(result, {"status": "connection_error", "connection_reason": "reset"})

    def test_no_cross_host_or_ambiguous_credential(self):
        for change in (
            {"url": "https://other.invalid/v1/chat/completions"},
            {"url": SAMPLE_URL + "?other=true"},
            {"key_env": "OTHER"},
            {"key_source": "unexpected"},
        ):
            with self.assertRaises(ValueError):
                api_key({**self.service, **change})
        with self.assertRaises(ValueError):
            self.install("--key-env", "OTHER")
        self.assertFalse(self.data.exists())

    def test_setup_must_match_the_installed_origin_before_reading_a_key(self):
        with patch("http.client.HTTPSConnection") as https:
            for base in (
                "http://provider.example.invalid",
                "https://other.invalid",
                "https://a@b.invalid",
                "https://provider.example.invalid/path",
                None,
            ):
                self.setup_file.write_text(json.dumps({"base_url": base}))
                with self.assertRaises(ValueError):
                    request(self.service, {})
            self.setup_file.unlink()
            with self.assertRaises(ValueError):
                request(self.service, {})
            https.assert_not_called()

    def test_timed_request_reports_stale_setup_without_sending(self):
        self.setup_file.write_text(json.dumps({"base_url": "https://PROVIDER.example.invalid/v1/"}))
        self.assertEqual(api_key(self.service), self.secret)
        with patch("http.client.HTTPSConnection") as https:
            self.setup_file.write_text(json.dumps({"base_url": "https://other.invalid"}))
            for _ in range(2):
                result = timed_request(self.service, {})
                self.assertGreaterEqual(result.pop("ms"), 0)
                self.assertEqual(result, {"status": "service_config"})
                self.setup_file.unlink(missing_ok=True)
            https.assert_not_called()

    def test_missing_or_invalid_key_fails_closed(self):
        for raw in (b"", b"\n", b"bad\nheader", b"a" * 16385, b"\xff"):
            self.file.write_bytes(raw)
            self.assertIsNone(api_key(self.service))
        self.file.unlink()
        self.assertIn("Preview only", self.install("--dry-run"))
        with self.assertRaisesRegex(ValueError, "credential unavailable"):
            self.install()
        self.assertFalse(self.data.exists())
        self.assertFalse(list(self.ws.iterdir()))
        with patch("http.client.HTTPSConnection") as https:
            self.assertEqual(request(self.service, {}), {"status": "missing_key"})
            https.assert_not_called()

    def unit_reply(self, https, text):
        # Helper, not a test. Mocked HTTP 200 response carrying the message content.
        reply = https.return_value.getresponse.return_value
        reply.status = 200
        reply.read.return_value = json.dumps({"choices": [{"message": {"content": text}}]}).encode()

    def exact_brief(self, base, path="a.py"):
        from shadowgauge.core import shared_brief

        return shared_brief(path, "rename x", base, "fix", exact=True)

    def test_shared_brief_exact_contract_requires_a_nonempty_source(self):
        from shadowgauge.core import shared_brief
        from shadowgauge.provider import EXACT_EDITS

        self.assertEqual(self.exact_brief("x = 1\n")["response_contract"], EXACT_EDITS)
        self.assertEqual(
            self.exact_brief({"a.py": "x\n", "b.py": "y\n"}, None)["response_contract"], EXACT_EDITS
        )
        for brief in (
            self.exact_brief(None),
            self.exact_brief("", "a.py"),
            self.exact_brief({"a.py": "", "new.py": None}, None),
            shared_brief("a.py", "t", "x\n", "fix"),
            shared_brief(None, "t", {"a.py": "x\n"}, "answer", exact=True),
        ):
            self.assertNotIn("response_contract", brief)

    def test_exact_edits_mixed_existing_and_new(self):
        mixed = self.exact_brief({"a.py": "x = 1\n", "new.py": None}, None)
        from shadowgauge.provider import MIXED_EDITS

        self.assertEqual(mixed["response_contract"], MIXED_EDITS)
        old = {"path": "a.py", "old": "x = 1", "new": "x = 2"}
        create = {"path": "new.py", "old": "", "new": "y = 1\n"}
        full = {
            "files": [{"path": "a.py", "content": "x = 9\n"}, {"path": "new.py", "content": "z\n"}]
        }
        with patch("http.client.HTTPSConnection") as https:
            for payload, expected in (
                ({"edits": [old, create]}, {"a.py": "x = 2\n", "new.py": "y = 1\n"}),
                ({"edits": [create]}, {"a.py": "x = 1\n", "new.py": "y = 1\n"}),
                (full, {"a.py": "x = 9\n", "new.py": "z\n"}),
            ):
                with self.subTest(payload=payload):
                    self.unit_reply(https, json.dumps(payload))
                    out = request(self.service, mixed)
                    self.assertEqual(out["status"], "ok")
                    self.assertEqual(out["content"], expected)
        bad = (
            [old],  # new target missing
            [create, create],  # identical duplicate
            [old, dict(create, new="q\n"), create],  # two creations
            [dict(create, old="y")],  # nonempty old on new file
            [dict(create, new="")],  # empty creation
            [dict(old, old="")],  # empty old on existing
            [dict(old, old="missing"), create],  # no match
            [{"path": "new.py", "old": ""}],  # malformed
            [dict(create, path="other.py")],  # outside snapshot
        )
        for edits in bad:
            with self.subTest(edits=edits), patch("http.client.HTTPSConnection") as https:
                self.unit_reply(https, json.dumps({"edits": edits}))
                out = request(self.service, mixed)
                self.assertEqual(out["status"], "invalid")
                self.assertNotIn("content", out)
        self.assertFalse((self.ws / "new.py").exists())

    def test_unchanged_empty_file_is_preserved_in_both_formats(self):
        base = {"a.py": "v = 1", "__init__.py": ""}
        brief = self.exact_brief(base, None)
        expected = base | {"a.py": "v = 2"}
        with patch("http.client.HTTPSConnection") as https:
            for payload in (
                {"edits": [{"path": "a.py", "old": "1", "new": "2"}]},
                {"files": [{"path": k, "content": v} for k, v in expected.items()]},
            ):
                self.unit_reply(https, json.dumps(payload))
                self.assertEqual(request(self.service, brief)["content"], expected)
            invalid = {"files": [{"path": k, "content": ""} for k in base]}
            self.unit_reply(https, json.dumps(invalid))
            self.assertEqual(request(self.service, brief)["status"], "invalid")

    def test_exact_edits_valid_single_and_multi(self):
        from shadowgauge.provider import EXACT_EDITS

        single = self.exact_brief("x = 1\ny = 2\n")
        multi = self.exact_brief({"a.py": "x = 1\n", "b.py": "y = 2\n", "c.py": "z\n"}, None)
        with patch("http.client.HTTPSConnection") as https:
            self.unit_reply(
                https, json.dumps({"edits": [{"path": "a.py", "old": "x = 1", "new": "x = 3"}]})
            )
            out = request(self.service, single)
            system = json.loads(https.return_value.request.call_args.args[2])["messages"][0][
                "content"
            ]
            self.assertIn(EXACT_EDITS, system)
            self.assertEqual(out["status"], "ok")
            self.assertEqual(out["content"], "x = 3\ny = 2\n")
            self.assertEqual(out["replacements"], 1)
            edits = [
                {"path": "a.py", "old": "x = 1", "new": "x = 4"},
                {"path": "b.py", "old": "y = 2", "new": "y = 5"},
            ]
            self.unit_reply(https, json.dumps({"edits": edits}))
            out = request(self.service, multi)
            system = json.loads(https.return_value.request.call_args.args[2])["messages"][0][
                "content"
            ]
            self.assertIn(EXACT_EDITS, system)
            self.assertNotIn('"files":', system)
            self.assertNotIn("complete replacement", system)
            self.assertEqual(out["status"], "ok")
            self.assertEqual(out["content"], {"a.py": "x = 4\n", "b.py": "y = 5\n", "c.py": "z\n"})
            self.assertEqual(out["replacements"], 2)

    def test_exact_edits_invalid_single_and_multi_fail_closed(self):
        single = self.exact_brief("x = 1\nx = 1\n")
        multi = self.exact_brief({"a.py": "x = 1\n", "b.py": "y = 2\n"}, None)
        cases = (
            (single, {"edits": [{"path": "a.py", "old": "x = 1", "new": "q"}]}),
            (single, {"edits": [{"path": "a.py", "old": "missing", "new": "q"}]}),
            (single, {"edits": []}),
            (single, {"edits": [{"path": "a.py", "old": "x", "new": "q", "extra": 1}]}),
            (multi, {"edits": [{"path": "other.py", "old": "x", "new": "q"}]}),
            (multi, {"edits": [{"path": "a.py", "old": "x = 1", "new": "q"}], "files": []}),
            (multi, {"edits": "a.py"}),
        )
        for brief, payload in cases:
            with self.subTest(payload=payload), patch("http.client.HTTPSConnection") as https:
                self.unit_reply(https, json.dumps(payload))
                out = request(self.service, brief)
                self.assertEqual(out["status"], "invalid")
                self.assertIn("format_reason", out)
                self.assertNotIn("content", out)
                self.assertNotIn("replacements", out)
        with patch("http.client.HTTPSConnection") as https:
            self.unit_reply(
                https, json.dumps({"edits": [{"path": "other.py", "old": "x", "new": "q"}]})
            )
            out = request(self.service, multi)
            self.assertEqual(out["format_reason"], "outside_snapshot")
            self.assertNotIn("other.py", json.dumps(out))

    def test_rejected_full_file_proposals_only_record_structural_reasons(self):
        brief = self.exact_brief({"a.py": "x = 1\n", "b.py": "y = 2\n"}, None)
        a = {"path": "a.py", "content": "ok"}
        for payload, reason in (
            (None, "missing_content"),
            ({"result": self.secret}, "wrong_shape"),
            ({"files": [a]}, "file_count"),
            ({"files": [a, {"path": self.secret}]}, "file_keys"),
            ({"files": [a, a]}, "file_path"),
            ({"files": [a, {"path": self.secret, "content": "x"}]}, "file_path"),
            ({"files": [a, {"path": "b.py", "content": ""}]}, "file_content"),
        ):
            with self.subTest(reason=reason), patch("http.client.HTTPSConnection") as https:
                self.unit_reply(https, json.dumps(payload) if payload is not None else None)
                out = request(self.service, brief)
                self.assertEqual(out["status"], "invalid")
                self.assertEqual(out["format_reason"], reason)
                self.assertNotIn("content", out)
                self.assertNotIn(self.secret, json.dumps(out))

    def test_malformed_exact_edits_report_only_fixed_reasons(self):
        brief = self.exact_brief("x = 1\n")
        for payload, reason in (
            ({"edits": [], "note": "private"}, "wrong_shape"),
            ({"edits": {"a.py": "private"}}, "edit_list"),
            ({"edits": [{"old": "private", "new": "x"}]}, "edit_keys"),
            ({"edits": [{"path": "a.py", "old": "", "new": "private"}]}, "edit_text"),
        ):
            with self.subTest(reason=reason), patch("http.client.HTTPSConnection") as https:
                self.unit_reply(https, json.dumps(payload))
                out = request(self.service, brief)
                self.assertEqual((out["status"], out["format_reason"]), ("invalid", reason))
                self.assertNotIn("private", json.dumps(out))
                self.assertNotIn("content", out)
                https.return_value.request.assert_called_once()

    def test_exact_edits_never_return_credential(self):
        single = self.exact_brief("x = 1\n")
        multi = self.exact_brief({"a.py": "x = 1\n", "b.py": "y\n"}, None)
        for brief in (single, multi):
            for edit in (
                {"path": "a.py", "old": "x = 1", "new": self.secret},
                {"path": "a.py", "old": self.secret, "new": "x"},
            ):
                with (
                    self.subTest(brief=brief, edit=edit),
                    patch("http.client.HTTPSConnection") as https,
                ):
                    self.unit_reply(https, json.dumps({"edits": [edit]}))
                    out = request(self.service, brief)
                    self.assertEqual(out["status"], "invalid")
                    self.assertEqual(out["format_reason"], "invalid_proposal")
                    self.assertNotIn(self.secret, json.dumps(out))
                    self.assertNotIn(
                        self.secret.encode(), https.return_value.request.call_args.args[2]
                    )

    def test_work_format_failure_is_distinct_from_a_missing_review_marker(self):
        from shadowgauge.provider import timed_request

        with patch("http.client.HTTPSConnection") as https:
            rid = "req_" + "a" * 32
            https.return_value.getresponse.return_value.getheader.side_effect = {
                "x-request-id": rid
            }.get
            brief = {"mode": "work", "kind": "implement"}
            self.unit_reply(https, '{"summary":"ok","edits":[]}')
            data = timed_request(self.service, brief)
            self.assertEqual((data["status"], data["request_id"]), ("ok", rid))
            system = json.loads(https.return_value.request.call_args.args[2])["messages"][0][
                "content"
            ]
            self.assertIn("JSON object", system)
            self.unit_reply(https, '{"summary": "private')
            failure = timed_request(self.service, brief)
            self.assertEqual(failure["status"], "invalid_format")
            self.assertEqual(failure["json_error"], "unexpected_end")
            self.assertNotIn("private", json.dumps(failure))
            self.assertEqual(
                request(self.service, dict(brief, kind="review"))["status"], "missing_header"
            )

    def test_direct_failure_collects_only_validated_service_trace_headers(self):
        rid = "ref_" + "X7" * 12
        with patch("http.client.HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            headers = {"x-sample-request-id": rid}
            reply.getheader.side_effect = headers.get
            self.unit_reply(https, '{"action":"finish","files":{},"answer":"ok"}')
            self.assertNotIn("request_id", request(self.service, {"mode": "unit"}))
            self.unit_reply(https, "unparseable")
            failure = request(self.service, {"mode": "unit"})
            self.assertEqual(failure["request_id"], rid)
            self.assertIn("T", failure["request_time"])
            reply.status = 502
            reply.read1.return_value = b"private body"
            self.assertEqual(request(self.service, {})["request_id"], rid)
            for unsafe in (rid + "\nother", "private body", self.secret, "=" + rid):
                headers["x-sample-request-id"] = unsafe
                self.assertNotIn("request_id", request(self.service, {}))
            headers["x-request-id"] = "req_" + "a" * 32
            self.assertEqual(request(self.service, {})["request_id"], headers["x-request-id"])
            headers["x-sample-request-id"] = rid
            self.assertEqual(request(self.service, {})["request_id"], rid)
            self.file.write_text(rid)
            headers.clear()
            headers["x-sample-request-id"] = rid
            self.assertNotIn("request_id", request(self.service, {}))

    def test_local_action_rejection_keeps_only_the_failed_response_trace(self):
        from shadowgauge.shadow_agent import agent

        def run():
            return agent({"b": self.service, "unified": True}, "Edit", {}, 0, lambda: True)

        with patch("http.client.HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            rid = "ref_" + "X8" * 12
            reply.getheader.side_effect = {"x-sample-request-id": rid}.get
            self.unit_reply(https, '{"action":"finish","files":{"private.py":"not declared"}}')
            failure = run()
            self.assertEqual(failure["status"], "invalid_action")
            self.assertEqual(failure["format_reason"], "outside_snapshot")
            self.assertEqual(failure["request_id"], rid)
            self.assertIn("T", failure["request_time"])
            self.assertNotIn("private.py", json.dumps(failure))
            self.unit_reply(https, '{"action":"finish","answer":"ok"}')
            success = run()
            self.assertEqual(success["status"], "ok")
            self.assertNotIn("request_id", success)
            self.assertNotIn("request_time", success)

    def test_unit_request_wire_carries_contract_system_and_contract_last_brief(self):
        from shadowgauge.shadow_agent import CONTRACT, brief

        sent = brief("task", {"a.py": "x = 1"}, {})
        with patch("http.client.HTTPSConnection") as https:
            self.unit_reply(https, json.dumps({"action": "finish", "files": {}, "answer": "ok"}))
            result = request(self.service, sent)
            data = https.return_value.request.call_args.args[2]
        body = json.loads(data)
        self.assertEqual(body["messages"][0]["content"], CONTRACT)
        user = json.loads(body["messages"][1]["content"])
        self.assertEqual(list(user)[-1], "response_contract")
        self.assertEqual(user, sent)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("format_reason", result)

    def test_post_edit_requests_plain_data_and_never_accepts_simulated_calls(self):
        from shadowgauge.shadow_agent import POST_EDIT, brief

        sent = brief("Fix", {"a.py": "x = 1"}, {}, post_edit=True)
        action = '{"action":"finish","files":{"a.py":"x = 2"}}'
        with patch("http.client.HTTPSConnection") as https:
            for reply in ("<invoke>" + action + "</invoke>", action + "\n" + action):
                self.unit_reply(https, reply)
                result = request(self.service, sent)
                self.assertEqual(result["status"], "invalid")
                self.assertNotIn("content", result)
            self.unit_reply(https, action)
            self.assertEqual(request(self.service, sent)["status"], "ok")
            body = json.loads(https.return_value.request.call_args.args[2])
        self.assertEqual(body["messages"][0]["content"], POST_EDIT)
        self.assertEqual(json.loads(body["messages"][1]["content"]), dict(sent, mode="unit"))
        self.assertNotIn("response_format", body)

    def test_review_prose_is_inert_and_labelled(self):
        from shadowgauge.shadow_agent import brief

        with patch("http.client.HTTPSConnection") as https:
            for task in ("Read-only code review", "只读审查"):
                self.unit_reply(https, "**Finding** Missing empty-input check.")
                out = request(self.service, brief(task, {}, {}))
                self.assertEqual(out["format_recovered"], "read_only_text")
                self.assertEqual(out["content"]["files"], {})
                self.assertEqual(out["content"]["action"], "finish")
            self.unit_reply(
                https, "The response should include **status** as in " + '{"status":"ok"}.'
            )
            out = request(self.service, brief("Analysis only. Review an example.", {}, {}))
            self.assertEqual(out["format_recovered"], "read_only_text")
            self.assertEqual(out["content"]["files"], {})
            for text in (
                "",
                '{"action":"finish"',
                "```json\n{broken}\n```",
                self.secret,
                "--- a/main.py",
            ):
                self.unit_reply(https, text)
                out = request(self.service, brief("Read-only review", {}, {}))
                self.assertEqual(out["status"], "invalid")
                self.assertNotIn("content", out)
            self.unit_reply(https, "Analysis only")
            https.return_value.getresponse.return_value.read.return_value = (
                b'{"choices":[{"finish_reason":"length"}]}'
            )
            self.assertEqual(
                request(self.service, brief("Read-only review", {}, {}))["status"], "output_limit"
            )

    def test_unit_invalid_message_content_is_classified_without_raw_output(self):
        from shadowgauge.shadow_agent import brief

        sent = brief("task", {"a.py": "x = 1"}, {})
        cases = (
            ("  ", "non_json"),
            ("I will edit a.py now " + self.secret, "non_json"),
            ('{"action": "finish", "files": ' + self.secret, "invalid_json"),
            (json.dumps([{"action": "finish", "answer": self.secret}]), "wrong_type"),
        )
        for text, reason in cases:
            with self.subTest(reason=reason), patch("http.client.HTTPSConnection") as https:
                self.unit_reply(https, text)
                result = request(self.service, sent)
                expected = {"status": "invalid", "format_reason": reason}
                if reason == "non_json":
                    expected.update(
                        json_error="invalid_start" if text.strip() else "empty_content",
                        finish_reason="missing",
                    )
                if reason == "invalid_json":
                    expected.update(json_error="syntax", finish_reason="missing")
                self.assertEqual(result, expected)
                self.assertNotIn(self.secret, json.dumps(result))
                self.assertNotIn("content", result)
                https.return_value.close.assert_called_once()

    def test_unified_invalid_json_keeps_fixed_diagnostics_through_export(self):
        import csv
        import time

        from shadowgauge.reliability import executions
        from shadowgauge.report import reliability_section
        from shadowgauge.shadow_agent import agent

        with patch("http.client.HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status = 200
            text = '```json\n{"answer":"' + self.secret + "\n```"
            reply.read.return_value = json.dumps(
                {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
            ).encode()
            result = agent(
                {"b": self.service, "unified": True}, "task", {}, time.time(), lambda: True
            )
            https.return_value.request.assert_called_once()
        self.assertEqual(result["format_reason"], "invalid_json")
        self.assertNotIn(self.secret, json.dumps(result))
        rows = executions([], [{"ts": time.time(), "b": result}])
        reliability_section(rows, self.root)
        with (self.root / "reliability.csv").open(encoding="utf-8-sig", newline="") as f:
            [record] = csv.DictReader(f)
        self.assertEqual(
            (record["json_error"], record["finish_reason"]), ("unexpected_end", "stop")
        )
        self.assertNotIn(self.secret, str(record))

    def test_fence_recovery_for_single_multifile_and_answer(self):
        files = {"files": [{"path": "a.py", "content": "x"}]}
        cases = (
            ({}, {"content": "ok"}, "ok"),
            ({"mode": "answer"}, {"content": "ok"}, "ok"),
            (files, {"files": [{"path": "a.py", "content": "y"}]}, {"a.py": "y"}),
        )
        for sent, payload, expected in cases:
            with self.subTest(sent=sent), patch("http.client.HTTPSConnection") as https:
                self.unit_reply(https, "```json\n" + json.dumps(payload) + "\n```")
                out = request(self.service, sent)
                self.assertEqual(out["status"], "ok")
                self.assertEqual(out["content"], expected)
                self.assertEqual(out["format_recovered"], "markdown_fence")
                self.unit_reply(https, json.dumps(payload))
                self.assertNotIn("format_recovered", request(self.service, sent))

    def test_fence_recovery_rejects_partial_extra_or_invalid(self):
        good = json.dumps({"content": "ok"})
        for text in (
            "Here:\n```json\n" + good + "\n```",
            "```json\n" + good + "\n```\nDone.",
            "```json\n" + good + "\n```\n```json\n" + good + "\n```",
            "```json\n" + good,
            "```json\n{broken}\n```",
            "```json\n" + json.dumps({"content": self.secret}) + "\n```",
        ):
            for sent in ({}, {"mode": "answer"}):
                with (
                    self.subTest(text=text, sent=sent),
                    patch("http.client.HTTPSConnection") as https,
                ):
                    self.unit_reply(https, text)
                    out = request(self.service, sent)
                    self.assertNotEqual(out["status"], "ok")
                    self.assertNotIn("content", out)
                    self.assertNotIn("format_recovered", out)
                    self.assertNotIn(self.secret, json.dumps(out))

    def test_blind_final_verdict_line_after_explanation(self):
        final = '{"content":"tie"}'
        blind = {"mode": "blind", "prompt": "p"}
        with patch("http.client.HTTPSConnection") as https:
            for text in (
                "Both outputs fix the bug equally.\n" + final,
                "Both are equivalent.\r\nNeither adds risk.\r\n" + final + "\n",
            ):
                with self.subTest(text=text):
                    self.unit_reply(https, text)
                    out = request(self.service, blind)
                    self.assertEqual(out["status"], "ok")
                    self.assertEqual(out["content"], "tie")
                    self.assertEqual(out["format_recovered"], "final_verdict")
            for text in (
                'Equal.\n{"content":"tie","why":"same"}',
                'First {"content":"X"} then\n' + final,
                'Draft:\n{"content":"Y"}\n' + final,
                'Equal.\n{"content":"t\\"ie"}',
                'Equal.\n{"content":"tie \\"X\\""}',
                "Equal.\n" + final + "\nActually X is better.",
                "Equal.\n" + final + " because both pass",
                "Equal.\n" + final + "\n" + final,
                "Equal. " + final,
                "Y\n" + final,
                "X\n\n" + final,
                'Equal.\n{"content":"X","content":"tie"}',
                "Equal " + self.secret + "\n" + final.replace("tie", self.secret),
            ):
                with self.subTest(text=text):
                    self.unit_reply(https, text)
                    out = request(self.service, blind)
                    self.assertNotEqual(out["status"], "ok")
                    self.assertNotIn("content", out)
                    self.assertNotIn("format_recovered", out)
                    self.assertNotIn(self.secret, json.dumps(out))

            self.unit_reply(https, "Explanation.\n" + final)
            self.assertNotEqual(request(self.service, {"mode": "answer"})["status"], "ok")

    def test_invalid_proposal_keeps_only_structural_diagnostics(self):
        from shadowgauge.reliability import executions

        with patch("http.client.HTTPSConnection") as https:
            for text, reason in (
                ('{"content":"' + self.secret, "unexpected_end"),
                ('{"content":"a\nb"}', "control_character"),
                ("{} " + self.secret, "extra_data"),
                (self.secret, "invalid_start"),
                (r'{"content":"\q"}', "invalid_escape"),
                ('{"key" "value"}', "syntax"),
            ):
                with self.subTest(reason=reason):
                    self.unit_reply(https, text)
                    out = request(self.service, self.exact_brief("x"))
                    self.assertEqual(out["format_reason"], "invalid_json")
                    self.assertEqual(out["json_error"], reason)
                    self.assertEqual(out["finish_reason"], "missing")
                    self.assertNotIn(self.secret, json.dumps(out))
                    rows = executions([{"ts": 1, "b": out}], [])
                    self.assertEqual(rows[0]["json_error"], reason)

    def test_blind_invalid_reports_structure_only_reason(self):
        with patch("http.client.HTTPSConnection") as https:
            for text, reason in (
                ("```json\n{broken " + self.secret + "\n```", "invalid_json"),
                ('{"content":"Y","other":"X"}', "wrong_shape"),
            ):
                self.unit_reply(https, text)
                out = request(self.service, {"mode": "blind", "prompt": "p"})
                self.assertEqual(out["format_reason"], reason)
                self.assertNotIn("content", out)
                self.assertNotIn(self.secret, json.dumps(out))

    def test_blind_vote_accepts_complete_structured_or_literal_answers_only(self):
        with patch("http.client.HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status = 200
            for text, expected in (
                ("Y", "Y"),
                ('```json\n{"content":"X"}\n```', "X"),
                ("vote Y or X", None),
                ('{"content":"Y","other":"X"}', None),
            ):
                reply.read.return_value = json.dumps(
                    {"choices": [{"message": {"content": text}}]}
                ).encode()
                prompt = '<untrusted_data>\n{"task":"比较两份结果"}\n</untrusted_data>'
                out = request(self.service, {"mode": "blind", "prompt": prompt})
                body = json.loads(https.return_value.request.call_args.args[2])
                self.assertEqual(body["messages"][1]["content"], prompt)
                self.assertEqual(out.get("content"), expected)

    def test_authenticated_request_and_redirect_refusal(self):
        with patch("http.client.HTTPSConnection") as https:
            conn = https.return_value
            resp = conn.getresponse.return_value
            resp.status = 302
            self.assertEqual(request(self.service, {}), {"status": "http_302"})
            self.assertEqual(conn.request.call_count, 1)
            method, path, data, headers = conn.request.call_args.args
            self.assertEqual(method, "POST")
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(headers["Authorization"], "Bearer " + self.secret)
            self.assertNotIn(self.secret.encode(), data)
            self.assertEqual(json.loads(data)["model"], SAMPLE_MODEL)
            conn.close.assert_called_once()

    def test_auto_uses_selected_route_output_limit_and_preserves_truncation(self):
        self.install("--paired", "--max-output-tokens", "auto", "--timeout", "600")
        service = load(profile(self.data, self.ws, "vscode"))["b"]
        catalog = Mock(status=200)
        catalog.read.return_value = json.dumps(
            {
                "data": [
                    {"id": "other", "max_output_tokens": 30},
                    {"id": SAMPLE_MODEL, "context_window": 1000000, "max_output_tokens": 43000},
                ]
            }
        ).encode()
        reply = Mock(status=200)
        reply.read.return_value = b'{"choices":[{"finish_reason":"length"}]}'
        with patch("http.client.HTTPSConnection") as https:
            conn = https.return_value
            conn.getresponse.side_effect = [catalog, reply]
            result = request(service, {"task": "private"})
            get, post = conn.request.call_args_list
            self.assertEqual(get.args, ("GET", "/v1/models"))
            self.assertEqual(get.kwargs, {"headers": {"Authorization": "Bearer " + self.secret}})
            self.assertEqual(post.args[:2], ("POST", "/v1/chat/completions"))
            self.assertEqual(json.loads(post.args[2])["max_tokens"], 43000)
            self.assertEqual(https.call_args.kwargs["timeout"], 600)
            self.assertEqual(result["status"], "output_limit")
            self.assertEqual(result["output_budget"], 43000)
            self.assertEqual(result["budget_source"], "model_catalog")

    def test_auto_falls_back_without_retry_or_guessing_a_budget(self):
        service = dict(self.service, max_tokens="auto")
        reply = Mock(status=200)
        reply.read.return_value = json.dumps(
            {"choices": [{"message": {"content": json.dumps({"content": "ok"})}}]}
        ).encode()
        bad = Mock(status=200)
        bad.read.return_value = b"bad json"
        for catalog in (
            TimeoutError(),
            Mock(status=302),
            bad,
            *[
                Mock(status=200, read=Mock(return_value=json.dumps({"data": [entry]}).encode()))
                for entry in (
                    {"id": "other", "max_output_tokens": 100},
                    {"id": SAMPLE_MODEL, "context_window": 1000000},
                    {"id": SAMPLE_MODEL, "max_output_tokens": True},
                    {"id": SAMPLE_MODEL, "max_output_tokens": -1},
                )
            ],
        ):
            with self.subTest(catalog=catalog), patch("http.client.HTTPSConnection") as https:
                conn = https.return_value
                conn.getresponse.side_effect = [catalog, reply]
                result = request(service, {})
                self.assertEqual(conn.request.call_count, 2)
                self.assertNotIn("max_tokens", json.loads(conn.request.call_args.args[2]))
                self.assertEqual(result["budget_source"], "catalog_unavailable")
                self.assertIsNone(result["output_budget"])
                self.assertEqual(result["content"], "ok")

    def test_catalog_with_ephemeral_key_on_exact_endpoint(self):
        service = dict(self.service, key_env="SG_TEMP_TEST", max_tokens="auto")
        del service["key_source"]
        reply = Mock(status=200)
        reply.read.return_value = json.dumps(
            {"choices": [{"message": {"content": json.dumps({"content": "ok"})}}]}
        ).encode()
        with (
            patch.object(os, "environ", {**os.environ, "SG_TEMP_TEST": "temporary-fixture"}),
            patch("shadowgauge.provider._catalog_output_limit", return_value=65536) as catalog,
            patch("http.client.HTTPSConnection") as https,
        ):
            https.return_value.getresponse.return_value = reply
            r = request(service, {})
            catalog.assert_called_once_with(
                "provider.example.invalid", SAMPLE_MODEL, "temporary-fixture", 10
            )
            self.assertEqual(r["output_budget"], 65536)
            self.assertNotIn("temporary-fixture", json.dumps(r))

    def test_auto_requires_verified_endpoint(self):
        custom = dict(self.service, max_tokens="auto", url="https://other.invalid/chat/completions")
        with patch("http.client.HTTPSConnection") as https:
            with self.assertRaises(ValueError):
                request(custom, {})
            del custom["key_source"]
            with self.assertRaises(ValueError):
                request(dict(custom, key_env="OTHER_KEY"), {})
            https.assert_not_called()
