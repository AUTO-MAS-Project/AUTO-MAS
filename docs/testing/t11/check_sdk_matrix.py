"""用发行 wheel 在开发态与发行态 SDK 下走真实后端启动，读取健康响应里的业务就绪结算。"""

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

# 预期按固定的宿主 SDK 与 wheel 约束声明，不看实际结果再选分支。
# MaaEnd 1.0.0.dev1 要求 auto-mas-core==5.10.0b2：开发态宿主顺延为 5.10.0b2，必须就绪；
# 发行态宿主为 5.10.0b1，发行共享环境导入前的核验必须拒绝加载。
# 以后换用与发行态 SDK 兼容的 wheel，或宿主版本变化时，须同步更新这里与 README 的预期。
PINNED_WHEEL = ("auto-mas-maaend-adapter", "1.0.0.dev1")
PINNED_CORE = {"development": "v5.10.0-beta.2", "production": "v5.10.0-beta.1"}
FIRST_START = {
    "development": (None, None),
    "production": ("plugin_load", "BUSINESS_PLUGIN_LOAD_FAILED"),
}
REJECTED = "发行环境核验失败"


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
    """必需插件 maaend_adapter 加载失败：缺包项只带类型名，原因链确由 ``cause`` 触发。"""
    line = expect(result, root, "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING")
    (item,) = result["health"]["businessFailure"]["missingPlugins"]
    assert (item["pluginName"], item["reason"]) == ("maaend_adapter", "load_failed")
    assert item["errorType"] == "PluginPrecheckError", item
    chain = result["causes"].get("maaend_adapter")
    assert chain and chain[0][0] == "PluginPrecheckError", result["causes"]
    assert any(cause in text for _, text in chain), chain
    return f"{line}, errorType={item['errorType']}"


def matrix(sdk: str, wheels: list[Path]) -> list[str]:
    report = []
    with TemporaryDirectory(prefix=f"automas-t11-{sdk[:4]}-") as folder:
        base = legacy_root(Path(folder), wheels)

        first = start(base, sdk, "first")
        assert first["core"][0] == PINNED_CORE[sdk], (
            f"宿主 SDK 为 {first['core'][0]}，预期按 {PINNED_CORE[sdk]} 声明；"
            "宿主版本变化后请更新 PINNED_CORE 与相关预期"
        )
        report.append(f"{sdk} 旧档首次启动: {describe(first)}")
        stage, code = FIRST_START[sdk]
        try:
            expect(first, base, stage, code)
        except AssertionError as error:
            raise AssertionError(
                f"旧档首次启动与 FIRST_START[{sdk!r}] = {(stage, code)} 不符"
                f"（实际 {describe(first)}）；宿主或 wheel 约束变化后请更新 FIRST_START"
            ) from error
        assert first["plugin"] is not None, f"未登记 maaend_adapter：{describe(first)}"
        if sdk == "production":
            # 旧档升级接手路径：核验拒绝后异常原样上抛，没有缺包清单，配置与库都不动。
            assert first["health"]["businessFailure"]["missingPlugins"] == []
            assert first["plugin"][2] == "unloaded", first["plugin"]
            assert REJECTED in (first["health"]["backgroundError"] or ""), first
            config_unchanged(base)
            assert db_version(base) == "v2.2"

            # 开发态迁出的 v2.3 旧档：必需插件核对报 load_failed。
            migrated = legacy_root(Path(folder), wheels, "migrated")
            expect(start(migrated, "development", "migrate"), migrated, None, None)
            root = clone(migrated, "release")
            line = expect_load_failed(start(root, sdk, "release"), root, REJECTED)
            report.append(f"{sdk} 开发态迁移后的旧档再启动: {line}")
            return report

        assert first["plugin"] == ["installed", PINNED_WHEEL[1], "enabled"], first
        assert db_version(base) == "v2.3"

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


if __name__ == "__main__":
    from packaging.utils import parse_wheel_filename

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("adapter", type=Path)
    parser.add_argument("interface", type=Path)
    parser.add_argument("--sdk", choices=["development", "production"], action="append")
    args = parser.parse_args()
    name, version, *_ = parse_wheel_filename(args.adapter.name)
    if (name, str(version)) != PINNED_WHEEL:
        parser.error(
            f"预期按 {' '.join(PINNED_WHEEL)} 的 SDK 约束声明；"
            "换用其他 wheel 前请先更新 PINNED_WHEEL 与各 SDK 的预期"
        )
    wheels = [args.adapter.resolve(), args.interface.resolve()]
    require_clean_host(wheels)
    for sdk in args.sdk or ["development", "production"]:
        LEAKS.clear()
        try:
            lines = matrix(sdk, wheels)
        except RuntimeError as error:
            # 启动异常或超时只给一行结论（启动异常附子进程 stderr 末尾），不打印 traceback。
            sys.exit(f"{sdk} 矩阵中止：{error}")
        for line in lines:
            print(line, flush=True)
        for name, fields in LEAKS.items():
            print(f"{sdk} {name} 带出本地路径或异常正文的字段: {', '.join(fields)}")
