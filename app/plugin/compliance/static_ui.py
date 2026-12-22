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
from collections.abc import Iterator
from pathlib import PurePosixPath

from .models import Finding

_LEGACY_IFRAME_JS_RE = re.compile(
    r"\b(?:connectPanel|window\.parent\.postMessage|parent\.postMessage)\s*\("
    r"|\bpanel\.(?:getContext|onStateChange|dispose)\s*\("
    r"|_host/panel-sdk\.js|_host/panel-base\.css"
)
_ESM_TOP_LEVEL_RE = re.compile(
    r"^\s*(?P<esm>import\s+[^(\n]|export\s+(?:default|const|let|var|function|class|\{|\*))?",
    re.MULTILINE,
)
_MODULE_GLOBAL_NAME = "__AUTO_MAS_PLUGIN_MODULE__"
_GLOBAL_EXPLICIT_EXPORT_RE = re.compile(
    r"\b(?:globalThis|window|self)\s*"
    r"(?:\.\s*__AUTO_MAS_PLUGIN_MODULE__|\[\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*\])\s*=(?!=)"
)
_GLOBAL_EXPLICIT_DEFINE_RE = re.compile(
    r"\bObject\s*\.\s*defineProperty\s*\(\s*(?:globalThis|window|self)\s*,\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*,"
)
_TOP_LEVEL_THIS_EXPORT_RE = re.compile(
    r"\bthis\s*(?:\.\s*__AUTO_MAS_PLUGIN_MODULE__|\[\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*\])\s*=(?!=)"
    r"|\bObject\s*\.\s*defineProperty\s*\(\s*this\s*,\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*,"
)
_TOP_LEVEL_LEXICAL_MODULE_RE = re.compile(
    r"\b(?:let|const)\s+(?:[^;{}]*,\s*)?__AUTO_MAS_PLUGIN_MODULE__\b"
)
_TOP_LEVEL_VAR_INIT_EXPORT_RE = re.compile(
    r"\bvar\s+(?:[^;{}]*,\s*)?__AUTO_MAS_PLUGIN_MODULE__\s*=(?!=)"
)
_TOP_LEVEL_VAR_DECL_RE = re.compile(
    r"\bvar\s+(?:[^;{}]*,\s*)?__AUTO_MAS_PLUGIN_MODULE__\b"
)
_BARE_MODULE_ASSIGN_RE = re.compile(r"(?<![.\w$])__AUTO_MAS_PLUGIN_MODULE__\s*=(?!=)")
_TOP_LEVEL_BARE_EXPORT_RE = re.compile(
    r"(?:^|[;,\n])\s*__AUTO_MAS_PLUGIN_MODULE__\s*=(?!=)"
)
_PAREN_MEMBER_EXPORT_RE = re.compile(
    r"\)\s*(?:\.\s*__AUTO_MAS_PLUGIN_MODULE__|\[\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*\])\s*=(?!=)"
)
_IDENT_MEMBER_EXPORT_RE = re.compile(
    r"\b([A-Za-z_$][\w$]*)\s*(?:\.\s*__AUTO_MAS_PLUGIN_MODULE__|\[\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*\])\s*=(?!=)"
    r"|\bObject\s*\.\s*defineProperty\s*\(\s*([A-Za-z_$][\w$]*)\s*,\s*['\"]__AUTO_MAS_PLUGIN_MODULE__['\"]\s*,"
)
_REGEX_PREV_KEYWORDS = frozenset(
    {
        "return",
        "throw",
        "case",
        "in",
        "of",
        "typeof",
        "void",
        "delete",
        "new",
        "else",
        "do",
    }
)
_REGEX_PREV_CHARS = frozenset("=(,:;!?&|+-*~^%<>[{")


def _extract_js_scan_views(text: str) -> tuple[str, str]:
    """生成去除注释与无关字符串内容后的双视图 ``(code, top_level)``（保留换行与字符偏移）。

    - ``code``：保留代码结构及精确键名字符串 ``"__AUTO_MAS_PLUGIN_MODULE__"`` / ``'__AUTO_MAS_PLUGIN_MODULE__'``，
      其余字符串字面量、正则字面量与注释内容替换为空格（换行保留）。
    - ``top_level``：在 ``code`` 基础上将所有花括号块 ``{ ... }`` 内部内容替换为空格，仅保留脚本顶层代码。
    """
    length = len(text)
    code_chars: list[str] = []
    top_chars: list[str] = []
    brace_depth = 0
    idx = 0
    last_sig_char = ""
    last_word = ""

    def _emit(ch: str, *, allow_top: bool = True) -> None:
        code_chars.append(ch)
        if ch == "\n":
            top_chars.append("\n")
        elif allow_top and brace_depth == 0:
            top_chars.append(ch)
        else:
            top_chars.append(" ")

    def _mask_span(start: int, end: int) -> None:
        for pos in range(start, end):
            ch = "\n" if text[pos] == "\n" else " "
            code_chars.append(ch)
            top_chars.append(ch)

    while idx < length:
        ch = text[idx]
        nxt = text[idx + 1] if idx + 1 < length else ""

        # 单行注释 // ...
        if ch == "/" and nxt == "/":
            end = text.find("\n", idx + 2)
            if end == -1:
                end = length
            _mask_span(idx, end)
            idx = end
            continue

        # 块注释 /* ... */
        if ch == "/" and nxt == "*":
            end = text.find("*/", idx + 2)
            end = length if end == -1 else end + 2
            _mask_span(idx, end)
            idx = end
            continue

        # 字符串字面量 '...' / "..."
        if ch in ("'", '"'):
            quote = ch
            pos = idx + 1
            while pos < length:
                c = text[pos]
                if c == "\\" and pos + 1 < length:
                    pos += 2
                    continue
                if c == quote:
                    pos += 1
                    break
                if c == "\n":
                    break
                pos += 1
            raw_lit = text[idx:pos]
            if raw_lit[1:-1] == _MODULE_GLOBAL_NAME and raw_lit.endswith(quote):
                for c in raw_lit:
                    _emit(c)
            else:
                _emit(quote)
                if pos - idx > 2:
                    _mask_span(idx + 1, pos - 1)
                if pos > idx + 1 and text[pos - 1] == quote:
                    _emit(quote)
            last_sig_char = quote
            last_word = ""
            idx = pos
            continue

        # 模板字符串 `...`
        if ch == "`":
            pos = idx + 1
            while pos < length:
                c = text[pos]
                if c == "\\" and pos + 1 < length:
                    pos += 2
                    continue
                if c == "`":
                    pos += 1
                    break
                pos += 1
            _emit("`")
            if pos - idx > 2:
                _mask_span(idx + 1, pos - 1)
            if pos > idx + 1 and text[pos - 1] == "`":
                _emit("`")
            last_sig_char = "`"
            last_word = ""
            idx = pos
            continue

        # 正则字面量 /.../（避免正则内含引号或 /* 干扰词法扫描）
        if ch == "/" and (
            last_sig_char == ""
            or last_sig_char in _REGEX_PREV_CHARS
            or last_word in _REGEX_PREV_KEYWORDS
        ):
            pos = idx + 1
            in_class = False
            closed = False
            while pos < length:
                c = text[pos]
                if c == "\n":
                    break
                if c == "\\" and pos + 1 < length:
                    pos += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    pos += 1
                    closed = True
                    break
                pos += 1
            if closed:
                _mask_span(idx, pos)
                last_sig_char = "/"
                last_word = ""
                idx = pos
                continue

        if ch == "{":
            _emit(ch, allow_top=False)
            brace_depth += 1
            last_sig_char = "{"
            last_word = ""
            idx += 1
            continue
        if ch == "}":
            if brace_depth > 0:
                brace_depth -= 1
            _emit(ch, allow_top=False)
            last_sig_char = "}"
            last_word = ""
            idx += 1
            continue

        _emit(ch)
        if ch.isalnum() or ch in ("_", "$"):
            if last_sig_char and (
                last_sig_char.isalnum() or last_sig_char in ("_", "$")
            ):
                last_word += ch
            else:
                last_word = ch
            last_sig_char = ch
        elif not ch.isspace():
            last_sig_char = ch
            last_word = ""
        idx += 1

    return "".join(code_chars), "".join(top_chars)


def _find_matching_open_paren(text: str, close_idx: int) -> int:
    """从 ``close_idx`` 处的 ``)`` 向左找到配对的 ``(``，未配对返回 -1。"""
    depth = 0
    for pos in range(close_idx, -1, -1):
        ch = text[pos]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                return pos
    return -1


def _has_plugin_module_export(code: str, top_level: str) -> bool:
    """判定 classic `<script>` 产物是否向全局 ``__AUTO_MAS_PLUGIN_MODULE__`` 导出组件。

    支持：
    1. 显式全局对象赋值：`globalThis` / `window` / `self` 的属性赋值与 `Object.defineProperty`；
    2. classic script 顶层 `this.__AUTO_MAS_PLUGIN_MODULE__ = ...`（含 Rollup `extend: true`）；
    3. classic script 顶层 `var __AUTO_MAS_PLUGIN_MODULE__ = ...`（Vite / Rollup / Rolldown / esbuild IIFE 标准产物）
       以及顶层声明后赋值或顶层非词法裸赋值；
    4. UMD / 全局入参 IIFE 包装器把组件挂到传入的 `globalThis` / `window` / `self` / `this`。

    拒绝：顶层 `let` / `const`（classic script 不会挂到 `globalThis`）、函数内局部 `var`、
    仅注释/字符串内出现、比较运算（`==` / `===`）或挂在无关局部对象上的赋值。
    """
    if _GLOBAL_EXPLICIT_EXPORT_RE.search(code) or _GLOBAL_EXPLICIT_DEFINE_RE.search(
        code
    ):
        return True
    if _TOP_LEVEL_THIS_EXPORT_RE.search(top_level):
        return True

    top_lexical = bool(_TOP_LEVEL_LEXICAL_MODULE_RE.search(top_level))
    if not top_lexical:
        if _TOP_LEVEL_VAR_INIT_EXPORT_RE.search(top_level):
            return True
        if _TOP_LEVEL_VAR_DECL_RE.search(top_level) and _BARE_MODULE_ASSIGN_RE.search(
            code
        ):
            return True
        if _TOP_LEVEL_BARE_EXPORT_RE.search(top_level):
            return True

    # Rollup / Vite 压缩 UMD：(e = typeof globalThis !== "undefined" ? globalThis : e || self).__AUTO_MAS_PLUGIN_MODULE__ = ...
    for match in _PAREN_MEMBER_EXPORT_RE.finditer(code):
        open_idx = _find_matching_open_paren(code, match.start())
        if open_idx != -1 and re.search(
            r"\b(?:globalThis|window|self|this)\b", code[open_idx : match.start()]
        ):
            return True

    # UMD / 全局入参 IIFE：(function(root, factory){ root.__AUTO_MAS_PLUGIN_MODULE__ = ... })(globalThis|window|self|this, ...)
    has_top_global_arg = bool(
        re.search(r"\([^;{}]*\b(?:globalThis|window|self|this)\b", top_level)
    )
    for match in _IDENT_MEMBER_EXPORT_RE.finditer(code):
        ident = match.group(1) or match.group(2)
        if not ident or ident in {"globalThis", "window", "self", "this"}:
            continue
        esc = re.escape(ident)
        if re.search(rf"\b{esc}\s*=\s*[^;{{}}]*\b(?:globalThis|window|self)\b", code):
            return True
        if has_top_global_arg and re.search(
            rf"(?:\bfunction\s*(?:[A-Za-z_$][\w$]*)?\s*\(\s*{esc}\b|\(\s*{esc}\b[^()]*\)\s*=>|\b{esc}\s*=>)",
            code,
        ):
            return True

    return False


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
_CSS_STRING_TOKEN = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
_CSS_SELECTOR_TOKEN_RE = re.compile(
    rf"""\\.|(?P<attribute>\[(?:\\.|{_CSS_STRING_TOKEN}|[^\]'"\\])*\])"""
    r"""|(?P<scope_function>(?<!:):(?i:is|where))(?=\()"""
    rf"""|{_CSS_STRING_TOKEN}|[(),;{{}}]|\.(?:[\w-]|\\.)+""",
    re.DOTALL,
)
_PLUGIN_SCOPE_ATTRIBUTE_RE = re.compile(
    r"""\[\s*data-plugin-id\s*=\s*(?:"([^"]+)"|'([^']+)'|([\w-]+))\s*\]"""
)
_VUE_SCOPE_ATTRIBUTE_RE = re.compile(r"\[\s*data-v-[0-9a-f]{4,}\s*\]", re.IGNORECASE)
_SELECTOR_ATOM_START = r"(?:^|[\s>+~(,])"
_GLOBAL_ROOT_RE = re.compile(
    rf"{_SELECTOR_ATOM_START}(?:(?:html|body|:root)(?![\w-])|\*)",
    re.IGNORECASE,
)
_GLOBAL_ATOM_NAMES = "|".join(sorted(_FORBIDDEN_GLOBAL_ATOMS - {"*"}))
_GLOBAL_ATOM_RE = re.compile(
    rf"(?:^|[(,])\s*(?:{_GLOBAL_ATOM_NAMES})(?![\w-])",
    re.IGNORECASE,
)
_DESCENDANT_ATOM_RE = re.compile(
    rf"{_SELECTOR_ATOM_START}(?:{_GLOBAL_ATOM_NAMES})(?![\w-])",
    re.IGNORECASE,
)


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _strip_css_comments_preserve_lines(css: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    return re.sub(r"/\*.*?\*/", _replace, css, flags=re.DOTALL)


def _iter_css_header_delimiters(text: str, start: int = 0) -> Iterator[tuple[int, str]]:
    """跳过转义、引号、属性选择器和函数内的分隔符。"""
    depth = 0
    for match in _CSS_SELECTOR_TOKEN_RE.finditer(text, start):
        token = match.group()
        if token == "(":
            depth += 1
        elif token == ")":
            if depth > 0:
                depth -= 1
                if depth == 0:
                    yield match.start(), token
        elif depth == 0 and token in {",", ";", "{"}:
            yield match.start(), token


def _split_top_level_selectors(header: str) -> list[str]:
    """仅在顶层逗号处拆分选择器列表。"""
    selectors: list[str] = []
    start = 0
    for offset, token in _iter_css_header_delimiters(header):
        if token == ",":
            selectors.append(header[start:offset])
            start = offset + 1
    selectors.append(header[start:])
    return selectors


def _selector_is_scoped(selector: str, plugin_id: str | None) -> bool:
    depth = 0
    scope_start: int | None = None
    for match in _CSS_SELECTOR_TOKEN_RE.finditer(selector):
        token = match.group()
        if depth == 0 and match.group("scope_function"):
            scope_start = match.end() + 1
        elif token == "(":
            depth += 1
        elif token == ")":
            if depth > 0:
                depth -= 1
                if depth == 0 and scope_start is not None:
                    branches = _split_top_level_selectors(
                        selector[scope_start : match.start()]
                    )
                    if all(
                        branch.strip() and _selector_is_scoped(branch, plugin_id)
                        for branch in branches
                    ):
                        return True
                    scope_start = None
        elif depth == 0:
            attr = _PLUGIN_SCOPE_ATTRIBUTE_RE.fullmatch(token)
            if attr:
                scope_id = attr.group(1) or attr.group(2) or attr.group(3)
                if plugin_id is None or scope_id == plugin_id:
                    return True
            elif plugin_id and token in {
                f".mas-plugin-{plugin_id}",
                f".plugin-{plugin_id}",
            }:
                return True
            elif plugin_id is None and token.startswith(".mas-plugin-"):
                return True
    return False


def _css_selector_signals(selector: str) -> tuple[str, bool]:
    """屏蔽属性值和转义文本，保留真正的 Vue 作用域属性信号。"""
    has_vue_scope = False

    def mask_literal(match: re.Match[str]) -> str:
        nonlocal has_vue_scope
        token = match.group()
        if match.group("attribute") is not None:
            if _VUE_SCOPE_ATTRIBUTE_RE.fullmatch(token):
                has_vue_scope = True
                return "[]"
            return "[_]"
        if token.startswith(("'", '"')):
            return "_"
        return re.sub(r"\\.", "_", token, flags=re.DOTALL) if "\\" in token else token

    return _CSS_SELECTOR_TOKEN_RE.sub(mask_literal, selector), has_vue_scope


def _find_matching_brace(text: str, open_idx: int) -> int:
    """找到与 open_idx 处 `{` 配对的 `}`，跳过引号内字符。未闭合返回 -1。"""
    depth = 1
    pos = open_idx + 1
    length = len(text)
    quote: str | None = None
    while pos < length and depth > 0:
        ch = text[pos]
        if ch == "\\":
            pos += 2
            continue
        if quote is not None:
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
    m = re.match(r"@scope\s*\(", header, re.IGNORECASE)
    if not m:
        return False
    for offset, token in _iter_css_header_delimiters(header, m.end() - 1):
        if token == ")":
            roots = _split_top_level_selectors(header[m.end() : offset])
            return all(_selector_is_scoped(root, plugin_id) for root in roots)
    return False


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
            brace = -1
            header_offset = idx
            # 剔除块前的语句型 @-rule（如 @import ...; / @layer base;）
            for offset, token in _iter_css_header_delimiters(block, idx):
                if token == "{":
                    brace = offset
                    break
                if token == ";":
                    header_offset = offset + 1
            if brace == -1:
                break
            close = _find_matching_brace(block, brace)
            if close == -1:
                break
            header_slice = block[header_offset:brace]
            header = header_slice.strip()
            header_start = (
                base_offset
                + header_offset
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
                for raw_sel in _split_top_level_selectors(header):
                    sel = raw_sel.strip()
                    if not sel or _selector_is_scoped(sel, plugin_id):
                        continue

                    selector_code, has_vue_scope = _css_selector_signals(sel)
                    hits_global_root = bool(_GLOBAL_ROOT_RE.search(selector_code))
                    hits_global_atom = bool(_GLOBAL_ATOM_RE.search(selector_code))
                    hits_vue_atom = has_vue_scope and bool(
                        _DESCENDANT_ATOM_RE.search(selector_code)
                    )
                    hits_host_class = any(
                        prefix in selector_code for prefix in _HOST_CLASS_PREFIXES
                    )
                    if (
                        hits_global_root
                        or hits_global_atom
                        or hits_vue_atom
                        or hits_host_class
                    ):
                        vue_only_scope = has_vue_scope and not hits_global_root
                        error = (
                            f"插件样式选择器 `{sel}` 仅使用 Vue 组件作用域，未限定在插件根容器内"
                            if vue_only_scope
                            else f"插件样式选择器 `{sel}` 未限定作用域，会污染 MAS 宿主全局控件样式"
                        )
                        findings.append(
                            Finding(
                                "UI-S03",
                                "UI_GLOBAL_STYLE_LEAK",
                                css_file,
                                line_no,
                                error,
                                f"所有插件样式须嵌套在 `{scope_hint}` 或 `@scope ({scope_hint})` 下，常规控件样式交由 MAS 统一管理",
                                severity="WARN" if vue_only_scope else "BLOCKER",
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

    code_view, top_level_view = _extract_js_scan_views(text)

    # 嵌套 JS 被遮成只留换行的空白。一次跨过整段；若无关键字，也不从每个换行重新扫到段尾。
    esm_match = next(
        (m for m in _ESM_TOP_LEVEL_RE.finditer(top_level_view) if m["esm"]), None
    )
    if esm_match:
        findings.append(
            Finding(
                "UI-S02",
                "UI_PANEL_BUNDLE_CONTRACT",
                js_file,
                _line_of_offset(text, esm_match.start()),
                "Web 面板入口包含顶层 ESM import/export 语法",
                "宿主以 classic `<script>` 加载 panelApi=2 产物，请打包为 IIFE/classic script 并导出 `__AUTO_MAS_PLUGIN_MODULE__`",
                severity="BLOCKER",
                actual=esm_match.group(0).strip(),
                plugin_id=plugin_id,
            )
        )

    if not _has_plugin_module_export(code_view, top_level_view):
        findings.append(
            Finding(
                "UI-S02",
                "UI_PANEL_BUNDLE_CONTRACT",
                js_file,
                1,
                "Web 面板入口未向 `globalThis.__AUTO_MAS_PLUGIN_MODULE__` 导出 Vue 组件",
                "以 IIFE 打包导出顶层 `var __AUTO_MAS_PLUGIN_MODULE__ = ...`，或在脚本中将 Vue 组件赋值给 `globalThis.__AUTO_MAS_PLUGIN_MODULE__`",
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
    checked_rules: set[str] | None = None,
    inapplicable_rules: set[str] | None = None,
) -> list[Finding]:
    """UI-S01..S04：检查 ui/manifest.json 及所有引用的 web JS/CSS 产物。"""
    findings: list[Finding] = []
    if checked_rules is not None:
        checked_rules.add("UI-S01")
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

    has_styles = False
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
            if checked_rules is not None:
                checked_rules.update(("UI-S02", "UI-S04"))
            entry_key = f"{ui_dir}/{entry}"
            findings.extend(
                _audit_panel_js(
                    prefix + entry_key, files[entry_key], plugin_id=plugin_id
                )
            )

        styles = web.get("styles", [])
        has_styles |= bool(styles)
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
                    if checked_rules is not None:
                        checked_rules.update(("UI-S03", "UI-S04"))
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

    if (
        inapplicable_rules is not None
        and not has_styles
        and not any(f.rule == "UI-S01" for f in findings)
    ):
        inapplicable_rules.add("UI-S03")
    return findings
