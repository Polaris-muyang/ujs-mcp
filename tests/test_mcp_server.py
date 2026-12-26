"""Tests for pure-stdlib MCP STDIO server in NDJSON and Content-Length modes."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ujs_mcp.config import UjsConfig
from ujs_mcp.errors import AuthRequiredError
from ujs_mcp.http_client import UjsHttpClient
from ujs_mcp.mcp_server import McpStdioServer


def _make_cl_frame(payload: dict) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _read_cl_frames(raw: bytes) -> list:
    frames = []
    pos = 0
    while pos < len(raw):
        sep = raw.index(b"\r\n\r\n", pos)
        header = raw[pos:sep].decode("ascii")
        length = int(header.split(":", 1)[1].strip())
        start = sep + 4
        frames.append(json.loads(raw[start : start + length].decode("utf-8")))
        pos = start + length
    return frames


class McpServerTest(unittest.TestCase):
    def _build_client(self, tmp_dir: str) -> UjsHttpClient:
        cfg = UjsConfig(home_dir=Path(tmp_dir))
        return UjsHttpClient(cfg)

    def test_ndjson_handshake_and_tools(self) -> None:
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ujs_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ujs_today_brief", "arguments": {"target_date": "2026-12-26"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "ujs_schedule", "arguments": {"mode": "week"}}},
        ]
        stdin = io.BytesIO(b"\n".join(json.dumps(r).encode("utf-8") for r in requests) + b"\n")
        stdout = io.BytesIO()
        with tempfile.TemporaryDirectory() as tmp:
            server = McpStdioServer(self._build_client(tmp), stdin=stdin, stdout=stdout)
            with (
                patch("ujs_mcp.schedule.get_schedule", side_effect=AuthRequiredError("need login")),
                patch("ujs_mcp.academics.get_exams", side_effect=AuthRequiredError("need login")),
            ):
                rc = server.run()
        self.assertEqual(rc, 0)

        lines = [json.loads(line.decode("utf-8")) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 5)  # notification skipped

        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "ujs-mcp")

        tools = lines[1]["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(
            names,
            [
                "ujs_status",
                "ujs_auth_refresh",
                "ujs_schedule",
                "ujs_academics",
                "ujs_campus_card",
                "ujs_today_brief",
            ],
        )
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])

        # ujs_status
        self.assertFalse(lines[2]["result"]["isError"])
        status_payload = json.loads(lines[2]["result"]["content"][0]["text"])
        self.assertEqual(status_payload["mode"], "read-only")
        self.assertFalse(status_payload["session"]["has_castgc"])
        self.assertFalse(status_payload["policy"]["slider_captcha_bypass"])
        self.assertTrue(status_payload["modules"]["schedule"]["ready"])
        self.assertTrue(status_payload["modules"]["academics"]["ready"])
        self.assertTrue(status_payload["modules"]["campus_card"]["ready"])

        # ujs_today_brief degrades gracefully instead of crashing
        self.assertFalse(lines[3]["result"]["isError"])
        brief = json.loads(lines[3]["result"]["content"][0]["text"])
        self.assertTrue(brief["degraded"])
        self.assertEqual(brief["schedule_today"]["reason"], "AUTH_REQUIRED")
        self.assertEqual(brief["upcoming_exams"]["reason"], "AUTH_REQUIRED")

        # ujs_schedule returns structured error
        self.assertTrue(lines[4]["result"]["isError"])
        sched_err = json.loads(lines[4]["result"]["content"][0]["text"])
        self.assertEqual(sched_err["error"], "AUTH_REQUIRED")

    def test_content_length_framing_and_errors(self) -> None:
        raw_in = (
            _make_cl_frame({"jsonrpc": "2.0", "id": 1, "method": "ping"})
            + _make_cl_frame({"jsonrpc": "2.0", "id": 2, "method": "unknown/method"})
        )
        stdout = io.BytesIO()
        with tempfile.TemporaryDirectory() as tmp:
            server = McpStdioServer(self._build_client(tmp), stdin=io.BytesIO(raw_in), stdout=stdout)
            rc = server.run()
        self.assertEqual(rc, 0)
        frames = _read_cl_frames(stdout.getvalue())
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0]["result"], {})
        self.assertEqual(frames[1]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
