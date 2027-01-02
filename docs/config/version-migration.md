# 配置与数据版本迁移规范

> 适用范围：`app/migrations/`（`app/core/config/upgrade.py` 仅作历史导入兼容门面）。CI 门禁由 `scripts/check_migrations.py`（`.github/ci-checks.toml` 的 `MIGRATION-GUARD`）执行。

## 1. 要不要写迁移

| 改动类型 | 是否新增迁移 |
| :--- | :--- |
| 新增带默认值的可选字段、改 UI/文案/日志、内部变量重构、修非结构 bug | **否**（绝大多数发行版无需迁移，不放空占位文件，`REVISION` 保持不变） |
| 改旧键名、改字段类型、拆合字段、删关键字段、跨存储搬迁（如 YAML → SQLite） | **是**（`REVISION` 在上一文件基础上 `+ 1`） |

## 2. 目录与边界

```text
app/migrations/              # 程序代码（随 app/ 发布，只读）
  pipeline.py                # 线性校验与未来版本拒写
  registry.py                # DATA_REGISTRY：key → data_root 相对路径（config / data / history）
  context.py                 # 统一操作层：read_doc / write_doc / sqlite / move_path
  runner.py                  # 自动扫描 versions/、调 RevisionStore、逐棒原子提交
  legacy/                    # <= v2.5 冻结归档，禁止新增逻辑
  versions/                  # 新迁移，一步一个文件
    0001_baseline.py
    0002_xxx.py
```

- `app/migrations/` 是代码，用户的生产数据始终在 `<data_root>/{config,data,history}/`，二者通过 `registry.py` 映射。
- `app/core/config/upgrade.py` 仅作历史导入兼容门面。

## 3. 新增一次迁移的步骤

1. **打标签**：PR 需带 `data-migration` 标签，由维护者确认无法通过默认值兼容。
2. **新增文件**：在 `app/migrations/versions/` 末尾新建 `000N_<动作>.py`（`REVISION = N`，`DOWN_REVISION = N - 1`）。只允许定义 `upgrade(ctx)`，操作一律走 `ctx`：

```python
REVISION = 2
DOWN_REVISION = 1
FROM_RELEASE = "v5.10.0-beta.5"  # 仅供查阅：编写时基线发行版，不参与调度

def upgrade(ctx) -> None:
    doc = ctx.read_doc("setting")
    if doc is None:
        return
    timeout = doc.pop("timeout", 30)
    doc["retry"] = {"timeout_sec": timeout}
    ctx.write_doc("setting", doc)
```

   跨格式迁移（如 YAML → SQLite）在同一个 `upgrade(ctx)` 内同时调用 `ctx.read_doc(...)` 与 `with ctx.sqlite(key) as conn:`，共用同一个 `REVISION`。
3. **补冻结样本并跑测试**：提交变更前的脱敏样本 `tests/core/fixtures/migrations/versions/000{N-1}.frozen.json`，更新 `expected_latest.json`，运行：

```powershell
uv run --no-sync python -m pytest tests/core/test_migration_pipeline.py -q
```

## 4. 硬规则

- **合入 `dev` 即冻结**：因支持后端热更，已合入 `dev` 的 `versions/*.py` 与 `*.frozen.json` 永久只读，禁止修改或删除；新改动永远新开 `000{N+1}_*.py`。
- **绝对单链、只向前**：`0001, 0002, ...` 连续递增，文件名前缀数字须等于 `REVISION`，且满足 `REVISION == DOWN_REVISION + 1`；每个版本仅 1 个前驱与 1 个后继，禁止一对多/多对一分叉、合并与 `def downgrade`。并行 PR 撞号时，后合入者改名为下一编号即可。
- **发行号仅供查阅**：`FROM_RELEASE` 不参与调度，精确落入哪个 tag 以 `git tag --contains` 为准；不因发版号变动回头修改已合入的脚本。
- **执行原子**：每步先临时文件 `fsync` + `os.replace`（或 SQLite 事务提交），全部成功后才推进 `schema_revision = N`；失败停在 `N - 1`，改前整包备份走 `upgrade_backup.py`。
- **未来版本拒启**：磁盘 `schema_revision > latest` 时保留原件并报错中止，禁止降级覆盖。
- **沙箱与零耦合**：禁止 `versions/*.py` 导入 `app.models`、`app.plugin`、`app.config`、`os`、`shutil`；`ctx` 拒绝绝对路径、`..` 穿越与未登记路径。

## 5. 禁区

- 不把软件发版号（如 `v5.10.0-beta.5`）用作配置版本号。
- 不在迁移函数里解密再重加密凭据字段；搬路径或改键名时原样透传密文。
- 不把 `history/` 下的大附件目录整包读入内存（只改目录名或数据库索引）。
- 不接管 `config/plugins/` 下插件私有 YAML 的内部格式迁移。
- 不绑定 ORM 模型自动生成迁移。
