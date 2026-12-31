"""Wheel fixtures with a PEP 427 file manifest."""

import base64
import csv
import hashlib
import io
from pathlib import Path
from zipfile import ZipFile


def write_record(wheel: ZipFile, dist_info: str) -> None:
    record = f"{dist_info}/RECORD"
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    for member in wheel.infolist():
        if member.is_dir():
            continue
        data = wheel.read(member)
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
        writer.writerow(
            (member.filename, f"sha256={digest.decode('ascii')}", len(data))
        )
    writer.writerow((record, "", ""))
    wheel.writestr(record, output.getvalue())


def library_wheel(
    root: Path,
    *,
    tag: str = "py3-none-any",
    files: dict[str, str] | None = None,
    record: bytes | None = None,
) -> Path:
    info = "sample_lib-1.0.dist-info"
    path = root / f"sample_lib-1.0-{tag}.whl"
    with ZipFile(path, "w") as wheel:
        wheel.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: sample-lib\nVersion: 1.0\n"
            "Keywords: auto-mas-library\nRequires-Dist: auto-mas-core>=0.1.0\n",
        )
        wheel.writestr(
            f"{info}/WHEEL", f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n"
        )
        for name, data in (
            {"sample_lib/__init__.py": ""} if files is None else files
        ).items():
            wheel.writestr(name, data)
        if record is None:
            write_record(wheel, info)
        else:
            wheel.writestr(f"{info}/RECORD", record)
    return path


def probe_plugin_wheel(root: Path, sdk: str) -> Path:
    """无需真实业务插件的发行物，保留发现与启用所需的完整 SDK 声明。"""
    wheel = root / "e2e_probe_adapter-1.0.0-py3-none-any.whl"
    info = "e2e_probe_adapter-1.0.0.dist-info"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            "e2e_probe_adapter/__init__.py",
            "from auto_mas_core import BasePlugin\n"
            "class Plugin(BasePlugin):\n    pass\nPLUGIN = Plugin\n",
        )
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: e2e-probe-adapter\nVersion: 1.0.0\n"
            "Keywords: auto-mas-plugin,auto-mas-id:e2e_probe_adapter\n"
            f"Requires-Python: >=3.12\nRequires-Dist: auto-mas-core=={sdk}\n\n"
            '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"probe"},'
            '"description_i18n":{"zh-CN":"probe"},"tags_i18n":{"zh-CN":["probe"]}} -->\n',
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        archive.writestr(f"{info}/top_level.txt", "e2e_probe_adapter\n")
        write_record(archive, info)
    return wheel
