"""Stage 1 静态零执行：Web v2 插件面板与统一样式/控件合规检查（UI-S01..S04）。

裁定基准：
1. 彻底移除 iframe / panelApi=1 / connectPanel()，Web 面板统一为 panelApi=2 原生 Vue 组件。
2. 所有控件由 MAS 框架统一样式管理；插件 CSS 必须限定在 `.mas-plugin-root[data-plugin-id="<id>"]`（或 `[data-plugin-id="<id>"]` / `.mas-plugin-<id>`）内。
3. 自定义控件须经 `globalThis.__AUTO_MAS_HOST__.controls.createCustomControl(...)` 或复用宿主控件接入，
   下拉框须受 `listHeight` 与 `getPopupContainer` 约束以防滚动漂移和无上限溢出。
"""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath

from .models import Finding

_LEGACY_IFRAME_JS_RE = re.compile(
    r"\b(?:connectPanel|window\.parent\.postMessage|parent\.postMessage)\s*\("
    r"|\bpanel\.(?:getContext|onStateChange|dispose)\s*\("
    r"|_host/panel-sdk\.js|_host/panel-base\.css"
)
_ESM_TOP_LEVEL_RE = re.compile(
    r"^\s*(?:import\s+[^(\n]|export\s+(?:default|const|let|var|function|class|\{|\*))",
    re.MULTILINE,
)
_PLUGIN_MODULE_EXPORT_RE = re.compile(
    r"(?:globalThis|window|self)\s*(?:\.\s*__AUTO_MAS_PLUGIN_MODULE__|\[\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*\])\s*="
)
_BUNDLED_VUE_RE = re.compile(
    r"__VUE_OPTIONS_API__|initCustomFormatter|createRenderer\s*\("
)
_HOST_VUE_REF_RE = re.compile(r"__AUTO_MAS_HOST__")
_DIRECT_API_FETCH_RE = re.compile(r"\bfetch\s*\(\s*['\"`]/api/")
_RAW_SELECT_DROPDOWN_RE = re.compile(
    r"\b(?:a-select|ASelect|a-dropdown|ADropdown|antd\.Select|antd\.Dropdown)\b"
)
_POPUP_GUARD_RE = re.compile(
    r"\b(?:listHeight|list-height|getPopupContainer|get-popup-container|resolvePluginPopupContainer|DEFAULT_DROPDOWN_LIST_HEIGHT)\b"
)
_CUSTOM_CONTROL_START_RE = re.compile(r"createCustomControl\s*\(\s*\{")
_CONTROL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")


def _iter_balanced_object_calls(
    text: str, start_re: re.Pattern[str]
) -> list[tuple[int, str]]:
    """提取带嵌套花括号的 JS 对象字面量参数块，返回 [(start_offset, body), ...]。"""
    results: list[tuple[int, str]] = []
    for match in start_re.finditer(text):
        open_idx = match.end() - 1
        depth = 1
        pos = open_idx + 1
        length = len(text)
        while pos < length and depth > 0:
            ch = text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1
        if depth == 0:
            results.append((match.start(), text[open_idx + 1 : pos - 1]))
    return results


_FORBIDDEN_GLOBAL_ATOMS = {
    "html",
    "body",
    "*",
    ":root",
    "button",
    "input",
    "select",
    "textarea",
    "a",
    "table",
    "ul",
    "ol",
    "li",
    "p",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "form",
    "label",
}
_HOST_CLASS_PREFIXES = (
    ".ant-",
    ".declarative-control",
    ".mas-page",
    ".mas-shell",
    ".mas-sidebar",
)


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _strip_css_comments_preserve_lines(css: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    return re.sub(r"/\*.*?\*/", _replace, css, flags=re.DOTALL)


def _selector_is_scoped(selector: str, plugin_id: str | None) -> bool:
    s = selector.strip()
    if not s:
        return True
    if plugin_id:
        allowed_prefixes = (
            f'[data-plugin-id="{plugin_id}"]',
            f"[data-plugin-id='{plugin_id}']",
            f"[data-plugin-id={plugin_id}]",
            f".mas-plugin-{plugin_id}",
            f".plugin-{plugin_id}",
        )
        if any(prefix in s for prefix in allowed_prefixes):
            return True
    elif "[data-plugin-id" in s or ".mas-plugin-" in s:
        return True
    return False


def _find_matching_brace(text: str, open_idx: int) -> int:
    """找到与 open_idx 处 `{` 配对的 `}`，跳过引号内字符。未闭合返回 -1。"""
    depth = 1
    pos = open_idx + 1
    length = len(text)
    quote: str | None = None
    while pos < length and depth > 0:
        ch = text[pos]
        if quote is not None:
            if ch == "\\" and pos + 1 < length:
                pos += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return pos
        pos += 1
    return -1


def _scope_prelude_is_valid(header: str, plugin_id: str | None) -> bool:
    """校验 `@scope (<root>)` 是否限定在当前插件合法根容器内。"""
    m = re.match(r"@scope\s*\(([^)]+)\)", header, re.IGNORECASE)
    if not m:
        return False
    return _selector_is_scoped(m.group(1), plugin_id)


def _audit_css(
    css_file: str,
    raw: bytes,
    *,
    plugin_id: str | None,
) -> list[Finding]:
    """UI-S03：检查插件 CSS 是否污染宿主全局样式或未作用域覆盖控件（支持 @scope/@layer/@media）。"""
    findings: list[Finding] = []
    text = raw.decode("utf-8", errors="replace")
    cleaned = _strip_css_comments_preserve_lines(text)
    scope_hint = (
        f'.mas-plugin-root[data-plugin-id="{plugin_id}"]'
        if plugin_id
        else '.mas-plugin-root[data-plugin-id="<plugin_id>"]'
    )

    def _walk(block: str, base_offset: int, *, in_valid_scope: bool) -> None:
        idx = 0
        length = len(block)
        while idx < length:
            brace = block.find("{", idx)
            if brace == -1:
                break
            close = _find_matching_brace(block, brace)
            if close == -1:
                break
            raw_header = block[idx:brace]
            # 剔除块前的语句型 @-rule（如 @import ...; / @layer base;）
            semi = raw_header.rfind(";")
            header_slice = raw_header[semi + 1 :] if semi != -1 else raw_header
            header = header_slice.strip()
            header_start = (
                base_offset
                + idx
                + (semi + 1 if semi != -1 else 0)
                + (len(header_slice) - len(header_slice.lstrip()))
            )
            line_no = _line_of_offset(cleaned, header_start)
            body = block[brace + 1 : close]

            if header.startswith("@"):
                lower = header.lower()
                if lower.startswith(("@media", "@supports", "@container", "@layer")):
                    _walk(body, base_offset + brace + 1, in_valid_scope=in_valid_scope)
                elif lower.startswith("@scope"):
                    next_scoped = in_valid_scope or _scope_prelude_is_valid(
                        header, plugin_id
                    )
                    _walk(body, base_offset + brace + 1, in_valid_scope=next_scoped)
                # 其他 @keyframes / @font-face / @property 直接跳过
                idx = close + 1
                continue

            if not in_valid_scope:
                for raw_sel in header.split(","):
                    sel = raw_sel.strip()
                    if not sel or sel.startswith(("from", "to")) or sel.endswith("%"):
                        continue
                    if _selector_is_scoped(sel, plugin_id):
                        continue

                    first_token = (
                        re.split(r"[\s>+~:(.\[#]", sel, maxsplit=1)[0].strip().lower()
                    )
                    hits_global_tag = (
                        first_token in _FORBIDDEN_GLOBAL_ATOMS
                        or sel.startswith((":root", "*"))
                    )
                    hits_host_class = any(
                        prefix in sel for prefix in _HOST_CLASS_PREFIXES
                    )
                    if hits_global_tag or hits_host_class:
                        findings.append(
                            Finding(
                                "UI-S03",
                                "UI_GLOBAL_STYLE_LEAK",
                                css_file,
                                line_no,
                                f"插件样式选择器 `{sel}` 未限定作用域，会污染 MAS 宿主全局控件样式",
                                f"所有插件样式须嵌套在 `{scope_hint}` 或 `@scope ({scope_hint})` 下，常规控件样式交由 MAS 统一管理",
                                severity="BLOCKER",
                                actual=sel,
                                plugin_id=plugin_id,
                            )
                        )

            # 检查自定义浮层固定定位但未设 max-height/overflow 限制（防无上限溢出）
            if re.search(
                r"position\s*:\s*(?:fixed|absolute)", body, re.IGNORECASE
            ) and re.search(r"(?i)dropdown|menu|popup|select|option", header):
                if not re.search(r"max-height\s*:", body, re.IGNORECASE):
                    findings.append(
                        Finding(
                            "UI-S04",
                            "UI_DROPDOWN_RISK",
                            css_file,
                            line_no,
                            f"自定义下拉/弹层样式 `{header}` 缺少 max-height 高度上限",
                            "复用 MAS 统一下拉控件或为弹层列表设置 max-height 与 overflow-y: auto 上限",
                            severity="WARN",
                            actual=header,
                            plugin_id=plugin_id,
                        )
                    )

            idx = close + 1

    _walk(cleaned, 0, in_valid_scope=False)
    return findings


def _audit_panel_js(
    js_file: str,
    raw: bytes,
    *,
    plugin_id: str | None,
) -> list[Finding]:
    """UI-S02 / UI-S04：静态审计 Web v2 JS 面板产物契约与控件调用规范。"""
    findings: list[Finding] = []
    text = raw.decode("utf-8", errors="replace")

    legacy_match = _LEGACY_IFRAME_JS_RE.search(text)
    if legacy_match:
        findings.append(
            Finding(
                "UI-S01",
                "UI_LEGACY_IFRAME_FORBIDDEN",
                js_file,
                _line_of_offset(text, legacy_match.start()),
                f"检测到已废弃的 iframe/panelApi=1 桥接调用 `{legacy_match.group(0)}`",
                "iframe 方案已彻底废弃；请迁移为 panelApi=2 原生 Vue 组件并消费宿主注入的 `:panel` 上下文",
                severity="BLOCKER",
                actual=legacy_match.group(0),
                plugin_id=plugin_id,
            )
        )

    esm_match = _ESM_TOP_LEVEL_RE.search(text)
    if esm_match:
        findings.append(
            Finding(
                "UI-S02",
                "UI_PANEL_BUNDLE_CONTRACT",
                js_file,
                _line_of_offset(text, esm_match.start()),
                "Web 面板入口包含顶层 ESM import/export 语法",
                "宿主以 classic `<script>` 加载 panelApi=2 产物，请打包为 IIFE/classic script 并赋值 `globalThis.__AUTO_MAS_PLUGIN_MODULE__`",
                severity="BLOCKER",
                actual=esm_match.group(0).strip(),
                plugin_id=plugin_id,
            )
        )

    if not _PLUGIN_MODULE_EXPORT_RE.search(text):
        findings.append(
            Finding(
                "UI-S02",
                "UI_PANEL_BUNDLE_CONTRACT",
                js_file,
                1,
                "Web 面板入口未向 `globalThis.__AUTO_MAS_PLUGIN_MODULE__` 导出 Vue 组件",
                "在入口脚本末尾将 Vue 组件赋值给 `globalThis.__AUTO_MAS_PLUGIN_MODULE__`",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        )

    bundled_vue = _BUNDLED_VUE_RE.search(text)
    if bundled_vue and not _HOST_VUE_REF_RE.search(text):
        findings.append(
            Finding(
                "UI-S02",
                "UI_PANEL_BUNDLE_CONTRACT",
                js_file,
                _line_of_offset(text, bundled_vue.start()),
                "检测到面板产物可能内联打包了独立 Vue 运行时且未引用宿主 `__AUTO_MAS_HOST__`",
                "将 `vue`、`ant-design-vue` 等 external 到 `globalThis.__AUTO_MAS_HOST__`，禁止在同窗口挂载第二份 Vue",
                severity="BLOCKER",
                actual=bundled_vue.group(0),
                plugin_id=plugin_id,
            )
        )

    direct_fetch = _DIRECT_API_FETCH_RE.search(text)
    if direct_fetch:
        findings.append(
            Finding(
                "UI-S02",
                "UI_PANEL_BUNDLE_CONTRACT",
                js_file,
                _line_of_offset(text, direct_fetch.start()),
                "检测到直接调用 `fetch('/api/...')` 绕过宿主面板请求桥",
                "通过 `:panel` 提供的 `panel.request(...)` / `panel.requestLocal(...)` 发请求，以携带激活与调用门校验头",
                severity="ERROR",
                actual=direct_fetch.group(0),
                plugin_id=plugin_id,
            )
        )

    # UI-S04: 自定义控件注册参数静态校验 & 下拉框防漂移/上限提示
    for start_offset, body in _iter_balanced_object_calls(
        text, _CUSTOM_CONTROL_START_RE
    ):
        line_no = _line_of_offset(text, start_offset)
        name_m = re.search(r"\bname\s*:\s*['\"]([^'\"]+)['\"]", body)
        if not name_m or not _CONTROL_NAME_RE.match(name_m.group(1)):
            findings.append(
                Finding(
                    "UI-S04",
                    "UI_CONTROL_CONTRACT_VIOLATION",
                    js_file,
                    line_no,
                    "createCustomControl 缺少合法的 name 字段",
                    "自定义控件须传入匹配 /^[a-z0-9][a-z0-9_-]{1,63}$/ 的 name、component 与 valueType",
                    severity="ERROR",
                    actual=name_m.group(1) if name_m else "<missing>",
                    plugin_id=plugin_id,
                )
            )
        if not re.search(
            r"\bvalueType\s*:\s*['\"](?:string|number|boolean|array|object|any)['\"]",
            body,
        ):
            findings.append(
                Finding(
                    "UI-S04",
                    "UI_CONTROL_CONTRACT_VIOLATION",
                    js_file,
                    line_no,
                    "createCustomControl 缺少有效的 valueType 契约声明",
                    "声明 valueType 为 string | number | boolean | array | object | any 之一",
                    severity="ERROR",
                    plugin_id=plugin_id,
                )
            )

    raw_select = _RAW_SELECT_DROPDOWN_RE.search(text)
    if raw_select and not _POPUP_GUARD_RE.search(text):
        findings.append(
            Finding(
                "UI-S04",
                "UI_DROPDOWN_RISK",
                js_file,
                _line_of_offset(text, raw_select.start()),
                f"直接使用 `{raw_select.group(0)}` 但未配置 listHeight 与 getPopupContainer",
                "优先复用 `__AUTO_MAS_HOST__.controls.DeclarativeControl`，或显式传入 `listHeight` 与 `__AUTO_MAS_HOST__.controls.resolvePluginPopupContainer` 防止下拉框漂移与无上限溢出",
                severity="WARN",
                actual=raw_select.group(0),
                plugin_id=plugin_id,
            )
        )

    return findings


def check_ui_manifest_and_assets(
    files: dict[str, bytes],
    manifest_key: str,
    *,
    prefix: str,
    plugin_id: str | None,
) -> list[Finding]:
    """UI-S01..S04：检查 ui/manifest.json 及所有引用的 web JS/CSS 产物。"""
    findings: list[Finding] = []
    manifest_loc = prefix + manifest_key
    ui_dir = PurePosixPath(manifest_key).parent.as_posix()

    try:
        data = json.loads(files[manifest_key].decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        return [
            Finding(
                "UI-S01",
                "UI_MANIFEST_INVALID",
                manifest_loc,
                getattr(exc, "lineno", 1) or 1,
                f"ui/manifest.json 无法解析：{exc}",
                "提供合法 UTF-8 JSON 格式的 ui/manifest.json",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        ]

    if (
        not isinstance(data, dict)
        or type(data.get("manifestVersion")) is not int
        or data["manifestVersion"] != 1
    ):
        return [
            Finding(
                "UI-S01",
                "UI_MANIFEST_INVALID",
                manifest_loc,
                1,
                f"manifestVersion 缺失或不兼容（实际：{data.get('manifestVersion') if isinstance(data, dict) else type(data).__name__}）",
                "使用整数 manifestVersion: 1",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        ]

    pages = data.get("pages")
    if not isinstance(pages, dict):
        return [
            Finding(
                "UI-S01",
                "UI_MANIFEST_INVALID",
                manifest_loc,
                1,
                "pages 字段必须是对象",
                "声明 pages: { <pageId>: { web: { entry, panelApi: 2, styles } } }",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        ]

    for page_id, clients in pages.items():
        if not isinstance(clients, dict) or not page_id:
            findings.append(
                Finding(
                    "UI-S01",
                    "UI_MANIFEST_INVALID",
                    manifest_loc,
                    1,
                    f"pages.{page_id} 声明无效",
                    "每个 pageId 须映射到客户端产物对象",
                    severity="BLOCKER",
                    plugin_id=plugin_id,
                )
            )
            continue
        if "web" not in clients:
            continue
        web = clients["web"]
        loc_tag = f"pages.{page_id}.web"
        if not isinstance(web, dict):
            findings.append(
                Finding(
                    "UI-S01",
                    "UI_MANIFEST_INVALID",
                    manifest_loc,
                    1,
                    f"{loc_tag} 必须是对象",
                    "声明 { entry: '*.js', panelApi: 2, styles?: ['*.css'] }",
                    severity="BLOCKER",
                    plugin_id=plugin_id,
                )
            )
            continue

        entry = web.get("entry")
        panel_api = web.get("panelApi")
        if panel_api == 1 or (
            isinstance(entry, str) and entry.lower().endswith(".html")
        ):
            findings.append(
                Finding(
                    "UI-S01",
                    "UI_LEGACY_IFRAME_FORBIDDEN",
                    manifest_loc,
                    1,
                    f"{loc_tag} 仍使用已废弃的 iframe/HTML 方案（panelApi={panel_api!r}, entry={entry!r}）",
                    "iframe 已彻底弃用；请改用 panelApi: 2 与 .js 导出的原生 Vue 组件",
                    severity="BLOCKER",
                    actual=f"panelApi={panel_api}, entry={entry}",
                    plugin_id=plugin_id,
                )
            )
            continue

        if panel_api != 2:
            findings.append(
                Finding(
                    "UI-S01",
                    "UI_MANIFEST_INVALID",
                    manifest_loc,
                    1,
                    f"{loc_tag}.panelApi={panel_api!r} 不受支持",
                    "Web 面板必须显式声明 panelApi: 2",
                    severity="BLOCKER",
                    actual=repr(panel_api),
                    plugin_id=plugin_id,
                )
            )

        if (
            not isinstance(entry, str)
            or not entry.endswith(".js")
            or f"{ui_dir}/{entry}" not in files
        ):
            findings.append(
                Finding(
                    "UI-S01",
                    "UI_MANIFEST_INVALID",
                    manifest_loc,
                    1,
                    f"{loc_tag}.entry={entry!r} 缺失或非包内 .js 文件",
                    "引用 ui/ 目录下真实存在的相对 .js 文件",
                    severity="BLOCKER",
                    actual=repr(entry),
                    plugin_id=plugin_id,
                )
            )
        else:
            entry_key = f"{ui_dir}/{entry}"
            findings.extend(
                _audit_panel_js(
                    prefix + entry_key, files[entry_key], plugin_id=plugin_id
                )
            )

        styles = web.get("styles", [])
        if not isinstance(styles, list):
            findings.append(
                Finding(
                    "UI-S01",
                    "UI_MANIFEST_INVALID",
                    manifest_loc,
                    1,
                    f"{loc_tag}.styles 类型错误",
                    "styles 必须是包内相对 .css 路径字符串数组",
                    severity="BLOCKER",
                    plugin_id=plugin_id,
                )
            )
        else:
            for style in styles:
                if (
                    not isinstance(style, str)
                    or not style.endswith(".css")
                    or f"{ui_dir}/{style}" not in files
                ):
                    findings.append(
                        Finding(
                            "UI-S01",
                            "UI_MANIFEST_INVALID",
                            manifest_loc,
                            1,
                            f"{loc_tag}.styles 引用 `{style!r}` 不可用",
                            "每项样式须为 ui/ 目录下真实存在的相对 .css 文件",
                            severity="BLOCKER",
                            actual=repr(style),
                            plugin_id=plugin_id,
                        )
                    )
                else:
                    style_key = f"{ui_dir}/{style}"
                    findings.extend(
                        _audit_css(
                            prefix + style_key, files[style_key], plugin_id=plugin_id
                        )
                    )

    bindings = data.get("bindings")
    if not isinstance(bindings, list):
        findings.append(
            Finding(
                "UI-S01",
                "UI_MANIFEST_INVALID",
                manifest_loc,
                1,
                "bindings 必须是数组",
                "声明 bindings 数组（纯局部块面板允许空数组 []）",
                severity="BLOCKER",
                plugin_id=plugin_id,
            )
        )
    else:
        for i, binding in enumerate(bindings):
            if not isinstance(binding, dict):
                findings.append(
                    Finding(
                        "UI-S01",
                        "UI_MANIFEST_INVALID",
                        manifest_loc,
                        1,
                        f"bindings[{i}] 不是对象",
                        "每个绑定项须包含 surface 与已声明的 page",
                        severity="BLOCKER",
                        plugin_id=plugin_id,
                    )
                )
                continue
            page_ref = binding.get("page", binding.get("surface"))
            if not isinstance(page_ref, str) or page_ref not in pages:
                findings.append(
                    Finding(
                        "UI-S01",
                        "UI_MANIFEST_INVALID",
                        manifest_loc,
                        1,
                        f"bindings[{i}] 引用了未声明的页面 `{page_ref!r}`",
                        "绑定目标必须指向 pages 中已登记的页面 ID",
                        severity="BLOCKER",
                        actual=repr(page_ref),
                        plugin_id=plugin_id,
                    )
                )

    return findings
