# 配置与数据版本迁移规范

> 迁移内核基于官方 **Alembic**（`app/migrations/`），不绑定 ORM 模型，不自研调度器。`app/core/config/upgrade.py` 仅作历史导入兼容门面。

## 1. 要不要写迁移

| 改动类型 | 是否新增迁移 |
| :--- | :--- |
| 新增带默认值的可选字段、改 UI/文案/日志、内部变量重构、修非结构 bug | **否**（不放空占位文件，绝大多数发行版无需迁移） |
| 改旧键名、改字段类型、拆合字段、删关键字段、跨存储搬迁（如 YAML → SQLite） | **是** |

## 2. 目录与边界

```text
app/migrations/
  alembic.ini        # 官方标准配置（数据库 URL 由调用方注入）
  env.py             # target_metadata = None，连接 data/data.db（transaction_per_migration=True）
  script.py.mako     # 官方模板（downgrade() 默认 raise NotImplementedError）
  registry.py        # DATA_REGISTRY 与 DATA_DIRECTORIES（config / data / history）
  legacy/            # <= v2.5 冻结归档，禁止新增逻辑
  versions/          # 官方 Alembic 迁移脚本，一步一文件
    0001_baseline.py
```

- `app/migrations/` 随 `app/` 代码只读发布；用户生产数据在 `<data_root>/{config,data,history}/`，通过 `registry.py` 对应。
- 版本账本是 `data/data.db` 里 Alembic 原生的 `alembic_version` 表（与旧版 `version` 表互不干扰）。

## 3. 新增一次迁移

1. **打标签**：PR 需带 `data-migration` 标签，由维护者确认无法通过默认值兼容。
2. **新建脚本**（或用 `alembic -c app/migrations/alembic.ini revision --rev-id 0002 -m "动作说明"`）：

```python
revision: str = "0002"
down_revision: str | None = "0001"
branch_labels = None
depends_on = None
FROM_RELEASE = "v5.10.0-beta.5"  # 仅供查阅，不参与调度

def upgrade() -> None:
    # SQLite：直接用 op.execute(...) / op.create_table(...)
    # YAML / JSON / history：通过 context.config.attributes["data_root"] + 原子写工具操作
    ...

def downgrade() -> None:
    raise NotImplementedError("只向前不回退，请从升级前备份恢复")
```

3. **启动调用**（官方 API）：

```python
from alembic import command
from alembic.config import Config

cfg = Config("app/migrations/alembic.ini")
cfg.set_main_option("sqlalchemy.url", f"sqlite:///{data_root / 'data' / 'data.db'}")
cfg.attributes["data_root"] = data_root
command.upgrade(cfg, "head")
```

4. **补冻结样本并跑测试**：提交变更前脱敏样本 `tests/core/fixtures/migrations/versions/000{N-1}.frozen.json`，然后执行：

```powershell
uv run --no-sync python scripts/check_migrations.py --base origin/dev --head HEAD
uv run --no-sync python -m pytest tests/core/test_migration_pipeline.py -q
```

## 4. 硬规则（由 `MIGRATION-GUARD` 校验）

- **发版即冻结，热更不触碰迁移**：已进入发行 tag（含 beta）的 `versions/*.py`、`legacy/**` 与 `*.frozen.json` 禁止修改或删除；尚未打 tag 的在途迁移脚本允许在 `dev` 期间调整合并。后端热更不得触碰或执行迁移脚本（涉及 `app/migrations/versions/` 变动的更新应中止热更并引导走整包升级，与 SDK 变化处理一致）。
- **严格单链**：`alembic heads` 与 `bases` 必须各只有一个，禁止分叉/合并迁移；文件名前缀须等于 `revision`。并行 PR 撞号时，后合入者改名为下一编号。
- **只向前不回退**：`downgrade()` 仅允许 `raise NotImplementedError`；改前整包备份复用 `upgrade_backup.py`。遇到未知未来版本时，Alembic 原生报错拒启。
- **禁止耦合业务模型**：`versions/*.py` 不得导入 `app.models`、`app.plugin`、`app.config`。
- **发行号仅供查阅**：`FROM_RELEASE` 不参与调度，精确落入哪个 tag 以 `git tag --contains` 为准。

## 5. 禁区

- 不给 Alembic 再套自研调度器/包装框架。
- 不把软件发版号（如 `v5.10.0-beta.5`）用作 `revision`。
- 不在迁移函数里解密再重加密凭据字段；搬路径或改键名时原样透传密文。
- 不把 `history/` 下的大附件目录整包读入内存。
- 不接管 `config/plugins/` 下插件私有 YAML 的内部格式迁移。
