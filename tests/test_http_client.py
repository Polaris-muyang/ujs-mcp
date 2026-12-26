"""Tests for rate limiting, circuit breaker, and persistent cookie jar."""

import http.cookiejar
import os
import tempfile
import unittest
from pathlib import Path

from ujs_mcp.errors import CircuitBreakerOpenError
from ujs_mcp.http_client import CircuitBreaker, DomainRateLimiter, PersistentCookieJar


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.slept = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class HttpClientPrimitivesTest(unittest.TestCase):
    def test_domain_rate_limiter_enforces_interval(self) -> None:
        clock = _FakeClock()
        limiter = DomainRateLimiter(min_interval=0.2, clock=clock.time, sleeper=clock.sleep)

        self.assertEqual(limiter.wait("https://pass.ujs.edu.cn/cas/login"), 0.0)
        # Same domain immediately -> sleeps full 0.2s
        slept = limiter.wait("https://pass.ujs.edu.cn/cas/qrCode/get")
        self.assertAlmostEqual(slept, 0.2, places=6)
        # Different domain immediately -> no sleep
        self.assertEqual(limiter.wait("http://ehall.ujs.edu.cn/login"), 0.0)

    def test_circuit_breaker_opens_and_recovers(self) -> None:
        clock = _FakeClock(start=1000.0)
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "cb.json"
            cb = CircuitBreaker(state_file, threshold=3, cooldown_sec=60, clock=clock.time)
            cb.check()

            cb.record_failure("fail1")
            cb.record_failure("fail2")
            cb.check()  # below threshold
            cb.record_failure("fail3")

            with self.assertRaises(CircuitBreakerOpenError):
                cb.check()
            self.assertEqual(cb.status()["state"], "open")

            # Advance past cooldown -> half_open allowed
            clock.now += 61.0
            self.assertEqual(cb.status()["state"], "half_open")
            cb.check()

            # Persistence check
            reloaded = CircuitBreaker(state_file, threshold=3, cooldown_sec=60, clock=clock.time)
            self.assertEqual(reloaded.status()["consecutive_failures"], 3)

            # Reset clears state
            reloaded.record_success()
            self.assertEqual(reloaded.status()["state"], "closed")
            self.assertEqual(reloaded.status()["consecutive_failures"], 0)

    def test_persistent_cookie_jar_roundtrip_and_redaction(self) -> None:
        secret_value = "TGT-SUPER-SECRET-TOKEN-12345"
        with tempfile.TemporaryDirectory() as tmp:
            session_file = Path(tmp) / "session.json"
            store = PersistentCookieJar(session_file)
            cookie = http.cookiejar.Cookie(
                version=0,
                name="CASTGC",
                value=secret_value,
                port=None,
                port_specified=False,
                domain="pass.ujs.edu.cn",
                domain_specified=True,
                domain_initial_dot=False,
                path="/cas",
                path_specified=True,
                secure=True,
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": None},
                rfc2109=False,
            )
            store.jar.set_cookie(cookie)
            store.update_meta(auth_method="qr", last_service="ehall")
            store.save()

            if os.name == "nt":
                self.assertNotIn(secret_value, session_file.read_text(encoding="utf-8"))
            else:
                self.assertEqual(session_file.stat().st_mode & 0o777, 0o600)
            reloaded = PersistentCookieJar(session_file)
            self.assertTrue(reloaded.has_cookie("CASTGC", "ujs.edu.cn"))
            summary = reloaded.cookie_summary()
            self.assertTrue(summary["has_castgc"])
            self.assertEqual(summary["total_cookies"], 1)
            self.assertNotIn(secret_value, str(summary))


if __name__ == "__main__":
    unittest.main()
