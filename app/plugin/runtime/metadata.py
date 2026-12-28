"""发布元数据解析：同文件分产 ``PluginMeta`` / ``PluginRecord``。

身份门禁和 README 多语言声明由市场、发现和只读求解共用。
"""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import json
import re
import string
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.plugin.types import (
    CORE_DISTRIBUTION_NAME,
    CORE_PLUGIN_NAME,
    MARKET_GATE_TAG,
    PLUGIN_ID_PATTERN,
    PLUGIN_ID_TAG_PREFIX,
    PluginState,
)

if TYPE_CHECKING:
    from app.models.config import PluginMeta, PluginRecord

    from .markers import PluginMarker


# README 开头的专用声明同时进入 PyPI 描述和发行包 METADATA 正文。
_I18N_COMMENT = re.compile(r"^\s*<!--\s*auto-mas:i18n\s+(.*?)\s*-->", re.DOTALL)


class _DisplayMetadata(TypedDict):
    display_name_i18n: dict[str, str]
    description_i18n: dict[str, str]
    tags_i18n: dict[str, list[str]]


def _read_readme_i18n(readme: str, *, allow_partial: bool) -> _DisplayMetadata | None:
    """解析 README 专用注释中的三类语言映射，缺失或格式无效时不生成市场声明。"""
    match = _I18N_COMMENT.match(readme)
    if match is None:
        return None
    try:
        declaration = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    if not isinstance(declaration, dict):
        return None

    def text_map(field: str) -> dict[str, str]:
        """读取名称或简介的语言映射，过滤空语言键及非文本条目。"""
        values = declaration.get(field)
        if not isinstance(values, dict):
            return {}
        return {
            locale: value
            for locale, value in values.items()
            if isinstance(locale, str) and locale and isinstance(value, str) and value
        }

    display_name = text_map("display_name_i18n")
    description = text_map("description_i18n")
    raw_tags = declaration.get("tags_i18n")
    if not isinstance(raw_tags, dict):
        raw_tags = {}
    tags = {
        locale: list(values)
        for locale, values in raw_tags.items()
        if isinstance(locale, str)
        and locale
        and isinstance(values, list)
        and all(isinstance(value, str) for value in values)
    }
    if not (display_name or description or tags) or (
        not allow_partial and not (display_name and description and tags)
    ):
        return None
    return {
        "display_name_i18n": display_name,
        "description_i18n": description,
        "tags_i18n": tags,
    }


def distribution_import_name(dist: importlib_metadata.Distribution) -> str:
    """从已安装发行版文件清单推断唯一的顶层导入名。"""
    try:
        files = dist.files
    except Exception:  # noqa: BLE001 - 部分 Distribution 无可读文件清单。
        files = None
    tops: set[str] = set()
    for item in files or ():
        parts = Path(str(item)).parts
        if not parts:
            continue
        top = parts[0]
        if top.endswith((".dist-info", ".data")) or top == "__pycache__":
            continue
        if len(parts) == 1 and top.endswith(".py"):
            top = top[:-3]
        if top:
            tops.add(top)
    if not tops:
        return (dist.name or "").replace("-", "_").lower()
    if len(tops) != 1:
        raise ValueError(f"发行版 top-level 不唯一: {sorted(tops)}")
    return tops.pop()


def parse_plugin_keywords(raw_kw: Any, *, package_name: str) -> str | None:
    """从 Keywords 解析插件身份；缺 auto-mas-plugin 或唯一合法 auto-mas-id 返回 None。"""
    if isinstance(raw_kw, list) and all(isinstance(item, str) for item in raw_kw):
        kw_text = ", ".join(item.strip() for item in raw_kw if item.strip())
    elif isinstance(raw_kw, str) or raw_kw is None:
        kw_text = (raw_kw or "").strip()
    else:
        raise ValueError(f"{package_name}: keywords 必须是字符串或字符串列表")
    if "," in kw_text:
        tokens = [item.strip() for item in kw_text.split(",") if item.strip()]
    else:
        tokens = [item.strip() for item in kw_text.split() if item.strip()]
    if MARKET_GATE_TAG not in tokens:
        return None
    ids = [
        item[len(PLUGIN_ID_TAG_PREFIX) :]
        for item in tokens
        if item.startswith(PLUGIN_ID_TAG_PREFIX)
    ]
    if len(ids) != 1 or not PLUGIN_ID_PATTERN.fullmatch(ids[0]):
        return None
    plugin_name = ids[0]
    if plugin_name.casefold() == CORE_PLUGIN_NAME.casefold() and canonicalize_name(
        package_name
    ) != canonicalize_name(CORE_DISTRIBUTION_NAME):
        return None
    return plugin_name


def license_expression(*candidates: object) -> str:
    """按优先级读取完整的 SPDX 表达式，旧 License 字段可能包含整份协议。"""
    for value in candidates:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not text or len(text.splitlines()) != 1:
            continue
        try:
            return canonicalize_license_expression(text)
        except InvalidLicenseExpression:
            continue
    return ""


def _flatten_metadata(
    meta: Message[Any, Any] | importlib_metadata.PackageMetadata | dict[str, Any],
) -> dict[str, Any]:
    """展平 Name / Version / Summary / Keywords / URLs / Requires-Dist。"""
    if isinstance(meta, dict):
        info = meta.get("info") if isinstance(meta.get("info"), dict) else meta
        assert isinstance(info, dict)
        raw_requires = info.get("requires_dist") or []
        return {
            "name": str(info.get("name") or ""),
            "version": str(info.get("version") or ""),
            "summary": str(info.get("summary") or ""),
            "readme": str(info.get("description") or ""),
            "author": str(info.get("author") or info.get("author_email") or ""),
            "license": license_expression(
                info.get("license_expression"), info.get("license")
            ),
            "raw_kw": info.get("keywords"),
            "raw_urls": info.get("project_urls") or {},
            "requires": (
                [str(item) for item in raw_requires if item]
                if isinstance(raw_requires, list)
                else []
            ),
        }
    description = meta.get("Description")
    if not description and isinstance(meta, Message):
        description = meta.get_payload()
    get_all = getattr(meta, "get_all", None)
    raw_requires = get_all("Requires-Dist") if callable(get_all) else None
    return {
        "name": str(meta.get("Name") or ""),
        "version": str(meta.get("Version") or ""),
        "summary": str(meta.get("Summary") or ""),
        "readme": description if isinstance(description, str) else "",
        "author": str(meta.get("Author") or meta.get("Author-email") or ""),
        "license": license_expression(
            meta.get("License-Expression"), meta.get("License")
        ),
        "raw_kw": meta.get("Keywords"),
        "raw_urls": (get_all("Project-URL") if callable(get_all) else None) or [],
        "requires": (
            [str(item) for item in raw_requires if item]
            if isinstance(raw_requires, list)
            else []
        ),
    }


def _metadata_view(
    flat: dict[str, Any],
    *,
    plugin_id: str,
    allow_partial_display: bool,
) -> dict[str, Any]:
    """在已确定插件身份的前提下组装统一中间视图。"""
    # Project-URL 标签按 PyPA 规范移除 ASCII 标点、空白后转小写，三种来源共用。
    urls: dict[str, str] = {}
    removal = str.maketrans("", "", string.punctuation + string.whitespace)
    raw_urls = flat["raw_urls"]
    if isinstance(raw_urls, dict):
        for label, url in raw_urls.items():
            if label and url:
                urls[str(label).translate(removal).lower()] = str(url).strip()
    else:
        items = (
            [str(item) for item in raw_urls]
            if isinstance(raw_urls, list)
            else ([str(raw_urls)] if raw_urls else [])
        )
        for item in items:
            if "," in item:
                label, url = item.split(",", 1)
                urls[label.translate(removal).lower()] = url.strip()
    docs_url = next(
        (str(urls[key]) for key in ("documentation", "docs") if urls.get(key)),
        "",
    )
    homepage = next(
        (str(urls[key]) for key in ("homepage", "home") if urls.get(key)),
        "",
    )
    return {
        "package_name": flat["name"],
        "plugin_name": plugin_id,
        "version": flat["version"],
        "summary": flat["summary"],
        "docs_url": docs_url,
        "homepage": homepage,
        "repository": next(
            (
                urls[key]
                for key in ("repository", "source", "sourcecode", "github")
                if urls.get(key)
            ),
            "",
        ),
        "requires_dist": flat["requires"],
        "display_metadata": _read_readme_i18n(
            flat["readme"], allow_partial=allow_partial_display
        ),
        "author": flat["author"],
        "license": flat["license"],
    }


def read_plugin_metadata(
    meta: Message[Any, Any] | importlib_metadata.PackageMetadata | dict[str, Any],
    *,
    allow_partial_display: bool = False,
) -> dict[str, Any] | None:
    """统一中间视图；未通过关键词门禁返回 None。供 meta / record 两路复用。"""
    flat = _flatten_metadata(meta)
    plugin_id = parse_plugin_keywords(flat["raw_kw"], package_name=flat["name"])
    if plugin_id is None:
        return None
    return _metadata_view(
        flat,
        plugin_id=plugin_id,
        allow_partial_display=allow_partial_display,
    )


def parse_to_plugin_meta(
    meta: Message[Any, Any] | importlib_metadata.PackageMetadata | dict[str, Any],
) -> PluginMeta | None:
    """索引/METADATA → 未激活 ``PluginMeta``；缺展示 i18n 注解则丢弃。"""
    view = read_plugin_metadata(meta)
    if view is None:
        return None

    from app.models.config import PluginMeta

    display = view["display_metadata"]
    if display is None:
        return None
    return PluginMeta.build(
        info={
            "package_name": view["package_name"],
            "plugin_name": view["plugin_name"],
            "version": view["version"],
            "docs_url": view["docs_url"],
            "homepage": view["homepage"],
            "repository": view["repository"],
            "author": view["author"],
            "license": view["license"],
            "requires_dist": list(view["requires_dist"]),
            # 配置更新只提交显式字段；切换到发行源时清除先前的数据站日志。
            "changelog": [],
            **display,
        }
    )


def _record_display_metadata(view: dict[str, Any]) -> _DisplayMetadata:
    """本地与安装记录复用 README 声明，缺失时按标准简介和插件身份展示。"""
    display = view["display_metadata"]
    if display is not None:
        return display
    return {
        "display_name_i18n": {"en": str(view["plugin_name"])},
        "description_i18n": {"en": str(view["summary"])},
        "tags_i18n": {},
    }


def parse_to_plugin_record(
    meta: Message[Any, Any] | importlib_metadata.PackageMetadata | dict[str, Any],
    *,
    import_name: str,
    marker: PluginMarker,
) -> PluginRecord:
    """按最新目录标记 → 未激活记录，并保留可用的 README 展示声明。"""
    from app.models.config import PluginRecord

    view = _metadata_view(
        _flatten_metadata(meta),
        plugin_id=marker.plugin_id,
        allow_partial_display=False,
    )
    plugin_name = str(view["plugin_name"])
    source = marker.source
    return PluginRecord.build(
        info={
            "plugin_name": plugin_name,
            "package_name": view["package_name"],
            "version": view["version"],
            "docs_url": view["docs_url"],
            "import_name": import_name,
            "homepage": view["homepage"],
            "repository": view["repository"],
            "author": view["author"],
            "license": view["license"],
            "requires_dist": view["requires_dist"],
            **_record_display_metadata(view),
            "source": source,
            "is_local": source == "local",
            "is_core": plugin_name == CORE_PLUGIN_NAME,
            "enabled": plugin_name == CORE_PLUGIN_NAME,
            "state": PluginState.UNLOADED,
        }
    )


def validate_install_metadata(
    metadata: Message[Any, Any] | importlib_metadata.PackageMetadata | dict[str, Any],
    *,
    package_name: str,
    plugin_name: str,
    version: str = "",
) -> str:
    """安装前后核对发行包、插件身份、版本和有效 SDK 依赖，返回确认的发行版本。"""
    from app.plugin.errors import PluginPrecheckError

    view = read_plugin_metadata(metadata)
    if (
        view is None
        or canonicalize_name(view["package_name"]) != canonicalize_name(package_name)
        or view["plugin_name"] != plugin_name
        or view["plugin_name"] == CORE_PLUGIN_NAME
    ):
        raise PluginPrecheckError("发行元数据与安装目标的包名或插件身份不一致")
    actual = Version(view["version"])
    if version and actual != Version(version):
        raise PluginPrecheckError("发行元数据与安装目标的版本不一致")
    dependencies = [Requirement(item) for item in view["requires_dist"]]
    if not any(
        canonicalize_name(item.name) == canonicalize_name(CORE_DISTRIBUTION_NAME)
        and (item.marker is None or item.marker.evaluate())
        for item in dependencies
    ):
        raise PluginPrecheckError("插件发行包未声明有效的 SDK 依赖")
    return str(actual)


__all__ = [
    "parse_plugin_keywords",
    "parse_to_plugin_meta",
    "parse_to_plugin_record",
    "validate_install_metadata",
]
