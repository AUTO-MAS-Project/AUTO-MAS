"""插件标记判定：按目录内标记文件区分本地源码工程与已安装发行包。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from email import message_from_string
from pathlib import Path
from typing import Literal

from .dev_selection import iter_local_project_dirs
from .metadata import parse_plugin_keywords


@dataclass(frozen=True)
class PluginMarker:
    """识别出的插件来源标记，与注册记录的 source 字段一致。"""

    source: Literal["local", "installed"]
    path: Path
    plugin_id: str


def _source_marker(project_dir: Path) -> PluginMarker | None:
    if not (project_dir / "pyproject.toml").is_file():
        return None
    try:
        data = tomllib.loads(
            (project_dir / "pyproject.toml").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    name = project.get("name")
    if not isinstance(name, str):
        return None
    try:
        plugin_id = parse_plugin_keywords(project.get("keywords"), package_name=name)
    except ValueError:
        return None
    if plugin_id is None:
        return None
    return PluginMarker("local", project_dir, plugin_id)


def _installed_marker(dist_info: Path) -> PluginMarker | None:
    if dist_info.suffix != ".dist-info" or not dist_info.is_dir():
        return None
    try:
        metadata = message_from_string(
            (dist_info / "METADATA").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError):
        return None
    name = str(metadata.get("Name") or "")
    if not name:
        return None
    try:
        plugin_id = parse_plugin_keywords(metadata.get("Keywords"), package_name=name)
    except ValueError:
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


def scan_plugin_markers(root: Path) -> list[PluginMarker]:
    """扫描插件根目录：本地源码工程（含 packages/* 子包）与已安装插件 dist-info。"""
    if not root.is_dir():
        return []
    markers: list[PluginMarker] = []
    for project in sorted(iter_local_project_dirs([root])):
        marker = _source_marker(project)
        if marker is not None:
            markers.append(marker)
    for dist_info in sorted(root.glob("*.dist-info")):
        marker = _installed_marker(dist_info)
        if marker is not None:
            markers.append(marker)
    return markers
