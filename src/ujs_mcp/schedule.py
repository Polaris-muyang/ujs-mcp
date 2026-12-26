"""UJS academic affairs (jwxt.ujs.edu.cn) schedule and calendar module."""

import json
import re
from datetime import date
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

from ujs_mcp import auth
from ujs_mcp.config import (
    JWXT_PERIOD_TIME_URL,
    JWXT_SCHEDULE_API_URL,
    JWXT_SCHEDULE_INDEX_URL,
    JWXT_SSO_URL,
)
from ujs_mcp.errors import AuthRequiredError, UpstreamError, ValidationError
from ujs_mcp.http_client import UjsHttpClient

ENDPOINT_READY = True
VALID_MODES = ("day", "week", "calendar")

_SEMESTER_MAP = {
    "1": "3",
    "2": "12",
    "3": "16",
    "12": "12",
    "16": "16",
}
_XQM_TO_LABEL = {"3": "1", "12": "2", "16": "3"}
_WEEKDAY_LABELS = {
    1: "星期一",
    2: "星期二",
    3: "星期三",
    4: "星期四",
    5: "星期五",
    6: "星期六",
    7: "星期日",
}
_PERIOD_NUM_RE = re.compile(r"\d+")


def infer_default_term(ref_date: date) -> Tuple[str, str]:
    """Infer Zhengfang (xnm, xqm) from a calendar date."""
    if ref_date.month >= 9:
        return str(ref_date.year), "3"
    if ref_date.month == 1:
        return str(ref_date.year - 1), "3"
    return str(ref_date.year - 1), "12"


class _IndexDefaultsParser(HTMLParser):
    """Extracts selected xnm/xqm and optional hidden xh from the schedule index HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._cur_select: Optional[str] = None
        self.defaults: Dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t == "select":
            key = (amap.get("name") or amap.get("id") or "").lower()
            if key in ("xnm", "xqm"):
                self._cur_select = key
        elif t == "option" and self._cur_select:
            if "selected" in amap:
                val = amap.get("value", "").strip()
                if val:
                    self.defaults[self._cur_select] = val
        elif t == "input":
            name = (amap.get("name") or amap.get("id") or "").lower()
            if name in ("xh", "xh_id", "xnm", "xqm") and name not in self.defaults:
                val = amap.get("value", "").strip()
                if val:
                    self.defaults[name] = val

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "select":
            self._cur_select = None


def parse_index_defaults(html: str) -> Dict[str, str]:
    parser = _IndexDefaultsParser()
    parser.feed(html)
    return parser.defaults


def parse_period_range(jcor: str, jc: str = "") -> Tuple[int, int]:
    """Parse period string such as '1-2', '3-4节', or '5' into (start, end)."""
    nums = [int(n) for n in _PERIOD_NUM_RE.findall(jcor or jc or "")]
    if not nums:
        return (0, 0)
    if len(nums) == 1:
        return (nums[0], nums[0])
    return (min(nums), max(nums))


def _trim_hhmm(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) >= 5 and text[2] == ":":
        return text[:5]
    return text


def parse_period_times(raw_list: Any) -> Dict[int, Dict[str, str]]:
    """Build {period_num: {start, end, section}} from skxxMobile_cxRsdjc.html JSON."""
    mapping: Dict[int, Dict[str, str]] = {}
    if not isinstance(raw_list, list):
        return mapping
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        try:
            period_num = int(str(item.get("jcmc", "")).strip())
        except ValueError:
            continue
        mapping[period_num] = {
            "start": _trim_hhmm(item.get("qssj", "")),
            "end": _trim_hhmm(item.get("jssj", "")),
            "section": str(item.get("rsdmc", "")).strip(),
        }
    return mapping


def normalize_course(item: Dict[str, Any], period_map: Dict[int, Dict[str, str]]) -> Dict[str, Any]:
    """Normalize one Zhengfang kbList item without emitting student PII."""
    try:
        weekday = int(str(item.get("xqj", "0")).strip())
    except ValueError:
        weekday = 0
    jcor = str(item.get("jcor") or item.get("jcs") or "").strip()
    jc = str(item.get("jc") or "").strip()
    start_p, end_p = parse_period_range(jcor, jc)
    start_time = period_map.get(start_p, {}).get("start", "") if start_p else ""
    end_time = period_map.get(end_p, {}).get("end", "") if end_p else ""
    periods_label = jcor or (f"{start_p}-{end_p}" if start_p and end_p != start_p else str(start_p or ""))

    return {
        "name": str(item.get("kcmc", "")).strip(),
        "weekday": weekday,
        "weekday_label": str(item.get("xqjmc") or _WEEKDAY_LABELS.get(weekday, "")).strip(),
        "periods": periods_label,
        "start_period": start_p,
        "end_period": end_p,
        "start_time": start_time,
        "end_time": end_time,
        "weeks": str(item.get("zcd", "")).strip(),
        "location": str(item.get("cdmc", "")).strip(),
        "campus": str(item.get("xqmc", "")).strip(),
        "teacher": str(item.get("xm", "")).strip(),
        "category": str(item.get("kcxz", "")).strip(),
        "credits": str(item.get("xf", "")).strip(),
        "course_code": str(item.get("kch", "")).strip(),
        "is_early_class": bool(start_p and start_p <= 2),
    }


def _normalize_practical(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": str(item.get("kcmc", "")).strip(),
        "teacher": str(item.get("jsxm", "")).strip(),
        "weeks": str(item.get("qsjsz", "")).strip(),
        "credits": str(item.get("xf", "")).strip(),
        "category": str(item.get("kclb", "")).strip(),
    }


def _extract_week_dates(raw_json: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw_days = raw_json.get("rqazcList")
    if not isinstance(raw_days, list):
        return []
    days: List[Dict[str, Any]] = []
    for entry in raw_days:
        if not isinstance(entry, dict):
            continue
        try:
            xqj = int(entry.get("xqj", 0))
        except (TypeError, ValueError):
            xqj = 0
        rq = str(entry.get("rq", "")).strip()
        if rq:
            days.append(
                {
                    "weekday": xqj,
                    "weekday_label": str(entry.get("xqjmc") or _WEEKDAY_LABELS.get(xqj, "")).strip(),
                    "date": rq,
                }
            )
    days.sort(key=lambda d: d["weekday"])
    return days


def parse_schedule_payload(
    raw_json: Dict[str, Any],
    period_map: Dict[int, Dict[str, str]],
) -> Dict[str, Any]:
    """Parse Zhengfang xskbcxMobile_cxXsKb.html JSON, stripping all student PII."""
    xsxx = raw_json.get("xsxx") if isinstance(raw_json.get("xsxx"), dict) else {}
    xnm = str(xsxx.get("XNM") or "").strip()
    xqm = str(xsxx.get("XQM") or "").strip()
    academic_year = str(xsxx.get("XNMC") or (f"{xnm}-{int(xnm) + 1}" if xnm.isdigit() else "")).strip()
    semester_label = str(xsxx.get("XQMMC") or _XQM_TO_LABEL.get(xqm, "")).strip()

    raw_kb = raw_json.get("kbList") if isinstance(raw_json.get("kbList"), list) else []
    courses = [normalize_course(item, period_map) for item in raw_kb if isinstance(item, dict)]
    courses.sort(key=lambda c: (c["weekday"], c["start_period"], c["name"]))

    raw_sjk = raw_json.get("sjkList") if isinstance(raw_json.get("sjkList"), list) else []
    practical_courses = [_normalize_practical(item) for item in raw_sjk if isinstance(item, dict)]

    campus_id = "1"
    for item in raw_kb:
        if isinstance(item, dict) and item.get("xqh_id"):
            campus_id = str(item["xqh_id"]).strip()
            break

    return {
        "term": {
            "academic_year": academic_year,
            "semester": semester_label,
            "xnm": xnm,
            "xqm": xqm,
        },
        "week": str(raw_json.get("zs", "")).strip(),
        "campus_id": campus_id,
        "week_dates": _extract_week_dates(raw_json),
        "courses": courses,
        "practical_courses": practical_courses,
    }


def _fetch_schedule_json(
    client: UjsHttpClient,
    *,
    xnm: str,
    xqm: str,
    zs: int,
    xh: str = "",
) -> Dict[str, Any]:
    form = {
        "xnm": xnm,
        "xqm": xqm,
        "zs": str(zs),
        "kblx": "1",
        "doType": "app",
        "xh": xh,
    }
    resp = client.request(
        "POST",
        JWXT_SCHEDULE_API_URL,
        data=form,
        headers={
            "Referer": JWXT_SCHEDULE_INDEX_URL,
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    body = resp.text()
    if resp.status == 901 or auth.is_auth_redirect_response(resp.url, body):
        raise AuthRequiredError(
            "教务系统会话已失效，需要重新登录。",
            hint="请先调用 ujs_auth_refresh（service=jwxt 或 webvpn），或在终端运行 ujs-mcp --login --service webvpn。",
        )
    if resp.status >= 400:
        raise UpstreamError(f"查询课表接口失败（HTTP {resp.status}）。")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise UpstreamError("教务系统课表接口返回的不是合法 JSON（可能会话已过期）。") from exc
    if not isinstance(parsed, dict):
        raise UpstreamError("教务系统课表接口返回格式异常。")
    return parsed


def _fetch_period_map(
    client: UjsHttpClient,
    *,
    xnm: str,
    xqm: str,
    xqh_id: str,
) -> Dict[int, Dict[str, str]]:
    try:
        resp = client.request(
            "POST",
            JWXT_PERIOD_TIME_URL,
            data={"xnm": xnm, "xqm": xqm, "xqh_id": xqh_id or "1"},
            headers={
                "Referer": JWXT_SCHEDULE_INDEX_URL,
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        if resp.status >= 400:
            return {}
        return parse_period_times(json.loads(resp.text()))
    except (UpstreamError, json.JSONDecodeError, ValueError):
        return {}


def _parse_iso_date(raw: Optional[str]) -> date:
    if raw is None or not str(raw).strip():
        return date.today()
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError as exc:
        raise ValidationError("target_date 必须是合法的 YYYY-MM-DD 日期格式。") from exc


def _monday_from_week_dates(week_dates: List[Dict[str, Any]]) -> Optional[date]:
    for entry in week_dates:
        if entry.get("weekday") == 1 and entry.get("date"):
            try:
                return date.fromisoformat(entry["date"])
            except ValueError:
                return None
    return None


def get_schedule(
    client: UjsHttpClient,
    *,
    mode: str = "week",
    week: Optional[int] = None,
    target_date: Optional[str] = None,
    year: Optional[str] = None,
    semester: Optional[str] = None,
) -> Dict[str, Any]:
    """Query UJS academic calendar and personal schedule."""
    if mode not in VALID_MODES:
        raise ValidationError(
            f"不支持的课表查询模式：{mode}",
            hint=f"可选值：{', '.join(VALID_MODES)}",
        )
    if week is not None and (not isinstance(week, int) or isinstance(week, bool) or week < 1 or week > 30):
        raise ValidationError("教学周参数 week 须为 1~30 之间的整数。")

    ref_date = _parse_iso_date(target_date)
    client.circuit_breaker.check()

    index_resp = client.request("GET", JWXT_SCHEDULE_INDEX_URL)
    index_html = index_resp.text()
    if index_resp.status == 901 or auth.is_auth_redirect_response(index_resp.url, index_html):
        if auth.activate_cas_service(client, JWXT_SSO_URL):
            index_resp = client.request("GET", JWXT_SCHEDULE_INDEX_URL)
            index_html = index_resp.text()
    if index_resp.status == 901 or auth.is_auth_redirect_response(index_resp.url, index_html):
        raise AuthRequiredError(
            "访问教务系统课表页需要登录态（已被重定向至登录页）。",
            hint="请先调用 ujs_auth_refresh（service=jwxt 或 webvpn），或在终端运行 ujs-mcp --login --service webvpn。",
        )
    if index_resp.status >= 400:
        raise UpstreamError(f"打开教务课表页失败（HTTP {index_resp.status}）。")

    defaults = parse_index_defaults(index_html)
    fallback_xnm, fallback_xqm = infer_default_term(ref_date)

    if year is not None and str(year).strip():
        xnm = str(year).strip()
        if not xnm.isdigit():
            raise ValidationError("year 参数须为学年起始年份数字（如 '2026'）。")
    else:
        xnm = defaults.get("xnm") or fallback_xnm

    if semester is not None and str(semester).strip():
        sem_key = str(semester).strip()
        if sem_key not in _SEMESTER_MAP:
            raise ValidationError("semester 参数可选：'1'、'2'、'3'（或正方代码 '3'、'12'、'16'）。")
        xqm = _SEMESTER_MAP[sem_key]
    else:
        xqm = defaults.get("xqm") or fallback_xqm

    xh = defaults.get("xh") or defaults.get("xh_id") or ""

    in_semester = True
    term_start_date: Optional[str] = None

    if week is not None:
        target_week = week
        raw_payload = _fetch_schedule_json(client, xnm=xnm, xqm=xqm, zs=target_week, xh=xh)
    else:
        week1_payload = _fetch_schedule_json(client, xnm=xnm, xqm=xqm, zs=1, xh=xh)
        week1_dates = _extract_week_dates(week1_payload)
        monday1 = _monday_from_week_dates(week1_dates)
        if monday1 is not None:
            term_start_date = monday1.isoformat()
            computed_week = ((ref_date - monday1).days // 7) + 1
            if 1 <= computed_week <= 25:
                target_week = computed_week
                raw_payload = (
                    week1_payload
                    if target_week == 1
                    else _fetch_schedule_json(client, xnm=xnm, xqm=xqm, zs=target_week, xh=xh)
                )
            else:
                in_semester = False
                target_week = computed_week
                raw_payload = week1_payload
        else:
            target_week = 1
            raw_payload = week1_payload

    initial_parsed = parse_schedule_payload(raw_payload, {})
    period_map = _fetch_period_map(client, xnm=xnm, xqm=xqm, xqh_id=initial_parsed["campus_id"])
    parsed = parse_schedule_payload(raw_payload, period_map)

    if not term_start_date and target_week == 1:
        mon = _monday_from_week_dates(parsed["week_dates"])
        if mon is not None:
            term_start_date = mon.isoformat()

    term_info = parsed["term"]
    if not term_info["xnm"]:
        term_info["xnm"] = xnm
    if not term_info["xqm"]:
        term_info["xqm"] = xqm
    if not term_info["academic_year"] and xnm.isdigit():
        term_info["academic_year"] = f"{xnm}-{int(xnm) + 1}"
    if not term_info["semester"]:
        term_info["semester"] = _XQM_TO_LABEL.get(xqm, xqm)

    if mode == "calendar":
        return {
            "mode": "calendar",
            "term": term_info,
            "term_start_date": term_start_date,
            "target_date": ref_date.isoformat(),
            "week": target_week,
            "in_semester": in_semester,
            "week_dates": parsed["week_dates"] if in_semester else [],
        }

    if mode == "day":
        weekday = ref_date.isoweekday()
        day_courses = (
            [c for c in parsed["courses"] if c["weekday"] == weekday]
            if in_semester
            else []
        )
        early_classes = [c for c in day_courses if c["is_early_class"]]
        return {
            "mode": "day",
            "term": term_info,
            "term_start_date": term_start_date,
            "date": ref_date.isoformat(),
            "weekday": weekday,
            "weekday_label": _WEEKDAY_LABELS[weekday],
            "week": target_week,
            "in_semester": in_semester,
            "course_count": len(day_courses),
            "courses": day_courses,
            "early_classes": early_classes,
        }

    return {
        "mode": "week",
        "term": term_info,
        "term_start_date": term_start_date,
        "week": target_week,
        "in_semester": in_semester,
        "week_dates": parsed["week_dates"],
        "course_count": len(parsed["courses"]),
        "courses": parsed["courses"],
        "practical_courses": parsed["practical_courses"],
    }
