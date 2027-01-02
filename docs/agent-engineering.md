# Agent 协作与确定性约束

## 理念驱动

AI 协作质量的瓶颈很少是“提示词写得不够长”，而是**仓库环境是否具备确定性约束**（*When in doubt, reach for determinism*，*Code is memory*）。

在真实项目中，把每次翻车都追加进 `AGENTS.md`、Skill 或代码注释，短期似乎省事，长期会带来两个副作用：

- 过时的长规则和互相重复的说明会漂移，后续会话分不清哪份是真源，反而越改越偏。
- 代码里的辩护性注释会变成 Agent 偷懒的逃生舱，把“临时绕过”合理化并传播到后续对话。

所以本仓库的治理顺序反过来：**优先收紧环境（路径边界、类型、静态检查、测试），最后才写文字规则；修订文档和 Skill 时先删后加。**

## 技术实现

### 1. 把边界放进目录和文件名，再用检查锁死

把职责和限制编码进路径本身，Agent 不用打开文件、也不必读长规范就能理解边界，静态检查也可以按路径精准拦截：

- 前端五层架构（`shared/` → `core/` → `plugin-panel/` → `modules/` → `app/`）和跨模块 `public.ts` 入口直接体现在目录里，由 `vp run typecheck` 调用 `frontend/scripts/check-boundaries.mjs` 强制校验，详见 [frontend/ARCHITECTURE.md](../frontend/ARCHITECTURE.md)。
- 对 Python 等不便使用双后缀模块名的代码，优先用目录语义（如冻结归档目录）和有序前缀表达约束；对非 Python 样本或快照文件，可以使用带语义后缀（如 `.frozen.json`）配合路径级检查。

### 2. 遇到同类翻车，先补硬检查再改文字

| 遇到的反复问题 | 优先落在哪一层 | 仓库现有真源 / 工具 |
| :--- | :--- | :--- |
| 分层越界、循环依赖、错引私有模块 | 路径约定 + 边界检查 | `frontend/scripts/check-boundaries.mjs`、`scripts/check_plugin_framework_compliance.py` |
| 类型不匹配、平台契约漂移、未定义名 | 类型检查 / lint | `mypy`、`ruff`、`vp run typecheck` |
| CI 与本地口径不一致、规则写了没人跑 | 单一清单 + 本地预检 | `.github/ci-checks.toml` + `scripts/ci_checks.py check` |
| 关键业务回归、契约破坏、配置损坏 | 确定性行为测试 | `tests/`、[tests/AGENTS.md](../tests/AGENTS.md)、[frontend/TESTING.md](../frontend/TESTING.md) |
| Skill 超长、死链、引用不存在路径 | Skill 自检脚本 | `scripts/check_skills.py`（硬限 120 行） |
| 机器暂时表达不了的跨模块意图 | 极短 Skill / `AGENTS.md` | [.agents/skills/README.md](../.agents/skills/README.md) |

### 3. 单一事实源，修订规则先删后加

- 同一份契约只在一个权威文件定义，其余文档和 Skill 只放链接，不复制全文。
- 每次准备往 `AGENTS.md` 或 `SKILL.md` 新增一行时，先删掉已经过时、与代码重复、或已被检查脚本接管的旧句子。

### 4. 克制代码注释

- 注释只保留代码本身表达不了的信息：业务意图、兼容约束、外部依赖链接（例如上游 issue URL）。
- 不写复述代码步骤的流水账注释，也不用注释替“本应修好的临时绕过”背书。

### 5. 分阶段收紧约束

- 早期探索和功能原型阶段保持宽松，允许快速推倒重来，避免过早“浇筑混凝土”。
- 一旦接口、数据格式、迁移链路或生命周期稳定进入长期维护面，立刻补齐类型、边界检查和代表性契约测试；复杂状态机或核心协议在成本划算时可引入更严格的自动校验。

## 细节声明（反模式和特例）

- **不要把单次 PR 复盘直接追加进 `AGENTS.md`**：一次性教训会稀释长期规则的注意力。只有会反复发生且无法被工具接管的约束，才允许用一两句话沉淀。
- **不要以“加注释”代替“修根因”**：若因外部依赖或上游限制暂无法根治，注释应附上可追溯的外部链接或明确退出条件。
- **特例**：真实外部 bug 的绕过说明、跨平台差异、旧数据兼容边界和公共 API 文档仍应保留必要注释。
- **参考来源**：本文原则提炼自 Syntax 访谈 Poteto（Lauren Tan）关于确定性约束、代码即记忆与路径级边界的工程实践，结合 AUTO-MAS 现有工具链裁剪而成。
