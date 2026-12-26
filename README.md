# ujs-mcp

这是学生个人开发的非官方 MCP 服务，供江苏大学学生在本机扫码后查询本人的校园信息。使用 Python 3.9+ 标准库，通过 stdio 与客户端通信，采用 Apache-2.0 许可证。

**使用前请阅读 [安全与隐私说明](SECURITY.md)。** 成绩、课表和消费记录会返回给你配置的 MCP 客户端。使用云端模型时，客户端可能将这些信息发往云端。建议开启逐次调用确认。

## 工具清单（共 6 个，只查询校园业务数据）

| 工具名 | 说明 | 网络行为 |
| --- | --- | --- |
| `ujs_status` | 离线诊断凭据文件、会话 Cookie 摘要、防锁号熔断状态与模块就绪度 | 纯离线，不发请求 |
| `ujs_auth_refresh` | 复用本地持久化的 `CASTGC` 刷新目标服务（`ehall`/`webvpn`/`jwxt`/`ykt`/`cas`）会话 | 联网 |
| `ujs_schedule` | 教学周历 + 每日/每周个人课表（含作息时间、开学日期与早课标记） | 联网 |
| `ujs_academics` | 学业综合查询：成绩与加权绩点（`grades`）、考试安排（`exams`）、学分修读进度与 GPA（`credits`） | 联网 |
| `ujs_campus_card` | 校园卡（`ykt.ujs.edu.cn`）余额、状态、累计收支与消费/充值流水 | 联网 |
| `ujs_today_brief` | 聚合「今日课表 + 明日早课提醒 + 近期考试（14天内）」，支持优雅降级 | 联网 |

## 登录与请求限制

- 通过学校统一身份认证扫码登录，无需向模型提供学号、密码或 Cookie。
- 同一进程按域名限制主动请求频率，默认间隔 0.2 秒。连续刷新失败达到阈值后暂停重试。请勿并发批量采集。
- 会话默认保存在用户目录的 `.ujs-mcp` 下。Windows 新写入的会话使用当前用户的 DPAPI 加密，其他系统通过文件权限限制访问。

## 安装与使用

### 1. 本地开发安装

```bash
pip install -e .
```

也可以不安装，直接以 `PYTHONPATH=src` 运行 `python -m ujs_mcp`。

### 2. 终端扫码登录

在自己的终端运行 `ujs-mcp --login`，按提示选择网络，再用手机扫码。

```text
是否在校内？
  1 / Yes  校内直连（默认，部分请求使用明文 HTTP）
  2 / No   校外 WebVPN
请选择 [Y/n]
```

- 校内按回车、1 或 Y。教务系统和办事大厅的直连地址使用 HTTP，请只在可信校园网操作。
- 校外输入 2 或 N。客户端通过学校 WebVPN 访问校内服务，需要本人有相应权限。
- 登录成功后会保存选择。换网络时重新运行登录命令，并重启已连接的 MCP 服务。后台不会交互提问。
- 也可直接运行 `ujs-mcp --login --service ehall` 或 `ujs-mcp --login --service webvpn` 跳过提问。

可选参数：

- `--open-qr`：打开临时二维码图片（Windows 默认开启，结束后尝试删除）
- `--timeout 180`：轮询超时秒数（默认 `180`）
- `--service ehall`：登录后验证的目标服务（`ehall` / `webvpn` / `jwxt` / `ykt` / `cas`）

### 3. 常用 CLI 诊断命令

```bash
ujs-mcp --status         # 离线查看会话与熔断状态
ujs-mcp --refresh        # 复用 CASTGC 刷新会话
ujs-mcp --reset-breaker  # 手动重置防锁号熔断器
ujs-mcp --version        # 查看版本
```

### 4. 本地一键 HAR 脱敏提取（纯离线）

仅供本人在本机排查问题。工具会尝试过滤常见敏感字段，但仍会保留部分响应样例。原始文件和摘要都可能包含隐私，请勿提交或上传。

```bash
ujs-mcp --extract-har schedule.har --out summary.md
```

### 5. MCP 客户端配置示例

使用已安装的入口命令：

```json
{
  "mcpServers": {
    "ujs-mcp": {
      "command": "ujs-mcp"
    }
  }
}
```

或使用 `PYTHONPATH` 启动（无需安装包）：

```json
{
  "mcpServers": {
    "ujs-mcp": {
      "command": "python",
      "args": ["-m", "ujs_mcp"],
      "env": {
        "PYTHONPATH": "<path-to-ujs-mcp>/src"
      }
    }
  }
}
```

## 环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `UJS_MCP_HOME` | `~/.ujs-mcp` | 会话与熔断状态存储目录 |
| `UJS_MCP_MIN_INTERVAL` | `0.2` | 单域名最小请求间隔秒数（低于 `0.2` 会被钳制为 `0.2`） |
| `UJS_MCP_WEBVPN` | `auto` | `auto` 登录时询问，首次默认直连，直连网络失败且已有 VPN 票据时尝试代理。`always` 强制代理适用站点，`off` 禁用代理。后两者跳过提问 |

## 离线测试

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

所有单元测试均纯离线执行，不访问真实校园网。
