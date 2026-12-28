"""插件标记判定：按目录内标记文件区分本地源码工程与已安装发行包。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from email import message_from_string
from pathlib import Path
from typing import Literal

from app.utils import get_logger

from .metadata import parse_plugin_keywords

logger = get_logger("插件标记")


@dataclass(frozen=True)
class PluginMarker:
    """识别出的插件来源标记，与注册记录的 source 字段一致。"""

    source: Literal["local", "installed"]
    path: Path
    plugin_id: str


def _source_marker(project_dir: Path) -> PluginMarker | None:
    pyproject = project_dir / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except ValueError as exc:
        logger.warning(f"本地插件标记解析失败，已跳过 {pyproject}: {exc}")
        return None
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    name = project.get("name")
    if not isinstance(name, str):
        return None
    try:
        plugin_id = parse_plugin_keywords(project.get("keywords"), package_name=name)
    except ValueError as exc:
        logger.warning(f"本地插件 keywords 无效，已跳过 {project_dir}: {exc}")
        return None
    if plugin_id is None:
        return None
    return PluginMarker("local", project_dir, plugin_id)


def _installed_marker(dist_info: Path) -> PluginMarker | None:
    if dist_info.suffix != ".dist-info" or not dist_info.is_dir():
        return None
    metadata_path = dist_info / "METADATA"
    if not metadata_path.is_file():
        return None
    try:
        metadata = message_from_string(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        logger.warning(f"已安装插件标记读取失败，已跳过 {metadata_path}: {exc}")
        return None
    name = str(metadata.get("Name") or "")
    if not name:
        return None
    try:
        plugin_id = parse_plugin_keywords(metadata.get("Keywords"), package_name=name)
    except ValueError as exc:
        logger.warning(f"已安装插件 keywords 无效，已跳过 {dist_info}: {exc}")
        return None
    if plugin_id is None:
        return None
    return PluginMarker("installed", dist_info, plugin_id)


def detect_plugin_marker(path: Path) -> PluginMarker | None:
    """判断单个目录是源码工程（有 pyproject.toml）还是发行包（*.dist-info）。"""
    if not path.is_dir():
        return None
    if (path / "pyproject.toml").is_file():
        return _source_marker(path)
    if path.name.endswith(".dist-info"):
        return _installed_marker(path)
    return None
