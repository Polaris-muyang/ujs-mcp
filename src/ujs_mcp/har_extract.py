"""Offline, privacy-safe HAR sanitizer and API structure extractor.

Filters noise/static assets, decodes Wengine WebVPN URLs back to real campus
domains, removes cookies/tokens/PII, truncates large arrays, and emits a compact
Markdown summary suitable for Phase 2 endpoint integration.
"""

import base64
import json
import re
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from ujs_mcp.webvpn import decode_webvpn_url

_STATIC_SUFFIXES = (
    ".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
    ".woff", ".woff2", ".ttf", ".eot", ".otf", ".map", ".mp3", ".mp4", ".pdf",
)

_NOISE_PATH_KEYWORDS = (
    "clicktimes.jsp",
    "dynclicks.jsp",
    "datainput.jsp",
    "newsvotedwr",
    "/cookie",
    "/collections",
    "locale.properties",
    "viewer.html",
    "track.min.js",
    "favicon.ico",
)

_IGNORED_MIME_PREFIXES = ("image/", "font/", "audio/", "video/")
_IGNORED_MIME_EXACT = {
    "text/css",
    "application/javascript",
    "text/javascript",
    "application/x-javascript",
    "application/pdf",
    "application/octet-stream",
}

_SENSITIVE_KEY_RE = re.compile(
    r"(?:cookie|token|ticket|secret|pass|pwd|auth|session|castgc|sfzh|idcard|card|"
    r"phone|mobile|tel|email|mail|^xh$|^xm$|^name$|bank_?acc|order_?id|xsxm|student|"
    r"stu_?no|user_?name|user_?id|account|openid|^gh$|^zgh$|^jgh$|lxdh|sjh|jsessionid|uuid)",
    re.I,
)

_SAFE_NUMERIC_KEY_RE = re.compile(
    r"(?:timestamp|^ts$|time|date|^id$|owner|page|size|limit|code|status|total)",
    re.I,
)

_JSESSIONID_RE = re.compile(r";jsessionid=[^/?#&]+", re.I)
_IDCARD_RE = re.compile(r"\b\d{17}[\dXx]\b")
_BANKCARD_RE = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LONG_DIGITS_RE = re.compile(r"(?<!\d)(\d{9,12})(?!\d)")


def _redact_text(text: str, *, key_hint: str = "") -> str:
    if not text:
        return text
    out = _JSESSIONID_RE.sub(";jsessionid=<REDACTED>", text)
    out = _IDCARD_RE.sub("<REDACTED_IDCARD>", out)
    out = _BANKCARD_RE.sub("<REDACTED_BANKCARD>", out)
    out = _EMAIL_RE.sub("<REDACTED_EMAIL>", out)
    out = _PHONE_RE.sub("<REDACTED_PHONE>", out)
    if not (key_hint and _SAFE_NUMERIC_KEY_RE.search(key_hint)):
        out = _LONG_DIGITS_RE.sub("<REDACTED_NUM>", out)
    return out


def _sanitize_url(url: str) -> str:
    cleaned = _JSESSIONID_RE.sub(";jsessionid=<REDACTED>", url)
    parsed = urllib.parse.urlsplit(cleaned)
    if not parsed.query:
        return _redact_text(cleaned)
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    redacted_pairs: List[Tuple[str, str]] = []
    for k, v in pairs:
        if _SENSITIVE_KEY_RE.search(k):
            redacted_pairs.append((k, "<REDACTED>"))
        else:
            redacted_pairs.append((k, _redact_text(v, key_hint=k)))
    new_query = urllib.parse.urlencode(redacted_pairs, safe="<>/:-._~")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, ""))


def _sanitize_obj(obj: Any, *, max_items: int = 2, max_str: int = 160, key_hint: str = "") -> Any:
    if isinstance(obj, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in obj.items():
            key = str(k)
            if _SENSITIVE_KEY_RE.search(key) and not isinstance(v, (dict, list)):
                sanitized[key] = "<REDACTED>"
            else:
                sanitized[key] = _sanitize_obj(v, max_items=max_items, max_str=max_str, key_hint=key)
        return sanitized
    if isinstance(obj, list):
        kept = [
            _sanitize_obj(item, max_items=max_items, max_str=max_str, key_hint=key_hint)
            for item in obj[:max_items]
        ]
        omitted = len(obj) - len(kept)
        if omitted > 0:
            kept.append(f"... ({omitted} more items omitted)")
        return kept
    if isinstance(obj, str):
        if key_hint and _SENSITIVE_KEY_RE.search(key_hint):
            return "<REDACTED>"
        val = _redact_text(obj, key_hint=key_hint)
        if len(val) > max_str:
            val = val[:max_str] + f"... ({len(val) - max_str} chars omitted)"
        return val
    if isinstance(obj, int) and not isinstance(obj, bool):
        if key_hint and _SENSITIVE_KEY_RE.search(key_hint):
            return "<REDACTED>"
        if 10**8 <= abs(obj) < 10**12 and not (key_hint and _SAFE_NUMERIC_KEY_RE.search(key_hint)):
            return "<REDACTED_NUM>"
    return obj


def _extract_set_cookie_names(headers: List[Dict[str, Any]]) -> List[str]:
    names: List[str] = []
    seen: Set[str] = set()
    for hdr in headers:
        if not isinstance(hdr, dict):
            continue
        if str(hdr.get("name", "")).lower() != "set-cookie":
            continue
        raw_val = str(hdr.get("value", ""))
        first = raw_val.split(";", 1)[0]
        if "=" in first:
            name = first.split("=", 1)[0].strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    names.sort()
    return names


def _get_header_value(headers: List[Dict[str, Any]], target: str) -> str:
    lower = target.lower()
    for hdr in headers:
        if isinstance(hdr, dict) and str(hdr.get("name", "")).lower() == lower:
            return str(hdr.get("value", ""))
    return ""


def _decode_response_text(content: Dict[str, Any]) -> str:
    text = content.get("text")
    if not isinstance(text, str):
        return ""
    if content.get("encoding") == "base64":
        try:
            return base64.b64decode(text).decode("utf-8", errors="replace")
        except (ValueError, UnicodeDecodeError):
            return ""
    return text


class _HtmlSummaryParser(HTMLParser):
    """Extracts compact structural hints from HTML pages without dumping PII."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._title_parts: List[str] = []
        self.iframes: List[str] = []
        self._in_a = False
        self._cur_href = ""
        self._cur_a_parts: List[str] = []
        self.links: List[Tuple[str, str]] = []
        self._cur_form: Optional[Dict[str, Any]] = None
        self.forms: List[Dict[str, Any]] = []
        self._in_table_depth = 0
        self._cur_table: Optional[Dict[str, Any]] = None
        self._cur_row: Optional[List[str]] = None
        self._cur_cell_parts: Optional[List[str]] = None
        self._cur_cell_is_th = False
        self.tables: List[Dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self._in_title = True
        elif t == "iframe":
            src = amap.get("src", "").strip()
            if src:
                self.iframes.append(src)
        elif t == "a":
            self._in_a = True
            self._cur_href = amap.get("href", "").strip()
            self._cur_a_parts = []
        elif t == "form":
            self._cur_form = {
                "id": amap.get("id", ""),
                "method": (amap.get("method") or "GET").upper(),
                "action": amap.get("action", ""),
                "fields": [],
            }
        elif t == "input" and self._cur_form is not None:
            name = amap.get("name", "").strip()
            if name and name not in self._cur_form["fields"]:
                self._cur_form["fields"].append(name)
        elif t == "table":
            self._in_table_depth += 1
            if self._in_table_depth == 1 and len(self.tables) < 2:
                self._cur_table = {"headers": [], "rows": []}
        elif t == "tr" and self._cur_table is not None:
            self._cur_row = []
        elif t in ("th", "td") and self._cur_row is not None:
            self._cur_cell_parts = []
            self._cur_cell_is_th = t == "th"

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        if self._in_a:
            self._cur_a_parts.append(data)
        if self._cur_cell_parts is not None:
            self._cur_cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        elif t == "a" and self._in_a:
            self._in_a = False
            label = " ".join("".join(self._cur_a_parts).split())
            if self._cur_href and not self._cur_href.startswith(("javascript:", "#")):
                self.links.append((label[:60], self._cur_href))
            self._cur_href = ""
            self._cur_a_parts = []
        elif t == "form" and self._cur_form is not None:
            self.forms.append(self._cur_form)
            self._cur_form = None
        elif t in ("th", "td") and self._cur_cell_parts is not None and self._cur_row is not None:
            cell = " ".join("".join(self._cur_cell_parts).split())[:40]
            self._cur_row.append(cell)
            self._cur_cell_parts = None
        elif t == "tr" and self._cur_row is not None and self._cur_table is not None:
            if any(self._cur_row):
                if self._cur_cell_is_th and not self._cur_table["headers"]:
                    self._cur_table["headers"] = self._cur_row
                elif len(self._cur_table["rows"]) < 2:
                    self._cur_table["rows"].append(self._cur_row)
            self._cur_row = None
        elif t == "table" and self._in_table_depth > 0:
            self._in_table_depth -= 1
            if self._in_table_depth == 0 and self._cur_table is not None:
                if self._cur_table["headers"] or self._cur_table["rows"]:
                    self.tables.append(self._cur_table)
                self._cur_table = None

    @property
    def title(self) -> str:
        return " ".join("".join(self._title_parts).split())[:100]


def _summarize_html(html: str) -> Dict[str, Any]:
    parser = _HtmlSummaryParser()
    parser.feed(html)
    summary: Dict[str, Any] = {}
    if parser.title:
        summary["title"] = _redact_text(parser.title)

    # Prioritize iframes referencing viewer.html or .pdf
    if parser.iframes:
        summary["iframes"] = [_sanitize_url(src) for src in parser.iframes[:5]]

    # Prioritize relevant campus links
    def link_priority(item: Tuple[str, str]) -> int:
        href = item[1].lower()
        if any(k in href for k in ("newscontenturl", "nry-", ".pdf")):
            return 0
        if any(k in href for k in (".jsp", "list", "kb", "schedule", "calendar")):
            return 1
        return 2

    ranked_links = sorted(parser.links, key=link_priority)
    seen_hrefs: Set[str] = set()
    kept_links: List[Dict[str, str]] = []
    for label, href in ranked_links:
        clean_href = _sanitize_url(href)
        if clean_href in seen_hrefs:
            continue
        seen_hrefs.add(clean_href)
        kept_links.append({"text": _redact_text(label), "href": clean_href})
        if len(kept_links) >= 10:
            break
    if kept_links:
        summary["links"] = kept_links

    if parser.forms:
        summary["forms"] = [
            {
                "id": f["id"],
                "method": f["method"],
                "action": _sanitize_url(f["action"]),
                "fields": f["fields"][:20],
            }
            for f in parser.forms[:3]
        ]

    if parser.tables:
        summary["tables"] = [
            {
                "headers": [_redact_text(h) for h in tbl["headers"][:10]],
                "sample_rows": [[_redact_text(c) for c in row[:10]] for row in tbl["rows"][:2]],
            }
            for tbl in parser.tables[:2]
        ]

    return summary


def _extract_request_payload(request: Dict[str, Any], *, max_items: int) -> Any:
    post_data = request.get("postData")
    if not isinstance(post_data, dict):
        return None
    mime = str(post_data.get("mimeType", "")).lower()
    text = post_data.get("text")
    params = post_data.get("params")

    if isinstance(text, str) and text.strip():
        if "json" in mime or text.lstrip().startswith(("{", "[")):
            try:
                return _sanitize_obj(json.loads(text), max_items=max_items)
            except json.JSONDecodeError:
                pass
        if "x-www-form-urlencoded" in mime or ("=" in text and "<" not in text):
            pairs = urllib.parse.parse_qsl(text, keep_blank_values=True)
            return _sanitize_obj({k: v for k, v in pairs}, max_items=max_items)
        return _redact_text(text[:240])

    if isinstance(params, list) and params:
        mapped = {str(p.get("name", "")): str(p.get("value", "")) for p in params if isinstance(p, dict)}
        return _sanitize_obj(mapped, max_items=max_items)
    return None


def _is_noise_request(real_url: str, mime_type: str) -> bool:
    parsed = urllib.parse.urlsplit(real_url)
    host = (parsed.hostname or "").lower()
    if not (host == "ujs.edu.cn" or host.endswith(".ujs.edu.cn")):
        return True

    path_lower = (parsed.path or "").lower()
    if any(path_lower.endswith(ext) for ext in _STATIC_SUFFIXES):
        return True
    if any(kw in path_lower for kw in _NOISE_PATH_KEYWORDS):
        return True

    mime_clean = mime_type.split(";", 1)[0].strip().lower()
    if mime_clean:
        if any(mime_clean.startswith(pref) for pref in _IGNORED_MIME_PREFIXES):
            return True
        if mime_clean in _IGNORED_MIME_EXACT:
            return True
    return False


def _dedup_key(method: str, real_url: str) -> Tuple[str, str, str, Tuple[str, ...]]:
    parsed = urllib.parse.urlsplit(real_url)
    norm_path = _JSESSIONID_RE.sub("", parsed.path or "/")
    qkeys = tuple(sorted({k for k, _ in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)}))
    return (method.upper(), (parsed.hostname or "").lower(), norm_path, qkeys)


def _process_entry(entry: Dict[str, Any], *, max_items: int) -> Optional[Dict[str, Any]]:
    req = entry.get("request")
    resp = entry.get("response")
    if not isinstance(req, dict) or not isinstance(resp, dict):
        return None

    raw_url = str(req.get("url", ""))
    method = str(req.get("method", "GET")).upper()
    content = resp.get("content") if isinstance(resp.get("content"), dict) else {}
    resp_headers = resp.get("headers") if isinstance(resp.get("headers"), list) else []
    mime = str(content.get("mimeType") or _get_header_value(resp_headers, "content-type") or "")

    real_url, via_webvpn = decode_webvpn_url(raw_url)
    if _is_noise_request(real_url, mime):
        return None

    status = resp.get("status", 0)
    sanitized_url = _sanitize_url(real_url)
    parsed = urllib.parse.urlsplit(real_url)
    query_dict = {k: v for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)}
    sanitized_query = _sanitize_obj(query_dict, max_items=max_items) if query_dict else None
    payload = _extract_request_payload(req, max_items=max_items)
    set_cookie_names = _extract_set_cookie_names(resp_headers)

    body_text = _decode_response_text(content)
    mime_lower = mime.lower()
    resp_kind = "empty"
    resp_summary: Any = None
    body_richness = 0

    if body_text.strip():
        stripped = body_text.lstrip()
        if "json" in mime_lower or stripped.startswith(("{", "[")):
            try:
                parsed_json = json.loads(body_text)
                resp_kind = "json"
                resp_summary = _sanitize_obj(parsed_json, max_items=max_items)
                body_richness = 3
            except json.JSONDecodeError:
                resp_kind = "text"
                resp_summary = _redact_text(stripped[:240])
                body_richness = 1
        elif "html" in mime_lower or stripped.lower().startswith(("<!doctype", "<html")):
            resp_kind = "html"
            resp_summary = _summarize_html(body_text)
            body_richness = 2
        else:
            resp_kind = "text"
            resp_summary = _redact_text(stripped[:240])
            body_richness = 1

    return {
        "key": _dedup_key(method, real_url),
        "method": method,
        "url": sanitized_url,
        "via_webvpn": via_webvpn,
        "status": status,
        "mime": mime.split(";", 1)[0].strip() if mime else "",
        "set_cookie_names": set_cookie_names,
        "query": sanitized_query,
        "payload": payload,
        "resp_kind": resp_kind,
        "resp_summary": resp_summary,
        "richness": body_richness,
    }


def extract_har_files(paths: List[Path], *, max_items: int = 2) -> str:
    """Parse one or more HAR files locally and return a sanitized Markdown report."""
    max_items = max(1, min(10, int(max_items)))
    total_entries = 0
    filtered_noise = 0
    deduped: Dict[Tuple[str, str, str, Tuple[str, ...]], Dict[str, Any]] = {}
    file_names: List[str] = []

    for raw_path in paths:
        path = Path(raw_path)
        file_names.append(path.name)
        with open(path, "r", encoding="utf-8-sig") as fh:
            har_data = json.load(fh)
        entries = har_data.get("log", {}).get("entries", []) if isinstance(har_data, dict) else []
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            total_entries += 1
            record = _process_entry(entry, max_items=max_items)
            if record is None:
                filtered_noise += 1
                continue
            key = record["key"]
            prev = deduped.get(key)
            if prev is None or record["richness"] > prev["richness"]:
                deduped[key] = record

    kept = list(deduped.values())
    lines: List[str] = [
        "# UJS HAR 脱敏接口摘要",
        "",
        f"- 处理文件（{len(file_names)}）：{', '.join(f'`{name}`' for name in file_names)}",
        f"- 原始请求数：{total_entries}，过滤静态/噪音/外域：{filtered_noise}，去重后保留：{len(kept)}",
        "- ⚠️ **发送前请快速肉眼复核一遍**，确保正文标题或文本片段中不含真实姓名、学号或敏感个人信息。",
        "",
    ]

    if not kept:
        lines.append("> 未提取到符合 `*.ujs.edu.cn` 的有效 API/页面请求，请确认录制时已刷新或打开目标页面。")
        return "\n".join(lines) + "\n"

    for idx, rec in enumerate(kept, start=1):
        vpn_tag = " `[via WebVPN]`" if rec["via_webvpn"] else ""
        lines.append(f"## {idx}. `{rec['method']}` {rec['url']}{vpn_tag}")
        meta_parts = [f"Status: `{rec['status']}`"]
        if rec["mime"]:
            meta_parts.append(f"Type: `{rec['mime']}`")
        if rec["set_cookie_names"]:
            meta_parts.append("Set-Cookie names: " + ", ".join(f"`{n}`" for n in rec["set_cookie_names"]))
        lines.append("- " + " | ".join(meta_parts))

        if rec["query"]:
            lines.append("- Query:")
            lines.append("```json")
            lines.append(json.dumps(rec["query"], ensure_ascii=False, indent=2))
            lines.append("```")

        if rec["payload"] is not None:
            lines.append("- Request Payload:")
            lines.append("```json")
            lines.append(json.dumps(rec["payload"], ensure_ascii=False, indent=2))
            lines.append("```")

        if rec["resp_summary"] is not None:
            lines.append(f"- Response ({rec['resp_kind']}):")
            if rec["resp_kind"] in ("json", "html"):
                lines.append("```json")
                lines.append(json.dumps(rec["resp_summary"], ensure_ascii=False, indent=2))
                lines.append("```")
            else:
                lines.append("```text")
                lines.append(str(rec["resp_summary"]))
                lines.append("```")
        lines.append("")

    return "\n".join(lines)
