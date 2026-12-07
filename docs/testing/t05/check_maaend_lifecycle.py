"""复现 T05 的 MaaEnd 旧档接手、缺包、停用和重新启用。"""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
HOST = HERE.parents[2]
FIXTURE = HERE / "legacy-maaend"
CONFIG_FILES = ("scripts.yaml", "plans.yaml", "queues.yaml")
TEMP_PREFIX = "auto-mas-t05-"
CHILD_ROOT = "AUTO_MAS_T05_LIFECYCLE_ROOT"
PROFILE_MARKER = ".t05-maaend-sample"
PROFILE_MARKER_CONTENT = b"T05 MaaEnd legacy v2.2\n"
CORE_VERSION = "5.10.0b2"
PLUGIN_NAME = "maaend_adapter"
PACKAGE = "auto-mas-maaend-adapter"
PLUGIN_VERSION = "1.0.0.dev1"
PLUGIN_SHA256 = "9b8d0a17c1a210812e345927488da183535924d4c8ca35d3cc9f4fd9210245e3"
INTERFACE_WHEEL = "auto_mas_maafw_interface-0.3.0-py3-none-any.whl"
INTERFACE_SHA256 = "1e09e6fa6753acb7678e2ae1cdaa76eb73ce619afa791e7d1087b4cec4febcb5"
UID = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a10"
SCRIPT, PLAN, ACCOUNT, GENERAL, QUEUE, MAAEND_ITEM, GENERAL_ITEM = (
    f"{UID}{index}" for index in range(1, 8)
)


def seed(root: Path) -> None:
    if root.exists() and any(root.iterdir()):
        raise SystemExit(f"样本目录必须为空：{root}")
    config = root / "config"
    config.mkdir(parents=True)
    for name in CONFIG_FILES:
        shutil.copyfile(FIXTURE / name, config / name)
    data = root / "data"
    data.mkdir()
    with closing(sqlite3.connect(data / "data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES (?)", ("v2.2",))
    (root / PROFILE_MARKER).write_bytes(PROFILE_MARKER_CONTENT)


def data_version(root: Path) -> str | None:
    database = (root / "data" / "data.db").as_uri()
    with closing(sqlite3.connect(f"{database}?mode=ro", uri=True)) as db:
        row = db.execute("SELECT v FROM version").fetchone()
        return row[0] if row else None


def require_seeded_child_root() -> None:
    root = Path.cwd().resolve()
    if (
        os.environ.get(CHILD_ROOT) != str(root)
        or root.parent != Path(tempfile.gettempdir()).resolve()
        or not root.name.startswith(TEMP_PREFIX)
    ):
        raise SystemExit("迁移阶段只能在复现脚本创建的 T05 临时目录中运行")

    # 写入位置必须留在样本目录，且旧档完整，才能导入会初始化配置的宿主模块。
    paths = [
        root / name
        for name in ("config", "data", "plugins", "debug", "history", "temp", "script")
    ]
    files = [root / "config" / name for name in CONFIG_FILES]
    marker = root / PROFILE_MARKER
    paths.extend(
        [marker, *files, root / "data" / "data.db", root / "plugins/pypi/site-packages"]
    )
    try:
        seeded = (
            all(path.resolve() == path for path in paths)
            and marker.read_bytes() == PROFILE_MARKER_CONTENT
            and all(
                file.read_bytes() == (FIXTURE / file.name).read_bytes()
                for file in files
            )
            and data_version(root) == "v2.2"
        )
    except (OSError, sqlite3.Error):
        seeded = False
    if not seeded:
        raise SystemExit("T05 临时目录缺少完整的 v2.2 样本")


def report(stage: str, **result: object) -> None:
    print(json.dumps({"stage": stage, **result}, ensure_ascii=False), flush=True)


def require_sha256(wheel: Path, expected: str) -> None:
    actual = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if actual != expected:
        raise SystemExit(f"{wheel.name} SHA-256 不匹配：预期 {expected}，实际 {actual}")


def check_wheel(wheel: Path) -> None:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name, parse_wheel_filename

    name, version, _, _ = parse_wheel_filename(wheel.name)
    if (str(name), str(version)) != (PACKAGE, PLUGIN_VERSION):
        raise SystemExit(f"请提供 {PACKAGE}=={PLUGIN_VERSION} 的 wheel")
    require_sha256(wheel, PLUGIN_SHA256)
    with ZipFile(wheel) as archive:
        (metadata_path,) = (
            item for item in archive.namelist() if item.endswith(".dist-info/METADATA")
        )
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
    if (
        canonicalize_name(metadata.get("Name", "")) != PACKAGE
        or metadata.get("Version") != PLUGIN_VERSION
    ):
        raise SystemExit("wheel 文件名与发行元数据不一致")
    core = [
        req
        for req in map(Requirement, metadata.get_all("Requires-Dist", ()))
        if canonicalize_name(req.name) == "auto-mas-core"
    ]
    if (
        len(core) != 1
        or str(core[0].specifier) != f"=={CORE_VERSION}"
        or core[0].marker
        or core[0].url
        or core[0].extras
    ):
        raise SystemExit(f"候选 wheel 必须声明 auto-mas-core=={CORE_VERSION}：{core}")
    report(
        "wheel",
        filename=wheel.name,
        sha256=PLUGIN_SHA256,
    )


def check_phase(phase: str) -> None:
    require_seeded_child_root()
    sys.path.insert(0, str(HOST))
    from packaging.version import Version

    from app.config import config_manager
    from app.core import Config, Plugin
    from app.models.config import GeneralConfig
    from app.plugin import uv
    from app.plugin.types import PluginState
    from app.plugin.uv.environment import effective_core_version
    from app.task.general.registration import build_config_handler
    from app.utils import io

    Config.bind_script_config_handler(GeneralConfig, build_config_handler())
    assert Version(effective_core_version()) == Version(CORE_VERSION)
    originals = {name: (FIXTURE / name).read_bytes() for name in CONFIG_FILES}

    async def snapshot(stage: str, plugin_uid: str) -> None:
        await config_manager.flush()
        record = Config.plugin_registry.by_name(PLUGIN_NAME)
        assert record is not None and str(record.uid) == plugin_uid
        script = Config.ScriptConfig.get(SCRIPT)
        account = script.users.get(ACCOUNT) if script is not None else None
        plan = Config.PlanConfig.get(PLAN)
        queue = Config.QueueConfig[QUEUE]
        assert str(queue.uid) == QUEUE
        queue_items = [
            [str(item.uid), str(item.Info.ScriptId)]
            for item in queue.QueueItem.values()
        ]
        assert [item_uid for item_uid, _ in queue_items] == [MAAEND_ITEM, GENERAL_ITEM]
        saved = {
            name: io.read_dict_file(Config.config_path / name)["data"]
            for name in CONFIG_FILES
        }
        saved_queue = saved["queues.yaml"][QUEUE]["QueueItem"]
        assert saved_queue["order"] == [
            {"uid": item_uid, "type": "QueueItem"} for item_uid, _ in queue_items
        ]
        assert all(
            str(saved_queue["data"][item_uid]["Info"]["ScriptId"]) == script_uid
            for item_uid, script_uid in queue_items
        )
        assert Config.ScriptConfig[GENERAL].Info.Name == "T05 通用托管"
        assert queue_items[1] == [GENERAL_ITEM, GENERAL]
        assert (SCRIPT in saved["scripts.yaml"]) == (script is not None)
        assert (PLAN in saved["plans.yaml"]) == (plan is not None)
        if account is not None:
            saved_account = saved["scripts.yaml"][SCRIPT]["UserData"]["data"][ACCOUNT]
            assert str(saved_account["Info"]["SanityMode"]) == str(
                account.Info.SanityMode
            )
        assert all(
            (Config.config_path / "legacy-maaend-plugin" / name).read_bytes() == content
            for name, content in originals.items()
        )
        report(
            stage,
            version=data_version(Config.work_path),
            plugin_uid=str(record.uid),
            state=record.info.state.value,
            script=SCRIPT if script is not None else None,
            account=ACCOUNT if account is not None else None,
            account_plan=str(account.Info.SanityMode) if account is not None else None,
            plan=PLAN if plan is not None else None,
            queue=QUEUE,
            queue_items=queue_items,
            backup_matches=True,
        )

    async def verify() -> None:
        # 只替换联网安装与环境求解边界。宿主仍实际执行发现、加载、迁移和启停。
        try:
            with patch.object(uv, "prepare_environment", AsyncMock()):
                if phase == "missing":
                    unavailable = OSError("T05: MaaEnd wheel unavailable")
                    install = AsyncMock(side_effect=unavailable)
                    with patch.object(uv, "install", install):
                        try:
                            await Config.check_data(prepare_plugins=Plugin.initialize)
                        except OSError as error:
                            if error is not unavailable:
                                raise
                        else:
                            raise AssertionError("缺包时迁移应当中止")
                    assert install.await_args.args == (PACKAGE,)
                    assert Config.plugin_registry.by_name(PLUGIN_NAME) is None
                    assert data_version(Config.work_path) == "v2.2"
                    assert all(
                        (Config.config_path / name).read_bytes() == content
                        for name, content in originals.items()
                    )
                    report("missing", version="v2.2", originals_match=True)
                    return

                await Config.check_data(prepare_plugins=Plugin.initialize)
                record = Config.plugin_registry.by_name(PLUGIN_NAME)
                assert record is not None and record.info.state == PluginState.ENABLED
                assert (
                    record.info.source == "installed"
                    and record.info.version == PLUGIN_VERSION
                )
                assert data_version(Config.work_path) == "v2.3"
                script = Config.ScriptConfig[SCRIPT]
                assert type(script).__module__.startswith("auto_mas_maaend_adapter.")
                assert script.Info.Name == "T05 旧 MaaEnd 托管"
                account = script.users[ACCOUNT]
                assert account.Info.Name == "T05 旧 MaaEnd 账号"
                assert str(account.Info.SanityMode) == PLAN
                plan = Config.PlanConfig[PLAN]
                assert plan.Info.Name == "T05 旧 MaaEnd 计划"
                assert plan.ALL.Key.OperatorProgression == "T-Creds"
                assert [
                    (str(item.uid), str(item.Info.ScriptId))
                    for item in Config.QueueConfig[QUEUE].QueueItem.values()
                ] == [(MAAEND_ITEM, SCRIPT), (GENERAL_ITEM, GENERAL)]
                plugin_uid = str(record.uid)
                await snapshot("migrated", plugin_uid)

                await Plugin.disable(record)
                assert record.info.state == PluginState.DISABLED
                await snapshot("disabled", plugin_uid)

                await Plugin.enable(record)
                assert record.info.state == PluginState.ENABLED
                await snapshot("reenabled", plugin_uid)
        finally:
            await Plugin.shutdown()
            await config_manager.flush()

    asyncio.run(verify())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--seed-only", type=Path, metavar="目录")
    mode.add_argument(
        "--check-wheels", action="store_true", help="仅校验固定发行 wheel"
    )
    parser.add_argument("--wheel", type=Path, metavar="MaaEnd.whl")
    parser.add_argument("--dependency-wheel", type=Path, metavar="interface.whl")
    mode.add_argument(
        "--phase", choices=("missing", "installed"), help=argparse.SUPPRESS
    )
    args = parser.parse_args()
    if args.seed_only is not None:
        seed(args.seed_only.resolve())
        return
    if args.phase is not None:
        check_phase(args.phase)
        return
    if args.wheel is None or args.dependency_wheel is None:
        parser.error("请同时提供 --wheel 和 --dependency-wheel，或使用 --seed-only")

    wheel = args.wheel.resolve(strict=True)
    interface = args.dependency_wheel.resolve(strict=True)
    check_wheel(wheel)
    if interface.name != INTERFACE_WHEEL:
        raise SystemExit(f"请提供 {INTERFACE_WHEEL}")
    require_sha256(interface, INTERFACE_SHA256)
    report("dependency-wheel", filename=interface.name, sha256=INTERFACE_SHA256)
    if args.check_wheels:
        return
    with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX) as directory:
        root = Path(directory).resolve()
        seed(root)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("AUTO_MAS_")
        }
        env.update(
            AUTO_MAS_ENV="development",
            AUTO_MAS_DEV_PLUGINS="auto_mas_core",
        )
        env[CHILD_ROOT] = str(root)

        def run(phase: str) -> None:
            subprocess.run(
                [
                    sys.executable,
                    "-E",
                    "-s",
                    "-B",
                    "-X",
                    "utf8",
                    __file__,
                    "--phase",
                    phase,
                ],
                cwd=root,
                env=env,
                check=True,
                timeout=75,
            )

        run("missing")
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                sys.executable,
                "--target",
                str(root / "plugins" / "pypi" / "site-packages"),
                "--offline",
                "--no-deps",
                "--no-index",
                str(wheel),
                str(interface),
            ],
            check=True,
            timeout=45,
        )
        run("installed")


if __name__ == "__main__":
    main()
