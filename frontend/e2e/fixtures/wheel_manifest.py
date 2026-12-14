"""从实际配套 wheel 读取验收清单，不导入插件代码。"""

import hashlib
import re
import tomllib
from email.parser import Parser
from pathlib import Path
from zipfile import ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

REQUIRED_PACKAGES = (
    Path(__file__).resolve().parents[3] / "tests/plugin_acceptance/packages.toml"
)


def read_wheel_manifest(
    sources: dict[str, Path],
    *,
    required_packages: Path | None = None,
    sdk_version: str | None = None,
) -> list[dict[str, str | None]]:
    """完整批次按清单核对包的身份，普通依赖库仅参与安装。"""
    plugins: dict[str, str] = {}
    libraries: set[str] = set()
    if required_packages is not None:
        if not sdk_version:
            raise ValueError("完整批次必须指定宿主 SDK 版本")
        with required_packages.open("rb") as file:
            inventory = tomllib.load(file)
        plugins = {
            canonicalize_name(name): expected_id
            for name, expected_id in inventory["plugins"].items()
        }
        libraries = {canonicalize_name(name) for name in inventory["libraries"]}
        if missing := (plugins.keys() | libraries) - sources.keys():
            raise ValueError(f"配套 wheel 缺少维护包：{', '.join(sorted(missing))}")
    manifest = []
    plugin_ids = set()
    for package, wheel in sources.items():
        with ZipFile(wheel) as archive:
            paths = [
                name
                for name in archive.namelist()
                if name.endswith(".dist-info/METADATA")
            ]
            if len(paths) != 1:
                raise ValueError(f"wheel 必须包含唯一 METADATA：{wheel.name}")
            metadata = Parser().parsestr(archive.read(paths[0]).decode("utf-8"))
        wheel_name, wheel_version, _, _ = parse_wheel_filename(wheel.name)
        if wheel_name != package or canonicalize_name(metadata["Name"]) != package:
            raise ValueError(f"wheel 发行名与文件名不一致：{wheel.name}")
        if Version(metadata["Version"]) != wheel_version:
            raise ValueError(f"wheel 版本与文件名不一致：{wheel.name}")
        keywords = re.split(r"[,\s]+", metadata.get("Keywords", ""))
        ids = [
            key.removeprefix("auto-mas-id:")
            for key in keywords
            if key.startswith("auto-mas-id:")
        ]
        plugin_id = None
        if "auto-mas-plugin" in keywords:
            if len(ids) != 1 or not ids[0] or ids[0] in plugin_ids:
                raise ValueError(f"插件 ID 缺失或重复：{wheel.name}")
            plugin_id = ids[0]
            plugin_ids.add(plugin_id)
        elif ids:
            raise ValueError(f"声明了插件 ID 但缺少 auto-mas-plugin 标识：{wheel.name}")
        if package in plugins and plugin_id != plugins[package]:
            raise ValueError(
                f"{wheel.name} 应声明插件 ID {plugins[package]}，实际为 {plugin_id or '未声明插件'}"
            )
        if package in libraries and plugin_id is not None:
            raise ValueError(f"{wheel.name} 应为共享库，却声明了插件 ID {plugin_id}")
        if sdk_version is not None:
            requirements = [
                req
                for value in metadata.get_all("Requires-Dist", [])
                if canonicalize_name((req := Requirement(value)).name)
                == "auto-mas-core"
            ]
            if plugin_id and (
                len(requirements) != 1
                or requirements[0].marker is not None
                or str(requirements[0].specifier) != f"=={sdk_version}"
            ):
                raise ValueError(
                    f"{wheel.name} 必须精确依赖 auto-mas-core=={sdk_version}"
                )
            if not plugin_id and any(
                not req.specifier.contains(sdk_version, prereleases=True)
                for req in requirements
            ):
                raise ValueError(f"{wheel.name} 不兼容 auto-mas-core=={sdk_version}")
        manifest.append(
            {
                "package": package,
                "version": metadata["Version"],
                "plugin_id": plugin_id,
                "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            }
        )
    return manifest
