# 插件界面与原生前端挂载契约（`panelApi: 2`）

AUTO-MAS 插件前端采用**宿主原生 Vue 3 模块挂载**（无 `iframe`、无 `MessageChannel` 沙箱）。托管、首次设置、账号、计划、独立子页与插件设置统一由宿主外壳（[ConfigEditor.vue](../../frontend/src/modules/scripts/configEditor/ConfigEditor.vue)）承载，主仓库不存放任何专项静态前端页面。

> 相关规范见 [frontend-architecture.md](frontend-architecture.md)（宿主与插件归属见仓库根 [AGENTS.md](../../AGENTS.md#宿主与插件边界)）。
> 核心原则：宿主产生页面，专项写出页面。配置只走 `panel`，保存只走 `useSaveQueue`。专项页面可以有自有部分，但不能自建外壳、写队列或自己请求配置。

---

## 1. 架构分层：宿主外壳 + `@auto-mas/host` + 插件页面

一个插件的任意编辑页（托管 / 账号 / 计划 / 独立子页）按复杂度选一种即可：

1. **纯声明式（零前端代码）**
   - 插件不提供对应页面脚本时，宿主自动用 `DeclarativeForm` 渲染整个配置 Schema。
   - 当插件页面加载失败或渲染抛出异常时，宿主同样自动整页降级为 `DeclarativeForm`，保障配置始终可编辑。
2. **声明式布局组装（`components` + `layout`，推荐用于混合宿主块与专项块的页面）**
   - 插件在 `ui/manifest.json` 中省略 `entry`，把自有块/控件按 `<plugin_name>:<name>` 登记到 `components`，再在 `layout` 数组里和宿主预设块（如 `declarative-group`、`game-binding`、`notify`、`webhooks`、`config-restore`）一起按顺序编排。
   - 宿主为每次挂载创建隔离的子注册表并逐节点渲染，不区分组件来自宿主还是插件；声明式布局只放静态结构（`use` / `key` / `group` / `field` / `showWhen` / `span` / `props`），不放表达式或事件逻辑。
3. **原生 Vue 整页组合（用于高度定制的完整页面或独立子页）**
   - 插件 Python 配置模型**不再声明 `ui_blocks`**，只描述纯数据结构与业务校验。
   - 插件在 `ui/manifest.json` 登记 `panelApi: 2` 页面（输出 `.js` + `.css`，不含 `.html`）。
   - 宿主负责外框壳（路由、顶栏返回 / 文档、大图标标题、配置锁、保存队列、离页守卫、账号底部 `WebhookManager` 与页面末尾配置恢复分组）；插件导出标准 Vue 3 整页组件，像写普通页面一样自由组合宿主 `@auto-mas/blocks`、`@auto-mas/ui` 与自有业务组件。
   - 配置恢复按 `ScriptTypeDecl.restore_pools` 的 `editor_scope` 放到对应配置页末尾，直接展示独立的恢复管理分组，不占顶栏按钮位置。`editor_scope="user"` 显示在账号页，`"script"` 显示在托管页；未声明对应池时隐藏。共享配置来源可由账号池恢复，不能仅凭池的 `kind="script"` 判为托管级入口。
     展示范围沿用现有恢复池声明，不按当前配置来源额外过滤；已声明的池暂无备份时显示空状态，恢复与跨来源切换仍遵循原有契约。
   - 页面文档由后端 i18n 的页面级 `doc` 声明，例如 `plugins.<插件名>.user.config.doc`；分组文档使用 `<分组>.doc`，例如 `plugins.<插件名>.user.config.info.doc`。整页入口显示在大图标标题行右侧，动态分组及 `BasicInfoBlock` 的入口显示在分组标题右侧；未声明或为空时隐藏，`info` 与其他分组规则相同。共用词条可以放在 `plugins.<插件名>.config.doc` 或 `plugins.<插件名>.config.<分组>.doc`，解析顺序沿用配置 i18n。
   - 已插件化专项的类型名称、图标和新建卡片资料读取插件注册表；未提供图标时使用通用应用图标。账号、密码标签统一跟随主题色。首页卫星是宿主内置的游戏展示：按已启用专项的 `activity_game` 声明决定显隐，同游戏的多个专项共用一颗卫星，资源与彩蛋由宿主提供，不读取插件图标。
   - 配置页头左侧为 logo、上下排列的配置名与专项标签，文档图标紧随其右侧，不再显示面包屑；右侧保留返回按钮。触发器声明 `ui(action_ref="@header")` 后在返回按钮左侧显示，遵循字段顺序、显隐、禁用和运行状态，不在正文重复渲染。使用 `@config_source` 可将触发器放到账号的“配置文件来源”分组标题右侧。其他 `action_ref` 仍表示配置项关联的触发器路径。
   - MAA 和 SRC 专项自行声明的 `action.open_config_folder` 使用该页头声明，读取 `info.config_path` 并通过宿主平台能力打开目录，路径为空时隐藏，远程网页不提供此桌面操作。MAA 可创建缺失的目录。SRC 在目录不存在时提示先保存脚本配置，避免产生不完整的配置。旧 `/api/scripts/user/config-dir` 仅兼容旧前端，待移除，新编辑器不再调用。

宿主通过 `host` 键提供 `usePanel`。带 `frontend/` 构建链的插件统一这样取 `panel`，不要再包一层，也不要自己实现一份 `usePanel`：

```ts
import { usePanel } from '@auto-mas/host'
const panel = usePanel(props.panel)
```

```vue
<!-- 示例：插件账号页组合宿主标准块与自有业务组件 -->
<template>
  <a-form :model="formData" layout="vertical" class="config-form">
    <BasicInfoBlock :panel="panel" :extra-fields="['id', 'password', 'server']" />
    <ConfigSourceBlock
      :panel="panel"
      :show-import="false"
      :base-binding="{ group: 'info', field: 'mode' }"
      :quick-config-binding="{ group: 'info', field: 'if_quick_config' }"
    />
    <SectionCard variant="plain" :title="t('core.edit.taskConfiguration')">
      <!-- 专项自有部分允许，但不要自建外壳、写队列或自己 fetch 配置 -->
      <TaskPipelineSection v-if="formData.info.if_quick_config" v-model:form-data="formData" />
    </SectionCard>
    <ScriptHooksBlock :panel="panel" />
    <NotifyBlock :panel="panel" />
  </a-form>
</template>
```

### 默认账号表单与列表摘要

托管、账号与计划配置的分组和字段统一使用小写 snake_case；宿主组件只按小写路径识别预设。
宿主、MAA 与 SRC 的历史字段按旧分组和字段名逐项声明 `legacy(...)`，集合通过 `legacy(group="", name="旧集合名")` 整体改名。显式新值优先，保存只写当前字段。旧版重复声明的 Webhook 集合冲突由宿主在数据版本升级时单独处理。

未使用自定义页面或自定义分组的账号编辑器按字段定义渲染 `info` 预设：
`name`、`remained_day` 为首行，`id`、`password` 为凭据行；删除字段后同排剩余控件均分宽度，空行隐藏。
没有专门预设的附加字段按声明式顺序插在凭据行之后、`notes` 之前；`notes` 使用整行多行文本框。字段移出 `info` 后使用所属分组的普通动态布局。
`info.tags` 只供托管列表展示，默认账号编辑表单不渲染。普通布尔编辑项沿用原表单布局：标题在上，启用／禁用状态按钮在下一行左对齐，保留布尔值保存与只读约束；触发器按钮仍走独立动作入口。
`if_script_before_task` / `script_before_task` 和 `if_script_after_task` / `script_after_task` 保留前后置脚本组合控件，并遵循各字段显隐与只读定义。

`info.mode` 与 `info.if_quick_config` 在基本信息之后单独组成“配置文件来源”分组，复用来源、覆写卡片和配置生效说明。
来源选项来自字段当前定义；覆写为普通布尔开关时提供两态，收窄为 Literal 或提供选项来源时严格采用实际选项。
不支持的选项隐藏，剩余卡片自动铺满；字段不存在时隐藏对应区域，两字段均不存在时整块隐藏。
只读字段保留卡片并禁止修改。`ConfigSourceBlock` 同样按绑定字段过滤选项，其 `options` 只能进一步收窄或定制已有选项。
自定义整页与自定义分组仍由插件自行组织。
新规范账号页可用 `DeclarativeGroup :groups="['info']"` 渲染同一份 info 预设，并在其后组合专项自有组件。
如需将前后置脚本保留在关卡等专项区域之后，可向 info 分组传入排除脚本字段的只读分组投影，并在原位置使用 `ScriptHooksBlock`；配置值与保存仍复用同一个 `panel`。
整页面板从 panel.values.value.info.supported_modes 读取当前专项支持的任务模式。

托管列表的配置按钮以账号类型的 `info.mode` 可选项中是否包含 `shared` 为准，不按专项名称判断，空账号列表也适用。
注册表的 `providedScript.userConfigHints` 从账号配置类型派生字段定义，不另增插件能力声明。
账号摘要读取 `info.server`、`info.mode`、`info.if_quick_config`，不存在则隐藏；显示为灰色文字，如“B服 · 共享配置 · 覆写”，仅启用覆写时追加覆写段。
账号和密码继续使用可展开、可复制的标签。
`info.tags` 的 `TagItem.color="default"` 表示跟随主题的默认标签底色，与固定的白色、灰色色值不同；备注和无期限等中性标签应保留 `default`。

宿主声明式编辑器在输入时更新草稿。点击保存、按 Ctrl+S、切换编辑页、执行依赖当前配置的动作或结束会话时，宿主通过保存队列一次提交相对上次成功基线的全部变更。没有变更就跳过写入。首次创建向导的「完成」会先保存再继续创建。

同一配置内进入子页、返回主编辑页或在子页之间切换时，宿主先执行面板守卫并保存。守卫拒绝或保存失败时停留在原页，保留草稿和错误提示。用户可以修改后重试，也可以在保存栏放弃修改。切页前已保存的修改不会随新页面的草稿一起撤销。离开整个配置编辑器或正常关窗时，若仍有未保存的修改，宿主会询问是否放弃。

自定义页面按页启用 Checkpoint。已确认的输入写入宿主草稿，未确认的预览留在面板内。下面的两个函数分别由输入事件和业务按钮调用。

```ts
const panel = usePanel(props.panel, { checkpoint: true })

async function changeName(name: string) {
  const result = await panel.saveConfig([{ group: 'info', field: 'name', value: name }], panel.editPhase)
  if (!result.ok) panel.notify('error', result.message)
}

async function importFromGame() {
  if (panel.checkpoint && !(await panel.checkpoint())) return
  await panel.request('POST', '/import')
}
```

启用后，`panel.editPhase` 为 `'draft'`，传给宿主表单区块时也使用该阶段。显式传入 `'commit'` 或省略阶段时，宿主先把本次变更写入草稿，再立即执行一次整页 Checkpoint。宿主等待已开始的异步编辑完成，将本页所有改动作为一笔提交并回读。任一字段校验失败，整笔不生效，页面保留草稿和错误。未启用 Checkpoint 的面板仍只提交指定字段。旧宿主没有 `editPhase`，沿用即时提交。

业务按钮调用 `panel.checkpoint()` 必须在写队列之外，等成功后再发起依赖新配置的请求。宿主提供的 `runAction` 和原生配置入口已包含该检查。若后一步必须读取前一步已保存的结果，保留两次提交。例如 MAA 先确认角色换绑已保存，再用 `commit` 开启干员托管。守卫内只写草稿，避免等待自身。

`ConfigEntry.ui_auto_save` 和编辑上下文 `autoSave` 已弃用、待移除，均不再控制保存行为。前者仅兼容旧专项声明；后者为旧前端固定返回 `true`。

Checkpoint 编辑页的 `draft` 同步更新宿主草稿，不等待持久化队列。提交时宿主暂停用户交互，收齐异步编辑后冻结差量，保留表单和插件挂载。超过 200 ms 才显示保存提示。校验失败可继续编辑，写入成功但回读失败时只重试读取。后台刷新不会锁住表单。已过期的旧编辑以后台结果为准；读取期间产生的同字段新输入保留，核对前暂停提交。首次进入且尚无配置快照时才使用页面加载态。

动态表单的数字控件从字段的 `unit` 词条读取单位，从 `valueLabels.<数值>` 读取特定数值的替代文案。插件可以按字段声明下列词条。

```json
{
  "plugins.demo.user.config.info.remained_day.unit": "天",
  "plugins.demo.user.config.info.remained_day.valueLabels.-1": "无限"
}
```

未聚焦时，`-1` 显示为「无限」，`0` 显示为「0 天」。聚焦后可以直接编辑原始数字。替代文案不附加单位，也不改变字段的值、范围、步长或精度。旧词条 `zeroLabel` 即将移除，暂时作为 `valueLabels.0` 的兼容回退。

宿主仅为配置基类已声明的通用字段提供语义兜底。专项扩展字段的名称、提示、选项译文、单位和特殊数值说明由插件后端 i18n 提供；控件类型、约束、显隐、可编辑性及路径类型由配置字段的 UI 声明提供。前端不因 `proxy_times_limit`、`server`、`password`、`notes` 等同名字段推断业务语义；已约定的账号布局槽位与前后置脚本分组只决定位置，不补造字段、控件类型或限制。

声明式编辑页和已启用 Checkpoint 的面板把游戏与设备作为一组草稿。切换游戏时清空旧设备，从继承托管改为独立目标时可在同一次保存中选择设备。放弃修改会同时恢复两项。未迁移面板和控制页仍即时保存绑定。

游戏绑定公共区块沿用配置 i18n：`game.label` 为分组标题，`game.game_id.label` 为目标名称，`game.device_id.label` 和 `game.device_id.placeholder` 为设备名称与未选择文案；缺失时使用宿主通用词条。目标范围由配置字段的 `ref(entry_types=...)` 声明，前端不按专项类型特判。 托管与账号共用同一分组样式；账号的未选择、`@parent` 继承和独立目标均在目标选择框内表达，不添加独立开关。动态页面在 `game` 分组的位置渲染绑定区块，整页插件通过 `GameBindingBlock` 自行编排，宿主不在页首或页尾追加。

路径字段始终渲染路径控件；纯浏览器开发预览保留选择按钮但禁用原生选择，并允许手动输入。`path_must_exist` 继续约束后端校验，不附加表单提示文案。

动态 UI 的单行控件统一为 40px 高，包括输入框、路径组合、数字步进器、选择器、日期时间、分段选择及布尔／动作按钮，表格单元格沿用相同高度。多行文本、列表及多选内容保留按内容增长。布尔按钮显示「启用／禁用」文字，使用常规字重；启用态使用主题色，禁用态使用中性灰色填充。

普通动态配置组采用每行 24 格的自动排布：布尔／动作按钮占 6 格，选择器、数字和分段选择占 8 格，输入框、路径、日期时间等占 12 格，多行文本与可排序多选占满 24 格。按字段声明顺序放置，空间不足就换行，不回填前行空位；控件铺满分配宽度。窄竖屏（窗口宽度不超过 768px，且宽高比不大于 1）每项占满一行。账号预置首行、帐密行及备注布局保留，新增字段在帐密之后、备注之前采用同一套 24 格规则；页面外壳与表格结构不参与此排布。

动态分组标题为 20px／700、行高 28px；配置项标题为 16px／600、行高 24px，控件内文字使用常规字重。标题与控件间距 8px、配置项行距 24px、分组间距 32px；游戏绑定和前后置脚本等公共区块沿用同一套标题样式，文案继续由 i18n 提供。

### 脚本配置与查看

专项在 `ScriptTypeDecl.supported_modes` 声明任务模式。托管和账号的只读虚拟字段 `info.supported_modes` 随配置一起返回，不落盘，也不显示为表单项。`ScriptConfig` 对应编辑，`ScriptView` 对应只读查看。两项分别判断，未声明的操作不显示。

| 入口 | 启动目标 |
| --- | --- |
| 托管列表、托管编辑页 | 仅当账号 `info.mode` 的可选项包含 `shared` 时提供入口，传托管 UUID 和 `default` |
| 账号选择共享 | 传托管 UUID 和 `default` |
| 账号选择独立或原生 | 传托管 UUID 和该账号 UUID，由专项读取已保存的来源 |

托管卡片的“前往配置”与右侧操作同排，“查看配置”收进下拉菜单。托管编辑页在返回左侧提供同样的共享配置操作。账号页在返回左侧显示“设置本账号脚本配置”，下拉菜单提供“查看本账号脚本配置”。仅支持一种模式时直接显示对应按钮。动态表单和 `ConfigSourceBlock` 的正文不重复显示这两个入口。自定义页面可以调用 `panel.startNativeSession('config')` 或 `panel.startNativeSession('view')`。省略参数时请求编辑。两种操作均直接创建调度任务，按返回的任务 UUID 管理会话。查看只允许关闭，不能保存。

导入配置、打开配置文件夹等操作由专项声明普通触发器，通过 `action_ref` 安排位置并提供可见性和翻译。例如打开配置文件夹使用 `ui(action_ref="@config_source")`，随分组一起显隐。

---

## 2. 前端目录分组与单向依赖规范

### 2.1 主仓库前端（`frontend/src/`）

| 目录 | 职责 | 依赖方向 |
| --- | --- | --- |
| `src/plugin-panel/` | 原生插件挂载底座：`hostRuntime.ts`（DOM 脚本/样式加载器）、`installHostRuntime.ts`（注入 `__AUTO_MAS_HOST__`）、`usePluginUiRuntime.ts`（`PluginPanelContext`）、`PluginUiMount.vue` | 仅依赖 `host/`、`shared/` 与 `api/`，不依赖 `modules/` 或 `app/` |
| `src/shared/ui/` | 宿主与插件共享视觉与表单原语（`@auto-mas/ui`） | 纯展示/受控控件，禁止反向 import `modules/` 或 `app/` |
| `src/plugin-panel/blocks/` | 宿主标准业务块（`@auto-mas/blocks`），每个组件只接收 `:panel="panel"` | 仅依赖 `shared/ui/`、`plugin-panel/declarative/` 与 `host/`，内部实现放在 `internal/`，不进入公共导出表 |
| `src/app/layout/` | 标题栏、总布局、关闭与更新弹层等窗口壳 | 仅供宿主使用 |
| `src/plugin-panel/declarative/` | 通用声明式表单与表格引擎 | 纯通用，禁止任何专项名称或业务特判 |
| `src/modules/scripts/configEditor/` | 通用配置编辑器外壳与状态编排（托管 / 账号 / 计划 / 独立子页） | 组合 `host/`、`shared/ui/`、`plugin-panel/declarative/` |
| `src/modules/plugin-center/` | 插件中心管理页（`installed/`、`market/`、`updates/`、`settings/`、`components/`） | 独立业务视图 |

> **单向依赖红线**：分层遵循 `shared < core < plugin-panel < modules < app`（详情见 `frontend/ARCHITECTURE.md`）。`yarn typecheck` 会执行 `frontend/scripts/check-boundaries.mjs` 检查单向层依赖、跨模块公开入口/无循环依赖，以及 `@auto-mas/{ui,blocks,controls}` 与 `PluginPanelContext` 和 `docs/plugin/panel-sdk.d.ts` 的 1:1 一致性。顶层目录与 `internal/` 边界由文档与 Code Review 约定。主仓库前端禁止硬编码专项插件逻辑。

### 2.2 插件仓库前端标准模板（参考示例：`AUTO-MAS-MAA-Adapter`）

```text
<AUTO-MAS-*-Adapter>/
├── frontend/
│   ├── package.json / tsconfig.json / build.mjs   # Vite/Rolldown IIFE 构建，external 映射 __AUTO_MAS_HOST__
│   └── src/
│       ├── env.d.ts               # 直接整份复制主仓库 docs/plugin/panel-sdk.d.ts（禁止散写重复接口）
│       ├── entries/               # 与 manifest.json pages 一一对应的极简入口（每个 3~5 行）
│       │   ├── script.ts
│       │   ├── user.ts
│       │   ├── cultivation.ts     # 按需声明的 extra 独立全屏子页入口
│       │   └── plan.ts
│       ├── pages/                 # 顶层页面组件（ScriptPage / UserPage / CultivationPage / PlanPage）
│       ├── shared/                # 跨页基础设施（保持精简：i18n.ts / openExternal.ts / types.ts）。不要保留或再实现 bridge.ts / 本地 usePanel
│       ├── features/              # 按业务域内聚拆分（每域自含组件 + composable + 私有 API，避免 30+ 文件平铺）
│       │   ├── stage/
│       │   ├── pipeline/
│       │   ├── depot/
│       │   └── cultivation/
│       └── styles/
│           └── panel.css          # 复用宿主 --ant-* 变量，不要自带主题变量系统
└── src/<package>/
    ├── config/                    # 纯 Python Pydantic 配置模型（不再写 ui_blocks）
    ├── api/                       # 插件私有 FastAPI 路由
    ├── i18n/{zh-CN,en-US,ja-JP}.json  # 基础词表；可选 zh-TW.json / de-DE.json / sv-SE.json。后端同时接受兼容名 zh_CN.json / en.json / ja.json
    └── ui/                        # manifest.json + 编译产物 *.js / *.css（不要残留 .html）
```

> 极简插件（仅少量控件）可不使用 `frontend/` 构建链，直接在 `src/<package>/ui/` 编写 `.js` + `.css`（参考 `examples/demo15/src/demo15/ui/`）：显式赋值 `globalThis.__AUTO_MAS_PLUGIN_MODULE__ = defineComponent(...)`，通过 `globalThis.__AUTO_MAS_HOST__` 解构 `vue`、`ui`、`blocks`、`antd`，并用 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 隔离样式。零构建插件可直接调用宿主注入的 `props.panel.saveConfig`，无需强制经 `@auto-mas/host` 包装。

---

## 3. `ui/manifest.json`、独立子页（`extraPages`）与多客户端扩展

```json
{
  "manifestVersion": 1,
  "pages": {
    "script":      { "web": { "entry": "script.js",      "panelApi": 2, "styles": ["script.css"] } },
    "user":        { "web": { "entry": "user.js",        "panelApi": 2, "styles": ["user.css"] } },
    "cultivation": { "web": { "entry": "cultivation.js", "panelApi": 2, "styles": ["cultivation.css"] } },
    "plan":        { "web": { "entry": "plan.js",        "panelApi": 2, "styles": ["plan.css"] } }
  },
  "bindings": [
    { "surface": "script", "scriptType": "MAA",           "page": "script" },
    { "surface": "user",   "scriptType": "MAA",           "page": "user" },
    { "surface": "extra",  "scriptType": "MAA",           "page": "cultivation" },
    { "surface": "plan",   "planType":   "MaaPlanConfig", "page": "plan" }
  ]
}
```

- **入口校验**：`web` 端 `panelApi` 必须为 `2`，且须声明 `entry`（以 `.js` 结尾）或非空 `layout`（`LayoutNode[]`）；可选 `components` 中每项名须以 `<plugin_name>:` 为前缀（冒号后非空）且匹配 `^[a-z0-9][a-z0-9:._-]{0,95}$`、`kind` 为 `"control"` 或 `"block"`、`entry` 为包内存在的 `.js` 文件；`styles` 中每一项必须为包内存在的 `.css` 文件。
- **模块导出约定**：每个页面 `.js` 以 IIFE 执行并将根 Vue 组件挂到 `globalThis.__AUTO_MAS_PLUGIN_MODULE__`（支持组件对象或 `{ default: Component }`），组件接收 `props.panel: PluginPanelContext`。
- **DOM 与样式边界**：宿主 [PluginUiMount.vue](../../frontend/src/plugin-panel/runtime/PluginUiMount.vue) 将组件挂载在 `<div class="mas-plugin-root" :data-plugin-id="mount.pluginName" :data-plugin-page="mount.pageId">` 内，同时将 `styles` 通过 `<link>` 插入主文档。插件与 MAS 共用同一份 DOM，**所有样式必须严格限制在插件作用域内**。
- **独立全屏子页**：在 `bindings` 中声明 `surface: "extra"`，宿主经 `ConfigEditorContext.extraPages` 下发并通过通用路由按需加载挂载（不阻塞主编辑页首屏）：
  - 托管子页：`/scripts/:scriptId/edit/plugin/:scriptType/page/:pageId`
  - 账号子页：`/scripts/:scriptId/users/:userId/edit/plugin/:scriptType/page/:pageId`
- **工具页插件**：仅 `ToolPlugin` 可绑定工具页。纯自定义面板可直接使用 `ToolDecl(tool_class=ToolEntry)`。在清单中声明 `{"surface": "tools", "page": "overview"}`，可通过 `panel.requestLocal("POST", "/frame", body)` 请求本机工具端点，并支持 `showDesktopSession` / `onDesktopSessionChange`。
- **多客户端演进（如 Qt Quick / QML）**：`pages.<pageId>` 按客户端键分发（`app/plugin/frontend.py` 已校验 `"qt-quick": ".qml"`）。未提供对应客户端入口的插件在对应客户端自动整页降级为声明式表单，支持双端长期共存、逐个插件平滑迁移。

---

## 4. 宿主共享运行时（`globalThis.__AUTO_MAS_HOST__`）与 `panel` API

### 4.1 宿主注入的共享依赖

**当前代码**注入的键（`installHostRuntime.ts`）是：

```ts
globalThis.__AUTO_MAS_HOST__ = {
  vue,          // Vue 3 运行时
  vueI18n,      // vue-i18n（直接读取宿主实时词表）
  antd,         // Ant Design Vue 4
  icons,        // @ant-design/icons-vue
  ui,           // @auto-mas/ui（SectionCard / PipelineRow / AppModal / SwitchTile / FieldLabelWithHint / PathPickerField / ScriptHardTimeoutField / ScriptRunLimitField / ProgramUpdateSettings / UpdatePackageMode / MirrorCdkStatusHint / ...）
  blocks,       // @auto-mas/blocks（BasicInfoBlock / ConfigRestoreBlock / ConfigSourceBlock / DeclarativeGroup / ExecutionSessionBlock / GameBindingBlock / NotifyBlock / ScriptHooksBlock / WebhooksBlock）
  controls,     // 现有运行时键，仅承载 createCustomControl 等可选接口；不是与 ui/blocks 并列的第三层
  host,         // @auto-mas/host，至少导出 usePanel
  vuedraggable, // 兼容 .default 互操作
  dayjs,        // 兼容 .default 互操作
}
```

标准构建映射为 `'@auto-mas/host': '__AUTO_MAS_HOST__.host'`。不要把 `@auto-mas/host` 仅仅理解成 ui+blocks 的总称。

- 类型真源见 [panel-sdk.d.ts](panel-sdk.d.ts)。插件仓库可原样复制到 `frontend/src/env.d.ts`，使用 `@auto-mas/host`、`@auto-mas/ui`、`@auto-mas/blocks` 和 `vue-i18n` 的类型声明。SDK 已正式从 `@auto-mas/host` 导出 `usePanel`。禁止各仓自己再实现一份 `usePanel`。
- 主题与样式：直接使用宿主 AntD CSS 变量（`--ant-color-*`、`--ant-border-radius-*`），自动跟随浅色 / 深色主题与自定义外观，禁止另起一套主题系统或使用已废弃的 `--mas-*` 变量。
- 样式隔离：Vue SFC 页面与组件优先使用 `<style scoped>`；共享 `panel.css` 或无构建 `.css` 必须包裹在 `@scope (.mas-plugin-root[data-plugin-id='<id>']) { ... }` 或插件唯一根类名内。

### 4.2 `PluginPanelContext`（`props.panel`）公开能力

| 属性 / 方法 | 说明 |
| --- | --- |
| `values` / `groups` / `fieldErrors` / `configRevision` | 当前配置文档的响应式数据、字段提示、校验错误与修订号 |
| `locked` / `busy` / `locale` / `target` / `mount` | 锁定态、忙碌态、当前语言、目标 ID 与挂载元信息 |
| `scriptName` / `scriptType` / `hasBackupTargets` / `nativeSessionActive` / `nativeSessionLoading` | 宿主壳上下文与原生会话状态 |
| `t(key, params?)` / `translate(keys)` | 读取插件包内 `i18n/` 多语词条 |
| `saveConfig(changes, phase = 'commit')` | `draft` 暂存草稿。启用 Checkpoint 后，`commit` 立即保存整页差量，其他面板仍只提交指定字段 |
| `registerBeforeLeave?.(guard, { checkpoint: true })` | 等待会影响草稿的异步编辑完成，例如自动选关。手动保存和业务动作前也会执行。回调只更新草稿，不能再次发起 Checkpoint |
| `registerBeforeLeave?.(guard)` | 在切换账号、离开配置编辑页或正常关闭应用前执行，返回 `false` 拦截，返回 `true` 放行 |
| `runAction(group, field)` | 触发后端配置动作 |
| `request(method, path, body?)` | 调用当前插件 `/api/plugin/<id><path>` 私有接口 |
| `requestLocal(method, path, body?)` | 仅工具页提供：调用本机工具端点（后端 `@plugin_route(..., local_tool=True)`），宿主校验签名证明；远程网页不可用 |
| `pickPath(options)` / `confirm(options)` / `notify(severity, message)` | 调用宿主原生路径选择器、统一确认弹窗、全局提示消息 |
| `openPage(pageId, query?)` / `back()` | 宿主检查并保存当前草稿后，打开托管或账号的独立全屏子页或返回主编辑页 |
| `openExternal(url)` | 用系统默认应用打开 `http://`、`https://` 或 `mailto:` 链接 |
| `openScriptSettings()` / `startNativeSession(operation)` / `openRestoreModal()` | 跳托管设置、启动原生配置会话、定位页末恢复分组（插件子页沿用恢复弹窗） |
| `onConfigReloaded(fn)` | 订阅宿主回读最新配置事件 |

其中 `groups` / `mount` / `translate` 的声明见 [panel-sdk.d.ts](panel-sdk.d.ts)。`groups` 的字段提示可从 `@auto-mas/host` 导入 `DeclarativeHint`。`PluginPanelChange.value` 为 `unknown`，`saveConfig` 返回判别联合（成功为 `{ ok: true; readbackRevision?: number }`，失败为 `{ ok: false; code: string; message: string; fieldErrors?: Record<string, string> }`），`PluginPanelMount` 的 `artifacts` 与顶层均已包含可选 `entry`、`components`、`layout`。当前 `scriptName` / `scriptType` / `hasBackupTargets` / `nativeSessionActive` / `nativeSessionLoading` 在 SDK 中仍暂保留可选以兼容既有插件（运行时为必填 `ComputedRef`）。

`registerBeforeLeave` 返回手动注销函数，面板卸载、重载或降级时宿主也会自动清理；守卫回调会收到本次执行专属的 `{ signal, confirm }`，守卫内确认请使用 `context.confirm` 并配合 `context.signal`（不要在迟到的守卫回调里调用面板级 `panel.confirm`）。单次离页或关窗中所有插件守卫共用 10 秒。守卫抛错或超时时，宿主中止本次离开，关闭守卫弹窗并保留草稿。旧宿主和未接入离页守卫的容器中该方法为 `undefined`，插件应使用可选链或 `typeof panel.registerBeforeLeave === 'function'` 检测，且 `saveConfig` 沿用原有契约。

`panel.values` 是原地变更，浅层 `watch` 不触发，必须兼听 `panel.configRevision`。正式提交必须进入唯一队列 `useSaveQueue`，禁止 `if (working) return` 这种会吞保存的锁。

带 `frontend/` 构建链的插件页统一使用宿主提供的 `usePanel`：

```ts
import { usePanel } from '@auto-mas/host'
const panel = usePanel(props.panel)
```

签名为 `export function usePanel(panel: PluginPanelContext, options?: { checkpoint?: boolean }): PluginPanelContext`。同一写入口仍是 `saveConfig`，正式提交在内部进 `useSaveQueue`。宿主注入的 `panel.saveConfig` 本身不能成为绕过队列的第二条路。禁止再包一层，禁止自己实现一份 `usePanel`。零构建插件可直接调用宿主注入的 `props.panel.saveConfig`。

---

## 5. 构建模板、工程红线与避坑清单

### 5.1 标准 `build.mjs` External 映射

```js
const globals = {
  vue: '__AUTO_MAS_HOST__.vue',
  'vue-i18n': '__AUTO_MAS_HOST__.vueI18n',
  'ant-design-vue': '__AUTO_MAS_HOST__.antd',
  '@ant-design/icons-vue': '__AUTO_MAS_HOST__.icons',
  '@auto-mas/ui': '__AUTO_MAS_HOST__.ui',
  '@auto-mas/blocks': '__AUTO_MAS_HOST__.blocks',
  '@auto-mas/host': '__AUTO_MAS_HOST__.host',
  vuedraggable: '__AUTO_MAS_HOST__.vuedraggable',
  dayjs: '__AUTO_MAS_HOST__.dayjs',
}
```

宿主运行时通过 `__AUTO_MAS_HOST__.host` 注入 `@auto-mas/host`，各插件仓在 `build.mjs` 中按上表配置 external 映射即可。

### 5.2 必须遵守的 7 条工程红线

1. **禁止静态打包词表 JSON**：插件前端不要 `import locale from '.../zh-CN.json'` 或兼容名 `zh_CN.json`（会导致每个 bundle 膨胀 40~50 KB 且丧失实时切换语言能力），必须通过宿主 `vue-i18n`（`useI18n()` / `panel.t()`）动态读取多语词表。包内推荐文件名为 `i18n/{zh-CN,en-US,ja-JP}.json`，可另提供 `zh-TW.json`、`de-DE.json`、`sv-SE.json`。后端也接受旧命名。
2. **禁止在 `setup()` 同级先 `provide` 再 `inject`**：Vue 3 的 `inject()` 只向父级查找。顶层页面统一写 `const panel = usePanel(props.panel)`（从 `@auto-mas/host` 导入），再把这份 `panel` 传给子组件；不要使用仓库里并不存在的 `usePanelContext()`，也不要各仓自己实现一份 `usePanel`。
3. **禁止在账号页重复挂载 `<WebhooksBlock>`**：当 `context.blocks == null`（整页模式）且账号含 Webhook 时，宿主 [ConfigEditor.vue](../../frontend/src/modules/scripts/configEditor/ConfigEditor.vue) 已在底部统一渲染 `WebhookManager`，避免页面出现两份 Webhook。
4. **禁止在 `src/<package>/ui/` 残留旧版文件**：不要保留 `.html`、`panel-sdk.js`、`panel-base.css` 或未引用的旧 bundle。
5. **禁止样式污染主文档**：插件样式文件不要出现 `:root`、`html`、`body`、`*`、裸元素选择器（`button`、`input`、`h2`、`fieldset` 等）以及未限定作用域的 `.ant-*` 覆盖；所有非 SFC scoped 样式必须包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 或插件唯一根类名内。
6. **保持单文件与功能域清晰**：单页不要堆砌超过 500 行的超级 composable；按业务域拆分 `features/<domain>/`，让 `UserPage` 与 `extra` 子页只加载各自需要的状态与接口。配置只从宿主注入的 `props.panel` 读（`values` + `configRevision`），带构建链的插件经 `usePanel(props.panel)` 取得同一份配置，零构建插件可直连 `props.panel`；写入共用 `panel.saveConfig`，正式提交由宿主送入 `useSaveQueue`，避免在每个插件重复手写状态同步胶水或自建 `submitted` 链。
7. **Wheel 打包与上线检查**：`pyproject.toml` 必须将 `ui/*.json`、`ui/*.js`、`ui/*.css` 与 `i18n/*.json` 打入 wheel；每个页面上线前须验证 **0 控制台报错、0 兜底回退横幅、0 裸 i18n key**。


### 分组总开关与通知布局

动态分组将布尔字段 `enabled` 放在标题行最右侧，分组文档按钮紧邻其左侧，正文不重复显示。账号基本信息同样遵循此规则。其余字段是否可编辑仍由后端 `ui(visibility=...)` 声明，前端不根据总开关补造禁用逻辑。

在宿主声明式账号页和启用 Checkpoint 的 `NotifyBlock` 中，切换 `notify.enabled` 立即保存整页，回读后更新通知渠道的可编辑状态。账号名和渠道地址等未保存的修改随开关一起提交。任一修改校验失败，开关也不会生效。

`ui(span=1..24)` 可指定动态字段在 24 格布局中的列宽；未指定时沿用控件默认宽度。通知分组末尾固定排列通用渠道：`if_send_mail` 与 `to_address` 一行，`if_server_chan` 与 `server_chan_key` 一行；基类分别声明 6／18 列。专项扩展的报告选项排在这两行之前，统计与六星通知均不由账号基类提供，专项按自身能力声明字段、可编辑性与 i18n。
