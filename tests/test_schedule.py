"""Offline tests for Zhengfang jwxt.ujs.edu.cn schedule and calendar module."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from unittest.mock import patch

from ujs_mcp import auth, schedule
from ujs_mcp.config import JWXT_PERIOD_TIME_URL, JWXT_SCHEDULE_API_URL, UjsConfig
from ujs_mcp.errors import AuthRequiredError, ValidationError
from ujs_mcp.http_client import HttpResponse, UjsHttpClient
from ujs_mcp.webvpn import encode_webvpn_url


class _StubClient(UjsHttpClient):
    def __init__(self, tmp_dir: str, handler) -> None:
        super().__init__(UjsConfig(home_dir=Path(tmp_dir)))
        self._handler = handler

    def request(self, method: str, url: str, **kwargs):  # type: ignore[override]
        return self._handler(method, url, kwargs)


def _sample_schedule_json(zs: int = 1) -> dict:
    # Week 1 Monday: 2027-02-22
    return {
        "zs": str(zs),
        "xsxx": {
            "XNM": "2026",
            "XQM": "12",
            "XNMC": "2026-2027",
            "XQMMC": "2",
            "XH": "2025999999",
            "XM": "虚构学生",
            "BJMC": "虚构班级01",
            "ZYMC": "虚构专业",
        },
        "rqazcList": [
            {"xqj": 1, "xqjmc": "星期一", "rq": "2027-02-22"},
            {"xqj": 2, "xqjmc": "星期二", "rq": "2027-02-23"},
            {"xqj": 3, "xqjmc": "星期三", "rq": "2027-02-24"},
        ],
        "kbList": [
            {
                "kcmc": "示例课程甲",
                "xqj": "1",
                "xqjmc": "星期一",
                "jcor": "1-2",
                "zcd": "1-16周",
                "cdmc": "教学楼A101",
                "xqmc": "本部",
                "xm": "教师A",
                "kcxz": "必修",
                "xf": "2.0",
                "kch": "DEMO001",
                "xqh_id": "1",
            },
            {
                "kcmc": "示例课程乙",
                "xqj": "1",
                "xqjmc": "星期一",
                "jcor": "5-6",
                "zcd": "1-12周",
                "cdmc": "教学楼B202",
                "xqmc": "本部",
                "xm": "教师B",
                "kcxz": "选修",
                "xf": "1.5",
                "kch": "DEMO002",
                "xqh_id": "1",
            },
            {
                "kcmc": "示例课程丙",
                "xqj": "2",
                "xqjmc": "星期二",
                "jcor": "3-4",
                "zcd": "1-16周",
                "cdmc": "实验楼C303",
                "xqmc": "本部",
                "xm": "教师C",
                "kcxz": "必修",
                "xf": "3.0",
                "kch": "DEMO003",
                "xqh_id": "1",
            },
        ],
        "sjkList": [
            {
                "kcmc": "示例实验课",
                "jsxm": "教师D",
                "qsjsz": "1-8周",
                "xf": "1.0",
                "kclb": "实验实践环节",
            }
        ],
    }


_SAMPLE_PERIODS = [
    {"jcmc": "1", "qssj": "08:00:00", "jssj": "08:45:00", "rsdmc": "上午"},
    {"jcmc": "2", "qssj": "08:55:00", "jssj": "09:40:00", "rsdmc": "上午"},
    {"jcmc": "5", "qssj": "14:00:00", "jssj": "14:45:00", "rsdmc": "下午"},
    {"jcmc": "6", "qssj": "14:55:00", "jssj": "15:40:00", "rsdmc": "下午"},
]

_SAMPLE_INDEX_HTML = """
<html><body>
  <select name="xnm">
    <option value="2025">2025-2026</option>
    <option value="2026" selected="selected">2026-2027</option>
  </select>
  <select name="xqm">
    <option value="3">1</option>
    <option value="12" selected="selected">2</option>
  </select>
  <input type="hidden" name="xh_id" value="2025999999"/>
</body></html>
"""


class ScheduleTest(unittest.TestCase):
    def _make_handler(self, calls: list):
        def handler(method: str, url: str, kwargs: dict) -> HttpResponse:
            calls.append((method, url, kwargs.get("data")))
            if url == JWXT_SCHEDULE_API_URL:
                zs = int((kwargs.get("data") or {}).get("zs", 1))
                return HttpResponse(200, url, {}, json.dumps(_sample_schedule_json(zs)).encode("utf-8"))
            if url == JWXT_PERIOD_TIME_URL:
                return HttpResponse(200, url, {}, json.dumps(_SAMPLE_PERIODS).encode("utf-8"))
            return HttpResponse(200, url, {}, _SAMPLE_INDEX_HTML.encode("utf-8"))

        return handler

    def test_infer_default_term(self) -> None:
        self.assertEqual(schedule.infer_default_term(date(2026, 10, 1)), ("2026", "3"))
        self.assertEqual(schedule.infer_default_term(date(2027, 1, 10)), ("2026", "3"))
        self.assertEqual(schedule.infer_default_term(date(2027, 3, 1)), ("2026", "12"))

    def test_parse_period_range(self) -> None:
        self.assertEqual(schedule.parse_period_range("1-2"), (1, 2))
        self.assertEqual(schedule.parse_period_range("", "3-4节"), (3, 4))
        self.assertEqual(schedule.parse_period_range("5"), (5, 5))

    def test_week_mode_strips_student_pii_and_adds_times(self) -> None:
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, self._make_handler(calls))
            res = schedule.get_schedule(client, mode="week", week=1)
        self.assertEqual(res["mode"], "week")
        self.assertEqual(res["term"]["academic_year"], "2026-2027")
        self.assertEqual(res["term"]["semester"], "2")
        self.assertEqual(res["term_start_date"], "2027-02-22")
        self.assertEqual(res["course_count"], 3)
        first = res["courses"][0]
        self.assertEqual(first["name"], "示例课程甲")
        self.assertEqual(first["start_time"], "08:00")
        self.assertEqual(first["end_time"], "09:40")
        self.assertTrue(first["is_early_class"])
        self.assertEqual(len(res["practical_courses"]), 1)

        serialized = json.dumps(res, ensure_ascii=False)
        for pii in ("2025999999", "虚构学生", "虚构班级01", "虚构专业"):
            self.assertNotIn(pii, serialized)

    def test_day_mode_inside_semester_and_cross_week(self) -> None:
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, self._make_handler(calls))
            # 2027-03-01 is Monday of Week 2
            res = schedule.get_schedule(client, mode="day", target_date="2027-03-01")
        self.assertTrue(res["in_semester"])
        self.assertEqual(res["week"], 2)
        self.assertEqual(res["weekday"], 1)
        self.assertEqual(res["course_count"], 2)
        self.assertEqual(len(res["early_classes"]), 1)
        self.assertEqual(res["early_classes"][0]["name"], "示例课程甲")

    def test_day_mode_before_semester_returns_empty_gracefully(self) -> None:
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, self._make_handler(calls))
            # Before 2027-02-22 (e.g. winter break)
            res = schedule.get_schedule(client, mode="day", target_date="2026-12-26")
        self.assertFalse(res["in_semester"])
        self.assertEqual(res["term_start_date"], "2027-02-22")
        self.assertEqual(res["course_count"], 0)
        self.assertEqual(res["courses"], [])

    def test_calendar_mode(self) -> None:
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, self._make_handler(calls))
            res = schedule.get_schedule(client, mode="calendar", target_date="2027-02-24")
        self.assertEqual(res["mode"], "calendar")
        self.assertTrue(res["in_semester"])
        self.assertEqual(res["week"], 1)
        self.assertEqual(res["term_start_date"], "2027-02-22")
        self.assertEqual(len(res["week_dates"]), 3)

    def test_auth_redirect_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(
                tmp,
                lambda m, u, kw: HttpResponse(200, "https://webvpn.ujs.edu.cn/login", {}, b"<html>login</html>"),
            )
            with self.assertRaises(AuthRequiredError):
                schedule.get_schedule(client, mode="week")

    def test_invalid_semester_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, self._make_handler([]))
            with self.assertRaises(ValidationError):
                schedule.get_schedule(client, mode="week", semester="99")

    def test_webvpn_jwxt_login_redirect_detected_and_auto_activated(self) -> None:
        vpn_login_url = encode_webvpn_url("http://jwxt.ujs.edu.cn/xtgl/login_slogin.html")
        self.assertTrue(auth.is_auth_redirect_response(vpn_login_url, "<html>login</html>"))

        attempts = {"index": 0}

        def handler(method: str, url: str, kwargs: dict) -> HttpResponse:
            if url == JWXT_SCHEDULE_API_URL:
                return HttpResponse(200, url, {}, json.dumps(_sample_schedule_json(1)).encode("utf-8"))
            if url == JWXT_PERIOD_TIME_URL:
                return HttpResponse(200, url, {}, json.dumps(_SAMPLE_PERIODS).encode("utf-8"))
            attempts["index"] += 1
            if attempts["index"] == 1:
                return HttpResponse(200, vpn_login_url, {}, b"<html>login</html>")
            return HttpResponse(200, url, {}, _SAMPLE_INDEX_HTML.encode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, handler)
            with patch("ujs_mcp.auth.activate_cas_service", return_value=True) as mock_activate:
                res = schedule.get_schedule(client, mode="week", week=1)
        mock_activate.assert_called_once()
        self.assertEqual(res["course_count"], 3)

    def test_http_901_raises_auth_required(self) -> None:
        def handler(method: str, url: str, kwargs: dict) -> HttpResponse:
            if url == JWXT_SCHEDULE_API_URL:
                return HttpResponse(901, url, {}, b"")
            return HttpResponse(200, url, {}, _SAMPLE_INDEX_HTML.encode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, handler)
            with self.assertRaises(AuthRequiredError):
                schedule.get_schedule(client, mode="week", week=1)


if __name__ == "__main__":
    unittest.main()
