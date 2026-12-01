"""托管集合变更时复制或清理宿主拥有的数据目录。"""

import shutil
from functools import partial
from pathlib import Path
from tempfile import mkdtemp
from typing import cast
from uuid import UUID

from app.config import CollectionChangeEvent, ConfigCollection, config_manager
from app.core.background_tasks import run_in_worker
from app.models.config import ScriptConfigType, ScriptEntry
from app.models.script_access import script_users
from app.utils.common.io import force_rmtree


def _delete(directory: Path) -> None:
    force_rmtree(directory)
    if directory.exists() or directory.is_symlink():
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
    _sender: ConfigCollection[ScriptConfigType],
    event: CollectionChangeEvent,
    *,
    data_path: Path,
) -> None:
    """提交前实际检查删除能否完成，保留副本供部分失败或外层回退恢复。"""
    assert event.uid is not None
    directory = data_path / str(event.uid)
    if not directory.exists() and not directory.is_symlink():
        return

    backup_root = Path(mkdtemp(prefix=".script-remove-", dir=data_path))
    backup = backup_root / "data"

    async def discard_backup() -> None:
        await run_in_worker(partial(_delete, backup_root))

    def restore() -> None:
        if not directory.exists() and not directory.is_symlink():
            backup.rename(directory)
        else:
            # 原目录可能只被删掉一部分，保留尚存的占用文件。
            shutil.copytree(
                backup,
                directory,
                dirs_exist_ok=True,
                symlinks=True,
                copy_function=_restore_missing_file,
            )
        _delete(backup_root)

    try:
        if directory.is_symlink() or directory.is_junction():
            # 回收链接本身，目标不属于本事务。
            async def restore_link() -> None:
                if backup.exists() or backup.is_symlink():
                    backup.rename(directory)
                await discard_backup()

            config_manager.on_rollback(restore_link)
            config_manager.on_commit(discard_backup)
            directory.rename(backup)
            return
        await run_in_worker(partial(shutil.copytree, directory, backup, symlinks=True))
    except BaseException:
        await discard_backup()
        raise

    async def undo_remove() -> None:
        await run_in_worker(restore)

    config_manager.on_rollback(undo_remove)
    config_manager.on_commit(discard_backup)
    await run_in_worker(partial(_delete, directory))


def _restore_missing_file(source: str, target: str) -> str:
    if Path(target).exists():
        return target
    return shutil.copy2(source, target)
