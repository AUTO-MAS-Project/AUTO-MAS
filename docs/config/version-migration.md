# 配置版本迁移：冻结历史逻辑与线性接力规范

## 一、理念驱动

过去的 `app/core/config/upgrade.py` 膨胀到了 5,392 行单文件。每发一个新版本，迁移逻辑越来越容易只顾及最近两个发行版，更早的代码逐步退化成没人敢改、也无法验证的死代码。原因有三点：

1. **迁移代码依赖了当前业务模型和插件**：后续只要重命名类或调整插件结构，已经写完的历史迁移就被动损坏。
2. **直跳当前形状而非逐棒接力**：多个旧版本同时写死“今天的配置结构”，版本一多演变成平方级维护成本。
3. **缺少冻结的历史样本**：发版后没有留下当时的脱敏配置文件，事后无法自动验证跨多版本升级。

成熟生态（Home Assistant 的 `VERSION`/`MINOR_VERSION` 与 `async_migrator`、Grafana 的 `schemaVersion` + 后端 `schemaversion/` 快照测试、Android Room 的 `Migration(start, end)` + 冻结 JSON schema、Django 禁止历史迁移 import 当前模型、`electron-store` 的 `migrations` 映射表）给出的解法高度一致：

- **冻结旧世界**：把 `<= v2.5` 的历史过程式迁移一次性归档到 `app/core/config/migrations/legacy/`，只负责把旧版用户带进当前布局，不再往里塞新版本逻辑。
- **新世界只走线性接力**：每类配置自带与软件发版号无关的整型 `schema_version`（`1, 2, 3...`），每次破坏性改动只写一个相邻单步纯函数（`v(n) → v(n+1)`）。
- **程序直跳下载，数据本地接力**：用户升级永远只下载 1 个最新安装包；各步迁移函数随安装包本地分发，在内存中一次跑完并原子落盘，零额外联网。

## 二、技术实现

### 1. 目录结构

```text
app/core/config/
  upgrade.py                  # 薄兼容门面，保留全部历史导入符号
  migrations/
    __init__.py               # 零宿主依赖导出
    pipeline.py               # 纯标准库 VersionPipeline 与 DocumentPipeline
    registry.py               # DATA_REGISTRY 用户数据总清单
    legacy/                   # 已冻结（<= v2.5），禁止新增未来版本迁移
      __init__.py
      orchestrator.py         # upgrade_data，通过 VersionPipeline 推进检查点
      io_helpers.py
      legacy_json.py
      retirements.py
      settings.py
      plugins.py
      games.py
      m9a/
```

### 2. 核心原语

- **`VersionPipeline`**（`migrations/pipeline.py`）：面向 SQLite 检查点（`v1.11 → v2.0 → ... → v2.5`）。登记时拒绝重复出边与倒退边；规划时拒绝断链与高于支持目标的未来版本；每一步成功后才提交对应检查点，失败停留在上一成功版本以便重试续跑。
- **`DocumentPipeline`**（`migrations/pipeline.py`）：面向 JSON/YAML 单文档的线性纯函数链（`schema_version: v(n) → v(n+1)`）。入口深拷贝一次，中间步只在内存传递 `dict`，禁止修改入参；提供 `migrate_file()` 实现无变化零写入、有变化先可选备份再写临时文件并 `os.replace` 原子替换。
- **`DATA_REGISTRY`**（`migrations/registry.py`）：集中登记宿主单文件、多实例业务集合、插件私有目录、SQLite 数据库和遗留导入文件。新增持久化文件必须同步登记，由契约测试拦截漏项。

### 3. 新增一次破坏性配置变更的标准步骤

1. 在对应 `DocumentPipeline` 追加一个纯函数（用 `@pipeline.add_step` 自动衔接上一跳，**无需手动改 `target` 版本号**），严禁 import `app.models`、`app.plugin`、`app.config`。
2. 在 `tests/core/fixtures/migrations/` 提交一份变更前的脱敏样本（冻结只读）并更新目标期望快照。
3. 运行 `uv run --no-sync python -m pytest tests/core/test_migration_pipeline.py`。

> 配合后续的 schema 快照检查（对照 `Model.model_json_schema()` 指纹）：开发者一旦改了字段结构却忘记补 `add_step`，CI 会直接拦截提示。修 bug、改 UI、新增带默认值的可选字段均不追加迁移步骤。

## 三、细节声明（反模式和特例）

- **禁止往 `migrations/legacy/` 添加新版本迁移**：遇到未来新需求统一走 `DocumentPipeline` / `VersionPipeline`。
- **禁止在文件里写软件发版 tag（如 `v5.10.0-beta.5`）作为配置版本**：`schema_version` 必须是纯整数，不接受布尔值或字符串；缺失时默认按 `initial_version = 1` 解释。
- **禁止在迁移函数中解密再重加密凭据字段**：只做改键名或移动路径时必须原样透传密文字符串。
- **遇到高于当前目标的未来版本必须拒绝覆盖**：抛出 `UnsupportedFutureVersionError`，保留磁盘原件。
- **纯标准库边界**：`pipeline.py` 与 `registry.py` 不得依赖业务模型、插件或运行时单例；由 `tests/core/test_migration_pipeline.py` 的 AST 护栏自动校验，方便向任意旧发行分支独立回移。
- **性能参考**：本机实测 `DocumentPipeline` 连续跨 10 个版本、1,000 份约 2 KB 配置总耗时约 18.6 ms（单份约 0.04 ms）；日常启动版本一致时直接跳过。
- **删除字段需谨慎**：接力链无法凭空恢复上一棒已经丢弃的字段；删除重要字段前应先标记废弃或保留备份。
