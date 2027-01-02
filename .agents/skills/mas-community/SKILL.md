---
name: mas-community
description: "Use when diagnosing or changing legacy game sign-in account or switch migration from AUTO-MAS to SignFlow. Skip plugin-owned sign-in, daily activity, generic accounts, notifications, and shared UI."
---

# 游戏社区旧配置兼容

游戏社区已迁入 SignFlow 插件。宿主只保留首次迁移需要的旧配置，签到调度、扫码和便笺行为由插件维护。

- 从 [宿主工具配置](../../../app/models/config/tools.py) 的 `GameSignAccountGroup`、`LegacyGameSign` 和 `_preserve_legacy_game_sign` 追踪旧数据。保留用户原有开关，尤其是显式关闭的值。
- 核对旧账号缺字段、凭据加密和日期语义。用隔离配置与虚构凭据验证，日志和测试证据不得包含真实凭据。
- 需要解释历史数据时再查[旧版社区状态与通知](references/community-flow.md)。涉及宿主通用持久化机制的改动再读 [宿主配置与 API](../mas-host-config-api/SKILL.md)。
