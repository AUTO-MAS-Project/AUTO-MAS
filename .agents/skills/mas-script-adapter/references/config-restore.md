# 配置恢复

`AppConfig._using_restore_service()` 为插件通过 `Plugin.use_script_restore_pools` 绑定 `ScriptTypeDecl.restore_pools`，内置专项走注入的 resolver。通用恢复端点在 `app/api/scripts/`，插件界面用 `HostBlock("config_restore")`。池的普通回调显式接收 `RestoreContext`。实际字段见 `app/utils/common/config/restore.py`。

```python
RESTORE_POOLS = [
    ConfigRestorePool(
        key="mas",
        kind="user",
        editor_scope="user",
        mas_base="tri_state",
        files=_mas_files,
        backup_root=_mas_root,
        set_base=_set_base,
        restore=_restore_mas,
    ),
    ConfigRestorePool(
        key="native",
        kind="script",
        editor_scope="script",
        files=_native_files,
        backup_root=_native_root,
        restore=_restore_native,
    ),
]
```

- `editor_scope` 决定通用编辑器可见范围。托管级直接调用只有 `editor_scope="script"` 可省 `userId`，其他池需要属于当前托管的 `userId`。
- `tri_state` 需要 `set_base`，所有归档入口带 `base`。共享来源也按账号分桶，恢复目标再解析 owner，避免把另一账号侧车回填进来。
- 覆盖前强制归档当前态。路径、凭据和来源等敏感或决定目标的字段不从侧车盲目回填。预览脱敏，文件区使用基座提供的文件列表和读取接口。
- 关闭原生配置会话，同步等结束及回写，再归档。查看详细配置用 `viewOnly`，不将会话结果回写为持久配置。
- 宿主侧从 `tests/api/test_generic_declarative_editors.py` 核对通用编辑器。专项仓验证实际池的归档、预览、恢复回调及跨来源账号隔离。
