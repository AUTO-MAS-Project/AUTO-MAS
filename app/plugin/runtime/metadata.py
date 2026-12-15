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
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.plugin.errors import PluginPrecheckError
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


def read_plugin_metadata(
    meta: Message[Any, Any] | importlib_metadata.PackageMetadata | dict[str, Any],
    *,
    allow_partial_display: bool = False,
) -> dict[str, Any] | None:
    """统一中间视图；门禁失败返回 None。供 meta / record 两路复用。"""
    # ── 展平 Name / Version / Summary / Keywords / URLs / Requires-Dist ──
    if isinstance(meta, dict):
        info = meta.get("info") if isinstance(meta.get("info"), dict) else meta
        assert isinstance(info, dict)
        name = str(info.get("name") or "")
        version = str(info.get("version") or "")
        summary = str(info.get("summary") or "")
        readme = str(info.get("description") or "")
        author = str(info.get("author") or info.get("author_email") or "")
        license_text = str(info.get("license_expression") or info.get("license") or "")
        raw_kw = info.get("keywords")
        raw_urls: object = info.get("project_urls") or {}
        raw_requires = info.get("requires_dist") or []
        requires = (
            [str(item) for item in raw_requires if item]
            if isinstance(raw_requires, list)
            else []
        )
    else:
        name = str(meta.get("Name") or "")
        version = str(meta.get("Version") or "")
        summary = str(meta.get("Summary") or "")
        description = meta.get("Description")
        if not description and isinstance(meta, Message):
            description = meta.get_payload()
        readme = description if isinstance(description, str) else ""
        author = str(meta.get("Author") or meta.get("Author-email") or "")
        license_text = str(meta.get("License-Expression") or meta.get("License") or "")
        raw_kw = meta.get("Keywords")
        get_all = getattr(meta, "get_all", None)
        raw_urls = (get_all("Project-URL") if callable(get_all) else None) or []
        raw_requires = get_all("Requires-Dist") if callable(get_all) else None
        requires = (
            [str(item) for item in raw_requires if item]
            if isinstance(raw_requires, list)
            else []
        )

    # Keywords 只承载普通关键词与插件身份门禁，不再编码语言映射。
    if isinstance(raw_kw, list) and all(isinstance(item, str) for item in raw_kw):
        kw_text = ", ".join(item.strip() for item in raw_kw if item.strip())
    elif isinstance(raw_kw, str) or raw_kw is None:
        kw_text = (raw_kw or "").strip()
    else:
        raise ValueError(f"{name}: keywords 必须是字符串或字符串列表")
    if "," in kw_text:
        tokens = [item.strip() for item in kw_text.split(",") if item.strip()]
    else:
        tokens = [item.strip() for item in kw_text.split() if item.strip()]

    # ── 门禁：auto-mas-plugin + 唯一合法 auto-mas-id: ──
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
        name
    ) != canonicalize_name(CORE_DISTRIBUTION_NAME):
        return None

    # Project-URL 标签按 PyPA 规范移除 ASCII 标点、空白后转小写，三种来源共用。
    urls: dict[str, str] = {}
    removal = str.maketrans("", "", string.punctuation + string.whitespace)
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
        "package_name": name,
        "plugin_name": plugin_name,
        "version": version,
        "summary": summary,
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
        "requires_dist": requires,
        "display_metadata": _read_readme_i18n(
            readme, allow_partial=allow_partial_display
        ),
        "author": author,
        "license": license_text,
    }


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
    source: Literal["installed", "local"],
) -> PluginRecord | None:
    """发行版/本地 METADATA → 未激活记录，并保留可用的 README 展示声明。"""
    from app.models.config import PluginRecord

    view = read_plugin_metadata(meta)
    if view is None:
        return None
    plugin_name = str(view["plugin_name"])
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
    record = parse_to_plugin_record(metadata, import_name="", source="installed")
    if (
        record is None
        or canonicalize_name(record.info.package_name)
        != canonicalize_name(package_name)
        or record.info.plugin_name != plugin_name
        or record.info.is_core
    ):
        raise PluginPrecheckError("发行元数据与安装目标的包名或插件身份不一致")
    actual = Version(record.info.version)
    if version and actual != Version(version):
        raise PluginPrecheckError("发行元数据与安装目标的版本不一致")
    dependencies = [Requirement(item) for item in record.info.requires_dist]
    if not any(
        canonicalize_name(item.name) == canonicalize_name(CORE_DISTRIBUTION_NAME)
        and (item.marker is None or item.marker.evaluate())
        for item in dependencies
    ):
        raise PluginPrecheckError("插件发行包未声明有效的 SDK 依赖")
    return str(actual)


def local_plugin_sdk_mismatch(record: PluginRecord) -> str | None:
    """本地插件生效的 SDK 依赖不兼容当前宿主时返回原因；未声明时放行。"""
    import platform as std_platform

    from app.plugin.runtime.core_version import current_core_version
    from app.plugin.runtime.solver_input import (
        build_marker_environment,
        normalize_platform,
        normalize_python_version,
    )

    host_version = Version(current_core_version())
    marker_env = build_marker_environment(
        normalize_python_version(std_platform.python_version()),
        normalize_platform(None),
    )
    for raw in record.info.requires_dist:
        try:
            requirement = Requirement(raw)
        except InvalidRequirement:
            continue
        if canonicalize_name(requirement.name) != canonicalize_name(
            CORE_DISTRIBUTION_NAME
        ):
            continue
        if requirement.marker is not None and not requirement.marker.evaluate(
            marker_env
        ):
            continue
        if requirement.specifier and not requirement.specifier.contains(
            host_version, prereleases=True
        ):
            return f"SDK 依赖 {requirement} 与当前 SDK {host_version} 不兼容"
    return None


__all__ = [
    "local_plugin_sdk_mismatch",
    "parse_to_plugin_meta",
    "parse_to_plugin_record",
    "validate_install_metadata",
]
