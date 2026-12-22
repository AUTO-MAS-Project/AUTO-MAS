"""Select GitHub build artifacts for CNB Release without any network dependencies."""

from collections.abc import Iterator
from pathlib import Path

DEFAULT_ASSET_GLOB = "AUTO-MAS-*-x64.zip"


def release_assets(directory: Path) -> Iterator[Path]:
    """旧包保持不变；已核验安装包的同名发布清单与 ZIP 一起上传。"""
    for archive in directory.rglob(DEFAULT_ASSET_GLOB):
        if archive.is_file():
            yield archive
            manifest = archive.with_suffix(".zip.json")
            if archive.name.startswith("AUTO-MAS-Setup-") and manifest.is_file():
                yield manifest
