"""用两个独立的临时旧档复现缺包和已安装 wheel 的开发态行为。"""

import argparse
import asyncio
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import chdir, closing
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "legacy-maaend"
SCRIPT, PLAN, ACCOUNT, GENERAL, QUEUE, ITEM, CONTROL = (
    f"6f2b1f31-9a44-4d13-8b9e-19f7d2c3a10{i}" for i in range(1, 8)
)


def check_originals(directory: Path) -> None:
    for file in FIXTURE.glob("*.yaml"):
        assert (directory / file.name).read_bytes() == file.read_bytes()


async def check_installed(version: str) -> None:
    from app.config import config_manager
    from app.core import Config, Plugin
    from app.utils import io

    await Config.check_data(prepare_plugins=Plugin.initialize)
    plugin = Config.plugin_registry.by_name("maaend_adapter")
    assert (plugin.info.source, plugin.info.version) == ("installed", version)
    uid = plugin.uid
    for stage in ("migrated", "disabled", "reenabled"):
        if stage == "disabled":
            await Plugin.disable(plugin)
        elif stage == "reenabled":
            await Plugin.enable(plugin)
        record = Config.plugin_registry.by_name("maaend_adapter")
        assert record.uid == uid
        assert record.info.state.value == (
            "disabled" if stage == "disabled" else "enabled"
        )
        await config_manager.flush()
        scripts, plans, queues = (
            io.read_dict_file(Config.config_path / name)["data"]
            for name in ("scripts.yaml", "plans.yaml", "queues.yaml")
        )
        migrated = stage == "migrated"
        assert (SCRIPT in scripts) == migrated
        assert (PLAN in plans) == migrated
        if migrated:
            account = scripts[SCRIPT]["users"]["data"][ACCOUNT]
            assert account["info"]["sanity_mode"] == PLAN
            assert Config.PlanConfig[PLAN].all.key.operator_progression == "T-Creds"
        items = queues[QUEUE]["QueueItem"]
        assert [item["uid"] for item in items["order"]] == [ITEM, CONTROL]
        assert items["data"][ITEM]["Info"]["ScriptId"] == (SCRIPT if migrated else "-")
        assert items["data"][CONTROL]["Info"]["ScriptId"] == GENERAL
        check_originals(Config.backup_path / "migrations/legacy-maaend-plugin")


async def verify(version: str | None) -> None:
    import pytest

    from app.config import config_manager
    from app.core import Config, Plugin
    from app.core.business_readiness import (
        REQUIRED_PLUGIN_MISSING,
        BusinessStartupError,
    )
    from app.plugin.runtime import discover
    from app.task.builtin_registration import build_builtin_script_capabilities

    for model, handler in build_builtin_script_capabilities().config_handlers:
        Config.bind_script_config_handler(model, handler)
    try:
        site = Path.cwd() / "plugins/pypi/site-packages"
        sys.path.insert(0, str(site))
        with patch.object(discover.site, "getsitepackages", return_value=[str(site)]):
            if version is None:
                with pytest.raises(BusinessStartupError) as missing:
                    await Config.check_data(prepare_plugins=Plugin.initialize)
                assert missing.value.code == REQUIRED_PLUGIN_MISSING
                assert [item.plugin_name for item in missing.value.missing] == [
                    "maaend_adapter"
                ]
                check_originals(Config.config_path)
            else:
                await check_installed(version)
        with closing(sqlite3.connect("data/data.db")) as db:
            expected = "v2.5" if version else "v2.2"
            assert db.execute("SELECT v FROM version").fetchone() == (expected,)
    finally:
        await Plugin.shutdown()
        await config_manager.flush()


def run_sample(root: Path, version: str | None) -> None:
    for key in list(os.environ):
        if key.startswith("AUTO_MAS_"):
            del os.environ[key]
    os.environ.update(AUTO_MAS_ENV="development")
    sys.path.insert(0, str(HERE.parents[2]))
    with chdir(root):
        from tests.support.windows_startup import isolated_windows_startup

        with isolated_windows_startup():
            asyncio.run(verify(version))


if __name__ == "__main__":
    from packaging.utils import parse_wheel_filename

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("adapter", type=Path)
    parser.add_argument("interface", type=Path)
    parser.add_argument("control", type=Path, help="旧档中对照托管的适配插件 wheel")
    args = parser.parse_args()
    name, version, _, _ = parse_wheel_filename(args.adapter.name)
    if name != "auto-mas-maaend-adapter":
        parser.error("请提供 MaaEnd wheel")
    for installed in (False, True):
        with TemporaryDirectory(prefix="automas-t05-") as folder:
            root = Path(folder)
            shutil.copytree(FIXTURE, root / "config")
            (root / "data").mkdir()
            with closing(sqlite3.connect(root / "data/data.db")) as db, db:
                db.execute("CREATE TABLE version(v text)")
                db.execute("INSERT INTO version VALUES ('v2.2')")
            wheels = [args.control]
            if installed:
                wheels.extend((args.adapter, args.interface))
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
                    *wheels,
                ],
                check=True,
            )
            child = get_context("spawn").Process(
                target=run_sample, args=(root, str(version) if installed else None)
            )
            child.start()
            child.join()
            if child.exitcode:
                raise SystemExit(child.exitcode)
