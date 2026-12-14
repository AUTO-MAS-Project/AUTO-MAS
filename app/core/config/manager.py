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
import asyncio
import json
import os
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    List,
    Optional,
    cast,
)

import httpx
import truststore

from app.utils import environment as _utils_environment

# 仅用于类型标注的顶层依赖移到 TYPE_CHECKING，避免启动导入开销
if TYPE_CHECKING:
    import uvicorn

    from app.config import ConfigEntry
    from app.utils.common.config import restore as _utils_config_restore

from app.config import (
    ConfigCollection,
    ConfigEntry,
    config_manager,
)
from app.core.business_readiness import business_stage
from app.core.config.upgrade import (
    adapter_package,
    install_adapter_plugin,
    upgrade_data,
)
from app.models.config import (
    CLASS_BOOK,
    PLAN_BOOK,
    EmulatorConfig,
    GameSignAccountGroup,
    GeneralConfig,
    GeneralUserConfig,
    GlobalConfig,
    PlanConfigType,
    PlanEntry,
    QueueConfig,
    QueueItem,
    ScriptConfigCollection,
    ScriptConfigType,
    ScriptEntry,
    TimeSet,
    UniversalPlanConfig,
    UserConfigType,
    UserEntry,
    Webhook,
)
from app.models.schema import PlanComboxConsumer, ScriptStatusOverviewItem
from app.models.script_access import entry_name, script_users
from app.models.script_contracts import ScriptConfigHandler
from app.utils import constants as _utils_constants
from app.utils import get_logger, is_supervised
from app.utils import io as _utils_io
from app.utils.common.startup_timing import startup_stage
from app.utils.remote_origin import ensure_remote_target_allowed

DEFAULT_GAME_PLUGIN_INSTALL_TIMEOUT = 90

# 各专项失败诊断目录里参与保留期清理的文件后缀（诊断日志与截图）；
# 不在集合内的文件（如未来的标记/锁文件）不被自动清理触碰
DIAGNOSTIC_FILE_SUFFIXES = frozenset({".log", ".png", ".jpg"})
# 失败截图后缀（旧专项存量 PNG 与现行 JPEG 同口径）
DIAGNOSTIC_SCREENSHOT_SUFFIXES = frozenset({".png", ".jpg"})
# 单个诊断目录的失败截图总量上限，超出后按时间从旧到新回收；
# 每目录独立结算，一个专项的截图风暴不会挤掉其他专项的证据
DIAGNOSTIC_SCREENSHOT_MAX_BYTES = 10 * 1024 * 1024
# 诊断文件的统一保留天数：诊断文件不是用户数据，用固定保留期兜住无界
# 累积，不跟随历史记录保留时间设置
DIAGNOSTIC_RETENTION_DAYS = 15

#: 本进程启动时刻；启动清理只碰比它更早的半成品。MFW 项目更新插件 0.1.0 直接读它，别改名。
_PROCESS_STARTED_AT = time.time()

logger = get_logger("配置管理")

GAME_SIGN_RESULT_FILENAME = "GameSignResult.json"


def _load_game_sign_result_snapshot(path: Path, *, result_date: str) -> dict[str, Any]:
    """读取当天的游戏社区结果快照。"""

    if not path.exists():
        return {}

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"读取游戏社区结果快照失败: {e}")
        return {}

    if not isinstance(payload, dict) or payload.get("date") != result_date:
        return {}

    result = payload.get("result")
    if not isinstance(result, dict):
        logger.warning("游戏社区结果快照格式无效，已忽略")
        return {}
    return result


def _save_game_sign_result_snapshot(
    path: Path | None, result: dict[str, Any], *, result_date: str
) -> None:
    """原子保存游戏社区结果快照（走 ``app.utils.common.io.write_file``）。"""

    if path is None:
        return

    try:
        _utils_io.write_file(path, {"date": result_date, "result": result})
    except (OSError, TypeError, ValueError) as e:
        logger.warning(f"保存游戏社区结果快照失败: {e}")


_PROXY_URL_SCHEMES = ("http://", "https://", "socks5://", "socks5h://", "socks4://")


def normalize_proxy_address(raw: str | None) -> str | None:
    """把 ``Update.ProxyAddress`` 规范成带协议的代理地址字符串。

    去首尾空白，空 → ``None``；没有协议前缀时补 ``http://``；``user:pw@`` 原样保留
    ——这是要写进子进程 ``HTTP_PROXY`` 的字符串，不是 ``httpx.Proxy``（后者会把
    userinfo 剥到 ``.auth``，``str(proxy.url)`` 会丢凭据）。
    """

    text = str(raw or "").strip()
    if not text:
        return None
    if not text.lower().startswith(_PROXY_URL_SCHEMES):
        text = f"http://{text}"
    return text


def _script_config_access(entry_type: type):
    """配置写入期间借用所属插件的既有调用门。"""
    if not issubclass(entry_type, ScriptEntry):
        return nullcontext()
    from app.core import Plugin

    for uid, decl in Plugin.script_types.items():
        if decl.script_type is entry_type:
            gate = Plugin._calls.get(uid)
            if gate is not None:
                return gate.active_call()
            break
    return nullcontext()


async def _update_config_entry(entry: ConfigEntry, data: dict[str, Any]) -> None:
    """按目标类型解析更新输入，任一字段热校验失败时撤回整次编辑。"""
    updated = type(entry).model_validate(data)
    if isinstance(entry, UserEntry) and type(entry).update is not UserEntry.update:
        # 覆写账号更新的专项自行包裹提交，文件读取等异步准备可在事务外执行。
        await entry.update(cast(UserEntry, updated))
        return
    async with config_manager.transaction():
        await entry.update(updated)


class QueueNotFoundError(LookupError):
    """查询的调度队列已不存在。"""


class QueueItemNotFoundError(LookupError):
    """查询的队列项已不存在。"""


class AppConfig:
    VERSION = "v5.10.0-beta.1"

    def __init__(self) -> None:
        # Runtime 的用户目录与源码目录分离：资源随源码更新，用户文件留在工作目录。
        """确定源码资源与用户数据路径，读取版本信息并建立业务配置集合及应用级并发锁。"""
        self.work_path = Path.cwd()
        self.temp_path = self.work_path / "temp"
        self.source_path = Path(__file__).resolve().parents[3]
        self.resource_path = self.source_path / "res"
        self.config_path = self.work_path / "config"
        self.data_path = self.work_path / "data"
        self.debug_path = self.work_path / "debug"
        self.history_path = self.work_path / "history"
        self.script_path = self.work_path / "script"
        self.plugins_path = self.work_path / "plugins"
        self.install_path = (
            Path(sys.executable).parent
            if getattr(sys, "frozen", False)
            else self.work_path
        )

        # [兼容旧专项] 存量配置回调索引；专项插件化后由配置自身处理，随旧入口一并移除。
        self._script_config_handlers: dict[
            type[ConfigEntry], ScriptConfigHandler | None
        ] = {}
        self._restore_pool_resolver: (
            Callable[["ConfigEntry"], list["_utils_config_restore.ConfigRestorePool"]]
            | None
        ) = None
        # 不同托管也可能指向同一脚本目录，失败回滚不能覆盖另一份已恢复的文件。
        self._backup_restore_lock = asyncio.Lock()

        logger.info("")
        logger.info("===================================")
        logger.info("AUTO-MAS 后端应用程序")
        logger.info(f"版本号:  {self.VERSION}")
        logger.info(f"工作目录:  {self.work_path}")
        logger.info("===================================")

        self.log_path = self.debug_path / "app.log"
        self.database_path = self.data_path / "data.db"
        # 检查目录
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.mkdir(parents=True, exist_ok=True)

        # 所有集合先登记，随后按引用依赖激活；迁移完成前不登记持久化根。
        self.setting = GlobalConfig.build()
        from app.models.config import (
            GameEntry,
            PluginMeta,
            PluginRecord,
            PluginRegistryCollection,
        )

        self.plugin_registry = PluginRegistryCollection.build(
            [PluginRecord],
            name="plugin_registry",
            file=self.config_path / "plugin_registry.yaml",
        )
        self.plugin_catalog = ConfigCollection[PluginMeta].build(
            [PluginMeta],
            name="plugin_catalog",
            file=self.config_path / "plugin_catalog.yaml",
        )
        self.GameConfig = ConfigCollection[GameEntry].build(
            [GameEntry],
            name="games",
            file=self.config_path / "games.yaml",
        )
        self._legacy_emulators = ConfigCollection[EmulatorConfig].build(
            [EmulatorConfig]
        )
        self.PlanConfig = ConfigCollection[PlanConfigType].build(
            [item["config_class"] for item in PLAN_BOOK.values()],
            name="PlanConfig",
        )
        self.ScriptConfig = ScriptConfigCollection.build(
            list(CLASS_BOOK.values()), name="ScriptConfig"
        )
        self.QueueConfig = ConfigCollection[QueueConfig].build(
            [QueueConfig], name="QueueConfig"
        )
        from app.models.config import ToolsConfig

        self.ToolsConfig = ToolsConfig.build()
        self.startup_notices = self.setting.startup_notices
        self._config_nodes: dict[str, ConfigEntry | ConfigCollection] = {
            "setting": self.setting,
            "EmulatorConfig": self._legacy_emulators,
            "PlanConfig": self.PlanConfig,
            "ScriptConfig": self.ScriptConfig,
            "QueueConfig": self.QueueConfig,
            "ToolsConfig": self.ToolsConfig,
            "GameSignAccounts": self.ToolsConfig.GameSign_Accounts,
        }
        # ACTIVE 也可能是部分激活的结果；只有加载成功返回后才允许按引用回收。
        self._script_configs_loaded = False
        for model in (
            *CLASS_BOOK.values(),
            QueueItem,
        ):
            related_config = getattr(model, "related_config", None)
            if related_config is not None:
                related_config.update(
                    {
                        "EmulatorConfig": self._legacy_emulators,
                        "PlanConfig": self.PlanConfig,
                        "ScriptConfig": self.ScriptConfig,
                    }
                )

        # Git 仓库延迟初始化，避免启动时导入 GitPython
        self._repo: Any = None
        self._repo_initialized = False

        self.server: Optional["uvicorn.Server"] = None
        self.temp_task: List[asyncio.Task] = []
        self._game_sign_result_date = ""
        self._community_account_add_lock = asyncio.Lock()

        self._inject_truststore()

    @staticmethod
    def _inject_truststore() -> None:
        """等效 truststore.inject_into_ssl()，但避免其内部导入 requests (约 460ms)。

        requests 未加载时无需 patch：注入后再导入的 requests 会基于
        已替换的 ssl.SSLContext 创建预加载上下文，效果一致。
        """
        import ssl

        ssl.SSLContext = truststore.SSLContext  # type: ignore[misc]
        try:
            import urllib3.util.ssl_ as urllib3_ssl

            urllib3_ssl.SSLContext = truststore.SSLContext  # type: ignore[assignment]
        except ImportError:
            pass
        requests_adapters = sys.modules.get("requests.adapters")
        if requests_adapters is not None and (
            getattr(requests_adapters, "_preloaded_ssl_context", None) is not None
        ):
            setattr(
                requests_adapters,
                "_preloaded_ssl_context",
                truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
            )

        # 缓存 SSL 上下文：httpx 为每个 AsyncClient 都调用 create_default_context()，
        # truststore 场景下会全量加载 Windows 证书库（实测一次 5~15s，且发生在
        # 事件循环上时冻结全部请求）。按参数缓存后全程只加载一次，
        # 首次加载由启动预热线程完成，见 main.py。
        _original_create_default_context: Any = ssl.create_default_context
        _ssl_context_cache: dict[tuple, Any] = {}

        def _cached_create_default_context(
            *args: object, **kwargs: object
        ) -> ssl.SSLContext:
            key = (args, tuple(sorted(kwargs.items())))
            context = _ssl_context_cache.get(key)
            if context is None:
                context = _original_create_default_context(*args, **kwargs)
                _ssl_context_cache[key] = context
            return context

        ssl.create_default_context = _cached_create_default_context

    def _get_repo(self) -> Any:
        """惰性初始化 Git 仓库，避免启动时导入 GitPython。"""
        if not self._repo_initialized:
            self._repo_initialized = True
            if (self.work_path / "environment/git/bin/git.exe").exists():
                os.environ["GIT_PYTHON_GIT_EXECUTABLE"] = str(
                    self.work_path / "environment/git/bin/git.exe"
                )
            try:
                from git import Repo

                # .git 随源码走：受 AUTO-MAS-Runtime 监督时源码在 <app-root>/repo/，
                # 工作目录（app-root）下没有仓库，不能再按 Path.cwd() 打开
                self._repo = Repo(self.source_path)
            except Exception as e:
                logger.warning(f"Git仓库初始化失败: {e}")
                self._repo = None
        return self._repo

    async def init_config(self, *, prepare_plugins=None) -> None:
        """初始化配置管理"""

        from app.core.plugin.required import managed_plugin_environment

        # check_data 创建数据版本库，后续启动沿用该库，不再尝试安装默认插件。
        # 受管环境的预置插件由 Runtime 批次换入，业务进程不自行下载。
        first_start = (
            prepare_plugins is not None
            and not self.database_path.exists()
            and not any(self.config_path.iterdir())
            and not managed_plugin_environment()
        )
        # 插件准备在 check_data 内层记为 plugin_load；数据版本、迁移、激活与落盘归
        # config_migration。之后的自启、防休眠等系统设置失败归 business_start。
        with (
            startup_stage("后端/配置/数据检查与加载"),
            business_stage("config_migration"),
        ):
            await self.check_data(prepare_plugins=prepare_plugins)
        if first_start:
            from app.core.config.upgrade import default_game_plugins

            with startup_stage("后端/配置/首次安装游戏管理插件"):
                try:
                    async with asyncio.timeout(DEFAULT_GAME_PLUGIN_INSTALL_TIMEOUT):
                        for name, package in default_game_plugins():
                            try:
                                await install_adapter_plugin(name, package)
                            except Exception as error:
                                logger.opt(exception=True).warning(
                                    f"首次安装游戏管理插件 {package} 失败：{error}"
                                )
                except TimeoutError:
                    logger.warning("首次安装游戏管理插件超时，可在插件市场手动安装")
        # 游戏社区：恢复当天的结果快照，跨日结果不继续展示
        with startup_stage("后端/配置/签到结果恢复"):
            today = datetime.now(tz=_utils_constants.UTC8).strftime("%Y-%m-%d")
            self.ToolsConfig._game_sign_result_data = _load_game_sign_result_snapshot(
                self.config_path / GAME_SIGN_RESULT_FILENAME,
                result_date=today,
            )
            self._game_sign_result_date = today

        with startup_stage("后端/配置/系统服务导入"):
            from app.services import telemetry as _service_telemetry
            from app.utils import power, startup

        async def set_self_start(enabled: bool) -> None:
            if _utils_environment.is_development_environment():
                return
            if startup.supported:
                await startup.set_enabled(
                    enabled,
                    executable=self.work_path / "AUTO-MAS.exe",
                    name="AUTO-MAS_AutoStart",
                    description="AUTO-MAS自启动服务",
                    arguments="--auto-start",
                )

        async def set_sleep_prevention(enabled: bool) -> None:
            if power.supported:
                await power.set_sleep_prevention(enabled)

        async def on_self_start(sender, event):
            await set_self_start(event.value)

        async def on_allow_sleep(sender, event):
            await set_sleep_prevention(event.value)

        def on_telemetry(sender, event):
            _service_telemetry.set_telemetry_enabled(event.value)

        async def on_block_ad(sender, event):
            from app.core import GameManager

            await GameManager.apply_block_ad(event.value)

        async def on_video_limit(sender, event):
            from app.core import History

            try:
                report = await History.set_video_limit(
                    limit_bytes=event.value * 1024 * 1024
                )
                for issue in report.errors:
                    logger.warning(f"历史视频容量维护失败：{issue.message}")
            except Exception as error:
                logger.opt(exception=True).warning(f"历史视频容量维护失败：{error}")

        # connect 默认弱引用，配置管理器持有回调直至应用退出。
        self._config_receivers = (
            on_self_start,
            on_allow_sleep,
            on_telemetry,
            on_block_ad,
            on_video_limit,
        )
        self.setting.connect(
            on_self_start, phase="runtime", group="Start", field="IfSelfStart"
        )
        self.setting.connect(
            on_allow_sleep, phase="runtime", group="Function", field="IfAllowSleep"
        )
        self.setting.connect(
            on_telemetry, phase="runtime", group="Function", field="IfEnableTelemetry"
        )
        self.setting.connect(
            on_block_ad, phase="runtime", group="Function", field="IfBlockAd"
        )
        self.setting.connect(
            on_video_limit,
            phase="runtime",
            group="Replay",
            field="VideoStorageLimitMiB",
        )

        with startup_stage("后端/配置/社区订阅绑定"):
            from app.core import Community

            Community.connect_community_activity_cache(
                self.ToolsConfig, setting=self.setting
            )
        # 注册自启动会读写注册表, 不阻塞初始化; 持有引用避免被 GC 且异常不被静默吞掉
        self_start_task = asyncio.create_task(
            set_self_start(self.setting.Start.IfSelfStart)
        )
        self.temp_task.append(self_start_task)

        def _self_start_done(t: asyncio.Task) -> None:
            if t in self.temp_task:
                self.temp_task.remove(t)
            if not t.cancelled() and t.exception() is not None:
                logger.warning(f"设置开机自启动失败: {t.exception()}")

        self_start_task.add_done_callback(_self_start_done)
        with startup_stage("后端/配置/系统休眠设置"):
            await set_sleep_prevention(self.setting.Function.IfAllowSleep)
        _service_telemetry.set_telemetry_enabled(
            self.setting.Function.IfEnableTelemetry
        )

        self.loop = asyncio.get_running_loop()

        logger.info("程序初始化完成")

    async def check_data(self, *, prepare_plugins=None) -> None:
        """统一执行数据升级并加载当前配置。"""
        await upgrade_data(self, prepare_plugins=prepare_plugins)

    async def get_git_version(self) -> tuple[bool, str, str]:
        """获取Git版本信息，如果Git不可用则返回默认值。

        受 AUTO-MAS-Runtime 监督时后端不是更新主体：更新由 Runtime 整体替换
        repo/ 完成、不在旧仓库上 fetch，比对远端分支判定“需要更新”没有意义，
        一律视为最新。managed 模式直接回显 Runtime 从校验过的仓库注入的 HEAD，
        不依赖 Runtime 布局里并不存在的 git 命令行；development 模式无注入
        身份，仍从源码目录读取 Git 信息用于展示。
        """

        supervised = is_supervised()
        expected_commit = os.getenv("AUTO_MAS_EXPECTED_COMMIT", "")
        if supervised and expected_commit:
            return True, expected_commit, "unknown"

        def _get_git_info():

            repo = self._get_repo()
            if repo is None:
                logger.warning("Git仓库不可用，返回默认版本信息")
                return False, "unknown", "unknown"

            # 获取当前 commit
            current_commit = repo.head.commit
            # 获取 commit 哈希
            commit_hash = current_commit.hexsha
            # 获取 commit 时间
            commit_time = datetime.fromtimestamp(current_commit.committed_date)

            # 检查是否为最新 commit
            try:
                # 仅比对本地已缓存的远程引用，不在请求路径上调用 origin.fetch()。
                # fetch 是联网操作（弱网/VPN 下耗时 5~15s），以同步 GitPython 子进程
                # 形式执行会阻塞事件循环，期间所有请求排队无响应；远程引用由
                # 版本更新等流程自行维护，此处只读本地。
                remote_commit = repo.commit(f"origin/{repo.active_branch.name}")
                is_latest = bool(current_commit.hexsha == remote_commit.hexsha)
            except Exception as e:
                logger.warning(f"无法获取远程分支信息: {e}")
                is_latest = False

            return is_latest, commit_hash, commit_time.strftime("%Y-%m-%d %H:%M:%S")

        # 在线程池中执行 Git 操作
        is_latest, commit_hash, commit_time = await self.loop.run_in_executor(
            None, _get_git_info
        )
        return is_latest or supervised, commit_hash, commit_time

    @property
    def script_classes(self):
        """合并内置专项与当前启用插件的脚本类型，作为 CRUD 和展示的唯一目录。"""
        from app.core.plugin import Plugin

        return {**CLASS_BOOK, **Plugin.script_classes()}

    async def add_script(
        self,
        script: str,
        script_id: str | None = None,
        *,
        payload: dict[str, Any] | None = None,
    ) -> tuple[uuid.UUID, ScriptConfigType]:
        """添加托管配置"""

        logger.info(f"添加托管配置: {script}, 从 {script_id} 复制")

        if script not in self.script_classes and (
            package := adapter_package(f"{script}Config")
        ):
            # 改由插件提供的类型，插件没装上或没启用时说清楚该装哪个包，不只回一个 KeyError。
            raise ValueError(
                f"{script} 托管由插件提供，插件还没装上或没启用：请在插件中心安装并启用 {package}"
            )
        entry_type = self.script_classes[script]
        source_uid = uuid.UUID(script_id) if script_id is not None else None
        with _script_config_access(entry_type):
            async with config_manager.transaction():
                if source_uid is not None:
                    source = self.ScriptConfig[source_uid]
                    if not isinstance(source, entry_type):
                        raise TypeError(f"托管配置类型不匹配: {script_id} {script}")
                    payload = source.model_dump(context={"audience": "persist"})
                    if isinstance(source, GeneralConfig):
                        # 日配置属于原脚本和原用户，复制托管后先沿用固定配置。
                        for user in payload["UserData"]["data"].values():
                            user.setdefault("Info", {})["PlanMode"] = "Fixed"
                uid = self.ScriptConfig.add(
                    entry_type,
                    payload=payload,
                    regenerate_uuids=source_uid is not None,
                    source_uid=source_uid,
                )
                await self.ScriptConfig.commit()
                entry = self.ScriptConfig[uid]
        return uid, entry

    async def get_script(self, script_id: str | None) -> tuple[list, dict]:
        """获取托管配置"""

        logger.info(f"获取托管配置: {script_id}")

        if script_id is None:
            # 获取所有托管配置
            data = self.ScriptConfig.model_dump(context={"audience": "api"})
        else:
            # 获取指定脚本配置
            entry = self.ScriptConfig[uuid.UUID(script_id)]
            return (
                [{"uid": str(entry.uid), "type": type(entry).__name__}],
                {str(entry.uid): entry.model_dump(context={"audience": "api"})},
            )

        index = data["order"]
        return list(index), data["data"]

    async def update_script_settings(
        self, script_id: str, data: Dict[str, Dict[str, Any]]
    ) -> str | None:
        """编辑保存复用配置字段校验及信号，按原有锁和提交规则更新。"""
        await self.update_script(script_id, data)
        return None

    async def create_data_backup(self) -> Path:
        """导出当前配置与历史的一致快照后生成整包备份。"""
        from app.core.config.backup import create_data_backup

        return await create_data_backup()

    async def update_script(
        self, script_id: str, data: Dict[str, Dict[str, Any]]
    ) -> None:
        """更新托管配置"""

        logger.info(f"更新托管配置: {script_id}")

        uid = uuid.UUID(script_id)

        if self.ScriptConfig[uid].is_locked:
            raise RuntimeError(f"托管 {script_id} 正在运行, 无法更新配置项")

        entry = self.ScriptConfig[uid]
        with _script_config_access(type(entry)):
            await _update_config_entry(entry, data)

    async def del_script(self, script_id: str) -> None:
        """删除托管与队列引用；托管集合信号处理目录。"""
        logger.info(f"删除托管配置: {script_id}")
        uid = uuid.UUID(script_id)
        script = self.ScriptConfig[uid]
        if script.is_locked:
            raise RuntimeError(f"托管 {script_id} 正在运行, 无法删除")

        with _script_config_access(type(script)):
            async with config_manager.transaction():
                for queue in self.QueueConfig.values():
                    for key, value in list(queue.QueueItem.items()):
                        if value.Info.ScriptId == uid:
                            queue.QueueItem.remove(key)
                            await queue.QueueItem.commit()
                self.ScriptConfig.remove(uid)
                await self.ScriptConfig.commit()

                config_manager.on_commit(
                    partial(self._remove_desktop_session_target, uid)
                )

    async def reorder_script(self, index_list: list[str]) -> None:
        """重新排序托管"""

        logger.info(f"重新排序托管: {index_list}")

        self.ScriptConfig.set_order(list(map(uuid.UUID, index_list)))
        await self.ScriptConfig.commit()

    async def get_user(
        self, script_id: str, user_id: Optional[str]
    ) -> tuple[list, dict]:
        """获取账号配置"""

        logger.info(f"获取账号配置: {script_id} - {user_id}")

        uid = uuid.UUID(script_id)

        script_config = self.ScriptConfig[uid]
        if user_id is None:
            # 获取全部账号配置
            data = script_users(script_config).model_dump(context={"audience": "api"})
        else:
            # 获取指定账号配置
            entry = script_users(script_config)[uuid.UUID(user_id)]
            return (
                [{"uid": str(entry.uid), "type": type(entry).__name__}],
                {str(entry.uid): entry.model_dump(context={"audience": "api"})},
            )

        index = data["order"]
        return list(index), data["data"]

    def _native_user_defaults(self, script: ConfigEntry) -> dict[str, Any] | None:
        """返回常规建号的初始来源，不修改配置模型的存量缺省值。"""
        if isinstance(script, GeneralConfig):
            return {"Info": {"Base": _utils_constants.BASE_NATIVE}}

        if isinstance(script, ScriptEntry):
            from app.core import Plugin

            decl = Plugin.script_decl(script)
            if decl is not None and decl.new_user_defaults is not None:
                return decl.new_user_defaults()

        # 没有自行声明默认值的插件，仅对名单内的专项保留原生配置默认值。
        plugin_defaults = isinstance(script, ScriptEntry) and type(script) in (
            self.script_classes.get("MAA"),
            self.script_classes.get("Whimbox"),
            self.script_classes.get("SRC"),
            self.script_classes.get("BetterGI"),
            self.script_classes.get("MaaEnd"),
            self.script_classes.get("OkNte"),
        )
        if not plugin_defaults:
            return None

        return {"Info": {"Base": _utils_constants.BASE_NATIVE, "IfQuickConfig": False}}

    async def add_user(
        self,
        script_id: str,
        *,
        payload: dict[str, Any] | None = None,
        native_defaults: bool = False,
        first_only: bool = False,
    ) -> tuple[
        uuid.UUID,
        UserEntry | GeneralUserConfig,
    ]:
        """添加账号配置"""

        logger.info(f"{script_id} 添加账号配置")

        script_config = self.ScriptConfig[uuid.UUID(script_id)]
        with _script_config_access(type(script_config)):
            async with config_manager.transaction():
                users = script_users(script_config)
                if first_only and (existing := next(users.items(), None)) is not None:
                    return existing

                if isinstance(script_config, ScriptEntry):
                    # 插件用户集合在类型声明时已收窄，不再通过另一份处理器登记账号类。
                    user_class = next(iter(script_config.users.entry_types.values()))
                else:
                    handler = self._get_script_config_handler(script_config)
                    user_class = (
                        handler.user_config_class if handler is not None else None
                    )
                if user_class is None:
                    raise TypeError(f"不支持的托管配置类型: {type(script_config)}")

                if native_defaults and payload is None:
                    payload = self._native_user_defaults(script_config)
                uid = users.add(user_class, payload=payload)
                await users.commit()
                config = users[uid]
        return uid, config

    async def flush(self) -> None:
        """等待已提交配置落盘，供注入的专项服务使用。"""
        await config_manager.flush()

    # ════════════ 配置恢复（宿主注入池解析，门面绑定上下文） ════════════

    def set_restore_pool_resolver(
        self,
        resolver: Callable[
            ["ConfigEntry"], list["_utils_config_restore.ConfigRestorePool"]
        ],
    ) -> None:
        """[兼容旧专项] 装配旧专项恢复池解析函数；插件自行提供恢复接口。"""

        self._restore_pool_resolver = resolver

    @contextmanager
    def _using_restore_service(
        self, script_id: str, user_id: str | None, target: str, *, force: bool = False
    ) -> Iterator["_utils_config_restore.ConfigRestoreService"]:
        """[兼容旧专项] 通过原有解析函数取得恢复池并构建运行时服务。

        专项只声明池表（普通函数，显式收 :class:`RestoreContext`），由宿主
        负责选择。``force`` 随上下文下发，供专项池的恢复函数读取
        （当前仅 ZzzOd 消费）。
        """

        from app.utils.common.config import restore as _utils_config_restore

        script_config = self.ScriptConfig[uuid.UUID(script_id)]
        scope: AbstractContextManager[Sequence[_utils_config_restore.ConfigRestorePool]]
        if isinstance(script_config, ScriptEntry):
            from app.core import Plugin

            scope = Plugin.use_script_restore_pools(script_config)
        else:
            if self._restore_pool_resolver is None:
                raise RuntimeError("配置恢复未初始化：请先由宿主装配恢复池解析函数")
            scope = nullcontext(self._restore_pool_resolver(script_config))
        with scope as pools:
            pool = next((pool for pool in pools if pool.key == target), None)
            if pool is None:
                raise ValueError(f"不支持的恢复目标: {target}")
            if user_id is None:
                if pool.editor_scope != "script":
                    raise ValueError(f"恢复目标 {target} 需要 userId")
            elif user_id not in script_users(script_config):
                raise ValueError(f"账号 {user_id} 不属于托管 {script_id}")
            yield _utils_config_restore.build_restore_service(
                _utils_config_restore.RestoreContext(
                    config=self,
                    script_config=script_config,
                    script_id=script_id,
                    user_id=user_id,
                    force=force,
                ),
                list(pools),
            )

    async def list_config_backups(
        self, script_id: str, user_id: str | None, target: str
    ) -> dict:
        """列出配置备份（时间倒序，每项带 base 来源标注）与当前 base 来源。

        返回 ``{"items": [{"time", "base"}], "base": 当前来源或 None}``；
        当前来源只在三态池返回（前端据此比对是否需要跨来源提示）。
        target 取值由专项池定义。
        """

        with self._using_restore_service(script_id, user_id, target) as service:
            return {
                "items": await service.list(target),
                "base": await service.current_base(target),
            }

    async def ensure_config_backup(
        self, script_id: str, user_id: str | None, target: str
    ) -> dict:
        """按需归档目标池当前配置（指纹去重，无变化自动跳过）。

        编辑界面三时机的统一入口：进入/退出编辑页（前端触发）、运行前
        （各专项任务流程调用专项归档函数，不经本方法）。
        """

        with self._using_restore_service(script_id, user_id, target) as service:
            return await service.ensure(target)

    async def restore_config_backup(
        self,
        script_id: str,
        user_id: str | None,
        ts: str,
        target: str,
        *,
        force: bool = False,
    ) -> dict:
        """把指定备份恢复到目标位置（恢复前存底、跨来源切换由服务层自理）。

        恢复是覆盖性写配置操作：托管锁着（任务/配置会话运行中）时拒绝，
        否则 mas 池「先换目录再回填 UserData」会在 update 处撞锁，留下
        目录已换、字段未回填的半恢复现场。

        ``force`` 随上下文下发到专项池恢复函数（当前仅 ZzzOd 消费：跳过
        注册表依赖步骤——恢复前存底 / 占用守卫），其余专项忽略。源配置
        损坏（``ConfigCorruptedError``）原样抛出，API 层转 409 交前端二次
        确认。
        """

        async with self._backup_restore_lock:
            with self._using_restore_service(
                script_id, user_id, target, force=force
            ) as service:
                if self.ScriptConfig[script_id].is_locked:
                    raise RuntimeError(f"托管 {script_id} 正在运行, 无法恢复配置")
                await service.restore(target, ts)
        return {"target": target}

    async def get_config_backup_preview(
        self, script_id: str, user_id: str | None, ts: str, target: str
    ) -> dict:
        """读取指定备份的配置摘要（纯读不恢复）；载荷结构由专项定义。"""

        with self._using_restore_service(script_id, user_id, target) as service:
            payload = await service.preview(target, ts)
        return {"time": ts, "target": target, "data": payload}

    async def get_config_backup_file(
        self, script_id: str, user_id: str | None, ts: str, target: str, path: str
    ) -> dict:
        """只读读取指定备份内一个文本文件（预览「查看原始文件」用）。

        路径限归档内相对路径（防穿越）、大小受限（1 MiB），由
        ``config_archive.read_backup_text`` 与专项池函数保证。
        """

        with self._using_restore_service(script_id, user_id, target) as service:
            content = await service.read_backup_file(target, ts, path)
        return {"time": ts, "target": target, **content}

    async def update_user(
        self,
        script_id: str,
        user_id: str,
        data: Dict[str, Dict[str, Any]],
        *,
        precondition: Callable[[], bool] | None = None,
    ) -> bool:
        """更新账号配置，返回是否写入

        ``precondition``：预处理（特调整理、密码加密等，要让出事件循环）做完、真正写入
        之前再判一次，不成立就不写。判断与写入之间不让出，期间插不进别的写入。
        """

        logger.info(f"{script_id} 更新账号配置: {user_id}")

        script_uid = uuid.UUID(script_id)
        user_uid = uuid.UUID(user_id)
        script_config = self.ScriptConfig[script_uid]
        user_config = script_users(script_config)[user_uid]

        with _script_config_access(type(script_config)):
            if isinstance(user_config, UserEntry) and precondition is None:
                await _update_config_entry(user_config, data)
                return True
            async with config_manager.execution_gate():
                if precondition is not None and not precondition():
                    return False
                if isinstance(script_config, GeneralConfig):
                    plan_id = (data.get("Info") or {}).get("PlanMode", "Fixed")
                    if plan_id != "Fixed":
                        from app.core.config.universal_plan import plan_directory

                        plan_directory(
                            data_path=self.data_path,
                            plan=cast(
                                UniversalPlanConfig,
                                self.PlanConfig[uuid.UUID(str(plan_id))],
                            ),
                            script_id=script_id,
                            user_id=user_id,
                        )
                await _update_config_entry(user_config, data)
        return True

    def bind_script_config_handler(
        self, entry_type: type[ConfigEntry], handler: ScriptConfigHandler | None
    ) -> None:
        """[兼容旧专项] 绑定存量配置回调，待插件配置能力接管后移除。

        新插件通过配置类型、信号及自身任务实现业务，不新增此兼容绑定。
        """
        if entry_type in self._script_config_handlers:
            raise ValueError(f"重复的配置处理器登记: {entry_type.__name__}")
        self._script_config_handlers[entry_type] = handler

    def _get_script_config_handler(
        self, script: ConfigEntry
    ) -> ScriptConfigHandler | None:
        """查找旧专项登记的配置回调。"""
        if isinstance(script, ScriptEntry):
            return None
        # 按确切类型查：子类不因父类登记过就拿到父类的回调（M9A、MSS 各自登记）。
        entry_type = type(script)
        if entry_type in self._script_config_handlers:
            return self._script_config_handlers[entry_type]
        raise RuntimeError(f"专项配置处理器未登记: {type(script).__name__}")

    def script_supports_mod_avd(self, script: ConfigEntry) -> bool:
        """[兼容旧专项] 读取旧设备表单的能力标记；插件由自身配置和任务校验设备。"""
        if isinstance(script, ScriptEntry):
            from app.core import Plugin

            return next(
                d.supports_mod_avd
                for d in Plugin.script_types.values()
                if type(script) is d.script_type
            )
        handler = self._get_script_config_handler(script)
        return handler is not None and handler.supports_mod_avd

    async def _remove_desktop_session_target(self, uid: uuid.UUID) -> None:
        """删除托管或队列后尽力从两份桌面分身清单移除；失败只记日志，不影响删除。"""
        try:
            key = str(uid)
            group = self.setting.DesktopSession
            changes = {
                name: [t for t in getattr(group, name) if t != key]
                for name in ("Targets", "StartOnOpen")
                if key in getattr(group, name)
            }
            if not changes:
                return
            await self.setting.update(
                GlobalConfig.model_validate({"DesktopSession": changes}),
                check_visibility=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"从桌面分身清单移除 {uid} 失败: {type(exc).__name__}: {exc}"
            )

    async def del_user(self, script_id: str, user_id: str) -> None:
        """删除账号配置"""

        logger.info(f"{script_id} 删除账号配置: {user_id}")

        script_uid = uuid.UUID(script_id)
        user_uid = uuid.UUID(user_id)
        script_config = self.ScriptConfig[script_uid]

        users = script_users(script_config)

        with _script_config_access(type(script_config)):
            async with config_manager.transaction():
                users.remove(user_uid)
                await users.commit()

    async def get_user_config_dir(self, script_id: str, user_id: str) -> Path:
        """获取专项声明的生效配置目录，未声明时沿用账号数据目录。"""

        logger.info(f"{script_id} 获取账号配置目录: {user_id}")

        script_uid = uuid.UUID(script_id)
        user_uid = uuid.UUID(user_id)
        script_config = self.ScriptConfig[script_uid]
        if user_uid not in script_users(script_config):
            raise ValueError("账号不存在")

        user_config_dir = self.data_path / f"{script_id}/{user_id}"
        handler = self._get_script_config_handler(script_config)
        user = script_users(script_config)[user_uid]
        if isinstance(user, UserEntry):
            directory = user.info.config_path
            if not directory:
                raise ValueError("账号尚未提供可用的配置目录")
            user_config_dir = Path(directory)
        elif handler is not None and handler.user_config_directory is not None:
            user_config_dir = handler.user_config_directory(
                script_config,
                script_users(script_config)[user_uid],
                data_path=self.data_path,
            )
        user_config_dir.mkdir(parents=True, exist_ok=True)

        return user_config_dir

    async def reorder_user(self, script_id: str, index_list: list[str]) -> None:
        """重新排序账号"""

        logger.info(f"{script_id} 重新排序账号: {index_list}")

        script_uid = uuid.UUID(script_id)

        script_users(self.ScriptConfig[script_uid]).set_order(
            list(map(uuid.UUID, index_list))
        )
        await script_users(self.ScriptConfig[script_uid]).commit()

    async def add_plan(
        self,
        script: str,
        *,
        payload: dict[str, Any] | None = None,
        script_id: str | None = None,
    ) -> tuple[uuid.UUID, PlanConfigType]:
        """添加计划表"""

        logger.info(f"添加计划表: {script}")

        class_name = {
            "MaaEndPlan": "MaaEndPlanConfig",
            "OkNtePlan": "OkNtePlanConfig",
            "OkwwPlan": "OkwwPlanConfig",
        }.get(script, script)
        plan_class = self.PlanConfig.entry_types.get(class_name)
        if plan_class is None or not issubclass(plan_class, PlanEntry):
            # [兼容旧专项] 旧创建标识仅供尚未迁移的计划类型使用。
            plan_class = next(
                (
                    item["config_class"]
                    for item in PLAN_BOOK.values()
                    if item["create_type"] == script
                ),
                None,
            )
        if plan_class is None:
            raise TypeError(f"不支持的计划表配置类型: {script}")
        if plan_class is UniversalPlanConfig:
            if not script_id:
                raise ValueError("通用脚本计划表必须指定所属脚本")
            owner = self.ScriptConfig[uuid.UUID(script_id)]
            if not isinstance(owner, GeneralConfig):
                raise ValueError("通用脚本计划表只支持通用脚本")
            if owner.is_locked:
                raise RuntimeError("脚本正在运行，无法创建计划")
            payload = {"Info": {"ScriptId": str(owner.uid)}}
        _config_uid = self.PlanConfig.add(plan_class, payload=payload)
        await self.PlanConfig.commit()
        _config_entry = self.PlanConfig[_config_uid]
        return _config_uid, _config_entry

    async def get_plan(self, plan_id: Optional[str]) -> tuple[list, dict]:
        """获取计划表配置"""

        logger.info(f"获取计划表配置: {plan_id}")

        if plan_id is None:
            data = self.PlanConfig.model_dump(context={"audience": "api"})
        else:
            entry = self.PlanConfig[uuid.UUID(plan_id)]
            return (
                [{"uid": str(entry.uid), "type": type(entry).__name__}],
                {str(entry.uid): entry.model_dump(context={"audience": "api"})},
            )

        index = data["order"]
        return list(index), data["data"]

    def get_universal_plan_days(self, plan_id: str) -> list[str]:
        import calendar

        from app.core.config.universal_plan import plan_directory

        plan = self.PlanConfig[uuid.UUID(plan_id)]
        if not isinstance(plan, UniversalPlanConfig) or plan.Info.ScriptId is None:
            raise ValueError("通用脚本计划表不存在或未绑定脚本")
        script = self.ScriptConfig[plan.Info.ScriptId]
        if not isinstance(script, GeneralConfig):
            raise ValueError("计划所属脚本不存在")
        result = []
        for day in ["ALL", *calendar.day_name, *(f"Day{i}" for i in range(1, 32))]:
            directory = plan_directory(
                data_path=self.data_path,
                plan=plan,
                script_id=str(plan.Info.ScriptId),
                day=day,
            )
            ready = directory.is_dir() and any(directory.iterdir())
            if script.Script.ConfigPathMode == "File":
                ready = (
                    script.Script.ConfigPath is not None
                    and (directory / script.Script.ConfigPath.name).is_file()
                )
            if ready:
                result.append(day)
        return result

    async def update_plan(self, plan_id: str, data: Dict[str, Dict[str, Any]]) -> None:
        """更新计划表配置"""

        logger.info(f"更新计划表配置: {plan_id}")

        plan_uid = uuid.UUID(plan_id)

        plan = self.PlanConfig[plan_uid]
        if isinstance(plan, UniversalPlanConfig):
            if "ScriptId" in (data.get("Info") or {}) and str(
                data["Info"]["ScriptId"]
            ) != str(plan.Info.ScriptId):
                raise ValueError("通用脚本计划表所属脚本不可修改")
        await _update_config_entry(plan, data)

    async def del_plan(self, plan_id: str) -> None:
        """删除计划表配置"""

        logger.info(f"删除计划表配置: {plan_id}")

        plan_uid = uuid.UUID(plan_id)

        plan_config = self.PlanConfig[plan_uid]
        if isinstance(plan_config, PlanEntry):
            # 插件计划引用的重校验、默认值与锁保护由 ref 信号在同一删除事务中处理。
            self.PlanConfig.remove(plan_uid)
            await self.PlanConfig.commit()
            return
        plan_type = type(plan_config).__name__
        if plan_type not in PLAN_BOOK:
            raise TypeError(f"不支持的计划表配置类型: {plan_type}")

        consumer_config = PLAN_BOOK[plan_type]
        user_list: list[UserConfigType] = []

        for script in self.ScriptConfig.values():
            if not isinstance(script, consumer_config["script_class"]):
                continue
            for user in script_users(script).values():
                if (
                    getattr(
                        getattr(user, consumer_config["field_group"]),
                        consumer_config["field_name"],
                    )
                    != plan_uid
                ):
                    continue
                if user.is_locked:
                    raise RuntimeError(
                        f"账号 {user.Info.Name} 正在使用此计划表且被锁定, 无法完成删除"
                    )
                user_list.append(user)

        for user in user_list:
            entry = cast(ConfigEntry, user)
            await entry.update(
                type(entry).model_validate(
                    {
                        consumer_config["field_group"]: {
                            consumer_config["field_name"]: "Fixed"
                        }
                    }
                ),
                check_visibility=False,
            )

        # 移除后 Entry 已失效，先把计划数据目录的归属读出来
        plan_script_id = (
            plan_config.Info.ScriptId
            if isinstance(plan_config, UniversalPlanConfig)
            else None
        )

        self.PlanConfig.remove(plan_uid)
        await self.PlanConfig.commit()

        if plan_script_id is not None:
            await self._remove_universal_plan_data(plan_uid, plan_script_id)

    async def _remove_universal_plan_data(
        self, plan_uid: uuid.UUID, script_id: uuid.UUID
    ) -> None:
        """删除通用计划留在脚本数据目录下的模板、运行副本与备份。"""

        plan_data_dir = self.data_path / str(script_id) / "Plans" / str(plan_uid)
        try:
            await asyncio.to_thread(_utils_io.force_rmtree, plan_data_dir)
        except Exception as e:
            logger.opt(exception=True).warning(f"清理通用计划数据失败: {e}")

    async def reorder_plan(self, index_list: list[str]) -> None:
        """重新排序计划表"""

        logger.info(f"重新排序计划表: {index_list}")

        self.PlanConfig.set_order(list(map(uuid.UUID, index_list)))
        await self.PlanConfig.commit()

    async def add_queue(
        self, *, payload: dict[str, Any] | None = None
    ) -> tuple[uuid.UUID, QueueConfig]:
        """添加调度队列"""

        logger.info("添加调度队列")

        _config_uid = self.QueueConfig.add(QueueConfig, payload=payload)
        await self.QueueConfig.commit()
        _config_entry = self.QueueConfig[_config_uid]
        return _config_uid, _config_entry

    async def get_script_status_overview(self) -> list[ScriptStatusOverviewItem]:
        """汇总托管排期配置和持久化历史，供卫星等配置展示查询。

        历史沿用 script_name 与当前 Info.Name 的关联；同名配置无法区分时保留未知。
        仅捕获本次查询的配置值，不访问任务运行表或写入排期时间。
        """
        from app.core import History

        types = {value: key for key, value in self.script_classes.items()}
        scripts = [
            (str(uid), entry_name(script), types.get(type(script), "unknown"))
            for uid, script in self.ScriptConfig.items()
        ]
        scheduled: set[str] = set()
        for queue in self.QueueConfig.values():
            if queue.Info.CycleEnabled or (
                queue.Info.TimeEnabled
                and any(
                    item.Info.Enabled and item.Info.Days
                    for item in queue.TimeSet.values()
                )
            ):
                scheduled.update(
                    str(item.Info.ScriptId) for item in queue.QueueItem.values()
                )
        counts = Counter(name for _, name, _ in scripts)
        latest = await History.get_latest_script_results(
            script_names=[name for name, count in counts.items() if count == 1]
        )
        return [
            ScriptStatusOverviewItem(
                scriptId=uid,
                scriptType=script_type,
                scheduled=uid in scheduled,
                lastRunAt=latest[name][0] if name in latest else None,
                lastFailed=name in latest and latest[name][1] == "error",
            )
            for uid, name, script_type in scripts
        ]

    async def get_queue(self, queue_id: Optional[str]) -> tuple[list, dict]:
        """获取调度队列配置"""

        logger.info(f"获取调度队列配置: {queue_id}")

        if queue_id is None:
            data = self.QueueConfig.model_dump(context={"audience": "api"})
        else:
            entry = self.QueueConfig.get(uuid.UUID(queue_id))
            if entry is None:
                raise QueueNotFoundError("队列不存在或已删除，请重新选择")
            return (
                [{"uid": str(entry.uid), "type": type(entry).__name__}],
                {str(entry.uid): entry.model_dump(context={"audience": "api"})},
            )

        index = data["order"]
        return list(index), data["data"]

    async def update_queue(
        self, queue_id: str, data: Dict[str, Dict[str, Any]]
    ) -> None:
        """更新调度队列配置"""

        logger.info(f"更新调度队列配置: {queue_id}")

        queue_uid = uuid.UUID(queue_id)
        queue = self.QueueConfig[queue_uid]
        async with config_manager.transaction():
            was_cycle_enabled = queue.Info.CycleEnabled
            patch = type(queue).model_validate(data)
            await queue.update(patch)
            if queue.Info.CycleEnabled and not was_cycle_enabled:
                # 首次启用从当前时刻起算，首个触发等一个完整间隔，不等启动/保存后的下一次轮询。
                # 同一请求显式给出的手动时间优先于重置；只有省略才代表接受自动推算。
                override = (
                    patch.Cycle.NextRunAtOverride
                    if "NextRunAtOverride" in patch.Cycle.model_fields_set
                    else None
                )
                queue.advance_cycle_timer()
                if override is not None:
                    queue.Cycle.NextRunAtOverride = override
                await queue.commit()

    async def del_queue(self, queue_id: str) -> None:
        """删除调度队列配置"""

        logger.info(f"删除调度队列配置: {queue_id}")

        queue_uid = uuid.UUID(queue_id)

        self.QueueConfig.remove(queue_uid)
        await self.QueueConfig.commit()
        await self._remove_desktop_session_target(queue_uid)

    async def get_time_set(
        self, queue_id: str, time_set_id: Optional[str]
    ) -> tuple[list, dict]:
        """获取时间设置配置"""

        logger.info(f"获取队列的时间配置: {queue_id} - {time_set_id}")

        queue_uid = uuid.UUID(queue_id)

        if time_set_id is None:
            data = self.QueueConfig[queue_uid].TimeSet.model_dump(
                context={"audience": "api"}
            )
        else:
            entry = self.QueueConfig[queue_uid].TimeSet[uuid.UUID(time_set_id)]
            return (
                [{"uid": str(entry.uid), "type": type(entry).__name__}],
                {str(entry.uid): entry.model_dump(context={"audience": "api"})},
            )

        index = data["order"]
        return list(index), data["data"]

    async def add_time_set(
        self, queue_id: str, *, payload: dict[str, Any] | None = None
    ) -> tuple[uuid.UUID, TimeSet]:
        """添加时间设置配置"""

        logger.info(f"{queue_id} 添加时间设置配置")

        queue_uid = uuid.UUID(queue_id)
        uid = self.QueueConfig[queue_uid].TimeSet.add(TimeSet, payload=payload)
        await self.QueueConfig[queue_uid].TimeSet.commit()
        config = self.QueueConfig[queue_uid].TimeSet[uid]

        return uid, config

    async def update_time_set(
        self, queue_id: str, time_set_id: str, data: Dict[str, Dict[str, Any]]
    ) -> None:
        """更新时间设置配置"""

        logger.info(f"{queue_id} 更新时间设置配置: {time_set_id}")

        queue_uid = uuid.UUID(queue_id)
        time_set_uid = uuid.UUID(time_set_id)

        await (
            self.QueueConfig[queue_uid]
            .TimeSet[time_set_uid]
            .update(
                type(self.QueueConfig[queue_uid].TimeSet[time_set_uid]).model_validate(
                    data
                ),
                # 可写性由模型信号裁定，不能被界面显隐静默跳过。
                check_visibility=False,
            )
        )

    async def del_time_set(self, queue_id: str, time_set_id: str) -> None:
        """删除时间设置配置"""

        logger.info(f"{queue_id} 删除时间设置配置: {time_set_id}")

        queue_uid = uuid.UUID(queue_id)
        time_set_uid = uuid.UUID(time_set_id)

        self.QueueConfig[queue_uid].TimeSet.remove(time_set_uid)
        await self.QueueConfig[queue_uid].TimeSet.commit()

    async def reorder_time_set(self, queue_id: str, index_list: list[str]) -> None:
        """重新排序时间设置"""

        logger.info(f"{queue_id} 重新排序时间设置: {index_list}")

        queue_uid = uuid.UUID(queue_id)
        self.QueueConfig[queue_uid].TimeSet.set_order(list(map(uuid.UUID, index_list)))
        await self.QueueConfig[queue_uid].TimeSet.commit()

    async def get_queue_item(
        self, queue_id: str, queue_item_id: Optional[str]
    ) -> tuple[list, dict]:
        """获取队列项配置"""

        logger.info(f"获取队列的队列项配置: {queue_id} - {queue_item_id}")

        queue_uid = uuid.UUID(queue_id)
        queue = self.QueueConfig.get(queue_uid)
        if queue is None:
            raise QueueNotFoundError("队列不存在或已删除，请重新选择")

        if queue_item_id is None:
            data = queue.QueueItem.model_dump(context={"audience": "api"})
        else:
            entry = queue.QueueItem.get(uuid.UUID(queue_item_id))
            if entry is None:
                raise QueueItemNotFoundError("队列项不存在或已删除，请刷新列表")
            return (
                [{"uid": str(entry.uid), "type": type(entry).__name__}],
                {str(entry.uid): entry.model_dump(context={"audience": "api"})},
            )

        index = data["order"]
        return list(index), data["data"]

    async def add_queue_item(
        self, queue_id: str, *, payload: dict[str, Any] | None = None
    ) -> tuple[uuid.UUID, QueueItem]:
        """添加队列项配置"""

        logger.info(f"{queue_id} 添加队列项配置")

        queue_uid = uuid.UUID(queue_id)

        uid = self.QueueConfig[queue_uid].QueueItem.add(QueueItem, payload=payload)
        await self.QueueConfig[queue_uid].QueueItem.commit()
        config = self.QueueConfig[queue_uid].QueueItem[uid]

        return uid, config

    async def update_queue_item(
        self,
        queue_id: str,
        queue_item_id: str,
        data: Dict[str, Dict[str, Any]],
        *,
        expected_script_id: str | None = None,
    ) -> None:
        """更新队列项配置"""

        logger.info(f"{queue_id} 更新队列项配置: {queue_item_id}")

        queue_uid = uuid.UUID(queue_id)
        queue_item_uid = uuid.UUID(queue_item_id)
        async with config_manager.transaction():
            item = self.QueueConfig[queue_uid].QueueItem[queue_item_uid]
            if (
                expected_script_id is not None
                and str(item.Info.ScriptId) != expected_script_id
            ):
                raise ValueError("托管已变更，请刷新后重新选择账号")
            patch = type(item).model_validate(data)
            info = data.get("Info", {})
            script_id = (
                patch.Info.ScriptId if "ScriptId" in info else item.Info.ScriptId
            )
            if (
                str(script_id) != str(item.Info.ScriptId)
                and item.Info.UserIds is not None
                and "UserIds" not in info
            ):
                raise ValueError("更换托管时请选择新托管的账号范围")
            if "UserIds" in info and patch.Info.UserIds is not None:
                script = self.ScriptConfig.get(script_id) if script_id != "-" else None
                users = patch.Info.UserIds
                if script is None or any(
                    uid not in script_users(script) for uid in users
                ):
                    raise ValueError("指定账号必须属于当前托管，请刷新后重新选择账号")
                if len(set(users)) != len(users):
                    raise ValueError("指定账号不能重复")
            await item.update(patch)

    async def del_queue_item(self, queue_id: str, queue_item_id: str) -> None:
        """删除队列项配置"""

        logger.info(f"{queue_id} 删除队列项配置: {queue_item_id}")

        queue_uid = uuid.UUID(queue_id)
        queue_item_uid = uuid.UUID(queue_item_id)

        self.QueueConfig[queue_uid].QueueItem.remove(queue_item_uid)
        await self.QueueConfig[queue_uid].QueueItem.commit()

    async def reorder_queue_item(self, queue_id: str, index_list: list[str]) -> None:
        """重新排序队列项"""

        logger.info(f"{queue_id} 重新排序队列项: {index_list}")

        queue_uid = uuid.UUID(queue_id)

        self.QueueConfig[queue_uid].QueueItem.set_order(
            list(map(uuid.UUID, index_list))
        )
        await self.QueueConfig[queue_uid].QueueItem.commit()

    async def get_tools(self) -> Dict[str, Any]:
        """获取工具设置"""

        logger.debug("获取工具设置")

        today = datetime.now(tz=_utils_constants.UTC8).strftime("%Y-%m-%d")
        if self._game_sign_result_date != today:
            self.ToolsConfig._game_sign_result_data = {}
            self._game_sign_result_date = today

        return self.ToolsConfig.model_dump(context={"audience": "api"})

    async def update_community_results(
        self, formatted: dict[str, Any], *, replace: bool = False
    ) -> None:
        """合并、持久化并广播游戏社区结果。

        Args:
            formatted: 已按平台和账号分组的签到结果。
            replace: 是否按账号 UID 替换已有结果。
        """

        from app.tools.common.community import sign as _tool_community_sign_provider

        today = datetime.now(tz=_utils_constants.UTC8).strftime("%Y-%m-%d")
        existing = (
            self.ToolsConfig._game_sign_result_data
            if self._game_sign_result_date == today
            else {}
        )
        result = _tool_community_sign_provider.merge_community_sign_results(
            existing, formatted, replace=replace
        )
        self.ToolsConfig._game_sign_result_data = result
        self._game_sign_result_date = today
        _save_game_sign_result_snapshot(
            self.config_path / GAME_SIGN_RESULT_FILENAME,
            result,
            result_date=today,
        )

        try:
            from app.core import Publisher
            from app.core.ws import protocol
            from app.models.schema import WSGameSignResultData

            await Publisher.send(
                id=protocol.ID_GAME_SIGN,
                type=protocol.GAMESIGN_RESULT_UPDATED,
                data=WSGameSignResultData(
                    result=json.dumps(result, ensure_ascii=False)
                ),
            )
        except Exception as e:
            logger.warning(f"广播游戏社区结果失败: {e}")

    async def update_tools(self, data: Dict[str, Dict[str, Any]]) -> None:
        """更新工具设置"""

        logger.info("更新工具设置")

        await self.ToolsConfig.update(type(self.ToolsConfig).model_validate(data))

        logger.success("工具设置更新成功")

    # ==================== 游戏社区账号组 CRUD ====================

    async def get_game_sign_accounts(
        self, *, if_decrypt: bool = True
    ) -> Dict[str, Any]:
        """获取所有游戏社区账号组"""

        logger.debug("获取所有游戏社区账号组")

        return self.ToolsConfig.GameSign_Accounts.model_dump(
            context={"audience": "api" if if_decrypt else "persist"}
        )

    async def add_game_sign_account(self) -> tuple[uuid.UUID, Any]:
        """添加游戏社区账号组"""

        logger.info("添加游戏社区账号组")

        async with self._community_account_add_lock:
            from app.tools.common.community.accounts import next_community_account_name

            existing_names = []
            for account in self.ToolsConfig.GameSign_Accounts.values():
                try:
                    existing_names.append(account.GameSignAccount.Name)
                except (AttributeError, KeyError):
                    continue
            account_name = next_community_account_name(existing_names)
            uid = self.ToolsConfig.GameSign_Accounts.add(GameSignAccountGroup)
            await self.ToolsConfig.GameSign_Accounts.commit()
            config = self.ToolsConfig.GameSign_Accounts[uid]
            await config.update(
                type(config).model_validate(
                    {"GameSignAccount": {"Name": account_name}}
                ),
                check_visibility=False,
            )
            return uid, config

    def _clear_game_sign_account_results(self, account_id: str) -> None:
        """清除指定游戏社区账号的结果。"""

        today = datetime.now(tz=_utils_constants.UTC8).strftime("%Y-%m-%d")
        result = self.ToolsConfig._game_sign_result_data
        if getattr(self, "_game_sign_result_date", today) != today:
            result.clear()
            self._game_sign_result_date = today

        for platform in list(result):
            result[platform] = [
                group
                for group in result[platform]
                if group.get("account_uid") != account_id
            ]
            if not result[platform]:
                del result[platform]

        tools_file = self.ToolsConfig.persist_path
        snapshot_path = (
            tools_file.with_name(GAME_SIGN_RESULT_FILENAME)
            if isinstance(tools_file, Path)
            else None
        )
        _save_game_sign_result_snapshot(
            snapshot_path,
            result,
            result_date=today,
        )

    async def update_game_sign_account(
        self, account_id: str, data: Dict[str, Dict[str, Any]]
    ) -> None:
        """更新游戏社区账号组配置"""

        logger.info(f"更新游戏社区账号组: {account_id}")

        account_uid = uuid.UUID(account_id)
        account = self.ToolsConfig.GameSign_Accounts[account_uid]
        from app.tools.common.community import sign as _tool_community_sign_provider

        credential_fields = set(_tool_community_sign_provider.COMMUNITY_TOKEN_FIELDS)
        credential_changed = False

        for group, items in data.items():
            for name, value in items.items():
                if (
                    group == "GameSignAccount"
                    and name in credential_fields
                    and getattr(getattr(account, group), name) != value
                ):
                    credential_changed = True
                await account.update(
                    type(account).model_validate({group: {name: value}}),
                    check_visibility=False,
                )

        if credential_changed:
            await account.update(
                type(account).model_validate(
                    {
                        "GameSignAccount": {
                            "LastSignDate": datetime(
                                2000, 1, 1, tzinfo=_utils_constants.UTC8
                            )
                        }
                    }
                ),
                check_visibility=False,
            )
            self._clear_game_sign_account_results(account_id)

    async def delete_game_sign_account(self, account_id: str) -> None:
        """删除游戏社区账号组"""

        logger.info(f"删除游戏社区账号组: {account_id}")

        account_uid = uuid.UUID(account_id)
        self.ToolsConfig.GameSign_Accounts.remove(account_uid)
        await self.ToolsConfig.GameSign_Accounts.commit()
        self._clear_game_sign_account_results(account_id)

    async def reorder_game_sign_accounts(self, order: list[str]) -> None:
        """调整游戏社区账号组顺序"""

        logger.info("调整游戏社区账号组顺序")

        self.ToolsConfig.GameSign_Accounts.set_order([uuid.UUID(_) for _ in order])
        await self.ToolsConfig.GameSign_Accounts.commit()

    def obs_replay_options(self):
        """读取 OBS 连接与保留策略，服务层不依赖全局配置。"""
        from app.services import obs_replay as _service_obs_replay

        return _service_obs_replay.ObsReplayOptions(
            port=self.setting.Replay.Port,
            password=self.setting.Replay.Password,
        )

    async def get_setting(self) -> Dict[str, Any]:
        """获取全局设置"""

        logger.info("获取全局设置")

        data = self.setting.model_dump(context={"audience": "api"})
        return data

    async def update_setting(self, data: Dict[str, Dict[str, Any]]) -> None:
        """更新全局设置"""

        logger.info("更新全局设置")

        replay = data.get("Replay")
        if replay is not None:
            replay = {
                key: value
                for key, value in replay.items()
                if value is not None and key != "PasswordConfigured"
            }
            data = {**data, "Replay": replay}
        await self.setting.update(type(self.setting).model_validate(data))

        logger.success("全局设置更新成功")

    async def get_webhook(
        self,
        script_id: Optional[str],
        user_id: Optional[str],
        webhook_id: Optional[str],
    ) -> tuple[list, dict]:
        """获取webhook配置"""

        if script_id is None and user_id is None:
            logger.info(f"获取全局webhook设置: {webhook_id}")

            if webhook_id is None:
                data = self.setting.Notify_CustomWebhooks.model_dump(
                    context={"audience": "api"}
                )
            else:
                entry = self.setting.Notify_CustomWebhooks[uuid.UUID(webhook_id)]
                return (
                    [{"uid": str(entry.uid), "type": type(entry).__name__}],
                    {str(entry.uid): entry.model_dump(context={"audience": "api"})},
                )

        else:
            logger.info(f"获取webhook设置: {script_id} - {user_id} - {webhook_id}")

            script_uid = uuid.UUID(script_id)
            user_uid = uuid.UUID(user_id)

            if webhook_id is None:
                data = script_users(self.ScriptConfig[script_uid])[
                    user_uid
                ].Notify_CustomWebhooks.model_dump(context={"audience": "api"})
            else:
                entry = script_users(self.ScriptConfig[script_uid])[
                    user_uid
                ].Notify_CustomWebhooks[uuid.UUID(webhook_id)]
                return (
                    [{"uid": str(entry.uid), "type": type(entry).__name__}],
                    {str(entry.uid): entry.model_dump(context={"audience": "api"})},
                )

        index = data["order"]
        return list(index), data["data"]

    async def add_webhook(
        self, script_id: Optional[str], user_id: Optional[str]
    ) -> tuple[uuid.UUID, Webhook]:
        """添加webhook配置"""

        if script_id is None and user_id is None:
            logger.info("添加全局webhook配置")

            uid = self.setting.Notify_CustomWebhooks.add(Webhook)
            await self.setting.Notify_CustomWebhooks.commit()
            config = self.setting.Notify_CustomWebhooks[uid]
            return uid, config

        else:
            logger.info(f"添加webhook配置: {script_id} - {user_id}")

            script_uid = uuid.UUID(script_id)
            user_uid = uuid.UUID(user_id)

            uid = script_users(self.ScriptConfig[script_uid])[
                user_uid
            ].Notify_CustomWebhooks.add(Webhook)
            await script_users(self.ScriptConfig[script_uid])[
                user_uid
            ].Notify_CustomWebhooks.commit()
            config = script_users(self.ScriptConfig[script_uid])[
                user_uid
            ].Notify_CustomWebhooks[uid]
            return uid, config

    async def update_webhook(
        self,
        script_id: Optional[str],
        user_id: Optional[str],
        webhook_id: str,
        data: Dict[str, Dict[str, Any]],
    ) -> None:
        """更新 webhook 配置"""

        url = (data.get("Data") or {}).get("Url")
        if isinstance(url, str) and url:
            # 远程网页保存的地址之后会由后端推送，不能指向本机服务
            await ensure_remote_target_allowed(url)

        webhook_uid = uuid.UUID(webhook_id)

        if script_id is None and user_id is None:
            logger.info(f"更新 webhook 全局配置: {webhook_id}")

            for group, items in data.items():
                for name, value in items.items():
                    await self.setting.Notify_CustomWebhooks[webhook_uid].update(
                        type(
                            self.setting.Notify_CustomWebhooks[webhook_uid]
                        ).model_validate({group: {name: value}}),
                        check_visibility=False,
                    )

        else:
            logger.info(f"更新 webhook 配置: {script_id} - {user_id} - {webhook_id}")

            script_uid = uuid.UUID(script_id)
            user_uid = uuid.UUID(user_id)

            for group, items in data.items():
                for name, value in items.items():
                    await (
                        script_users(self.ScriptConfig[script_uid])[user_uid]
                        .Notify_CustomWebhooks[webhook_uid]
                        .update(
                            type(
                                script_users(self.ScriptConfig[script_uid])[
                                    user_uid
                                ].Notify_CustomWebhooks[webhook_uid]
                            ).model_validate({group: {name: value}}),
                            check_visibility=False,
                        )
                    )

    async def del_webhook(
        self, script_id: Optional[str], user_id: Optional[str], webhook_id: str
    ) -> None:
        """删除 webhook 配置"""

        webhook_uid = uuid.UUID(webhook_id)

        if script_id is None and user_id is None:
            logger.info(f"删除全局 webhook 配置: {webhook_id}")

            self.setting.Notify_CustomWebhooks.remove(webhook_uid)
            await self.setting.Notify_CustomWebhooks.commit()

        else:
            logger.info(f"删除 webhook 配置: {script_id} - {user_id} - {webhook_id}")

            script_uid = uuid.UUID(script_id)
            user_uid = uuid.UUID(user_id)

            script_users(self.ScriptConfig[script_uid])[
                user_uid
            ].Notify_CustomWebhooks.remove(webhook_uid)
            await script_users(self.ScriptConfig[script_uid])[
                user_uid
            ].Notify_CustomWebhooks.commit()

    @property
    def proxy(self) -> Optional[httpx.Proxy]:
        """获取代理设置，返回适用于 httpx 的代理对象"""
        proxy_addr = normalize_proxy_address(self.setting.Update.ProxyAddress)
        if not proxy_addr:
            return None

        try:
            proxy = httpx.Proxy(proxy_addr)
            logger.info(f"使用代理: {proxy.url}")
            return proxy
        except Exception:
            logger.warning("代理配置无效，请检查代理地址")
            return None

    @property
    def proxy_url(self) -> Optional[str]:
        """代理地址字符串（含协议、保留 userinfo），给子进程环境变量用；不打日志。

        MFW 运行池的 uv / pip、worker 与项目 agent 都经
        ``host_environment.subprocess_proxy_scope`` 拿到它；每次准备环境都会读，
        这里不像 ``proxy`` 那样每次访问都记一行「使用代理」。
        """

        return normalize_proxy_address(self.setting.Update.ProxyAddress)

    async def get_proxy_overview(self) -> Dict[str, Any]:
        """获取代理情况概览信息"""

        logger.info("获取代理情况概览信息")

        from app.core import History

        users = await History.get_overview(
            day=datetime.now(tz=_utils_constants.UTC4).date()
        )
        return {
            username: {
                "LastProxyDate": (
                    entry.latest_time.isoformat()
                    if entry.latest_time
                    else "暂无代理数据"
                ),
                "ProxyTimes": entry.execute_count,
                "ErrorTimes": entry.error_count,
                "ErrorInfo": {
                    str(key): value for key, value in entry.error_info.items()
                },
            }
            for username, entry in users.items()
        }

    async def get_script_combox(self):
        """获取托管下拉框信息"""

        logger.info("开始获取托管下拉框信息")
        data = [{"label": "未选择", "value": "-"}]
        types = {cls: name for name, cls in self.script_classes.items()}
        for uid, script in self.ScriptConfig.items():
            script_type = type(script)
            label = _utils_constants.TYPE_BOOK.get(
                script_type.__name__, types.get(script_type, script_type.__name__)
            )
            data.append(
                {
                    "label": f"{label} - {entry_name(script)}",
                    "value": str(uid),
                }
            )
        logger.success("托管下拉框信息获取成功")

        return data

    async def get_plan_combox(self, consumer: PlanComboxConsumer):
        """获取指定消费方的计划下拉框信息"""

        if consumer == "okww":
            plan_class = self.PlanConfig.entry_types.get("OkwwPlanConfig")
        elif consumer == "maaend":
            plan_class = self.PlanConfig.entry_types.get("MaaEndPlanConfig")
        elif consumer == "oknte":
            plan_class = self.PlanConfig.entry_types.get("OkNtePlanConfig")
        else:
            consumer_config = next(
                (item for item in PLAN_BOOK.values() if item["consumer"] == consumer),
                None,
            )
            if consumer_config is None:
                raise TypeError(f"不支持的计划表消费方类型: {consumer}")
            plan_class = consumer_config["config_class"]

        logger.info(f"开始获取 {consumer} 计划下拉框信息")
        data = [{"label": "固定", "value": "Fixed"}]
        for uid, plan in self.PlanConfig.items():
            if plan_class is not None and isinstance(plan, plan_class):
                data.append(
                    {
                        "label": plan.info.name
                        if isinstance(plan, PlanEntry)
                        else plan.Info.Name,
                        "value": str(uid),
                    }
                )
        logger.success(f"{consumer} 计划下拉框信息获取成功")

        return data

    async def get_notice(self) -> tuple[bool, Dict[str, str]]:
        """获取公告信息"""

        if (
            datetime.now().astimezone() - timedelta(hours=1)
            < self.setting.Data.LastNoticeUpdated
        ):
            logger.info("一小时内已进行过一次检查, 直接使用缓存的公告信息")
            return (False, json.loads(self.setting.Data.Notice).get("notice_dict", {}))

        logger.info("开始从 AUTO-MAS 服务器获取公告信息")
        try:
            async with httpx.AsyncClient(
                proxy=self.proxy, follow_redirects=True
            ) as client:
                response = await client.get(
                    "https://data.auto-mas.top/api/v1/files/auto-mas/Client/notice/download",
                    headers={"If-None-Match": self.setting.Data.NoticeETag},
                )
                if response.status_code == 304:
                    logger.info("公告未更新，使用本地缓存的公告信息")
                    await self.setting.update(
                        type(self.setting).model_validate(
                            {"Data": {"LastNoticeUpdated": datetime.now().astimezone()}}
                        ),
                        check_visibility=False,
                    )
                elif response.status_code == 200:
                    logger.info("公告已更新，要求展示公告信息")
                    await self.setting.update(
                        type(self.setting).model_validate(
                            {"Data": {"LastNoticeUpdated": datetime.now().astimezone()}}
                        ),
                        check_visibility=False,
                    )
                    await self.setting.update(
                        type(self.setting).model_validate(
                            {
                                "Data": {
                                    "NoticeETag": response.headers.get("ETag")
                                    or response.headers.get("etag")
                                    or ""
                                }
                            }
                        ),
                        check_visibility=False,
                    )
                    await self.setting.update(
                        type(self.setting).model_validate(
                            {"Data": {"IfShowNotice": True}}
                        ),
                        check_visibility=False,
                    )
                    await self.setting.update(
                        type(self.setting).model_validate(
                            {
                                "Data": {
                                    "Notice": json.dumps(
                                        response.json(), ensure_ascii=False
                                    )
                                }
                            }
                        ),
                        check_visibility=False,
                    )
                else:
                    logger.warning(
                        f"无法从 AUTO-MAS 服务器获取公告信息:{response.text}"
                    )
        except Exception as e:
            logger.warning(f"无法从 AUTO-MAS 服务器获取公告信息: {e}")

        return (
            self.setting.Data.IfShowNotice,
            json.loads(self.setting.Data.Notice).get("notice_dict", {}),
        )

    def managed_configs_loaded(self) -> bool:
        """托管配置是否已完整加载：只有它为真时，按托管集合判「不在了」才算数。

        激活成功返回过的托管；空表再核对持久文件，
        避免把损坏配置当成无引用。瞬时值：每轮清理前现取，为假时整轮跳过。
        """

        if not self._script_configs_loaded:
            return False
        if len(self.ScriptConfig) > 0:
            return True
        path = self.ScriptConfig.persist_path
        if path is None or not path.is_file():
            return True
        try:
            data = _utils_io.read_dict_file(path, allow_empty=True)
        except (OSError, ValueError):
            return False
        return not bool(data.get("order"))

    def script_config_loaded_intact(self) -> bool:
        """旧名，同 ``managed_configs_loaded``；随内置 MFW 一起删。"""
        return self.managed_configs_loaded()

    def clean_debug_diagnostics(self) -> None:
        """清理 debug 目录下过期的失败诊断文件。

        自动扫描 ``debug/`` 下全部子目录（各专项的登录/切号/启动器失败诊断，
        新专项落盘即纳入清理，无需登记名单）：诊断日志与截图统一按固定保留
        天数清理，不跟随历史记录保留时间——诊断文件不是用户数据，解绑后任何
        配置下都不会无界累积。失败截图另受每目录独立的大小上限约束，超限
        从旧到新回收——一个专项的截图风暴不会挤掉其他专项的证据。

        纯同步文件 IO，调用方在事件循环里请经 ``asyncio.to_thread`` 执行。
        """

        cutoff = time.time() - DIAGNOSTIC_RETENTION_DAYS * 86400

        debug_root = self.debug_path
        if not debug_root.is_dir():
            return

        deleted_count = 0
        screenshot_deleted_count = 0
        for folder in debug_root.iterdir():
            if not folder.is_dir():
                continue

            screenshot_files: list[tuple[Path, float, int]] = []
            screenshot_size = 0
            for file in folder.iterdir():
                if (
                    not file.is_file()
                    or file.suffix.lower() not in DIAGNOSTIC_FILE_SUFFIXES
                ):
                    continue
                try:
                    file_stat = file.stat()
                except OSError as exc:
                    logger.warning(f"诊断文件清理失败: {file} - {exc}")
                    continue
                if file_stat.st_mtime < cutoff:
                    try:
                        file.unlink()
                    except OSError as exc:
                        logger.warning(f"诊断文件清理失败: {file} - {exc}")
                    else:
                        deleted_count += 1
                    continue
                if file.suffix.lower() in DIAGNOSTIC_SCREENSHOT_SUFFIXES:
                    screenshot_files.append(
                        (file, file_stat.st_mtime, file_stat.st_size)
                    )
                    screenshot_size += file_stat.st_size

            for file, _, file_size in sorted(
                screenshot_files, key=lambda item: item[1]
            ):
                if screenshot_size <= DIAGNOSTIC_SCREENSHOT_MAX_BYTES:
                    break
                try:
                    file.unlink()
                except OSError as exc:
                    logger.warning(f"失败截图清理失败: {file} - {exc}")
                    continue
                screenshot_size -= file_size
                screenshot_deleted_count += 1

        if deleted_count:
            logger.success(f"清理完成: {deleted_count} 个过期诊断文件")
        if screenshot_deleted_count:
            logger.success(f"清理完成: {screenshot_deleted_count} 个超限失败截图")
