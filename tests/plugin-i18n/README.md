# 词表审计叠加层

本目录只用于词表审计，不进运行时；`I18nManager` 不得读取。

目录约定为 `manifest.json` 与 `<plugin_id>/{zh-CN,en-US,ja-JP}.json`；如有繁中、德语、瑞典语，另外放入 `zh-TW.json`、`de-DE.json`、`sv-SE.json`（可选）。文件名与插件仓来源保持一致，审计脚本同时认兼容名。`manifest.json` 是来源锚定，不是锁表替代：每条至少含 `id`（= 目录名 = 前缀 `plugins.<id>`）、`repository`、`commit`、`source`。CI 不拉插件仓，真正生效的是提交进主仓的 JSON。

这里只放锁定 wheel 尚未提供、且当前宿主检出仍在引用的 `plugins.*` 键，增量拷贝，禁止整包。引用口径包括 `scriptMetadata` 等非 `t()` 字面量，不能只看审计是否报「源码缺 key」；不得把这些键加回宿主 `res/i18n`。

锁表只在正式发版后更新；发版并更新锁表后必须删掉已被新 wheel 覆盖的键，该插件若已无剩余增量则删除其目录和 manifest 条目。规则见 [本地联调、验证与发布 2.1](../../docs/plugin/testing-and-release.md) 与[架构文第 6 节](../../docs/plugin/frontend-architecture.md)。
