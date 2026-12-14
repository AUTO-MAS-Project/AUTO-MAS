#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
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


"""主 WebSocket 消息协议

统一信封为 WSEnvelope {id, type, data}，前后端均按 id + type 路由。
消息类别常量与 frontend/src/services/websocket/types.ts 保持一致。
"""

from typing import Dict, Mapping, Optional

from pydantic import JsonValue, ValidationError

from app.models.schema import WSEnvelope
from app.utils import get_logger

logger = get_logger("WS协议")


# ==================== 固定路由 ID ====================

ID_MAIN = "Main"
ID_CONFIG = "Config"
CONFIG_UI_CHANGED = "config.ui.changed"
ID_PLUGIN = "Plugin"
PLUGIN_CAPABILITIES_UPDATED = "plugin.capabilities.updated"
PLUGIN_MESSAGE = "plugin.message"
ID_I18N = "I18n"
I18N_UPDATED = "i18n.updated"
ID_TASK_MANAGER = "TaskManager"
ID_UPDATE = "Update"
ID_GAME_SIGN = "GameSign"
ID_EMULATOR_MANAGER = "EmulatorManager"
ID_MCP = "MCP"
MCP_STATUS_UPDATED = "mcp.status.updated"


# ==================== 消息类别（后端 → 前端） ====================

# 任务消息（id 为任务 UUID）
TASK_INFO_UPDATED = "task.info.updated"
TASK_LOG_UPDATED = "task.log.updated"
TASK_NOTICE = "task.notice"
TASK_COMPLETED = "task.completed"
# 配置会话结束、本次改动被丢弃（id 为任务 UUID）：前端据此显式弹窗，不再只提示已保存
TASK_CONFIG_DISCARDED = "task.config.discarded"

# 任务创建通知（id=TaskManager）
TASK_CREATED = "task.created"
# 逐脚本、逐轮的执行边界（id=TaskManager），不随任务快照重放。
TASK_SCRIPT_STARTED = "task.script.started"
TASK_SCRIPT_FINISHED = "task.script.finished"

# 应用生命周期与电源（id=Main）
BACKEND_SHUTDOWN_READY = "backend.shutdown.ready"
# 启动期攒下来、主连接建立后一次性发出的系统通知（id=Main）：配置迁移结果之类。
SYSTEM_NOTICE = "system.notice"
DESKTOP_SESSION_LOGIN_FINISHED = "desktop-session.login.finished"
DESKTOP_SESSION_LOGIN_NEEDED = "desktop-session.login.needed"
FRONTEND_CLOSE_REQUESTED = "frontend.close.requested"
# 与上一条同理，只是收尾后由 Electron 重新拉起：队列的「完成后操作」选了重启软件
FRONTEND_RESTART_REQUESTED = "frontend.restart.requested"
POWER_COUNTDOWN_UPDATED = "power.countdown.updated"
POWER_COUNTDOWN_CANCELLED = "power.countdown.cancelled"
POWER_SIGN_UPDATED = "power.sign.updated"

# 更新下载（id=Update）
UPDATE_PROGRESS = "update.progress"
FLUXDOWN_INSTALL_PROGRESS = "fluxdown.install.progress"

# MFW 运行环境准备（下载 MaaFramework、建 agent 环境），id 用托管 ID
MAAFW_ENV_PREPARE_PROGRESS = "maafw.env-prepare.progress"
# MFW 项目手动更新过程（检查 / 下载 / 覆盖 / 校验与逐行日志），id 用托管 ID
MAAFW_PROJECT_UPDATE_PROGRESS = "maafw.project-update.progress"
UPDATE_COMPLETED = "update.completed"
UPDATE_FAILED = "update.failed"
UPDATE_CANCELLED = "update.cancelled"

# 游戏签到结果（id=GameSign）
GAMESIGN_RESULT_UPDATED = "gamesign.result.updated"

# 通用错误提示（id=EmulatorManager）
EMULATOR_NOTICE = "emulator.notice"

# 模拟器启动 / 关闭 / 显示 / 隐藏这类后台操作结束（id=EmulatorManager）
EMULATOR_OPERATION_FINISHED = "emulator.operation.finished"

# ModAVD 更新（下载 / 解包 / 核对 / 换上）的进度（id=EmulatorManager，data 里带根目录）
AVD_UPDATE_PROGRESS = "emulator2.avd-update.progress"

# 虚拟显示器（id=Main）：真实显示器回来了但有任务在跑，问用户要不要拆；以及提示已作废
DISPLAY_DETACH_PROMPT = "display.detach.prompt"
DISPLAY_DETACH_PROMPT_CLOSED = "display.detach.prompt.closed"


# ==================== 主连接关闭码（后端 → 前端） ====================

# 旧主连接被新连接替换。4000-4999 为 WebSocket 应用私有段；前端据此停止自动重连、
# 安静让位给新窗口，否则两个前端会互相把对方踢下线。reason 为机器可读 ASCII 标记。
CLOSE_CODE_REPLACED = 4001
CLOSE_REASON_REPLACED = "replaced-by-new-connection"


def parse_envelope(raw: object) -> Optional[WSEnvelope]:
    """解析入站消息为统一信封，非法消息记录后丢弃。

    Args:
        raw (object): 已反序列化的入站消息对象。

    Returns:
        Optional[WSEnvelope]: 合法时返回信封，否则返回 None。
    """
    if not isinstance(raw, dict):
        logger.warning(f"入站消息不是对象，已丢弃: {type(raw).__name__}")
        return None
    try:
        return WSEnvelope(**raw)
    except ValidationError as e:
        logger.warning(f"入站消息不符合信封格式，已丢弃: {e.error_count()} 个字段错误")
        return None


def build_message(
    id: str,
    type: str,
    data: Optional[Mapping[str, JsonValue]] = None,
) -> Dict[str, JsonValue]:
    """构造统一信封消息体。

    Args:
        id (str): 路由 ID。
        type (str): 消息类别。
        data (Optional[Mapping[str, JsonValue]]): JSON 消息数据。

    Returns:
        Dict[str, JsonValue]: 可直接序列化发送的消息体。
    """
    return WSEnvelope(id=id, type=type, data=dict(data or {})).model_dump(mode="json")
