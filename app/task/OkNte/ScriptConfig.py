#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
import asyncio
import shutil
import uuid
from contextlib import suppress
from pathlib import Path

from app.config import ConfigCollection
from app.core import Publisher
from app.core.ws import protocol
from app.models.config import OkNteConfig, OkNteUserConfig
from app.models.schema import WSTaskNoticeData
from app.models.task import ScriptItem, TaskExecuteBase
from app.task.proxy_helpers import (
    CONFIG_BASE_NATIVE,
    CONFIG_BASE_SHARED,
    read_config_base,
    user_uses_quick_config,
)
from app.utils import ProcessManager, get_logger, process
from app.utils import io as _utils_io

from .tools.backup_archive import (
    archive_mas_runtime_backup,
    ensure_quick_config_dir,
    mas_config_dir,
    quick_config_dir,
)
from .tools.native_config import (
    backfill_missing_plugin_configs,
    publish_staged_config,
    resolve_native_baseline_dir,
    stage_config,
)
from .tools.runtime import OkNteProcessManager

logger = get_logger("OK-NTE 脚本设置")


class ScriptConfigTask(TaskExecuteBase):
    """拉起 OK-NTE 原生 GUI；用户会话把 MAS 侧配置下发到读取目录，关闭回写。

    view_only=True 时为查看会话：只读预览（如「查看历史备份」）——账号级
    会话下发的 MAS 目录即刚恢复的备份（所见即备份），托管级会话跳过下发
    （原生目录即备份）；结束不回写 MAS 配置，原生目录由 manager 的任务前
    快照还原（临时注入，看完还原）。
    """

    def __init__(
        self,
        script_info: ScriptItem,
        script_config: OkNteConfig,
        user_config: ConfigCollection[OkNteUserConfig],
        game_manager: ProcessManager | None,
        view_only: bool = False,
    ):
        super().__init__()

        if script_info.task_info is None:
            raise RuntimeError("ScriptItem 未绑定到 TaskItem")

        self.task_info = script_info.task_info
        self.script_info = script_info
        self.script_config = script_config
        self.user_config = user_config
        self.game_manager = game_manager
        # 查看会话：只读预览（如「查看历史备份」），结束不回写 MAS 配置
        self.view_only = view_only
        self._gui_started = False
        self.cur_user_item = self.script_info.user_list[self.script_info.current_index]
        self.oknte_process_manager = OkNteProcessManager(self.script_config)
        self.wait_event: asyncio.Event = asyncio.Event()
        script_root_path = self.script_config.Info.RootPath
        if script_root_path is None:
            raise ValueError("RootPath未配置，请检查路径设置")
        self.script_root_path: Path = script_root_path
        script_exe_path = self.script_config.Script.ScriptPath
        if script_exe_path is None:
            raise ValueError("ScriptPath未配置，请检查路径设置")
        self.script_exe_path: Path = script_exe_path
        script_config_path = self.script_config.Script.ConfigPath
        if script_config_path is None:
            raise ValueError("ConfigPath未配置，请检查路径设置")
        self.script_config_path: Path = script_config_path
        self.mas_config_dir: Path | None = mas_config_dir(
            self.script_info.script_id, self.cur_user_item.user_id
        )
        if self.cur_user_item.user_id != "Default":
            cfg = self.user_config[uuid.UUID(self.cur_user_item.user_id)]
            if self.view_only:
                # 查看历史备份时只读定位已恢复目录，绝不触发 ensure 改写备份文件
                restored_quick = quick_config_dir(
                    self.script_info.script_id, self.cur_user_item.user_id
                )
                if restored_quick.is_dir() and any(restored_quick.iterdir()):
                    self.mas_config_dir = restored_quick
                else:
                    self.mas_config_dir = mas_config_dir(
                        self.script_info.script_id, self.cur_user_item.user_id
                    )
            elif user_uses_quick_config(cfg):
                self.mas_config_dir = ensure_quick_config_dir(
                    self.script_info.script_id,
                    self.cur_user_item.user_id,
                    script_config,
                )
            elif read_config_base(cfg) == CONFIG_BASE_NATIVE:
                self.mas_config_dir = None
            elif read_config_base(cfg) == CONFIG_BASE_SHARED:
                self.mas_config_dir = mas_config_dir(
                    self.script_info.script_id, "Default"
                )

    async def check(self) -> str:
        return "Pass"

    async def prepare(self) -> None:
        self.oknte_process_manager = OkNteProcessManager(self.script_config)
        self.wait_event = asyncio.Event()

    async def main_task(self) -> None:
        await self.prepare()
        await self.set_oknte()

        logger.info(f"启动 OK-NTE GUI 配置进程: {self.script_exe_path}")
        await self.cur_user_item.set_state(status="运行")
        self.wait_event.clear()
        # 配置 GUI 无参启动，不套用自动任务的 -t/-e 等自定义追踪条件。
        await self.oknte_process_manager.open_oknte(
            self.script_exe_path, use_custom_target=False, require_runtime=True
        )
        self._gui_started = True
        await self.wait_event.wait()

    async def set_oknte(self) -> None:
        """将 AUTO-MAS 侧账号配置下发到 OK-NTE GUI 读取目录。

        查看会话（view_only）的托管级入口跳过下发——原生目录就是刚恢复的
        备份；账号级入口照常下发（MAS 目录即备份内容，下发是查看的必经
        复制，GUI 所见即备份）。
        """

        logger.info(f"开始配置 OK-NTE GUI: 设置账号 {self.cur_user_item.user_id}")
        await self._kill_oknte_process()
        if not await self.oknte_process_manager.confirm_stopped(all_sessions=True):
            raise RuntimeError("无法确认旧 OK-NTE 进程已退出，已停止下发配置")

        # 下发前归档 MAS 账号配置（下发源；指纹去重，失败不阻断会话）——
        # MAS 目录缺失时 GUI 会直接改原生配置、final_task 还会回写覆盖 MAS 目录。
        # native 池由 manager.prepare 在任务级一次性归档，此处不重复
        archive_mas_runtime_backup(
            self.script_info.script_id, self.cur_user_item.user_id
        )

        # 查看会话的托管级入口：原生目录即所选备份，跳过下发
        if self.view_only and self.cur_user_item.user_id == "Default":
            logger.info("OK-NTE 查看会话跳过配置下发: 原生目录即所选备份")
            return

        if (
            self.mas_config_dir is None
            or not self.mas_config_dir.exists()
            or not any(self.mas_config_dir.iterdir())
        ):
            logger.info("未找到账号级 OK-NTE 配置，使用脚本当前配置启动 GUI")
            return

        live = self.script_config_path
        folder_mode = self.script_config.Script.ConfigPathMode == "Folder"
        snapshot = Path.cwd() / "data" / self.script_info.script_id / "Temp"
        native_baseline = (
            resolve_native_baseline_dir(
                snapshot, live, script_id=self.script_info.script_id
            )
            if folder_mode and not self.view_only
            else None
        )
        source = self.mas_config_dir if folder_mode else self.mas_config_dir / live.name
        if folder_mode or source.is_file():
            with stage_config(source, live, folder_mode=folder_mode) as staged:
                if folder_mode and not self.view_only:
                    backfill_missing_plugin_configs(
                        staged, native_baseline, script_id=self.script_info.script_id
                    )
                publish_staged_config(
                    staged,
                    live,
                    snapshot,
                    script_id=self.script_info.script_id,
                    folder_mode=folder_mode,
                )

        logger.success(f"OK-NTE GUI 配置已加载: {self.cur_user_item.user_id}")

    async def final_task(self) -> None:
        await self._kill_oknte_process()
        if not self._gui_started or self.cur_user_item.status == "异常":
            return
        if not await self.oknte_process_manager.confirm_stopped(all_sessions=True):
            raise RuntimeError("无法确认本次 OK-NTE GUI 已退出，已停止回写配置")

        # 查看会话：只读预览，不把原生目录回写 MAS 配置（原生现场由 manager
        # 的任务前快照还原）；GUI 内的改动一律丢弃
        if self.view_only:
            logger.success("OK-NTE 查看结束（只读，不回写配置）")
            await self.cur_user_item.set_state(status="完成")
            return

        if self.mas_config_dir is None:
            # 原生来源 GUI 的保存属于原生来源，不能被 manager 的任务快照撤销。
            await self.cur_user_item.set_state(status="完成")
            return

        self.mas_config_dir.parent.mkdir(parents=True, exist_ok=True)
        if self.script_config.Script.ConfigPathMode == "Folder":
            if not self.script_config_path.exists():
                raise FileNotFoundError(
                    "未找到 OK-NTE 配置目录，请在 GUI 中保存后再点击保存配置"
                )

            _utils_io.swap_in_dir(self.script_config_path, self.mas_config_dir)
            logger.success(f"OK-NTE 配置已保存到: {self.mas_config_dir}")
        elif self.script_config.Script.ConfigPathMode == "File":
            if not self.script_config_path.exists():
                raise FileNotFoundError(
                    "未找到 OK-NTE 配置文件，请在 GUI 中保存后再点击保存配置"
                )

            self.mas_config_dir.mkdir(parents=True, exist_ok=True)
            tmp_file = self.mas_config_dir / (self.script_config_path.name + ".tmp")
            shutil.copy(self.script_config_path, tmp_file)
            tmp_file.replace(self.mas_config_dir / self.script_config_path.name)
            logger.success(
                f"OK-NTE 配置已保存到: {self.mas_config_dir / self.script_config_path.name}"
            )

        await self.cur_user_item.set_state(status="完成")

    async def on_crash(self, e: Exception) -> None:
        await self.cur_user_item.set_state(status="异常")
        logger.opt(exception=True).warning(f"OK-NTE GUI 配置任务出现异常: {e}")
        with suppress(Exception):
            await self._kill_oknte_process()
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(
                level="error", message=f"OK-NTE GUI 配置任务出现异常: {e}"
            ),
        )

    async def _kill_oknte_process(self) -> None:
        try:
            await self.oknte_process_manager.kill()
        except Exception as e:
            logger.opt(exception=True).warning(
                f"通过进程管理器中止 OK-NTE GUI 进程失败: {e}"
            )

        for exe in self.oknte_process_manager.cleanup_executables():
            try:
                await process.kill_process(exe)
            except Exception as e:
                logger.opt(exception=True).warning(f"中止 OK-NTE 进程失败: {exe} ({e})")
