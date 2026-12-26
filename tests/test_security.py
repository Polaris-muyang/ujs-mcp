"""Offline checks of error, storage and transport boundaries."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ujs_mcp.cli import _choose_login_service, main
from ujs_mcp.config import UjsConfig, load_session, save_session
from ujs_mcp.errors import UpstreamError
from ujs_mcp.http_client import UjsHttpClient
from ujs_mcp.tools import dispatch_tool


class SecurityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = UjsConfig(home_dir=Path(tmp.name), webvpn_mode="auto")
        self.client = UjsHttpClient(self.cfg)

    def test_errors_hide_sensitive_text(self):
        with patch("ujs_mcp.tools.build_status", side_effect=OSError("PRIVATE")):
            result, failed = dispatch_tool("ujs_status", {}, self.client)
        self.assertTrue(failed)
        self.assertNotIn("PRIVATE", str(result))
        with patch.object(self.client, "_execute_once", side_effect=OSError("PRIVATE")):
            with self.assertRaises(UpstreamError) as error:
                self.client.request("GET", "https://pass.ujs.edu.cn")
        self.assertNotIn("PRIVATE", str(error.exception.to_dict()))

    def test_legacy_session_and_failed_write(self):
        path = self.cfg.session_file
        data = {"cookies": [], "meta": {"test": "PRIVATE"}}
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(load_session(path), data)
        save_session(path, data)
        before = path.read_bytes()
        if os.name == "nt":
            self.assertNotIn(b"PRIVATE", before)
        with patch("os.replace", side_effect=OSError("failure")):
            with self.assertRaises(OSError):
                save_session(path, data)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.glob("*.tmp")), [])
        self.assertEqual(load_session(path), data)

    def test_login_prompt(self):
        for answer in ("", "1", "Y", "Yes", "是", "2", "N", "No", "否", "bad\n2"):
            with patch("sys.stdin", io.StringIO(answer + "\n")), patch("sys.stderr", io.StringIO()):
                self.assertEqual(_choose_login_service(), "ehall" if answer in ("", "1", "Y", "Yes", "是") else "webvpn")
        with patch("sys.stdin", io.StringIO()), patch("sys.stderr", io.StringIO()), self.assertRaises(EOFError):
            _choose_login_service()

    def test_cli_login_selection_and_explicit_override(self):
        for args, answer, expected in [
            ([], "\n", "ehall"), ([], "No\n", "webvpn"),
            (["--service", "webvpn"], "", "webvpn"),
        ]:
            with patch("ujs_mcp.cli.UjsConfig", return_value=self.cfg), \
                    patch("ujs_mcp.auth.qr_login", return_value={"ok": True}) as login, \
                    patch("sys.stdin", io.StringIO(answer)), patch("sys.stdout", io.StringIO()), \
                    patch("sys.stderr", io.StringIO()):
                self.assertEqual(main(["--login"] + args), 0)
                self.assertEqual(login.call_args.kwargs["service"], expected)

    def test_direct_fallback_with_ticket(self):
        with patch.object(self.client.cookie_store, "has_cookie", return_value=True), \
                patch.object(self.client, "_execute_once", side_effect=[TimeoutError, "ok"]) as execute:
            self.assertEqual(self.client.request("GET", "http://jwxt.ujs.edu.cn/"), "ok")
        self.assertEqual(execute.call_args_list[0].args[1], "http://jwxt.ujs.edu.cn/")
        self.assertTrue(execute.call_args_list[1].args[1].startswith("https://webvpn.ujs.edu.cn/"))

    def test_direct_first_even_with_old_vpn_cookie(self):
        self.assertEqual(self.client.default_service, "ehall")
        with patch.object(self.client.cookie_store, "has_cookie", return_value=True), \
                patch.object(self.client, "_execute_once") as execute:
            self.client.request("GET", "http://jwxt.ujs.edu.cn/")
        self.assertEqual(execute.call_args.args[1], "http://jwxt.ujs.edu.cn/")

    def test_block_plaintext_auth_and_external_hosts(self):
        for url in ("http://pass.ujs.edu.cn/", "https://example.org/"):
            with self.assertRaises(UpstreamError):
                self.client.request("GET", url)

    def test_webvpn_preserves_encrypted_client_transport(self):
        self.client.cookie_store.update_meta(last_service="webvpn")
        self.client.cookie_store.save()
        self.client = UjsHttpClient(self.cfg)
        self.assertEqual(self.client.default_service, "webvpn")
        with patch.object(self.client.cookie_store, "has_cookie", return_value=True), \
                patch.object(self.client, "_execute_once") as execute:
            self.client.request("GET", "http://jwxt.ujs.edu.cn/")
        self.assertTrue(execute.call_args.args[1].startswith("https://webvpn.ujs.edu.cn/"))
