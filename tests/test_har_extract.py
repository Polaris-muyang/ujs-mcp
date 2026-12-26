"""Tests for offline HAR sanitizer and API structure extractor."""

import json
import tempfile
import unittest
from pathlib import Path

from ujs_mcp.har_extract import extract_har_files
from ujs_mcp.webvpn import encode_webvpn_url


class HarExtractTest(unittest.TestCase):
    def test_extract_sanitizes_and_decodes_webvpn(self) -> None:
        secret_cookie = "CASTGC=TGT-TOP-SECRET-9999"
        secret_set_cookie_val = "JSESSIONID=SECRET-SESSION-8888; Path=/; HttpOnly"
        fake_xh = "2024010203"
        fake_xm = "测试姓名甲"
        fake_phone = "13912345678"
        fake_email = "student@example.edu.cn"

        detail_url = encode_webvpn_url(
            "https://ykt.ujs.edu.cn/sample.jsp?type=SampleDetail&id=100001"
        )
        list_url = encode_webvpn_url("https://ykt.ujs.edu.cn/index/list.htm")
        api_url = "https://jwxt.ujs.edu.cn/api/schedule?xnxqdm=2026-2027-1&zc=5"

        har_payload = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "GET",
                            "url": detail_url,
                            "headers": [{"name": "Cookie", "value": secret_cookie}],
                        },
                        "response": {
                            "status": 200,
                            "headers": [{"name": "Set-Cookie", "value": secret_set_cookie_val}],
                            "content": {
                                "mimeType": "text/html; charset=utf-8",
                                "text": (
                                    "<html><head><title>示例页面</title></head>"
                                    "<body><iframe src='viewer.html?file=/__local/sample_form.pdf'></iframe></body></html>"
                                ),
                            },
                        },
                    },
                    {
                        "request": {"method": "GET", "url": list_url, "headers": []},
                        "response": {
                            "status": 200,
                            "headers": [],
                            "content": {
                                "mimeType": "text/html",
                                "text": (
                                    "<html><body>"
                                    "<a href='sample.jsp?type=SampleDetail&id=1001'>示例一</a>"
                                    "<a href='sample.jsp?type=SampleDetail&id=1002'>示例二</a>"
                                    "</body></html>"
                                ),
                            },
                        },
                    },
                    {
                        "request": {
                            "method": "POST",
                            "url": api_url,
                            "headers": [{"name": "Cookie", "value": secret_cookie}],
                            "postData": {
                                "mimeType": "application/json",
                                "text": json.dumps({"xh": fake_xh, "xm": fake_xm, "zc": 5}),
                            },
                        },
                        "response": {
                            "status": 200,
                            "headers": [{"name": "Set-Cookie", "value": "MOD_AUTH_CAS=FAKEVAL123; Path=/"}],
                            "content": {
                                "mimeType": "application/json",
                                "text": json.dumps(
                                    {
                                        "code": 0,
                                        "name": "虚构姓名",
                                        "bankacc": "6222000000000000001",
                                        "orderId": "ORDER-SECRET-0001",
                                        "note": "card 6222000000000000002",
                                        "contact": f"{fake_phone} / {fake_email}",
                                        "student": {"xh": fake_xh, "xm": fake_xm},
                                        "courses": [
                                            {"kcmc": "高等数学", "xq": 1, "jc": "1-2"},
                                            {"kcmc": "大学物理", "xq": 2, "jc": "3-4"},
                                            {"kcmc": "程序设计", "xq": 3, "jc": "5-6"},
                                            {"kcmc": "英语读写", "xq": 4, "jc": "7-8"},
                                        ],
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        },
                    },
                    # Noise requests that must be filtered out
                    {
                        "request": {"method": "GET", "url": encode_webvpn_url("https://ykt.ujs.edu.cn/static/app.js")},
                        "response": {"status": 200, "headers": [], "content": {"mimeType": "application/javascript", "text": "console.log(1)"}},
                    },
                    {
                        "request": {"method": "GET", "url": encode_webvpn_url("https://ykt.ujs.edu.cn/clicktimes.jsp?id=1")},
                        "response": {"status": 200, "headers": [], "content": {"mimeType": "text/plain", "text": "123"}},
                    },
                    {
                        "request": {"method": "GET", "url": "https://cdn.other-site.com/data.json"},
                        "response": {"status": 200, "headers": [], "content": {"mimeType": "application/json", "text": "{}"}},
                    },
                ]
            }
        }

        with tempfile.TemporaryDirectory() as tmp:
            har_path = Path(tmp) / "capture.har"
            har_path.write_text(json.dumps(har_payload, ensure_ascii=False), encoding="utf-8")
            report = extract_har_files([har_path], max_items=2)

            # No absolute temp dir path leaked
            self.assertNotIn(tmp, report)

        # Secrets and PII stripped
        for secret in (secret_cookie, "TGT-TOP-SECRET-9999", "SECRET-SESSION-8888", "FAKEVAL123", fake_xh, fake_xm, fake_phone, fake_email, "虚构姓名", "6222000000000000001", "6222000000000000002", "ORDER-SECRET-0001"):
            self.assertNotIn(secret, report)

        # Useful structure preserved
        self.assertIn("ykt.ujs.edu.cn", report)
        self.assertIn("[via WebVPN]", report)
        self.assertIn("sample_form.pdf", report)
        self.assertIn("SampleDetail", report)
        self.assertIn("Set-Cookie names: `JSESSIONID`", report)
        self.assertIn("Set-Cookie names: `MOD_AUTH_CAS`", report)
        self.assertIn("高等数学", report)
        self.assertIn("大学物理", report)
        self.assertIn("... (2 more items omitted)", report)

        # Noise filtered
        self.assertNotIn("app.js", report)
        self.assertNotIn("clicktimes.jsp", report)
        self.assertNotIn("other-site.com", report)
        self.assertIn("过滤静态/噪音/外域：3，去重后保留：3", report)


if __name__ == "__main__":
    unittest.main()
