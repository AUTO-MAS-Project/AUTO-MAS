"""用 MaaEnd wheel 在开发态与发行态 SDK 下走真实后端启动，读取健康响应里的业务就绪结算。

正例用 tests/requirements-plugins.txt 锁定的兼容候选版本，反例用应被拒绝的旧版本。
"""

import argparse
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# 启动与健康断言和 pytest 用例共用，放在测试支持模块里。
from tests.support import business_startup as startup  # noqa: E402
from tests.support.business_startup import echoed, start  # noqa: E402

FIXTURE = REPO / "docs/testing/t05/legacy-maaend"
BROKEN = "t11-sdk-matrix broken adapter"
# 注入导入错误的假路径与假密钥：健康响应不得原样回显。
PROBE_PATH = r"C:\Users\t11-probe\AppData\secret\adapter.py"
PROBE_KEY = "T11-FAKE-SECRET-0123456789abcdef"
PROBE = f"{BROKEN} path={PROBE_PATH} key={PROBE_KEY}"

# 预期按固定的宿主 SDK 与 wheel 约束事先声明，不看实际结果再选分支。宿主版本或 wheel
# 变化时，按 README「宿主版本变化时需要同步更新的位置」逐项更新。
# 宿主有效 SDK 版本（effective_core_version 与 core 元数据，#2557 起开发态、发行态相同）。
HOST_CORE = "5.10.0b2.dev2"
# 正例：tests/requirements-plugins.txt 锁定的候选版本，scripts/prepare_test_plugins.py 从
# AUTO-MAS-MaaEnd-Adapter@ad3062917b6b75f4dbb0657d778ccaac3961ee85 构建，
# 声明 auto-mas-core>=5.10.0b2,<6。
COMPATIBLE_WHEEL = ("auto-mas-maaend-adapter", "0.1.2")
# 反例：PyPI 上的 1.0.0.dev1，声明 auto-mas-core==5.10.0b2，且插件里未注解的
# ui_native_session 会被 #2319 后的配置模型当成字段。
REJECTED_WHEEL = ("auto-mas-maaend-adapter", "1.0.0.dev1")
REJECTED = "发行环境核验失败"
IMPORT_REJECTED = "PydanticUserError"
MISSING = ("plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING")
# v2.2 旧档首次启动：(阶段, 错误码, 原因链里须出现的异常类型或文本)；阶段为 None 表示必须就绪。
# 开发态不做发行环境核验。发行态按 Requires-Dist 核对宿主 SDK：5.10.0b2.dev2 低于
# 5.10.0b2，两个 wheel 都不满足，所以正例在发行态同样被拒，等宿主到 5.10.0b2 再改。
FIRST_START: dict[tuple[str, str], tuple[str | None, str | None, str | None]] = {
    (COMPATIBLE_WHEEL[1], "development"): (None, None, None),
    (COMPATIBLE_WHEEL[1], "production"): (*MISSING, REJECTED),
    (REJECTED_WHEEL[1], "development"): (*MISSING, IMPORT_REJECTED),
    (REJECTED_WHEEL[1], "production"): (*MISSING, REJECTED),
}


def install(root: Path, wheels: list[Path]) -> None:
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
            str(root / "plugins/pypi/site-packages"),
            *map(str, wheels),
        ],
        check=True,
        capture_output=True,
    )


def legacy_root(folder: Path, wheels: list[Path], name: str = "base") -> Path:
    root = folder / name
    shutil.copytree(FIXTURE, root / "config")
    (root / "data").mkdir()
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES ('v2.2')")
    install(root, wheels)
    return root


def clone(base: Path, name: str) -> Path:
    root = base.parent / name
    shutil.copytree(base, root)
    return root


def break_adapter(root: Path) -> None:
    package = root / "plugins/pypi/site-packages/auto_mas_maaend_adapter/__init__.py"
    source = package.read_text(encoding="utf-8")
    # uv 从缓存硬链接安装：先断开链接再写，不能改到缓存里的原件。
    package.unlink()
    # 用 repr 写字面量：Windows 路径里的 \U 等不会被当成转义，探针确实能执行。
    package.write_text(f"raise ImportError({PROBE!r})\n" + source, "utf-8")


LEAKS: dict[str, list[str]] = {}


def expect(result: dict, root: Path, stage: str | None, code: str | None) -> str:
    """按预期结算核对；缺包项不回显探针与本地路径，其他字段带出的单独记下供报告。"""
    needles = (BROKEN, PROBE_PATH, PROBE_KEY, str(root))
    line = startup.expect(result, stage, code, needles)
    # 失败摘要与 backgroundError 同源（dev 既有，最多 300 字原文），单独记下供报告。
    hits = sorted(
        {hit for needle in needles for hit in echoed(result["health"], needle)}
    )
    if hits:
        LEAKS[root.name] = hits
    return line


def describe(result: dict) -> str:
    health = result["health"]
    failure = health.get("businessFailure")
    text = f"{health['businessStatus']}, 宿主 SDK {result['core']}, 插件 {result['plugin']}"
    if failure:
        missing = [
            (item["pluginName"], item["reason"], item["errorType"])
            for item in failure["missingPlugins"]
        ]
        text += f", {failure['stage']} / {failure['code']} / {missing}"
    return text


def config_unchanged(root: Path) -> None:
    for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
        assert (root / "config" / name).read_bytes() == (FIXTURE / name).read_bytes()


def expect_load_failed(result: dict, root: Path, cause: str) -> str:
    """必需插件 maaend_adapter 加载失败：缺包项只带类型名，原因链确由 ``cause`` 触发。

    ``cause`` 可以是原因链里某个异常的类型名，也可以是其正文里的一段文字。
    """
    line = expect(result, root, *MISSING)
    (item,) = result["health"]["businessFailure"]["missingPlugins"]
    assert (item["pluginName"], item["reason"]) == ("maaend_adapter", "load_failed")
    assert item["errorType"] == "PluginPrecheckError", item
    chain = result["causes"].get("maaend_adapter")
    assert chain and chain[0][0] == "PluginPrecheckError", result["causes"]
    assert any(cause == kind or cause in text for kind, text in chain), chain
    return f"{line}, errorType={item['errorType']}"


def first_start(
    folder: Path, sdk: str, wheels: list[Path], version: str, name: str
) -> tuple[Path, dict, str]:
    """v2.2 旧档装好 wheel 后首次启动，按 HOST_CORE 与 FIRST_START 的声明核对。"""
    root = legacy_root(folder, wheels, name)
    result = start(root, sdk, "first")
    assert result["core"] == [HOST_CORE, HOST_CORE], (
        f"宿主 SDK 为 {result['core']}，预期按 {HOST_CORE} 声明；"
        "宿主版本变化后请按 README 的清单更新 HOST_CORE 与相关预期"
    )
    stage, code, cause = FIRST_START[(version, sdk)]
    try:
        assert result["plugin"] is not None, "未登记 maaend_adapter"
        assert result["plugin"][:2] == ["installed", version], result["plugin"]
        if stage is None:
            line = expect(result, root, None, None)
            assert result["plugin"][2] == "enabled", result["plugin"]
            assert db_version(root) == "v2.3"
        else:
            assert cause is not None
            line = expect_load_failed(result, root, cause)
            config_unchanged(root)
            assert db_version(root) == "v2.2"
    except AssertionError as error:
        raise AssertionError(
            f"{version} 旧档首次启动与 FIRST_START[{(version, sdk)!r}] = "
            f"{(stage, code, cause)} 不符（实际 {describe(result)}）；"
            "宿主或 wheel 约束变化后请按 README 的清单更新预期"
        ) from error
    return root, result, line


def matrix(sdk: str, wheels: list[Path], rejected: list[Path]) -> list[str]:
    report = []
    with TemporaryDirectory(prefix=f"automas-t11-{sdk[:4]}-") as folder:
        # 反例：应被拒绝的旧版本，两种 SDK 都按插件加载失败并列出 maaend_adapter。
        _, result, line = first_start(
            Path(folder), sdk, rejected, REJECTED_WHEEL[1], "rejected"
        )
        report.append(f"{sdk} 反例 {REJECTED_WHEEL[1]} 旧档首次启动: {line}")

        base, first, line = first_start(
            Path(folder), sdk, wheels, COMPATIBLE_WHEEL[1], "base"
        )
        report.append(f"{sdk} 正例 {COMPATIBLE_WHEEL[1]} 旧档首次启动: {line}")
        if FIRST_START[(COMPATIBLE_WHEEL[1], sdk)][0] is not None:
            # 首次启动已被拒：改用开发态迁出的 v2.3 旧档再以本 SDK 启动，走必需插件核对。
            migrated = legacy_root(Path(folder), wheels, "migrated")
            expect(start(migrated, "development", "migrate"), migrated, None, None)
            root = clone(migrated, "release")
            cause = FIRST_START[(COMPATIBLE_WHEEL[1], sdk)][2]
            assert cause is not None
            line = expect_load_failed(start(root, sdk, "release"), root, cause)
            report.append(f"{sdk} 开发态迁移后的旧档再启动: {line}")
            return report

        root = clone(base, "ready")
        report.append(
            f"{sdk} 迁移后再启动: {expect(start(root, sdk, 'ready'), root, None, None)}"
        )

        root = clone(base, "plugin_load")
        break_adapter(root)
        result = start(root, sdk, "plugin_load")
        assert ["ImportError", PROBE] in result["causes"]["maaend_adapter"], result[
            "causes"
        ]
        report.append(f"{sdk} 加载失败: {expect_load_failed(result, root, PROBE)}")

        root = clone(base, "config_migration")
        (root / "config/scripts.yaml").write_text("order: [\n", encoding="utf-8")
        result = start(root, sdk, "config_migration")
        report.append(
            f"{sdk} 配置损坏: "
            + expect(result, root, "config_migration", "BUSINESS_MIGRATION_FAILED")
        )

        root = clone(base, "business_start")
        # 历史库路径被目录占住：配置与插件都就绪，历史存储初始化失败。
        for leftover in root.glob("data/history.db*"):
            leftover.unlink()
        (root / "data/history.db").mkdir()
        result = start(root, sdk, "business_start")
        report.append(
            f"{sdk} 历史库不可用: "
            + expect(result, root, "business_start", "BUSINESS_START_FAILED")
        )
    return report


def db_version(root: Path) -> str:
    with closing(sqlite3.connect(root / "data/data.db")) as db:
        return db.execute("SELECT v FROM version").fetchone()[0]


def require_clean_host(wheels: list[Path]) -> None:
    """与旧档脚本同一前置检查：宿主解释器能发现被测包时以非零退出。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "t11_legacy_check", HERE / "check_legacy_restore.py"
    )
    assert spec is not None and spec.loader is not None
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    check.require_clean_host(*check.wheel_identity(wheels))


def wheel_pair(
    parser: argparse.ArgumentParser, adapter: Path, interface: Path, pinned: tuple
) -> list[Path]:
    from packaging.utils import parse_wheel_filename

    name, version, *_ = parse_wheel_filename(adapter.name)
    if (name, str(version)) != pinned:
        parser.error(
            f"{adapter.name} 不是预期的 {' '.join(pinned)}；换用其他 wheel 前请先按"
            " README 的清单更新 COMPATIBLE_WHEEL / REJECTED_WHEEL 与各 SDK 的预期"
        )
    return [adapter.resolve(), interface.resolve()]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("adapter", type=Path, help="兼容的 MaaEnd wheel（正例）")
    parser.add_argument("interface", type=Path, help="正例配套的 maafw-interface")
    parser.add_argument("rejected_adapter", type=Path, help="应被拒绝的 MaaEnd wheel")
    parser.add_argument("rejected_interface", type=Path, help="反例配套的 interface")
    parser.add_argument("--sdk", choices=["development", "production"], action="append")
    args = parser.parse_args()
    wheels = wheel_pair(parser, args.adapter, args.interface, COMPATIBLE_WHEEL)
    rejected = wheel_pair(
        parser, args.rejected_adapter, args.rejected_interface, REJECTED_WHEEL
    )
    require_clean_host([*wheels, *rejected])
    for sdk in args.sdk or ["development", "production"]:
        LEAKS.clear()
        try:
            lines = matrix(sdk, wheels, rejected)
        except RuntimeError as error:
            # 启动异常或超时只给一行结论（启动异常附子进程 stderr 末尾），不打印 traceback。
            sys.exit(f"{sdk} 矩阵中止：{error}")
        for line in lines:
            print(line, flush=True)
        for name, fields in LEAKS.items():
            print(f"{sdk} {name} 带出本地路径或异常正文的字段: {', '.join(fields)}")
