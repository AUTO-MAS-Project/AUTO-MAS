"""HSR 原生配置与脚本原生来源的 old-dev 兼容层。

old-dev 只保存脚本 ``Info.M7APath``/``Info.SRAPath`` 和账号 ``Info`` 凭据。
本模块不启动原生编辑器；provider 仅负责检查与运行原生来源会话，外部配置文件
的写回由 HSRManager 的备份/恢复区负责。

原生来源只有一种形态：直接用脚本当前的原生配置运行——SRA 把 ``--inline run``
指向真实 profile 文件，三月七以真实安装根目录启动。不建临时目录、不复制
任何东西，用户在脚本 GUI 里改什么下次就跑什么。这是
``mas-script-specialized-adapter`` 里「原生来源＝直接使用脚本原有配置、由原生
GUI 维护」的口径。一个脚本挂多个账号、各跑不同计划的需求由独立来源
承担（每账号一份计划叠在活配置上），不再有直控快照。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from app.utils import constants as _utils_constants

from .m7a_accounts import M7A_ROTATION_ARGS, summarize_m7a_rotation
from .m7a_paths import resolve_m7a_config_path
from .m7a_runtime import M7ARunner
from .run_model import HSRPhase
from .sra_runtime import (
    SRAProcessRegistry,
    get_sra_app_data_dir,
    resolve_sra_profile,
    run_sra_config,
)

HSREngine = Literal["SRA", "M7A"]

# 引擎回落顺序与 HSRTaskModule.supported_scripts 保持一致
_HSR_ENGINE_ORDER: tuple[HSREngine, ...] = ("M7A", "SRA")

# 各周期的超时配置键与默认值（分钟），默认值须与 HSRConfig.Run_*TimeLimit 一致。
# 托管队列按模块所属周期取值；原生来源整轮跑原生配置，取两者之和。
PHASE_TIMEOUT_CONFIG: dict[HSRPhase, tuple[str, int]] = {
    "daily": ("DailyTimeLimit", 20),
    "weekly": ("WeeklyTimeLimit", 60),
}


@dataclass(frozen=True, slots=True)
class HSRNativeControlSnapshot:
    """托管级的原生来源就绪诊断，不看任何账号配置。

    ``import_ready``：原生配置文件当前存在（字段名沿用旧契约）。
    ``direct_run_ready``：可执行文件与原生配置文件都存在，原生来源此刻就能跑。
    """

    engine: HSREngine
    import_ready: bool
    import_reason: str
    direct_run_ready: bool
    direct_run_reason: str

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class HSRRunResult:
    status: Literal["completed", "failed", "incomplete", "skipped"]
    summary: str = ""
    error: str = ""
    returncode: int = 0

    @property
    def success(self) -> bool:
        return self.status == "completed"

    @classmethod
    def from_native(
        cls,
        result: Any,
        *,
        default_summary: str,
        default_error: str,
    ) -> "HSRRunResult":
        if bool(getattr(result, "success", False)):
            return cls(
                status="completed",
                summary=str(getattr(result, "output", "") or default_summary),
                returncode=int(getattr(result, "returncode", 0) or 0),
            )
        return cls(
            status="failed",
            error=str(getattr(result, "error", "") or default_error),
            returncode=int(getattr(result, "returncode", 0) or 0),
        )


def _config_value(config: Any, group: str, key: str, default: Any = None) -> Any:
    """Read one value from old-dev ConfigEntry or a plain mapping."""

    if config is None:
        return default
    if isinstance(config, dict):
        section = config.get(group)
        if isinstance(section, dict):
            value = section.get(key, default)
            return default if value is None else value
        return default
    try:
        value = getattr(getattr(config, group), key)
    except (AttributeError, KeyError, TypeError):
        value = default
    return default if value is None else value


def _script_path(config: Any, engine: HSREngine) -> str:
    """Resolve an engine root from the old-dev script Info group only."""

    return str(_config_value(config, "Info", f"{engine}Path", "") or "").strip()


def resolve_phase_timeout_minutes(script_config: Any, phase: HSRPhase) -> int:
    """读取某个周期的超时上限（分钟），至少 1 分钟。

    ``script_config`` 为 ``None`` 或字段缺失/非法时回落到默认值，与前端和
    ``RangeValidator(1, 9999)`` 的下界保持一致。
    """

    key, default = PHASE_TIMEOUT_CONFIG[phase]
    raw = _config_value(script_config, "Run", key, default)
    try:
        minutes = int(raw or default)
    except (TypeError, ValueError):
        minutes = default
    return max(1, minutes)


def resolve_script_path(config: Any, engine: HSREngine) -> str:
    """Public path resolver shared by old HSR manager/tools and API adapters."""

    return _script_path(config, engine)


def resolve_configured_engines(config: Any) -> tuple[HSREngine, ...]:
    """Resolve ``effective_engines``: the engines whose root path is configured.

    The capability snapshot, ``HSRManager.check`` and the auto-proxy queue all
    read this one contract, so the engine badge shown by the edit pages stays
    the engine that actually runs.
    """

    return tuple(engine for engine in _HSR_ENGINE_ORDER if _script_path(config, engine))


HSRPlanOwner = Literal["script", "user"]


def resolve_plan_owner(user_config: Any) -> HSRPlanOwner | None:
    """按 ``Info.Base`` 决定该账号的任务计划挂在谁身上。

    - ``shared``（共享来源）→ ``"script"``：本托管下所有共享来源账号共用
      ``HSRConfig`` 上的同名组（TaskSwitch / Stage / TaskOpt /
      Managed.Options / TaskMapping）；
    - ``independent``（独立来源）→ ``"user"``：该账号 ``HSRUserConfig`` 上自己的一份；
    - ``native``（原生来源）→ ``None``：没有 MAS 计划，原样运行原生配置。

    账号密码、剩余天数、完成态（``Data``）与通知恒按账号，不随 owner 变化。
    非法值由 Base 字段声明在加载时纠成 ``shared``，这里对空值（如未
    指定账号的接口调用）同样按 ``shared`` 处理。
    """

    base = _utils_constants.normalize_base_source(
        _config_value(user_config, "Info", "Base", "") or ""
    )
    if base == _utils_constants.BASE_NATIVE:
        return None
    if base == _utils_constants.BASE_INDEPENDENT:
        return "user"
    return "script"


def resolve_plan(user_config: Any, script_config: Any) -> Any | None:
    """返回该账号实际生效的任务计划对象；原生来源返回 ``None``。

    两份计划组名、键名完全相同（``declare_hsr_plan_items``），调用方只需把
    返回值当作「读计划键的对象」传下去：读计划键用它，读 ``Info`` / ``Data`` /
    ``Notify`` / ``Control`` 仍用 ``user_config``——脚本配置上没有这些用户键，
    ``ConfigEntry.get`` 缺项直接抛 ``AttributeError``，两者不能混用。
    """

    owner = resolve_plan_owner(user_config)
    if owner is None:
        return None
    return script_config if owner == "script" else user_config


def resolve_user_control(
    user_config: Any,
    *,
    script_config: Any | None = None,
) -> "HSRUserControlSettings":
    """Resolve per-user managed/direct mode from ``Info.Base``.

    ``Info.Base`` 是唯一的模式轴：``native``（原生来源）→ ``direct``，``shared`` /
    ``independent`` 都是 MAS 托管（区别只在计划 owner，见 :func:`resolve_plan_owner`）。
    原生来源跑哪些引擎由 ``Control.{engine}`` 决定，一个都没勾时回落到已配置脚本
    路径的引擎（否则会「原生来源但什么都不跑」）。

    ``Info.IfQuickConfig``：HSR **明确声明不支持覆写常规配置**——SRA/M7A 的原生
    配置由脚本 GUI 维护，MAS 侧托管字段（每日关卡等）的写入深度耦合托管
    运行器（临时配置覆盖而非直接写原生文件），不存在可独立下发的覆写常规配置
    子集，故开关不产生任何行为差异；前端不渲染该开关（死开关）。
    """

    direct = resolve_plan_owner(user_config) is None
    mode: Literal["managed", "direct"] = "direct" if direct else "managed"
    engines: tuple[HSREngine, ...] = tuple(
        engine
        for engine in ("SRA", "M7A")
        if bool(_config_value(user_config, "Control", engine, False))
    )  # type: ignore[assignment]
    if direct and not engines and script_config is not None:
        # 原生来源但未勾选引擎：回落到「配了脚本路径」的引擎，与托管管理页展示的
        # effective_engines 同源，避免用户选了原生来源却什么都不跑。
        engines = resolve_configured_engines(script_config)
        from .account_switch import is_cloud_platform

        if is_cloud_platform(script_config):
            # 云·星穹铁道只有三月七能跑；回落时不把 SRA 带进来（显式勾了 SRA
            # 的原生来源由 check() 报错）。
            engines = tuple(engine for engine in engines if engine == "M7A")
    return HSRUserControlSettings(
        mode=mode,
        engines=engines,
        daily_limit_minutes=resolve_phase_timeout_minutes(script_config, "daily"),
        weekly_limit_minutes=resolve_phase_timeout_minutes(script_config, "weekly"),
    )


@dataclass(frozen=True, slots=True)
class HSRUserControlSettings:
    """一个账号的托管/原生来源设置。

    原生来源把整份原生配置交给 ``SRA-cli run`` / ``M7A main`` 一次跑完，日常与
    周常没有边界，所以单个引擎的运行上限取脚本「日常 + 周常」两项超时之和，而
    不是托管队列那样按模块分别计时。此前这里写死 120 分钟，用户改超时设置对
    原生来源完全无效（issue #933）。
    """

    mode: Literal["managed", "direct"]
    engines: tuple[HSREngine, ...]
    daily_limit_minutes: int
    weekly_limit_minutes: int

    @property
    def timeout_minutes(self) -> int:
        return self.daily_limit_minutes + self.weekly_limit_minutes

    @property
    def timeout_seconds(self) -> int:
        return self.timeout_minutes * 60


class SRADirectControlSession:
    """一次 SRA 原生来源运行：``config_path`` 指向脚本当前的活 profile。"""

    def __init__(self, executable: Path, config_path: Path, log) -> None:
        self._executable = executable
        self._config_path = config_path
        self._log = log
        self._process_registry = SRAProcessRegistry()
        self._closed = False

    async def run(self, timeout_seconds: int) -> HSRRunResult:
        result = await run_sra_config(
            self._executable,
            self._config_path,
            timeout=timeout_seconds,
            process_registry=self._process_registry,
            log_callback=self._log,
        )
        return HSRRunResult.from_native(
            result,
            default_summary="SRA 原生配置执行完成",
            default_error="SRA 原生配置执行失败",
        )

    async def cancel(self) -> None:
        await self._process_registry.terminate_current_process()

    async def close(self) -> None:
        if self._closed:
            return
        await self.cancel()
        await self._process_registry.clear()
        self._closed = True


class SRANativeControlProvider:
    engine: HSREngine = "SRA"

    def _root(self, script_config: Any) -> Path:
        return Path(_script_path(script_config, "SRA"))

    def native_config_path(self, script_config: Any) -> Path:
        """脚本当前选中的 SRA profile 文件，原生来源直接运行它。"""

        _selected_id, selected_path = resolve_sra_profile(
            script_config,
            config_root=get_sra_app_data_dir() / "configs",
        )
        return selected_path

    def inspect(self, script_config: Any) -> HSRNativeControlSnapshot:
        raw_root = _script_path(script_config, "SRA")
        root = self._root(script_config)
        cli = root / "SRA-cli.exe"
        if not raw_root:
            import_reason = "请先设置 SRA 路径"
            direct_reason = "请先设置 SRA 路径"
        else:
            selected_profile = self.native_config_path(script_config)
            import_reason = ""
            direct_reason = ""
            if not selected_profile.is_file():
                # 原生来源直接运行这份文件，没有它就跑不了。
                import_reason = f"SRA 原生配置不存在：{selected_profile.stem}"
                direct_reason = (
                    f"SRA 原生配置不存在：{selected_profile}，请先在 SRA 中保存一次设置"
                )
            if not cli.is_file():
                direct_reason = f"SRA 路径中未找到 SRA-cli.exe：{cli}"
        return HSRNativeControlSnapshot(
            engine="SRA",
            import_ready=not import_reason,
            import_reason=import_reason,
            direct_run_ready=not direct_reason,
            direct_run_reason=direct_reason,
        )

    async def open_direct_session(
        self, *, script_config: Any, log
    ) -> SRADirectControlSession:
        root = self._root(script_config)
        executable = root / "SRA-cli.exe"
        if not executable.is_file():
            raise FileNotFoundError(f"SRA 路径中未找到 SRA-cli.exe：{executable}")

        # SRA 的 --inline run 本来就接任意 config 路径，直接指向用户在 SRA GUI
        # 里维护的 profile，不复制、不建临时目录。
        profile_path = self.native_config_path(script_config)
        if not profile_path.is_file():
            raise FileNotFoundError(
                f"SRA 原生配置不存在：{profile_path}，请先在 SRA 中保存一次设置"
            )
        log(
            f"SRA 将直接执行脚本当前的原生配置「{profile_path.stem}」"
            f"（{profile_path}）；MAS 只负责外部进程生命周期"
        )
        return SRADirectControlSession(executable, profile_path, log)


class M7ADirectControlSession:
    """一次三月七原生来源运行：以真实安装根目录启动，跑三月七 GUI 里的 config.yaml。"""

    def __init__(self, root: Path, log, script_config: Any = None) -> None:
        self._root = root
        self._log = log
        # 原生来源不写账号配置：云平台只靠环境变量钉（优先于 config.yaml）；客户端
        # 平台不钉云开关，按三月七自己的配置跑（见 configure_m7a_runner）。
        self._script_config = script_config
        self._runner: M7ARunner | None = None
        self._closed = False

    async def run(
        self, timeout_seconds: int, *, rotation: bool = False
    ) -> HSRRunResult:
        """``rotation`` 时以 ``main --account all`` 让三月七轮流运行它自己的全部账号。"""

        if rotation:
            self._log(
                "三月七已开启多账号，将由三月七轮流切换并运行全部参与轮流的账号"
                f"（main --account all，配置：{resolve_m7a_config_path(self._root)}）；"
                "MAS 只负责外部进程生命周期"
            )
        else:
            self._log(
                f"三月七将直接使用脚本当前的原生配置运行"
                f"（{resolve_m7a_config_path(self._root)}）；MAS 只负责外部进程生命周期"
            )
        self._runner = M7ARunner(self._root, log_callback=self._log)
        if self._script_config is not None:
            from .account_switch import configure_m7a_runner

            configure_m7a_runner(self._runner, self._script_config, direct=True)
        started_at = datetime.now().astimezone()
        result = await self._runner.run_task(
            "main",
            timeout=timeout_seconds,
            extra_args=M7A_ROTATION_ARGS if rotation else (),
            wait_for_exit=rotation,
        )
        if rotation:
            # 轮流时三月七整轮输出动辄上万字，已实时写进日志；结果只留各账号一句话。
            summary = summarize_m7a_rotation(self._root, started_at)
            returncode = int(getattr(result, "returncode", 0) or 0)
            if bool(getattr(result, "success", False)):
                return HSRRunResult(
                    status="completed",
                    summary=summary or "三月七多账号轮流执行完成",
                    returncode=returncode,
                )
            return HSRRunResult(
                status="failed",
                error=summary
                or "三月七多账号轮流执行失败（有账号未成功，详见三月七运行记录）",
                returncode=returncode,
            )
        return HSRRunResult.from_native(
            result,
            default_summary="三月七原生配置执行完成",
            default_error="三月七原生配置执行失败",
        )

    async def cancel(self) -> None:
        if self._runner is not None:
            await self._runner.terminate()

    async def close(self) -> None:
        if self._closed:
            return
        await self.cancel()
        self._closed = True


class M7ANativeControlProvider:
    engine: HSREngine = "M7A"

    def _root(self, script_config: Any) -> Path:
        return Path(_script_path(script_config, "M7A"))

    def native_config_path(self, script_config: Any) -> Path:
        """三月七当前数据目录的配置文件，原生来源直接运行它。"""

        return resolve_m7a_config_path(self._root(script_config))

    def inspect(self, script_config: Any) -> HSRNativeControlSnapshot:
        raw_root = _script_path(script_config, "M7A")
        root = self._root(script_config)
        executable = root / "March7th Assistant.exe"
        config_path = self.native_config_path(script_config)
        if not raw_root:
            import_reason = "请先设置三月七路径"
            direct_reason = "请先设置三月七路径"
        else:
            import_reason = ""
            direct_reason = ""
            if not config_path.is_file():
                # 原生来源直接运行这份文件，没有它就跑不了。
                import_reason = f"三月七原生配置不存在：{config_path}"
                direct_reason = (
                    f"三月七原生配置不存在：{config_path}，请先在三月七中保存一次设置"
                )
            if not executable.is_file():
                direct_reason = (
                    f"三月七路径中未找到 March7th Assistant.exe：{executable}"
                )
        return HSRNativeControlSnapshot(
            engine="M7A",
            import_ready=not import_reason,
            import_reason=import_reason,
            direct_run_ready=not direct_reason,
            direct_run_reason=direct_reason,
        )

    async def open_direct_session(
        self, *, script_config: Any, log
    ) -> M7ADirectControlSession:
        root = self._root(script_config)
        executable = root / "March7th Assistant.exe"
        if not executable.is_file():
            raise FileNotFoundError(
                f"三月七路径中未找到 March7th Assistant.exe：{executable}"
            )
        config_path = self.native_config_path(script_config)
        if not config_path.is_file():
            raise FileNotFoundError(
                f"三月七原生配置不存在：{config_path}，请先在三月七中保存一次设置"
            )
        return M7ADirectControlSession(root, log, script_config)


def native_provider(engine: str):
    normalized = str(engine or "").strip().upper()
    if normalized == "SRA":
        return SRANativeControlProvider()
    if normalized == "M7A":
        return M7ANativeControlProvider()
    raise ValueError(f"不支持的 HSR 原生引擎：{engine!r}")


__all__ = [
    "HSREngine",
    "HSRNativeControlSnapshot",
    "HSRPlanOwner",
    "HSRRunResult",
    "HSRUserControlSettings",
    "PHASE_TIMEOUT_CONFIG",
    "M7ADirectControlSession",
    "M7ANativeControlProvider",
    "SRADirectControlSession",
    "SRANativeControlProvider",
    "native_provider",
    "resolve_configured_engines",
    "resolve_phase_timeout_minutes",
    "resolve_plan",
    "resolve_plan_owner",
    "resolve_script_path",
    "resolve_user_control",
]
