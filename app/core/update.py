#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""装配更新器与下载入口，连接宿主配置和下载历史，后续转交给前端，后端仅抽象出下载逻辑"""

from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

import httpx

from app.config import config_manager
from app.core import Config
from app.models.config.setting import FluxdownRecord
from app.services import update as _service_update
from app.services.common.update import fluxdown as _service_update_fluxdown
from app.services.common.update import transport as _service_update_transport
from app.utils import fluxdown_cli as _utils_fluxdown_cli

DownloadObserver = Callable[[Path, int, int, float], None]
# 只由预下载作用域设置；各下载任务继承自己的观察者，不影响其他队列或手动更新。
download_observer: ContextVar[DownloadObserver | None] = ContextVar(
    "download_observer", default=None
)


download_method: ContextVar[str] = ContextVar("download_method", default="httpx")


async def _write_history(record: _utils_fluxdown_cli.FluxdownDownloadRecord) -> None:
    """串行追加历史并保留最近 50 条，复制列表后整体提交。"""
    # 读、改、提交共用配置事务，避免并发下载覆盖历史，也不持线程锁等待异步提交。
    async with config_manager.transaction():
        # 旧版本记录也去除 userinfo，避免下次保存继续保留历史代理凭据。
        history = [
            FluxdownRecord(
                **_utils_fluxdown_cli.FluxdownDownloadRecord(
                    **item.model_dump()
                ).to_dict()
            )
            for item in (Config.setting.Update.LastUpdateHistory or [])
        ]
        history.append(FluxdownRecord(**record.to_dict()))
        await Config.setting.update(
            type(Config.setting).model_validate(
                {"Update": {"LastUpdateHistory": history[-50:]}}
            ),
            check_visibility=False,
        )


async def download_file(
    url: str,
    destination: Path,
    *,
    timeout: float,
    proxy: httpx.Proxy | None = None,
    progress: _service_update_transport.DownloadProgress | None = None,
    downloader: str | None = None,
    source: str | None = None,
    http_download: _service_update_transport.BuiltinDownload | None = None,
    discard_on_cancel: bool = False,
) -> int:
    """每次尝试读取默认选项，保留任务冻结的来源与显式下载器覆盖。"""
    observer = download_observer.get()
    actual_method = "FluxDown"
    if observer is not None:
        original_progress = progress

        async def report(downloaded: int, total: int, speed: float) -> None:
            if original_progress is not None:
                await original_progress(downloaded, total, speed)
            token = download_method.set(actual_method)
            try:
                observer(destination, downloaded, total, speed)
            finally:
                download_method.reset(token)

        progress = report
        original_http_download = (
            http_download or _service_update_transport.download_file
        )

        async def observed_http_download(
            url, destination, *, timeout, proxy=None, progress=None
        ):
            nonlocal actual_method
            actual_method = "httpx"
            token = download_method.set(actual_method)
            try:
                observer(destination, 0, 0, 0.0)
            finally:
                download_method.reset(token)
            return await original_http_download(
                url, destination, timeout=timeout, proxy=proxy, progress=progress
            )

        http_download = observed_http_download
    update = Config.setting.Update
    return await _service_update_fluxdown.download_file(
        url,
        destination,
        timeout=timeout,
        proxy=proxy,
        progress=progress,
        downloader=downloader,
        source=source,
        http_download=http_download,
        discard_on_cancel=discard_on_cancel,
        options=_service_update_fluxdown.FluxdownOptions(
            downloader=update.Downloader,
            source=str(update.Source or ""),
            cli_path=str(update.FluxdownPath or ""),
            segments=int(update.FluxdownSegments),
            server_mode=bool(update.FluxdownServerMode),
            cli_search_dirs=(
                Config.install_path / "res" / "fluxdown-cli",
                Config.resource_path / "fluxdown-cli",
            ),
        ),
        write_history=_write_history,
    )


async def retire_abandoned_download(url: str, destination: Path) -> None:
    """回收一次性下载目录前，确认并注销遗留的 FluxDown 任务。"""
    await _service_update_fluxdown.retire_abandoned_download(
        url,
        destination,
        cli_path=str(
            getattr(getattr(Config.setting, "Update", None), "FluxdownPath", "") or ""
        ),
        search_dirs=(
            Config.install_path / "res" / "fluxdown-cli",
            Config.resource_path / "fluxdown-cli",
        ),
    )


Updater = _service_update.UpdateHandler(download=download_file)


__all__ = ["Updater"]
