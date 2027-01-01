#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


from __future__ import annotations

import shutil
from contextlib import suppress
from functools import partial
from pathlib import Path as NativePath
from typing import Any, cast
from uuid import UUID

from app.config import (
    CollectionChangeEvent,
    CollectionOrderItem,
    ConfigCollection,
    config_manager,
)
from app.utils import get_logger
from app.utils.common.io import force_rmtree, read_dict_file
from app.utils.common.update_files import remove_tree

from .plugin_script import ScriptEntry

__all__ = ["ScriptConfigCollection"]


logger = get_logger("托管数据")
# 配置落盘前，暂存目录可能是托管数据的唯一副本，必须随 data/ 一起备份。
_REMOVAL_STAGING = ".script-removals"


def _script_data_exists(path: NativePath) -> bool:
    return path.exists() or path.is_symlink() or path.is_junction()


def _delete_script_data(directory: NativePath) -> None:
    force_rmtree(directory)
    if _script_data_exists(directory):
        raise OSError(f"无法清理托管数据目录: {directory}")


def _script_backup_dirs(backup_path: NativePath, uid: UUID):
    parent = backup_path / str(uid)
    if parent.is_symlink() or parent.is_junction():
        return
    # 仅回收公共专项归档区及旧引擎归档，不删除 UID 下无关文件。
    yield parent / "adapters"
    yield parent / "MaaFWBackups"


def _discard_staged(
    staged: NativePath,
    backup_path: NativePath,
    uid: UUID,
    *,
    once: bool = False,
) -> None:
    # 最后移除暂存项，文件占用或中断时留给下次回收重试。
    for path in _script_backup_dirs(backup_path, uid):
        remove_tree(path, missing_ok=True)
        with suppress(OSError):
            path.parent.rmdir()
    if staged.is_file() and not staged.is_symlink():
        staged.unlink()
    elif once:
        remove_tree(staged, missing_ok=True)
    else:
        _delete_script_data(staged)


def _prune_empty_staging(staging: NativePath) -> None:
    with suppress(OSError):
        staging.rmdir()


def restore_staged_script_data(data_path: NativePath, uid: UUID) -> None:
    """恢复仍被活动索引引用的托管。迁移调用方须等恢复成功后才能读写其数据。"""
    staging = data_path / _REMOVAL_STAGING
    if staging.is_symlink() or staging.is_junction():
        raise OSError(f"托管删除暂存目录不能是链接: {staging}")
    staged = staging / str(uid)
    if not _script_data_exists(staged):
        return
    if staged.is_file() and not staged.is_symlink():
        # 只有历史备份时，删除流程仅创建占位文件。
        staged.unlink()
        return
    directory = data_path / str(uid)
    if _script_data_exists(directory):
        raise OSError(f"托管目录及待恢复目录都存在: {directory}")
    staged.rename(directory)


class ScriptConfigCollection(ConfigCollection[ScriptEntry]):
    """托管集合：数据复制、删除及恢复随模型生命周期生效。"""

    async def _activate_from_payload(
        self, payload: dict[str, Any], *, regenerate_uuids: bool = False
    ) -> None:
        if self.persist_path is not None:
            from app.core import Config
            from app.core.background_tasks import run_in_worker

            await run_in_worker(
                partial(
                    self._process_staged_removals,
                    Config.data_path,
                    Config.backup_path,
                    payload,
                )
            )
        await super()._activate_from_payload(payload, regenerate_uuids=regenerate_uuids)

    async def clean_removed_data(self) -> None:
        """无暂存目录时不占用配置入口；持锁复核磁盘和内存引用后批量回收。"""
        from app.core import Config
        from app.core.background_tasks import run_in_worker

        data_path = Config.data_path
        if not (data_path / _REMOVAL_STAGING).is_dir():
            return
        async with config_manager.execution_gate():
            path = self.persist_path
            if (
                path is None
                or self.persist_blocked is not None
                or not Config.managed_configs_loaded()
            ):
                return
            live = set(self.keys())

            def clean() -> None:
                self._process_staged_removals(
                    data_path,
                    Config.backup_path,
                    read_dict_file(path),
                    live=live,
                )

            await run_in_worker(clean)

    @staticmethod
    def _process_staged_removals(
        data_path: NativePath,
        backup_path: NativePath,
        document: dict[str, Any],
        *,
        live: set[UUID] | None = None,
    ) -> None:
        """启动时恢复仍引用的目录；运行期间只清理两边都不再引用的目录。"""
        staging = data_path / _REMOVAL_STAGING
        if not staging.is_dir() or staging.is_symlink() or staging.is_junction():
            return
        try:
            order, data = document["order"], document["data"]
            if not isinstance(order, list) or not isinstance(data, dict):
                raise ValueError("托管集合缺少有效的 order 或 data")
            script_uids = {
                CollectionOrderItem.model_validate(item).uid for item in order
            }
            if (
                len(script_uids) != len(order)
                or {str(uid) for uid in script_uids} != data.keys()
            ):
                raise ValueError("托管索引与数据不一致")
        except (TypeError, ValueError, KeyError):
            logger.opt(exception=True).warning("无法核对待清理目录的配置，暂缓回收")
            return
        for staged in staging.iterdir():
            try:
                uid = UUID(staged.name)
            except ValueError:
                continue
            try:
                if live is not None:
                    if uid in live or uid in script_uids or str(uid) != staged.name:
                        continue
                    # 持锁期间只尝试一次，被占用的文件留到下一轮。
                    _discard_staged(staged, backup_path, uid, once=True)
                elif uid in script_uids:
                    restore_staged_script_data(data_path, uid)
                else:
                    _discard_staged(staged, backup_path, uid)
            except OSError:
                logger.opt(exception=True).warning(f"托管目录清理未完成: {staged}")
        _prune_empty_staging(staging)


@ScriptConfigCollection.connect(kind="add")
async def _copy_script_data(
    _sender: ScriptConfigCollection, event: CollectionChangeEvent
) -> None:
    """运行时复制才处理磁盘；失败或外层事务回退时撤销目标。"""
    from app.core import Config
    from app.core.background_tasks import run_in_worker

    data_path = Config.data_path
    args = event.add_arguments
    if args is None or args.source_uid is None or not args.regenerate_uuids:
        return
    assert (
        event.uid is not None and event.entry is not None and args.payload is not None
    )
    source = data_path / str(args.source_uid)
    if not source.exists():
        return

    entry = cast(ScriptEntry, event.entry)
    # MaaEnd 等插件运行时使用 users，持久化副本仍可能沿用 UserData。
    # 按复制快照取原账号顺序，不能用另一份集合掩盖损坏或歧义。
    if "users" in args.payload and "UserData" in args.payload:
        raise ValueError("复制托管时账号集合同时包含 users 和 UserData")
    collection_key = "users" if "users" in args.payload else "UserData"
    old_users = [
        UUID(str(item["uid"])) for item in args.payload[collection_key]["order"]
    ]
    user_uids = tuple(zip(old_users, entry.users.keys(), strict=True))
    target = data_path / str(event.uid)
    target.mkdir()

    async def undo_copy() -> None:
        await run_in_worker(partial(_delete_script_data, target))

    config_manager.on_rollback(undo_copy)

    def copy() -> None:
        shutil.copytree(source, target, dirs_exist_ok=True)
        for old_uid, new_uid in user_uids:
            old_directory = target / str(old_uid)
            if old_directory.exists():
                old_directory.rename(target / str(new_uid))

    await run_in_worker(copy)


@ScriptConfigCollection.connect(kind="remove")
async def _remove_script_data(
    sender: ScriptConfigCollection, event: CollectionChangeEvent
) -> None:
    """提交前在同一卷移走目录，失败撤回，配置落盘后再回收。"""
    from app.core import Config
    from app.core.background_tasks import run_in_worker

    data_path = Config.data_path
    assert event.uid is not None
    uid = event.uid
    directory = data_path / str(uid)
    has_data = _script_data_exists(directory)
    if not has_data and not any(
        _script_data_exists(path)
        for path in _script_backup_dirs(Config.backup_path, uid)
    ):
        return

    staging = data_path / _REMOVAL_STAGING
    if staging.is_symlink() or staging.is_junction():
        raise OSError(f"托管删除暂存目录不能是链接: {staging}")
    staged = staging / directory.name
    if _script_data_exists(staged):
        raise OSError(f"托管数据目录已有待处理的删除记录: {directory}")

    def move() -> None:
        staging.mkdir(parents=True, exist_ok=True)
        try:
            # Windows 上仍被句柄阻止删除的目录在这一步即拒绝。
            if has_data:
                directory.rename(staged)
            else:
                # 只有历史备份时，以空文件登记待回收的托管。
                staged.touch(exist_ok=False)
        except OSError as error:
            raise OSError(f"无法清理托管数据目录: {directory}") from error

    def restore() -> None:
        if _script_data_exists(staged):
            if has_data:
                staged.rename(directory)
            else:
                staged.unlink()
        _prune_empty_staging(staging)

    def discard() -> None:
        _discard_staged(staged, Config.backup_path, uid)
        _prune_empty_staging(staging)

    async def undo_remove() -> None:
        await run_in_worker(restore)

    async def finish_remove() -> None:
        # 提交回调在事务释放执行入口后才运行，避免与每小时回收并发删除。
        async with config_manager.execution_gate():
            if config_manager.get_file(sender) is not None:
                await config_manager.flush()
            await run_in_worker(discard)

    config_manager.on_rollback(undo_remove)
    config_manager.on_commit(finish_remove)
    await run_in_worker(move)


@ConfigCollection.connect(kind="remove")
def _remove_account_data(
    sender: ConfigCollection, event: CollectionChangeEvent
) -> None:
    """托管所属账号删除成功且配置落盘后，才清理账号目录。"""
    script = sender.parent
    if script is None or not isinstance(script.parent, ScriptConfigCollection):
        return

    if sender is not script.users:
        return
    from app.core import Config
    from app.core.background_tasks import run_in_worker

    assert event.uid is not None
    directory = Config.data_path / str(script.uid) / str(event.uid)

    async def remove_data() -> None:
        if directory.exists():
            await config_manager.flush()
            await run_in_worker(partial(force_rmtree, directory))

    config_manager.on_commit(remove_data)
