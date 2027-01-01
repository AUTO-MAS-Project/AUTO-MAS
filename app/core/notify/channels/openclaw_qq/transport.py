#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

"""QQ 官方机器人扫码绑定、Token 管理和私聊、群聊出站消息服务。

用户只需要扫描 QQ 官方机器人提供的二维码。App ID、客户端密钥和目标用户
OpenID 都由官方扫码流程返回，并由本模块负责保存和换取短期访问令牌；这些
协议凭据不进入公开设置 schema。
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import uuid
from collections import OrderedDict
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING, Any, Callable, Literal
from urllib.parse import quote, urlparse

if TYPE_CHECKING:
    from websockets.asyncio.client import ClientConnection

from app.core.notify.channels.common import RemoteHTTPError, split_text
from app.models.notification import NotificationImage
from app.models.notification.channel import (
    DeliveryErrorKind,
    NotificationCommandAction,
    NotificationDeliveryError,
    QQSessionDependencies,
)
from app.utils import get_logger
from app.utils import secret as platform_secret

logger = get_logger("QQ官方机器人")

PORTAL_BASE_URL = "https://q.qq.com"
API_BASE_URL = "https://api.sgroup.qq.com"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
QR_CONNECT_URL = "https://q.qq.com/qqbot/openclaw/connect.html"
QR_SESSION_TTL_SECONDS = 5 * 60
QR_REQUEST_TIMEOUT_SECONDS = 15
API_REQUEST_TIMEOUT_SECONDS = 15
MEDIA_UPLOAD_TIMEOUT_SECONDS = 60
MAX_IMAGE_UPLOAD_BYTES = 30 * 1024 * 1024
TEXT_CHUNK_LIMIT = 3800
MESSAGE_SEQUENCE_MAX = 0xFFFFFFFF
USER_AGENT = "AUTO-MAS QQ Official Bot"
_COMMAND_ACTIONS: dict[str, NotificationCommandAction] = {
    "重试": "retry_script",
    "retry": "retry_script",
    "启动队列": "start_queue",
    "start": "start_queue",
}
_HELP_COMMANDS = {"帮助", "help"}
_LIST_COMMANDS = {"列表", "list"}
_COMMAND_HELP: dict[NotificationCommandAction, str] = {
    "retry_script": (
        "重试 / retry <托管完整名称>：按当前自动代理配置重试脚本。\n"
        "重试 help / retry help：查看帮助。\n"
        "重试 list / retry list [页码]：查看已配置的托管名称。\n"
        "名称须与 MAS 中完全一致；与帮助或列表指令冲突时，在名称前加 --。\n"
        "示例：retry -- help、retry -- list 2；名称为 -- help 时用 retry -- -- help。"
    ),
    "start_queue": (
        "启动队列 / start <队列完整名称>：按当前队列配置运行一次。\n"
        "启动队列 help / start help：查看帮助。\n"
        "启动队列 list / start list [页码]：查看已配置的队列名称。\n"
        "名称须与 MAS 中完全一致；与帮助或列表指令冲突时，在名称前加 --。\n"
        "示例：start -- help、start -- list 2；名称为 -- help 时用 start -- -- help。"
    ),
}
_GLOBAL_HELP = (
    "QQ 机器人指令：\n"
    "帮助 / help：查看全部指令。\n"
    f"{_COMMAND_HELP['retry_script']}\n"
    f"{_COMMAND_HELP['start_queue']}\n"
    "我的ID / myid：在群内查询自己的群控制 ID。\n"
    "所有指令可加 / 前缀，英文关键字不区分大小写；help/list 也可写帮助/列表。\n"
    "私聊仅接受绑定用户；群内须 @机器人，并遵守群控制成员白名单。"
    "白名单为空时，该群所有成员均可使用。"
)
GATEWAY_READY_TIMEOUT_SECONDS = 30
GATEWAY_RECONNECT_DELAYS = (2, 5, 10, 30)
GATEWAY_INTENTS = 1 << 25  # C2C_GROUP_AT_MESSAGES
GROUP_MESSAGE_INTERVAL_SECONDS = 3.1
GROUP_RATE_LIMIT_COOLDOWN_SECONDS = 60
# Identify 连续被拒达到该次数后，降级为最小事件订阅保住网关连接
GATEWAY_IDENTIFY_FALLBACK_AFTER = 3
# 平台明确拒绝 AppID/AppSecret 时属于配置错误，状态接口应展示错误态并提示重新绑定
_CREDENTIAL_REJECTED_CODES = frozenset({401, 401001, 11200, 11201, 100016})
_CREDENTIAL_REJECTED_HINT = "invalid appid or secret"
_GATEWAY_ERROR_INVALID_CREDENTIALS = "invalid_credentials"
# 平台审查拒绝正文含链接时，把链接替换为该占位文本后补发
_URL_PATTERN = re.compile(r"https?://[^\s]+|www\.[^\s]+", re.IGNORECASE)
_URL_PLACEHOLDER = "[链接已省略]"


@dataclass
class _QrSession:
    """内存中的一次 QQ 官方机器人二维码登录会话。"""

    task_id: str
    aes_key: bytes
    created_at: float
    bound_at: float | None = None

    @property
    def expired(self) -> bool:
        return monotonic() - self.created_at >= QR_SESSION_TTL_SECONDS


@dataclass
class _RuntimeCredentials:
    """无法使用平台密文存储时，仅保留在本次进程内的凭据。"""

    app_id: str
    client_secret: str
    user_openid: str


@dataclass(frozen=True)
class QrStartResult:
    """创建二维码后的公开结果。"""

    session_id: str
    qr_url: str


@dataclass(frozen=True)
class QrCheckResult:
    """二维码轮询后的公开结果。"""

    session_id: str
    state: str
    message: str
    connected: bool = False


@dataclass(frozen=True)
class QQStatus:
    """不包含任何凭据的 QQ 绑定状态。"""

    enabled: bool
    connected: bool
    state: str
    message: str
    error_code: str = ""


@dataclass(frozen=True)
class QQTarget:
    """排队时固定的机器人及接收位置，避免切换绑定或目标后误投。"""

    app_id: str
    target_type: Literal["c2c", "group"]
    openid: str | None


@dataclass(frozen=True)
class QQGroup:
    """自动记录的群；重启后发现时间为空。"""

    openid: str
    last_seen: datetime | None


@dataclass(frozen=True)
class QQGroups:
    """不含机器人凭据的通知模式及自动记录的群。"""

    binding_id: str
    target_type: Literal["c2c", "group", "all"]
    groups: tuple[QQGroup, ...]
    group_command_whitelist: tuple[str, ...] = ()


def _as_int(value: Any) -> int | None:
    """把官方接口可能返回的数字字符串统一为整数。"""

    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _client_kwargs(timeout: float, proxy: Any) -> dict[str, Any]:
    """生成 HTTP 客户端参数，避免环境代理干扰官方接口。"""

    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "trust_env": False,
        "follow_redirects": True,
    }
    if proxy is not None:
        kwargs["proxy"] = proxy
    return kwargs


def _headers(
    *, app_id: str | None = None, access_token: str | None = None
) -> dict[str, str]:
    """构造 QQ 官方接口公共请求头。"""

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    if access_token:
        headers["Authorization"] = f"QQBot {access_token}"
    if app_id:
        headers["X-Union-Appid"] = app_id
    return headers


def _business_code(payload: dict[str, Any]) -> int | None:
    """读取不同 QQ 接口使用的业务错误码字段。"""

    for name in ("code", "retcode", "errcode", "errno"):
        if name in payload:
            code = _as_int(payload.get(name))
            if code is not None:
                return code
    return None


def _business_message(payload: dict[str, Any]) -> str:
    """返回不包含凭据的官方错误描述。"""

    for name in ("message", "msg", "errmsg", "error_description"):
        value = payload.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "未知错误"


def _is_credential_rejected(code: int | None, message: str) -> bool:
    """判断错误是否表示平台拒绝了 AppID/AppSecret。"""

    if code in _CREDENTIAL_REJECTED_CODES:
        return True
    normalized = message.lower()
    if _CREDENTIAL_REJECTED_HINT in normalized:
        return True
    return any(
        str(item) in message for item in _CREDENTIAL_REJECTED_CODES if item >= 100000
    )


class _QQTokenError(NotificationDeliveryError):
    """换取 access_token 时平台返回的业务错误，保留错误码供状态与日志展示。"""

    def __init__(
        self,
        message: str,
        *,
        code: int | None,
        reason: str,
        kind: DeliveryErrorKind,
        retryable: bool,
    ) -> None:
        super().__init__(message, kind=kind, retryable=retryable)
        self.code = code
        self.reason = reason


def _decrypt_client_secret(encrypted: str, key: bytes) -> str:
    """解密官方扫码返回的 AES-256-GCM 客户端密钥。"""

    if len(key) != 32:
        raise ValueError("QQ 登录会话密钥长度无效")
    try:
        raw = base64.b64decode(encrypted, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("QQ 登录返回的客户端密钥格式无效") from exc
    if len(raw) <= 12 + 16:
        raise ValueError("QQ 登录返回的客户端密钥长度无效")

    # pycryptodome 已是项目的直接依赖；延迟导入可让普通启动不引入密码学模块。
    from Crypto.Cipher import AES

    iv = raw[:12]
    ciphertext = raw[12:-16]
    tag = raw[-16:]
    try:
        cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
        secret = cipher.decrypt_and_verify(ciphertext, tag)
    except (ValueError, TypeError) as exc:
        raise ValueError("QQ 登录返回的客户端密钥无法解密") from exc
    try:
        result = secret.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ValueError("QQ 登录返回的客户端密钥编码无效") from exc
    if not result:
        raise ValueError("QQ 登录返回的客户端密钥为空")
    return result


class Sender:
    """单账号 QQ 官方机器人通知管理器。"""

    def __init__(self, dependencies: QQSessionDependencies) -> None:
        self.dependencies = dependencies
        self._sessions: dict[str, _QrSession] = {}
        self._session_lock = asyncio.Lock()
        self._session_generation = 0
        self._config_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._credential_lock = asyncio.Lock()
        self._gateway_lock = asyncio.Lock()
        self._hooks_bound = False
        self._runtime_credentials: _RuntimeCredentials | None = None
        self._secret_storage_available: bool | None = None
        self._access_token = ""
        self._access_token_expires_at = 0.0
        self._command_ids: OrderedDict[str, None] = OrderedDict()
        self._msg_seq = 0
        self._gateway_task: asyncio.Task[None] | None = None
        self._gateway_ready = asyncio.Event()
        self._gateway_online = False
        self._gateway_seen_ready = False
        self._gateway_error_code = ""
        self._gateway_error_message = ""
        self._binding_id = uuid.uuid4().hex
        self._groups: dict[str, datetime] = {}
        self._removed_groups: set[str] = set()
        self._group_next_send_at = 0.0

    def groups(self) -> QQGroups:
        """读取自动记录的全部群，不保存群聊天内容。"""

        removed = self._removed_groups | set(
            self._config_value("OpenClawQQRejectedGroupOpenIds")
        )
        groups = tuple(
            QQGroup(openid, self._groups.get(openid))
            for openid in self._config_value("OpenClawQQGroupOpenIds")
            if openid not in removed
        )
        return QQGroups(
            binding_id=self._binding_id,
            target_type=self._config_value("OpenClawQQTargetType"),
            groups=groups,
            group_command_whitelist=tuple(
                self._config_value("OpenClawQQGroupCommandWhitelist", [])
            ),
        )

    async def set_target(
        self,
        *,
        binding_id: str,
        target_type: Literal["c2c", "group", "all"],
        group_command_whitelist: list[str] | None = None,
    ) -> QQGroups:
        """保存通知位置与可选的群控制白名单，拒绝旧绑定页面。"""

        async with self._send_lock, self._credential_lock, self._config_lock:
            if binding_id != self._binding_id:
                raise ValueError("binding_changed")
            if not all(self._credentials()):
                raise ValueError("not_bound")
            values: dict[str, Any] = {"OpenClawQQTargetType": target_type}
            if group_command_whitelist is not None:
                values["OpenClawQQGroupCommandWhitelist"] = list(
                    dict.fromkeys(group_command_whitelist)
                )
            await self.dependencies.config.update(values)
            return self.groups()

    async def _handle_command(
        self, data: dict[str, Any], *, group: bool = False
    ) -> None:
        """按私聊绑定身份或群成员白名单处理命令，不重复调度消息重投。"""

        author = data.get("author")
        content = data.get("content")
        message_id = data.get("id")
        if (
            not isinstance(author, dict)
            or not isinstance(content, str)
            or not isinstance(message_id, str)
            or not message_id
        ):
            return
        if group:
            # GROUP_AT_MESSAGE_CREATE 已由平台确认 @机器人；兼容正文保留的提及段。
            content = re.sub(r"^\s*<@!?[^>]+>\s*", "", content)
        parts = content.strip().removeprefix("/").split(maxsplit=1)
        if not parts:
            return
        command = parts[0].casefold()
        identity_query = group and command in {"我的id", "myid"} and len(parts) == 1
        help_query = command in _HELP_COMMANDS
        action = _COMMAND_ACTIONS.get(command)
        if action is None and not identity_query and not help_query:
            return
        name = parts[1].strip() if len(parts) == 2 else ""
        # 只转义关键字或 -- 前缀，避免把原本名为“-- alpha”的对象错选成 alpha。
        arguments = name.split(maxsplit=1)
        literal_name = (
            len(arguments) == 2
            and arguments[0] == "--"
            and arguments[1].split(maxsplit=1)[0].casefold()
            in (_HELP_COMMANDS | _LIST_COMMANDS | {"--"})
        )
        if literal_name:
            name = arguments[1].strip()
        # 过期事件不可在重连或重启后再次触发任务。
        try:
            timestamp = datetime.fromisoformat(str(data.get("timestamp", "")))
            age = (datetime.now(UTC) - timestamp).total_seconds()
        except (ValueError, TypeError):
            return
        if not -30 <= age <= 300:
            return
        async with self._send_lock:
            app_id, client_secret, user_openid = self._credentials()
            if (
                not self.dependencies.config.get("IfOpenClawQQ")
                or not all((app_id, client_secret, user_openid))
                or message_id in self._command_ids
            ):
                return
            group_target = None
            member_openid = ""
            if group:
                group_openid = data.get("group_openid")
                member_openid = author.get("member_openid")
                if (
                    not isinstance(group_openid, str)
                    or not group_openid
                    or not isinstance(member_openid, str)
                    or not member_openid
                ):
                    return
                group_target = QQTarget(
                    app_id=app_id, target_type="group", openid=group_openid
                )
                try:
                    user_openid = self._validate_target(group_target)
                except (ValueError, RuntimeError):
                    return
                whitelist = self._config_value("OpenClawQQGroupCommandWhitelist", [])
                if not identity_query and whitelist and member_openid not in whitelist:
                    return
            elif author.get("user_openid") != user_openid:
                return
            # 等待发送锁期间可能经过长时间通知投递，执行前再次检查时效。
            if not -30 <= (datetime.now(UTC) - timestamp).total_seconds() <= 300:
                return
            self._command_ids[message_id] = None
            if len(self._command_ids) > 1024:
                self._command_ids.popitem(last=False)
            reply = _GLOBAL_HELP
            if identity_query:
                reply = f"你的群控制 ID：{member_openid}\n请将此 ID 填入 MAS 的群控制成员白名单。"
            elif action is not None and (
                not name
                or (
                    not literal_name
                    and name.split(maxsplit=1)[0].casefold() in _HELP_COMMANDS
                )
            ):
                reply = _COMMAND_HELP[action]
            elif action is not None:
                list_arguments = name.split(maxsplit=1)
                list_page = None
                if not literal_name and list_arguments[0].casefold() in _LIST_COMMANDS:
                    action = (
                        "list_scripts" if action == "retry_script" else "list_queues"
                    )
                    list_page = list_arguments[1] if len(list_arguments) == 2 else "1"
                    name = ""
                if self.dependencies.notification_command_executor is None:
                    reply = "当前无法执行指令，请检查 MAS 是否已完成启动。"
                else:
                    try:
                        reply = await self.dependencies.notification_command_executor(
                            action, name
                        )
                        if list_page is not None:
                            # 每个入站消息只回一页，避免超过 QQ 被动回复条数配额。
                            pages = split_text(reply, TEXT_CHUNK_LIMIT - 120)
                            try:
                                page = int(list_page)
                            except ValueError:
                                page = 0
                            list_command = (
                                "retry" if action == "list_scripts" else "start"
                            )
                            if not 1 <= page <= len(pages):
                                reply = f"页码无效，请使用 {list_command} list 1 至 {len(pages)}。"
                            else:
                                reply = f"第 {page}/{len(pages)} 页\n{pages[page - 1]}"
                                if page < len(pages):
                                    reply += f"\n下一页：{list_command} list {page + 1}"
                    except Exception as exc:
                        logger.warning(f"QQ 指令执行失败：{type(exc).__name__}")
                        reply = "指令处理异常，请在 MAS 中检查任务状态。"
            try:
                await self._send_message_with_token(
                    app_id=app_id,
                    client_secret=client_secret,
                    user_openid=user_openid,
                    group_target=group_target,
                    body={
                        "msg_type": 0,
                        "msg_id": message_id,
                        "msg_seq": 1,
                        "content": reply,
                    },
                )
            except Exception as exc:
                logger.warning(f"QQ 指令回复失败：{type(exc).__name__}")

    async def _handle_group_event(self, event: str, data: dict[str, Any]) -> None:
        """自动记录群；退群或拒收事件立即停止向该群推送。"""

        openid = data.get("group_openid")
        if not isinstance(openid, str) or not openid:
            return
        removed = event in {"GROUP_DEL_ROBOT", "GROUP_MSG_REJECT"}
        if not removed and event not in {
            "GROUP_ADD_ROBOT",
            "GROUP_AT_MESSAGE_CREATE",
            "GROUP_MSG_RECEIVE",
        }:
            return
        if removed:
            # 配置回写即使被信号拒绝，本次进程也不能继续投递到已知退出的群。
            self._groups.pop(openid, None)
            self._removed_groups.add(openid)
        async with self._config_lock:
            groups = list(self._config_value("OpenClawQQGroupOpenIds"))
            rejected = list(self._config_value("OpenClawQQRejectedGroupOpenIds"))
            values = {}
            if removed:
                if openid in groups:
                    values["OpenClawQQGroupOpenIds"] = [
                        item for item in groups if item != openid
                    ]
                if event == "GROUP_MSG_REJECT" and openid not in rejected:
                    values["OpenClawQQRejectedGroupOpenIds"] = [*rejected, openid]
            else:
                if event == "GROUP_AT_MESSAGE_CREATE" and (
                    openid in self._removed_groups or openid in rejected
                ):
                    return
                if openid not in groups:
                    values["OpenClawQQGroupOpenIds"] = [*groups, openid]
                if openid in rejected:
                    values["OpenClawQQRejectedGroupOpenIds"] = [
                        item for item in rejected if item != openid
                    ]
            if values:
                await self.dependencies.config.update(values)
            if not removed:
                self._removed_groups.discard(openid)
                self._groups[openid] = datetime.now(UTC)

    def bind_config_hooks(self) -> None:
        """绑定通知开关变化，关闭时立即丢弃本地访问令牌。"""

        if self._hooks_bound:
            return
        self.dependencies.config.bind("IfOpenClawQQ", self._on_enabled_changed)
        self._hooks_bound = True

    async def start(self) -> None:
        """在后端启动时恢复已绑定机器人的网关连接。"""

        self.bind_config_hooks()
        async with self._credential_lock:
            app_id, client_secret, user_openid = self._credentials()
            if app_id and client_secret and user_openid:
                await self._start_gateway(app_id, client_secret)

    async def stop(self) -> None:
        """停止服务并清理短期访问令牌和临时二维码。"""

        async with self._session_lock:
            self._sessions.clear()
            self._session_generation += 1
        async with self._credential_lock:
            await self._stop_gateway()
            self._invalidate_access_token()

    async def _on_enabled_changed(self, enabled: Any) -> None:
        if not bool(enabled):
            self._invalidate_access_token()

    def _enabled(self) -> bool:
        try:
            return bool(self.dependencies.config.get("IfOpenClawQQ"))
        except (AttributeError, RuntimeError):
            return False

    def _config_value(self, name: str, default: Any = "") -> Any:
        """读取内部配置；平台不支持密文时按未保存处理。"""

        try:
            return self.dependencies.config.get(name)
        except Exception as exc:
            if platform_secret.is_secret_storage_error(exc):
                return default
            raise

    def _can_persist_secrets(self) -> bool:
        """确认是否可以使用配置层的 Windows DPAPI 密文存储。"""

        if self._secret_storage_available is None:
            self._secret_storage_available = platform_secret.supports_secret_storage()
        return self._secret_storage_available

    def _credentials(self) -> tuple[str, str, str]:
        if self._runtime_credentials is not None:
            runtime = self._runtime_credentials
            return runtime.app_id, runtime.client_secret, runtime.user_openid
        return (
            str(self._config_value("OpenClawQQAppId") or "").strip(),
            str(self._config_value("OpenClawQQClientSecret") or "").strip(),
            str(self._config_value("OpenClawQQTargetOpenId") or "").strip(),
        )

    def _clear_gateway_error(self) -> None:
        """凭据恢复可用或重新绑定时清空上一次配置错误。"""

        self._gateway_error_code = ""
        self._gateway_error_message = ""

    def _record_gateway_failure(self, exc: Exception) -> None:
        """记录不可重试的凭据配置错误，供状态接口直接展示。"""

        if (
            isinstance(exc, _QQTokenError)
            and exc.kind == "configuration"
            and not exc.retryable
        ):
            self._gateway_error_code = _GATEWAY_ERROR_INVALID_CREDENTIALS
            detail = exc.reason or str(exc)
            self._gateway_error_message = (
                f"{detail}（错误码 {exc.code}）" if exc.code is not None else detail
            )

    def status(self) -> QQStatus:
        """返回 QQ 绑定状态，不回传 App ID、Secret 或 OpenID。

        只有凭据完整且未被平台拒绝时才视为已连接；凭据被拒绝时返回
        state=error、connected=false 以及可本地化的 errorCode。
        """

        app_id, client_secret, user_openid = self._credentials()
        bound = bool(app_id and client_secret and user_openid)
        error_code = ""
        if not bound:
            connected = False
            state = "disconnected"
            message = "请扫码绑定 QQ 官方机器人"
        elif self._gateway_error_code:
            connected = False
            state = "error"
            error_code = self._gateway_error_code
            message = (
                f"QQ 官方机器人凭据无效：{self._gateway_error_message}。"
                "请重新扫码绑定，或在“高级：手动配置机器人”中重置 AppSecret"
            )
        else:
            connected = True
            state = (
                "connected"
                if self._gateway_online
                else "reconnecting"
                if self._gateway_seen_ready
                else "connecting"
            )
            message = (
                "QQ 官方机器人消息网关已连接；发送通知仍需与机器人建立好友关系"
                if self._gateway_online
                else "QQ 官方机器人已绑定，正在连接消息网关"
            )
        return QQStatus(
            enabled=self._enabled(),
            connected=connected,
            state=state,
            message=message,
            error_code=error_code,
        )

    async def start_login(self) -> QrStartResult:
        """创建官方扫码绑定任务并返回二维码链接。"""

        async with self._session_lock:
            self._sessions.clear()
            self._session_generation += 1
            generation = self._session_generation
            aes_key = secrets.token_bytes(32)

        # 二维码接口可能等待十几秒；网络请求必须在会话锁外执行，
        # 否则关闭二维码、重新绑定和解绑都会被阻塞。
        response = await self._request_json(
            "POST",
            f"{PORTAL_BASE_URL}/lite/create_bind_task",
            body={"key": base64.b64encode(aes_key).decode("ascii")},
            headers=_headers(),
            timeout=QR_REQUEST_TIMEOUT_SECONDS,
        )
        if _business_code(response) not in (None, 0):
            raise RuntimeError(f"QQ 二维码创建失败：{_business_message(response)}")
        data = response.get("data")
        task_id = (
            str(data.get("task_id") or "").strip() if isinstance(data, dict) else ""
        )
        if not task_id:
            raise RuntimeError("QQ 二维码响应缺少绑定任务")

        session_id = uuid.uuid4().hex
        qr_url = f"{QR_CONNECT_URL}?task_id={quote(task_id, safe='')}&_wv=2"
        async with self._session_lock:
            if generation != self._session_generation:
                raise RuntimeError("QQ 二维码登录会话已关闭，请重新生成")
            self._sessions[session_id] = _QrSession(
                task_id=task_id,
                aes_key=aes_key,
                created_at=monotonic(),
            )
        return QrStartResult(session_id=session_id, qr_url=qr_url)

    async def check_login(self, session_id: str) -> QrCheckResult:
        """轮询扫码与网关状态；确认绑定后先保存凭据，再等待网关就绪。

        凭据已保存但网关未就绪时返回 connecting；网关 READY 后才返回
        connected=True。等待超时不会清除已保存的凭据，后台仍会重连。
        """

        async with self._session_lock:
            session = self._sessions.get(session_id)
            if session is None:
                return QrCheckResult(
                    session_id=session_id,
                    state="error",
                    message="二维码登录会话不存在，请重新生成",
                )
            if session.bound_at is not None:
                if self._gateway_ready.is_set():
                    self._sessions.pop(session_id, None)
                    return QrCheckResult(
                        session_id=session_id,
                        state="connected",
                        connected=True,
                        message="QQ 官方机器人扫码绑定成功",
                    )
                if monotonic() - session.bound_at >= GATEWAY_READY_TIMEOUT_SECONDS:
                    self._sessions.pop(session_id, None)
                    return QrCheckResult(
                        session_id=session_id,
                        state="error",
                        message="QQ 已绑定，但消息网关连接超时；通知发送可能仍可用，可稍后查看连接状态",
                    )
                return QrCheckResult(
                    session_id=session_id,
                    state="connecting",
                    message="QQ 已绑定，正在连接消息网关",
                )
            if session.expired:
                self._sessions.pop(session_id, None)
                return QrCheckResult(
                    session_id=session_id,
                    state="expired",
                    message="二维码已过期，请重新生成",
                )
            generation = self._session_generation
            task_id = session.task_id
            aes_key = session.aes_key

        # 状态查询同样可能等待网络响应，不能在会话锁内轮询。
        try:
            response = await self._request_json(
                "POST",
                f"{PORTAL_BASE_URL}/lite/poll_bind_result",
                body={"task_id": task_id},
                headers=_headers(),
                timeout=QR_REQUEST_TIMEOUT_SECONDS,
            )
        except RemoteHTTPError as exc:
            if 500 <= exc.status_code < 600:
                # 5xx 通常是临时服务异常，让前端继续轮询并展示原因。
                return QrCheckResult(
                    session_id=session_id,
                    state="waiting",
                    message=str(exc),
                )
            return QrCheckResult(
                session_id=session_id,
                state="error",
                message=str(exc),
            )
        except RuntimeError as exc:
            # 网络错误、超时等没有明确 HTTP 状态码，允许前端重试。
            return QrCheckResult(
                session_id=session_id,
                state="waiting",
                message=str(exc),
            )

        async with self._session_lock:
            if (
                generation != self._session_generation
                or self._sessions.get(session_id) is not session
            ):
                return QrCheckResult(
                    session_id=session_id,
                    state="error",
                    message="二维码登录会话已关闭，请重新生成",
                )

        if _business_code(response) not in (None, 0):
            return QrCheckResult(
                session_id=session_id,
                state="error",
                message=f"查询 QQ 登录状态失败：{_business_message(response)}",
            )
        data = response.get("data")
        data = data if isinstance(data, dict) else {}
        status = _as_int(data.get("status"))
        if status in (None, 0):
            return QrCheckResult(
                session_id=session_id,
                state="waiting",
                message="请使用 QQ 扫描二维码",
            )
        if status == 1:
            return QrCheckResult(
                session_id=session_id,
                state="scanned",
                message="已扫码，正在确认登录",
            )
        if status == 3:
            async with self._session_lock:
                if (
                    generation == self._session_generation
                    and self._sessions.get(session_id) is session
                ):
                    self._sessions.pop(session_id, None)
            return QrCheckResult(
                session_id=session_id,
                state="expired",
                message="二维码已过期，请重新生成",
            )
        if status != 2:
            # 平台后续可能新增中间状态；未知状态继续等待，仅过期等明确结果终止。
            return QrCheckResult(
                session_id=session_id,
                state="waiting",
                message=f"QQ 登录返回未知状态（{status}），将继续等待确认结果",
            )

        app_id = str(data.get("bot_appid") or "").strip()
        encrypted_secret = str(data.get("bot_encrypt_secret") or "").strip()
        user_openid = str(data.get("user_openid") or "").strip()
        if not app_id or not encrypted_secret or not user_openid:
            async with self._session_lock:
                if (
                    generation == self._session_generation
                    and self._sessions.get(session_id) is session
                ):
                    self._sessions.pop(session_id, None)
            return QrCheckResult(
                session_id=session_id,
                state="error",
                message="登录确认响应缺少 QQ 机器人凭据，请重新扫码",
            )
        try:
            client_secret = _decrypt_client_secret(encrypted_secret, aes_key)
            async with self._send_lock, self._credential_lock:
                async with self._session_lock:
                    if (
                        generation != self._session_generation
                        or self._sessions.get(session_id) is not session
                    ):
                        return QrCheckResult(
                            session_id=session_id,
                            state="error",
                            message="二维码登录会话已关闭，请重新生成",
                        )
                    # 会话锁覆盖保存与启动；解绑或重新扫码只能在本次绑定完成后失效会话。
                    if session.bound_at is None:
                        await self._save_credentials_locked(
                            app_id=app_id,
                            client_secret=client_secret,
                            user_openid=user_openid,
                        )
                        session.bound_at = monotonic()
                        await self._start_gateway(app_id, client_secret)
        except (ValueError, RuntimeError) as exc:
            async with self._session_lock:
                if (
                    generation == self._session_generation
                    and self._sessions.get(session_id) is session
                ):
                    self._sessions.pop(session_id, None)
            return QrCheckResult(
                session_id=session_id,
                state="error",
                message=f"QQ 登录凭据处理失败：{exc}",
            )

        async with self._session_lock:
            if generation != self._session_generation:
                return QrCheckResult(
                    session_id=session_id,
                    state="error",
                    message="二维码登录会话已关闭，请重新生成",
                )
        return QrCheckResult(
            session_id=session_id,
            state="connecting",
            message="QQ 已绑定，正在连接消息网关",
        )

    def credential_details(self) -> tuple[str, str, str, bool]:
        """返回高级配置所需信息，密钥仅返回是否已设置。"""

        app_id, client_secret, user_openid = self._credentials()
        return self._binding_id, app_id, user_openid, bool(client_secret)

    async def set_credentials(
        self,
        *,
        binding_id: str,
        app_id: str,
        client_secret: str | None,
        user_openid: str,
    ) -> None:
        """验证手动凭据后替换绑定，保留失败前的有效配置。"""

        if binding_id != self._binding_id:
            raise ValueError("binding_changed")
        old_app_id, old_secret, _ = self._credentials()
        if client_secret is None:
            if app_id != old_app_id or not old_secret:
                raise ValueError("secret_required")
            client_secret = old_secret
        if not client_secret.strip():
            raise ValueError("secret_required")
        # 网络验证不阻塞通知；提交前在锁内重新检查绑定版本。
        response = await self._request_json(
            "POST",
            TOKEN_URL,
            body={"appId": app_id, "clientSecret": client_secret},
            headers=_headers(),
            timeout=API_REQUEST_TIMEOUT_SECONDS,
        )
        if _business_code(response) not in (None, 0) or not response.get(
            "access_token"
        ):
            raise ValueError("invalid_credentials")

        async with self._send_lock, self._credential_lock:
            if binding_id != self._binding_id:
                raise ValueError("binding_changed")
            async with self._session_lock:
                self._sessions.clear()
                self._session_generation += 1

                async def commit() -> None:
                    await self._save_credentials_locked(
                        app_id=app_id,
                        client_secret=client_secret,
                        user_openid=user_openid,
                    )
                    await self._start_gateway(app_id, client_secret)

                task = asyncio.create_task(commit())
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    # 持续保留锁，直至配置、绑定版本和网关切换完成。
                    while not task.done():
                        try:
                            await asyncio.shield(task)
                        except asyncio.CancelledError:
                            continue
                    task.result()
                    raise

    async def unbind(self) -> None:
        """解除绑定并清理本地保存的 QQ 协议状态。"""

        # 先在锁内使所有正在进行的二维码请求失效，再在锁外清理配置。
        async with self._session_lock:
            self._sessions.clear()
            self._session_generation += 1
        async with self._send_lock, self._credential_lock:
            await self._stop_gateway()
            self._runtime_credentials = None
            self._invalidate_access_token()
            values = {
                "IfOpenClawQQ": False,
                "OpenClawQQAppId": "",
                "OpenClawQQTargetOpenId": "",
                "OpenClawQQTargetType": "c2c",
                "OpenClawQQGroupOpenIds": [],
                "OpenClawQQGroupCommandWhitelist": [],
                "OpenClawQQRejectedGroupOpenIds": [],
            }
            if self._can_persist_secrets():
                values["OpenClawQQClientSecret"] = ""
            async with self._config_lock:
                await self.dependencies.config.update(values)
            self._groups.clear()
            self._removed_groups.clear()
            self._binding_id = uuid.uuid4().hex

    async def _start_gateway(self, app_id: str, client_secret: str) -> None:
        """使用当前凭据启动唯一的 QQ 网关连接任务。"""

        async with self._gateway_lock:
            await self._stop_gateway_locked()
            self._gateway_seen_ready = False
            self._clear_gateway_error()
            self._gateway_task = asyncio.create_task(
                self._run_gateway(app_id, client_secret), name="openclaw-qq-gateway"
            )

    async def _stop_gateway(self) -> None:
        async with self._gateway_lock:
            await self._stop_gateway_locked()

    async def _stop_gateway_locked(self) -> None:
        """在网关锁内等待旧任务退出并清理连接状态。"""

        task = self._gateway_task
        self._gateway_task = None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._gateway_online = False
        self._gateway_ready.clear()
        self._clear_gateway_error()

    async def _run_gateway(self, app_id: str, client_secret: str) -> None:
        """维持官方网关会话；断线后重新鉴权并连接。"""

        import websockets

        retry = 0
        identify_fail_count = 0
        while True:
            ready = False
            rejected = False
            try:
                token = await self._ensure_access_token(app_id, client_secret)
                self._clear_gateway_error()
                gateway = await self._request_json(
                    "GET",
                    f"{API_BASE_URL}/gateway",
                    body=None,
                    headers=_headers(app_id=app_id, access_token=token),
                    timeout=API_REQUEST_TIMEOUT_SECONDS,
                )
                url = str(gateway.get("url") or "").strip()
                parsed = urlparse(url)
                if parsed.scheme != "wss" or not (
                    parsed.hostname == "qq.com"
                    or (parsed.hostname or "").endswith(".qq.com")
                ):
                    raise RuntimeError("QQ 网关返回了无效的连接地址")

                async with self.dependencies.websocket_connect(
                    url,
                    additional_headers={"User-Agent": USER_AGENT},
                    proxy=self.dependencies.read_proxy(),
                    open_timeout=API_REQUEST_TIMEOUT_SECONDS,
                    ping_interval=None,
                ) as connection:
                    sequence: int | None = None
                    heartbeat: asyncio.Task[None] | None = None
                    interval_ms = 30000
                    try:
                        while True:
                            raw = await asyncio.wait_for(
                                connection.recv(),
                                timeout=(
                                    max(60, interval_ms / 1000 * 2) if ready else 15
                                ),
                            )
                            payload = json.loads(raw)
                            if not isinstance(payload, dict):
                                continue
                            if isinstance(payload.get("s"), int):
                                sequence = payload["s"]
                            op = payload.get("op")
                            if op == 10:
                                data = payload.get("d") or {}
                                interval = _as_int(data.get("heartbeat_interval"))
                                if not interval or interval < 1000:
                                    raise RuntimeError("QQ 网关心跳间隔无效")
                                interval_ms = interval
                                # 机器人缺少事件权限时 Identify 会被拒；降级后
                                # 保留 HTTP 通知，但无法接收私聊控制指令。
                                intents = (
                                    GATEWAY_INTENTS
                                    if identify_fail_count
                                    < GATEWAY_IDENTIFY_FALLBACK_AFTER
                                    else 0
                                )
                                await connection.send(
                                    json.dumps(
                                        {
                                            "op": 2,
                                            "d": {
                                                "token": f"QQBot {token}",
                                                "intents": intents,
                                                "shard": [0, 1],
                                                "properties": {
                                                    "$os": "AUTO-MAS",
                                                    "$browser": "AUTO-MAS",
                                                    "$device": "AUTO-MAS",
                                                },
                                            },
                                        }
                                    )
                                )
                                heartbeat = asyncio.create_task(
                                    self._gateway_heartbeat(
                                        connection, interval, lambda: sequence
                                    )
                                )
                            elif op == 0 and payload.get("t") == "READY":
                                ready = True
                                self._gateway_online = True
                                self._gateway_seen_ready = True
                                self._gateway_ready.set()
                                logger.info("QQ 官方机器人消息网关已连接")
                            elif op == 0 and isinstance(payload.get("d"), dict):
                                if payload.get("t") == "C2C_MESSAGE_CREATE":
                                    await self._handle_command(payload["d"])
                                await self._handle_group_event(
                                    str(payload.get("t") or ""), payload["d"]
                                )
                                if payload.get("t") == "GROUP_AT_MESSAGE_CREATE":
                                    await self._handle_command(payload["d"], group=True)
                            elif op == 9:
                                identify_fail_count += 1
                                rejected = True
                                if (
                                    identify_fail_count
                                    == GATEWAY_IDENTIFY_FALLBACK_AFTER
                                ):
                                    logger.warning(
                                        "QQ 消息网关鉴权连续被拒，已降级为最小事件订阅，无法接收控制指令"
                                    )
                                self._invalidate_access_token()
                                break
                            elif op == 7:
                                break
                    finally:
                        if heartbeat is not None:
                            heartbeat.cancel()
                            with suppress(asyncio.CancelledError):
                                await heartbeat
                raise RuntimeError("QQ 消息网关连接已断开")
            except asyncio.CancelledError:
                raise
            except websockets.exceptions.ConnectionClosed as exc:
                if exc.code == 4004:
                    self._invalidate_access_token()
                logger.warning(f"QQ 消息网关断开，关闭码：{exc.code}")
            except NotificationDeliveryError as exc:
                self._record_gateway_failure(exc)
                logger.warning(f"QQ 消息网关连接失败：NotificationDeliveryError: {exc}")
            except Exception as exc:
                logger.warning(f"QQ 消息网关连接失败：{type(exc).__name__}")
            finally:
                self._gateway_online = False
                self._gateway_ready.clear()
                # 清空临时发现时间，持久化目标仍保留；平台退群拒绝会移除失效目标。
                self._groups.clear()
            retry = 0 if ready else min(retry + 1, len(GATEWAY_RECONNECT_DELAYS) - 1)
            if not rejected:
                # 本轮未收到 op 9 时清零，计数只反映连续的鉴权拒绝。
                identify_fail_count = 0
            await asyncio.sleep(GATEWAY_RECONNECT_DELAYS[retry])

    @staticmethod
    async def _gateway_heartbeat(
        connection: ClientConnection,
        interval_ms: int,
        sequence: Callable[[], int | None],
    ) -> None:
        """按 QQ Hello 指定的间隔发送应用层心跳。"""

        while True:
            await asyncio.sleep(interval_ms / 1000 * 0.8)
            await connection.send(json.dumps({"op": 1, "d": sequence()}))

    async def send_openclaw_qq(
        self,
        title: str,
        content: str,
        *,
        images: Sequence[NotificationImage] = (),
        target: QQTarget | None = None,
    ) -> None:
        """向固定的私聊或群聊发送正文和图片，保留分段及链接降级行为。"""

        async with self._send_lock:
            app_id, client_secret, user_openid = self._credentials()
            if not app_id or not client_secret or not user_openid:
                raise ValueError("请先在通知设置中扫码绑定 QQ 官方机器人")
            target = target or QQTarget(
                app_id=app_id, target_type="c2c", openid=user_openid
            )
            user_openid = self._validate_target(target)
            group_target = target if target.target_type == "group" else None

            chunks = split_text(content, max(1, TEXT_CHUNK_LIMIT - 16))
            for index, chunk in enumerate(chunks, start=1):
                if len(chunks) > 1:
                    chunk = f"[{index}/{len(chunks)}]\n{chunk}"
                body = {
                    "msg_type": 0,
                    "msg_seq": self._next_msg_seq(),
                    "content": chunk,
                }
                try:
                    await self._send_message_with_token(
                        app_id=app_id,
                        client_secret=client_secret,
                        user_openid=user_openid,
                        group_target=group_target,
                        body=body,
                    )
                except RuntimeError as exc:
                    # 平台审查会拒绝正文含链接的整段消息；去除链接补发一次。
                    if not _is_url_reject_error(str(exc)):
                        raise
                    logger.info("QQ 通知正文包含链接被平台拒绝，去除链接后重发")
                    body["msg_seq"] = self._next_msg_seq()
                    body["content"] = _URL_PATTERN.sub(_URL_PLACEHOLDER, chunk)
                    await self._send_message_with_token(
                        app_id=app_id,
                        client_secret=client_secret,
                        user_openid=user_openid,
                        group_target=group_target,
                        body=body,
                    )
            for image in images:
                try:
                    await self._send_image_with_token(
                        app_id=app_id,
                        client_secret=client_secret,
                        user_openid=user_openid,
                        group_target=group_target,
                        image=image,
                    )
                except Exception as exc:
                    # 正文已经送达，单张图片失败不应让通知进入渠道级重试。
                    logger.warning(f"QQ 官方机器人图片发送失败: {image.id} - {exc}")
            logger.success(f"QQ官方机器人通知推送成功: {title}")

    def _next_msg_seq(self) -> int:
        """为每条 QQ 消息分配递增序号，避免不同通知重复使用同一序号。"""

        self._msg_seq = (self._msg_seq % MESSAGE_SEQUENCE_MAX) + 1
        return self._msg_seq

    def _validate_target(self, target: QQTarget) -> str:
        app_id, _, user_openid = self._credentials()
        recipients = (
            self._config_value("OpenClawQQGroupOpenIds")
            if target.target_type == "group"
            else [user_openid]
        )
        if (
            target.app_id != app_id
            or self._config_value("OpenClawQQTargetType")
            not in {target.target_type, "all"}
            or not target.openid
            or target.openid not in recipients
            or (
                target.target_type == "group"
                and (
                    target.openid in self._removed_groups
                    or target.openid
                    in self._config_value("OpenClawQQRejectedGroupOpenIds")
                )
            )
        ):
            raise ValueError("QQ 通知目标不可用，请确认机器人已入群并允许主动发言")
        return target.openid

    async def _send_message_with_token(
        self,
        *,
        app_id: str,
        client_secret: str,
        user_openid: str,
        body: dict[str, Any],
        group_target: QQTarget | None = None,
    ) -> None:
        """发送单段消息，并在访问令牌过期时无感重试一次。"""

        resource = "groups" if group_target is not None else "users"
        endpoint = (
            f"{API_BASE_URL}/v2/{resource}/{quote(user_openid, safe='')}/messages"
        )
        if group_target is not None:
            await asyncio.sleep(max(0, self._group_next_send_at - monotonic()))
            self._validate_target(group_target)
            self._group_next_send_at = monotonic() + GROUP_MESSAGE_INTERVAL_SECONDS
        try:
            await self._request_with_token(
                app_id=app_id,
                client_secret=client_secret,
                endpoint=endpoint,
                body=body,
                operation="QQ 通知发送",
            )
        except RuntimeError as exc:
            logger.warning(f"QQ 官方机器人消息发送失败：{exc}")
            if group_target is not None and any(
                code in str(exc) for code in ("40034101", "40054003")
            ):
                try:
                    await self._handle_group_event(
                        "GROUP_DEL_ROBOT", {"group_openid": group_target.openid}
                    )
                except Exception:
                    logger.opt(exception=True).warning("移除已退群的 QQ 通知目标失败")
            if group_target is not None and "40034100" in str(exc):
                self._group_next_send_at = (
                    monotonic() + GROUP_RATE_LIMIT_COOLDOWN_SECONDS
                )
            raise

    async def _send_image_with_token(
        self,
        *,
        app_id: str,
        client_secret: str,
        user_openid: str,
        image: NotificationImage,
        group_target: QQTarget | None = None,
    ) -> None:
        """上传一张 QQ C2C 图片并发送对应的富媒体消息。"""

        upload_body: dict[str, Any] = {"file_type": 1, "srv_send_msg": False}
        if image.data is not None:
            if not image.data:
                raise ValueError("图片数据为空")
            if len(image.data) > MAX_IMAGE_UPLOAD_BYTES:
                raise ValueError("图片超过 QQ 官方机器人的 30 MB 上限")
            upload_body["file_data"] = base64.b64encode(image.data).decode("ascii")
        elif image.url:
            upload_body["url"] = image.url
        else:
            raise ValueError("图片没有可上传的数据或 URL")

        resource = "groups" if group_target is not None else "users"
        if group_target is not None:
            self._validate_target(group_target)
        upload_endpoint = (
            f"{API_BASE_URL}/v2/{resource}/{quote(user_openid, safe='')}/files"
        )
        upload = await self._request_with_token(
            app_id=app_id,
            client_secret=client_secret,
            endpoint=upload_endpoint,
            body=upload_body,
            operation="QQ 图片上传",
            timeout=MEDIA_UPLOAD_TIMEOUT_SECONDS,
        )
        file_info = upload.get("file_info")
        if not isinstance(file_info, str) or not file_info:
            raise RuntimeError("QQ 图片上传响应缺少 file_info")

        await self._send_message_with_token(
            app_id=app_id,
            client_secret=client_secret,
            user_openid=user_openid,
            group_target=group_target,
            body={
                "msg_type": 7,
                "msg_seq": self._next_msg_seq(),
                # QQ 富媒体单聊当前要求 content 非空，空格是官方文档给出的兼容值。
                "content": " ",
                "media": {"file_info": file_info},
            },
        )
        logger.success(f"QQ 官方机器人图片发送成功: {image.id}")

    async def _request_with_token(
        self,
        *,
        app_id: str,
        client_secret: str,
        endpoint: str,
        body: dict[str, Any],
        operation: str,
        timeout: float = API_REQUEST_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        """发起带访问令牌的接口请求，并在令牌失效时重试一次。"""

        for attempt in range(2):
            access_token = await self._ensure_access_token(app_id, client_secret)
            try:
                response = await self._request_json(
                    "POST",
                    endpoint,
                    body=body,
                    headers=_headers(app_id=app_id, access_token=access_token),
                    timeout=timeout,
                )
            except RuntimeError as exc:
                if attempt == 0 and _is_token_error(exc):
                    self._invalidate_access_token()
                    continue
                raise
            code = _business_code(response)
            if code not in (None, 0):
                if attempt == 0 and code in (401, 401001, 11200, 11201):
                    self._invalidate_access_token()
                    continue
                raise NotificationDeliveryError(
                    f"{operation}失败（错误码 {code}）：{_business_message(response)}",
                    kind="configuration"
                    if code in (401, 401001, 11200, 11201)
                    else "rate_limited"
                    if code in (429, 40034100)
                    else "transport"
                    if code in (500, 502, 503, 504)
                    else "rejected",
                    # 只将已知需重新绑定或调整正文的拒绝判为永久；未知业务码沿用重试。
                    retryable=code
                    not in (
                        401,
                        401001,
                        11200,
                        11201,
                        304003,
                        40034028,
                        40054010,
                        40054004,
                    ),
                )
            return response
        raise NotificationDeliveryError(
            f"{operation}失败：访问令牌重试后仍无效",
            kind="configuration",
            retryable=False,
        )

    async def _ensure_access_token(self, app_id: str, client_secret: str) -> str:
        """按需换取并缓存官方 access_token。"""

        now = monotonic()
        if self._access_token and self._access_token_expires_at > now + 60:
            return self._access_token

        try:
            response = await self._request_json(
                "POST",
                TOKEN_URL,
                body={"appId": app_id, "clientSecret": client_secret},
                headers=_headers(),
                timeout=API_REQUEST_TIMEOUT_SECONDS,
            )
        except RemoteHTTPError as exc:
            detail = str(exc)
            if _is_credential_rejected(None, detail):
                raise _QQTokenError(
                    f"QQ access_token 获取失败：{detail}",
                    code=None,
                    reason=detail,
                    kind="configuration",
                    retryable=False,
                ) from exc
            raise
        code = _business_code(response)
        if code not in (None, 0):
            reason = _business_message(response)
            rejected = _is_credential_rejected(code, reason)
            detail = (
                f"QQ access_token 获取失败（错误码 {code}）：{reason}"
                if code is not None
                else f"QQ access_token 获取失败：{reason}"
            )
            raise _QQTokenError(
                detail,
                code=code,
                reason=reason,
                kind="configuration" if rejected else "rejected",
                retryable=not rejected,
            )
        access_token = str(response.get("access_token") or "").strip()
        if not access_token:
            raise NotificationDeliveryError(
                "QQ access_token 响应缺少访问令牌", kind="transport", retryable=True
            )
        expires_in = _as_int(response.get("expires_in")) or 7200
        self._access_token = access_token
        self._access_token_expires_at = monotonic() + max(60, expires_in)
        return access_token

    def _invalidate_access_token(self) -> None:
        self._access_token = ""
        self._access_token_expires_at = 0.0

    async def _save_credentials_locked(
        self, *, app_id: str, client_secret: str, user_openid: str
    ) -> None:
        """在发送与凭据锁已取得时保存机器人凭据。"""

        normalized = _RuntimeCredentials(
            app_id=app_id.strip(),
            client_secret=client_secret.strip(),
            user_openid=user_openid.strip(),
        )
        changed_bot = normalized.app_id != self._credentials()[0]
        values = {
            "OpenClawQQAppId": normalized.app_id,
            "OpenClawQQTargetOpenId": normalized.user_openid,
        }
        if changed_bot:
            values.update(
                OpenClawQQTargetType="c2c",
                OpenClawQQGroupOpenIds=[],
                OpenClawQQGroupCommandWhitelist=[],
                OpenClawQQRejectedGroupOpenIds=[],
            )
        async with self._config_lock:
            if self._can_persist_secrets():
                try:
                    await self.dependencies.config.update(
                        {
                            **values,
                            "OpenClawQQClientSecret": normalized.client_secret,
                        }
                    )
                except Exception as exc:
                    if not platform_secret.is_secret_storage_error(exc):
                        raise
                    self._secret_storage_available = False
            if not self._can_persist_secrets():
                await self.dependencies.config.update(values)
                logger.warning(
                    "当前平台不支持 Windows DPAPI，QQ 凭据仅保存在本次运行内；"
                    "应用重启后需要重新绑定"
                )
            self._runtime_credentials = (
                None if self._can_persist_secrets() else normalized
            )
            await self._stop_gateway()
            self._invalidate_access_token()
            self._binding_id = uuid.uuid4().hex
            if changed_bot:
                self._groups.clear()
                self._removed_groups.clear()
                self._group_next_send_at = 0.0

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        body: dict[str, Any] | None,
        headers: dict[str, str],
        timeout: float,
    ) -> dict[str, Any]:
        """发起 QQ 请求并统一解析 HTTP/JSON 错误。"""
        import httpx

        try:
            async with self.dependencies.http_factory(
                **_client_kwargs(timeout, self.dependencies.read_proxy())
            ) as client:
                response = await client.request(
                    method,
                    url,
                    json=body,
                    headers=headers,
                )
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            details: list[str] = []
            code = None
            try:
                error_payload = exc.response.json()
            except ValueError:
                error_payload = None
            if isinstance(error_payload, dict):
                code = _business_code(error_payload)
                if code not in (None, 0):
                    details.append(f"QQ 错误码 {code}")
                reason = _business_message(error_payload)
                if reason != "未知错误":
                    details.append(" ".join(reason.split())[:160])
                if code == 40054004:
                    details.append("请先在扫码所用 QQ 中添加该机器人为好友，再重试通知")
            suffix = f"，{'，'.join(details)}" if details else ""
            message = f"QQ 官方机器人 HTTP 请求失败（状态码 {exc.response.status_code}{suffix}）"
            if code == 40034100:
                # 群限流沿用已有冷却，不能被 HTTP 4xx 的默认永久拒绝覆盖。
                raise NotificationDeliveryError(
                    message, kind="rate_limited", retryable=True
                ) from exc
            raise RemoteHTTPError(
                exc.response.status_code,
                message,
            ) from exc
        except httpx.HTTPError as exc:
            raise NotificationDeliveryError(
                "QQ 官方机器人网络请求失败", kind="transport", retryable=True
            ) from exc
        except ValueError as exc:
            raise NotificationDeliveryError(
                "QQ 官方机器人响应不是合法 JSON", kind="transport", retryable=True
            ) from exc
        if not isinstance(payload, dict):
            raise NotificationDeliveryError(
                "QQ 官方机器人响应格式无效", kind="transport", retryable=True
            )
        return payload


def _is_url_reject_error(error: str) -> bool:
    """判断发送失败是否因平台审查拒绝了正文里的链接。"""

    return (
        any(code in error for code in ("304003", "40034028", "40054010"))
        or "不允许包含url" in error
    )


def _is_token_error(error: RuntimeError) -> bool:
    """判断 HTTP 错误是否可能表示访问令牌失效。"""

    if isinstance(error, NotificationDeliveryError) and error.kind == "rate_limited":
        return False
    return "状态码 401" in str(error) or "状态码 403" in str(error)
