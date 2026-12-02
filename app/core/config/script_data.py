"""托管集合变更时复制或清理宿主拥有的数据目录。"""

import shutil
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import cast
from uuid import UUID

from app.config import (
    CollectionChangeEvent,
    CollectionOrderItem,
    ConfigCollection,
    config_manager,
)
from app.core.background_tasks import run_in_worker
from app.models.config import ScriptConfigType, ScriptEntry
from app.models.script_access import script_users
from app.utils import get_logger
from app.utils.common.io import force_rmtree, read_dict_file

logger = get_logger("托管数据")
_REMOVAL_STAGING = ".script-removals"


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink() or path.is_junction()


def _delete(directory: Path) -> None:
    force_rmtree(directory)
    if _exists(directory):
        raise OSError(f"无法清理托管数据目录: {directory}")


async def copy_script_data(
    _sender: ConfigCollection[ScriptConfigType],
    event: CollectionChangeEvent,
    *,
    data_path: Path,
) -> None:
    """运行时复制才处理磁盘；失败或外层事务回退时撤销目标。"""
    args = event.add_arguments
    if args is None or args.source_uid is None or not args.regenerate_uuids:
        return
    assert (
        event.uid is not None and event.entry is not None and args.payload is not None
    )
    source = data_path / str(args.source_uid)
    if not source.exists():
        return

    entry = cast(ScriptConfigType, event.entry)
    collection_key = "users" if isinstance(entry, ScriptEntry) else "UserData"
    old_users = [
        UUID(str(item["uid"])) for item in args.payload[collection_key]["order"]
    ]
    user_uids = tuple(zip(old_users, script_users(entry).keys(), strict=True))
    target = data_path / str(event.uid)
    target.mkdir()

    async def undo_copy() -> None:
        await run_in_worker(partial(_delete, target))

    config_manager.on_rollback(undo_copy)

    def copy() -> None:
        shutil.copytree(source, target, dirs_exist_ok=True)
        for old_uid, new_uid in user_uids:
            old_directory = target / str(old_uid)
            if old_directory.exists():
                old_directory.rename(target / str(new_uid))

    await run_in_worker(copy)


async def remove_script_data(
    sender: ConfigCollection[ScriptConfigType],
    event: CollectionChangeEvent,
    *,
    data_path: Path,
) -> None:
    """提交前在同一卷移走目录，失败撤回，配置落盘后再回收。"""
    assert event.uid is not None
    directory = data_path / str(event.uid)
    if not _exists(directory):
        return

    staging = data_path / _REMOVAL_STAGING
    if staging.is_symlink() or staging.is_junction():
        raise OSError(f"托管删除暂存目录不能是链接: {staging}")
    staged = staging / directory.name
    if _exists(staged):
        raise OSError(f"托管数据目录已有待处理的删除记录: {directory}")

    def move() -> None:
        staging.mkdir(exist_ok=True)
        try:
            # Windows 上仍被句柄阻止删除的目录在这一步即拒绝。
            directory.rename(staged)
        except OSError as error:
            raise OSError(f"无法清理托管数据目录: {directory}") from error

    def restore() -> None:
        if _exists(staged):
            staged.rename(directory)
        _prune_empty_staging(staging)

    def discard() -> None:
        _delete(staged)
        _prune_empty_staging(staging)

    async def undo_remove() -> None:
        await run_in_worker(restore)

    async def finish_remove() -> None:
        if config_manager.get_file(sender) is not None:
            await config_manager.flush()
        await run_in_worker(discard)

    config_manager.on_rollback(undo_remove)
    config_manager.on_commit(finish_remove)
    await run_in_worker(move)


def _prune_empty_staging(staging: Path) -> None:
    with suppress(OSError):
        staging.rmdir()


def recover_script_removals(data_path: Path, scripts_file: Path) -> None:
    """重试未回收目录；磁盘配置仍引用的目录说明上次删除未落盘。"""
    staging = data_path / _REMOVAL_STAGING
    if not staging.is_dir() or staging.is_symlink() or staging.is_junction():
        return
    if not scripts_file.is_file():
        return
    try:
        document = read_dict_file(scripts_file)
        order, data = document["order"], document["data"]
        if not isinstance(order, list) or not isinstance(data, dict):
            raise ValueError("托管集合缺少有效的 order 或 data")
        script_uids = {CollectionOrderItem.model_validate(item).uid for item in order}
        if (
            len(script_uids) != len(order)
            or {str(uid) for uid in script_uids} != data.keys()
        ):
            raise ValueError("托管索引与数据不一致")
    except (OSError, TypeError, ValueError, KeyError):
        logger.opt(exception=True).warning("无法核对待清理目录的配置，留待下次启动")
        return
    for staged in staging.iterdir():
        try:
            uid = UUID(staged.name)
        except ValueError:
            continue
        directory = data_path / staged.name
        try:
            if uid in script_uids:
                if _exists(directory):
                    raise OSError(f"托管目录及待恢复目录都存在: {directory}")
                staged.rename(directory)
            else:
                _delete(staged)
        except OSError:
            logger.opt(exception=True).warning(f"托管目录清理未完成: {staged}")
    _prune_empty_staging(staging)
