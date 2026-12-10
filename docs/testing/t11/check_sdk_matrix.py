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
HEALTH_LIMIT = 64 * 1024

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

    with patch.object(uv, "prepare_environment", AsyncMock()):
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
    package.write_text(f'raise ImportError("{BROKEN} {root}")\n' + source, "utf-8")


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
    for needle in (BROKEN, str(root)):
        assert not echoed((failure or {}).get("missingPlugins", []), needle), failure
    # 失败摘要与 backgroundError 同源（dev 既有，最多 300 字原文），单独记下供报告。
    hits = sorted(
        {hit for needle in (BROKEN, str(root)) for hit in echoed(health, needle)}
    )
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


def matrix(sdk: str, wheels: list[Path]) -> list[str]:
    report = []
    with TemporaryDirectory(prefix=f"automas-t11-{sdk[:4]}-") as folder:
        base = legacy_root(Path(folder), wheels)

        # 旧档首次启动：插件接手并迁至 v2.3。
        first = start(base, sdk, "first")
        contract(first, base)
        report.append(f"{sdk} 旧档首次启动: {describe(first)}")
        if first["health"]["businessStatus"] != "ready":
            # 宿主 SDK 不满足 wheel 声明的 SDK 约束：插件加载被拒，配置不动。
            failure = first["health"]["businessFailure"]
            assert failure["stage"] == "plugin_load", failure
            for name in ("scripts.yaml", "plans.yaml", "queues.yaml"):
                assert (base / "config" / name).read_bytes() == (
                    FIXTURE / name
                ).read_bytes()
            # 改用开发态迁出的 v2.3 旧档，看迁移后的必需插件核对。
            migrated = legacy_root(Path(folder), wheels, "migrated")
            expect(start(migrated, "development", "migrate"), migrated, None, None)
            root = clone(migrated, "release")
            result = start(root, sdk, "release")
            line = expect(
                result, root, "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
            )
            (item,) = result["health"]["businessFailure"]["missingPlugins"]
            assert (item["pluginName"], item["reason"]) == (
                "maaend_adapter",
                "load_failed",
            ), item
            assert item["errorType"] == "PluginPrecheckError", item
            report.append(
                f"{sdk} 开发态迁移后的旧档再启动: {line}, "
                f"{item['pluginName']} {item['reason']} errorType={item['errorType']}"
            )
            return report

        root = clone(base, "ready")
        report.append(
            f"{sdk} 迁移后再启动: {expect(start(root, sdk, 'ready'), root, None, None)}"
        )

        root = clone(base, "plugin_load")
        break_adapter(root)
        result = start(root, sdk, "plugin_load")
        line = expect(result, root, "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING")
        (item,) = result["health"]["businessFailure"]["missingPlugins"]
        assert (item["pluginName"], item["reason"]) == ("maaend_adapter", "load_failed")
        assert item["errorType"] == "PluginPrecheckError", item
        report.append(f"{sdk} 加载失败: {line}, errorType={item['errorType']}")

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
    if parse_wheel_filename(args.adapter.name)[0] != "auto-mas-maaend-adapter":
        parser.error("请提供 MaaEnd wheel")
    wheels = [args.adapter.resolve(), args.interface.resolve()]
    require_clean_host(wheels)
    for sdk in args.sdk or ["development", "production"]:
        LEAKS.clear()
        for line in matrix(sdk, wheels):
            print(line, flush=True)
        for name, fields in LEAKS.items():
            print(f"{sdk} {name} 带出本地路径或异常正文的字段: {', '.join(fields)}")
