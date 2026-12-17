"""插件通过宿主连接发送全局通知和所属面板业务事件。"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Self

from pydantic import JsonValue

from app.models.notification import NotificationImage
from app.models.schema import (
    MAX_PLUGIN_WS_IMAGE_BYTES,
    WSPluginEventData,
    WSPluginMessageData,
    WSPluginMessageImageData,
)
from app.models.schema import (
    PluginWsMessageKind as PluginWsMessageKind,
)

if TYPE_CHECKING:
    from app.config import ConfigEntry


class PluginWsImage(WSPluginMessageImageData):
    """可随插件消息发送的栅格图片，最多 2 MiB。"""

    @classmethod
    def from_bytes(cls, data: bytes, *, mime_type: str, alt: str | None = None) -> Self:
        """从内存图片创建附件，校验声明的 MIME 类型与图片签名。"""
        if len(data) > MAX_PLUGIN_WS_IMAGE_BYTES:
            raise ValueError("插件消息图片不能超过 2 MiB")
        mime_type = mime_type.strip().lower()
        if mime_type == "image/jpg":
            mime_type = "image/jpeg"
        detected = cls.detect_mime_type(data)
        if mime_type != detected:
            raise ValueError("插件消息图片的文件签名与 MIME 类型不匹配")
        payload = base64.b64encode(data).decode("ascii")
        return cls(
            mimeType=detected, dataUrl=f"data:{detected};base64,{payload}", alt=alt
        )

    @classmethod
    def from_path(cls, path: Path, *, alt: str | None = None) -> Self:
        """读取本地图片，格式以文件签名为准。"""
        with path.open("rb") as file:
            data = file.read(MAX_PLUGIN_WS_IMAGE_BYTES + 1)
        if len(data) > MAX_PLUGIN_WS_IMAGE_BYTES:
            raise ValueError("插件消息图片不能超过 2 MiB")
        return cls.from_bytes(data, mime_type=cls.detect_mime_type(data), alt=alt)

    @classmethod
    def from_data_url(cls, data_url: str, *, alt: str | None = None) -> Self:
        """从内嵌栅格图片地址创建附件。"""
        mime_type = data_url.removeprefix("data:").split(";", 1)[0]
        # 由模型验证 MIME 白名单、完整 URL 格式与图片数据。
        return cls.model_validate(
            {"mimeType": mime_type, "dataUrl": data_url, "alt": alt}
        )

    @classmethod
    def from_notification_image(
        cls, img: NotificationImage, *, alt: str | None = None
    ) -> Self:
        """复用通知附件中的内存数据或内嵌图片地址。"""
        alt = img.alt if alt is None else alt
        if img.data is not None:
            return cls.from_bytes(img.data, mime_type=img.mime_type, alt=alt)
        if img.url is None:
            raise ValueError("插件消息图片必须提供数据或内嵌图片地址")
        return cls.from_data_url(img.url, alt=alt)


type PluginWsImageInput = PluginWsImage | NotificationImage | Path | str


async def send_plugin_ws_message(
    *,
    plugin_id: str,
    project_name: str,
    kind: PluginWsMessageKind,
    content: str,
    date: datetime | None = None,
    image: PluginWsImageInput | None = None,
) -> bool:
    """向已连接的 MAS 界面发送插件消息，未连接时返回 False。"""
    from app.core.ws import Publisher
    from app.core.ws.protocol import ID_PLUGIN, PLUGIN_MESSAGE

    timestamp = datetime.now(timezone.utc) if date is None else date
    if isinstance(image, Path):
        image = await asyncio.to_thread(PluginWsImage.from_path, image)
    elif isinstance(image, NotificationImage):
        image = PluginWsImage.from_notification_image(image)
    elif isinstance(image, str):
        image = PluginWsImage.from_data_url(image)
    message = WSPluginMessageData(
        pluginId=plugin_id,
        projectName=project_name,
        kind=kind,
        date=timestamp.astimezone(timezone.utc).isoformat(timespec="seconds"),
        content=content,
        image=image,
    )
    return await Publisher.send(id=ID_PLUGIN, type=PLUGIN_MESSAGE, data=message)


class PluginWsRelay:
    """宿主为插件绑定的消息中继，默认使用其注册标识和项目展示名。"""

    def __init__(self, plugin_id: str, default_project_name: str) -> None:
        self._plugin_id = plugin_id
        self._default_project_name = default_project_name.strip() or plugin_id

    async def emit(
        self,
        event: str,
        payload: Mapping[str, JsonValue],
        *,
        target: ConfigEntry | None = None,
    ) -> bool:
        """向本次启用的插件面板推送展示数据。指定目标后仅投递到该配置。

        仅发送可向已授权界面公开的数据。返回值是主连接发送结果，不代表面板已消费。
        """
        from app.core import Plugin
        from app.core.ws import Publisher
        from app.core.ws.protocol import ID_PLUGIN, PLUGIN_EVENT

        activation = Plugin.panel_event_activation(self._plugin_id, self, target)
        if activation is None:
            return False
        if not isinstance(payload, Mapping):
            raise TypeError("事件数据必须是 JSON 对象")
        message = WSPluginEventData(
            pluginName=self._plugin_id,
            activationId=activation,
            configUid=str(target.uid) if target is not None else None,
            event=event,
            payload=dict(payload),
        )
        return await Publisher.send(ID_PLUGIN, PLUGIN_EVENT, message)

    async def send(
        self,
        *,
        kind: PluginWsMessageKind,
        content: str,
        project_name: str | None = None,
        date: datetime | None = None,
        image: PluginWsImageInput | None = None,
    ) -> bool:
        """校验并中继消息；省略日期时取当前时间，无时区日期按本地时间解释。"""
        return await send_plugin_ws_message(
            plugin_id=self._plugin_id,
            project_name=self._default_project_name
            if project_name is None
            else project_name,
            kind=kind,
            content=content,
            date=date,
            image=image,
        )

    async def send_completed(
        self,
        content: str,
        *,
        project_name: str | None = None,
        date: datetime | None = None,
        image: PluginWsImageInput | None = None,
    ) -> bool:
        """向界面报告任务完成。"""
        return await self.send(
            kind="completed",
            content=content,
            project_name=project_name,
            date=date,
            image=image,
        )

    async def send_failed(
        self,
        content: str,
        *,
        project_name: str | None = None,
        date: datetime | None = None,
        image: PluginWsImageInput | None = None,
    ) -> bool:
        """向界面报告任务失败。"""
        return await self.send(
            kind="failed",
            content=content,
            project_name=project_name,
            date=date,
            image=image,
        )

    async def send_error(
        self,
        content: str,
        *,
        project_name: str | None = None,
        date: datetime | None = None,
        image: PluginWsImageInput | None = None,
    ) -> bool:
        """向界面报告简短的错误信息。"""
        return await self.send(
            kind="error",
            content=content,
            project_name=project_name,
            date=date,
            image=image,
        )
