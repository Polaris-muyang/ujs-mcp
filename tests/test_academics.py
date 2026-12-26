"""Offline tests for jwxt.ujs.edu.cn academics (grades, exams, credits)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ujs_mcp import academics
from ujs_mcp.config import (
    JWXT_CREDITS_INDEX_URL,
    JWXT_EXAMS_API_URL,
    JWXT_GRADES_API_URL,
    UjsConfig,
)
from ujs_mcp.errors import ValidationError
from ujs_mcp.http_client import HttpResponse, UjsHttpClient


class _StubClient(UjsHttpClient):
    def __init__(self, tmp_dir: str, handler) -> None:
        super().__init__(UjsConfig(home_dir=Path(tmp_dir)))
        self._handler = handler

    def request(self, method: str, url: str, **kwargs):  # type: ignore[override]
        return self._handler(method, url, kwargs)


class AcademicsTest(unittest.TestCase):
    def test_grades_weighted_gpa_and_pii_strip(self) -> None:
        sample = {
            "totalCount": 2,
            "items": [
                {
                    "kcmc": "示例课程A",
                    "kch": "DEMO101",
                    "xnmmc": "2026-2027",
                    "xqmmc": "1",
                    "cj": "90",
                    "bfzcj": "90",
                    "jd": "4.0",
                    "xf": "2.0",
                    "xfjd": "8.0",
                    "kcxzmc": "必修课",
                    "kclbmc": "专业基础",
                    "ksxz": "正常考试",
                    "jsxm": "教师甲",
                    "xh": "2025999999",
                    "xm": "虚构学生",
                    "bj": "虚构班级01",
                    "zymc": "虚构专业",
                },
                {
                    "kcmc": "示例课程B",
                    "kch": "DEMO102",
                    "xnmmc": "2026-2027",
                    "xqmmc": "1",
                    "cj": "80",
                    "bfzcj": "80",
                    "jd": "3.0",
                    "xf": "4.0",
                    "xfjd": "12.0",
                    "kcxzmc": "选修课",
                    "kclbmc": "通识选修",
                    "ksxz": "正常考试",
                    "jsxm": "教师乙",
                },
            ],
        }

        def handler(m, u, kw):
            if u == JWXT_GRADES_API_URL:
                return HttpResponse(200, u, {}, json.dumps(sample).encode("utf-8"))
            return HttpResponse(200, u, {}, b"<html><body>grades</body></html>")

        with tempfile.TemporaryDirectory() as tmp:
            res = academics.get_grades(_StubClient(tmp, handler))
        self.assertEqual(res["total_count"], 2)
        self.assertEqual(res["total_credits"], 6.0)
        self.assertAlmostEqual(res["weighted_gpa"], round((8.0 + 12.0) / 6.0, 3), places=3)
        serialized = json.dumps(res, ensure_ascii=False)
        for pii in ("2025999999", "虚构学生", "虚构班级01", "虚构专业"):
            self.assertNotIn(pii, serialized)

    def test_exams_sorted_and_pii_stripped(self) -> None:
        sample = {
            "totalCount": 2,
            "items": [
                {
                    "ksmc": "期末考试",
                    "kcmc": "课程后",
                    "kch": "EX02",
                    "kssj": "2026-12-30(14:00-16:00)",
                    "cdmc": "教学楼B202",
                    "cdxqmc": "本部",
                    "xnmc": "2026-2027",
                    "xqmmc": "1",
                    "xf": "2.0",
                    "cxbj": "否",
                    "kkxy": "示例学院",
                    "xh": "2025999999",
                    "xm": "虚构学生",
                    "jsxx": "1001/教师甲",
                },
                {
                    "ksmc": "期末考试",
                    "kcmc": "课程先",
                    "kch": "EX01",
                    "kssj": "2026-12-28(09:00-11:00)",
                    "cdmc": "教学楼A101",
                    "cdxqmc": "本部",
                    "xnmc": "2026-2027",
                    "xqmmc": "1",
                    "xf": "3.0",
                    "cxbj": "否",
                    "kkxy": "示例学院",
                },
            ],
        }

        def handler(m, u, kw):
            if u == JWXT_EXAMS_API_URL:
                return HttpResponse(200, u, {}, json.dumps(sample).encode("utf-8"))
            return HttpResponse(200, u, {}, b"<html><body>exams</body></html>")

        with tempfile.TemporaryDirectory() as tmp:
            res = academics.get_exams(_StubClient(tmp, handler))
        self.assertEqual([e["course_name"] for e in res["exams"]], ["课程先", "课程后"])
        self.assertEqual(res["exams"][0]["exam_date"], "2026-12-28")
        serialized = json.dumps(res, ensure_ascii=False)
        for pii in ("2025999999", "虚构学生", "1001/教师甲"):
            self.assertNotIn(pii, serialized)

    def test_credits_html_parsing(self) -> None:
        html = """
        <html><body>
          <font>当前所有课程 <a class="clj" name="showGpa"> 平均学分绩点<!-- x --></a>（GPA）：
            <font style="color: red;">3.42&nbsp;</font>
          </font>
          <script>
            var s = "<p class='title1' id='p1' yxxf='45.0' yqzdxf='160' sftg='0'>" +
                    "主修&nbsp;" + $.i18n.get('yqxf')/* 要求学分 */ + ":160.0</p>";
          </script>
        </body></html>
        """

        def handler(m, u, kw):
            self.assertEqual(u, JWXT_CREDITS_INDEX_URL)
            return HttpResponse(200, u, {}, html.encode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            res = academics.get_credits(_StubClient(tmp, handler))
        self.assertEqual(res["overall_gpa"], 3.42)
        self.assertEqual(res["module_count"], 1)
        mod = res["modules"][0]
        self.assertEqual(mod["module"], "主修")
        self.assertEqual(mod["required_credits"], 160.0)
        self.assertEqual(mod["earned_credits"], 45.0)
        self.assertEqual(mod["remaining_credits"], 115.0)
        self.assertFalse(mod["passed"])

    def test_901_auto_reactivates_and_retries(self) -> None:
        hits = {"api": 0}

        def handler(m, u, kw):
            if u == JWXT_GRADES_API_URL:
                hits["api"] += 1
                if hits["api"] == 1:
                    return HttpResponse(901, u, {}, b"")
                return HttpResponse(200, u, {}, json.dumps({"totalCount": 0, "items": []}).encode("utf-8"))
            return HttpResponse(200, u, {}, b"<html>ok</html>")

        with tempfile.TemporaryDirectory() as tmp:
            with patch("ujs_mcp.auth.activate_cas_service", return_value=True) as mock_act:
                res = academics.get_grades(_StubClient(tmp, handler))
        mock_act.assert_called_once()
        self.assertEqual(res["returned"], 0)

    def test_invalid_action_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValidationError):
                academics.query_academics(_StubClient(tmp, lambda m, u, kw: None), action="bogus")


if __name__ == "__main__":
    unittest.main()
