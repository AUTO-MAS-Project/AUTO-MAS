"""插件通过宿主主连接发送用户可见消息的 SDK 入口。"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
from pathlib import Path
from typing import Self

from app.models.notification import NotificationImage
from app.models.schema import (
    MAX_PLUGIN_WS_IMAGE_BYTES,
    WSMaaFWEnvPrepareProgressData,
    WSMaaFWProjectUpdateProgressData,
    WSPluginMessageData,
    WSPluginMessageImageData,
)
from app.models.schema import (
    PluginWsMessageKind as PluginWsMessageKind,
)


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

    async def send_maafw_progress(
        self,
        script_id: str,
        data: WSMaaFWEnvPrepareProgressData | WSMaaFWProjectUpdateProgressData,
    ) -> bool:
        """经宿主中继已有的环境准备和项目更新事件，事件类型只由数据模型决定。"""
        from app.core.ws import Publisher, protocol

        if self._plugin_id != "maafw_project_update":
            raise PermissionError("只有 MaaFW 项目更新插件能发布项目进度")
        if not script_id.strip():
            raise ValueError("MaaFW 进度缺少托管 ID")
        if isinstance(data, WSMaaFWEnvPrepareProgressData):
            event = protocol.MAAFW_ENV_PREPARE_PROGRESS
        elif isinstance(data, WSMaaFWProjectUpdateProgressData):
            event = protocol.MAAFW_PROJECT_UPDATE_PROGRESS
        else:
            raise TypeError("不支持的 MaaFW 进度数据")
        return await Publisher.send(id=script_id, type=event, data=data)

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
