# 插件界面接入指南（`panelApi: 2`）

> 架构理念、三个边界、反模式与红线见 **[frontend-architecture.md](frontend-architecture.md)**（规范冲突时以它为准）。本文只放接入模板、构建配置与具体界面约定。
> 类型真源：[panel-sdk.d.ts](panel-sdk.d.ts) · 宿主目录：[frontend/ARCHITECTURE.md](../../frontend/ARCHITECTURE.md)

---

## 1. 插件目录与 `ui/manifest.json`

### 1.1 标准目录模板（参考 `AUTO-MAS-MAA-Adapter`）

```text
<AUTO-MAS-*-Adapter>/
├── frontend/
│   ├── package.json / tsconfig.json / build.mjs
│   └── src/
│       ├── env.d.ts               # 整份复制 docs/plugin/panel-sdk.d.ts
│       ├── entries/               # 与 manifest.json pages 1:1 对应（每个 3~5 行）
│       ├── pages/                 # 顶层页面组件
│       ├── shared/                # 精简跨页工具（i18n.ts / openExternal.ts / types.ts）
│       ├── features/<domain>/     # 按业务域内聚拆分
│       └── styles/panel.css       # 复用宿主 --ant-* 变量
└── src/<package>/
    ├── config/                    # 纯 Python 配置模型（无 ui_blocks）
    ├── api/                       # 插件私有 FastAPI 路由
    ├── i18n/{zh-CN,en-US,ja-JP}.json
    └── ui/                        # manifest.json + 编译产物 *.js / *.css（无 .html）
```

极简插件可省略 `frontend/` 构建链，直接在 `src/<package>/ui/` 写 `.js` + `.css`，从 `globalThis.__AUTO_MAS_HOST__` 解构 `vue` / `ui` / `blocks` / `antd`，挂载组件到 `globalThis.__AUTO_MAS_PLUGIN_MODULE__`，CSS 包在 `@scope (.mas-plugin-root[data-plugin-id='<id>'])` 内。

### 1.2 `ui/manifest.json` 示例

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

- **入口校验**：`web` 端 `panelApi` 必须为 `2`，且声明 `entry`（`.js`）或非空 `layout`（`LayoutNode[]`）；`components` 键名须带 `<plugin_name>:` 前缀且匹配 `^[a-z0-9][a-z0-9:._-]{0,95}$`，`kind` 为 `"control"` 或 `"block"`；`styles` 须为包内存在的 `.css`。
- **独立全屏子页（`surface: "extra"`）**：仅限 `scriptType`，宿主经 `ConfigEditorContext.extraPages` 下发：
  - 托管子页：`/scripts/:scriptId/edit/plugin/:scriptType/page/:pageId`
  - 账号子页：`/scripts/:scriptId/users/:userId/edit/plugin/:scriptType/page/:pageId`
- **工具页插件**：`ToolPlugin` 声明 `{"surface": "tools", "page": "overview"}`，可使用 `panel.requestLocal("POST", "/frame", body)`、`showDesktopSession`、`onDesktopSessionChange`。
- **多客户端预留**：`pages.<pageId>` 按客户端键分发（已校验 `"qt-quick": ".qml"`），未提供对应端入口时自动回退声明式表单。

---

## 2. 构建配置与代码模板

### 2.1 `build.mjs` External 映射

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

### 2.2 账号页组合示例

```vue
<script setup lang="ts">
import { usePanel, type PluginPanelContext } from '@auto-mas/host'
import { BasicInfoBlock, ConfigSourceBlock, ScriptHooksBlock, NotifyBlock } from '@auto-mas/blocks'
import { SectionCard } from '@auto-mas/ui'

const props = defineProps<{ panel: PluginPanelContext }>()
const panel = usePanel(props.panel, { checkpoint: true })
</script>

<template>
  <a-form layout="vertical" class="config-form">
    <BasicInfoBlock :panel="panel" :extra-fields="['id', 'password', 'server']" />
    <ConfigSourceBlock
      :panel="panel"
      :show-import="false"
      :base-binding="{ group: 'info', field: 'mode' }"
      :quick-config-binding="{ group: 'info', field: 'if_quick_config' }"
    />
    <SectionCard variant="plain" :title="panel.t('core.edit.taskConfiguration')">
      <TaskPipelineSection :panel="panel" />
    </SectionCard>
    <ScriptHooksBlock :panel="panel" />
    <NotifyBlock :panel="panel" />
  </a-form>
</template>
```

> 不要在自定义 `entry` 页挂载 `<WebhooksBlock>` 或恢复区；它们默认由宿主页脚渲染（详见 [frontend-architecture.md](frontend-architecture.md#三细节声明反模式红线与特殊规范)）。

### 2.3 Checkpoint 保存示例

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

- `draft` 同步更新宿主草稿；显式 `'commit'` 或省略阶段时先写草稿再整页提交并回读。
- `panel.checkpoint()` 必须在写队列之外调用，等成功后再发起依赖新配置的请求。
- `ConfigEntry.ui_auto_save` 与 `autoSave` 已弃用、待移除，不再控制保存行为。

---

## 3. 声明式表单与宿主外壳约定

- **字段命名与兼容**：分组与字段统一小写 `snake_case`；历史字段逐项声明 `legacy(...)`，集合使用 `legacy(group="", name="旧集合名")`。
- **默认账号 `info` 预设**：首行 `name` / `remained_day`，凭据行 `id` / `password`，其余字段插在凭据行后、`notes`（整行多行文本）前；`info.tags` 仅用于列表摘要（中性标签保留 `color="default"`）。`info.mode` 与 `info.if_quick_config` 紧接基本信息组成「配置文件来源」分组；可按 `DeclarativeGroup :groups="['info']"` 复用，并从 `panel.values.value.info.supported_modes` 读取支持模式。
- **数字单位与特殊值**：
  ```json
  {
    "plugins.demo.user.config.info.remained_day.unit": "天",
    "plugins.demo.user.config.info.remained_day.valueLabels.-1": "无限"
  }
  ```
  未聚焦时 `-1` 显示「无限」、`0` 显示「0 天」；聚焦后编辑原始数字（旧词条 `zeroLabel` 暂作兼容回退）。
- **页面文档与触发器槽位**：后端 i18n 声明 `plugins.<id>.user.config.doc`（整页）或 `<分组>.doc`（分组）；触发器声明 `ui(action_ref="@header")` 放入页头返回按钮左侧，`@config_source` 放入配置来源分组标题右侧。
- **配置恢复**：按 `ScriptTypeDecl.restore_pools` 的 `editor_scope`（`"user"` / `"script"`）挂到对应页末，暂无备份时显示空状态。
- **分组总开关与通知**：布尔字段 `enabled` 固定在分组标题最右侧；切换 `notify.enabled` 立即保存整页并刷新可编辑状态；`if_send_mail` / `to_address` 与 `if_server_chan` / `server_chan_key` 固定按 6 / 18 列排在通知分组末尾。
- **24 格动态布局与字号**：默认单行控件高 40px；布尔/动作按钮 6 格，选择/数字/分段 8 格，输入框/路径/日期时间 12 格，多行文本与可排序多选 24 格；窄竖屏（宽 ≤ 768px 且宽高比 ≤ 1）每项占满一行。分组标题 `20px/700`，项标题 `16px/600`，标题与控件间距 `8px`、行距 `24px`、组距 `32px`。
- **原生脚本配置与查看**：`ScriptTypeDecl.supported_modes` 声明 `ScriptConfig`（编辑）与 `ScriptView`（只读查看）；自定义页可调用 `panel.startNativeSession('config' | 'view')`。
- **游戏绑定与路径**：托管/账号共用 `game` 分组（切换游戏清空旧设备，`@parent` 继承与独立目标均在下拉框内表达）；路径字段始终渲染路径控件，浏览器开发预览禁用原生选择并保留手输。
- **打包上线检查**：`pyproject.toml` 须将 `ui/*.json`、`ui/*.js`、`ui/*.css` 与 `i18n/*.json` 打入 wheel；禁止静态 `import` 词表 JSON；上线前确认 0 控制台报错、0 降级横幅、0 裸 i18n key。
