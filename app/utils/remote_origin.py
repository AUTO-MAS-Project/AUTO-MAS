"""标记经远程网页网关转发的请求，并限制这类请求触发的服务端出站目标。

网关在进程内直接调用后端 ASGI 应用，后端看到的连接默认来自本机。网关因此把
``scope["client"]`` 改写为 :data:`REMOTE_CLIENT_HOST`，让只认本机地址的守卫一律
拒绝远程请求；同时在本请求的上下文里置位，供出站请求判断来源。

请求里启动的后台任务会复制上下文。标记因此是可变对象，请求处理结束时失效，
之后由这些任务发出的通知（例如推送到本机 OneBot 的完成提醒）不受出站限制。
"""

import asyncio
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from ipaddress import ip_address
from urllib.parse import urlsplit

# 不是合法 IP，任何按本机地址放行的守卫都会拒绝它
REMOTE_CLIENT_HOST = "remote-web"


class _RemoteMarker:
    __slots__ = ("active",)

    def __init__(self) -> None:
        self.active = True


_remote_request: ContextVar[_RemoteMarker | None] = ContextVar(
    "auto_mas_remote_request", default=None
)


@contextmanager
def remote_request() -> Iterator[None]:
    """在网关转发的请求处理期间标记远程来源。"""
    marker = _RemoteMarker()
    token = _remote_request.set(marker)
    try:
        yield
    finally:
        marker.active = False
        _remote_request.reset(token)


def is_remote_request() -> bool:
    """当前调用是否处于远程网页请求的处理期间。"""
    marker = _remote_request.get()
    return marker is not None and marker.active


REMOTE_RESTART_UNAVAILABLE = "后端未由 AUTO-MAS 运行时托管，网页端无法使用“重启软件”"
REMOTE_RESTART_QUEUE_UNAVAILABLE = (
    "该队列的完成后操作是“重启软件”，而后端未由 AUTO-MAS 运行时托管，"
    "网页端启动后会让后端退出。请先修改队列的完成后操作"
)


REMOTE_PLUGIN_CHANGE_UNAVAILABLE = (
    "网页端只能查看插件，安装、升级和卸载需要在主机桌面上进行"
)


def remote_plugin_change_denied(entry: object, group: str, field: str) -> bool:
    """远程请求不能安装、升级或卸载插件：网页端拿不到重启交接的结果。

    市场条目的 ``info.install`` 同时负责安装与升级，已装插件的 ``info.uninstall``
    负责卸载。启用、停用、重载不装包、不需要重启后端，网页端照常可用。
    """
    if not is_remote_request():
        return False
    from app.models.config.plugin import PluginMeta, PluginRecord

    if isinstance(entry, PluginMeta):
        return (group, field) == ("info", "install")
    if isinstance(entry, PluginRecord):
        return (group, field) == ("info", "uninstall")
    return False


def remote_restart_unavailable() -> bool:
    """远程请求且后端未被托管：此时“重启软件”只会让后端退出，网页从此连不上。"""
    if not is_remote_request():
        return False
    from app.utils.common.supervision import is_supervised

    return not is_supervised()


class RemoteTargetError(ValueError):
    """远程来源的请求不能让后端访问本机或链路本地地址。"""


def _blocked(address: str) -> bool:
    ip = ip_address(address.split("%", 1)[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    # 回环覆盖桌面 API 等仅本机服务；链路本地覆盖云主机元数据地址
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified


async def ensure_remote_target_allowed(url: str) -> None:
    """远程来源时拒绝指向本机、未指定或链路本地地址的出站 URL。

    主机名会先解析，任一解析结果命中都拒绝，避免借域名指回本机。局域网地址
    仍然允许（通知 Webhook 等常指向局域网服务），由访问密钥的持有者自行负责。
    """
    if not is_remote_request():
        return
    try:
        host = urlsplit(url).hostname
    except ValueError as error:
        raise RemoteTargetError("无效的地址") from error
    if not host:
        raise RemoteTargetError("无效的地址")
    try:
        addresses = [host] if _is_ip(host) else await _resolve(host)
    except OSError as error:
        raise RemoteTargetError(f"无法解析地址: {host}") from error
    if any(_blocked(address) for address in addresses):
        raise RemoteTargetError("远程网页不能让后端访问本机地址")


def _is_ip(host: str) -> bool:
    try:
        ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return True


async def _resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, None, type=socket.SOCK_STREAM
    )
    return [str(info[4][0]) for info in infos]
