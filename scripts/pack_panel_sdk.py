#!/usr/bin/env python3
"""将指定 SDK 提交中的 docs/plugin/panel-sdk.d.ts 打包为纯类型 npm 包目录。"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

SDK_TAG_PREFIX = "sdk/v"
_PEP440_RE = re.compile(
    r"^(?P<release>\d+\.\d+\.\d+)"
    r"(?:(?P<pre_l>a|b|rc)(?P<pre_n>\d+))?"
    r"(?:\.dev(?P<dev>\d+))?$"
)
_PRE_LABELS = {"a": "alpha", "b": "beta", "rc": "rc"}
_PKG_NAME_RE = re.compile(r"^(?:@[a-z0-9-~][a-z0-9-._~]*/)?[a-z0-9-~][a-z0-9-._~]*$")

DEFAULT_PACKAGE_NAME = "@auto-mas/panel-sdk"
REPO_URL = "git+https://github.com/AUTO-MAS-Project/AUTO-MAS.git"
HOMEPAGE_URL = "https://doc.auto-mas.top/developer/"
PANEL_SDK_REL = Path("docs/plugin/panel-sdk.d.ts")


def pep440_to_semver(version: str) -> str:
    """将 AUTO-MAS 的 PEP 440 SDK 版本号转为等序 npm semver。

    示例：
      5.10.0        -> 5.10.0
      5.10.0b4      -> 5.10.0-beta.4
      5.10.0b2.dev7 -> 5.10.0-beta.2.dev.7
      5.10.0.dev3   -> 5.10.0-dev.3
    """
    match = _PEP440_RE.fullmatch(version.strip())
    if match is None:
        raise ValueError(f"不支持的 SDK 版本格式：{version!r}")
    prerelease: list[str] = []
    if match.group("pre_l"):
        prerelease.extend([_PRE_LABELS[match.group("pre_l")], match.group("pre_n")])
    if match.group("dev"):
        prerelease.extend(["dev", match.group("dev")])
    release = match.group("release")
    return f"{release}-{'.'.join(prerelease)}" if prerelease else release


def tag_to_semver(tag: str) -> tuple[str, str]:
    """从 sdk/v* 标签提取 (pep440_version, semver_version)。"""
    cleaned = tag.strip()
    if cleaned.startswith("refs/tags/"):
        cleaned = cleaned.removeprefix("refs/tags/")
    if not cleaned.startswith(SDK_TAG_PREFIX):
        raise ValueError(f"SDK 标签必须以 {SDK_TAG_PREFIX!r} 开头：{tag!r}")
    pep440 = cleaned.removeprefix(SDK_TAG_PREFIX)
    return pep440, pep440_to_semver(pep440)


def pack_panel_sdk(
    *,
    tag: str,
    source: Path,
    out: Path,
    package_name: str = DEFAULT_PACKAGE_NAME,
) -> dict[str, str]:
    """生成可直接执行 npm publish 的纯类型包目录。"""
    if not _PKG_NAME_RE.fullmatch(package_name):
        raise ValueError(f"非法的 npm 包名：{package_name!r}")
    pep440, semver = tag_to_semver(tag)
    dts_src = source / PANEL_SDK_REL
    if not dts_src.is_file():
        raise FileNotFoundError(f"未找到类型真源文件：{dts_src}")

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    shutil.copyfile(dts_src, out / "index.d.ts")

    files = ["index.d.ts", "README.md"]
    license_src = source / "LICENSE"
    if license_src.is_file():
        shutil.copyfile(license_src, out / "LICENSE")
        files.append("LICENSE")

    manifest = {
        "name": package_name,
        "version": semver,
        "description": "TypeScript declarations for AUTO-MAS panelApi v2 plugins (generated from docs/plugin/panel-sdk.d.ts).",
        "types": "./index.d.ts",
        "exports": {
            ".": {
                "types": "./index.d.ts",
            }
        },
        "files": files,
        "license": "AGPL-3.0-or-later",
        "repository": {
            "type": "git",
            "url": REPO_URL,
        },
        "homepage": HOMEPAGE_URL,
        "publishConfig": {
            "access": "public",
        },
        "autoMasSdk": {
            "tag": f"{SDK_TAG_PREFIX}{pep440}",
            "coreVersion": pep440,
        },
    }
    (out / "package.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    readme = (
        f"# {package_name}\n\n"
        f"AUTO-MAS `panelApi: 2` 插件前端纯 TypeScript 类型定义包，对应宿主 SDK `{SDK_TAG_PREFIX}{pep440}`。\n\n"
        "本包由主仓 `docs/plugin/panel-sdk.d.ts` 自动生成，不包含运行时代码；"
        "运行时模块由宿主通过 `globalThis.__AUTO_MAS_HOST__` 注入。\n\n"
        "```json\n"
        "{\n"
        '  "compilerOptions": {\n'
        f'    "types": ["{package_name}"]\n'
        "  }\n"
        "}\n"
        "```\n"
    )
    (out / "README.md").write_text(readme, encoding="utf-8")
    return {"package_name": package_name, "pep440": pep440, "semver": semver}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="SDK 标签，例如 sdk/v5.10.0b4")
    parser.add_argument("--source", type=Path, required=True, help="主仓检出目录")
    parser.add_argument("--out", type=Path, required=True, help="输出包目录")
    parser.add_argument(
        "--package-name",
        default=DEFAULT_PACKAGE_NAME,
        help=f"npm 包名（默认：{DEFAULT_PACKAGE_NAME}）",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=None,
        help="可选：将 version / package_name 写入 GITHUB_OUTPUT",
    )
    args = parser.parse_args()

    result = pack_panel_sdk(
        tag=args.tag,
        source=args.source,
        out=args.out,
        package_name=args.package_name,
    )
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.write(f"version={result['semver']}\n")
            handle.write(f"package_name={result['package_name']}\n")
    print(
        f"packed {result['package_name']}@{result['semver']} (from {args.tag}) -> {args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
