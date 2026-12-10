"""用发行 wheel 在开发态与发行态 SDK 下走真实后端启动，读取健康响应里的业务就绪结算。"""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
FIXTURE = REPO / "docs/testing/t05/legacy-maaend"
BROKEN = "t11-sdk-matrix broken adapter"
# 注入导入错误的假路径与假密钥：健康响应不得原样回显。
PROBE_PATH = r"C:\Users\t11-probe\AppData\secret\adapter.py"
PROBE_KEY = "T11-FAKE-SECRET-0123456789abcdef"
PROBE = f"{BROKEN} path={PROBE_PATH} key={PROBE_KEY}"
HEALTH_LIMIT = 64 * 1024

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

# 在子进程里跑真实 main.main()：服务器换成直接进入应用 lifespan，经 ASGI 读健康接口，
# 不监听端口；插件环境同步（uv）换成空操作，wheel 已按旧档布局装好。
_RUN_MAIN = r"""
import asyncio, json, sys, time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import uvicorn

out = Path(sys.argv[1])

async def serve(self, sockets=None):
    app = self.config.app
    from app.core import Config
    from app.plugin import uv

    from app.core.plugin.manager import _PluginManager

    # 记下启动加载失败的完整原因链，供父进程核对失败确由预定原因触发。
    causes = {}
    remember = _PluginManager._remember_startup_error

    def record_cause(self, record, error):
        chain, seen = [], error
        while seen is not None and len(chain) < 8:
            chain.append([type(seen).__name__, str(seen)])
            seen = seen.__cause__ or seen.__context__
        causes[record.info.plugin_name] = chain
        return remember(self, record, error)

    with patch.object(uv, "prepare_environment", AsyncMock()), patch.object(
        _PluginManager, "_remember_startup_error", record_cause
    ):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://t11"
            ) as client:
                deadline = time.monotonic() + 240
                while True:
                    response = await client.get("/api/core/health")
                    health = response.json()
                    if health["businessStatus"] not in ("starting", "running"):
                        break
                    if time.monotonic() > deadline:
                        break
                    await asyncio.sleep(0.5)
            from app.plugin.uv.environment import effective_core_version

            record = Config.plugin_registry.by_name("maaend_adapter")
            core = Config.plugin_registry.by_name("auto_mas_core")
            out.write_text(
                json.dumps(
                    {
                        "health": health,
                        "causes": causes,
                        "text": response.text,
                        "size": len(response.content),
                        "core": [
                            effective_core_version(),
                            None if core is None else core.info.version,
                        ],
                        "plugin": None if record is None else [
                            record.info.source,
                            record.info.version,
                            record.info.state.value,
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

uvicorn.Server.serve = serve
import main
main.main()
"""


def start(root: Path, sdk: str, name: str) -> dict:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AUTO_MAS_") or key == "AUTO_MAS_UV_EXE"
    }
    env.update(
        PYTHONPATH=str(REPO),
        PYTHONIOENCODING="utf-8",
        AUTO_MAS_ENV=sdk,
        AUTO_MAS_SUPERVISED="1",
    )
    if sdk == "development":
        env["AUTO_MAS_DEV_PLUGINS"] = "auto_mas_core"
    out = root.parent / f"{root.name}-{name}.json"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _RUN_MAIN, str(out)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=360,
    )
    if proc.returncode or not out.is_file():
        raise SystemExit(f"{sdk}/{name} 启动异常：\n{proc.stderr[-4000:]}")
    return json.loads(out.read_text(encoding="utf-8"))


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


def echoed(value: object, needle: str, path: str = "") -> list[str]:
    """列出健康响应里原样带出 ``needle`` 的字段。"""
    if isinstance(value, dict):
        return [
            hit
            for key, item in value.items()
            for hit in echoed(item, needle, f"{path}.{key}" if path else key)
        ]
    if isinstance(value, list):
        return [hit for item in value for hit in echoed(item, needle, f"{path}[]")]
    return [path] if isinstance(value, str) and needle in value else []


LEAKS: dict[str, list[str]] = {}


def contract(result: dict, root: Path) -> dict | None:
    """健康响应整体有上限，登记能力键；缺包项不回显插件异常正文或本地路径。"""
    health = result["health"]
    assert result["size"] < HEALTH_LIMIT, result["size"]
    assert health["capabilities"]["businessReadinessStages"] == 1, health
    failure = health.get("businessFailure")
    needles = (BROKEN, PROBE_PATH, PROBE_KEY, str(root))
    for needle in needles:
        assert not echoed((failure or {}).get("missingPlugins", []), needle), failure
    # 失败摘要与 backgroundError 同源（dev 既有，最多 300 字原文），单独记下供报告。
    hits = sorted({hit for needle in needles for hit in echoed(health, needle)})
    if hits:
        LEAKS[root.name] = hits
    return failure


def expect(result: dict, root: Path, stage: str | None, code: str | None) -> str:
    failure = contract(result, root)
    health = result["health"]
    if stage is None:
        assert health["businessStatus"] == "ready", health
        assert failure is None, failure
        return "ready"
    assert health["businessStatus"] == "failed", health
    assert failure is not None, health
    assert (failure["stage"], failure["code"]) == (stage, code), failure
    return f"failed / {stage} / {code}"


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
        expect(first, base, stage, code)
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
        for line in matrix(sdk, wheels):
            print(line, flush=True)
        for name, fields in LEAKS.items():
            print(f"{sdk} {name} 带出本地路径或异常正文的字段: {', '.join(fields)}")
