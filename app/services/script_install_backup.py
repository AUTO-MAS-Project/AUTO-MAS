#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""公共脚本安装备份：安装锁由调用方持有，备份与安装目录始终位于同一磁盘。

状态记录与快照独立于脚本原生更新标记；不改写原生 pending/transaction。
恢复只能在专项确认安装器、子进程和后台写入全部结束之后调用。
"""

import json
import os
import shutil
import stat
import threading
from pathlib import Path
from uuid import uuid4

from app.services import script_install
from app.utils import update_files
from app.utils.common.log.logger import get_logger

logger = get_logger("脚本安装备份")


def _exists_or_link(path: Path) -> bool:
    try:
        update_files.lstat_path(path)
        return True
    except FileNotFoundError:
        return False


def _is_regular_dir(path: Path) -> bool:
    try:
        info = update_files.lstat_path(path)
    except FileNotFoundError:
        return False
    return not update_files.is_link_or_reparse(path) and stat.S_ISDIR(info.st_mode)


def _dir_entries(path: Path) -> list[str]:
    return os.listdir(update_files.native_path(path, force=True))


class ManagedInstallBackup:
    """统一管理可跨任务重试的安装快照，不能由专项自行删除或回滚。"""

    _PHASES = frozenset(
        {
            "ready",
            "installing",
            "timed_out",
            "retrying",
            "restoring",
            "restored",
            "installed",
        }
    )

    def __init__(self, root: Path, *, script_id: str, script_type: str) -> None:
        self.root = root
        self.script_id = script_id
        self.script_type = script_type
        self.workspace = script_install.workspace(root)
        self.directory = self.workspace / "managed-install"
        self.record = self.directory / "state.json"
        self.snapshot = self.directory / "snapshot"
        self.staging = self.directory / "staging"
        self.failed = self.directory / "failed-install"

    def _assert_workspace(self) -> None:
        if _exists_or_link(self.workspace):
            script_install._reject_link(self.workspace)

    def has_only_abandoned_staging(self) -> bool:
        """只读检查 managed-install 是否恰好只残留未提交的 staging 目录。"""
        self._assert_workspace()
        if not _exists_or_link(self.directory):
            return False
        script_install._reject_link(self.directory)
        if not _is_regular_dir(self.directory):
            return False
        if not _is_regular_dir(self.root) or not _dir_entries(self.root):
            return False
        if _exists_or_link(self.workspace / "transaction.json") or _exists_or_link(
            self.workspace / "previous"
        ):
            return False
        entries = _dir_entries(self.directory)
        if entries != ["staging"]:
            return False
        script_install._reject_link(self.staging)
        return _is_regular_dir(self.staging)

    def quarantine_abandoned_staging(self) -> Path | None:
        """把无主且未提交的 staging 迁出活动事务目录并保留现场。

        仅允许在当前上下文已持有同一安装根的跨进程安装锁、无挂起安装进程且
        原安装目录存在时调用；以原子改名成功为完成边界。
        """
        if not script_install.has_installation_access(self.root):
            return None
        script_install.assert_no_pending_process(self.root)
        if not self.has_only_abandoned_staging():
            return None
        quarantined = self.workspace / f"abandoned-staging-{uuid4().hex[:8]}"
        update_files.replace_path(self.staging, quarantined)
        try:
            if not _dir_entries(self.directory):
                os.rmdir(update_files.native_path(self.directory, force=True))
        except OSError as error:
            logger.warning(f"孤立暂存已迁出，但清理空备份目录失败: {error}")
        logger.warning(f"检测到未提交的孤立安装暂存，已迁出并保留现场: {quarantined}")
        return quarantined

    def read(self) -> dict | None:
        """记录异常或存在无主备份时拒绝继续，不能猜测状态。"""
        self._assert_workspace()
        if not _exists_or_link(self.directory):
            return None
        script_install._reject_link(self.directory)
        if not _exists_or_link(self.record):
            if _dir_entries(self.directory):
                if (
                    script_install.has_installation_access(self.root)
                    and self.has_only_abandoned_staging()
                ):
                    try:
                        if self.quarantine_abandoned_staging() is not None:
                            return None
                    except OSError as error:
                        raise script_install.InstallUnsafeError(
                            "检测到未提交的安装暂存且无法安全迁出，已保留现场"
                        ) from error
                raise script_install.InstallUnsafeError(
                    "检测到无恢复记录的脚本安装备份，已保留现场"
                )
            return None
        script_install._reject_link(self.record)
        try:
            with open(
                update_files.native_path(self.record, force=True), encoding="utf-8"
            ) as handle:
                state = json.load(handle)
            if (
                not isinstance(state, dict)
                or state.get("root") != script_install._canonical_root(self.root)
                or not isinstance(state.get("script_id"), str)
                or not state["script_id"]
                or state.get("script_type") != self.script_type
                or state.get("phase") not in self._PHASES
                or not isinstance(state.get("files"), dict)
                or not state["files"]
                or (
                    state.get("version") is not None
                    and not isinstance(state.get("version"), str)
                )
            ):
                raise ValueError("invalid backup record")
            return state
        except (OSError, ValueError, TypeError) as error:
            raise script_install.InstallUnsafeError(
                "脚本安装备份记录损坏或身份变化，拒绝自动恢复"
            ) from error

    def _write(self, state: dict) -> None:
        self._assert_workspace()
        os.makedirs(update_files.native_path(self.directory, force=True), exist_ok=True)
        script_install._reject_link(self.directory)
        script_install._write_state(self.directory, state, "state.json")

    def _cleanup_uncommitted(
        self,
        original_error: BaseException,
        *,
        created_staging: bool,
        moved_to_snapshot: bool,
    ) -> None:
        # 尚未进入安装阶段，此时创建失败不会修改原安装；清理任何失败都不能覆盖原始异常。
        try:
            if _exists_or_link(self.record):
                return
        except OSError as probe_error:
            logger.warning(f"备份失败后探测记录状态异常，保留现场: {probe_error}")
            original_error.add_note(f"清理前探测备份记录失败: {probe_error}")
            return

        targets: list[Path] = []
        if created_staging:
            targets.append(self.staging)
        if moved_to_snapshot:
            targets.append(self.snapshot)
        for target in targets:
            try:
                if _is_regular_dir(target):
                    update_files.remove_tree(target, missing_ok=True)
            except OSError as cleanup_error:
                logger.warning(f"清理未提交备份暂存失败 ({target}): {cleanup_error}")
                original_error.add_note(
                    f"清理未提交备份暂存失败 ({target}): {cleanup_error}"
                )

        temp_record = self.directory / "state.json.tmp"
        try:
            if _exists_or_link(temp_record) and not update_files.is_link_or_reparse(
                temp_record
            ):
                os.unlink(update_files.native_path(temp_record, force=True))
        except OSError as cleanup_error:
            logger.warning(f"清理未提交备份临时状态失败: {cleanup_error}")
            original_error.add_note(f"清理未提交备份临时状态失败: {cleanup_error}")

        try:
            if _is_regular_dir(self.directory) and not _dir_entries(self.directory):
                os.rmdir(update_files.native_path(self.directory, force=True))
        except OSError as cleanup_error:
            logger.warning(f"清理空备份工作目录失败: {cleanup_error}")
            original_error.add_note(f"清理空备份工作目录失败: {cleanup_error}")

    def _create(self, cancelled: threading.Event, version: str | None) -> None:
        if self.read() is not None:
            raise script_install.InstallUnsafeError(
                "脚本存在尚未结算的安装备份，禁止覆盖旧版"
            )
        if not _exists_or_link(self.root):
            raise script_install.InstallUnsafeError(
                "原脚本安装目录不存在，无法建立可信旧版备份"
            )
        script_install._reject_link(self.root)
        if not _is_regular_dir(self.root):
            raise script_install.InstallUnsafeError(
                "原脚本安装目录不存在，无法建立可信旧版备份"
            )
        original = script_install.tree_hashes(self.root, cancelled)
        if not original:
            raise script_install.InstallUnsafeError("原安装为空，不能作为恢复备份")
        if _exists_or_link(self.directory) and _dir_entries(self.directory):
            raise script_install.InstallUnsafeError("备份工作目录已有未知文件")
        os.makedirs(update_files.native_path(self.directory, force=True), exist_ok=True)
        script_install._reject_link(self.directory)
        try:
            required = sum(
                info.st_size
                for _, info in update_files.iter_tree(self.root)
                if stat.S_ISREG(info.st_mode)
            )
        except update_files.UnsafeLinkError as error:
            raise script_install.InstallUnsafeError(
                "安装目录包含链接或重解析点，不能自动更新"
            ) from error
        if (
            shutil.disk_usage(update_files.native_path(self.directory, force=True)).free
            < required + 256 * 1024**2
        ):
            raise OSError("磁盘空间不足，无法为本次更新保存完整原版")
        created_staging = False
        moved_to_snapshot = False
        try:
            created_staging = True
            try:
                update_files.copy_tree(
                    self.root, self.staging, links="reject", boundary=self.workspace
                )
            except update_files.UnsafeLinkError as error:
                raise script_install.InstallUnsafeError(
                    "安装目录包含链接或重解析点，不能自动更新"
                ) from error
            if script_install.tree_hashes(self.staging, cancelled) != original:
                raise script_install.InstallUnsafeError("安装备份复制后完整性不一致")
            if script_install.tree_hashes(self.root, cancelled) != original:
                raise script_install.InstallUnsafeError("备份期间原安装发生外部修改")
            update_files.replace_path(self.staging, self.snapshot)
            moved_to_snapshot = True
            self._write(
                {
                    "root": script_install._canonical_root(self.root),
                    "script_id": self.script_id,
                    "script_type": self.script_type,
                    "phase": "ready",
                    "version": version,
                    "files": original,
                }
            )
        except BaseException as error:
            self._cleanup_uncommitted(
                error,
                created_staging=created_staging,
                moved_to_snapshot=moved_to_snapshot,
            )
            raise

    async def create(self, version: str | None) -> None:
        await script_install.run_worker(self._create, version=version)

    def set_phase(self, phase: str) -> None:
        if phase not in self._PHASES:
            raise ValueError("invalid backup phase")
        state = self.read()
        if state is None:
            raise script_install.InstallUnsafeError("脚本安装恢复记录已丢失")
        self._write({**state, "phase": phase})

    def _hashes(self, root: Path, cancelled: threading.Event) -> dict[str, str]:
        return script_install.tree_hashes(root, cancelled)

    def _restore(self, cancelled: threading.Event) -> None:
        state = self.read()
        if state is None or state["phase"] not in {
            "ready",
            "installing",
            "timed_out",
            "retrying",
            "restoring",
        }:
            raise script_install.InstallUnsafeError("没有可恢复的安装备份事务")
        expected = state["files"]
        if _exists_or_link(self.snapshot):
            script_install._reject_link(self.snapshot)
            if self._hashes(self.snapshot, cancelled) != expected:
                raise script_install.InstallUnsafeError("安装备份文件不完整，拒绝覆盖")
            if _exists_or_link(self.failed) and _exists_or_link(self.root):
                raise script_install.InstallUnsafeError(
                    "恢复工作目录尚有冲突，已保护现场"
                )
        elif state["phase"] != "restoring":
            raise script_install.InstallUnsafeError("原版安装备份已丢失")
        self.set_phase("restoring")
        if _exists_or_link(self.snapshot):
            if _exists_or_link(self.root):
                script_install._reject_link(self.root)
                update_files.replace_path(self.root, self.failed)
            update_files.replace_path(self.snapshot, self.root)
        if (
            not _exists_or_link(self.root)
            or self._hashes(self.root, cancelled) != expected
        ):
            raise script_install.InstallUnsafeError("原版恢复后文件完整性检查失败")
        self.set_phase("restored")

    async def restore(self) -> None:
        await script_install.run_worker(self._restore)

    def verify_restored(self) -> bool:
        state = self.read()
        if state is None or state["phase"] != "restored":
            return False
        return self._hashes(self.root, threading.Event()) == state["files"]

    def _finish(self, cancelled: threading.Event, *, restored: bool) -> None:
        state = self.read()
        if state is None:
            raise script_install.InstallUnsafeError("安装事务记录已丢失")
        if restored:
            if (
                state["phase"] != "restored"
                or not self._hashes(self.root, cancelled) == state["files"]
            ):
                raise script_install.InstallUnsafeError(
                    "原版还原尚未确认，不能清理恢复记录"
                )
            if _exists_or_link(self.snapshot):
                raise script_install.InstallUnsafeError("恢复后仍存在未处理的备份")
            if _exists_or_link(self.failed):
                script_install._reject_link(self.failed)
                update_files.remove_tree(self.failed)
        else:
            if state["phase"] not in {
                "ready",
                "installing",
                "timed_out",
                "retrying",
                "installed",
            }:
                raise script_install.InstallUnsafeError("安装备份当前不能提交")
            self.set_phase("installed")
            if _exists_or_link(self.snapshot):
                script_install._reject_link(self.snapshot)
                update_files.remove_tree(self.snapshot)
        os.unlink(update_files.native_path(self.record, force=True))
        if not _dir_entries(self.directory):
            os.rmdir(update_files.native_path(self.directory, force=True))

    async def finish_success(self) -> None:
        await script_install.run_worker(self._finish, restored=False)

    async def finish_restore(self) -> None:
        await script_install.run_worker(self._finish, restored=True)
