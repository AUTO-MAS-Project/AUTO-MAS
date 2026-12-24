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

"""BAAH 自动代理模式。

以子进程方式启动 BAAH 的指定配置并监控其日志，按成功/失败关键字判定结果，
失败时按配置重试。BAAH 自身没有心跳与看门狗，进程卡死只能靠日志静默与进程
存活共同判定。

运行前会写入本软件所需的托管配置项（运行结束自动退出、日志落盘等），
运行结束后恢复用户原值，详见 ``.tools.config_manager``。
"""

import asyncio
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import ConfigCollection
from app.core import Config, Notify, Publisher
from app.core.notify.task_content import (
    build_script_statistics_payload as build_script_statistics_payload,
)
from app.core.ws import protocol
from app.models.config import BAAHConfig, BAAHPlanConfig, BAAHUserConfig
from app.models.emulator import DeviceBase
from app.models.notification import LocalNotice
from app.models.schema import HistoryWrite, WSTaskNoticeData
from app.models.task import LogRecord, ScriptItem, UserItem
from app.task.base import ScriptAutoProxyBase
from app.task.game import game_device_id
from app.task.run_flow import begin_attempt, operation, point
from app.tools.common.game_calendar import bluearchive as _tool_bluearchive_activity
from app.utils import (
    LOG_TYPE_NORMAL,
    UTC4,
    LogMonitor,
    ProcessManager,
    compile_log_signs,
    get_logger,
    log_box,
    process,
)
from app.utils import update_files as _utils_update_files
from app.utils.common.log import sources as log_source
from app.utils.common.log.patterns import match_log_signs

from .tools import (
    CONFIG_DIR_NAME,
    LOG_DIR_RELATIVE,
    SOFTWARE_CONFIG_RELATIVE,
    ManagedConfigBackup,
    apply_managed_config,
    latest_log_file,
    read_json,
    resolve_config_name,
    resolve_log_time_range,
    resolve_user_config_path,
    restore_managed_config,
)
from .tools import push_log as _push_log

logger = get_logger("BAAH 自动代理")

## BAAH 日志行格式为「{版本} - {分:秒} - {级别} : {消息}」，例如：
##   2.4.13 - 24:19 - INFO : 执行任务EnterGame
## 时间戳的字符切片**按首行实际排版推算**（``resolve_log_time_range``）：
## 版本号位数会随版本变化（2.4.13 / 2.4.100），写死区间会让每一行都解析失败，
## 被 LogMonitor 静默丢弃，表现为「日志文件找到了却一行都采集不到」。
## 同时，该区间是 LogMonitor 对整行做的**字符切片**（line[start:end]），
## 不是按分隔符分词后的字段下标。

## BAAH 只输出「分:秒」，不带日期与小时
BAAH_LOG_TIME_FORMAT = "%M:%S"

## 等待日志文件生成的超时（秒）
_LOG_FILE_WAIT_SECONDS = 60

## 一次运行结束后等待相关进程退出的时间（秒）
_PROCESS_EXIT_WAIT_SECONDS = 10

## 命中成功标记后留给 BAAH 自行收尾的宽限时间（秒）。
## BAAH 跑完还要执行自动退出与用户配置的 POST_COMMAND，立即强杀会把后置命令截断。
_PROCESS_GRACE_SECONDS = 60

_MANUAL_GAME_UPDATE = "检测到新版本，未开启游戏包体更新，请手动更新"
_MANUAL_UPDATE_STATUS = f"BAAH 运行出错：{_MANUAL_GAME_UPDATE}"
_FAILURE_LINE = re.compile(
    r"(?:.*? - ERROR\s*:\s*)?(?:运行出错:|Error occurred:)\s*(.*)"
)


def _requires_manual_game_update(log: str) -> bool:
    # Match only this run's top-level error, not tracebacks or quoted logs.
    for line in reversed(log.splitlines()):
        if match := _FAILURE_LINE.fullmatch(line.strip()):
            return match[1].strip() == _MANUAL_GAME_UPDATE
    return False


## BAAH 的「活动关卡」任务名（上游 modules/AllTask/myAllTask.py 的 TaskName.EVENT）
BAAH_EVENT_TASK_NAME = "活动关卡"

## 计划表五类关卡字段与 BAAH 配置项的对应关系。活动关卡沿用 BAAH 原生配置。
## 键名沿用上游既有拼写
## （SPECIAL_HIGHTEST_LEVEL 少一个 E），不要照着拼写习惯改。
BAAH_STAGE_OPTIONS: dict[str, str] = {
    "Wanted": "WANTED_HIGHEST_LEVEL",
    "Special": "SPECIAL_HIGHTEST_LEVEL",
    "Exchange": "EXCHANGE_HIGHEST_LEVEL",
    "Hard": "HARD",
    "Normal": "NORMAL",
}

## 活动期间关闭其他扫荡入口，咖啡馆、签到等日常任务保持原有开关。
BAAH_NON_EVENT_RAID_TASKS = {
    "悬赏通缉",
    "特殊任务",
    "学园交流会",
    "困难关卡",
    "普通关卡",
    "一键扫荡",
}


def prioritize_event_quest(
    task_order_group: object,
    *,
    enabled: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """有活动时只启用活动扫荡，无活动时关闭活动入口、保留其他任务开关。

    只动激活那条线的 ``TASK_PIPELINE`` 与 ``TASK_ONOFF``：这两个数组按下标严格
    配对（同一个下标是同一个任务与它的开关），所以 **务必成对搬动**，只挪一边
    会让它后面所有任务的开关整体错位，用户看到的执行结果与界面上的勾选完全对不上。

    BAAH 2.3.4 起弃用的 ``TASK_ORDER`` / ``TASK_ACTIVATE`` **不要**在这里改：只要配置里
    有 ``TASK_ORDER_GROUP``（GUI 保存必写），这两个字段就完全不参与任务映射，改了
    没有任何效果。

    Args:
        task_order_group: 账号配置里的 ``TASK_ORDER_GROUP`` 取值。
        enabled: 是否处于活动期间。

    Returns:
        tuple[dict[str, Any] | None, str]: 新的 ``TASK_ORDER_GROUP`` 与一句说明；
            结构不符合预期时第一项为 None，调用方不应做任何改动。
    """

    if not isinstance(task_order_group, dict):
        return None, "TASK_ORDER_GROUP 不是键值对象, 未调整活动关卡顺序"

    all_pipelines = task_order_group.get("ALL_PIPELINES")
    activate_ind = task_order_group.get("ACTIVATE_IND")
    if not isinstance(all_pipelines, list) or not all_pipelines:
        return None, "TASK_ORDER_GROUP 里没有任务线, 未调整活动关卡顺序"
    ## bool 是 int 的子类，ACTIVATE_IND 为 True 时会被当成下标 1，先把它挡掉
    if (
        not isinstance(activate_ind, int)
        or isinstance(activate_ind, bool)
        or not 0 <= activate_ind < len(all_pipelines)
    ):
        return None, f"激活任务线下标 {activate_ind!r} 不合法, 未调整活动关卡顺序"

    pipeline = all_pipelines[activate_ind]
    if not isinstance(pipeline, dict):
        return None, "激活任务线不是键值对象, 未调整活动关卡顺序"

    task_pipeline = pipeline.get("TASK_PIPELINE")
    task_onoff = pipeline.get("TASK_ONOFF")
    if not isinstance(task_pipeline, list) or not isinstance(task_onoff, list):
        return None, "激活任务线缺少 TASK_PIPELINE / TASK_ONOFF, 未调整活动关卡顺序"

    ## 两个数组长度不齐时以较短的为准：BAAH 读取时会把长的截断、短的补 False，
    ## 按较短的配对才与它实际执行的任务序列一致，多出来的尾巴原样留在末尾
    pair_count = min(len(task_pipeline), len(task_onoff))
    note = ""
    if len(task_pipeline) != len(task_onoff):
        note = (
            f"（TASK_PIPELINE {len(task_pipeline)} 项与 TASK_ONOFF "
            f"{len(task_onoff)} 项长度不齐, 以较短的 {pair_count} 项配对）"
        )

    head_tasks: list[Any] = []
    head_onoff: list[Any] = []
    rest_tasks: list[Any] = []
    rest_onoff: list[Any] = []
    for index in range(pair_count):
        task = task_pipeline[index]
        if task == BAAH_EVENT_TASK_NAME and enabled:
            head_tasks.append(task)
            ## 排到最前的前提是它会被执行，开关必须同时打开
            head_onoff.append(True)
        else:
            rest_tasks.append(task)
            disable = task == BAAH_EVENT_TASK_NAME or (
                enabled and task in BAAH_NON_EVENT_RAID_TASKS
            )
            rest_onoff.append(False if disable else task_onoff[index])

    if enabled and not head_tasks:
        ## 一条都没有就地插入：只补任务名不补开关，等于插了个不执行的任务
        head_tasks.append(BAAH_EVENT_TASK_NAME)
        head_onoff.append(True)
        note += "（任务线里原本没有活动关卡, 已插入一项并打开）"

    new_pipeline = dict(pipeline)
    new_pipeline["TASK_PIPELINE"] = head_tasks + rest_tasks + task_pipeline[pair_count:]
    new_pipeline["TASK_ONOFF"] = head_onoff + rest_onoff + task_onoff[pair_count:]

    new_order_group = dict(task_order_group)
    new_all_pipelines = list(all_pipelines)
    new_all_pipelines[activate_ind] = new_pipeline
    new_order_group["ALL_PIPELINES"] = new_all_pipelines
    action = "已启用活动关卡并关闭其他扫荡任务" if enabled else "已关闭活动关卡任务"
    return new_order_group, action + note


class AutoProxyTask(ScriptAutoProxyBase[BAAHConfig, BAAHUserConfig]):
    """自动代理模式"""

    # 成功文案只在任务结束时出现；失败文案来自 BAAH 顶层异常处理。
    log_signs = {
        "success": compile_log_signs("所有任务结束|All tasks are finished"),
        "failure": compile_log_signs("运行出错:|Error occurred:"),
    }

    def __init__(
        self,
        script_info: ScriptItem,
        script_config: BAAHConfig,
        user_config: ConfigCollection[BAAHUserConfig],
        emulator_manager: DeviceBase | None,
    ):
        super().__init__()

        if script_info.task_info is None:
            raise RuntimeError("ScriptItem 未绑定到 TaskItem")

        self.task_info = script_info.task_info
        self.script_info = script_info
        self.script_config = script_config
        self.user_config = user_config
        self.emulator_manager = emulator_manager
        self.cur_user_item = self.script_info.user_list[self.script_info.current_index]
        self.cur_user_uid = uuid.UUID(self.cur_user_item.user_id)
        self.cur_user_config = self.user_config[self.cur_user_uid]
        self.check_result = "-"
        self.run_complete = False
        self.managed_backup: ManagedConfigBackup | None = None
        self.process_manager: ProcessManager | None = None
        self.log_monitor: LogMonitor | None = None
        ## 两个总开关在 prepare() 里按脚本配置初始化，这里给出保守默认值
        self.if_manage_config = True
        self.push_log_enabled = True
        ## 本次活动使用的配置文件名：check() 里确定，prepare() 复用
        self.effective_config_name: str | None = None
        ## log_box：任务节点采集（受「推送任务节点详情」开关控制，关闭时不创建）
        self._log_source: log_source.LogSource | None = None
        self._log_pipeline: log_box.LogPipeline | None = None
        self._log_user: UserItem | None = None
        self._log_failed = False
        self._log_close_task: asyncio.Task[None] | None = None
        self.script_log_path: Path | None = None
        self.emulator_adb_address: str = ""
        ## 本账号的开始时刻，用于统计信息通知
        self.user_start_time = datetime.now()

        self._resolve_paths()

    def _resolve_paths(self) -> None:
        """解析 BAAH 程序目录、配置目录与日志目录。

        BAAH 启动时会 chdir 到 exe 所在目录，其配置目录与日志目录都是相对该目录的
        固定位置，因此全部由 ``BAAHPath`` 派生，不再单独提供输入项：填错只会让托管
        项写进 BAAH 根本不读的文件，或每次都等满 60 秒「未找到日志文件」。
        """

        baah_path = self.script_config.Script.BAAHPath
        if baah_path is None:
            raise ValueError("BAAH路径未配置，请检查路径设置")
        self.baah_path = baah_path
        self.root_path = self.baah_path.parent
        self.config_dir = self.root_path / CONFIG_DIR_NAME
        self.log_dir = self.root_path / LOG_DIR_RELATIVE
        self.software_config_path = self.root_path / SOFTWARE_CONFIG_RELATIVE

    async def _resolve_effective_config_name(self) -> str:
        """决定本次运行使用哪份 BAAH 配置文件。

        只看账号配置里的 ``Info.ConfigName``：活动相关的那份「换配置文件」逻辑已经
        拆掉，用哪份配置不再随时间变化。

        Returns:
            str: 规范化后的配置名。

        Raises:
            ValueError: 配置名为空或含路径分隔符。
        """

        if self.effective_config_name is not None:
            return self.effective_config_name

        ## or "" 兜住 None：str(None) 会得到 "None"，被当成配置名去找 None.json
        self.effective_config_name = resolve_config_name(
            str(self.cur_user_config.Info.ConfigName or "")
        )
        return self.effective_config_name

    async def check(self) -> str:
        """校验 BAAH 运行所需的路径与账号配置"""

        if not self.baah_path.is_file():
            await self.cur_user_item.set_state(status="异常")
            return "未找到 BAAH 主程序, 请检查托管配置中的主程序路径设置！"

        try:
            config_name = await self._resolve_effective_config_name()
        except ValueError as e:
            await self.cur_user_item.set_state(status="异常")
            return f"{e}, 请在账号配置中填写 BAAH 配置文件名称！"

        if not resolve_user_config_path(self.config_dir, config_name).is_file():
            await self.cur_user_item.set_state(status="异常")
            return (
                f"未找到 BAAH 配置文件 {config_name}.json, "
                "请先在 BAAH 界面中创建同名配置！"
            )

        return "Pass"

    async def prepare(self):
        """运行前准备"""

        self.process_manager = ProcessManager()
        self.wait_event = asyncio.Event()
        self.log_start_time = datetime.now().astimezone()
        self.log_start_at = time.monotonic()

        ## 日志监控器不在这里构造：它把构造时刻当作补齐 %M:%S 缺失小时的基准，
        ## 而冷启模拟器与等待日志文件可能跨过整点，提前构造会把首行算成上一个
        ## 小时而整段丢弃。等定位到日志文件之后再构造（见 _run_launched）。
        self.log_monitor = None

        ## 配置托管总开关：关闭时照常启动 BAAH，但不改动它的任何配置文件
        self.if_manage_config = bool(self.script_config.Script.IfManageConfig)
        ## BAAH 没有账号覆写常规配置面板，模拟器等托管项只受托管级总开关控制。
        ## 推送任务节点详情开关：关闭时**不创建 log_box**（不读日志、不匹配），
        ## 该账号 push_log 保持为空，报告自然不含 BAAH 的任务节点；任务日志记录
        ## 与结果判定都不受它影响，照常进行
        self.push_log_enabled = bool(self.script_config.Script.PushLogEnabled)
        self._log_source = None
        self._log_pipeline = None
        self._log_user = None
        self._log_close_task = None

        ## 配置文件名在 check() 里已解析并缓存，这里复用同一结果
        config_name = await self._resolve_effective_config_name()
        self.user_config_path = resolve_user_config_path(self.config_dir, config_name)

    async def main_task(self):
        """自动代理模式主逻辑"""

        self.user_start_time = datetime.now()

        ## 每日重置：跨天后代理次数归零，账号标签里的「任务」状态才会重新变成
        ## 「未代理」（通用脚本同一套口径）
        curdate = datetime.now(tz=UTC4).strftime("%Y-%m-%d")
        if self.cur_user_config.Data.LastProxyDate.strftime("%Y-%m-%d") != curdate:
            self.cur_user_config.Data.LastProxyDate = datetime.now(tz=UTC4)
            await self.cur_user_config.commit()
            self.cur_user_config.Data.ProxyTimes = 0
            await self.cur_user_config.commit()

        self.check_result = await self.check()
        if self.check_result != "Pass":
            logger.warning(f"未通过配置检查: {self.check_result}")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(
                    level="error",
                    message=f"账号 {self.cur_user_item.name} 检查未通过: {self.check_result}",
                ),
            )
            return

        await self.prepare()

        logger.info(f"开始代理账号: {self.cur_user_uid}")
        await self.cur_user_item.set_state(status="运行")

        for i in range(self.script_config.Run.RunTimesLimit):
            if self.run_complete:
                break
            begin_attempt(self, i + 1)

            logger.info(
                f"账号 {self.cur_user_item.name} - 尝试次数: {i + 1}/{self.script_config.Run.RunTimesLimit}"
            )
            self.log_start_time = datetime.now().astimezone()
            self.log_start_at = time.monotonic()
            self.cur_user_log = LogRecord()
            self.cur_user_log = await self.cur_user_item.add_log_record(
                self.log_start_time, self.cur_user_log
            )

            await self.run_once()

            if self.cur_user_log.status == "Success!":
                self.run_complete = True
                await self.cur_user_item.set_state(status="完成")
                logger.success(f"账号: {self.cur_user_uid} - BAAH 完成代理任务")
                break

            await self.cur_user_item.set_state(status="异常")
            logger.warning(
                f"账号: {self.cur_user_uid} - 代理任务异常: {self.cur_user_log.status}"
            )
            if self.cur_user_log.status == _MANUAL_UPDATE_STATUS:
                break
            await asyncio.sleep(3)

    async def _ensure_emulator_online(self) -> bool:
        """由本软件拉起模拟器并等待其在线。

        模拟器的启动与关闭统一由 MAS 调度，BAAH 只负责连接；冷启动耗时较长，
        在这里等它就绪，避免占用 BAAH 自身的等待窗口。
        """

        if self.emulator_manager is None:
            return True

        await self.script_info.set_log("正在启动模拟器")
        ## 状态必须落在后端既有枚举（等待/运行/完成/异常）里：调度台与前端
        ## 都用 `=== '运行'` 判断任务是否在跑，自造后缀会让这些比较全部失效
        await self.cur_user_item.set_state(status="运行")

        try:
            with operation(self, "start_game"):
                device_info = await self.emulator_manager.open(
                    str(game_device_id(self.script_config))
                )
        except Exception as e:
            logger.opt(exception=True).warning(f"启动模拟器失败: {e}")
            await self.handle_pre_script_error("启动模拟器失败", e)
            return False

        self.emulator_adb_address = str(device_info.adb_address or "")
        logger.success(f"模拟器已就绪, ADB 地址: {self.emulator_adb_address}")
        return True

    def _emulator_runtime_values(self) -> dict[str, object]:
        """把模拟器调度结果折算成 BAAH 侧的托管项。

        BAAH 的目标设备有两种表达：``TARGET_IP_PATH:TARGET_PORT`` 拼成地址，
        或由 ``ADB_SEIAL_NUMBER`` 直接给串号（键名沿用上游既有拼写）。这里按
        MAS 解析出的实际地址择一写入，用户无需在 BAAH 侧维护任何一项。
        """

        address = self.emulator_adb_address.strip()
        if not address:
            return {}

        host, separator, port = address.rpartition(":")
        if not separator or not host:
            ## 形如 emulator-5554 的串号（雷电等）：按串号直连。
            ## 落回地址写法会让 BAAH 用它自己那份手填端口，静默连错设备
            return {
                "ADB_SEIAL_NUMBER": address,
                "ADB_DIRECT_USE_SERIAL_NUMBER": True,
            }

        return {
            "TARGET_IP_PATH": host,
            "TARGET_PORT": int(port) if port.isdigit() else port,
        }

    def _plan_stage_runtime_values(self) -> dict[str, Any]:
        """按账号选的关卡计划表覆盖 BAAH 的五类非活动关卡配置。

        ``Info.StageMode`` 为 ``Fixed`` 时**一个字节都不动**，用户在 BAAH 界面里自己配的
        多天轮换原样保留；选了计划表才用计划表当天那一格的 key 覆盖。

        计划表一天的 key 里，五个字段各有三种状态，写进 BAAH 的方式也不同：
        缺席（字段不在 key 里）＝这一项根本不写，BAAH 沿用自己配置里的关卡与开关；
        空数组＝今天这一类不打，直接写空数组（BAAH 用「数组长度不为 0」判断
        要不要做，空数组会被它跳过）；有值＝按下面的单元素数组写。

        **有值时这些字段都必须写成单元素数组**：BAAH 取槽位的方式是
        ``time.localtime().tm_mday % len(数组)``（本月第几天对数组长度取模）。数组长度
        为 1 时 ``today % 1 == 0``，永远命中第 0 项，「今天打什么」就完全由计划表决定；
        若照抄计划表那套多天数组，1~31 号会与计划表的「周几」整体错位，每天都在打别的
        天该打的关卡。空数组同样不能包成单元素数组：BAAH 会把那个空列表当成当天的
        关卡列表去跑，而不是「今天不打」。
        """

        stage_mode = str(self.cur_user_config.Info.StageMode)
        if stage_mode == "Fixed":
            return {}

        try:
            plan = Config.PlanConfig[uuid.UUID(stage_mode)]
        except (KeyError, ValueError) as e:
            logger.warning(
                f"未找到关卡计划表 {stage_mode}, 本次按 BAAH 里的关卡配置运行: {e}"
            )
            return {}

        if not isinstance(plan, BAAHPlanConfig):
            logger.warning(
                f"关卡计划表 {stage_mode} 不是 BAAH 计划表"
                f"({type(plan).__name__}), 本次按 BAAH 里的关卡配置运行"
            )
            return {}

        try:
            key = plan.get_current_key()
        except (KeyError, TypeError) as e:
            logger.warning(
                f"关卡计划表 {stage_mode} 取不到当天关卡, "
                f"本次按 BAAH 里的关卡配置运行: {e}"
            )
            return {}

        if not isinstance(key, dict):
            logger.warning(
                f"关卡计划表 {stage_mode} 当天的 key 不是键值对象, "
                "本次按 BAAH 里的关卡配置运行"
            )
            return {}

        runtime_values: dict[str, Any] = {}
        for field, option_name in BAAH_STAGE_OPTIONS.items():
            if field not in key:
                ## 缺席：这一项不写，不覆盖 BAAH 自己配置里的关卡与开关
                continue

            stage_value = key[field]
            if not stage_value:
                ## 空数组：今天不打这一类
                runtime_values[option_name] = []
                continue

            runtime_values[option_name] = [[stage_value]]

        return runtime_values

    async def _stage_runtime_values(self) -> dict[str, Any]:
        """活动优先开启时，有活动只刷活动关，无活动使用计划表。

        活动关的具体关卡与次数由 BAAH 配置维护，不再从 MAS 计划表下发。
        排期获取失败保留原有计划下发行为，不将未知状态当成没有活动。
        """

        if not bool(self.cur_user_config.Info.IfEventFirst):
            return self._plan_stage_runtime_values()

        line_type: _tool_bluearchive_activity.BlueArchiveLineType = (
            self.cur_user_config.Info.ActivityLineType
        )
        running = await _tool_bluearchive_activity.has_running_activity(line_type)
        if running is None:
            logger.warning("未取到碧蓝档案活动排期, 本次沿用计划表或 BAAH 原生配置")
            return self._plan_stage_runtime_values()

        if running:
            runtime_values: dict[str, Any] = {}
        else:
            runtime_values = {
                **self._plan_stage_runtime_values(),
                "EVENT_QUEST_LEVEL": [],
            }
            logger.info("碧蓝档案当前没有活动, 本次使用计划表或 BAAH 原生配置")

        try:
            user_config = read_json(self.user_config_path)
        except Exception as e:
            logger.opt(exception=True).warning(
                f"读取 BAAH 配置失败, 本次沿用计划表或 BAAH 原生配置: {e}"
            )
            return self._plan_stage_runtime_values() if running else runtime_values

        updated, note = prioritize_event_quest(
            user_config.get("TASK_ORDER_GROUP"), enabled=running
        )
        if updated is None:
            logger.warning(f"活动关优先已跳过，沿用计划表或 BAAH 原生配置: {note}")
            return self._plan_stage_runtime_values() if running else runtime_values

        # 确认活动任务能够启用后，才关闭其他扫荡，避免任务线异常时一项都不打。
        if running:
            runtime_values = {option: [] for option in BAAH_STAGE_OPTIONS.values()}
            logger.info("碧蓝档案当前有活动, 跳过计划表并仅执行活动扫荡")
        logger.info(note)
        runtime_values["TASK_ORDER_GROUP"] = updated
        return runtime_values

    async def run_once(self) -> None:
        """执行一次 BAAH 运行。

        启动模拟器、写入托管配置、启动进程、等待日志判定，
        最后无论成功失败都恢复托管配置。
        """

        # manager 持有从更新准备到全体账号收尾的目录锁；独立调用的
        # AutoProxyTask 仍然自己获取锁，避免同一 BAAH 安装中的配置被并发写入。
        if getattr(self, "directory_reserved", False):
            await self._run_once_locked()
        else:
            async with _utils_update_files.directory_lock(self.root_path.resolve()):
                await self._run_once_locked()

    async def _run_once_locked(self) -> None:
        """持有安装目录锁时执行，归档、读取和最终还原均不与其他任务交错。"""

        self.wait_event.clear()

        if not await self._ensure_emulator_online():
            return

        ## 运行前归档该账号的 BAAH 配置（按账号分桶，指纹去重，失败不阻断
        ## 任务）：锁内归档，确保不会把另一个任务的托管取值当成用户原配置。
        from .tools.backup_archive import archive_native_backup

        try:
            archive_native_backup(
                self.config_dir, self.user_config_path.stem, str(self.cur_user_uid)
            )
        except Exception:
            logger.opt(exception=True).warning(
                "BAAH 运行前配置归档失败，已跳过（不阻断任务）"
            )

        ## 关卡计划表与活动关优先是用户在账号页单独打开的开关，与「托管 BAAH
        ## 运行配置」无关：托管没开时它们照样要在本次运行生效。两者都只在这一次
        ## 运行里成立，所以仍然走托管项写盘、跑完由 restore_managed_config 还原
        runtime_values = await self._stage_runtime_values()

        if self.if_manage_config:
            ## 模拟器地址属于「接管」范畴，只在开了托管时注入
            runtime_values.update(self._emulator_runtime_values())

        if not runtime_values:
            ## 既没开托管、也没开计划表 / 活动关优先：BAAH 完全按自己的配置跑
            logger.info("本次运行没有需要写入 BAAH 配置的取值, 跳过配置托管")
        else:
            try:
                self.managed_backup = apply_managed_config(
                    self.user_config_path,
                    self.software_config_path if self.if_manage_config else None,
                    runtime_values,
                    include_managed=self.if_manage_config,
                )
            except Exception as e:
                logger.opt(exception=True).warning(f"写入 BAAH 托管配置失败: {e}")
                await self.handle_pre_script_error("写入 BAAH 托管配置失败", e)
                return

        try:
            await self._run_launched()
        finally:
            ## 本次运行的进程此时已经结束、日志不再增长，正是收尾采集的时机。
            ## 先于配置恢复执行，是因为恢复失败会向上抛出，采集不能因此漏掉；
            ## 放在 finally 里则是因为 BAAH 每次运行各有自己的日志文件，采集
            ## 会话必须随着本次运行一起收尾（close 幂等）
            try:
                await self._close_log_collect()
            finally:
                await self._restore_managed_config()

    async def _restore_managed_config(self) -> None:
        """恢复托管配置，并把恢复失败明确告知用户。

        恢复失败不能让整个任务失败（此时任务往往已经跑完），但也绝不能静默：
        用户的配置文件会一直带着本次运行写入的托管值，界面却显示一切正常。
        """

        failures = restore_managed_config(self.managed_backup)
        self.managed_backup = None

        if not failures:
            return

        message = "恢复 BAAH 配置失败, 请检查配置文件是否可写: " + "; ".join(failures)
        logger.error(message)
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="error", message=message),
        )

    async def _run_launched(self) -> None:
        """启动 BAAH 进程并等待日志给出结果"""

        if self.process_manager is None:
            raise RuntimeError("自动代理任务尚未完成初始化")

        config_name = self.user_config_path.name
        logger.info(f"运行 BAAH 任务: {self.baah_path}, 配置: {config_name}")

        ## 记录启动时刻：BAAH 每次运行都会新建日志文件，据此锁定本次日志
        launch_at = time.time()

        try:
            with operation(self, "start_script"):
                await self.process_manager.open_process(self.baah_path, config_name)
        except Exception as e:
            logger.opt(exception=True).warning(f"启动 BAAH 进程失败: {e}")
            await self.handle_pre_script_error("启动 BAAH 进程失败", e)
            return

        await self.script_info.set_log("正在等待 BAAH 日志文件生成")
        log_path: Path | None = None
        wait_started_at = time.monotonic()
        deadline = wait_started_at + _LOG_FILE_WAIT_SECONDS
        while time.monotonic() < deadline:
            log_path = latest_log_file(self.log_dir, launch_at)
            if log_path is not None:
                break
            ## 状态带上已等待秒数：否则界面在整个等待窗口里都是一句静止的
            ## 文案，用户无法区分「正在等」与「已经卡死」
            await self.script_info.set_log(
                f"正在等待 BAAH 日志文件生成（已等待 "
                f"{int(time.monotonic() - wait_started_at)} 秒）"
            )
            await asyncio.sleep(1)

        if log_path is None:
            await self.handle_pre_script_error("未找到 BAAH 日志文件")
            return

        self.script_log_path = log_path
        logger.success(f"成功定位到日志文件: {self.script_log_path}")
        ## 采集会话必须建在文件定位之后：日志源从当前文件末尾起只取新增内容，
        ## 这里记录下的起点正好是 BAAH 写出任务节点之前的位置
        self._start_log_collect()
        ## 定位成功后立刻改写状态：日志监控要等 BAAH 写出首批日志行才会回调，
        ## 不改写的话界面会继续停在「正在等待日志文件生成」，看起来像没进展
        await self.script_info.set_log(
            f"已定位 BAAH 日志文件 {log_path.name}, 正在读取日志"
        )

        ## 时间戳区间按首行实际排版推算；监控器也在这里才构造，让它补齐 %M:%S
        ## 缺失小时所用的基准落在日志真正出现之后，跨整点时不会把首行算成上个小时
        time_range = resolve_log_time_range(log_path, BAAH_LOG_TIME_FORMAT)
        if time_range is None:
            await self.handle_pre_script_error("无法从 BAAH 日志首行识别时间戳位置")
            return

        self.log_monitor = LogMonitor(
            time_range,
            BAAH_LOG_TIME_FORMAT,
            self.check_log,
        )

        point(self, "run")
        await self.log_monitor.start_monitor_file(
            self._resolve_log_file_path, self.log_start_time
        )
        await self.wait_event.wait()
        await self.log_monitor.stop()

        ## 命中成功标记只说明任务跑完了，BAAH 还要执行收尾（自动退出与用户的
        ## POST_COMMAND）：先给它时间自己走完，超时才强制结束
        if self.cur_user_log.status == "Success!":
            point(self, "run", state="succeeded", key=self._log_result_key)
            await self._wait_process_exit()
        else:
            point(self, "run", state="failed", key=self._log_result_key)

        await self.kill_managed_process()
        await asyncio.sleep(_PROCESS_EXIT_WAIT_SECONDS)

    async def _wait_process_exit(self) -> None:
        """等待 BAAH 自行退出，给它执行收尾命令的机会。"""

        if self.process_manager is None:
            return

        deadline = time.monotonic() + _PROCESS_GRACE_SECONDS
        while time.monotonic() < deadline:
            if not await self.process_manager.is_running():
                return
            await asyncio.sleep(1)

        logger.warning(
            f"BAAH 进程在 {_PROCESS_GRACE_SECONDS} 秒内未自行退出, 将强制结束"
        )

    def _resolve_log_file_path(self) -> Path:
        """返回当前会话的日志文件路径"""

        if self.script_log_path is None:
            raise RuntimeError("尚未定位到 BAAH 日志文件")
        return self.script_log_path

    def _start_log_collect(self) -> None:
        """按本次运行的日志文件开始采集 BAAH 的任务节点。

        BAAH 每次运行都新建一个日志文件，因此采集会话只能建在文件定位之后，
        且每次运行各建一个：日志源从文件末尾起采集（``start_from_end=True``），
        只取会话内新增的行，运行前已有的启动信息不会混进结果。

        上一次运行采集到的节点在这里丢弃：``RunTimesLimit`` 重试会让同名任务
        在报告里重复出现，而报告要呈现的是最终一次运行的流程。
        """

        self.user_state(self.cur_user_item).push_log.clear()
        if not self.push_log_enabled or self.script_log_path is None:
            return

        self._prepare_log_details(
            self.script_log_path,
            mode=self.user_state(self.cur_user_item).push_log_mode,
            enabled=self.push_log_enabled,
            rotated_name=None,
        )

    async def _close_log_collect(self) -> None:
        """本轮与崩溃兜底共用幂等收尾，返回前节点已交付。"""
        await self._close_log_details()

    async def check_log(self, log_content: list[str], latest_time: datetime) -> None:
        """日志回调：判定本次运行的结果"""

        log = "".join(log_content)
        ## 日志内容始终写入任务记录：结果判定与任务记录都是基础能力，
        ## 与「是否推送任务节点详情」无关，开关只决定要不要采集节点
        await self.cur_user_log.set_state(content=log_content)
        await self.script_info.set_log(log)

        if hit := match_log_signs(log, self.log_signs, key="success"):
            status, key = "Success!", hit.key
        elif self.is_log_stalled(
            latest_time, minutes=self.script_config.Run.RunTimeLimit
        ):
            status, key = "脚本进程超时", "log_timeout"
        elif hit := match_log_signs(log, self.log_signs, key="failure"):
            status, key = "BAAH 运行出错", hit.key
            if _requires_manual_game_update(log):
                status = _MANUAL_UPDATE_STATUS
        elif (
            self.process_manager is not None and await self.process_manager.is_running()
        ):
            status, key = "BAAH 正常运行中", ""
        else:
            ## 进程已退出但未命中成功标记：不能确认任务完成
            status, key = "BAAH 在完成任务前退出", "process_exit"
        await self.cur_user_log.set_state(status=status)
        self._log_result_key = key

        logger.debug(f"BAAH 日志分析结果: {self.cur_user_log.status}")
        if self.cur_user_log.status != "BAAH 正常运行中":
            logger.info(f"BAAH 任务结果: {self.cur_user_log.status}, 日志锁已释放")
            self.wait_event.set()

    async def kill_managed_process(self) -> None:
        """中止本次运行托管的进程"""

        if self.process_manager is None:
            return

        try:
            logger.info(f"中止 BAAH 进程: {self.baah_path}")
            point(self, "stop_script")
            await self.process_manager.kill()
            await process.kill_process(self.baah_path)
        except Exception as e:
            logger.opt(exception=True).warning(f"中止 BAAH 进程失败: {e}")

    async def handle_pre_script_error(
        self, error_message: str, e: Exception | None = None
    ) -> None:
        """处理运行前的准备阶段错误"""

        if e is None:
            logger.warning(f"账号: {self.cur_user_uid} - {error_message}")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=error_message),
            )
        else:
            logger.opt(exception=True).warning(
                f"账号: {self.cur_user_uid} - {error_message}: {e}"
            )
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=f"{error_message}: {e}"),
            )

        await self.cur_user_log.set_state(content=[f"{error_message}, 无日志记录"])
        await self.cur_user_log.set_state(status=error_message)

        await self.kill_managed_process()

        await Notify.send_notice(
            LocalNotice(
                title="账号自动代理出现异常！",
                message=f"账号 {self.cur_user_item.name} 自动代理时{error_message}",
                ticker=f"{self.cur_user_item.name}的自动代理出现异常",
                duration_seconds=3,
            )
        )

    async def final_task(self):
        """运行结束后的收尾工作"""

        if self.check_result != "Pass":
            await self.cur_user_item.set_state(status="异常")
            return

        self.history.begin_user_history_capture(
            self.script_info,
            self.cur_user_item,
            failed=bool(self.cur_user_item.log_record)
            and not self.run_complete
            and not self.stopped_manually,
        )

        if self.log_monitor is not None:
            await self.log_monitor.stop()

        await self.kill_managed_process()

        await self._restore_managed_config()

        if self.run_complete:
            ## 与通用脚本同一套口径：当天首次成功才递减剩余天数，代理次数始终累加。
            ## 不更新的话账号标签会一直停在「任务：未代理」、剩余天数也不减
            if (
                self.cur_user_config.Data.ProxyTimes == 0
                and self.cur_user_config.Info.RemainedDay != -1
            ):
                self.cur_user_config.Info.RemainedDay = (
                    self.cur_user_config.Info.RemainedDay - 1
                )
                await self.cur_user_config.commit()
            self.cur_user_config.Data.ProxyTimes = (
                self.cur_user_config.Data.ProxyTimes + 1
            )
            await self.cur_user_config.commit()

        await self.run_user_scripts_after()

        history_records = []
        for t, log_item in self.cur_user_item.iter_history_logs():
            if log_item.status == "BAAH 正常运行中" or (
                self.stopped_manually
                and log_item is self.cur_user_log
                and log_item.status == "未开始监看日志"
            ):
                await log_item.set_state(status="任务被用户手动中止")

            was_cancelled = (
                self.stopped_manually
                and log_item is self.cur_user_log
                and log_item.status == "任务被用户手动中止"
            )
            if len(log_item.content) == 0:
                await log_item.set_state(content=["未捕获到任何日志内容"])
                if not was_cancelled:
                    await log_item.set_state(status="未捕获到日志")

            history_records.append(
                HistoryWrite(
                    time=t.astimezone(UTC4),
                    username=self.cur_user_item.name,
                    script_name=self.script_info.name,
                    status=(
                        "success"
                        if log_item.status == "Success!"
                        else "cancelled"
                        if was_cancelled
                        else "error"
                    ),
                    message=log_item.status,
                    logs="".join(log_item.content),
                )
            )

        if history_records:
            await self.history.save_user_history(
                history_records,
                script=self.script_info,
                user=self.cur_user_item,
                log_warning=logger.opt(exception=True).warning,
            )

        await self._push_statistic(
            manual_update=bool(
                history_records and history_records[-1].message == _MANUAL_UPDATE_STATUS
            )
        )

    async def _push_statistic(self, *, manual_update: bool) -> None:
        """推送本账号的统计信息通知。

        渠道由该账号的 ``Notify`` 配置决定（邮件 / Server 酱 / 自定义 Webhook），
        未开启通知时整条链路直接返回，不发任何内容。
        """

        statistics = {
            "user_info": self.cur_user_item.name,
            "start_time": self.user_start_time.strftime("%Y-%m-%d %H:%M:%S"),
            "end_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "user_result": (
                "代理任务全部完成"
                if self.run_complete
                else _MANUAL_UPDATE_STATUS
                if manual_update
                else self.cur_user_item.status
            ),
        }
        success_symbol = "√" if self.run_complete else "X"
        title = (
            f"{datetime.now().strftime('%m-%d')} |{success_symbol}|  "
            f"{self.cur_user_item.name} 的自动代理统计报告"
        )

        try:
            await Notify.push_statistics_report(
                payload=build_script_statistics_payload(
                    title=title, message=statistics, result_label="BAAH 执行结果"
                ),
                user_config=self.cur_user_config,
                task_info=self.task_info,
            )
        except Exception as e:
            logger.opt(exception=True).warning(f"推送统计信息时出现异常: {e}")

    async def on_crash(self, e: Exception):
        """任务异常时的清理"""

        await self.cur_user_item.set_state(status="异常")
        logger.opt(exception=True).warning(f"BAAH 任务出现异常: {e}")

        try:
            if self.log_monitor is not None:
                await self.log_monitor.stop()
        except Exception as stop_error:
            logger.opt(exception=True).warning(f"停止日志监控失败: {stop_error}")

        try:
            await self.kill_managed_process()
        except Exception as kill_error:
            logger.opt(exception=True).warning(f"清理 BAAH 进程失败: {kill_error}")

        try:
            await self._restore_managed_config()
        except Exception as restore_error:
            logger.opt(exception=True).warning(
                f"恢复 BAAH 托管配置失败: {restore_error}"
            )

        ## 异常可能发生在 run_once 的 finally 之前，这里兜底收尾采集（close 幂等）
        await self._close_log_collect()

        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="error", message=f"BAAH 任务出现异常: {e}"),
        )

    def _prepare_log_details(
        self, path: Path, *, mode: str, enabled: bool, rotated_name: str | None
    ) -> None:
        """本专项固定来源与账号；读取和交付时机由自身生命周期控制。"""
        self._log_user = self.cur_user_item
        self.user_state(self._log_user).push_log_mode = mode
        self._log_source = None
        self._log_pipeline = None
        self._log_close_task = None
        self._log_failed = False
        if not enabled:
            return
        try:
            pipeline = log_box.LogPipeline()

            for rule in _push_log.BAAH_PUSH_RULES:
                pipeline.add_rule(*rule)
            pipeline.postprocessors.append(_push_log.baah_resolve)
            source = log_source.LogSource(
                path, start_from_end=True, rotated_name=rotated_name
            )
            source.open()
            self._log_source = source
            self._log_pipeline = pipeline
        except Exception:
            self._log_failed = True
            logger.opt(exception=True).warning("BAAH 节点采集初始化失败")

    async def _close_log_details(self) -> None:
        """本专项只交付一次；取消先等待交付完成再继续传播。"""
        if self._log_user is None:
            return
        if self._log_close_task is None:
            self._log_close_task = asyncio.create_task(self._collect_log_details())
        cancelled = None
        while not self._log_close_task.done():
            try:
                await asyncio.shield(self._log_close_task)
            except asyncio.CancelledError as error:
                cancelled = error
        self._log_close_task.result()
        if cancelled is not None:
            raise cancelled

    async def _collect_log_details(self) -> None:
        user = self._log_user
        source = self._log_source
        pipeline = self._log_pipeline
        if user is None or (source is None and not self._log_failed):
            return
        if not self._log_failed:
            try:
                assert source is not None and pipeline is not None

                def read():
                    for line in source.read_new():
                        pipeline.feed(line, timestamp=time.time())
                    return pipeline.finish()

                entries = await asyncio.to_thread(read)
                for key in pipeline.matched_keys:
                    point(self, "special", state="matched", key=key)
                for entry in entries:
                    await self.user_state(user).append_push_log(
                        (entry.log_type, entry.text, entry.timestamp)
                    )
            except Exception:
                self._log_failed = True
                logger.opt(exception=True).warning("节点采集或交付失败")

        if self._log_failed:
            try:
                await self.user_state(user).append_push_log(
                    (LOG_TYPE_NORMAL, "⚠️ 节点采集失败", time.time())
                )
            except Exception:
                logger.opt(exception=True).warning("节点采集失败提示无法交付")
