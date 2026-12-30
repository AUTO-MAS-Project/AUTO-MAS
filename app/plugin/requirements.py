"""宿主插件预检、求解输入与静态合规共用的 PEP 508 工具与合成 SDK wheel 构造。"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet

from app.plugin.types import CORE_DISTRIBUTION_NAME


def without_yanked_pin_exemption(specifiers: SpecifierSet) -> SpecifierSet:
    """保留等值约束，避免 uv 把精确 pin 当作允许选择已撤回版本。"""
    clauses: list[str] = []
    for specifier in specifiers:
        if specifier.operator == "==" and not specifier.version.endswith(".*"):
            clauses.extend((f">={specifier.version}", f"<={specifier.version}"))
        else:
            clauses.append(str(specifier))
    return SpecifierSet(",".join(clauses), prereleases=specifiers.prereleases)


def active_requirements(
    requirements: Iterable[str],
    marker_env: Mapping[str, str],
) -> Iterable[Requirement]:
    """返回在给定 PEP 508 marker 环境下生效的依赖声明，跳过无法解析的条目。"""
    env = dict(marker_env)
    for raw in requirements:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        if req.marker is None or req.marker.evaluate(env):
            yield req


def write_core_metadata_wheel(
    directory: Path,
    version: str,
    dependencies: Sequence[str] = (),
) -> Path:
    """生成仅携带目标 auto-mas-core 版本与依赖声明的合成纯元数据 wheel。

    供联合依赖求解与隔离安装校验绑定唯一宿主 SDK 版本；包含完整 sha256 RECORD，
    无任何宿主运行时导入或全局状态副作用。
    """
    safe = CORE_DISTRIBUTION_NAME.replace("-", "_")
    info = f"{safe}-{version}.dist-info"
    path = directory / f"{safe}-{version}-py3-none-any.whl"
    with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
        wheel.writestr(
            f"{info}/METADATA",
            "\n".join(
                [
                    "Metadata-Version: 2.1",
                    f"Name: {CORE_DISTRIBUTION_NAME}",
                    f"Version: {version}",
                    "Summary: Bundled AUTO-MAS SDK dependency contract",
                    *(f"Requires-Dist: {Requirement(dep)}" for dep in dependencies),
                    "",
                    "",
                ]
            ),
        )
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: auto-mas\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        record = f"{info}/RECORD"
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        for name in wheel.namelist():
            data = wheel.read(name)
            writer.writerow(
                (
                    name,
                    "sha256="
                    + base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                    .decode("ascii")
                    .rstrip("="),
                    len(data),
                )
            )
        writer.writerow((record, "", ""))
        wheel.writestr(record, output.getvalue())
    return path
