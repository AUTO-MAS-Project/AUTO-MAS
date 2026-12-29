"""从已签名的 Windows 应用产出纯载荷和同一通道前两版的增量包。"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from changelog import PRE_RELEASE_PATTERN
from packaging.version import Version

REPOSITORY = "AUTO-MAS-Project/AUTO-MAS"
# Mirror 酱每个 RID 的同版本、同平台只能上传一个文件，顺序与清单的 deltas 一致。
PLATFORMS = [("windows", "x64"), ("windows", ""), ("", "x64")]


def baselines(
    releases: list[dict[str, Any]], target: str
) -> Iterator[tuple[str, str, str]]:
    """先取版本窗口再找资产，不因缺包跨到第三版或误用另一个通道。"""
    current = Version(target)
    previous = {}
    for release in releases:
        tag = release["tag_name"]
        match = PRE_RELEASE_PATTERN.fullmatch(tag)
        if release["draft"] or not match or match[4] not in (None, "beta"):
            continue
        key = Version(tag)
        if (
            key < current
            and release["prerelease"] == key.is_prerelease == current.is_prerelease
        ):
            previous[key] = release
    for key in sorted(previous, reverse=True)[:2]:
        release = previous[key]
        tag = release["tag_name"]
        assets = {a["name"]: a for a in release["assets"]}
        # 过渡期尚无纯载荷的旧版使用同一份 win-unpacked 生成的便携包。
        for name in (f"AUTO-MAS-Full-{tag}-x64.maspkg", f"AUTO-MAS-{tag}-x64.zip"):
            digest = assets.get(name, {}).get("digest")
            if not digest:  # 早期 Release 可能没有可核验的摘要。
                continue
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
                raise ValueError(f"基线资产的 GitHub SHA-256 无效：{name}")
            yield tag, name, digest.removeprefix("sha256:")
            break
        else:
            print(f"::warning::{tag} 没有可核验的基线，使用全量更新")


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack_base(packer: Path, asset: Path, checksum: str, base: Path) -> None:
    if sha256(asset) != checksum:
        raise ValueError(f"基线 SHA-256 不匹配：{asset.name}")
    if asset.suffix == ".zip":
        with zipfile.ZipFile(asset) as archive:
            archive.extractall(base)
    else:
        subprocess.run([packer, "--extract", asset, "--output", base], check=True)
    if not (base / "AUTO-MAS.exe").is_file():
        raise ValueError(f"基线不是 Windows 应用：{asset.name}")


def check_packages(
    manifest: Path,
    tag: str,
    bases: list[str],
    mirror_rid: str,
    min_updater_version: str,
) -> list[dict[str, str]]:
    """发布前逐项核对实际交付物，同时生成 Mirror 酱上传矩阵。"""
    data = json.loads(manifest.read_text(encoding="utf8"))
    if (
        data["version"] != tag
        or data["minUpdaterVersion"] != min_updater_version
        or data.get("mirrorChyanRid", "") != mirror_rid
        or [d["fromVersion"] for d in data["deltas"]] != bases
    ):
        raise ValueError("更新清单与本次发版不一致")
    packages = []
    names = [f"AUTO-MAS-Full-{tag}-x64.maspkg"]
    names.extend(f"AUTO-MAS-Delta-{old}-to-{tag}-x64.maspkg" for old in bases)
    for i, item in enumerate([data["full"], *data["deltas"]]):
        file = manifest.parent / names[i]
        if (
            item["asset"] != file.name
            or item["size"] != file.stat().st_size
            or item["sha256"] != sha256(file)
        ):
            raise ValueError(f"更新包与清单不一致：{file.name}")
        system, arch = PLATFORMS[i]
        packages.append(
            {"asset": file.name, "os": system, "arch": arch, "sha256": item["sha256"]}
        )
    return packages


def build(
    packer: Path,
    source: Path,
    output: Path,
    version: str,
    min_updater_version: str,
    mirror_rid: str,
    updater: Path,
) -> None:
    match = PRE_RELEASE_PATTERN.fullmatch(version)
    if not match or match[4] not in (None, "beta"):
        raise ValueError(f"无效的应用版本 {version}")
    if mirror_rid and (
        not re.fullmatch(r"[a-zA-Z0-9_-]{3,64}", mirror_rid)
        or mirror_rid.upper() == "AUTO_MAS"
    ):
        raise ValueError("纯载荷需要独立的 Mirror 酱资源，不能占用旧版安装包")
    output.mkdir()
    full = output / f"AUTO-MAS-Full-{version}-x64.maspkg"
    manifest = output / f"AUTO-MAS-Update-Manifest-{version}-x64.json"
    pack = [packer, "--source", source, "--version", version, "--zstd-level", "19"]
    subprocess.run([*pack, "--output", full], check=True)
    index = [
        packer,
        "--update-manifest",
        manifest,
        "--version",
        version,
        "--min-updater-version",
        min_updater_version,
        "--full",
        full,
    ]
    if mirror_rid:
        index.extend(["--mirror-rid", mirror_rid])
    pages = json.loads(
        subprocess.check_output(
            [
                "gh",
                "api",
                "--paginate",
                "--slurp",
                f"repos/{REPOSITORY}/releases?per_page=100",
            ]
        )
    )
    bases = []
    for tag, name, checksum in baselines([r for page in pages for r in page], version):
        with tempfile.TemporaryDirectory(prefix="mas-base-") as temp:
            subprocess.run(
                [
                    "gh",
                    "release",
                    "download",
                    tag,
                    "-R",
                    REPOSITORY,
                    "-p",
                    name,
                    "-D",
                    temp,
                ],
                check=True,
            )
            base = Path(temp) / "app"
            unpack_base(
                packer=packer, asset=Path(temp) / name, checksum=checksum, base=base
            )
            release = base / "resources/preset/release.json"
            if (
                release.is_file()
                and json.loads(release.read_text(encoding="utf8"))["appVersion"] != tag
            ):
                raise ValueError(f"基线预置与发行标签不匹配：{name}")
            delta = output / f"AUTO-MAS-Delta-{tag}-to-{version}-x64.maspkg"
            subprocess.run(
                [*pack, "--output", delta, "--base", base, "--base-version", tag],
                check=True,
            )
            bases.append(tag)
            index.extend(["--delta", delta])
    subprocess.run(index, check=True)
    packages = check_packages(
        manifest=manifest,
        tag=version,
        bases=bases,
        mirror_rid=mirror_rid,
        min_updater_version=min_updater_version,
    )
    # 发行工作流已核验独立更新器的签名和版本。只绑定其身份，载荷中不存放更新器。
    data = json.loads(manifest.read_text(encoding="utf8"))
    data["updater"] = {
        "updaterVersion": min_updater_version,
        "asset": updater.name,
        "size": updater.stat().st_size,
        "sha256": sha256(updater),
    }
    manifest.write_text(json.dumps(data, indent=2), encoding="utf8")
    if path := os.getenv("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf8") as stream:
            print("packages=" + json.dumps(packages), file=stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packer", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--min-updater-version", required=True)
    parser.add_argument("--mirror-rid", default="")
    parser.add_argument("--updater", required=True, type=Path)
    build(**vars(parser.parse_args()))
