"""用 T05 MaaEnd 旧档和发行 wheel 复现缺包、补包、撤包、加载失败与重装。"""

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import sysconfig
from contextlib import chdir, closing
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
FIXTURE = REPO / "docs/testing/t05/legacy-maaend"
NAMES = ("scripts.yaml", "plans.yaml", "queues.yaml")
OPERATION_ID = "01K9T1M000C3D4E5F6G7H8J9K0"


def site_of(root: Path, managed: bool) -> Path:
    if managed:
        venv = root / "app/runtime/environment/venv"
        vars = {"base": str(venv), "platbase": str(venv)}
        return Path(sysconfig.get_path("purelib", "venv", vars=vars))
    return root / "plugins/pypi/site-packages"


async def start(managed: bool) -> dict:
    from app.core import Config, Plugin
    from app.core.business_readiness import settle_business_failure
    from app.models.config import GeneralConfig
    from app.plugin import uv
    from app.task.general.registration import build_config_handler

    Config.bind_script_config_handler(GeneralConfig, build_config_handler())
    installs = []

    async def unavailable(*args, **kwargs):
        installs.append("install")
        raise OSError("MaaEnd wheel unavailable")

    try:
        with (
            patch.object(uv, "prepare_environment", AsyncMock()),
            patch.object(uv, "install", unavailable),
        ):
            await Config.check_data(prepare_plugins=Plugin.initialize)
        result = {"ok": True}
    except Exception as error:
        result = {"ok": False, **settle_business_failure(error).to_health()}
    finally:
        await Plugin.shutdown()
    record = Config.plugin_registry.by_name("maaend_adapter")
    result["installs"] = installs
    result["plugin"] = (
        None if record is None else [record.info.state.value, record.info.enabled]
    )
    return result


def child(root: Path, managed: bool, out: Path) -> None:
    for key in list(os.environ):
        if key.startswith("AUTO_MAS_") and key != "AUTO_MAS_UV_EXE":
            del os.environ[key]
    os.environ.update(AUTO_MAS_ENV="development", AUTO_MAS_DEV_PLUGINS="auto_mas_core")
    if managed:
        # Runtime 批次把插件装进受管 venv；受管启动只发现这个目录。
        import site

        managed_site = str(site_of(root, True))
        os.environ.update(
            AUTO_MAS_OPERATION_ID=OPERATION_ID, AUTO_MAS_APP_ROOT=str(root / "app")
        )
        site.getsitepackages = lambda *a, **kw: [managed_site]
        sys.path.insert(0, managed_site)
    sys.path.insert(0, str(REPO))
    with chdir(root):
        out.write_text(json.dumps(asyncio.run(start(managed))), encoding="utf-8")


def run(root: Path, managed: bool) -> dict:
    out = root.parent / "result.json"
    process = get_context("spawn").Process(target=child, args=(root, managed, out))
    process.start()
    process.join()
    if process.exitcode:
        raise SystemExit(process.exitcode)
    return json.loads(out.read_text(encoding="utf-8"))


def install(site: Path, wheels: list[Path]) -> None:
    command = ["uv", "pip", "install", "--python", sys.executable, "--offline"]
    command += ["--no-deps", "--target", str(site), *map(str, wheels)]
    subprocess.run(command, check=True, capture_output=True)


def remove_adapter(site: Path) -> None:
    (dist,) = site.glob("auto_mas_maaend_adapter-*.dist-info")
    for line in (dist / "RECORD").read_text(encoding="utf-8").splitlines():
        path = site / line.split(",", 1)[0].split("/", 1)[0]
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()


def forget_adapter(root: Path) -> None:
    import yaml

    path = root / "config/plugin_registry.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    (uid,) = (
        k
        for k, v in document["data"].items()
        if v["info"]["plugin_name"] == "maaend_adapter"
    )
    del document["data"][uid]
    document["order"] = [item for item in document["order"] if item["uid"] != uid]
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")


MISSING = "plugin_load / BUSINESS_REQUIRED_PLUGIN_MISSING"
READY = "ready, MaaEnd ['enabled', True]"


def summary(result: dict) -> str:
    if result["ok"]:
        return f"ready, MaaEnd {result['plugin']}"
    items = [(m["pluginId"], m["reason"]) for m in result["missingPackages"]]
    return f"{result['stage']} / {result['code']} {items}"


def scenario(managed: bool, wheels: list[Path]) -> None:
    mode = "managed" if managed else "ordinary"
    with TemporaryDirectory(prefix=f"automas-t11-{mode}-") as folder:
        root = Path(folder) / "user"
        shutil.copytree(FIXTURE, root / "config")
        (root / "data").mkdir()
        with closing(sqlite3.connect(root / "data/data.db")) as db, db:
            db.execute("CREATE TABLE version(v text)")
            db.execute("INSERT INTO version VALUES ('v2.2')")
        site = site_of(root, managed)
        site.mkdir(parents=True)

        def reinstall() -> None:
            remove_adapter(site)
            install(site, wheels[:1])

        def forget_and_reinstall() -> None:
            remove_adapter(site)
            forget_adapter(root)
            install(site, wheels[:1])

        # 普通启动仍走旧档升级的进程内补装，装不上时没有缺包清单。
        first = (
            f"{MISSING} [('maaend_adapter', 'not_installed')]"
            if managed
            else "plugin_load / BUSINESS_PLUGIN_LOAD_FAILED []"
        )
        steps = [
            ("v2.2 旧档、MaaEnd 不在环境", lambda: None, first, "v2.2"),
            ("补包后启动", lambda: install(site, wheels), READY, "v2.3"),
            (
                "迁移后撤掉适配包",
                lambda: remove_adapter(site),
                f"{MISSING} [('maaend_adapter', 'not_installed')]",
                "v2.3",
            ),
            (
                "包在但导入失败",
                lambda: break_adapter(site, wheels),
                f"{MISSING} [('maaend_adapter', 'load_failed')]",
                "v2.3",
            ),
            ("撤包重装", reinstall, READY, "v2.3"),
            ("注册表无记录时补包", forget_and_reinstall, READY, "v2.3"),
        ]
        for name, prepare, expected, version in steps:
            prepare()
            before = {n: (root / "config" / n).read_bytes() for n in NAMES}
            result = run(root, managed)
            line = summary(result)
            with closing(sqlite3.connect(root / "data/data.db")) as db:
                actual = db.execute("SELECT v FROM version").fetchone()[0]
            assert (line, actual) == (expected, version), (name, line, actual)
            if not result["ok"]:
                after = {n: (root / "config" / n).read_bytes() for n in NAMES}
                assert before == after, f"{name}: 失败后配置有改动"
            print(f"{mode} {name}: {line}，数据版本 {actual}")


def break_adapter(site: Path, wheels: list[Path]) -> None:
    install(site, wheels[:1])
    package = site / "auto_mas_maaend_adapter" / "__init__.py"
    source = package.read_text(encoding="utf-8")
    # uv 从缓存硬链接安装：先断开链接再写，不能改到缓存里的原件。
    package.unlink()
    package.write_text(
        'raise ImportError("t11 broken adapter")\n' + source, encoding="utf-8"
    )


if __name__ == "__main__":
    from packaging.utils import parse_wheel_filename

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("adapter", type=Path)
    parser.add_argument("interface", type=Path)
    args = parser.parse_args()
    if parse_wheel_filename(args.adapter.name)[0] != "auto-mas-maaend-adapter":
        parser.error("请提供 MaaEnd wheel")
    for managed in (False, True):
        scenario(managed, [args.adapter.resolve(), args.interface.resolve()])
