"""HSR 外部脚本（M7A / SRA）的更新能力。

对外只暴露两个入口：:func:`check_engine_update` 只查不装，
:func:`update_engine_if_needed` 查完就装。可预期失败收敛为结果；无法确认
安装安全的异常向上传播。目录无法恢复时见 ``UpdateOutcome.blocking``。

调用时机见 ``manager.py``：持有安装目录锁后，在备份配置、启动账号任务前
先恢复上次中断的安装，再检查和安装更新。手动更新复用相同入口。
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TypeVar

import httpx

from app.core.script_update import script_downloader
from app.utils import format_exception_reason, get_logger
from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

from ...task_mapping import engine_label
from .apply import (
    ApplyResult,
    HSRUpdateApplyError,
    apply_package,
    has_pending_journal,
    rollback,
)
from .discover import (
    DiscoveryResult,
    HSRUpdateError,
    UpdateCandidate,
    authorize_mirror_download,
    discover,
)
from .download import AbortFn, HSRUpdateAborted
from .engines import (
    EngineSpec,
    find_seven_zip,
    get_spec,
    read_installed_version,
)
from .guards import (
    check_disk_space,
    check_no_process_running,
    check_writable,
    expanded_size_of_zip,
)

logger = get_logger("HSR 更新")

LogFn = Callable[[str], None]
T = TypeVar("T")


async def _run_install_worker(
    operation: Callable[[], T], *, cancel_event: threading.Event | None = None
) -> T:
    """安装和回滚一旦开始，取消也要等写入结束，才能释放目录锁。"""
    worker = asyncio.create_task(asyncio.to_thread(operation))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        if cancel_event is not None:
            cancel_event.set()
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except (asyncio.CancelledError, Exception):
                if worker.done():
                    break
        if not worker.cancelled():
            worker.exception()
        raise


@dataclass(frozen=True)
class UpdateOutcome:
    """一次更新尝试的结果。"""

    engine: str
    checked: bool
    updated: bool
    current_version: str | None = None
    latest_version: str | None = None
    update_available: bool = False
    message: str = ""
    #: 目录可能处于中间状态——调用方应让本轮脚本进入异常态，别继续跑。
    blocking: bool = False


def _noop(_: str) -> None:
    return None


async def check_engine_update(
    engine: str,
    install_root: Path,
    *,
    source: str,
    channel: str = "stable",
    cdk: str = "",
    proxy: httpx.Proxy | None = None,
    for_download: bool = False,
) -> DiscoveryResult:
    """默认只查版本；即将下载时才允许获取 Mirror 酱授权地址。"""

    spec = get_spec(engine)
    current = await asyncio.to_thread(read_installed_version, spec, install_root)
    return await discover(
        spec,
        current_version=current,
        source=_coerce_source(spec, source),
        channel=channel,
        cdk=cdk,
        proxy=proxy,
        seven_zip_available=find_seven_zip(install_root) is not None,
        for_download=for_download,
    )


def _cache_package_path(
    download_dir: Path,
    spec: EngineSpec,
    candidate: UpdateCandidate,
    proxy: httpx.Proxy | None,
) -> Path:
    """按来源 URL 与下载方式隔离半包，防止跨源/跨下载器复用或双写。"""
    version = re.sub(r"[^A-Za-z0-9._-]", "_", candidate.latest_version)[:48]
    if not version:
        version = "unknown"
    downloader = script_downloader(candidate.source)
    if proxy is not None and proxy.auth is not None:
        downloader = "builtin"
    identity = "\0".join(
        (candidate.source, candidate.download_url, downloader, candidate.asset_kind)
    )
    if candidate.incremental:
        identity += f"\0incremental\0{candidate.current_version}"
    stamp = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    name = f"{spec.mirrorchyan_rid}-{version}-{downloader}-{stamp}{_suffix(candidate)}"
    return download_dir / name


async def update_engine_if_needed(
    engine: str,
    install_root: Path,
    *,
    source: str,
    channel: str = "stable",
    cdk: str = "",
    proxy: httpx.Proxy | None = None,
    download_dir: Path,
    send_log: LogFn | None = None,
    should_abort: AbortFn | None = None,
    prepared: PreparedUpdate | None = None,
) -> UpdateOutcome:
    """查、下、装。任何可预期失败都收敛成 ``UpdateOutcome``，不向上抛。

    ``should_abort`` 供调用方在下载途中喊停。安装和回滚一旦开始会等待写入
    完成，再交还取消，避免目录锁先释放而后台仍在改文件。
    """

    log = send_log or _noop
    spec = get_spec(engine)
    label = engine_label(engine, left=False)

    if not install_root.is_dir():
        return UpdateOutcome(engine, checked=False, updated=False)

    try:
        if prepared is not None:
            result = prepared.result
        else:
            result = await check_engine_update(
                engine,
                install_root,
                source=source,
                channel=channel,
                cdk=cdk,
                proxy=proxy,
            )
    except HSRUpdateError as exc:
        log(f"{label}更新检查失败，按现有版本继续：{exc}")
        return UpdateOutcome(engine, checked=False, updated=False, message=str(exc))
    except Exception as exc:  # noqa: BLE001 - 检查失败绝不能拖垮任务
        logger.opt(exception=True).warning(f"HSR 更新：{label}检查更新时出错")
        log(f"{label}更新检查异常，按现有版本继续：{exc}")
        return UpdateOutcome(engine, checked=False, updated=False, message=str(exc))

    base = {
        "engine": engine,
        "checked": True,
        "current_version": result.current_version,
        "latest_version": result.latest_version,
        "update_available": result.update_available,
    }

    if result.blocked_reason:
        if result.update_available:
            log(
                f"{label}有新版本 {result.latest_version}，但无法安装：{result.blocked_reason}"
            )
        else:
            log(f"{label}跳过更新：{result.blocked_reason}")
        return UpdateOutcome(**base, updated=False, message=result.blocked_reason)

    if not result.update_available:
        log(f"{label}已是最新版本（{result.current_version or '未知'}）")
        return UpdateOutcome(**base, updated=False)

    # ── 前置门：任一不过就跳过本轮，目录一动不动 ──
    # 进程扫描要遍历整张进程表（实测 ~250ms），API 手动更新走的是事件循环，
    # 得丢线程；写探针是同步 IO，顺手一起。
    for check in (check_no_process_running, check_writable):
        failure = await asyncio.to_thread(check, install_root)
        if failure:
            log(f"{label}跳过更新：{failure.reason}")
            return UpdateOutcome(**base, updated=False, message=failure.reason)

    if should_abort and should_abort():
        raise asyncio.CancelledError
    if result.download_authorization_pending:
        try:
            result = await authorize_mirror_download(
                spec, result, channel=channel, cdk=cdk, proxy=proxy
            )
        except Exception as exc:  # noqa: BLE001 - 授权失败不阻止使用现有版本
            message = format_exception_reason(exc, stage="获取 Mirror 酱下载授权失败")
            log(f"{label}{message}，按现有版本继续")
            return UpdateOutcome(**base, updated=False, message=message)
        if result.blocked_reason:
            log(
                f"{label}有新版本 {result.latest_version}，但无法安装：{result.blocked_reason}"
            )
            return UpdateOutcome(**base, updated=False, message=result.blocked_reason)

    candidate = result.candidate
    assert candidate is not None  # 进入实际下载时必须已有授权候选

    log(f"{label}发现新版本 {candidate.latest_version}，开始下载")

    package = _cache_package_path(download_dir, spec, candidate, proxy)
    try:
        package = (
            prepared.package
            if prepared is not None
            else await _download_with_space_check(
                candidate,
                package,
                install_root=install_root,
                download_dir=download_dir,
                proxy=proxy,
                log=log,
                should_abort=should_abort,
            )
        )
    except HSRUpdateAborted as exc:
        log(f"{label}{exc}")
        return UpdateOutcome(**base, updated=False, message=str(exc))
    except HSRUpdateError as exc:
        log(f"{label}下载失败，按现有版本继续：{exc}")
        return UpdateOutcome(**base, updated=False, message=str(exc))

    if package is None:
        return UpdateOutcome(**base, updated=False, message="磁盘余量不足，已跳过更新")

    # 下载完才知道解压后的确切体积，装之前再核一次安装卷。
    if candidate.asset_kind == "zip":
        try:
            expanded = await _run_install_worker(partial(expanded_size_of_zip, package))
        except Exception:  # noqa: BLE001 - 读不出就沿用粗估
            expanded = None
        if expanded is not None:
            failure = check_disk_space(
                install_root=install_root,
                download_dir=download_dir,
                package_bytes=0,
                expanded_bytes=expanded,
            )
            if failure:
                log(f"{label}跳过更新：{failure.reason}")
                return UpdateOutcome(**base, updated=False, message=failure.reason)

    if should_abort and should_abort():
        raise asyncio.CancelledError
    log(f"{label}下载完成，开始校验安装更新")
    validation_cancelled = threading.Event()

    def apply_verified_package() -> ApplyResult:
        # 候选必须在最后一次异步读取之后复核；不能拿体积检查之前的快照
        # 覆盖此期间由原生更新器安装的新版本，或消费被替换的归档。
        try:
            if prepared is not None and (
                prepared.root != install_root.resolve()
                or _package_digest(package) != prepared.digest
            ):
                raise HSRUpdateError("预下载后安装或包体已变化，请重新运行更新")
            if prepared is not None and (
                read_installed_version(spec, install_root)
                != prepared.result.current_version
            ):
                raise HSRUpdateError("预下载后安装或包体已变化，请重新运行更新")
            # SRA 的版本探针会启动 --version 子进程；要在探针结束后查占用。
            failure = check_no_process_running(install_root)
            if failure:
                raise HSRUpdateError(failure.reason)
        except OSError as exc:
            raise HSRUpdateError(f"无法复核预下载候选：{exc}") from exc
        # 摘要/进程/版本复核仍是只读准备，取消后不能进入安装。
        # 一旦开始 apply_package，继续复用原安装事务的完整等待语义。
        if validation_cancelled.is_set() or (should_abort and should_abort()):
            raise asyncio.CancelledError
        return apply_package(
            package,
            install_root,
            engine=engine,
            from_version=candidate.current_version,
            to_version=candidate.latest_version,
            seven_zip=find_seven_zip(install_root),
            incremental=candidate.incremental,
        )

    try:
        applied = await _run_install_worker(
            apply_verified_package, cancel_event=validation_cancelled
        )
    except HSRUpdateApplyError as exc:
        log(f"{label}更新失败：{exc}")
        return UpdateOutcome(
            **base,
            updated=False,
            message=str(exc),
            blocking=not exc.rolled_back,
        )
    except HSRUpdateError as exc:
        log(f"{label}更新失败，目录未改动：{exc}")
        return UpdateOutcome(**base, updated=False, message=str(exc))
    finally:
        _discard(package)

    message = f"{label}已更新到 {applied.to_version}（{applied.changed_files} 个文件）"
    log(message)
    logger.success(f"HSR 更新：{message}")
    return UpdateOutcome(
        **{**base, "current_version": applied.to_version},
        updated=True,
        message=message,
    )


@dataclass(frozen=True)
class PreparedUpdate:
    root: Path
    result: DiscoveryResult
    package: Path
    digest: str


def _package_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


async def prepare_engine_update(
    engine: str,
    install_root: Path,
    *,
    source: str,
    channel: str,
    cdk: str,
    proxy: httpx.Proxy | None,
    download_dir: Path,
) -> PreparedUpdate | None:
    """仅发现与下载；不停止运行中的程序，不写安装目录。"""
    result = await check_engine_update(
        engine,
        install_root,
        source=source,
        channel=channel,
        cdk=cdk,
        proxy=proxy,
        for_download=True,
    )
    if not result.update_available or result.blocked_reason or result.candidate is None:
        return None
    # Every prefetch gets a private, randomly named directory. Until a
    # verified PreparedUpdate is returned there is no manager-owned candidate
    # to discard, so this entry point must own partial-file cleanup.
    directory = download_dir / uuid.uuid4().hex
    handed_off = False
    keep_for_fluxdown = False
    try:
        path = _cache_package_path(directory, get_spec(engine), result.candidate, proxy)
        try:
            package = await _download_with_space_check(
                result.candidate,
                path,
                install_root=install_root,
                download_dir=directory,
                proxy=proxy,
                log=_noop,
            )
        except FluxdownCancelUnconfirmed:
            # Only an unconfirmed daemon retains this private destination.
            # Confirmed failures cannot reuse a randomly named prefetch path.
            keep_for_fluxdown = True
            raise
        if package is None:
            return None
        # Hashing runs in a worker; cancellation must wait for the file handle
        # to close before the private directory can be removed on Windows.
        digest = await _run_install_worker(partial(_package_digest, package))
        candidate = PreparedUpdate(install_root.resolve(), result, package, digest)
        handed_off = True
        return candidate
    finally:
        if not handed_off and not keep_for_fluxdown:
            # _run_install_worker waits for the deletion thread to finish
            # even when a second cancellation arrives during cleanup.
            await _run_install_worker(
                partial(shutil.rmtree, directory, ignore_errors=True)
            )


def discard_prepared_update(prepared: PreparedUpdate) -> None:
    _discard(prepared.package)
    try:
        prepared.package.parent.rmdir()
    except OSError:
        pass


async def rollback_pending(
    install_root: Path, *, send_log: LogFn | None = None
) -> bool:
    """回滚上一轮崩在中途的更新。在 ``prepare()`` 里调用，不联网。"""

    log = send_log or _noop
    if not install_root.is_dir() or not has_pending_journal(install_root):
        return False
    failure = await asyncio.to_thread(check_no_process_running, install_root)
    if failure:
        raise HSRUpdateError(f"存在未完成更新，当前无法回滚：{failure.reason}")
    try:
        done = await _run_install_worker(partial(rollback, install_root))
    except Exception as exc:  # noqa: BLE001
        logger.opt(exception=True).error(f"HSR 更新：回滚 {install_root} 失败")
        log(f"发现未完成的更新但回滚失败：{exc}")
        raise HSRUpdateError("未完成更新无法回滚，已阻止任务启动") from exc
    if not done:
        raise HSRUpdateError("未完成更新记录无法恢复，已阻止任务启动")
    log(f"已回滚上一次未完成的更新：{install_root}")
    return done


async def _download_with_space_check(
    candidate,
    package: Path,
    *,
    install_root: Path,
    download_dir: Path,
    proxy: httpx.Proxy | None,
    log: LogFn,
    should_abort: AbortFn | None = None,
) -> Path | None:
    from .download import download_package

    # Mirror 酱给的是一次性直链，HEAD 预检也算一次消费，会把真正的下载打空。
    # 其余源可以先问一下体积，好在动手前就把磁盘不足挡掉。
    if candidate.source != "MirrorChyan":
        size = await _remote_size(candidate.download_url, proxy=proxy)
        if size:
            failure = check_disk_space(
                install_root=install_root,
                download_dir=download_dir,
                package_bytes=size,
            )
            if failure:
                log(f"跳过更新：{failure.reason}")
                return None

    last_report = 0.0

    def progress(downloaded: int, total: int) -> None:
        nonlocal last_report
        now = time.monotonic()
        if now - last_report >= 1 or (total > 0 and downloaded >= total):
            amount = f"{downloaded / 1024**2:.1f} MB"
            if total > 0:
                amount = f"{downloaded * 100 / total:.1f}%（{amount} / {total / 1024**2:.1f} MB）"
            log(f"{engine_label(candidate.engine, left=False)}更新下载：{amount}")
            last_report = now

    return await download_package(
        candidate, package, proxy=proxy, progress=progress, should_abort=should_abort
    )


async def _remote_size(url: str, *, proxy: httpx.Proxy | None) -> int:
    """取远端体积用于磁盘预检。取不到就返回 0，跳过粗估这一步。"""

    try:
        async with httpx.AsyncClient(
            proxy=proxy, follow_redirects=True, timeout=30.0
        ) as client:
            response = await client.head(url, headers={"User-Agent": "AutoMasGui"})
            if response.status_code >= 400:
                return 0
            return int(response.headers.get("Content-Length") or 0)
    except Exception:  # noqa: BLE001 - 预检失败不该阻止下载
        return 0


def _coerce_source(spec: EngineSpec, source: str) -> str:
    """把配置里的源字符串收敛到该引擎真正支持的集合。

    与 ``OptionsValidator`` 同口径：非法值回退到首项，而不是静默换源到别的
    合法值——首项就是该引擎的默认源。
    """

    value = str(source or "").strip()
    if value in spec.sources:
        return value
    logger.warning(
        f"HSR 更新：{engine_label(spec.engine, left=False)}不支持下载源 {value!r}，回退到 {spec.sources[0]}"
    )
    return spec.sources[0]


def _suffix(candidate) -> str:
    return ".7z" if candidate.asset_kind == "7z" else ".zip"


def _discard(package: Path) -> None:
    try:
        package.unlink()
    except OSError:
        pass


__all__ = [
    "UpdateOutcome",
    "check_engine_update",
    "rollback_pending",
    "update_engine_if_needed",
]
