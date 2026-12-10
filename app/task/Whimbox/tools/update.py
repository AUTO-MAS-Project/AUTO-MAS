#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""官方后端 wheel 更新：发行清单、下载器和 pip；不解析上游配置。

安装方式与 whimbox_app 的 PythonManager.installWheelPackage 一致。
安装失败/取消留下安装标记；准备失败且原安装可用时由调度器告警后继续。
"""

import asyncio
import hashlib
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from app.core import Config
from app.core.script_update import download_script_package as download_file
from app.core.update import retire_abandoned_download
from app.services import script_install
from app.services.script_release import request_github_release
from app.utils import ProcessRunner, update_files
from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed
from app.utils.common.process.runner import is_process_cleanup_unconfirmed
from app.utils.common.proxy_env import proxy_environment

from .launcher import find_upstream_pids
from .upstream import APP_EXE_NAME, REL_PYTHON_EXE, WheelAssetsConfigSurface

REPOSITORY = "nikkigallery/Whimbox"
RECOVERY_HINT = (
    "奇想盒后端安装尚未确认完成。请关闭奇想盒 app 和后端，"
    "开启 MAS 的“运行前更新后端”后重新运行，由 MAS 完成安装与校验；"
    "即使已在 app 内修复，仍需完成这一步。"
)


class WhimboxUpdateUnsafeError(RuntimeError):
    """安装状态未确认或仍有写入进程，不能沿用当前安装。"""


async def confirm_usable_installation(root: Path) -> None:
    script_install.assert_no_pending_process(root)
    if pending_marker(root).exists():
        raise WhimboxUpdateUnsafeError(RECOVERY_HINT)
    if await asyncio.to_thread(find_upstream_pids, root):
        raise WhimboxUpdateUnsafeError("奇想盒仍在运行，请先关闭 app 和后端")
    error = WheelAssetsConfigSurface(root).check_install()
    if error:
        raise WhimboxUpdateUnsafeError(error)
    try:
        await installed_version(root)
        await run_python(root, "-m", "pip", "check")
        await run_python(
            root, "-c", "import importlib.util as u; assert u.find_spec('whimbox.main')"
        )
    except Exception as error:
        raise WhimboxUpdateUnsafeError(
            "无法确认奇想盒当前后端可用，请先在 app 内修复"
        ) from error


async def skip_pending_installation(root: Path, snapshot: bytes) -> str:
    """用户确认后仅在依赖完整、安装无进程占用且标记未变时跳过。

    调用方必须持有奇想盒安装锁；最后仍重新执行正常安装健康检查。
    """
    marker = pending_marker(root)
    if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != snapshot:
        raise WhimboxUpdateUnsafeError("奇想盒安装记录已变化，拒绝跳过")
    try:
        Version(snapshot.decode("utf-8").strip())
    except (UnicodeDecodeError, ValueError) as error:
        raise WhimboxUpdateUnsafeError(
            "奇想盒安装记录内容不可识别，无法确认跳过目标，请重试安装"
        ) from error

    script_install.assert_no_pending_process(root)
    if await asyncio.to_thread(find_upstream_pids, root):
        raise WhimboxUpdateUnsafeError("奇想盒仍在运行，请关闭后重试")
    error = WheelAssetsConfigSurface(root).check_install()
    if error:
        raise WhimboxUpdateUnsafeError(error)
    try:
        version = await installed_version(root)
        await run_python(root, "-m", "pip", "check")
        await run_python(
            root, "-c", "import importlib.util as u; assert u.find_spec('whimbox.main')"
        )
    except Exception as error:
        raise WhimboxUpdateUnsafeError(
            "奇想盒当前后端或依赖检查失败，不允许跳过安装，请重新安装"
        ) from error

    script_install.assert_no_pending_process(root)
    if await asyncio.to_thread(find_upstream_pids, root):
        raise WhimboxUpdateUnsafeError("奇想盒在恢复确认期间已启动，拒绝跳过")
    if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != snapshot:
        raise WhimboxUpdateUnsafeError("奇想盒安装记录在恢复期间发生变化，拒绝跳过")
    marker.unlink()
    try:
        await confirm_usable_installation(root)
    except BaseException:
        if not marker.exists() and not marker.is_symlink():
            try:
                marker.write_bytes(snapshot)
            except OSError:
                pass
        raise
    return str(version)


def pending_marker(root: Path) -> Path:
    return root / "python-embedded" / ".mas-update-pending"


@contextmanager
def installation_access(root: Path):
    """同一安装的更新、运行和设置会话互斥；进程退出由操作系统释放。"""
    with script_install.installation_access(root), _legacy_installation_access(root):
        yield


@contextmanager
def _legacy_installation_access(root: Path):
    """保留与旧版 MAS 共用的奇想盒安装锁。"""
    key = hashlib.sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()
    directory = Path(tempfile.gettempdir()) / "auto-mas-whimbox-locks"
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"{key}.lock").open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("奇想盒安装正在被其他任务使用，请稍后重试") from error
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


async def request_release() -> dict:
    return await request_github_release(REPOSITORY, proxy=Config.proxy)


def select_wheel(release: dict) -> tuple[Version, str, str, str]:
    """仅接受官方发布的通用 wheel 和 SHA256，不使用任意下载地址。"""
    tag = release["tag_name"]
    version = Version(tag)
    if version.is_prerelease or version.is_devrelease:
        raise ValueError("奇想盒最新发行版不是正式版")
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        if not name.endswith("-py3-none-any.whl") or "/" in name or "\\" in name:
            continue
        package, wheel_version, _, _ = parse_wheel_filename(name)
        digest = asset.get("digest", "")
        if canonicalize_name(package) != "whimbox" or wheel_version != version:
            continue
        if not isinstance(digest, str) or not re.fullmatch(
            r"sha256:[0-9a-fA-F]{64}", digest
        ):
            raise ValueError("奇想盒官方更新包缺少 SHA256 校验信息，请在 app 内更新")
        url = f"https://github.com/{REPOSITORY}/releases/download/{quote(tag, safe='')}/{quote(name, safe='')}"
        return version, name, url, digest[7:].lower()
    raise ValueError("奇想盒正式版没有可安装的后端更新包")


async def run_python(
    root: Path,
    *args: str,
    timeout: float = 30,
    env: Mapping[str, str] | None = None,
) -> str:
    script_install.assert_no_pending_process(root)
    # -I 会忽略 PYTHON* 环境变量，本进程另传 -B；构建子进程通过环境继承。
    child_env = dict(os.environ if env is None else env)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        result = await ProcessRunner.run_process(
            root / REL_PYTHON_EXE,
            "-I",
            "-B",  # 预取的只读探测/构建导入不能向当前安装补写字节码缓存。
            *args,
            cwd=root,
            timeout=timeout,
            kill_tree_on_cancel=True,
            env=child_env,
        )
    except BaseException as error:
        if is_process_cleanup_unconfirmed(error):
            script_install.defer_installation_release(root)
        raise
    if result.returncode != 0:
        if pending_marker(root).exists():
            raise WhimboxUpdateUnsafeError(RECOVERY_HINT)
        raise RuntimeError(
            "奇想盒内置 Python 执行失败，请检查目录写入权限或在 app 内修复后端"
        )
    return result.stdout.strip()


async def installed_version(root: Path) -> Version:
    return Version(
        await run_python(
            root, "-c", "import importlib.metadata as m; print(m.version('whimbox'))"
        )
    )


async def _run_package_worker[T](operation: Callable[..., T], *args: object) -> T:
    """取消时等校验线程释放文件，再由外层回收下载目录。"""
    worker = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except (asyncio.CancelledError, Exception):
                if worker.done():
                    break
        if not worker.cancelled():
            worker.exception()
        raise


def verify_digest(path: Path, expected: str) -> None:
    with path.open("rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual != expected:
        raise ValueError("奇想盒更新包校验失败，请重新运行下载")


@dataclass(frozen=True)
class PreparedUpdate:
    root: Path
    target: Version
    current: Version | None
    repairing: bool
    wheel: Path
    packages: Path
    hashes: dict[str, str]


_UNCONFIRMED_STAGES: set[Path] = set()


def _package_hashes(directory: Path) -> dict[str, str]:
    result = {}
    for path in directory.iterdir():
        if path.is_file():
            with path.open("rb") as handle:
                result[path.name] = hashlib.file_digest(handle, "sha256").hexdigest()
    return result


def discard_update(candidate: PreparedUpdate | str) -> None:
    if (
        isinstance(candidate, PreparedUpdate)
        and candidate.packages.parent.resolve() not in _UNCONFIRMED_STAGES
    ):
        with suppress(OSError):
            update_files.remove_tree(candidate.packages.parent, missing_ok=True)


async def prepare_update(root: Path) -> PreparedUpdate | str:
    """下载 wheel 及隔离构建依赖，只写独立缓存。"""
    proxy = Config.proxy
    if not (root / APP_EXE_NAME).is_file() or not (root / REL_PYTHON_EXE).is_file():
        raise RuntimeError("奇想盒安装不完整，请先在 app 内完成初始化")
    marker = pending_marker(root)
    target, name, url, digest = select_wheel(await request_release())
    # 上次安装失败时，元数据也可能损坏：强制重装，不按残留版本跳过。
    repairing = marker.exists()
    current = None
    if not repairing:
        current = await installed_version(root)
        if current >= target:
            return f"奇想盒后端已是最新版本（{current}）"
    key = hashlib.sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()
    stage = Path.cwd() / "data" / "whimbox_update" / key
    stage.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="download-", dir=stage))
    wheel = stage / name
    try:
        await download_file(
            url,
            wheel,
            timeout=30 * 60,
            proxy=proxy,
            source="GitHub",
            discard_on_cancel=True,
        )
        await _run_package_worker(verify_digest, wheel, digest)
        # Download-only preparation may build dependencies, but it never
        # modifies the installed backend.
        packages = stage / "packages"
        packages.mkdir()
        await run_python(
            root,
            "-m",
            "pip",
            "--isolated",
            "wheel",
            "--disable-pip-version-check",
            "--no-input",
            "--index-url",
            "https://pypi.org/simple/",
            "--wheel-dir",
            str(packages),
            str(wheel),
            timeout=10 * 60,
            env=proxy_environment(proxy),
        )
        hashes = await _run_package_worker(_package_hashes, packages)
        hashes["../" + wheel.name] = await _run_package_worker(_wheel_digest, wheel)
        return PreparedUpdate(
            root.resolve(), target, current, repairing, wheel, packages, hashes
        )
    except BaseException as error:
        if isinstance(
            error, FluxdownCancelUnconfirmed
        ) or is_process_cleanup_unconfirmed(error):
            # 外部写入尚未确认停止，不能删除仍在使用的文件。
            raise

        # Failures and confirmed cancellations before a candidate is returned
        # otherwise have no manager-owned object to discard.
        def _cleanup_stage() -> None:
            with suppress(OSError):
                update_files.remove_tree(stage, missing_ok=True)

        await retire_abandoned_download(url, wheel)
        await _run_package_worker(_cleanup_stage)
        raise


def _wheel_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


async def apply_update(root: Path, candidate: PreparedUpdate | str) -> str:
    """持安装锁后复核原安装和全部依赖，再离线安装。"""
    if isinstance(candidate, str):
        # The no-update result may be stale after a parallel native repair.
        # Check the pending marker, package health and installed version again
        # before allowing the following script to start.
        await confirm_usable_installation(root)
        return candidate
    target, wheel, packages, repairing = (
        candidate.target,
        candidate.wheel,
        candidate.packages,
        candidate.repairing,
    )
    marker = pending_marker(root)
    hashes = await _run_package_worker(_package_hashes, packages)
    hashes["../" + wheel.name] = await _run_package_worker(_wheel_digest, wheel)
    # 大依赖的校验期间原生 pip 可能已完成升级；此时再读取安装版本。
    current = None if marker.exists() else await installed_version(root)
    if (
        root.resolve() != candidate.root
        or current != candidate.current
        or marker.exists() != repairing
        or hashes != candidate.hashes
    ):
        raise RuntimeError("奇想盒安装或预下载包已变化，请重新检查更新")
    try:
        if await asyncio.to_thread(find_upstream_pids, root):
            raise RuntimeError("依赖准备期间奇想盒已启动，请退出后重试")
        # 只有准备完成才进入写盘阶段；安装失败或取消仍保留标记。
        marker.write_text(str(target), encoding="utf-8")
        flags = ("--force-reinstall",) if repairing else ()
        await run_python(
            root,
            "-m",
            "pip",
            "--isolated",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--no-index",
            "--find-links",
            str(packages),
            "--only-binary=:all:",
            "--upgrade",
            *flags,
            str(wheel),
            timeout=10 * 60,
        )
    except BaseException as error:
        if is_process_cleanup_unconfirmed(error):
            # 调度器和未预下载入口还会再次清理，保留状态必须由统一删包入口消费。
            _UNCONFIRMED_STAGES.add(candidate.packages.parent.resolve())
        raise
    finally:
        discard_update(candidate)
    if await installed_version(root) != target:
        raise WhimboxUpdateUnsafeError(RECOVERY_HINT)
    await run_python(root, "-m", "pip", "check")
    await run_python(
        root, "-c", "import importlib.util as u; assert u.find_spec('whimbox.main')"
    )
    marker.unlink()
    return f"奇想盒后端已更新至 {target}，准备启动任务"


async def ensure_backend_updated(root: Path) -> str:
    """调用方持安装锁；完整等待下载、安装与校验。"""
    if await asyncio.to_thread(find_upstream_pids, root):
        raise RuntimeError("请先退出奇想盒 app 和后端，再运行更新")
    candidate = await prepare_update(root)
    try:
        return await apply_update(root, candidate)
    finally:
        discard_update(candidate)
