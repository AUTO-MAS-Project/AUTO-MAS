"""业务就绪用例共用的子进程启动桩：在独立进程里跑真实启动链，读回结算。

两个入口共用同一套子进程环境：源码插件只留 core（``AUTO_MAS_DEV_PLUGINS``），
已装插件只来自用例给的目录，不在进程内装包。

- ``run_startup``：在 ``PRELUDE`` 之后执行一段用例代码，走 ``Config.check_data`` /
  ``init_config``；
- ``start_main``：跑真实 ``main.main()``，服务器换成直接进入应用 lifespan，经健康接口读取结算。

另附 T05 MaaEnd 旧档的盘面工具，供缺包、撤包、补包与回退用例共用。
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import sysconfig
from contextlib import closing, suppress
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEST_PLUGINS = REPO / ".test-plugins"
T05 = REPO / "docs/testing/t05/legacy-maaend"
T05_NAMES = ("scripts.yaml", "plans.yaml", "queues.yaml")
SCRIPT, PLAN, ACCOUNT, GENERAL, QUEUE, ITEM, CONTROL = (
    f"6f2b1f31-9a44-4d13-8b9e-19f7d2c3a10{i}" for i in range(1, 8)
)
OPERATION_ID = "01K9T1S000B2C3D4E5F6G7H8J9"
HEALTH_LIMIT = 64 * 1024
# 不装插件时一次启动在本机约 6 秒、CI 约 10 秒；到点未结算按状态断言失败，
# 子进程另有收尾余量，单次最坏 60 秒。
WAIT_SECONDS = 30.0
EXIT_GRACE_SECONDS = 30.0
STARTUP_TIMEOUT = 90.0

# run_startup 的子进程开头：受管 venv 的发现范围、禁止进程内装包、数据版本读写。
PRELUDE = r"""
import asyncio
import os
import site
import sqlite3
import sys
import sysconfig
from contextlib import ExitStack, closing
from unittest.mock import AsyncMock, patch

if os.getenv("T11_MANAGED_SITE"):
    # 受管 venv 只发现它自己的 site-packages；这里换成给定目录，不拼回宿主目录。
    managed_site = os.environ["T11_MANAGED_SITE"]
    site.getsitepackages = lambda *a, **kw: [managed_site]
    purelib = sysconfig.get_path
    sysconfig.get_path = lambda name, *a, **kw: (
        managed_site if name == "purelib" else purelib(name, *a, **kw)
    )
    sys.path.insert(0, managed_site)

from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError, settle_business_failure
from app.models.config import GeneralConfig
from app.plugin import uv
from app.plugin.types import PluginState
from app.task.general.registration import build_config_handler
from app.utils import io

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
installs = []


def data_version(version=None):
    with closing(sqlite3.connect(Config.database_path)) as db, db:
        if version is not None:
            db.execute("CREATE TABLE version(v text)")
            db.execute("INSERT INTO version VALUES (?)", (version,))
        return db.execute("SELECT v FROM version").fetchone()[0]


def require_absent(*packages):
    # 宿主环境已能发现被测包时，临时目录里的缺包与补包都不成立。
    from importlib import metadata

    from packaging.utils import canonicalize_name

    wanted = {canonicalize_name(name) for name in packages}
    found = [
        f"{dist.metadata['Name']} {dist.version}（{dist.locate_file('')}）"
        for dist in metadata.distributions()
        if canonicalize_name(dist.metadata["Name"] or "") in wanted
    ]
    if found:
        raise SystemExit("前置条件不符：宿主环境已能发现被测包：" + "；".join(found))


def no_install(unavailable=False):
    # 受管与已装好插件的用例不得在进程内装包；unavailable 模拟普通启动补装时拿不到包。
    async def forbidden(*args, **kwargs):
        installs.append("install")
        if unavailable:
            raise OSError("wheel unavailable")
        raise AssertionError("不得在进程内装包")

    stack = ExitStack()
    stack.enter_context(patch.object(uv, "install", forbidden))
    if not unavailable:
        stack.enter_context(patch.object(Plugin, "install", forbidden))
    stack.enter_context(patch.object(uv, "prepare_environment", AsyncMock()))
    return stack


def missing_of(error):
    return [
        (item.plugin_name, item.package_name, item.reason)
        for item in settle_business_failure(error).missing
    ]


async def main(run):
    # 与 main.py 的正常退出一致：失败也照常停插件、把配置与注册表刷盘。
    from app.config import config_manager

    try:
        await run()
    finally:
        await Plugin.shutdown()
        await config_manager.flush()
"""

# start_main 的子进程：服务器换成直接进入应用 lifespan，经 ASGI 读健康接口，不监听端口；
# 插件环境同步（uv）换成空操作。第一次导入 Config 时记下盘面，供回退用例核对还原时机。
_MAIN = r"""
import asyncio, json, os, sys, time
from pathlib import Path
from unittest.mock import AsyncMock, patch

out, wait = Path(sys.argv[1]), float(sys.argv[2])
progress = out.with_suffix(".progress.json")
plugin_id = sys.argv[3] or None
setup = sys.argv[4]
seen = {}


class ObserveConfig:
    def find_spec(self, fullname, path, target=None):
        if fullname == "app.core.config" and not seen:
            import sqlite3
            from contextlib import closing

            for name in ("config/scripts.yaml", "history/note.txt"):
                if Path(name).is_file():
                    seen[name] = Path(name).read_text(encoding="utf-8")
            if Path("data/data.db").is_file():
                with closing(sqlite3.connect("data/data.db")) as db:
                    seen["db"] = db.execute("SELECT v FROM version").fetchone()[0]
        return None


sys.meta_path.insert(0, ObserveConfig())

import httpx
import uvicorn


async def serve(self, sockets=None):
    from app.core import Config
    from app.plugin import uv
    from app.plugin.runtime.core_version import current_core_version

    exec(setup, {"__name__": "t11_setup"})
    app = self.config.app
    with patch.object(uv, "prepare_environment", AsyncMock()):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://t11"
            ) as client:
                deadline = time.monotonic() + wait
                while True:
                    response = await client.get("/api/core/health")
                    health = response.json()
                    # 每轮记下业务状态：子进程超时或崩溃时，用例的失败信息能带上它。
                    progress.write_text(json.dumps({
                        key: health.get(key)
                        for key in ("businessStatus", "businessMessage", "backgroundError")
                    }, ensure_ascii=False), encoding="utf-8")
                    if health["businessStatus"] not in ("starting", "running"):
                        break
                    if time.monotonic() > deadline:
                        break
                    await asyncio.sleep(0.2)
            record = plugin_id and Config.plugin_registry.by_name(plugin_id)
            result = {
                "health": health,
                "size": len(response.content),
                "seen": seen,
                "core": current_core_version(),
                "plugin": None if not record else [
                    record.info.source,
                    record.info.version,
                    record.info.state.value,
                    record.info.enabled,
                ],
            }
    out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


uvicorn.Server.serve = serve
import main

main.main()
"""


def _env(
    *,
    sdk: str = "development",
    managed: bool = False,
    app_root: Path | None = None,
    managed_site: Path | None = None,
    pythonpath: tuple[Path, ...] = (),
) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AUTO_MAS_") or key == "AUTO_MAS_UV_EXE"
    }
    env.update(
        PYTHONPATH=os.pathsep.join(map(str, (REPO, *pythonpath))),
        PYTHONIOENCODING="utf-8",
        AUTO_MAS_ENV=sdk,
    )
    if sdk == "development":
        env["AUTO_MAS_DEV_PLUGINS"] = "auto_mas_core"
    if managed:
        env["AUTO_MAS_OPERATION_ID"] = OPERATION_ID
        env["AUTO_MAS_APP_ROOT"] = str(app_root)
    if managed_site is not None:
        env["T11_MANAGED_SITE"] = str(managed_site)
    return env


def require_test_plugins() -> Path:
    if not (TEST_PLUGINS / "auto_mas_maaend_adapter").is_dir():
        raise AssertionError(
            "缺少 .test-plugins：先运行 scripts/prepare_test_plugins.py"
        )
    return TEST_PLUGINS


def run_startup(
    cwd: Path,
    body: str,
    *,
    managed: bool = False,
    managed_site: Path | None = None,
    plugins_on_path: bool = False,
    args: tuple[str, ...] = (),
    timeout: float = STARTUP_TIMEOUT,
) -> None:
    """以 ``cwd`` 为数据目录执行 ``PRELUDE`` 加 ``body``，非零退出即失败。

    ``managed`` 带操作编号启动；``managed_site`` 给出受管 venv 的 site-packages；
    ``plugins_on_path`` 让普通启动经 ``sys.path`` 看到 ``.test-plugins``。
    """
    env = _env(
        managed=managed,
        app_root=cwd / "app-root",
        managed_site=managed_site,
        pythonpath=(require_test_plugins(),) if plugins_on_path else (),
    )
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", PRELUDE + body, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if result.returncode:
        raise AssertionError(result.stdout[-4000:] + result.stderr[-4000:])


def start_main(
    root: Path,
    name: str,
    *,
    sdk: str = "development",
    setup: str = "",
    env: dict[str, str] | None = None,
    plugin_id: str | None = None,
    wait: float = WAIT_SECONDS,
) -> dict:
    """以 ``root`` 为工作目录跑一次 ``main.main()``，返回健康响应与盘面观察。

    ``setup`` 在进入 lifespan 前执行，用来注入失败；``env`` 补充或覆盖环境变量；
    给了 ``plugin_id`` 时另返回该插件的来源、版本、状态与启用意图。到点仍未结算时照常
    返回，由调用方按状态断言；子进程总时限为 ``wait`` 加退出余量。结果写在 ``root``
    下的 ``.t11`` 里，随用例的临时目录一起清理。
    """
    environment = _env(sdk=sdk) | {"AUTO_MAS_SUPERVISED": "1"} | (env or {})
    results = root / ".t11"
    results.mkdir(exist_ok=True)
    out = results / f"{name}.json"
    progress = out.with_suffix(".progress.json")
    # 同名重跑时先清掉上次的结果，子进程没写出新结果就按启动异常处理。
    out.unlink(missing_ok=True)
    progress.unlink(missing_ok=True)
    limit = wait + EXIT_GRACE_SECONDS
    command = [sys.executable, "-X", "utf8", "-c", _MAIN, str(out), str(wait)]
    with subprocess.Popen(
        [*command, plugin_id or "", setup],
        cwd=root,
        env=environment,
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
            raise RuntimeError(
                f"{sdk}/{name} 启动超过 {limit:.0f} 秒未退出；{_last_status(progress)}"
            ) from error
    if proc.returncode or not out.is_file():
        raise RuntimeError(
            f"{sdk}/{name} 启动异常（退出码 {proc.returncode}）；"
            f"{_last_status(progress)}\n{stderr[-4000:]}"
        )
    return json.loads(out.read_text(encoding="utf-8"))


def _last_status(progress: Path) -> str:
    """子进程最后一次从健康接口读到的业务状态，没读到时如实说明。"""
    try:
        status = json.loads(progress.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "健康接口未返回业务状态"
    return (
        f"businessStatus={status.get('businessStatus')!r}，"
        f"businessMessage={status.get('businessMessage')!r}，"
        f"backgroundError={status.get('backgroundError')!r}"
    )


def kill_tree(proc: subprocess.Popen) -> None:
    """先结束子进程的全部后代，再结束子进程本身。"""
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


def expect(
    result: dict, stage: str | None, code: str | None, needles: tuple[str, ...] = ()
) -> dict | None:
    """核对健康响应的体量、能力键与结算；``stage`` 为 None 表示必须就绪。

    缺包清单不得回显 ``needles`` 中的任何一项。返回 ``businessFailure``。
    """
    health = result["health"]
    assert result["size"] < HEALTH_LIMIT, result["size"]
    assert health["capabilities"]["businessReadinessStages"] == 1, health
    failure = health.get("businessFailure")
    for needle in needles:
        assert not echoed((failure or {}).get("missingPackages", []), needle), failure
    if stage is None:
        assert health["businessStatus"] == "ready", health
        assert failure is None, failure
        return None
    assert health["businessStatus"] == "failed", health
    assert failure is not None, health
    assert (failure["stage"], failure["code"]) == (stage, code), failure
    return failure


# ---- T05 MaaEnd 旧档 ----


def legacy_root(root: Path, version: str = "v2.2") -> Path:
    """在 ``root`` 下放好 T05 的三份配置和只记录 ``version`` 的数据库。"""
    shutil.copytree(T05, root / "config")
    (root / "data").mkdir()
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES (?)", (version,))
    return root


def data_version(root: Path) -> str:
    with closing(sqlite3.connect(root / "data/data.db")) as db:
        return db.execute("SELECT v FROM version").fetchone()[0]


def snapshot(root: Path) -> dict[str, bytes]:
    return {name: (root / "config" / name).read_bytes() for name in T05_NAMES}


def check_references(root: Path) -> None:
    """迁移后 UID、账号、计划和队列引用仍能互相定位。"""
    import yaml

    scripts, plans, queues = (
        yaml.safe_load((root / "config" / name).read_text(encoding="utf-8"))["data"]
        for name in T05_NAMES
    )
    account = scripts[SCRIPT]["UserData"]["data"][ACCOUNT]
    assert account["Info"]["SanityMode"] == PLAN, account
    assert plans[PLAN]["ALL"]["Key"]["OperatorProgression"] == "T-Creds"
    assert GENERAL in scripts
    items = queues[QUEUE]["QueueItem"]
    assert [item["uid"] for item in items["order"]] == [ITEM, CONTROL]
    assert items["data"][ITEM]["Info"]["ScriptId"] == SCRIPT
    assert items["data"][CONTROL]["Info"]["ScriptId"] == GENERAL


def site_of(root: Path, managed: bool) -> Path:
    """普通启动的插件目录，或按当前平台 venv 布局的受管 site-packages。"""
    if managed:
        venv = root / "app-root/runtime/environment/venv"
        return Path(
            sysconfig.get_path(
                "purelib", "venv", vars={"base": str(venv), "platbase": str(venv)}
            )
        )
    return root / "plugins/pypi/site-packages"


def copy_maaend(site: Path) -> None:
    """把 ``.test-plugins`` 里的 MaaEnd 适配包与解析库原样放进 ``site``。"""
    source = require_test_plugins()
    site.mkdir(parents=True, exist_ok=True)
    for pattern in (
        "auto_mas_maaend_adapter",
        "auto_mas_maaend_adapter-*.dist-info",
        "maafw_interface",
        "auto_mas_maafw_interface-*.dist-info",
    ):
        (path,) = source.glob(pattern)
        if not (site / path.name).exists():
            shutil.copytree(path, site / path.name)


def remove_maaend(site: Path) -> None:
    """按 RECORD 撤掉 MaaEnd 适配包，模拟非主动缺包；共享的解析库保留。"""
    (dist,) = site.glob("auto_mas_maaend_adapter-*.dist-info")
    tops = {
        line.split(",", 1)[0].split("/", 1)[0]
        for line in (dist / "RECORD").read_text(encoding="utf-8").splitlines()
        if line
    }
    for name in tops:
        path = site / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()


def forget_plugin(root: Path, plugin_id: str) -> None:
    """从插件注册表删掉一条记录，模拟注册表里从没登记过它的 v2.3 旧档。"""
    import yaml

    path = root / "config" / "plugin_registry.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    (uid,) = (
        uid
        for uid, entry in document["data"].items()
        if entry["info"]["plugin_name"] == plugin_id
    )
    del document["data"][uid]
    document["order"] = [item for item in document["order"] if item["uid"] != uid]
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
