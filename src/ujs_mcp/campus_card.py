"""UJS campus card (Synjones ykt.ujs.edu.cn) read-only balance and bills module."""

import json
from typing import Any, Dict, List, Optional

from ujs_mcp import auth
from ujs_mcp.config import (
    YKT_CARDS_URL,
    YKT_TURNOVER_COUNT_URL,
    YKT_TURNOVER_URL,
)
from ujs_mcp.errors import AuthRequiredError, UpstreamError, ValidationError
from ujs_mcp.http_client import UjsHttpClient

ENDPOINT_READY = True
VALID_ACTIONS = ("summary", "balance", "transactions")
_TX_TYPE_MAP = {
    "all": None,
    "recharge": "1",
    "consume": "2",
}


def _fen_to_yuan(val: Any) -> float:
    try:
        return round(float(val) / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


def _ensure_ykt_token(client: UjsHttpClient) -> str:
    token = client.cookie_store.get_cookie_value("synjones_auth", "ykt.ujs.edu.cn")
    if token:
        return token
    refreshed = auth.activate_ykt_token(client)
    if not refreshed:
        raise AuthRequiredError(
            "未能获取校园卡（ykt.ujs.edu.cn）访问令牌。",
            hint="请先调用 ujs_auth_refresh（service=ykt 或 webvpn），或在终端运行 ujs-mcp --login --service webvpn。",
        )
    return refreshed


def _ykt_get_json(
    client: UjsHttpClient,
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    token = _ensure_ykt_token(client)
    query = dict(params or {})
    query.setdefault("synAccessSource", "pc")

    for attempt in range(2):
        headers = {
            "Synjones-Auth": f"bearer {token}",
            "Accept": "application/json",
        }
        resp = client.request("GET", url, params=query, headers=headers)
        body = resp.text()
        parsed: Optional[Dict[str, Any]] = None
        if body.strip():
            try:
                loaded = json.loads(body)
                if isinstance(loaded, dict):
                    parsed = loaded
            except json.JSONDecodeError:
                parsed = None

        is_unauthorized = resp.status == 401 or (parsed is not None and parsed.get("code") == 401)
        if is_unauthorized and attempt == 0:
            new_token = auth.activate_ykt_token(client)
            if new_token:
                token = new_token
                continue

        if is_unauthorized:
            raise AuthRequiredError(
                "校园卡令牌已失效且自动续期失败。",
                hint="请在本地终端运行 ujs-mcp --login --service webvpn 重新扫码登录。",
            )
        if resp.status >= 400:
            raise UpstreamError(f"校园卡接口请求失败（HTTP {resp.status}）。")
        if parsed is None:
            raise UpstreamError("校园卡接口返回的不是合法 JSON。")
        if parsed.get("success") is False:
            raise UpstreamError("校园卡接口返回业务错误，请在官方平台核对。")
        return parsed

    raise AuthRequiredError("校园卡鉴权失败。")


def parse_cards_payload(raw_json: Dict[str, Any]) -> Dict[str, Any]:
    """Extract redacted campus card balance and status without PII or bank account."""
    data = raw_json.get("data") if isinstance(raw_json.get("data"), dict) else {}
    cards = data.get("card") if isinstance(data.get("card"), list) else []
    if not cards or not isinstance(cards[0], dict):
        return {"has_card": False, "balance_yuan": 0.0}

    card = cards[0]
    raw_balance = card.get("elec_accamt")
    if raw_balance is None:
        accinfo = card.get("accinfo")
        if isinstance(accinfo, list) and accinfo and isinstance(accinfo[0], dict):
            raw_balance = accinfo[0].get("balance")

    lost = bool(card.get("lostflag"))
    frozen = bool(card.get("freezeflag"))
    if frozen:
        status_label = "已冻结"
    elif lost:
        status_label = "已挂失"
    elif card.get("acc_status") == 0:
        status_label = "正常"
    else:
        status_label = f"异常({card.get('acc_status')})"

    auto_flag = bool(card.get("autotrans_flag"))
    return {
        "has_card": True,
        "balance_yuan": _fen_to_yuan(raw_balance),
        "unsettle_amount_yuan": _fen_to_yuan(card.get("unsettle_amount", 0)),
        "status": status_label,
        "is_lost": lost,
        "is_frozen": frozen,
        "expire_date": str(card.get("expdate", "")).strip() or None,
        "auto_recharge_enabled": auto_flag,
        "auto_recharge_threshold_yuan": _fen_to_yuan(card.get("autotrans_limite", 0)) if auto_flag else None,
        "auto_recharge_amount_yuan": _fen_to_yuan(card.get("autotrans_amt", 0)) if auto_flag else None,
    }


def parse_turnover_payload(raw_json: Dict[str, Any]) -> Dict[str, Any]:
    """Extract redacted campus card transaction records without accounts/order IDs."""
    data = raw_json.get("data") if isinstance(raw_json.get("data"), dict) else {}
    records = data.get("records") if isinstance(data.get("records"), list) else []
    items: List[Dict[str, Any]] = []
    page_total_fen = 0.0

    for rec in records:
        if not isinstance(rec, dict):
            continue
        amt_fen = rec.get("tranamt", 0)
        try:
            page_total_fen += float(amt_fen)
        except (TypeError, ValueError):
            pass
        items.append(
            {
                "time": str(rec.get("effectdateStr") or rec.get("jndatetimeStr") or "").strip(),
                "amount_yuan": _fen_to_yuan(amt_fen),
                "merchant": str(rec.get("toMerchant") or "").strip(),
                "description": str(rec.get("resume") or "").strip(),
                "type": str(rec.get("payName") or rec.get("turnoverType") or "").strip(),
                "consume_type": str(rec.get("consumeTypeName") or "").strip(),
                "is_refund": bool(rec.get("isRefund")),
            }
        )

    total = data.get("total", len(items))
    return {
        "total": int(total) if isinstance(total, int) else len(items),
        "page": int(data.get("current", 1)) if isinstance(data.get("current"), int) else 1,
        "pages": int(data.get("pages", 1)) if isinstance(data.get("pages"), int) else 1,
        "returned": len(items),
        "page_amount_yuan": round(page_total_fen / 100.0, 2),
        "records": items,
    }


def parse_count_payload(raw_json: Dict[str, Any]) -> Dict[str, Any]:
    data = raw_json.get("data") if isinstance(raw_json.get("data"), dict) else {}
    return {
        "total_income_yuan": _fen_to_yuan(data.get("income", 0)),
        "total_expenses_yuan": _fen_to_yuan(data.get("expenses", 0)),
    }


def get_balance(client: UjsHttpClient) -> Dict[str, Any]:
    client.circuit_breaker.check()
    raw = _ykt_get_json(client, YKT_CARDS_URL)
    result = parse_cards_payload(raw)
    result["action"] = "balance"
    return result


def get_transactions(
    client: UjsHttpClient,
    *,
    limit: int = 15,
    page: int = 1,
    tx_type: str = "all",
) -> Dict[str, Any]:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 50:
        raise ValidationError("limit 参数须为 1~50 之间的整数。")
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise ValidationError("page 参数须为大于等于 1 的整数。")
    if tx_type not in _TX_TYPE_MAP:
        raise ValidationError(
            f"不支持的流水类型 tx_type：{tx_type}",
            hint=f"可选值：{', '.join(_TX_TYPE_MAP)}",
        )

    client.circuit_breaker.check()
    params: Dict[str, Any] = {"size": limit, "current": page}
    type_code = _TX_TYPE_MAP[tx_type]
    if type_code is not None:
        params["type"] = type_code
    raw = _ykt_get_json(client, YKT_TURNOVER_URL, params=params)
    result = parse_turnover_payload(raw)
    result["action"] = "transactions"
    result["tx_type"] = tx_type
    return result


def get_summary(client: UjsHttpClient, *, recent_limit: int = 5) -> Dict[str, Any]:
    if not isinstance(recent_limit, int) or isinstance(recent_limit, bool) or recent_limit < 1 or recent_limit > 20:
        raise ValidationError("limit 参数须为 1~20 之间的整数。")
    client.circuit_breaker.check()
    cards = parse_cards_payload(_ykt_get_json(client, YKT_CARDS_URL))
    stats = parse_count_payload(_ykt_get_json(client, YKT_TURNOVER_COUNT_URL))
    tx = parse_turnover_payload(_ykt_get_json(client, YKT_TURNOVER_URL, params={"size": recent_limit, "current": 1}))
    return {
        "action": "summary",
        "card": cards,
        "statistics": stats,
        "recent_transactions": tx["records"],
        "total_transactions": tx["total"],
    }


def query_campus_card(
    client: UjsHttpClient,
    *,
    action: str = "summary",
    limit: int = 15,
    page: int = 1,
    tx_type: str = "all",
) -> Dict[str, Any]:
    """Unified read-only entry for campus card balance, stats, and transactions."""
    if action not in VALID_ACTIONS:
        raise ValidationError(
            f"不支持的校园卡 action：{action}",
            hint=f"可选值：{', '.join(VALID_ACTIONS)}",
        )
    if action == "balance":
        return get_balance(client)
    if action == "transactions":
        return get_transactions(client, limit=limit, page=page, tx_type=tx_type)
    return get_summary(client, recent_limit=min(limit, 20))
