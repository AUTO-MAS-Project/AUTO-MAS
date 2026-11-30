---
name: mas-community
description: "Use when changing game community sign-in, daily activity, account groups, credential refresh, QR login, or community notifications. Don't use for script adapters, generic notification channels, or shared UI mechanisms."
---

# 游戏社区

- `app/core/community/` 拥有账号组、签到编排、锁与便笺缓存。`app/tools/common/community/providers/` 承接平台协议，`app/api/community/` 保持薄入口和既有路径。森空岛扫码在 `app/api/community/skland.py`。
- 由 `_COMMUNITY_SIGN_PROVIDERS` 派生平台注册和凭据字段，复用 `is_community_sign_completed()`。配置在 `app/models/config/tools.py`，前端平台清单在 `frontend/src/views/gamesign/communityGames.ts`。
- 保留签到编排锁、单次签到锁、森空岛平台锁和便笺锁各自的所有权。签到竞争快速失败并映射 409，便笺串行等候，通知在锁外投递。
- 凭据加密落盘，一次性登录密码用 `SecretStr`。刷新走 `_CommunityProviderRun.credential_updates` 和 `on_credential_update`，由编排层重读存量后回写，避免覆盖并发轮换。便笺只读。
- 对外错误保留安全状态，过滤凭据、上游正文和堆栈。通知投影已有业务结果，`results_saved=False` 保持未保存语义。
- 新平台扩展 provider，现有社区工具及 provider 的 core 导入是兼容债。新增能力由编排层通过参数或回调传入。
- 依 [验证规范](../mas-verify-and-ci/SKILL.md#选择验证) 选择受影响入口。通知可复用 `tests/core/test_notify.py`，认证和签到通过隔离配置与上游边界替身验证，真实账号仅留脱敏证据。

更多约束见 [社区状态与通知](references/community-flow.md)。
