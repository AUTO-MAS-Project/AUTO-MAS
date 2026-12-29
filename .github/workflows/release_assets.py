"""Select GitHub build artifacts for CNB Release without any network dependencies."""

from collections.abc import Iterator
from pathlib import Path

DEFAULT_ASSET_GLOB = "AUTO-MAS-*-x64.zip"


def release_assets(directory: Path) -> Iterator[Path]:
    """保留原有安装包与便携包，额外同步本次构建的独立 OTA 产物。"""
    for archive in directory.rglob(DEFAULT_ASSET_GLOB):
        if archive.is_file():
            yield archive
            manifest = archive.with_suffix(".zip.json")
            if archive.name.startswith("AUTO-MAS-Setup-") and manifest.is_file():
                yield manifest
    for pattern in ("AUTO-MAS-*-x64.maspkg", "AUTO-MAS-Update-Manifest-*-x64.json"):
        for asset in (directory / "ota").glob(pattern):
            if asset.is_file():
                yield asset
