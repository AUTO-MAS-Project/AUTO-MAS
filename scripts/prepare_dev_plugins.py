"""将旧开发档案里的发行插件从同版本 wheel 装入当前源码开发环境。"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import sysconfig
from collections.abc import Iterable
from importlib.metadata import Distribution
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from packaging.requirements import Requirement
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from plugin_acceptance.source import download, fetch_links  # noqa: E402
from plugin_acceptance.wheel_manifest import (  # noqa: E402
    inspect_wheel,
    read_wheel_metadata,
)

from app.plugin.errors import PluginError  # noqa: E402
from app.plugin.runtime.core_version import current_core_version  # noqa: E402
from app.plugin.runtime.metadata import parse_plugin_keywords  # noqa: E402
from app.plugin.types import (  # noqa: E402
    CORE_DISTRIBUTION_NAME,
    LOCAL_LIBRARY_TAG,
    MANAGED_PLUGINS_MARKER,
    MARKET_GATE_TAG,
)
from app.plugin.uv.environment import (  # noqa: E402
    check_legacy_installation,
    scan_distributions,
)


def development_site() -> Path:
    """只允许当前项目的独立 venv，拒绝安装包复用环境和系统解释器。"""
    prefix = Path(sys.prefix).resolve()
    expected = Path(os.environ.get("UV_PROJECT_ENVIRONMENT") or ROOT / ".venv")
    site = Path(sysconfig.get_path("purelib")).resolve()
    if (
        sys.prefix == sys.base_prefix
        or prefix != expected.resolve()
        or not site.is_relative_to(prefix)
        or (prefix / MANAGED_PLUGINS_MARKER).exists()
        or prefix.as_posix().lower().endswith("/runtime/environment/venv")
        or os.environ.get("AUTO_MAS_BACKEND_REPO")
        or os.environ.get("AUTO_MAS_ENV") == "production"
    ):
        raise ValueError("仅允许独立源码开发环境，拒绝修改当前解释器：" + str(prefix))
    return site


def distributions(site: Path) -> dict[str, Distribution]:
    packages, errors = scan_distributions(site)
    if errors:
        raise ValueError(f"{site} 存在损坏的发行元数据：{errors}")
    return packages


def inventory(
    packages: dict[str, Distribution], owners: dict[str, str]
) -> dict[str, tuple[Version, str | None]]:
    """按发行标记筛选，迁移前核对新旧两个环境里的插件 ID 归属。"""
    selected = {}
    for package, dist in packages.items():
        keywords = dist.metadata.get("Keywords", "")
        tags = keywords.replace(",", " ").split()
        plugin_id = parse_plugin_keywords(keywords, package_name=package)
        if MARKET_GATE_TAG in tags:
            if not plugin_id or owners.setdefault(plugin_id, package) != package:
                raise ValueError(f"{package} 的插件 ID 缺失、无效或重复：{plugin_id}")
        elif LOCAL_LIBRARY_TAG not in tags:
            continue
        canonicalize_name(dist.name, validate=True)
        selected[package] = Version(dist.version), plugin_id
    return selected


def local_wheel(directory: Path, package: str, version: Version) -> Path:
    tags = set(sys_tags())
    candidates = []
    for path in directory.rglob("*.whl"):
        name, release, _, platforms = parse_wheel_filename(path.name)
        if (name, release) == (package, version) and tags.intersection(platforms):
            candidates.append(path)
    if len(candidates) != 1:
        raise ValueError(
            f"请在 {directory} 中提供唯一适配当前平台的 {package}=={version} wheel"
        )
    return candidates[0]


def check_dependencies(
    name: str, requirements: Iterable[str], versions: dict[str, Version]
) -> None:
    """以本轮待安装包、现有宿主依赖和源码 SDK 组成的版本集合为准。"""
    for raw in requirements:
        req = Requirement(raw)
        if req.marker and not req.marker.evaluate():
            continue
        actual = versions.get(canonicalize_name(req.name))
        if (
            req.url
            or actual is None
            or not req.specifier.contains(actual, prereleases=True)
        ):
            raise ValueError(f"{name} 需要 {req}，请先在独立开发环境准备兼容依赖")


async def fetch_wheel(package: str, version: Version, directory: Path) -> Path:
    """只取同版、适配当前解释器且有摘要的未撤包制品。"""
    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        links, reason = await fetch_links(client, "https://pypi.org/simple/", package)
        tags = set(sys_tags())
        for link in links:
            if link.version != version or not tags.intersection(link.tags):
                continue
            if link.yanked or not link.sha256:
                continue
            result = await download(client, link, directory)
            if result and result[1] == link.sha256:
                return result[0]
            raise ValueError(f"{link.filename} 下载或校验失败")
    raise ValueError(
        f"{package}=={version} 无可用 wheel：{reason or '请检查平台和撤包状态'}"
    )


def prepare(
    data_root: Path, wheel_dir: Path | None, from_pypi: bool, apply: bool
) -> None:
    target = development_site()
    legacy = check_legacy_installation(data_root / "plugins")
    owners: dict[str, str] = {}
    wanted = inventory(distributions(legacy), owners) if legacy else {}
    sdk = current_core_version()
    print(f"数据根 {data_root}，开发环境 {target}，SDK {sdk}")
    if not wanted:
        print("没有需要迁移的旧插件")
        return
    installed = distributions(target)
    existing = inventory(installed, owners)
    versions = {name: Version(dist.version) for name, dist in installed.items()}
    versions.update({name: version for name, (version, _) in wanted.items()})
    versions[canonicalize_name(CORE_DISTRIBUTION_NAME)] = Version(sdk)
    pending = {}
    for name, (version, plugin_id) in sorted(wanted.items()):
        if name in installed:
            if existing.get(name) != (version, plugin_id):
                raise ValueError(f"{name} 与开发环境现有包不符，请改用独立环境")
            check_dependencies(name, installed[name].requires or (), versions)
            continue
        print(f"  {name}=={version}  {plugin_id or '共享库'}")
        pending[name] = version, plugin_id
    if not pending:
        print("所需发行包均已安装")
        return
    if not wheel_dir and not from_pypi:
        if apply:
            raise ValueError(
                "请用 --wheel-dir 指定可信 wheel 目录或显式选择 --from-pypi"
            )
        print(
            "仅列出待迁移清单。用 --wheel-dir 或 --from-pypi 校验制品，加 --apply 执行"
        )
        return
    with TemporaryDirectory() as directory:
        temp = Path(directory)
        requirements = []
        for name, (version, plugin_id) in pending.items():
            wheel = (
                local_wheel(wheel_dir, name, version)
                if wheel_dir
                else asyncio.run(fetch_wheel(name, version, temp))
            )
            item = inspect_wheel(
                wheel,
                sdk_version=sdk,
                expected_plugin_id=plugin_id,
                library=plugin_id is None,
            )
            meta = read_wheel_metadata(wheel)
            if not meta:
                raise ValueError(f"无法读取 {wheel.name}")
            tags = meta.get("Keywords", "").replace(",", " ").split()
            if not plugin_id and LOCAL_LIBRARY_TAG not in tags:
                raise ValueError(f"{name} 缺少共享库标记")
            check_dependencies(name, meta.get_all("Requires-Dist", []), versions)
            requirements.append(
                f"{name} @ {wheel.as_uri()} --hash=sha256:{item.sha256}\n"
            )
        plan = temp / "requirements.txt"
        plan.write_text("".join(requirements), encoding="utf-8")
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                sys.executable,
                "--no-deps",
                "--no-index",
                "--no-config",
                "--require-hashes",
                "--link-mode",
                "copy",
                *([] if apply else ["--dry-run"]),
                "-r",
                str(plan),
            ],
            check=True,
        )
        print(
            "开发环境准备完成，原目录已保留" if apply else "预检通过，加 --apply 执行"
        )


def main() -> None:
    # 英文 Windows 终端重定向时可能使用 cp1252，确保清单和错误路径仍可读。
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=ROOT, help="旧开发数据根")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--wheel-dir", type=Path, help="可信的同版本 wheel 目录")
    source.add_argument("--from-pypi", action="store_true", help="按旧清单从 PyPI 下载")
    parser.add_argument("--apply", action="store_true", help="预检通过后安装")
    args = parser.parse_args()
    try:
        prepare(
            args.data_root.resolve(strict=True),
            args.wheel_dir.resolve(strict=True) if args.wheel_dir else None,
            args.from_pypi,
            args.apply,
        )
    except (
        PluginError,
        ValueError,
        RuntimeError,
        OSError,
        httpx.HTTPError,
        subprocess.CalledProcessError,
    ) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
