"""Command-line interface for ujs-mcp."""

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from ujs_mcp import __version__, auth
from ujs_mcp.config import UjsConfig
from ujs_mcp.errors import UjsError
from ujs_mcp.har_extract import extract_har_files
from ujs_mcp.http_client import UjsHttpClient
from ujs_mcp.mcp_server import McpStdioServer
from ujs_mcp.tools import build_status


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ujs-mcp",
        description="Jiangsu University (UJS) read-only MCP server (pure stdlib).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true", help="终端扫码登录获取并持久化 CASTGC。")
    mode.add_argument("--status", action="store_true", help="离线输出会话与防锁号熔断器状态。")
    mode.add_argument("--refresh", action="store_true", help="复用 CASTGC 刷新目标服务会话。")
    mode.add_argument("--reset-breaker", action="store_true", help="手动重置防锁号熔断器。")
    mode.add_argument(
        "--extract-har",
        nargs="+",
        metavar="HAR_FILE",
        help="本地离线清洗脱敏一个或多个 .har 文件并输出接口结构摘要。",
    )
    mode.add_argument("--version", action="store_true", help="显示版本号。")

    parser.add_argument(
        "--out",
        metavar="FILE",
        help="配合 --extract-har 使用：将脱敏 Markdown 摘要写入指定文件。",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=2,
        help="配合 --extract-har 使用：JSON 数组最多保留的样例条数（默认 2）。",
    )

    parser.add_argument(
        "--service",
        choices=("ehall", "webvpn", "jwxt", "ykt", "cas"),
        help="配合 --login / --refresh 使用的目标服务（登录时询问，刷新时沿用上次选择）。",
    )
    qr_group = parser.add_mutually_exclusive_group()
    qr_group.add_argument(
        "--open-qr",
        action="store_true",
        help="配合 --login 使用：强制弹出高清二维码图片窗口（Windows 下默认开启）。",
    )
    qr_group.add_argument(
        "--no-open-qr",
        action="store_true",
        help="配合 --login 使用：禁用自动弹出图片窗口，仅在终端输出二维码。",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="配合 --login 使用：轮询超时秒数（默认 180）。",
    )
    return parser


def _print_json(data: dict, *, stream=None) -> None:
    target = stream or sys.stdout
    target.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    target.flush()


def _choose_login_service() -> str:
    sys.stderr.write("是否在校内？\n  1 / Yes  校内直连（默认，部分请求使用明文 HTTP）\n  2 / No   校外 WebVPN\n")
    while True:
        sys.stderr.write("请选择 [Y/n] ")
        sys.stderr.flush()
        answer = sys.stdin.readline()
        if not answer:
            raise EOFError
        choice = answer.strip().lower()
        if choice in ("", "1", "y", "yes", "是"):
            return "ehall"
        if choice in ("2", "n", "no", "否"):
            return "webvpn"
        sys.stderr.write("请输入 1 或 2，也可以输入 Yes 或 No。\n")


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return _run(argv)
    except Exception:
        _print_json({"error": "INTERNAL_ERROR", "message": "操作失败，请检查本地文件权限、会话及配置。"}, stream=sys.stderr)
        return 1


def _run(argv: Optional[List[str]]) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.version:
        sys.stdout.write(f"ujs-mcp {__version__}\n")
        return 0

    if args.extract_har:
        har_paths = [Path(p) for p in args.extract_har]
        missing = [p.name for p in har_paths if not p.is_file()]
        if missing:
            sys.stderr.write(f"错误：找不到 HAR 文件：{', '.join(missing)}\n")
            return 1
        try:
            report = extract_har_files(har_paths, max_items=args.max_items)
        except (OSError, ValueError):
            sys.stderr.write("错误：无法读取或解析 HAR 文件。\n")
            return 1
        if args.out:
            out_path = Path(args.out)
            out_path.write_text(report, encoding="utf-8")
            sys.stdout.write(f"已写入脱敏摘要：{out_path.name}（请肉眼复核后再分享）。\n")
        else:
            sys.stdout.write(report)
        return 0

    config = UjsConfig()
    client = UjsHttpClient(config)

    if args.status:
        _print_json(build_status(client))
        return 0

    if args.reset_breaker:
        client.circuit_breaker.reset()
        _print_json({"ok": True, "circuit_breaker": client.circuit_breaker.status()})
        return 0

    if args.refresh:
        try:
            _print_json(auth.refresh_session(client, service=args.service or client.default_service))
            return 0
        except UjsError as exc:
            _print_json(exc.to_dict(), stream=sys.stderr)
            return 1

    if args.login:
        open_image = True if args.open_qr else (False if args.no_open_qr else None)
        try:
            service = args.service
            if service is None:
                if config.webvpn_mode == "auto":
                    service = _choose_login_service()
                else:
                    service = client.default_service
            result = auth.qr_login(
                client,
                service=service,
                timeout_sec=args.timeout,
                open_image=open_image,
                output_stream=sys.stderr,
            )
            _print_json(result)
            return 0
        except EOFError:
            sys.stderr.write("未选择网络，已取消。可通过 --service ehall 或 --service webvpn 指定。\n")
            return 1
        except KeyboardInterrupt:
            sys.stderr.write("\n已取消扫码登录。\n")
            return 130
        except UjsError as exc:
            _print_json(exc.to_dict(), stream=sys.stderr)
            return 1

    # Default mode: run MCP STDIO server (keep stdout strictly for JSON-RPC frames).
    server = McpStdioServer(client)
    return server.run()
