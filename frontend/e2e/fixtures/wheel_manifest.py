"""从实际配套 wheel 读取验收清单，不导入插件代码。"""

import hashlib
import re
from email.parser import Parser
from pathlib import Path
from zipfile import ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def read_wheel_manifest(
    sources: dict[str, Path], *, required_packages: Path | None = None
) -> list[dict[str, str | None]]:
    """完整批次拒绝缺包；插件按声明 ID 验收，普通依赖库仅参与安装。"""
    if required_packages is not None:
        required = {
            canonicalize_name(Requirement(line).name)
            for raw in required_packages.read_text(encoding="utf-8").splitlines()
            if (line := raw.split("#", 1)[0].strip())
        }
        if missing := required - sources.keys():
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
        if canonicalize_name(metadata["Name"]) != package:
            raise ValueError(f"wheel 发行名与文件名不一致：{wheel.name}")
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
        manifest.append(
            {
                "package": package,
                "version": metadata["Version"],
                "plugin_id": plugin_id,
                "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            }
        )
    return manifest
