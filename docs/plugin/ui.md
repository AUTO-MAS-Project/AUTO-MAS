# 插件界面与前端面板契约

AUTO-MAS 插件界面采用**三层积木模型（L1 → L2 → L3）**。托管、首次设置、账号、计划与插件设置统一由宿主通用编辑器（`ConfigEditor.vue` / `ConfigBlockList.vue`）渲染，新增或外迁专项不再往主仓 `frontend/src/views/` 添加静态页面。

## 1. L1：`HostBlock`（宿主预设块）

零前端代码，直接在配置类的 `ui_blocks` 中声明块名复用宿主完整业务块：

| 块名 | 用途 |
| --- | --- |
| `game_binding` | 游戏/模拟器与设备绑定 |
| `config_restore` | 通用配置备份、预览与读档（配合 `ScriptTypeDecl.restore_pools`） |
| `maintenance` | 触发专项声明的维护任务，沿用宿主调度和停止入口 |
| `webhooks` | 通知与 Webhook 配置块 |

## 2. L2：`DeclarativeBlock`（声明式表单与表格）

零前端代码，通过 `app/config/fields/hints.py`（经 `auto_mas_core` 导出）在 `ScriptEntry` / `UserEntry` / `PlanEntry` 上声明：

- **块编排**：`ui_blocks = (HostBlock("game_binding"), DeclarativeBlock(("Info", "Run")), PluginBlock("custom_card", fallback_groups=("CustomCard",)))`。
  - `ConfigEntry._validate_ui_blocks` 校验组名与 `page_id` 不可重复，且**禁止与向导步骤混用**。
- **字段控件**：使用 `Annotated[T, ui(...)]`、`select(option_source="presets", depends_on=...)`、`UiVisibility`（条件显隐）、脱敏密钥字段（原样回传掩码保留原值）。
  - `select(option_source="x")` 会请求插件的 `GET /api/plugin/<id>/options/x`，`depends_on` 自动映射为查询参数。
- **声明式表格**：继承 `ConfigTableColumn`（而非虚构的 `table()` 工厂），通过 `_table_key` 聚合多列，`_table_transpose = True` 可将任务按行转置（参考 `examples/demo15` 与 `examples/script-adapter-template`）。

### 原生配置操作

托管和账号配置继承 `action.edit_native` 与 `action.view_native`。所需模式由 `ScriptTypeDecl.supported_modes` 声明。适配器可按路径是否已设置或资源是否可用，控制操作显示、隐藏及禁用。下面示例开放编辑，显式编排的编辑页把 `DeclarativeBlock(("action",))` 放到原生入口所在位置。

```python
from auto_mas_core import DeclarativeBlock, ScriptEntry, UiVisibility, ui_visibility


class ExampleScript(ScriptEntry):
    ui_blocks = (DeclarativeBlock(("info", "action")),)

    @ui_visibility("action.edit_native")
    def _edit_native_visibility(self) -> UiVisibility:
        return self.native_config_visibility()
```

前端从字段 UI 提示读取可用性，并通过配置触发器启动操作。受理后由调度任务维持会话，查看会话关闭时不会回写。旧发行包中的原生入口声明仍会投影为这组触发器，后续插件使用 `action`。

## 3. L3：`PluginBlock` 与 `MountedFrontend`

仅在 L1/L2 无法表达局部高交互卡片时使用 L3：

```python
PluginBlock("custom_card", fallback_groups=("CustomCard",))
```

- **兜底要求**：Python 侧参数为 `fallback_groups`（前端投影为 `fallbackGroups`）。虽然类型校验允许空元组，但**所有可编辑配置块必须提供 `fallback_groups`**，确保产物缺失、API 版本不兼容或挂载失败时仍可降级到声明式表单。

### 3.1 `ui/manifest.json` 契约

宿主 `app/plugin/frontend.py::MountedFrontend.load` 读取插件包内的 `ui/manifest.json`：

```json
{
  "manifestVersion": 1,
  "pages": {
    "custom_card": {
      "web": {
        "entry": "custom_card.html",
        "panelApi": 1
      }
    }
  },
  "bindings": []
}
```

- `PluginBlock` 引用的局部块页：`bindings` 留空 `[]`，宿主通过 `block_pages` 挂载。
- 整面板替换（如 `demo15` 替换整个 `plan` surface）：在 `bindings` 中声明目标 surface（允许值见 `app/models/schema.py::PanelBinding`）。
- 工具页插件可声明一个 `{"surface":"tools","page":"overview"}` 入口，`page` 对应 `pages` 中的页面 ID。启用后，工具页用插件的本地化显示名创建页签。切走或停用插件时宿主卸载面板。工具面板可通过 `panel.request` 访问本插件的接口。
- 宿主经 `/api/plugin/<id>/ui/<revision>/<asset>` 提供静态资源，并在同一相对根下自动注入 `./_host/panel-sdk.js` 和 `./_host/panel-base.css`。

工具页读取本机画面等敏感数据时，在插件中用 `@plugin_route("/frame", methods=["POST"], local_tool=True)` 声明端点，通过 `panel.requestLocal("POST", "/frame", body)` 请求。宿主按当前插件、启用实例和页签核验请求，仅允许可见的本机 Electron 主窗口向其托管的后端授权。响应沿用 `panel.request` 的 JSON 契约。工具页可以用 `onDesktopSessionChange` 监听分身切换，用 `showDesktopSession` 打开已连接的分身窗口。

### 3.2 `panel-sdk.js` 公开 JS API

在面板 HTML 中引入 `./_host/panel-sdk.js`，调用 `await globalThis.connectPanel()` 建立 `MessageChannel` 连接并自动同步高度：

| 方法 | 说明 |
| --- | --- |
| `getContext()` | 返回初始上下文（`config`、`configuredSecrets`、`locked`、`busy`、`locale`、`i18nRevision`、`theme`、目标 ID 等） |
| `translate(keys)` | 批量查询插件包内 i18n 词条。不带参数的 `panel.*` 保留命名占位符；用 `{ key, params }` 由宿主填入参数。 |
| `request(method, path, body?)` | 经宿主桥转发到当前插件 `/api/plugin/<id><path>`，返回 `{ ok, status, data }` |
| `saveConfig(changes, phase = 'commit')` | 提交 `[{ group, field, value }]`；`phase='draft'` 写入宿主共享草稿，`phase='commit'` 提交本次指定字段补丁并回读同步 |
| `runAction(group, field, value = true)` | 触发配置触发器动作 |
| `pickPath(options)` | 调用宿主原生文件/目录选择器 |
| `confirm(options)` | 调用宿主统一确认弹窗 |
| `notify(severity, message)` | 调用宿主全局提示消息 |
| `onStateChange(fn)` | 订阅状态变更（`locked`、`busy`、`locale`、`i18nRevision`、`theme`、字段错误），返回取消函数 |
| `onConfigReloaded(fn)` | 订阅宿主回读后的最新 `config` 与 `configuredSecrets`，返回取消函数 |
| `dispose()` | 断开监听与通道 |

### 3.3 保存、锁与离页守卫

- 宿主 `useDeclarativeConfigEditor.ts` 与 `usePluginSettingsDraft.ts` 维护共享草稿；`ConfigEditor.vue` 与 `PlanEditorBody.vue` 统一托管离页守卫（覆盖保存中、建号、动作运行、未保存草稿确认与原生会话关闭）。
- 面板提交的字段必须在当前作用域内且可编辑；敏感字段只下发 `configuredSecrets` 标记；保存失败时宿主回传结构化字段错误。

### 3.4 主题与 `panel-base.css`

宿主 `useTheme.ts` → `pluginPanelTheme.ts` 将当前 AntD token 投影给 iframe，SDK 自动写入 `document.documentElement.dataset.theme`（`light` / `dark`）及 `--mas-*` CSS 变量：

- 常用变量：`--mas-bg-base`、`--mas-bg-elevated`、`--mas-text-primary`、`--mas-text-secondary`、`--mas-border`、`--mas-radius`、`--mas-primary`、`--mas-text-on-primary`、`--mas-danger`、`--mas-warning`、`--mas-success`、`--mas-font-family`、`--mas-font-size`、`--mas-disabled-bg`。
- `panel-base.css` 内置 `.card`、`.grid`、`.switch-tile`、`.hint`、`.field-error`、`#status` 以及禁用/焦点样式，暗色适配入口为 `:root[data-theme='dark']`（与宿主 Vue 页面的 `html.dark` + `--ant-*` 相互隔离）。

## 4. 交付方式：零构建默认 vs 可选 Vite 构建

| 方式 | 适用场景 | 参考实现 |
| --- | --- | --- |
| **零构建原生 HTML/JS/CSS（推荐默认）** | 绝大多数局部配置卡片，无需 Node 构建链，改完即测 | `plugins/src_adapter/src/src_adapter/ui/`、`examples/script-adapter-template/` |
| **可选 Vue + Vite 构建** | 交互极复杂的多子视图面板 | `plugins/zzzod_adapter/frontend/` |

使用 Vite 构建时必须满足以下约束（因为宿主使用 `sandbox="allow-scripts allow-forms"` 的 opaque-origin iframe + 严格 CSP）：

1. `vite.config.ts` 必须设置 `base: './'`，输出目录指向包内 `ui/` 且**保留 `ui/manifest.json`**。
2. 产物需以独立 classic script 方式加载，避免 opaque-origin 下 ESM/CORS 受限。
3. 面板内引入宿主资源保持相对路径 `./_host/panel-base.css` 与 `./_host/panel-sdk.js`。
4. `pyproject.toml` 必须把 `ui/*` 与 `ui/**/*` 打入 wheel，并在插件单测中校验 CSP 加载与 wheel 内容（参考 `plugins/zzzod_adapter/tests/test_ui.py`）。
