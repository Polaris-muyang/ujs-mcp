"""Pure stdlib MCP STDIO JSON-RPC 2.0 server.

Supports both newline-delimited JSON (NDJSON) and Content-Length framed messages,
replying using the framing detected on the incoming stream.
"""

import json
import sys
from typing import Any, BinaryIO, Dict, Optional, Tuple

from ujs_mcp import __version__
from ujs_mcp.http_client import UjsHttpClient
from ujs_mcp.tools import TOOL_DEFINITIONS, dispatch_tool

DEFAULT_PROTOCOL_VERSION = "2024-11-05"


class McpStdioServer:
    """Minimal, dependency-free MCP STDIO server."""

    def __init__(
        self,
        client: Optional[UjsHttpClient] = None,
        *,
        stdin: Optional[BinaryIO] = None,
        stdout: Optional[BinaryIO] = None,
    ) -> None:
        self.client = client or UjsHttpClient()
        self.stdin = stdin if stdin is not None else sys.stdin.buffer
        self.stdout = stdout if stdout is not None else sys.stdout.buffer
        self._framing: Optional[str] = None  # "content-length" | "ndjson"

    def _read_message(self) -> Tuple[Optional[Dict[str, Any]], bool]:
        """Read one JSON-RPC message. Returns (msg, eof)."""
        while True:
            line = self.stdin.readline()
            if not line:
                return None, True
            stripped = line.strip()
            if not stripped:
                continue

            lower = stripped.lower()
            if lower.startswith(b"content-length:"):
                self._framing = self._framing or "content-length"
                try:
                    content_length = int(stripped.split(b":", 1)[1].strip())
                except ValueError:
                    return {"__parse_error__": "Invalid Content-Length header"}, False
                # Consume remaining headers until empty line.
                while True:
                    hdr = self.stdin.readline()
                    if not hdr or hdr in (b"\r\n", b"\n"):
                        break
                body = self.stdin.read(content_length)
                if len(body) < content_length:
                    return None, True
                try:
                    parsed = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return {"__parse_error__": "Invalid JSON"}, False
                return (parsed if isinstance(parsed, dict) else {"__parse_error__": "Expected JSON object"}), False

            # Treat as newline-delimited JSON.
            self._framing = self._framing or "ndjson"
            try:
                parsed = json.loads(stripped.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return {"__parse_error__": "Invalid JSON"}, False
            return (parsed if isinstance(parsed, dict) else {"__parse_error__": "Expected JSON object"}), False

    def _write_message(self, payload: Dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self._framing == "content-length":
            header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
            self.stdout.write(header + encoded)
        else:
            self.stdout.write(encoded + b"\n")
        self.stdout.flush()

    @staticmethod
    def _error_response(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": code, "message": message},
        }

    def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if "__parse_error__" in msg:
            return self._error_response(None, -32700, f"Parse error: {msg['__parse_error__']}")

        msg_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notifications have no id and expect no response.
        if msg_id is None:
            return None

        if method == "initialize":
            proto = params.get("protocolVersion")
            version = proto if isinstance(proto, str) and proto else DEFAULT_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "ujs-mcp", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"tools": TOOL_DEFINITIONS},
            }

        if method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name:
                return self._error_response(msg_id, -32602, "Invalid params: missing tool name")
            raw_args = params.get("arguments")
            if raw_args is not None and not isinstance(raw_args, dict):
                return self._error_response(msg_id, -32602, "Invalid params: arguments must be an object")
            payload, is_error = dispatch_tool(tool_name, raw_args, self.client)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(payload, ensure_ascii=False, indent=2),
                        }
                    ],
                    "isError": is_error,
                },
            }

        return self._error_response(msg_id, -32601, f"Method not found: {method}")

    def run(self) -> int:
        while True:
            msg, eof = self._read_message()
            if eof:
                return 0
            if msg is None:
                continue
            response = self.handle_message(msg)
            if response is not None:
                self._write_message(response)
