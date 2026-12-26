"""UJS academics module: grades/GPA, exam schedules, and credit progress."""

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from ujs_mcp import auth
from ujs_mcp.config import (
    JWXT_CREDITS_INDEX_URL,
    JWXT_EXAMS_API_URL,
    JWXT_EXAMS_INDEX_URL,
    JWXT_GRADES_API_URL,
    JWXT_GRADES_INDEX_URL,
    JWXT_SSO_URL,
)
from ujs_mcp.errors import AuthRequiredError, UpstreamError, ValidationError
from ujs_mcp.http_client import HttpResponse, UjsHttpClient

ENDPOINT_READY = True
VALID_ACTIONS = ("grades", "exams", "credits")

_SEMESTER_MAP = {
    "1": "3",
    "2": "12",
    "3": "16",
    "12": "12",
    "16": "16",
}
_EXAM_DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
_GPA_RE = re.compile(
    r"平均学分绩点(?:<!--[^>]*-->|\s|</a>)*（GPA）：(?:<[^>]+>|\s)*([0-9]+(?:\.[0-9]+)?)",
    re.S,
)
_CREDIT_NODE_RE = re.compile(
    r"<p[^>]*\byxxf=['\"]([^'\"]*)['\"][^>]*\byqzdxf=['\"]([^'\"]*)['\"][^>]*\bsftg=['\"]([^'\"]*)['\"][^>]*>(.*?)</p>",
    re.S | re.I,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_JS_CONCAT_RE = re.compile(r'\+\s*\$\.i18n\.get\([^)]+\)\s*/\*\s*([^*]+?)\s*\*/\s*\+?')


def _normalize_term_params(year: Optional[str], semester: Optional[str]) -> Tuple[str, str]:
    xnm = ""
    xqm = ""
    if year is not None and str(year).strip():
        raw_year = str(year).strip()
        if not raw_year.isdigit():
            raise ValidationError("year 参数须为学年起始年份数字（如 '2026'）。")
        xnm = raw_year
    if semester is not None and str(semester).strip():
        raw_sem = str(semester).strip()
        if raw_sem not in _SEMESTER_MAP:
            raise ValidationError("semester 参数可选：'1'、'2'、'3'（或正方代码 '3'、'12'、'16'）。")
        xqm = _SEMESTER_MAP[raw_sem]
    return xnm, xqm


def _to_float(val: Any) -> Optional[float]:
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return None


def _ensure_jwxt_page(client: UjsHttpClient, index_url: str) -> HttpResponse:
    resp = client.request("GET", index_url)
    html = resp.text()
    if resp.status == 901 or auth.is_auth_redirect_response(resp.url, html):
        if auth.activate_cas_service(client, JWXT_SSO_URL):
            resp = client.request("GET", index_url)
            html = resp.text()
    if resp.status == 901 or auth.is_auth_redirect_response(resp.url, html):
        raise AuthRequiredError(
            "访问教务系统需要登录态（已被重定向至登录页）。",
            hint="请先调用 ujs_auth_refresh（service=jwxt 或 webvpn），或在终端运行 ujs-mcp --login --service webvpn。",
        )
    if resp.status >= 400:
        raise UpstreamError(f"打开教务页面失败（HTTP {resp.status}）。")
    return resp


def _jwxt_post_json(
    client: UjsHttpClient,
    api_url: str,
    index_url: str,
    form: Dict[str, str],
) -> Dict[str, Any]:
    headers = {"Referer": index_url, "X-Requested-With": "XMLHttpRequest"}
    resp = client.request("POST", api_url, data=form, headers=headers)
    body = resp.text()
    if resp.status == 901 or auth.is_auth_redirect_response(resp.url, body):
        if auth.activate_cas_service(client, JWXT_SSO_URL):
            resp = client.request("POST", api_url, data=form, headers=headers)
            body = resp.text()
    if resp.status == 901 or auth.is_auth_redirect_response(resp.url, body):
        raise AuthRequiredError(
            "教务系统会话已失效，需要重新登录。",
            hint="请先调用 ujs_auth_refresh（service=jwxt 或 webvpn），或在终端运行 ujs-mcp --login --service webvpn。",
        )
    if resp.status >= 400:
        raise UpstreamError(f"教务接口请求失败（HTTP {resp.status}）。")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise UpstreamError("教务接口返回的不是合法 JSON。") from exc
    if not isinstance(parsed, dict):
        raise UpstreamError("教务接口返回格式异常。")
    return parsed


def parse_grades_payload(raw_json: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize Zhengfang grades JSON and compute credit-weighted GPA without PII."""
    items = raw_json.get("items") if isinstance(raw_json.get("items"), list) else []
    grades: List[Dict[str, Any]] = []
    total_credits = 0.0
    gpa_credit_sum = 0.0
    gpa_weighted_sum = 0.0

    for item in items:
        if not isinstance(item, dict):
            continue
        credits_val = _to_float(item.get("xf"))
        jd_val = _to_float(item.get("jd"))
        if credits_val is not None and credits_val > 0:
            total_credits += credits_val
            if jd_val is not None:
                gpa_credit_sum += credits_val
                gpa_weighted_sum += credits_val * jd_val

        grades.append(
            {
                "course_name": str(item.get("kcmc", "")).strip(),
                "course_code": str(item.get("kch", "")).strip(),
                "academic_year": str(item.get("xnmmc", "")).strip(),
                "semester": str(item.get("xqmmc", "")).strip(),
                "score": str(item.get("cj", "")).strip(),
                "score_numeric": _to_float(item.get("bfzcj")),
                "gpa_point": jd_val,
                "credits": str(item.get("xf", "")).strip(),
                "credit_gpa": _to_float(item.get("xfjd")),
                "category": str(item.get("kcxzmc", "")).strip(),
                "course_type": str(item.get("kclbmc", "")).strip(),
                "exam_nature": str(item.get("ksxz", "")).strip(),
                "teacher": str(item.get("jsxm", "")).strip(),
            }
        )

    weighted_gpa = round(gpa_weighted_sum / gpa_credit_sum, 3) if gpa_credit_sum > 0 else None
    total_count = raw_json.get("totalCount")
    return {
        "total_count": int(total_count) if isinstance(total_count, int) else len(grades),
        "returned": len(grades),
        "total_credits": round(total_credits, 2),
        "weighted_gpa": weighted_gpa,
        "grades": grades,
    }


def parse_exams_payload(raw_json: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize Zhengfang exam schedule JSON, stripping all student PII."""
    items = raw_json.get("items") if isinstance(raw_json.get("items"), list) else []
    exams: List[Dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        raw_time = str(item.get("kssj", "")).strip()
        m_date = _EXAM_DATE_RE.search(raw_time)
        exam_date = m_date.group(1) if m_date else None
        exams.append(
            {
                "exam_name": str(item.get("ksmc", "")).strip(),
                "course_name": str(item.get("kcmc", "")).strip(),
                "course_code": str(item.get("kch", "")).strip(),
                "exam_time": raw_time,
                "exam_date": exam_date,
                "location": str(item.get("cdmc", "")).strip(),
                "campus": str(item.get("cdxqmc") or item.get("xqmc") or "").strip(),
                "academic_year": str(item.get("xnmc", "")).strip(),
                "semester": str(item.get("xqmmc", "")).strip(),
                "credits": str(item.get("xf", "")).strip(),
                "retake": str(item.get("cxbj", "")).strip(),
                "school": str(item.get("kkxy", "")).strip(),
            }
        )

    exams.sort(key=lambda e: (e.get("exam_date") or "9999-99-99", e.get("exam_time") or ""))
    total_count = raw_json.get("totalCount")
    return {
        "total_count": int(total_count) if isinstance(total_count, int) else len(exams),
        "returned": len(exams),
        "exams": exams,
    }


def parse_credits_html(html: str) -> Dict[str, Any]:
    """Extract overall GPA and curriculum credit progress nodes from xsxyqk HTML."""
    m_gpa = _GPA_RE.search(html)
    overall_gpa = _to_float(m_gpa.group(1)) if m_gpa else None

    modules: List[Dict[str, Any]] = []
    seen = set()
    for yxxf, yqzdxf, sftg, inner_html in _CREDIT_NODE_RE.findall(html):
        cleaned = _JS_CONCAT_RE.sub(lambda m: m.group(1), inner_html)
        cleaned = _TAG_STRIP_RE.sub("", cleaned)
        cleaned = cleaned.replace("&nbsp;", " ").replace('"', "").replace("'", "")
        cleaned = " ".join(cleaned.split()).strip(" +")
        if not cleaned:
            continue
        req_val = _to_float(yqzdxf)
        earned_val = _to_float(yxxf)
        if req_val is None and earned_val is None:
            continue
        rem_val = (
            round(max(0.0, req_val - earned_val), 2)
            if req_val is not None and earned_val is not None
            else None
        )
        # Extract concise module label before trailing JS expressions or summary markers.
        label = re.split(
            r"要求学分|获得学分|未获得学分|要求门次|创新活动|\s*\+\s*",
            cleaned,
            maxsplit=1,
        )[0].strip(" :：+")
        label = label or cleaned[:40]
        dedup_key = (label, req_val, earned_val)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        modules.append(
            {
                "module": label,
                "required_credits": req_val,
                "earned_credits": earned_val,
                "remaining_credits": rem_val,
                "passed": sftg.strip() == "1",
            }
        )

    return {
        "overall_gpa": overall_gpa,
        "module_count": len(modules),
        "modules": modules,
    }


def get_grades(
    client: UjsHttpClient,
    *,
    year: Optional[str] = None,
    semester: Optional[str] = None,
    limit: int = 50,
) -> Dict[str, Any]:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 200:
        raise ValidationError("limit 参数须为 1~200 之间的整数。")
    xnm, xqm = _normalize_term_params(year, semester)
    client.circuit_breaker.check()
    _ensure_jwxt_page(client, JWXT_GRADES_INDEX_URL)
    form = {
        "xnm": xnm,
        "xqm": xqm,
        "_search": "false",
        "queryModel.showCount": str(limit),
        "queryModel.currentPage": "1",
        "queryModel.sortName": "",
        "queryModel.sortOrder": "asc",
        "time": "0",
    }
    raw = _jwxt_post_json(client, JWXT_GRADES_API_URL, JWXT_GRADES_INDEX_URL, form)
    data = parse_grades_payload(raw)
    data["action"] = "grades"
    data["filter"] = {"year": xnm or None, "semester": semester or None}
    return data


def get_exams(
    client: UjsHttpClient,
    *,
    year: Optional[str] = None,
    semester: Optional[str] = None,
    limit: int = 50,
) -> Dict[str, Any]:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 100:
        raise ValidationError("limit 参数须为 1~100 之间的整数。")
    xnm, xqm = _normalize_term_params(year, semester)
    client.circuit_breaker.check()
    _ensure_jwxt_page(client, JWXT_EXAMS_INDEX_URL)
    form = {
        "xnm": xnm,
        "xqm": xqm,
        "ksmcdmb_id": "",
        "kch": "",
        "kc": "",
        "ksrq": "",
        "kkbm_id": "",
        "_search": "false",
        "queryModel.showCount": str(limit),
        "queryModel.currentPage": "1",
        "queryModel.sortName": " ",
        "queryModel.sortOrder": "asc",
        "time": "0",
    }
    raw = _jwxt_post_json(client, JWXT_EXAMS_API_URL, JWXT_EXAMS_INDEX_URL, form)
    data = parse_exams_payload(raw)
    data["action"] = "exams"
    data["filter"] = {"year": xnm or None, "semester": semester or None}
    return data


def get_credits(client: UjsHttpClient) -> Dict[str, Any]:
    client.circuit_breaker.check()
    resp = _ensure_jwxt_page(client, JWXT_CREDITS_INDEX_URL)
    data = parse_credits_html(resp.text())
    data["action"] = "credits"
    return data


def query_academics(
    client: UjsHttpClient,
    *,
    action: str = "grades",
    year: Optional[str] = None,
    semester: Optional[str] = None,
    limit: int = 50,
) -> Dict[str, Any]:
    """Unified read-only entry for grades, exams, and credit progress."""
    if action not in VALID_ACTIONS:
        raise ValidationError(
            f"不支持的学业查询 action：{action}",
            hint=f"可选值：{', '.join(VALID_ACTIONS)}",
        )
    if action == "grades":
        return get_grades(client, year=year, semester=semester, limit=limit)
    if action == "exams":
        return get_exams(client, year=year, semester=semester, limit=limit)
    return get_credits(client)
