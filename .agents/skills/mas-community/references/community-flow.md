# 社区状态与通知

- 从 `app/core/community/` 追踪编排与日期标记，平台协议在 `app/tools/common/community/providers/`，读取凭据复用 `read_community_token()` 以兼容缺字段旧账号。
- `app/tools/common/community/sign.py` 的 `_CommunityProviderRun` 返回平台结果和凭据更新。即时回调及收尾重试使用同一并发保护，只有凭据仍对应当前账号与版本才覆盖。扫码在 `app/api/community/skland.py` 核对实际状态和凭据完整性。
- 日常便笺按账号组发现角色并读取快照，活动缓存为只读视图。角色快照不含凭据，便笺不更新 `LastSignDate`。
- 保留 `community_sign_flow`、`_community_sign_lock`、`skland_sign_lock` 与 `community_activity_flow` 的用途，系统时间检查仅提示。通知在锁外通过 `app/core/notify/` 投影既有结果，区分失败、空结果、结果无法确认及保存失败。
