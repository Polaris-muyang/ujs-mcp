"""UJS Wisedu CAS authentication: QR login and CASTGC session refresh."""

import os
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, Optional, TextIO

from ujs_mcp.config import (
    ensure_private_dir,
    CAS_LOGIN_URL,
    CAS_QR_CODE_URL,
    CAS_QR_GET_URL,
    CAS_QR_STATUS_URL,
    EHALL_LOGIN_URL,
    JWXT_SSO_URL,
    WEBVPN_BASE_URL,
    WEBVPN_CAS_LOGIN_URL,
    YKT_CAS_LOGIN_URL,
)
from ujs_mcp.errors import AuthRequiredError, QrLoginError, UpstreamError, ValidationError
from ujs_mcp.http_client import UjsHttpClient
from ujs_mcp.qr_render import build_scannable_png, enable_windows_ansi, render_png_to_terminal
from ujs_mcp.webvpn import WEBVPN_HOST, decode_webvpn_url

SERVICE_URL_MAP = {
    "ehall": EHALL_LOGIN_URL,
    "cas": CAS_LOGIN_URL,
    "webvpn": WEBVPN_CAS_LOGIN_URL,
    "jwxt": JWXT_SSO_URL,
    "ykt": YKT_CAS_LOGIN_URL,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class _QrFormParser(HTMLParser):
    """Extracts action and hidden inputs from <form id="qrLoginForm">."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_qr_form = False
        self.found = False
        self.action: str = ""
        self.fields: Dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag_l == "form":
            if attr_map.get("id") == "qrLoginForm":
                self._in_qr_form = True
                self.found = True
                self.action = attr_map.get("action", "")
        elif tag_l == "input" and self._in_qr_form:
            input_type = attr_map.get("type", "text").lower()
            name = attr_map.get("name", "")
            if name and input_type in ("hidden", "text", ""):
                self.fields[name] = attr_map.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form" and self._in_qr_form:
            self._in_qr_form = False


class _HasLoginFormParser(HTMLParser):
    """Detects whether an HTML response is still showing the CAS login form."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.has_login_form = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() == "form":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if attr_map.get("id") in ("casLoginForm", "qrLoginForm"):
                self.has_login_form = True


def parse_qr_login_form(html: str) -> Dict[str, Any]:
    """Parse CAS login HTML and return qrLoginForm action and hidden fields."""
    parser = _QrFormParser()
    parser.feed(html)
    if not parser.found:
        raise QrLoginError(
            "未在 CAS 登录页面找到扫码登录表单（qrLoginForm）。",
            hint="可能页面结构已变更，或当前会话已处于登录状态。",
        )
    fields = dict(parser.fields)
    fields.setdefault("dllt", "qrLogin")
    fields.setdefault("_eventId", "submit")
    fields.setdefault("rmShown", "1")
    fields.setdefault("uuid", "")
    return {"action": parser.action, "fields": fields}


def _open_file_native(path: Path) -> None:
    if sys.platform.startswith("win") and hasattr(os, "startfile"):
        os.startfile(str(path))  # type: ignore[attr-defined]


def _build_login_url(service_url: str) -> str:
    if not service_url or service_url == CAS_LOGIN_URL:
        return CAS_LOGIN_URL
    return f"{CAS_LOGIN_URL}?{urllib.parse.urlencode({'service': service_url})}"


def qr_login(
    client: UjsHttpClient,
    *,
    service: str = "ehall",
    poll_interval: float = 1.5,
    timeout_sec: float = 180.0,
    open_image: Optional[bool] = None,
    output_stream: Optional[TextIO] = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Perform interactive CAS QR login and persist CASTGC on success."""
    if service not in SERVICE_URL_MAP:
        raise ValidationError(
            "不支持的服务标识。",
            hint=f"可选值：{', '.join(sorted(SERVICE_URL_MAP))}",
        )
    out = output_stream or sys.stderr
    # An explicit login choice takes precedence over the previous session.
    if client.config.webvpn_mode == "auto":
        client.config.webvpn_mode = "always" if service == "webvpn" else "off"
    if service in ("ehall", "jwxt"):
        out.write("校内直连可能使用明文 HTTP，请仅在可信校园网使用。\n")
    service_url = SERVICE_URL_MAP[service]
    if service == "webvpn":
        # Seed wengine_vpn_ticket cookie before CAS callback redirects back to WebVPN.
        try:
            client.request("GET", WEBVPN_BASE_URL + "/", follow_redirects=False)
        except UpstreamError:
            pass
    login_url = _build_login_url(service_url)

    login_resp = client.request("GET", login_url)
    if login_resp.status != 200:
        raise UpstreamError(f"打开 CAS 登录页失败（HTTP {login_resp.status}）。")

    form_info = parse_qr_login_form(login_resp.text())
    action_url = urllib.parse.urljoin(login_resp.url, form_info["action"] or "/cas/login")
    if service_url and service_url != CAS_LOGIN_URL and "service=" not in action_url:
        sep = "&" if "?" in action_url else "?"
        action_url = f"{action_url}{sep}{urllib.parse.urlencode({'service': service_url})}"

    ts_ms = int(time.time() * 1000)
    qr_get_resp = client.request("GET", CAS_QR_GET_URL, params={"ts": ts_ms, "uuid": ""})
    uuid = qr_get_resp.text().strip()
    if qr_get_resp.status != 200 or not uuid:
        raise QrLoginError("获取扫码登录 UUID 失败。", details={"status": qr_get_resp.status})

    qr_img_resp = client.request("GET", CAS_QR_CODE_URL, params={"uuid": uuid})
    if qr_img_resp.status != 200 or not qr_img_resp.body:
        raise QrLoginError("获取登录二维码图片失败。", details={"status": qr_img_resp.status})

    tmp_png = None
    auto_open = sys.platform.startswith("win") if open_image is None else bool(open_image)
    use_ansi = enable_windows_ansi()
    try:
        try:
            rendered = render_png_to_terminal(qr_img_resp.body, use_ansi=use_ansi)
        except ValueError as exc:
            rendered = ""
            out.write(f"[ujs-mcp] 终端二维码渲染失败：{exc}\n")

        if auto_open or not rendered:
            ensure_private_dir(client.config.home_dir)
            try:
                scannable = build_scannable_png(qr_img_resp.body, scale=8, quiet_zone=4)
            except ValueError:
                scannable = qr_img_resp.body
            with tempfile.NamedTemporaryFile(
                dir=client.config.home_dir, prefix="tmp_qr", suffix=".png", delete=False,
            ) as image:
                tmp_png = Path(image.name)
                image.write(scannable)
            opened = False
            try:
                _open_file_native(tmp_png)
                opened = True
            except OSError:
                opened = False
            if opened:
                out.write("[ujs-mcp] 已自动打开高清二维码图片窗口，请扫码确认（结束后临时文件将自动删除）。\n")
            else:
                out.write("[ujs-mcp] 已生成高清二维码图片（若未自动弹出，可直接扫描下方终端二维码）。\n")

        if rendered:
            out.write("请使用江苏大学统一身份认证支持的应用扫码登录：\n")
            out.write(rendered + "\n")
        out.write(f"等待扫码确认中（超时 {int(timeout_sec)} 秒）...\n")
        out.flush()

        deadline = time.monotonic() + max(5.0, float(timeout_sec))
        notified_scanned = False
        while time.monotonic() < deadline:
            status_resp = client.request(
                "GET",
                CAS_QR_STATUS_URL,
                params={"ts": int(time.time() * 1000), "uuid": uuid},
            )
            code = status_resp.text().strip()
            if code == "1":
                out.write("已确认登录，正在换取会话...\n")
                out.flush()
                fields = dict(form_info["fields"])
                fields["uuid"] = uuid
                submit_resp = client.request(
                    "POST",
                    action_url,
                    data=fields,
                    headers={"Referer": login_resp.url},
                    follow_redirects=True,
                )
                if not client.cookie_store.has_cookie("CASTGC", "ujs.edu.cn"):
                    raise QrLoginError(
                        "扫码确认已提交，但未获取到 CASTGC 会话 Cookie。",
                        hint="请确认二维码回调是否变化，或抓包对比 POST /cas/login 参数。",
                        details={"status": submit_resp.status},
                    )
                now_iso = _utc_now_iso()
                client.cookie_store.update_meta(
                    auth_method="qr",
                    last_login_at=now_iso,
                    last_refresh_at=now_iso,
                    last_service=service,
                )
                client.cookie_store.save()
                client.circuit_breaker.reset()
                return {
                    "ok": True,
                    "service": service,
                    "auth_method": "qr",
                    "logged_in_at": now_iso,
                    "session": client.cookie_store.cookie_summary(),
                }
            if code == "2" and not notified_scanned:
                notified_scanned = True
                out.write("已扫描二维码，请在手机端确认登录...\n")
                out.flush()
            elif code == "3":
                raise QrLoginError("二维码已失效，请重新运行 ujs-mcp --login。")
            sleeper(max(0.5, float(poll_interval)))

        raise QrLoginError(f"等待扫码超时（{int(timeout_sec)} 秒），请重试。")
    finally:
        if tmp_png is not None:
            try:
                tmp_png.unlink(missing_ok=True)
            except OSError:
                out.write("临时二维码未能删除，请检查本地会话目录。\n")


def _is_cas_login_page(url: str, html: str) -> bool:
    real_url, _ = decode_webvpn_url(url)
    parsed = urllib.parse.urlsplit(real_url)
    host = (parsed.hostname or "").lower()
    if host == "pass.ujs.edu.cn" and "/cas/login" in parsed.path:
        parser = _HasLoginFormParser()
        parser.feed(html)
        return parser.has_login_form
    return False


def is_auth_redirect_response(url: str, html: str) -> bool:
    """Detect redirects/pages requiring re-authentication (CAS, WebVPN, or jwxt login)."""
    if _is_cas_login_page(url, html):
        return True
    real_url, _ = decode_webvpn_url(url)
    parsed = urllib.parse.urlsplit(real_url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").rstrip("/").lower()
    if host == WEBVPN_HOST and path == "/login":
        return True
    if host == "jwxt.ujs.edu.cn" and ("login_slogin" in path or "xtgl/login" in path):
        return True
    if "login_slogin.html" in (html[:2000] if html else ""):
        return True
    return False


def activate_cas_service(client: UjsHttpClient, service_url: str) -> bool:
    """Exchange a persisted CASTGC for a service ticket and activate the target session.

    Works both on-campus (direct) and off-campus (via WebVPN rewriting in UjsHttpClient).
    """
    if not client.cookie_store.has_cookie("CASTGC", "ujs.edu.cn"):
        return False

    cas_url = _build_login_url(service_url)
    try:
        cas_resp = client.request("GET", cas_url, follow_redirects=False)
    except UpstreamError:
        return False

    if cas_resp.status not in (301, 302, 303, 307, 308):
        return False
    location = cas_resp.get_header("Location", "").strip()
    if not location or "ticket=" not in location:
        return False

    resolved_loc = urllib.parse.urljoin(cas_url, location)
    try:
        landed = client.request("GET", resolved_loc, follow_redirects=True)
    except UpstreamError:
        return False

    if is_auth_redirect_response(landed.url, landed.text()) or landed.status >= 400:
        return False

    client.cookie_store.save()
    return True


def _strip_bearer_prefix(token: str) -> str:
    cleaned = token.strip()
    if cleaned.lower().startswith("bearer "):
        return cleaned[7:].strip()
    return cleaned


def activate_ykt_token(client: UjsHttpClient, *, max_hops: int = 8) -> Optional[str]:
    """Exchange persisted CASTGC via Synjones wisedu CAS flow for a YKT bearer token."""
    if not client.cookie_store.has_cookie("CASTGC", "ujs.edu.cn"):
        return None

    cur_url = YKT_CAS_LOGIN_URL
    for _ in range(max_hops):
        try:
            resp = client.request("GET", cur_url, follow_redirects=False)
        except UpstreamError:
            return None

        if resp.status not in (301, 302, 303, 307, 308):
            return None
        location = resp.get_header("Location", "").strip()
        if not location:
            return None

        joined = urllib.parse.urljoin(resp.url, location)
        real_loc, _ = decode_webvpn_url(joined)
        parsed = urllib.parse.urlsplit(real_loc)
        qs = urllib.parse.parse_qs(parsed.query)

        auth_vals = qs.get("synjones-auth") or qs.get("synjones_auth") or []
        if auth_vals and auth_vals[0].strip():
            token = _strip_bearer_prefix(auth_vals[0])
            client.cookie_store.set_internal_token("synjones_auth", token, "ykt.ujs.edu.cn")
            return token

        cur_url = real_loc
    return None


def refresh_session(client: UjsHttpClient, *, service: str = "ehall") -> Dict[str, Any]:
    """Reuse persisted CASTGC to refresh a target campus service session."""
    if service not in SERVICE_URL_MAP:
        raise ValidationError(
            "不支持的服务标识。",
            hint=f"可选值：{', '.join(sorted(SERVICE_URL_MAP))}",
        )

    client.circuit_breaker.check()

    if not client.cookie_store.has_cookie("CASTGC", "ujs.edu.cn"):
        raise AuthRequiredError(
            "本地未找到有效的 CASTGC 会话。",
            hint="请在本地终端运行 ujs-mcp --login（校外加 --service webvpn）扫码登录。",
        )

    if service == "ykt":
        token = activate_ykt_token(client)
        if not token:
            client.circuit_breaker.record_failure("ykt CAS token activation failed")
            raise AuthRequiredError(
                "未能使用本地 CASTGC 换取校园卡（ykt.ujs.edu.cn）令牌。",
                hint="请在本地终端运行 ujs-mcp --login --service webvpn 重新扫码登录。",
            )
        now_iso = _utc_now_iso()
        client.circuit_breaker.record_success()
        client.cookie_store.update_meta(last_refresh_at=now_iso)
        client.cookie_store.save()
        return {
            "ok": True,
            "service": service,
            "refreshed_at": now_iso,
            "landed_host": "ykt.ujs.edu.cn",
            "status": 200,
            "session": client.cookie_store.cookie_summary(),
        }

    if service == "jwxt":
        if not activate_cas_service(client, JWXT_SSO_URL):
            client.circuit_breaker.record_failure("jwxt SSO activation failed")
            raise AuthRequiredError(
                "未能使用本地 CASTGC 激活教务系统会话。",
                hint="请在本地终端运行 ujs-mcp --login --service webvpn 重新扫码登录。",
            )
        now_iso = _utc_now_iso()
        client.circuit_breaker.record_success()
        # Preserve last_service (e.g. "webvpn") so off-campus proxy preference is not overwritten.
        client.cookie_store.update_meta(last_refresh_at=now_iso)
        client.cookie_store.save()
        return {
            "ok": True,
            "service": service,
            "refreshed_at": now_iso,
            "landed_host": "jwxt.ujs.edu.cn",
            "status": 200,
            "session": client.cookie_store.cookie_summary(),
        }

    if service == "webvpn":
        try:
            client.request("GET", WEBVPN_BASE_URL + "/", follow_redirects=False)
        except UpstreamError:
            pass
        target_url = _build_login_url(WEBVPN_CAS_LOGIN_URL)
    else:
        target_url = SERVICE_URL_MAP[service]

    resp = client.request("GET", target_url, follow_redirects=True)
    body_text = resp.text()
    final_parsed = urllib.parse.urlsplit(resp.url)
    final_host = (final_parsed.hostname or "").lower()
    final_path = (final_parsed.path or "").rstrip("/").lower()

    if is_auth_redirect_response(resp.url, body_text):
        client.circuit_breaker.record_failure(f"CASTGC rejected while refreshing {service}")
        raise AuthRequiredError(
            "CASTGC 已失效，已被重定向回登录页。",
            hint=f"请在本地终端运行 ujs-mcp --login --service {service} 重新扫码登录。",
        )

    if service == "ehall" and not final_host.endswith("ehall.ujs.edu.cn"):
        client.circuit_breaker.record_failure(f"ehall refresh landed on {final_host}")
        raise UpstreamError(
            "融合门户会话刷新未落地到 ehall.ujs.edu.cn。",
            details={"landed_host": final_host, "status": resp.status},
        )

    if service == "webvpn" and (final_host != WEBVPN_HOST or final_path == "/login"):
        client.circuit_breaker.record_failure("webvpn refresh failed")
        raise UpstreamError(
            "WebVPN 会话刷新未完成登录回调。",
            details={"landed_host": final_host, "status": resp.status},
        )

    if resp.status >= 400:
        client.circuit_breaker.record_failure(f"refresh HTTP {resp.status}")
        raise UpstreamError(
            f"刷新 {service} 会话失败（HTTP {resp.status}）。",
            details={"status": resp.status, "host": final_host},
        )

    now_iso = _utc_now_iso()
    client.circuit_breaker.record_success()
    meta_updates: Dict[str, Any] = {"last_refresh_at": now_iso}
    if service in ("ehall", "webvpn"):
        meta_updates["last_service"] = service
    client.cookie_store.update_meta(**meta_updates)
    client.cookie_store.save()
    return {
        "ok": True,
        "service": service,
        "refreshed_at": now_iso,
        "landed_host": final_host,
        "status": resp.status,
        "session": client.cookie_store.cookie_summary(),
    }
