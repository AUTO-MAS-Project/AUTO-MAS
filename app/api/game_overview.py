"""仅供当前 Electron 宿主读取的运行总览。"""

from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.desktop_session import authorize
from app.core.desktop_session.lifecycle import DesktopSessionConflict
from app.core.game_overview import (
    list_running_devices,
    open_desktop_preview,
    open_device_preview,
)
from app.plugin.errors import PluginBusyError

router = APIRouter(
    prefix="/internal/game-overview",
    include_in_schema=False,
    dependencies=[Depends(authorize)],
)


class DeviceSelection(BaseModel):
    gameId: UUID
    deviceId: UUID


class SessionSelection(BaseModel):
    sessionId: int = Field(gt=0, le=0xFFFFFFFE)


def _stream(frames: AsyncIterator[bytes]) -> StreamingResponse:
    return StreamingResponse(
        frames,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/targets")
async def targets() -> list[dict]:
    return await list_running_devices()


@router.post("/device")
async def device_preview(body: DeviceSelection) -> StreamingResponse:
    try:
        frames = open_device_preview(body.gameId, body.deviceId)
    except KeyError as exc:
        raise HTTPException(404) from exc
    except (NotImplementedError, PluginBusyError) as exc:
        raise HTTPException(409) from exc
    return _stream(frames)


@router.post("/desktop")
async def desktop_preview(body: SessionSelection) -> StreamingResponse:
    try:
        frames = open_desktop_preview(body.sessionId)
    except DesktopSessionConflict as exc:
        raise HTTPException(409) from exc
    return _stream(frames)
