# 旧版社区状态与通知

以下记录迁移前的行为，供解释旧数据时查阅。当前宿主不再执行这些流程。

- 旧版通过 `read_community_token()` 兼容缺字段的账号。签到编排维护日期标记，扫码时核对实际状态和凭据完整性。
- `_CommunityProviderRun` 返回平台结果和凭据更新。即时回调及收尾重试使用同一并发保护，只有凭据仍对应当前账号与版本才覆盖。
- 日常便笺按账号组发现角色并读取快照，活动缓存为只读视图。角色快照不含凭据，便笺不更新 `LastSignDate`。
- 保留 `community_sign_flow`、`_community_sign_lock`、`skland_sign_lock` 与 `community_activity_flow` 的用途，系统时间检查仅提示。通知在锁外通过 `app/core/notify/` 投影既有结果，区分失败、空结果、结果无法确认及保存失败。
