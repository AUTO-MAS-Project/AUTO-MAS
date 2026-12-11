"""用 T05 MaaEnd 旧档和发行 wheel 复现缺包、补包、撤包、加载失败与重装。"""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
FIXTURE = REPO / "docs/testing/t05/legacy-maaend"
NAMES = ("scripts.yaml", "plans.yaml", "queues.yaml")
SCRIPT, PLAN, ACCOUNT, GENERAL, QUEUE, ITEM, CONTROL = (
    f"6f2b1f31-9a44-4d13-8b9e-19f7d2c3a10{i}" for i in range(1, 8)
)
OPERATION_ID = "01K9T1M000C3D4E5F6G7H8J9K0"


# 被测的发行包与顶层模块：宿主解释器能看到它们时，临时旧档里撤包、补包都不再可控。
TESTED_DISTRIBUTIONS = ("auto-mas-maaend-adapter", "auto-mas-maafw-interface")
TESTED_MODULES = ("auto_mas_maaend_adapter", "maafw_interface")
# 排除规则：仓库的测试插件目录（scripts/prepare_test_plugins.py 生成，tests/conftest.py 把它
# 插进 pytest 进程的 sys.path）不属于宿主环境。子进程启动时从 sys.path 剔除这些目录，
# 前置检查也按子进程剔除后的搜索路径判断，不看 pytest 进程自己的 sys.path。
TEST_PLUGIN_DIRS = (REPO / ".test-plugins",)
_CHILD_PATHS = (
    "import json, site, sys; "
    "user = site.getusersitepackages() if site.ENABLE_USER_SITE else None; "
    "print(json.dumps([*sys.path[1:], *site.getsitepackages(), user]))"
)


def is_test_plugin_dir(path: str | Path) -> bool:
    """是否为仓库的测试插件目录（按解析后的路径比较）。"""
    resolved = Path(path).resolve()
    return any(resolved == directory.resolve() for directory in TEST_PLUGIN_DIRS)


def child_search_paths() -> list[str]:
    """子进程里插件发现会搜索的目录：新解释器的 sys.path 与 site-packages，去掉排除项。

    用同一解释器和当前环境变量另起进程读取，与 ``run_child`` 的启动方式一致；
    不含脚本目录本身，也不含测试插件目录。
    """
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _CHILD_PATHS],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    paths = json.loads(proc.stdout.strip().splitlines()[-1])
    return [
        path
        for path in dict.fromkeys(paths)
        if path
        and Path(path).is_dir()
        and Path(path).resolve() != HERE
        and not is_test_plugin_dir(path)
    ]


def wheel_identity(wheels: list[Path]) -> tuple[set[str], set[str]]:
    """从 wheel 读出发行名与顶层模块名。"""
    import zipfile

    from packaging.utils import canonicalize_name, parse_wheel_filename

    names, modules = set(), set()
    for wheel in wheels:
        names.add(canonicalize_name(parse_wheel_filename(wheel.name)[0]))
        with zipfile.ZipFile(wheel) as archive:
            for entry in archive.namelist():
                top = entry.split("/", 1)[0]
                if top.endswith((".dist-info", ".data")):
                    continue
                if "/" in entry:
                    modules.add(top)
                elif top.endswith(".py"):
                    modules.add(top.removesuffix(".py"))
    return names, modules


def host_conflicts(
    names: Iterable[str] = TESTED_DISTRIBUTIONS,
    modules: Iterable[str] = TESTED_MODULES,
) -> list[str]:
    """列出子进程启动后、临时目录之外已能发现的被测包。

    普通启动按 ``sys.path`` 发现已安装发行版，受管启动按 ``site.getsitepackages()``；
    源码目录里的插件工程已由 ``AUTO_MAS_DEV_PLUGINS=auto_mas_core`` 排除，
    测试插件目录按 ``TEST_PLUGIN_DIRS`` 排除。
    """
    import importlib.metadata
    from importlib.machinery import PathFinder

    from packaging.utils import canonicalize_name

    wanted = {canonicalize_name(name) for name in names}
    paths = child_search_paths()
    found = [
        f"已安装 {dist.metadata['Name']} {dist.version}（{dist.locate_file('')}）"
        for dist in importlib.metadata.distributions(path=paths)
        if canonicalize_name(dist.metadata["Name"] or "") in wanted
    ]
    for module in sorted(set(modules)):
        spec = PathFinder.find_spec(module, paths)
        if spec is not None:
            where = spec.origin or next(iter(spec.submodule_search_locations or []), "")
            found.append(f"可导入 {module}（{where}）")
    return found


def require_clean_host(
    names: Iterable[str] = TESTED_DISTRIBUTIONS,
    modules: Iterable[str] = TESTED_MODULES,
) -> None:
    """宿主已能发现被测包时以非零退出，说明前置条件。"""
    found = host_conflicts(names, modules)
    if found:
        lines = "\n".join(f"  - {item}" for item in found)
        raise SystemExit(
            "前置条件不符：宿主解释器已能发现被测包，临时旧档里的撤包、补包结果不可信。\n"
            f"{lines}\n"
            f"请改用不含这些包的 venv 运行（{sys.executable}），"
            "或先从该环境卸载它们，并清掉指向它们的 PYTHONPATH。"
        )


def site_of(root: Path, mode: str) -> Path:
    if mode == "managed":
        return root / "app/runtime/environment/venv/Lib/site-packages"
    return root / "plugins/pypi/site-packages"


def child(mode: str, root: Path, allow_install_failure: bool) -> dict:
    """在独立进程里按真实启动链跑一次 ``check_data``，返回结算结果与盘面摘要。"""
    for key in list(os.environ):
        if key.startswith("AUTO_MAS_") and key != "AUTO_MAS_UV_EXE":
            del os.environ[key]
    os.environ.update(AUTO_MAS_ENV="development", AUTO_MAS_DEV_PLUGINS="auto_mas_core")
    # 测试插件目录即使经 PYTHONPATH 带进来，也不参与插件发现：被测包只能来自临时目录。
    sys.path[:] = [
        path for path in sys.path if not path or not is_test_plugin_dir(path)
    ]
    managed_site = site_of(root, "managed")
    if mode == "managed":
        # Runtime 批次把插件装进受管 venv；这里用同一布局的目录代替 venv 的 purelib。
        os.environ.update(
            AUTO_MAS_OPERATION_ID=OPERATION_ID, AUTO_MAS_APP_ROOT=str(root / "app")
        )
        managed_site.mkdir(parents=True, exist_ok=True)
        import site
        import sysconfig

        base = site.getsitepackages()
        site.getsitepackages = lambda *a, **kw: [str(managed_site), *base]
        purelib = sysconfig.get_path
        sysconfig.get_path = lambda name, *a, **kw: (
            str(managed_site) if name == "purelib" else purelib(name, *a, **kw)
        )
        sys.path.insert(0, str(managed_site))
    sys.path.insert(0, str(REPO))
    os.chdir(root)

    import asyncio
    from unittest.mock import AsyncMock, patch

    from app.core import Config, Plugin
    from app.core.business_readiness import settle_business_failure
    from app.models.config import GeneralConfig
    from app.plugin import uv
    from app.task.general.registration import build_config_handler

    Config.bind_script_config_handler(GeneralConfig, build_config_handler())
    installs: list[str] = []

    async def unavailable(*args, **kwargs):
        installs.append("uv.install")
        if not allow_install_failure:
            raise AssertionError("受管启动不得在进程内装包")
        raise OSError("MaaEnd wheel unavailable")

    async def run() -> dict:
        try:
            with (
                patch.object(uv, "prepare_environment", AsyncMock()),
                patch.object(uv, "install", unavailable),
            ):
                await Config.check_data(prepare_plugins=Plugin.initialize)
            result: dict = {"ok": True}
        except Exception as error:
            failure = settle_business_failure(error, operation_id=OPERATION_ID)
            result = {
                "ok": False,
                "error": f"{type(error).__name__}: {error}"[:300],
                "cause": repr(error.__cause__)[:300],
                **failure.to_health(),
            }
        finally:
            await Plugin.shutdown()
        record = Config.plugin_registry.by_name("maaend_adapter")
        result["installs"] = installs
        result["plugin"] = (
            None
            if record is None
            else [record.info.source, record.info.version, record.info.state.value]
        )
        return result

    return asyncio.run(run())


def run_child(mode: str, root: Path, *, allow_install_failure: bool = False) -> dict:
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            __file__,
            "--child",
            mode,
            str(root),
            str(allow_install_failure),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    if proc.returncode:
        raise SystemExit(proc.stdout[-4000:] + proc.stderr[-4000:])
    return json.loads(proc.stdout.strip().splitlines()[-1])


def snapshot(root: Path) -> dict[str, bytes]:
    return {name: (root / "config" / name).read_bytes() for name in NAMES}


def db_version(root: Path) -> str:
    with closing(sqlite3.connect(root / "data/data.db")) as db:
        return db.execute("SELECT v FROM version").fetchone()[0]


def check_references(root: Path) -> None:
    """迁移后 UID、账号、计划和队列引用仍能互相定位。"""
    import yaml

    scripts, plans, queues = (
        yaml.safe_load((root / "config" / name).read_text(encoding="utf-8"))["data"]
        for name in NAMES
    )
    account = scripts[SCRIPT]["UserData"]["data"][ACCOUNT]
    assert account["Info"]["SanityMode"] == PLAN, account
    assert plans[PLAN]["ALL"]["Key"]["OperatorProgression"] == "T-Creds"
    assert GENERAL in scripts
    items = queues[QUEUE]["QueueItem"]
    assert [item["uid"] for item in items["order"]] == [ITEM, CONTROL]
    assert items["data"][ITEM]["Info"]["ScriptId"] == SCRIPT
    assert items["data"][CONTROL]["Info"]["ScriptId"] == GENERAL


def install(root: Path, mode: str, wheels: list[Path]) -> None:
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--offline",
            "--no-deps",
            "--target",
            str(site_of(root, mode)),
            *map(str, wheels),
        ],
        check=True,
        capture_output=True,
    )


def remove_adapter(root: Path, mode: str) -> None:
    """按 RECORD 撤掉适配包，模拟非主动缺包；共享的解析库保留。"""
    site_path = site_of(root, mode)
    (dist,) = site_path.glob("auto_mas_maaend_adapter-*.dist-info")
    tops = {
        line.split(",", 1)[0].split("/", 1)[0]
        for line in (dist / "RECORD").read_text(encoding="utf-8").splitlines()
        if line
    }
    for name in tops:
        path = site_path / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()


def break_adapter(root: Path, mode: str) -> None:
    """包仍在但导入即失败，模拟加载失败。"""
    package = site_of(root, mode) / "auto_mas_maaend_adapter" / "__init__.py"
    source = package.read_text(encoding="utf-8")
    # uv 从缓存硬链接安装：先断开链接再写，不能改到缓存里的原件。
    package.unlink()
    package.write_text(
        'raise ImportError("t11 broken adapter")\n' + source, encoding="utf-8"
    )


def expect_missing(result: dict, reason: str) -> None:
    assert result["ok"] is False, result
    assert result["stage"] == "plugin_load", result
    assert result["code"] == "BUSINESS_REQUIRED_PLUGIN_MISSING", result
    assert [
        (item["pluginName"], item["reason"], item["source"])
        for item in result["missingPlugins"]
    ] == [("maaend_adapter", reason, "config")], result


def scenario(mode: str, wheels: list[Path]) -> list[str]:
    report = []
    with TemporaryDirectory(prefix=f"automas-t11-{mode}-") as folder:
        root = Path(folder)
        shutil.copytree(FIXTURE, root / "config")
        (root / "data").mkdir()
        with closing(sqlite3.connect(root / "data/data.db")) as db, db:
            db.execute("CREATE TABLE version(v text)")
            db.execute("INSERT INTO version VALUES ('v2.2')")
        original = snapshot(root)

        # 1. v2.2 旧档、MaaEnd 不在环境里。
        result = run_child(mode, root, allow_install_failure=mode == "ordinary")
        assert result["ok"] is False and result["stage"] == "plugin_load", result
        if mode == "managed":
            expect_missing(result, "not_installed")
            assert result["installs"] == [], result
        else:
            # 普通启动仍沿用旧档升级的进程内补装，装不上时按插件加载失败，暂无缺包清单。
            assert result["code"] == "BUSINESS_PLUGIN_LOAD_FAILED", result
            assert result["missingPlugins"] == [], result
            assert result["installs"] == ["uv.install"], result
        assert snapshot(root) == original
        assert db_version(root) == "v2.2"
        report.append(f"{mode} 缺包旧档: {result['stage']} / {result['code']}")

        # 2. 补包后从同一份旧档启动。
        install(root, mode, wheels)
        result = run_child(mode, root)
        assert result["ok"] is True, result
        assert result["plugin"][0] == "installed", result
        assert db_version(root) == "v2.3"
        check_references(root)
        migrated = snapshot(root)
        report.append(f"{mode} 补包: ready, {result['plugin']}")

        # 3. 迁移后非主动撤包。
        remove_adapter(root, mode)
        result = run_child(mode, root)
        expect_missing(result, "not_installed")
        assert result["installs"] == [], result
        assert snapshot(root) == migrated
        assert db_version(root) == "v2.3"
        report.append(f"{mode} 迁移后撤包: {result['stage']} / {result['code']}")

        # 4. 包在但加载失败。
        install(root, mode, wheels[:1])
        break_adapter(root, mode)
        result = run_child(mode, root)
        expect_missing(result, "load_failed")
        # 健康响应只带异常类型名，导入错误的正文不出现在缺包项里。
        assert result["missingPlugins"][0]["errorType"] == "PluginPrecheckError"
        assert "t11 broken adapter" not in json.dumps(result["missingPlugins"])
        assert snapshot(root) == migrated
        assert db_version(root) == "v2.3"
        report.append(f"{mode} 加载失败: {result['stage']} / {result['code']}")

        # 5. 重装后引用仍可定位。
        remove_adapter(root, mode)
        install(root, mode, wheels[:1])
        result = run_child(mode, root)
        assert result["ok"] is True, result
        check_references(root)
        report.append(f"{mode} 重装: ready")
    return report


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        mode, root, allow = sys.argv[2:5]
        print(json.dumps(child(mode, Path(root), allow == "True"), ensure_ascii=False))
        raise SystemExit(0)
    from packaging.utils import parse_wheel_filename

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("adapter", type=Path)
    parser.add_argument("interface", type=Path)
    args = parser.parse_args()
    if parse_wheel_filename(args.adapter.name)[0] != "auto-mas-maaend-adapter":
        parser.error("请提供 MaaEnd wheel")
    require_clean_host(*wheel_identity([args.adapter, args.interface]))
    for mode in ("ordinary", "managed"):
        for line in scenario(mode, [args.adapter.resolve(), args.interface.resolve()]):
            print(line)
