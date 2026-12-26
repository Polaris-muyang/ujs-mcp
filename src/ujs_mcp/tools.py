"""Read-only MCP tool definitions and dispatcher for ujs-mcp (6 tools)."""

from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from ujs_mcp import __version__, academics, auth, campus_card, schedule
from ujs_mcp.config import redact_path
from ujs_mcp.errors import UjsError, ValidationError
from ujs_mcp.http_client import UjsHttpClient

_READ_ONLY_LOCAL = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_READ_ONLY_REMOTE = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "ujs_status",
        "description": "离线诊断 ujs-mcp 本地凭据文件、会话 Cookie 摘要（不含明文值）、防锁号熔断器状态与各业务模块就绪度。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_LOCAL,
    },
    {
        "name": "ujs_auth_refresh",
        "description": "复用本地持久化的 CASTGC 刷新校园网目标服务（ehall/webvpn/jwxt/ykt/cas）会话；若 CASTGC 失效会提示运行 ujs-mcp --login。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service": {
                    "type": "string",
                    "enum": ["ehall", "webvpn", "jwxt", "ykt", "cas"],
                    "description": "要刷新的目标服务，省略时沿用上次网络选择。",
                }
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_REMOTE,
    },
    {
        "name": "ujs_schedule",
        "description": "查询江苏大学教学周历与每日/每周个人课表（对接新教务系统正方接口，含作息时间与开学日期定位）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["day", "week", "calendar"],
                    "default": "week",
                    "description": "查询模式：day（单日）、week（周课表）、calendar（教学周历）。",
                },
                "week": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 30,
                    "description": "可选，指定教学周次。",
                },
                "target_date": {
                    "type": "string",
                    "description": "可选，目标日期（YYYY-MM-DD），主要用于 mode=day 或定位当前周次。",
                },
                "year": {
                    "type": "string",
                    "description": "可选，学年起始年份（如 '2026'）。",
                },
                "semester": {
                    "type": "string",
                    "description": "可选，学期：'1'/'2'/'3'（或正方代码 '3'/'12'/'16'）。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_REMOTE,
    },
    {
        "name": "ujs_academics",
        "description": "查询江苏大学新教务系统学业信息：成绩与加权绩点（grades）、考试安排（exams）、培养方案学分修读进度与总 GPA（credits）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["grades", "exams", "credits"],
                    "default": "grades",
                    "description": "查询动作：grades（成绩）、exams（考试）、credits（培养方案学分进度）。",
                },
                "year": {
                    "type": "string",
                    "description": "可选，学年起始年份（如 '2026'），适用于 grades/exams。",
                },
                "semester": {
                    "type": "string",
                    "description": "可选，学期：'1'/'2'/'3'（或正方代码 '3'/'12'/'16'），适用于 grades/exams。",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                    "description": "可选，返回最大条数（grades 1~200，exams 1~100）。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_REMOTE,
    },
    {
        "name": "ujs_campus_card",
        "description": "查询江苏大学校园卡（ykt.ujs.edu.cn）余额、状态、累计收支与近期消费/充值流水（严格只读，绝不返回银行卡号或身份证）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["summary", "balance", "transactions"],
                    "default": "summary",
                    "description": "查询动作：summary（余额+收支+最近流水）、balance（仅余额与状态）、transactions（分页账单流水）。",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 15,
                    "description": "返回流水条数（summary 1~20，transactions 1~50）。",
                },
                "page": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1,
                    "description": "transactions 模式页码（从 1 开始）。",
                },
                "tx_type": {
                    "type": "string",
                    "enum": ["all", "consume", "recharge"],
                    "default": "all",
                    "description": "流水类型筛选：all（全部）、consume（消费）、recharge（充值）。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_REMOTE,
    },
    {
        "name": "ujs_today_brief",
        "description": "聚合「今日课表 + 明日早课提醒 + 近期考试（14天内）」的只读简报；任一子模块失效时优雅降级。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_date": {
                    "type": "string",
                    "description": "可选，基准日期（YYYY-MM-DD），默认今天。",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_REMOTE,
    },
]


def _parse_iso_date(raw: Optional[str]) -> date:
    if raw is None or not str(raw).strip():
        return date.today()
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError as exc:
        raise ValidationError("target_date 必须是合法的 YYYY-MM-DD 日期格式。") from exc


def build_status(client: UjsHttpClient) -> Dict[str, Any]:
    """Offline diagnostic report without any network request."""
    cfg = client.config
    return {
        "ok": True,
        "server": "ujs-mcp",
        "version": __version__,
        "mode": "read-only",
        "paths": {
            "home_dir": redact_path(cfg.home_dir),
            "session_file": redact_path(cfg.session_file),
            "circuit_breaker_file": redact_path(cfg.circuit_breaker_file),
        },
        "policy": {
            "min_domain_interval_sec": cfg.min_domain_interval,
            "webvpn_mode": cfg.webvpn_mode,
            "default_service": client.default_service,
            "slider_captcha_bypass": False,
        },
        "session": client.cookie_store.cookie_summary(),
        "circuit_breaker": client.circuit_breaker.status(),
        "modules": {
            "auth_qr": {"ready": True},
            "auth_refresh": {"ready": True},
            "schedule": {"ready": schedule.ENDPOINT_READY},
            "academics": {"ready": academics.ENDPOINT_READY},
            "campus_card": {"ready": campus_card.ENDPOINT_READY},
        },
    }


def _safe_section(fn) -> Dict[str, Any]:
    try:
        data = fn()
        return {"status": "ok", "data": data}
    except UjsError as exc:
        return {"status": "degraded", "reason": exc.code, "message": exc.message, "hint": exc.hint}


def build_today_brief(
    client: UjsHttpClient,
    *,
    target_date: Optional[str] = None,
) -> Dict[str, Any]:
    today = _parse_iso_date(target_date)
    tomorrow = today + timedelta(days=1)

    schedule_today = _safe_section(
        lambda: schedule.get_schedule(client, mode="day", target_date=today.isoformat())
    )

    def _tomorrow_early() -> Dict[str, Any]:
        tomorrow_day = schedule.get_schedule(client, mode="day", target_date=tomorrow.isoformat())
        early = tomorrow_day.get("early_classes", [])
        return {
            "date": tomorrow.isoformat(),
            "weekday_label": tomorrow_day.get("weekday_label"),
            "week": tomorrow_day.get("week"),
            "in_semester": tomorrow_day.get("in_semester"),
            "has_early_class": bool(early),
            "classes": early,
            "total_classes": tomorrow_day.get("course_count", 0),
        }

    tomorrow_early = _safe_section(_tomorrow_early)

    def _upcoming_exams() -> Dict[str, Any]:
        exams_data = academics.get_exams(client, limit=50)
        horizon = (today + timedelta(days=14)).isoformat()
        today_str = today.isoformat()
        upcoming = [
            e
            for e in exams_data.get("exams", [])
            if e.get("exam_date") and today_str <= e["exam_date"] <= horizon
        ]
        return {"window_days": 14, "count": len(upcoming), "exams": upcoming}

    upcoming_exams = _safe_section(_upcoming_exams)
    all_ok = (
        schedule_today["status"] == "ok"
        and tomorrow_early["status"] == "ok"
        and upcoming_exams["status"] == "ok"
    )
    return {
        "ok": True,
        "degraded": not all_ok,
        "date": today.isoformat(),
        "tomorrow": tomorrow.isoformat(),
        "schedule_today": schedule_today,
        "tomorrow_early_classes": tomorrow_early,
        "upcoming_exams": upcoming_exams,
    }


def dispatch_tool(
    name: str,
    arguments: Optional[Dict[str, Any]],
    client: UjsHttpClient,
) -> Tuple[Dict[str, Any], bool]:
    """Execute one named tool and return (json_payload, is_error)."""
    args = arguments if isinstance(arguments, dict) else {}
    try:
        if name == "ujs_status":
            return build_status(client), False
        if name == "ujs_auth_refresh":
            service = str(args.get("service", client.default_service))
            return auth.refresh_session(client, service=service), False
        if name == "ujs_schedule":
            mode = str(args.get("mode", "week"))
            week = args.get("week")
            target_date = args.get("target_date")
            year = args.get("year")
            semester = args.get("semester")
            return (
                schedule.get_schedule(
                    client,
                    mode=mode,
                    week=week,
                    target_date=target_date,
                    year=year,
                    semester=semester,
                ),
                False,
            )
        if name == "ujs_academics":
            action = str(args.get("action", "grades"))
            year = args.get("year")
            semester = args.get("semester")
            limit = args.get("limit", 50)
            return academics.query_academics(client, action=action, year=year, semester=semester, limit=limit), False
        if name == "ujs_campus_card":
            action = str(args.get("action", "summary"))
            limit = args.get("limit", 15)
            page = args.get("page", 1)
            tx_type = str(args.get("tx_type", "all"))
            return (
                campus_card.query_campus_card(client, action=action, limit=limit, page=page, tx_type=tx_type),
                False,
            )
        if name == "ujs_today_brief":
            target_date = args.get("target_date")
            return build_today_brief(client, target_date=target_date), False
        raise ValidationError("未知工具。")
    except UjsError as exc:
        return exc.to_dict(), True
    except Exception:
        return {"error": "INTERNAL_ERROR", "message": "工具执行失败，请检查本地配置和会话状态。"}, True
