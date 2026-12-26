"""Offline tests for Synjones campus card (ykt.ujs.edu.cn) module."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ujs_mcp import campus_card
from ujs_mcp.config import UjsConfig, YKT_CARDS_URL, YKT_TURNOVER_COUNT_URL, YKT_TURNOVER_URL
from ujs_mcp.errors import AuthRequiredError, ValidationError
from ujs_mcp.http_client import HttpResponse, UjsHttpClient


class _StubClient(UjsHttpClient):
    def __init__(self, tmp_dir: str, handler) -> None:
        super().__init__(UjsConfig(home_dir=Path(tmp_dir)))
        self._handler = handler

    def request(self, method: str, url: str, **kwargs):  # type: ignore[override]
        return self._handler(method, url, kwargs)


class CampusCardTest(unittest.TestCase):
    def test_summary_balance_stats_and_pii_strip(self) -> None:
        cards_json = {
            "code": 200,
            "success": True,
            "data": {
                "card": [
                    {
                        "name": "虚构持卡人",
                        "bankacc": "6222000000000000001",
                        "cert": "32000020000101001X",
                        "phone": "13800000000",
                        "sno": "2025999999",
                        "account": "999999",
                        "elec_accamt": 1255,
                        "unsettle_amount": 0,
                        "acc_status": 0,
                        "lostflag": 0,
                        "freezeflag": 0,
                        "expdate": "20311231",
                        "autotrans_flag": 1,
                        "autotrans_limite": 2000,
                        "autotrans_amt": 5000,
                    }
                ]
            },
        }
        count_json = {"code": 200, "success": True, "data": {"income": 50000.0, "expenses": 48745.0}}
        tx_json = {
            "code": 200,
            "success": True,
            "data": {
                "total": 1,
                "current": 1,
                "pages": 1,
                "records": [
                    {
                        "effectdateStr": "2026-12-20 12:15:00",
                        "tranamt": 1250,
                        "toMerchant": "示例食堂窗口",
                        "resume": "示例食堂窗口-扫码支付",
                        "payName": "扫码支付",
                        "consumeTypeName": "联机扫码支付",
                        "isRefund": None,
                        "userName": "虚构持卡人",
                        "orderId": "ORDER-SECRET-9999",
                        "sno": "2025999999",
                    }
                ],
            },
        }

        def handler(m, u, kw):
            self.assertEqual(kw["headers"]["Synjones-Auth"], "bearer TEST-TOKEN")
            if u == YKT_CARDS_URL:
                return HttpResponse(200, u, {}, json.dumps(cards_json).encode("utf-8"))
            if u == YKT_TURNOVER_COUNT_URL:
                return HttpResponse(200, u, {}, json.dumps(count_json).encode("utf-8"))
            if u == YKT_TURNOVER_URL:
                return HttpResponse(200, u, {}, json.dumps(tx_json).encode("utf-8"))
            raise AssertionError(f"unexpected url: {u}")

        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, handler)
            client.cookie_store.set_internal_token("synjones_auth", "TEST-TOKEN", "ykt.ujs.edu.cn")
            res = campus_card.get_summary(client, recent_limit=5)

        self.assertEqual(res["card"]["balance_yuan"], 12.55)
        self.assertEqual(res["card"]["status"], "正常")
        self.assertTrue(res["card"]["auto_recharge_enabled"])
        self.assertEqual(res["statistics"]["total_income_yuan"], 500.0)
        self.assertEqual(res["statistics"]["total_expenses_yuan"], 487.45)
        self.assertEqual(res["recent_transactions"][0]["amount_yuan"], 12.5)
        self.assertEqual(res["recent_transactions"][0]["merchant"], "示例食堂窗口")

        serialized = json.dumps(res, ensure_ascii=False)
        for pii in ("虚构持卡人", "6222000000000000001", "32000020000101001X", "13800000000", "2025999999", "ORDER-SECRET-9999", "TEST-TOKEN"):
            self.assertNotIn(pii, serialized)

    def test_401_refreshes_token_and_retries(self) -> None:
        calls = {"n": 0}

        def handler(m, u, kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return HttpResponse(401, u, {}, b'{"code":401,"message":"expired"}')
            self.assertEqual(kw["headers"]["Synjones-Auth"], "bearer NEW-TOKEN")
            return HttpResponse(
                200,
                u,
                {},
                json.dumps({"code": 200, "success": True, "data": {"card": [{"elec_accamt": 500, "acc_status": 0}]}}).encode("utf-8"),
            )

        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, handler)
            client.cookie_store.set_internal_token("synjones_auth", "OLD-TOKEN", "ykt.ujs.edu.cn")
            with patch("ujs_mcp.auth.activate_ykt_token", return_value="NEW-TOKEN") as mock_act:
                res = campus_card.get_balance(client)
        mock_act.assert_called_once()
        self.assertEqual(res["balance_yuan"], 5.0)

    def test_missing_token_and_activation_failure_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, lambda m, u, kw: HttpResponse(401, u, {}, b""))
            with patch("ujs_mcp.auth.activate_ykt_token", return_value=None):
                with self.assertRaises(AuthRequiredError):
                    campus_card.get_balance(client)

    def test_tx_type_mapping(self) -> None:
        seen_params = []

        def handler(m, u, kw):
            seen_params.append(dict(kw.get("params") or {}))
            return HttpResponse(
                200,
                u,
                {},
                json.dumps({"code": 200, "success": True, "data": {"records": [], "total": 0}}).encode("utf-8"),
            )

        with tempfile.TemporaryDirectory() as tmp:
            client = _StubClient(tmp, handler)
            client.cookie_store.set_internal_token("synjones_auth", "T", "ykt.ujs.edu.cn")
            campus_card.get_transactions(client, tx_type="consume", limit=5)
            campus_card.get_transactions(client, tx_type="recharge", limit=5)
        self.assertEqual(seen_params[0]["type"], "2")
        self.assertEqual(seen_params[1]["type"], "1")

    def test_invalid_tx_type_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValidationError):
                campus_card.get_transactions(_StubClient(tmp, lambda m, u, kw: None), tx_type="invalid")


if __name__ == "__main__":
    unittest.main()
