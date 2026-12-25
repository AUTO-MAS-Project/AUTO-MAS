# 专项问题包

适配器将 `issue-report.json` 放在 wheel 的可导入包根，与 `__init__.py` 同级，通过包数据包含该文件。
宿主沿用发行包的 `auto-mas-id` 和已登记的配置类型确认归属。
适配器加载失败时，当前托管仍可从已安装包的静态声明找到导出入口。

```json
{
  "version": 1,
  "reports": [
    {
      "configType": "ExampleConfig",
      "displayName": "Example",
      "archivePrefix": "example",
      "installationPathField": "RootPath",
      "installationFiles": ["logs/current.log"],
      "diagnosticDirectories": ["example_adapter-launch"]
    }
  ]
}
```

- `configType` 使用 `ScriptTypeDecl.script_type` 的类名。每个包声明一个专项。常规入口会在托管卡片的「更多」出现，收该专项所有现存托管的不同安装。
- `installationFiles` 填安装目录内的文本日志相对路径。需要挑选滚动日志时用 `recentInstallationFiles`，声明目录、文件名前缀、排序与数量。每个安装独立选取；`.dmp` 崩溃转储按原字节收集，且只能保留一份。
- 截图目录用 `installationImageDirectories` 声明，可写路径字符串或 `{ directory, limit }`（每目录保留最近的 `limit` 张，1–20）。问题包需要按 24.5 MB 自动分卷时加 `splitVolumes: true`，宿主会把文字日志与配置优先放入第一卷并附 `manifest.json`。
- 把插件自己写出的诊断放在 `debug/<auto-mas-id>-<用途>` 下，并通过 `diagnosticDirectories` 声明。MAA 负责写入和声明 `maa-failure` 失败截图。
- MaaFW 项目可用 `frameworkArchive` 按项目归档，采用同一框架的特调可声明按专项归档。需要复用既有分卷时用 `segmentedArchive` 声明安装内的日志和截图布局。
- 宿主统一检查真实路径和当前托管归属，负责脱敏、容量、保存和 ZIP。用户已删除的托管退出收集范围。
- 先在隔离 Electron 中从卡片导出，检查实际 ZIP 条目、脱敏和多安装覆盖。再用禁用或故障的插件验证静态规则可用。
