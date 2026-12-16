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


import ctypes
import logging
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any


def configure_temporary_directory(work_path: Path) -> None:
    """将当前进程及子进程的默认临时目录统一到应用工作目录。"""
    temp_path = (work_path / "temp").resolve()
    temp_path.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(temp_path)
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(temp_path)


current_dir = Path(__file__).resolve().parent
if str(current_dir) not in sys.path:
    sys.path.insert(0, str(current_dir))
if __name__ == "__main__" and os.getenv("AUTO_MAS_SUPERVISED") != "1":
    # 受监督时由监督器决定工作目录（app-root），源码在 repo/ 子目录，不能 chdir 进去；
    # 判据与 app.utils.is_supervised() 相同，此处不能先导入 app.utils（见下方
    # app.utils.common.log.logger 会在导入时以 Path.cwd() 建 debug/ 目录，导入必须留在 chdir 之后）
    os.chdir(current_dir)

from app.utils.common.startup_timing import (  # noqa: E402
    startup_mark,
    startup_stage,
)

startup_mark("后端/基础日志导入")
with startup_stage("后端/基础工具导入"):
    from app.utils import (
        IS_WINDOWS,
        get_logger,
        is_admin,
        is_supervised,
        sanitize_log_message,
    )
    from app.utils import environment as _utils_environment

is_development_environment = _utils_environment.is_development_environment
get_application_environment = _utils_environment.get_application_environment

logger = get_logger("主程序")

# 清理启动链路（Runtime → uv run → 后端）注入的 Python/uv 环境变量。MAS 自身
# 不消费它们，但进程环境会原样传给所有被 MAS 拉起的子进程（专项脚本启动器、
# 提权 ShellExecute 等）：外部脚本自己的 uv/pip 会把环境解析到 MAS 的 runtime
# venv 上、甚至尝试删除该目录（曾导致 ZzzOd 启动器报「运行环境同步失败」并
# 损坏 venv）。uv run 实际注入 VIRTUAL_ENV、UV_PROJECT_ENVIRONMENT、UV、
# UV_RUN_RECURSION_DEPTH 与 PATH 前置 <venv>/Scripts 五样，逐一摘除
_leaked_venv = os.environ.pop("VIRTUAL_ENV", None)
for _leaked_env in ("UV", "UV_PROJECT_ENVIRONMENT", "UV_RUN_RECURSION_DEPTH"):
    os.environ.pop(_leaked_env, None)
if _leaked_venv is not None:
    logger.info(f"已清理启动链路注入的环境变量: VIRTUAL_ENV={_leaked_venv}")
    # <venv>/Scripts（内含 python.exe/pip.exe）插在 PATH 里不摘的话，任何经
    # PATH 裸调 python/pip 的子进程都会命中 MAS 的 runtime venv；按该值精确
    # 摘除对应段，PATH 其余内容不动
    _venv_scripts = os.path.normcase(
        os.path.join(_leaked_venv, "Scripts" if os.name == "nt" else "bin").rstrip(
            "\\/"
        )
    )
    _path_entries = os.environ.get("PATH", "").split(os.pathsep)
    _kept_entries = [
        _entry
        for _entry in _path_entries
        if os.path.normcase(_entry.rstrip("\\/")) != _venv_scripts
    ]
    if _kept_entries != _path_entries:
        os.environ["PATH"] = os.pathsep.join(_kept_entries)
        logger.info(f"已从 PATH 摘除启动链路注入的段: {_venv_scripts}")

# 正式版固定端口；开发环境错开一位，避免与用户已装正式版抢占同一端口
DEFAULT_HTTP_PORT = 36163
DEV_HTTP_PORT = 36164
# 受 AUTO-MAS-Runtime 监督时由监督器注入的监听端口；受监督时只认它
SUPERVISED_PORT_ENV = "AUTO_MAS_SUPERVISED_PORT"
SUPERVISED_PORT_MIN = 1024
# /api/core/health 里后台初始化失败项的长度上限：Runtime 拒收超过 64 KiB 的健康响应正文，
# 单条异常信息与失败项条数都要封顶
BACKGROUND_ERROR_MESSAGE_MAX = 300
BACKGROUND_WARNINGS_MAX = 20


class InterceptHandler(logging.Handler):
    def emit(self, record):
        message = record.getMessage()
        # 获取对应 loguru 的 level
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        # 过滤 httpcore 正常阶段流水，失败事件提为 WARNING，保留到 app.log
        if record.levelno == logging.DEBUG and (
            record.name == "httpcore" or record.name.startswith("httpcore.")
        ):
            event = message.partition(" ")[0]
            if event.endswith((".started", ".complete")):
                return
            if event.endswith(".failed"):
                level = "WARNING"
        # 访问日志降到 DEBUG: 不进 app.log (INFO), 开发时 stderr (DEBUG) 仍可见
        if record.name == "uvicorn.access":
            level = "DEBUG"
        # 过滤敏感信息并转发日志
        sanitized_message = sanitize_log_message(message)
        logger.opt(depth=6, exception=record.exc_info).log(level, sanitized_message)


# 拦截标准 logging
logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
    logging.getLogger(name).handlers = [InterceptHandler()]
    logging.getLogger(name).propagate = False


def restart_as_admin():
    """以管理员权限重启当前进程"""
    if IS_WINDOWS:
        executable = sys.executable.removesuffix(".exe")
        executable += ".exe"
        result = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            "wt.exe",
            f'"{executable}" "{os.path.realpath(sys.argv[0])}"',
            None,
            1,
        )
        if result > 32:
            sys.exit(0)
        else:
            result = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", executable, os.path.realpath(sys.argv[0]), None, 1
            )
            sys.exit(result)


def is_hosted_launch() -> bool:
    """识别由前端拉起的后端进程，此时提权由前端负责，无需自行提权。"""

    raw = str(os.getenv("AUTO_MAS_DEV", "")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def should_restart_as_admin(
    *,
    supervised: bool,
    admin: bool,
    hosted_launch: bool,
    development_environment: bool,
) -> bool:
    """判断是否需要以管理员身份重启当前进程。

    抽成纯函数便于单独测试：restart_as_admin() 会 ShellExecuteW("runas", ...)
    拉起新进程再退出当前进程，若在受 AUTO-MAS-Runtime 监督（Windows Job Object
    托管进程树）下这么做，新进程会脱离 Job Object，监督器看到旧进程退出即判定
    后端已结束，因此受监督时优先级最高、永远不重启；其余情况维持既有判据。
    """

    if supervised:
        return False
    return not (admin or hosted_launch or development_environment)


def resolve_http_port(development_environment: bool) -> int:
    """解析 HTTP/WS 监听端口，让开发环境与用户安装的正式版可以同时运行。

    正式版保持 36163 不变；开发环境默认改用 36164，因此源码调试不会再抢占
    用户已装正式版的端口。前端拉起后端时会注入 AUTO_MAS_HTTP_PORT，保证两侧
    始终对齐同一个端口。

    受 AUTO-MAS-Runtime 监督时只认监督器注入的 AUTO_MAS_SUPERVISED_PORT：
    监督器按实例类型自行选定端口（managed 缺省 36163、development 缺省 36164）
    并据此做健康检查与关闭请求。后端若钉死 36163，受监督的开发版就会撞上同机
    正在运行的正式版。该变量缺失或非法时回退 36163 并记 warning；
    AUTO_MAS_HTTP_PORT 与开发环境判据在受监督时一律忽略，优先级低于注入值。

    Args:
        development_environment: 当前是否为开发环境。

    Returns:
        实际用于监听的端口号。
    """

    raw = str(os.getenv("AUTO_MAS_HTTP_PORT", "")).strip()

    if is_supervised():
        if raw:
            logger.info(
                f"受监督模式下端口由运行时注入，已忽略 AUTO_MAS_HTTP_PORT={raw}"
            )
        return _resolve_supervised_port()

    if raw:
        try:
            port = int(raw)
        except ValueError:
            port = 0
        if 1 <= port <= 65535:
            return port
        logger.warning(f"AUTO_MAS_HTTP_PORT 取值无效，已忽略: {raw}")

    return DEV_HTTP_PORT if development_environment else DEFAULT_HTTP_PORT


def _resolve_supervised_port() -> int:
    """读取 Runtime 注入的 AUTO_MAS_SUPERVISED_PORT；缺失或非法时回退 36163。"""

    raw = os.getenv(SUPERVISED_PORT_ENV)
    if raw is None:
        logger.warning(
            f"受监督模式下未注入 {SUPERVISED_PORT_ENV}，回退 {DEFAULT_HTTP_PORT}"
        )
        return DEFAULT_HTTP_PORT

    try:
        port = int(str(raw).strip())
    except ValueError:
        port = 0
    if SUPERVISED_PORT_MIN <= port <= 65535:
        return port

    logger.warning(f"{SUPERVISED_PORT_ENV} 取值无效，回退 {DEFAULT_HTTP_PORT}: {raw!r}")
    return DEFAULT_HTTP_PORT


def _check_dev_port_available(port: int) -> bool:
    """独立开发模式下快速探测端口是否已被占用，避免启动后才抛出冗长 OSError。"""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def prepare_startup_activation() -> None:
    """在启动边界校验监督器传入的原因和带偏移的恢复时刻。"""
    from pydantic import TypeAdapter

    from app.core import Startup
    from app.core.lifecycle import ExitReason

    reason: ExitReason = TypeAdapter(ExitReason).validate_python(
        os.getenv("AUTO_MAS_START_REASON") or "normal"
    )
    raw = os.getenv("AUTO_MAS_TIMED_RESUME_FROM")
    resume = datetime.fromisoformat(raw) if raw else None
    if resume is not None and resume.utcoffset() is None:
        raise ValueError("AUTO_MAS_TIMED_RESUME_FROM 必须包含时区")
    Startup.prepare(
        deferred=is_supervised() and os.getenv("AUTO_MAS_DEFER_BUSINESS_START") == "1",
        start_reason=reason,
        timed_resume_from=resume,
    )


@logger.catch(reraise=True)
def main():
    """准备后端权限、运行目录和应用依赖，装配 FastAPI 服务并启动事件循环。"""
    from app.utils.common.asyncio_compat import (
        install_websockets_connection_cleanup,
        install_windows_connection_cleanup,
    )

    install_windows_connection_cleanup()
    install_websockets_connection_cleanup()

    raw_environment = os.getenv("AUTO_MAS_ENV", "").strip().lower()
    if raw_environment not in {"", "dev", "development", "production"}:
        logger.warning("AUTO_MAS_ENV 取值无效，按开发环境启动")
    os.environ["AUTO_MAS_ENV"] = _utils_environment.get_application_environment()
    development_environment = _utils_environment.is_development_environment()
    logger.info(f"应用运行环境: {_utils_environment.get_application_environment()}")

    supervised = is_supervised()
    admin = is_admin()
    if should_restart_as_admin(
        supervised=supervised,
        admin=admin,
        hosted_launch=is_hosted_launch(),
        development_environment=development_environment,
    ):
        restart_as_admin()
    elif supervised and not admin:
        logger.warning(
            "受监督模式下不自行提权，当前非管理员，依赖模拟器/窗口操作的功能可能受限"
        )

    remote_web_enabled = os.getenv("AUTO_MAS_REMOTE_WEB") == "1"
    # Keep the access key out of the environment inherited by managed scripts.
    remote_access_key = os.environ.pop("AUTO_MAS_REMOTE_KEY", "")

    # 先完成提权判断，避免创建临时目录的权限错误阻断重启。
    startup_mark("后端/环境与权限检查完成")
    with startup_stage("后端/临时目录"):
        configure_temporary_directory(Path.cwd())
        from app.core.operation_restore import managed_startup, restore_before_config

        restore_before_config(Path.cwd())

    with startup_stage("后端/配置组件导入与构造"):
        from app.core import Config
    with startup_stage("后端/模拟器组件导入与构造"):
        from app.core import GameManager
    with startup_stage("后端/通知组件导入与构造"):
        from app.core import Notify
    with startup_stage("后端/专项能力导入"):
        from app.services import telemetry as _service_telemetry
        from app.task.builtin_registration import build_builtin_script_capabilities

    with startup_stage("后端/专项能力绑定"):
        with startup_stage("后端/专项能力绑定/构建能力注册表"):
            script_capabilities = build_builtin_script_capabilities()

        for entry_type, handler in script_capabilities.config_handlers:
            Config.bind_script_config_handler(entry_type, handler)
        Config.set_restore_pool_resolver(script_capabilities.resolve_restore_pools)

    # 开发环境不上报遥测数据
    with startup_stage("后端/遥测初始化"):
        _service_telemetry.init_sentry(
            release=Config.VERSION,
            development=development_environment,
            enabled=_service_telemetry.is_telemetry_enabled(
                Config.config_path / "setting.yaml"
            ),
            dist=_service_telemetry.resolve_sentry_dist(current_dir),
        )

    with startup_stage("后端/Web 框架导入"):
        import asyncio
        from contextlib import asynccontextmanager, suppress

        import uvicorn
        from fastapi import FastAPI
        from fastapi.staticfiles import StaticFiles

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from app.config import config_manager
        from app.core import Publisher, Startup

        config_manager.bind_ui_listener(Publisher.config_ui_listener())

        from app.services.script_install import recover_installer_console_files

        recover_installer_console_files()
        prepare_startup_activation()
        # 预热共享 SSL 上下文：truststore 全量加载证书库较慢，放线程执行避免首个请求卡死
        """按启动阶段装配调度、后台服务和插件，服务退出时统一执行已登记的清理流程。"""
        import ssl

        with startup_stage("后端/任务与定时器组件导入"):
            from app.core import Config, MainTimer, TaskManager

        TaskManager.bind_manager_factories(script_capabilities.manager_factories)

        async def warm_ssl() -> None:
            with startup_stage("后端/SSL 上下文预热（后台）"):
                await asyncio.to_thread(ssl.create_default_context)

        asyncio.create_task(warm_ssl())

        from app.core.business_readiness import (
            BusinessStartupError,
            business_stage,
            settle_business_failure,
        )

        async def prepare_plugins() -> None:
            """初始化插件操作与统一下载中心，加载插件并接入专项任务展开器。"""
            from app.core import Downloads, Plugin

            # 调用方已把整个插件准备记为 plugin_load；触发器与下载中心不是插件，失败归
            # business_start（最内层阶段优先）。
            with business_stage("business_start"):
                config_manager.initialize_triggers(
                    BackgroundTaskManager,
                    max_running=Config.setting.plugin.max_operations,
                    resolve_owner=Plugin.trigger_owner,
                )
                options = Config.setting.download
                Downloads.initialize(
                    directory=Config.data_path / "downloads",
                    max_running=options.max_running,
                    attempts=options.attempts,
                    retry_delay=options.retry_delay,
                    background=BackgroundTaskManager,
                )
            app.state.business_message = "正在检查并升级插件，完成后加载配置"
            await Plugin.initialize()
            app.state.business_message = "正在加载业务配置"
            TaskManager.plugin_expander = Plugin.resolve_script_expander

        from app.core import MCP, BackgroundTaskManager, History
        from app.services import obs_replay as _service_obs_replay

        background_task: asyncio.Task | None = None

        async def initialize_background_services() -> None:
            """后台完成主业务初始化，就绪后独立启动可选 MCP 服务。

            lifespan 提前 yield 以开放健康和关闭入口；前端继续等待插件、配置与
            历史准备完成，再确认主业务就绪和自动任务放行。
            各步骤互不连带：主定时器失败时 background_status 为 failed 并写 background_error；
            其余步骤失败时仍为 ready，失败步骤只写进 background_warnings。
            """

            # 各步骤各自容错：任一步抛异常只记日志，不连带跳过后面的步骤，
            # 尤其不能跳过主定时器（队列定时按分钟精确匹配，没起来就整夜不触发）。
            warnings: list[str] = []

            async def run_step(
                name: str, step: Callable[[], Awaitable[Any]]
            ) -> str | None:
                """执行一个初始化步骤，失败时返回「步骤名（异常）」，成功返回 None。"""

                try:
                    with startup_stage(f"后端/后台服务/{name}"):
                        await step()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    logger.exception(f"后台初始化步骤失败: {name}")
                    # 完整堆栈已进日志；health 里只放截断后的摘要，正文有上限
                    message = str(error)
                    if len(message) > BACKGROUND_ERROR_MESSAGE_MAX:
                        message = message[:BACKGROUND_ERROR_MESSAGE_MAX] + "…"
                    return f"{name}（{type(error).__name__}: {message}）"
                return None

            async def run_optional_step(
                name: str, step: Callable[[], Awaitable[Any]]
            ) -> None:
                failure = await run_step(name, step)
                if failure is not None:
                    warnings.append(failure)

            async def start_startup_mute() -> None:
                from app.core import StartupMute

                await StartupMute.apply()

            async def start_desktop_guard() -> None:
                from app.core import DesktopGuard

                await DesktopGuard.start()

            async def init_avd_update() -> None:

                # 每个纳管的根目录跑一次 modavd update status（不联网），上次换上被打断的再 recover
                await GameManager.startup_maintenance()

            app.state.background_status = "running"
            try:
                upgrade_backup = None
                backup_warning = None
                desktop_version = os.getenv("AUTO_MAS_DESKTOP_VERSION")
                if (
                    supervised
                    and not development_environment
                    and desktop_version
                    and not managed_startup(Config.work_path)
                ):
                    from app.core.config.upgrade_backup import UpgradeBackup

                    loop = asyncio.get_running_loop()
                    with startup_stage("后端/升级前数据备份"):
                        try:
                            upgrade_backup = UpgradeBackup(
                                root=Config.work_path, desktop_version=desktop_version
                            )
                            backup_warning = await asyncio.to_thread(
                                upgrade_backup.prepare,
                                on_backup=lambda: loop.call_soon_threadsafe(
                                    setattr,
                                    app.state,
                                    "business_message",
                                    "bootstrap.init.msg.backingUpUpgrade",
                                ),
                            )
                            if upgrade_backup.error is not None:
                                logger.info("升级前备份失败，继续启动")
                                logger.debug("升级前备份错误：{}", upgrade_backup.error)
                            if upgrade_backup.outcome is not None:
                                _service_telemetry.record_count(
                                    "auto_mas.upgrade_backup.attempts",
                                    attributes={"outcome": upgrade_backup.outcome},
                                )
                        except Exception:
                            logger.info("无法准备升级前备份，继续启动")
                            logger.opt(exception=True).debug("准备升级前备份失败")
                            backup_warning = "backup_failed"
                    if upgrade_backup is not None:
                        # 记下迁移边界失败时迁移无法开始，按配置迁移阶段结算。
                        with business_stage("config_migration"):
                            guarded = await asyncio.to_thread(
                                upgrade_backup.begin_migration
                            )
                        if not guarded:
                            logger.info("升级备份状态暂不可写，已使用独立迁移标记")
                            backup_warning = "backup_failed"
                        app.state.upgrade_backup = upgrade_backup
                    app.state.business_message = "正在初始化配置与插件"

                # 阶段在 init_config 内标记：插件加载为 plugin_load，数据检查与专项迁移为
                # config_migration；未标记的失败（系统设置、历史库、主定时器等）归 business_start。
                with startup_stage("后端/必要配置初始化"):
                    if sys.platform == "win32":
                        from app.execution_session.child_session.startup_guard import (
                            recover_startup,
                        )

                        await asyncio.to_thread(recover_startup)
                    await Config.init_config(prepare_plugins=prepare_plugins)

                if backup_warning is not None:
                    from app.core.config.upgrade_backup import (
                        BACKUP_WARNING_LINES,
                        BACKUP_WARNING_TITLE,
                    )

                    line_key, line = BACKUP_WARNING_LINES[backup_warning]
                    await Notify.push_system_notice(
                        level="warning",
                        title="更新前备份提示",
                        title_key=BACKUP_WARNING_TITLE,
                        line_keys=[line_key],
                        lines=[line],
                    )

                MCP.configure(enabled=Config.setting.Function.IfEnableMCP)
                startup_mark("后端/必要配置就绪")
                with startup_stage("后端/历史组件导入"):
                    from app.utils import UTC4

                # 升级与历史存储是任务启动的前置条件，失败不进入后台可选初始化。
                with startup_stage("后端/历史存储初始化"):
                    await History.initialize(
                        video_limit_bytes=Config.setting.Replay.VideoStorageLimitMiB
                        * 1024
                        * 1024
                    )
                with startup_stage("后端/历史保留期维护"):
                    await History.prune(
                        today=datetime.now(tz=UTC4).date(),
                        retention_days=Config.setting.Function.HistoryRetentionTime,
                    )

                with startup_stage("后端/录像临时文件清理"):
                    await _service_obs_replay.ObsReplay.cleanup_temporary()

                # 显示输出守卫要早于主定时器：定时器可能立刻拉起一轮任务，而任务开跑前
                # 会要求守卫强制巡检一次，守卫没起来那次巡检就是空转。守卫失败不拦定时器：
                # 空转一次巡检远比定时任务整夜不触发轻。
                await run_optional_step("桌面显示输出守卫", start_desktop_guard)
                # 要在主定时器之前：定时器可能马上拉起实例，而 sdk\emulator 可能正停在换到一半
                await run_optional_step("ModAVD 更新恢复", init_avd_update)

                async def start_main_timer() -> None:
                    await MainTimer.start()

                # 仍在主定时器启动之前（上面只是定义）：定时器可能立刻拉起实例，静音应覆盖首个任务。
                await run_optional_step("启动静音", start_startup_mute)
                timer_error = await run_step("主业务定时器", start_main_timer)
                startup_mark("后端/主定时器启动结束")

                await run_optional_step("通知渠道", Notify.start)

                if (Path.cwd() / "AUTO-MAS-Setup.exe").exists():
                    try:
                        (Path.cwd() / "AUTO-MAS-Setup.exe").unlink()
                    except Exception as e:
                        logger.error(f"删除AUTO-MAS-Setup.exe失败: {e}")
                if (Path.cwd() / "AUTO_MAA.exe").exists():
                    try:
                        (Path.cwd() / "AUTO_MAA.exe").unlink()
                    except Exception as e:
                        logger.error(f"删除AUTO_MAA.exe失败: {e}")

                # AUTO-MAS-Runtime 把 backgroundError 非空或 failed 判为启动失败并收掉进程，
                # 所以可选步骤的失败只进 background_warnings（前端据此提示），状态仍是 ready；
                # 只有主定时器没起来才是 failed。
                if len(warnings) > BACKGROUND_WARNINGS_MAX:
                    omitted = len(warnings) - (BACKGROUND_WARNINGS_MAX - 1)
                    warnings[BACKGROUND_WARNINGS_MAX - 1 :] = [
                        f"另有 {omitted} 项失败，详见日志"
                    ]
                app.state.background_warnings = warnings
                if warnings:
                    logger.warning(f"部分后台服务启动失败: {'；'.join(warnings)}")
                if timer_error is not None:
                    failure = settle_business_failure(
                        BusinessStartupError("business_start", timer_error)
                    )
                    app.state.business_failure = failure
                    app.state.background_error = failure.message
                    app.state.background_status = "failed"
                    logger.error(f"后台初始化失败: {timer_error}")
                else:
                    app.state.background_status = "ready"
                    app.state.business_message = None
                    if not warnings:
                        logger.info("后端后台初始化完成")
                    startup_mark("后端/主业务就绪")
                    if upgrade_backup is not None:
                        await Startup.wait()
                        try:
                            await asyncio.to_thread(upgrade_backup.finish)
                        except Exception:
                            logger.info("无法确认更新备份或清理旧备份")
                            logger.opt(exception=True).debug("更新备份确认或清理失败")
            except asyncio.CancelledError:
                app.state.background_status = "cancelled"
                raise
            except Exception as error:
                failure = settle_business_failure(error)
                app.state.business_failure = failure
                app.state.background_status = "failed"
                # 与结算摘要同一上限：异常正文可能很长，健康响应整体不能超过 64 KiB。
                app.state.background_error = failure.message
                logger.exception(
                    f"后台初始化失败（{failure.stage}/{failure.code}）: "
                    f"{app.state.background_error}"
                )
            # 不属于上面的主业务失败边界；MCP 错误只由专属组件记录。
            if app.state.background_status == "ready":
                with startup_stage("后端/MCP 启动任务提交"):
                    MCP.start(app)

        app.state.background_status = "starting"
        app.state.business_message = "正在初始化配置与插件"
        app.state.background_error = None
        app.state.background_warnings = []
        app.state.business_failure = None
        background_task = asyncio.create_task(initialize_background_services())

        async def shutdown_services() -> None:
            """完整的非 WS teardown，供 /close 与 lifespan 收尾共用（幂等）。"""

            from app.core import (
                Dispatcher,
                Downloads,
                MainConnection,
                Plugin,
                Power,
                StartupMute,
            )

            Startup.close()
            config_manager.seal_triggers()
            Downloads.seal()
            # 这里只封插件的外部入口；插件之间的服务调用要留给停任务时的收尾（停 worker、
            # 关游戏、恢复分辨率），由后面的 Plugin.shutdown() 在停完任务后再封。
            Plugin.seal_entries()
            await Plugin.stop_watching()

            # 同步封禁新加载，独立回收 MCP；不能让不可取消线程挡住停止主业务。
            mcp_shutdown = asyncio.create_task(MCP.shutdown(), name="mcp-shutdown")

            # 先停止仍在执行的后台初始化，避免它在 teardown 期间继续启动服务
            if background_task is not None and not background_task.done():
                background_task.cancel()
                with suppress(asyncio.CancelledError):
                    await background_task
            # 停止 WS 分发与连接后台任务，避免清理期间仍处理入站消息
            await MainConnection.begin_shutdown()
            await Dispatcher.shutdown()
            await MainConnection.cancel_hook_tasks()

            # 取消待执行的电源操作（无任务在跑属正常）
            with suppress(RuntimeError):
                await Power.cancel_power_task()

            stop_timer = asyncio.create_task(MainTimer.stop())
            stop_tasks = asyncio.create_task(TaskManager.stop_task("ALL"))
            try:
                # 正常用户收尾仍可归档；只有存储操作阻塞才提前触达关闭期限。
                await History.close(after=stop_tasks)
            finally:
                try:
                    await asyncio.gather(stop_timer, stop_tasks)
                finally:
                    # 取消的任务不会走 task_ended 的 idle 分支，退出前必须兜底恢复。
                    with suppress(Exception):
                        await StartupMute.restore()
            # 排在停任务之后：还有任务在收尾时把它脚下的屏拆掉没有意义。后端退出后没人
            # 会再来收尾这块屏，所以这一步不能省。
            from app.core import DesktopGuard
            from app.execution_session import sessions

            try:
                await sessions.shutdown()
            except Exception:
                # 单个执行会话收尾失败不能跳过显示守卫、插件、下载停写和配置落盘。
                logger.exception("关闭执行会话失败，继续完成其余服务收尾")
            await DesktopGuard.stop()
            # 任务 final_task 可能在收尾时重新安排电源操作，停止后再次兜底取消。
            with suppress(RuntimeError):
                await Power.cancel_power_task()

            await _service_obs_replay.ObsReplay.stop()
            from app.core import Downloads, Plugin

            await config_manager.shutdown_triggers()
            await Plugin.shutdown()
            downloads_clean = await Downloads.shutdown_all()
            if not downloads_clean:
                logger.error("下载未确认停写，保留缓存和执行记录")
            # 已托管通知随运行时任务一起回收，完成后再关闭渲染器和渠道。
            await BackgroundTaskManager.shutdown()
            await Notify.close()

            await config_manager.flush()
            try:
                await mcp_shutdown
            except Exception:
                # MCP 是可选服务，清理失败不能跳过主业务的任何收尾步骤。
                logger.exception("MCP 服务收尾失败，详见后端日志")
            if not downloads_clean:
                from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

                raise FluxdownCancelUnconfirmed(
                    "下载尚未确认停写，不能宣告退出清理完成"
                )
            logger.info("AUTO-MAS 后端服务清理完成")

        from app.core import ShutdownCoordinator

        ShutdownCoordinator.set_teardown(shutdown_services)
        try:
            startup_mark("后端/ASGI 初始化完成，交还服务器监听")
            yield
        finally:
            config_manager.bind_ui_listener(None)
            # 覆盖 taskkill 等未经 /close 的退出路径；已由 /close 执行过则跳过
            try:
                await ShutdownCoordinator.run_teardown()
            finally:
                # 兜底：teardown 自身失败时也要尽力把启动静音还原。
                from app.core import StartupMute

                with suppress(Exception):
                    await StartupMute.restore()
            logger.info("AUTO-MAS 后端程序关闭")

    with startup_stage("后端/API 路由导入"):
        from fastapi.middleware.cors import CORSMiddleware

        from app.api import (
            community_router,
            config_triggers_router,
            core_router,
            dispatch_router,
            downloads_router,
            execution_session_router,
            games_router,
            history_router,
            i18n_router,
            info_router,
            mystery_router,
            ocr_router,
            openclaw_qq_router,
            plan_router,
            plugin_router,
            queue_router,
            scripts_router,
            setting_router,
            share_router,
            update_router,
        )

    with startup_stage("后端/API 路由与静态资源注册"):
        app = FastAPI(
            title="AUTO-MAS",
            description="API for managing automation scripts, plans, and tasks",
            version="1.0.0",
            lifespan=lifespan,
        )
        from app.core.plugin import Plugin
        from app.plugin.openapi import bind_openapi

        Plugin.http.bind_app(app)
        bind_openapi(app)

        if IS_WINDOWS:
            from app.api.desktop_session import install_control

            install_control(app)

        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],  # 允许所有域名跨域访问
            allow_credentials=True,
            allow_methods=["*"],  # 允许所有请求方法, 如 GET、POST、PUT、DELETE
            allow_headers=["*"],  # 允许所有请求头
        )

        from fastapi import Request
        from fastapi.responses import JSONResponse

        @app.middleware("http")
        async def require_business_ready(request: Request, call_next):
            """初始化期间仅开放健康、关闭和放行入口，避免业务访问未激活配置。"""
            if getattr(
                app.state, "background_status", "starting"
            ) != "ready" and request.url.path not in (
                "/api/core/health",
                "/api/core/close",
                "/api/core/startup/activate",
                "/api/plugin/installation/get",
                "/openapi.json",
            ):
                return JSONResponse(
                    status_code=503,
                    content={
                        "code": 503,
                        "message": getattr(app.state, "business_message", None)
                        or "业务初始化尚未完成",
                    },
                )
            return await call_next(request)

        from fastapi.exception_handlers import http_exception_handler
        from starlette.exceptions import HTTPException as StarletteHTTPException

        @app.exception_handler(StarletteHTTPException)
        async def explain_missing_maafw_plugin(request: Request, exc):
            """/api/scripts/maafw/* 由 MFW 插件挂载；插件没装或没启用时 404 说清楚该装什么。"""
            if exc.status_code == 404 and request.url.path.startswith(
                "/api/scripts/maafw/"
            ):
                return JSONResponse(
                    status_code=404,
                    content={
                        "code": 404,
                        "status": "error",
                        "message": "这个接口由 MFW 插件提供，插件还没装上或没启用："
                        "请在插件中心安装并启用 auto-mas-maafw-adapter（依赖的积木会一并装上）；"
                        "M9A、MSS 托管另需 auto-mas-m9a-adapter、auto-mas-mss-adapter",
                    },
                )
            return await http_exception_handler(request, exc)

        app.include_router(core_router)
        app.include_router(info_router)
        app.include_router(mystery_router)
        app.include_router(scripts_router)
        app.include_router(plan_router)
        app.include_router(games_router)
        app.include_router(queue_router)
        app.include_router(dispatch_router)
        app.include_router(history_router)
        app.include_router(i18n_router)
        app.include_router(community_router)
        app.include_router(setting_router)
        app.include_router(share_router)
        app.include_router(update_router)
        app.include_router(ocr_router)
        app.include_router(openclaw_qq_router)
        app.include_router(config_triggers_router)
        app.include_router(downloads_router)
        app.include_router(execution_session_router)
        app.include_router(plugin_router)

        app.mount(
            "/api/res/materials",
            StaticFiles(directory=str(Config.resource_path / "images" / "materials")),
            name="materials",
        )
        app.mount(
            "/api/res/sounds",
            StaticFiles(directory=str(Config.resource_path / "sounds")),
            name="sounds",
        )

    async def run_server():
        http_port = resolve_http_port(development_environment)
        if (
            development_environment
            and not supervised
            and not _check_dev_port_available(http_port)
        ):
            logger.error(
                f"开发后端端口 {http_port} 已被占用，取消启动。"
                "可运行 `uv run --no-sync python scripts/dev_doctor.py` 查看占用情况，"
                "加 `--kill-dev` 清理当前仓库残留后端，或通过 AUTO_MAS_HTTP_PORT 指定其他端口。"
            )
            sys.exit(1)
        logger.info(f"后端监听端口: {http_port}")
        # 主 WebSocket 心跳依赖协议层 ping/pong，显式配置底层参数
        config = uvicorn.Config(
            app,
            host=(
                "127.0.0.1"
                if remote_web_enabled or (supervised and sys.platform == "darwin")
                else "0.0.0.0"
            ),
            port=http_port,
            log_level="info",
            log_config=None,
            ws_ping_interval=20.0,
            ws_ping_timeout=20.0,
        )
        server = uvicorn.Server(config)

        from app.core import Config

        Config.server = server
        startup_mark("后端/进入服务器启动")
        if remote_web_enabled:
            from app.services.remote_web import serve_remote_web

            async with serve_remote_web(
                app,
                access_key=remote_access_key,
                is_ready=lambda: (
                    getattr(app.state, "background_status", "starting") == "ready"
                ),
                report=logger.error,
                desktop_port=http_port,
            ):
                await server.serve()
        else:
            await server.serve()

    asyncio.run(run_server())


if __name__ == "__main__":
    main()
