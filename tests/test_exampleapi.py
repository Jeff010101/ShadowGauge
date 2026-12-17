"""Exercise the actual installer and provider without using a real home or network."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sg
from shadowgauge.integrations import load, profile, uninstall
from shadowgauge.provider import EXAMPLEAPI_MODEL, EXAMPLEAPI_URL, api_key, request


class ExampleAPICredentialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = self.root / "workspace"
        self.ws.mkdir()
        self.data = self.root / "state"
        self.home = self.root / "home"
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.file = self.home / ".config" / "exampleapi" / "key"
        self.file.parent.mkdir(parents=True)
        self.secret = "fixture-only-not-a-real-credential"
        self.file.write_text(self.secret + "\n", encoding="utf-8-sig")
        self.service = {
            "key_source": "exampleapi",
            "url": EXAMPLEAPI_URL,
            "model": EXAMPLEAPI_MODEL,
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
            "--exampleapi",
            *args,
        ]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(out):
            sg.main()
        return out.getvalue()

    def test_install_records_only_reference_and_rereads_after_rotation(self):
        output = self.install()
        folder = profile(self.data, self.ws, "vscode")
        cfg = load(folder)
        self.assertEqual(cfg["b"]["model"], EXAMPLEAPI_MODEL)
        self.assertEqual(cfg["b"]["key_source"], "exampleapi")
        self.assertNotIn("key_env", cfg["b"])
        self.assertNotIn(self.secret, output)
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

    def test_no_cross_host_or_ambiguous_credential(self):
        for change in (
            {"url": "https://other.invalid/v1/chat/completions"},
            {"url": EXAMPLEAPI_URL + "?other=true"},
            {"key_env": "OTHER"},
            {"key_source": "unexpected"},
        ):
            with self.assertRaises(ValueError):
                api_key({**self.service, **change})
        with self.assertRaises(ValueError):
            self.install("--key-env", "OTHER")
        self.assertFalse(self.data.exists())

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
            self.assertEqual(json.loads(data)["model"], EXAMPLEAPI_MODEL)
            conn.close.assert_called_once()
