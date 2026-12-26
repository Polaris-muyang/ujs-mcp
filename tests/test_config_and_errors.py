"""Tests for config, path redaction, and structured errors."""

import unittest
from pathlib import Path

from ujs_mcp.config import MIN_DOMAIN_INTERVAL_SEC, UjsConfig, redact_path
from ujs_mcp.errors import (
    AuthRequiredError,
    CircuitBreakerOpenError,
    EndpointPendingCaptureError,
)


class ConfigAndErrorsTest(unittest.TestCase):
    def test_min_interval_clamped(self) -> None:
        cfg = UjsConfig(home_dir=Path("."), min_domain_interval=0.01)
        self.assertGreaterEqual(cfg.min_domain_interval, MIN_DOMAIN_INTERVAL_SEC)

    def test_invalid_webvpn_mode_defaults_auto(self) -> None:
        cfg = UjsConfig(home_dir=Path("."), webvpn_mode="bogus")
        self.assertEqual(cfg.webvpn_mode, "auto")

    def test_redact_path_under_home(self) -> None:
        target = Path.home() / ".ujs-mcp" / "session.json"
        self.assertEqual(redact_path(target), "~/.ujs-mcp/session.json")

    def test_redact_path_outside_home_only_filename(self) -> None:
        target = Path(r"C:\nonexistent-secret-dir\custom_session.json")
        self.assertEqual(redact_path(target), "custom_session.json")

    def test_error_serialization(self) -> None:
        err = AuthRequiredError("need login", hint="run --login", details={"service": "ehall"})
        self.assertEqual(
            err.to_dict(),
            {
                "error": "AUTH_REQUIRED",
                "message": "need login",
                "hint": "run --login",
                "details": {"service": "ehall"},
            },
        )
        self.assertEqual(CircuitBreakerOpenError("open").code, "CIRCUIT_BREAKER_OPEN")
        self.assertEqual(EndpointPendingCaptureError("pending").code, "ENDPOINT_PENDING_CAPTURE")


if __name__ == "__main__":
    unittest.main()
