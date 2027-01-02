"""在普通 E2E 隔离根中准备发行插件和可查询的历史记录。"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tomllib
from pathlib import Path

from packaging.utils import parse_wheel_filename

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from history_seed import seed_history  # noqa: E402
from wheel_manifest import REQUIRED_PACKAGES, read_wheel_manifest  # noqa: E402

from app.config import config_manager  # noqa: E402
from app.core import Config, Plugin  # noqa: E402
from app.plugin.runtime.core_version import current_core_version  # noqa: E402

# 真实 E2E 的插件准备不改变宿主版本；普通隔离档案使用与测试后端相同的 b2。
if "--plugins-only" not in sys.argv:
    from preview_host import prepare_preview_host

    prepare_preview_host()

BROWSER_ADAPTERS = (
    "maa_adapter",
    "src_adapter",
    "bettergi_adapter",
    "whimbox_adapter",
    "okww_adapter",
    "sra_adapter",
    "m7a_adapter",
)
GAME_ADAPTERS = (
    "mumu_adapter",
    "ldplayer_adapter",
    "mod_avd_adapter",
    "general_emulator_adapter",
    "win_process_adapter",
)
# 隔离浏览器只启用当前平台可运行的设备插件，显式指定的源码也遵守同一限制。
UNSUPPORTED_ADAPTERS = (
    set(GAME_ADAPTERS) - {"general_emulator_adapter"}
    if sys.platform != "win32"
    else set()
)
GAME_ADAPTERS = tuple(
    name for name in GAME_ADAPTERS if name not in UNSUPPORTED_ADAPTERS
)
MAAEND_ADAPTER = "maaend_adapter"


def copy_source_projects(projects_root: Path, repo_plugins: Path) -> set[str]:
    """把源码工程复制到隔离根，已经由宿主源码发现的工程不重复复制。"""
    projects = (
        [projects_root]
        if (projects_root / "pyproject.toml").is_file()
        else sorted(projects_root.iterdir())
    )
    projects = [
        project for project in projects if (project / "pyproject.toml").is_file()
    ]
    if not projects:
        raise RuntimeError(f"未找到插件源码工程：{projects_root}")
    repo_projects = {project.resolve() for project in repo_plugins.iterdir()}
    requested = set()
    for project in projects:
        requested.update(project_plugin_names(project))
        if project.name == "auto_mas_core" or project.resolve() in repo_projects:
            continue
        shutil.copytree(
            project,
            Config.plugins_path / project.name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                ".git",
                ".venv",
                "build",
                "dist",
                "*.egg-info",
                "__pycache__",
                "node_modules",
            ),
        )
    return requested


def project_plugin_names(project: Path) -> set[str]:
    """按项目声明识别插件，不依赖 Git 检出目录名。"""
    with (project / "pyproject.toml").open("rb") as file:
        keywords = tomllib.load(file).get("project", {}).get("keywords", [])
    if "auto-mas-plugin" not in keywords:
        return set()
    return {
        keyword.removeprefix("auto-mas-id:")
        for keyword in keywords
        if keyword.startswith("auto-mas-id:")
    }


def install_fixture_wheels(
    sources: dict[str, Path], wheel_root: Path, site_packages: Path
) -> None:
    """把待测 wheel 固定到隔离目录并装入当前解释器环境。"""
    wheels = wheel_root / "fixture-wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    requirements = []
    files = []
    for package, wheel in sources.items():
        if not wheel.is_file() or parse_wheel_filename(wheel.name)[0] != package:
            raise RuntimeError(f"请提供 {package} 的 wheel 文件：{wheel}")
        local_wheel = wheels / wheel.name
        shutil.copy2(wheel, local_wheel)
        requirements.append(f"{package} @ {local_wheel.as_uri()}")
        files.append(str(local_wheel))
    (wheel_root / "e2e-wheel-requirements.txt").write_text(
        "\n".join(requirements) + "\n", encoding="utf-8"
    )
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--target",
            str(site_packages),
            "--no-deps",
            "--no-index",
            *files,
        ],
        check=True,
    )


async def main() -> None:
    """从隔离测试发行包装配浏览器环境，保留正常插件初始化、启用和配置写盘流程。"""
    test_plugins = Path(__file__).resolve().parents[3] / ".test-plugins"
    repo_plugins = Config.source_path / "plugins"
    wheel_root = Config.plugins_path / "pypi"
    site_packages = Path(sysconfig.get_path("purelib"))
    plugins_only = "--plugins-only" in sys.argv
    requested = set()
    if source_projects := os.environ.get("AUTO_MAS_E2E_PLUGIN_PROJECTS"):
        requested.update(copy_source_projects(Path(source_projects), repo_plugins))
    if not plugins_only:
        requested.update(
            copy_source_projects(Path(__file__).parent / "sample-adapter", repo_plugins)
        )
    local = {
        name
        for root in (repo_plugins, Config.plugins_path)
        for file in root.glob("*/pyproject.toml")
        for name in project_plugin_names(file.parent)
    }
    names = [name for name in GAME_ADAPTERS if name in local]
    # 仅自动启用显式指定的源码和本平台夹具，避免误启用宿主目录内的其他工程。
    names.extend(
        sorted(requested - {"auto_mas_core"} - UNSUPPORTED_ADAPTERS - set(names))
    )
    wheel_sources = {}
    for name, package, variable in (
        (MAAEND_ADAPTER, "auto-mas-maaend-adapter", "AUTO_MAS_E2E_MAAEND_WHEEL"),
        ("okww_adapter", "auto-mas-okww-adapter", "AUTO_MAS_E2E_OKWW_WHEEL"),
        ("baah_adapter", "auto-mas-baah-adapter", "AUTO_MAS_E2E_BAAH_WHEEL"),
    ):
        if wheel := os.environ.get(variable):
            if name in local:
                raise RuntimeError(f"{name} 源码与 wheel 同时提供，请只选一种来源")
            wheel_sources[package] = Path(wheel)
            names.append(name)
    for wheel in filter(
        None, os.environ.get("AUTO_MAS_E2E_EXTRA_WHEELS", "").split(os.pathsep)
    ):
        path = Path(wheel)
        package = str(parse_wheel_filename(path.name)[0])
        if package in wheel_sources:
            raise ValueError(f"重复提供插件 wheel：{package}")
        wheel_sources[package] = path
    full_batch = os.environ.get("AUTO_MAS_E2E_REQUIRE_ALL_PLUGINS") == "1"
    manifest = read_wheel_manifest(
        wheel_sources,
        required_packages=REQUIRED_PACKAGES if full_batch else None,
        sdk_version=current_core_version() if full_batch else None,
    )
    for item in manifest:
        if name := item["plugin_id"]:
            if name in local:
                raise RuntimeError(f"{name} 源码与 wheel 同时提供，请只选一种来源")
            if name not in names:
                names.append(name)
    if wheel_sources:
        install_fixture_wheels(wheel_sources, wheel_root, site_packages)
        (wheel_root / "e2e-wheel-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    for name in (*GAME_ADAPTERS, *BROWSER_ADAPTERS):
        if name in names:
            continue
        package = "auto-mas-" + name.replace("_", "-")
        if package in wheel_sources:
            if name in local:
                raise RuntimeError(f"{name} 源码与 wheel 同时提供，请只选一种来源")
            names.append(name)
            continue
        if name not in local and not plugins_only:
            # 发行包可使用带 auto_mas_ 前缀的导入名，插件 ID 不随之改变。
            if not any(
                (test_plugins / module).is_dir()
                for module in (name, f"auto_mas_{name}")
            ):
                raise RuntimeError(
                    "请先运行 uv run --no-sync python scripts/prepare_test_plugins.py --wheel-dir <配套包目录>"
                )
            for source in test_plugins.glob(f"*{name}*"):
                if source.is_dir():
                    shutil.copytree(
                        source,
                        site_packages / source.name,
                        dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"),
                    )
        if name in local or not plugins_only:
            names.append(name)
    # 首次配置升级会清理旧历史，先走正式迁移，再写入现行格式的种子。
    await Config.check_data(prepare_plugins=Plugin.initialize)
    for name in names:
        record = Config.plugin_registry.by_name(name)
        if record is None:
            raise RuntimeError(f"隔离浏览器环境未发现指定插件：{name}")
        await Plugin.enable(record)
    await config_manager.flush()
    if plugins_only:
        await Plugin.shutdown()
        await config_manager.flush()
        return
    try:
        await seed_history()
    finally:
        await Plugin.shutdown()
        await config_manager.flush()


if __name__ == "__main__":
    from tests.support.windows_startup import isolated_windows_startup

    with isolated_windows_startup():
        asyncio.run(main())
