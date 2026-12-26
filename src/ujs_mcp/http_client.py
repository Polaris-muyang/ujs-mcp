"""Rate-limited, circuit-broken stdlib HTTP client with persistent cookies."""

import http.cookiejar
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from ujs_mcp.config import (
    CB_COOLDOWN_SEC,
    CB_FAILURE_THRESHOLD,
    MIN_DOMAIN_INTERVAL_SEC,
    UjsConfig,
    atomic_write_json,
    read_json_file,
    load_session,
    save_session,
)
from ujs_mcp.errors import CircuitBreakerOpenError, UpstreamError
from ujs_mcp.webvpn import WEBVPN_HOST, encode_webvpn_url


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class HttpResponse:
    """Normalized HTTP response."""

    status: int
    url: str
    headers: Dict[str, str]
    body: bytes

    def text(self, encoding: str = "utf-8", errors: str = "replace") -> str:
        return self.body.decode(encoding, errors=errors)

    def get_header(self, name: str, default: str = "") -> str:
        target = name.lower()
        for key, value in self.headers.items():
            if key.lower() == target:
                return value
        return default


class _CampusTransport(urllib.request.BaseHandler):
    """Apply the same transport policy to initial requests and every redirect."""

    def __init__(self, allow_http: bool) -> None:
        self.allow_http = allow_http

    def default_open(self, req):
        url = urllib.parse.urlsplit(req.full_url)
        if url.hostname not in {
            "pass.ujs.edu.cn", "jwxt.ujs.edu.cn", "ehall.ujs.edu.cn",
            "ykt.ujs.edu.cn", WEBVPN_HOST,
        } or url.username is not None:
            raise UpstreamError("已阻止访问未授权的目标站点。")
        if url.scheme == "https" and url.port in (None, 443):
            return None
        if (self.allow_http and url.scheme == "http" and url.port in (None, 80)
                and url.hostname in {"ehall.ujs.edu.cn", "jwxt.ujs.edu.cn"}):
            return None
        raise UpstreamError("已阻止不安全的连接。", hint="请运行 ujs-mcp --login --service webvpn。")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


class DomainRateLimiter:
    """Enforces a minimum delay between requests to the same domain."""

    def __init__(
        self,
        min_interval: float = MIN_DOMAIN_INTERVAL_SEC,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.min_interval = max(MIN_DOMAIN_INTERVAL_SEC, float(min_interval))
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._last_request: Dict[str, float] = {}

    def wait(self, url: str) -> float:
        domain = urllib.parse.urlsplit(url).netloc.lower()
        if not domain:
            return 0.0
        with self._lock:
            now = self._clock()
            last = self._last_request.get(domain)
            slept = 0.0
            if last is not None:
                elapsed = now - last
                remaining = self.min_interval - elapsed
                if remaining > 0:
                    self._sleeper(remaining)
                    slept = remaining
                    now = self._clock()
            self._last_request[domain] = now
            return slept


class CircuitBreaker:
    """Persistent anti-lockout circuit breaker."""

    def __init__(
        self,
        state_file: Path,
        *,
        threshold: int = CB_FAILURE_THRESHOLD,
        cooldown_sec: int = CB_COOLDOWN_SEC,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.state_file = Path(state_file)
        self.threshold = max(1, int(threshold))
        self.cooldown_sec = max(1, int(cooldown_sec))
        self._clock = clock
        self._consecutive_failures = 0
        self._opened_at: Optional[float] = None
        self._last_error: Optional[str] = None
        self.load()

    def load(self) -> None:
        raw = read_json_file(self.state_file)
        try:
            self._consecutive_failures = max(0, int(raw.get("consecutive_failures", 0)))
        except (TypeError, ValueError):
            self._consecutive_failures = 0
        opened_at = raw.get("opened_at")
        if isinstance(opened_at, (int, float)):
            self._opened_at = float(opened_at)
        else:
            self._opened_at = None
        last_error = raw.get("last_error")
        self._last_error = str(last_error) if last_error else None

    def save(self) -> None:
        atomic_write_json(
            self.state_file,
            {
                "consecutive_failures": self._consecutive_failures,
                "opened_at": self._opened_at,
                "last_error": self._last_error,
            },
        )

    def _remaining_cooldown(self) -> int:
        if self._opened_at is None:
            return 0
        elapsed = self._clock() - self._opened_at
        remaining = self.cooldown_sec - elapsed
        return int(remaining) if remaining > 0 else 0

    def is_open(self) -> bool:
        return self._remaining_cooldown() > 0

    def check(self) -> None:
        remaining = self._remaining_cooldown()
        if remaining > 0:
            raise CircuitBreakerOpenError(
                f"防锁号熔断器处于冷却期，请等待约 {remaining} 秒后再试。",
                hint="若确认已解决认证问题，可在本地运行 ujs-mcp --reset-breaker 手动重置。",
                details={
                    "remaining_seconds": remaining,
                    "consecutive_failures": self._consecutive_failures,
                },
            )

    def record_failure(self, reason: str) -> None:
        self._consecutive_failures += 1
        self._last_error = str(reason)[:300]
        if self._consecutive_failures >= self.threshold:
            self._opened_at = self._clock()
        self.save()

    def record_success(self) -> None:
        if (
            self._consecutive_failures != 0
            or self._opened_at is not None
            or self._last_error is not None
        ):
            self.reset()

    def reset(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None
        self._last_error = None
        self.save()

    def status(self) -> Dict[str, Any]:
        remaining = self._remaining_cooldown()
        if remaining > 0:
            state = "open"
        elif self._opened_at is not None:
            state = "half_open"
        else:
            state = "closed"
        return {
            "state": state,
            "consecutive_failures": self._consecutive_failures,
            "threshold": self.threshold,
            "cooldown_sec": self.cooldown_sec,
            "remaining_seconds": remaining,
        }


class PersistentCookieJar:
    """JSON-persisted wrapper around http.cookiejar.CookieJar.

    Never exposes raw cookie values in summary methods.
    """

    def __init__(self, session_file: Path) -> None:
        self.session_file = Path(session_file)
        self.jar = http.cookiejar.CookieJar()
        self.meta: Dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        raw = load_session(self.session_file)
        self.jar = http.cookiejar.CookieJar()
        meta = raw.get("meta")
        self.meta = dict(meta) if isinstance(meta, dict) else {}
        cookies = raw.get("cookies", [])
        if not isinstance(cookies, list):
            return
        for item in cookies:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            value = item.get("value")
            domain = item.get("domain")
            if not isinstance(name, str) or not isinstance(value, str) or not isinstance(domain, str):
                continue
            path = str(item.get("path") or "/")
            secure = bool(item.get("secure", False))
            expires_raw = item.get("expires")
            expires = int(expires_raw) if isinstance(expires_raw, (int, float)) else None
            rest = item.get("rest")
            rest_dict = dict(rest) if isinstance(rest, dict) else {}
            domain_specified = bool(domain)
            domain_initial_dot = domain.startswith(".")
            cookie = http.cookiejar.Cookie(
                version=int(item.get("version", 0)),
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=domain_specified,
                domain_initial_dot=domain_initial_dot,
                path=path,
                path_specified=True,
                secure=secure,
                expires=expires,
                discard=expires is None,
                comment=None,
                comment_url=None,
                rest=rest_dict,
                rfc2109=False,
            )
            self.jar.set_cookie(cookie)

    def save(self) -> None:
        serialized: List[Dict[str, Any]] = []
        for cookie in self.jar:
            serialized.append(
                {
                    "version": cookie.version,
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain,
                    "path": cookie.path,
                    "secure": cookie.secure,
                    "expires": cookie.expires,
                    "rest": dict(cookie._rest) if hasattr(cookie, "_rest") and cookie._rest else {},
                }
            )
        save_session(
            self.session_file,
            {
                "schema_version": 1,
                "saved_at": _utc_now_iso(),
                "meta": self.meta,
                "cookies": serialized,
            },
        )

    def has_cookie(self, name: str, domain_suffix: Optional[str] = None) -> bool:
        now = time.time()
        for cookie in self.jar:
            if cookie.name != name:
                continue
            if cookie.expires is not None and cookie.expires <= now:
                continue
            if domain_suffix:
                norm_domain = cookie.domain.lstrip(".").lower()
                norm_suffix = domain_suffix.lstrip(".").lower()
                if norm_domain != norm_suffix and not norm_domain.endswith("." + norm_suffix):
                    continue
            return True
        return False

    def get_cookie_value(self, name: str, domain_suffix: Optional[str] = None) -> Optional[str]:
        now = time.time()
        for cookie in self.jar:
            if cookie.name != name:
                continue
            if cookie.expires is not None and cookie.expires <= now:
                continue
            if domain_suffix:
                norm_domain = cookie.domain.lstrip(".").lower()
                norm_suffix = domain_suffix.lstrip(".").lower()
                if norm_domain != norm_suffix and not norm_domain.endswith("." + norm_suffix):
                    continue
            return cookie.value
        return None

    def set_internal_token(self, name: str, value: str, domain: str) -> None:
        """Persist an internal bearer token in the session jar without exposing it."""
        cookie = http.cookiejar.Cookie(
            version=0,
            name=name,
            value=value,
            port=None,
            port_specified=False,
            domain=domain,
            domain_specified=True,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=True,
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": None},
            rfc2109=False,
        )
        self.jar.set_cookie(cookie)
        self.save()

    def cookie_summary(self) -> Dict[str, Any]:
        """Return redacted cookie statistics without any cookie values."""
        now = time.time()
        domains: Dict[str, List[str]] = {}
        total = 0
        for cookie in self.jar:
            if cookie.expires is not None and cookie.expires <= now:
                continue
            total += 1
            dom = cookie.domain.lstrip(".").lower() or "<unknown>"
            domains.setdefault(dom, [])
            if cookie.name not in domains[dom]:
                domains[dom].append(cookie.name)
        for names in domains.values():
            names.sort()
        return {
            "session_file_exists": self.session_file.is_file(),
            "total_cookies": total,
            "has_castgc": self.has_cookie("CASTGC", "ujs.edu.cn"),
            "has_webvpn_ticket": self.has_cookie("wengine_vpn_ticketwebvpn_ujs_edu_cn", "webvpn.ujs.edu.cn"),
            "has_ykt_token": self.has_cookie("synjones_auth", "ykt.ujs.edu.cn"),
            "domains": {dom: {"count": len(names), "names": names} for dom, names in sorted(domains.items())},
            "meta": dict(self.meta),
        }

    def update_meta(self, **kwargs: Any) -> None:
        self.meta.update(kwargs)

    def clear(self) -> None:
        self.jar.clear()
        self.meta = {}
        self.save()


class WebVpnProxyAdapter:
    """Wengine WebVPN URL rewriting adapter for off-campus access."""

    _DIRECT_ONLY_HOSTS = ("pass.ujs.edu.cn", WEBVPN_HOST)

    def __init__(self, vpn_host: str = WEBVPN_HOST) -> None:
        self.vpn_host = vpn_host

    def can_proxy(self, url: str) -> bool:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() not in ("http", "https") or not host:
            return False
        if host in self._DIRECT_ONLY_HOSTS:
            return False
        return host == "ujs.edu.cn" or host.endswith(".ujs.edu.cn")

    def rewrite_url(self, url: str) -> str:
        if not self.can_proxy(url):
            return url
        return encode_webvpn_url(url, vpn_host=self.vpn_host)


class UjsHttpClient:
    """Unified stdlib HTTP client integrating rate limiting, cookies, and breaker."""

    def __init__(
        self,
        config: Optional[UjsConfig] = None,
        *,
        rate_limiter: Optional[DomainRateLimiter] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
        cookie_store: Optional[PersistentCookieJar] = None,
        webvpn_adapter: Optional[WebVpnProxyAdapter] = None,
    ) -> None:
        self.config = config or UjsConfig()
        self.rate_limiter = rate_limiter or DomainRateLimiter(self.config.min_domain_interval)
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            self.config.circuit_breaker_file,
            threshold=self.config.cb_failure_threshold,
            cooldown_sec=self.config.cb_cooldown_sec,
        )
        self.cookie_store = cookie_store or PersistentCookieJar(self.config.session_file)
        self.webvpn_adapter = webvpn_adapter or WebVpnProxyAdapter()

    @property
    def default_service(self) -> str:
        if self.config.webvpn_mode == "always":
            return "webvpn"
        if self.config.webvpn_mode == "auto" and self.cookie_store.meta.get("last_service") == "webvpn":
            return "webvpn"
        return "ehall"

    def _build_opener(self, follow_redirects: bool) -> urllib.request.OpenerDirector:
        handlers: List[Any] = [
            _CampusTransport(self.default_service == "ehall"),
            urllib.request.HTTPCookieProcessor(self.cookie_store.jar),
        ]
        if not follow_redirects:
            handlers.append(_NoRedirectHandler())
        return urllib.request.build_opener(*handlers)

    def _prepare_url_and_body(
        self,
        url: str,
        params: Optional[Mapping[str, Any]],
        data: Optional[Union[Mapping[str, Any], bytes, str]],
        headers: Dict[str, str],
    ) -> Tuple[str, Optional[bytes]]:
        target = url
        if params:
            parsed = urllib.parse.urlsplit(target)
            existing = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            for key, value in params.items():
                if value is None:
                    continue
                existing.append((str(key), str(value)))
            target = urllib.parse.urlunsplit(
                (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(existing), parsed.fragment)
            )
        body: Optional[bytes] = None
        if data is None:
            body = None
        elif isinstance(data, bytes):
            body = data
        elif isinstance(data, str):
            body = data.encode("utf-8")
        else:
            body = urllib.parse.urlencode(
                [(str(k), "" if v is None else str(v)) for k, v in data.items()]
            ).encode("utf-8")
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        return target, body

    def _execute_once(
        self,
        method: str,
        url: str,
        body: Optional[bytes],
        headers: Dict[str, str],
        follow_redirects: bool,
        timeout: float,
    ) -> HttpResponse:
        self.rate_limiter.wait(url)
        opener = self._build_opener(follow_redirects)
        req = urllib.request.Request(url, data=body, method=method.upper())
        for key, value in headers.items():
            if key.lower() in {"synjones-auth", "authorization", "cookie", "referer"}:
                req.add_unredirected_header(key, value)
            else:
                req.add_header(key, value)
        try:
            with opener.open(req, timeout=timeout) as resp:
                resp_body = resp.read()
                resp_headers = dict(resp.headers.items())
                return HttpResponse(
                    status=int(resp.getcode() or 200),
                    url=resp.geturl(),
                    headers=resp_headers,
                    body=resp_body,
                )
        except urllib.error.HTTPError as exc:
            if not follow_redirects and exc.code in (301, 302, 303, 307, 308):
                resp_headers = dict(exc.headers.items()) if exc.headers else {}
                return HttpResponse(
                    status=int(exc.code),
                    url=url,
                    headers=resp_headers,
                    body=exc.read() if exc.fp else b"",
                )
            resp_headers = dict(exc.headers.items()) if exc.headers else {}
            return HttpResponse(
                status=int(exc.code),
                url=exc.geturl() or url,
                headers=resp_headers,
                body=exc.read() if exc.fp else b"",
            )

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        data: Optional[Union[Mapping[str, Any], bytes, str]] = None,
        headers: Optional[Mapping[str, str]] = None,
        follow_redirects: bool = True,
        timeout: Optional[float] = None,
    ) -> HttpResponse:
        req_headers = {"User-Agent": self.config.user_agent}
        if headers:
            req_headers.update({str(k): str(v) for k, v in headers.items()})
        target, body = self._prepare_url_and_body(url, params, data, req_headers)
        effective_timeout = float(timeout if timeout is not None else self.config.request_timeout)

        if self.config.webvpn_mode == "always" and self.webvpn_adapter.can_proxy(target):
            target = self.webvpn_adapter.rewrite_url(target)

        has_vpn_ticket = self.cookie_store.has_cookie("wengine_vpn_ticketwebvpn_ujs_edu_cn", "webvpn.ujs.edu.cn")
        prefer_webvpn = (
            self.config.webvpn_mode == "auto"
            and self.default_service == "webvpn"
            and self.webvpn_adapter.can_proxy(target)
        )
        if prefer_webvpn:
            proxied = self.webvpn_adapter.rewrite_url(target)
            try:
                return self._execute_once(method, proxied, body, req_headers, follow_redirects, effective_timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as vpn_exc:
                raise UpstreamError(
                    "WebVPN 代理请求失败。",
                    hint="请检查网络连接或重新运行 ujs-mcp --refresh --service webvpn。",
                ) from vpn_exc

        try:
            return self._execute_once(method, target, body, req_headers, follow_redirects, effective_timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if (
                self.config.webvpn_mode == "auto"
                and has_vpn_ticket
                and self.webvpn_adapter.can_proxy(target)
            ):
                proxied = self.webvpn_adapter.rewrite_url(target)
                try:
                    return self._execute_once(method, proxied, body, req_headers, follow_redirects, effective_timeout)
                except (urllib.error.URLError, TimeoutError, OSError) as vpn_exc:
                    raise UpstreamError(
                        "直连与 WebVPN 代理均失败。",
                        hint="请检查网络连接或 WebVPN 会话状态。",
                    ) from vpn_exc
            raise UpstreamError(
                "请求目标站点失败。",
                hint="若当前位于校外网络，请先运行 ujs-mcp --login --service webvpn 或连接校园 VPN。",
            ) from exc
