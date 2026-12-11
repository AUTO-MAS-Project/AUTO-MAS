"""在子进程里跑真实 ``main.main()`` 与应用 lifespan，经健康接口读取业务就绪结算。

pytest 用例与 ``docs/testing/t11/check_sdk_matrix.py`` 共用这里的启动与断言。
"""

import json
import os
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HEALTH_LIMIT = 64 * 1024
# 等待业务结算的默认上限，供手动矩阵装真实 wheel 时用；本机一次启动约 6 秒。
WAIT_SECONDS = 240.0
# 子进程启动、导入与退出另留的余量：超过等待上限加余量即判启动异常，不会挂住。
EXIT_GRACE_SECONDS = 60.0

# 服务器换成直接进入应用 lifespan，经 ASGI 读健康接口，不监听端口；
# 插件环境同步（uv）换成空操作，插件已按旧档布局装好或没有插件。
_RUN_MAIN = r"""
import asyncio, json, sys, time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import uvicorn

out = Path(sys.argv[1])
wait = float(sys.argv[2])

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
                deadline = time.monotonic() + wait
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


def start(root: Path, sdk: str, name: str, *, wait: float = WAIT_SECONDS) -> dict:
    """以 ``root`` 为工作目录启动一次后端，返回健康响应与插件、宿主 SDK 状态。

    ``wait`` 是等待业务状态离开 starting/running 的上限；到点仍未结算时照常返回，
    由调用方按状态断言失败。子进程总时限为 ``wait`` 加退出余量。
    """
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
    limit = wait + EXIT_GRACE_SECONDS
    with subprocess.Popen(
        [sys.executable, "-X", "utf8", "-c", _RUN_MAIN, str(out), str(wait)],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        try:
            _, stderr = proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired as error:
            kill_tree(proc)
            proc.communicate()
            raise RuntimeError(f"{sdk}/{name} 启动超过 {limit:.0f} 秒未退出") from error
    if proc.returncode or not out.is_file():
        raise RuntimeError(f"{sdk}/{name} 启动异常：\n{stderr[-4000:]}")
    return json.loads(out.read_text(encoding="utf-8"))


def kill_tree(proc: subprocess.Popen) -> None:
    """先结束子进程的全部后代，再结束子进程本身。

    ``subprocess`` 超时只结束直接子进程，后代会残留并占着输出管道。
    """
    import psutil

    try:
        children = psutil.Process(proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    for child in children:
        with suppress(psutil.NoSuchProcess):
            child.kill()
    proc.kill()
    psutil.wait_procs(children, timeout=10)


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


def contract(result: dict, needles: tuple[str, ...] = ()) -> dict | None:
    """健康响应整体有上限，登记能力键；缺包项不回显 ``needles`` 中的任何一项。"""
    health = result["health"]
    assert result["size"] < HEALTH_LIMIT, result["size"]
    assert health["capabilities"]["businessReadinessStages"] == 1, health
    failure = health.get("businessFailure")
    for needle in needles:
        assert not echoed((failure or {}).get("missingPlugins", []), needle), failure
    return failure


def expect(
    result: dict, stage: str | None, code: str | None, needles: tuple[str, ...] = ()
) -> str:
    """按预期阶段与错误码核对结算；``stage`` 为 None 表示必须就绪。"""
    failure = contract(result, needles)
    health = result["health"]
    if stage is None:
        assert health["businessStatus"] == "ready", health
        assert failure is None, failure
        return "ready"
    assert health["businessStatus"] == "failed", health
    assert failure is not None, health
    assert (failure["stage"], failure["code"]) == (stage, code), failure
    return f"failed / {stage} / {code}"
