---
name: ujs-mcp
description: 查询江苏大学（UJS）今日简报、课表、教学周历、成绩与绩点、考试安排、学分进度、校园卡余额流水的只读 MCP 工具路由指南。
---

# ujs-mcp 使用指南（严格只读）

`ujs-mcp` 提供 6 个只读工具，仅查询用户授权的校园业务数据，登录和刷新会更新本地会话，不破解滑块验证码。

## 工具清单与调用策略

1. **`ujs_today_brief`**
   - 仅用于用户明确要求综合简报时。单项查询直接使用对应工具。
   - **特性**：聚合今日课表、明日早课提醒、14 天内考试。若某个子模块认证失效，会局部降级返回。

2. **`ujs_schedule`**
   - **用于**：指定日期、指定教学周、学年学期或完整周课表与校历查询。
   - **参数**：`mode`（`day` / `week` / `calendar`）、可选 `week`、可选 `target_date`（`YYYY-MM-DD`）、可选 `year`（如 `"2026"`）、可选 `semester`（`"1"`/`"2"`/`"3"` 或 `"3"`/`"12"`/`"16"`）。

3. **`ujs_academics`**
   - **用于**：查成绩/绩点（`action="grades"`）、查考试安排（`action="exams"`）、查培养方案学分修读进度与总 GPA（`action="credits"`）。
   - **参数**：`action`、可选 `year`、可选 `semester`、可选 `limit`。

4. **`ujs_campus_card`**
   - **用于**：查校园卡余额与状态（`action="balance"`）、近期消费/充值流水（`action="transactions"`，支持 `tx_type="all"|"consume"|"recharge"` 和分页）、或综合概览（`action="summary"`）。

5. **`ujs_status`**
   - **用于**：离线诊断本地会话文件、是否有 `CASTGC`/`webvpn`/`ykt` 令牌（纯布尔，不含明文）、防锁号熔断器状态与模块就绪状态。

6. **`ujs_auth_refresh`**
   - **用于**：当业务工具返回 `AUTH_REQUIRED` 时，先尝试复用本地 `CASTGC` 刷新目标服务会话（`ehall` / `webvpn` / `jwxt` / `ykt` / `cas`）。

## 认证与安全守则

- 只查询用户明确要求的数据。查询余额只用 `balance`。不要把成绩或流水发给其他服务。
- 用户在自己的终端运行 `ujs-mcp --login`，校内回车直连，校外选 2 使用 WebVPN。

- **严禁索要敏感凭据**：永远不要在对话中要求用户提供学号、密码、短信验证码、Cookie 字符串或 HAR 抓包原文件。
- **认证恢复流程**：
  1. 先调用 `ujs_status` 确认是否存在 `CASTGC` 以及是否处于熔断冷却期。
  2. 若处于 `CIRCUIT_BREAKER_OPEN`，直接告知剩余冷却时间，**不要循环重试**。
  3. 若存在 `CASTGC` 且未熔断，调用 `ujs_auth_refresh`（校外传 `service="webvpn"`）尝试续期。
  4. 若无 `CASTGC` 或刷新仍报 `AUTH_REQUIRED`，提示用户在本地终端运行 `ujs-mcp --login`（校外加 `--service webvpn`）进行扫码登录。
