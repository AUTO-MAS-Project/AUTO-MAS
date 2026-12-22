"""插件运行时公共常量与记录类型。"""

from __future__ import annotations

import json
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

CORE_PLUGIN_NAME = "auto_mas_core"
CORE_DISTRIBUTION_NAME = "auto_mas_core"
MAC_BUNDLED_ADAPTERS = frozenset({"maa_cli_adapter", "maa_playcover_adapter"})
MARKET_GATE_TAG = "auto-mas-plugin"
# 本地源码库：插件共用、尚未发布的库，参与依赖求解并加入导入路径，本身不是插件。
LOCAL_LIBRARY_TAG = "auto-mas-library"
PLUGIN_ID_TAG_PREFIX = "auto-mas-id:"
# 插件身份会作为配置文件名，拒绝两种平台的路径及 Windows 文件名控制字符。
PLUGIN_ID_PATTERN = re.compile(r'(?!\.{1,2}$)[^/\\:*?"<>|\s\x00-\x1f]+')
# 包顶层 ``__init__.py`` 固定入口符号（取代 entry-points）
PLUGIN_ATTR = "PLUGIN"
PLUGIN_API_VERSION = "6"
# 受控插件：神秘入口未解锁时不进入市场、不可安装、不可首次启用，解锁后行为与普通插件一致。
# 名单属于发行策略，默认随仓库的 res/plugin_restricted.json 分发；环境变量
# AUTO_MAS_RESTRICTED_PLUGINS（逗号分隔）可在运行期整体覆盖，留空表示没有受控插件。
RESTRICTED_PLUGIN_POLICY = (
    Path(__file__).resolve().parents[2] / "res" / "plugin_restricted.json"
)
RESTRICTED_PLUGIN_NAMES_ENV = "AUTO_MAS_RESTRICTED_PLUGINS"


def _load_restricted_plugin_names(path: Path) -> frozenset[str]:
    """读取受控插件策略；文件缺失、格式错误或名单无效时明确报错，不静默回退。"""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise RuntimeError(f"无法读取受控插件策略文件 {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise RuntimeError(f"受控插件策略文件不是有效 JSON {path}: {error}") from error
    names = document.get("restrictedPlugins") if isinstance(document, dict) else None
    if not isinstance(names, list) or any(
        not isinstance(name, str) or not name.strip() for name in names
    ):
        raise RuntimeError(
            f"受控插件策略文件 {path} 的 restrictedPlugins 必须是插件名字符串列表"
        )
    return frozenset(name.strip() for name in names)


RESTRICTED_PLUGIN_NAMES = _load_restricted_plugin_names(RESTRICTED_PLUGIN_POLICY)


def restricted_plugin_names() -> frozenset[str]:
    """返回当前生效的受控插件名单；环境变量存在时以其逗号分隔值为准。"""
    override = os.environ.get(RESTRICTED_PLUGIN_NAMES_ENV)
    if override is None:
        return RESTRICTED_PLUGIN_NAMES
    return frozenset(name.strip() for name in override.split(",") if name.strip())


plugin_locale: ContextVar[str] = ContextVar("plugin_locale", default="zh-CN")


class PluginState(str, Enum):
    """插件状态：稳态含未加载 / 干净禁用启用 / 两档故障；另五过渡。"""

    UNLOADED = "unloaded"
    DISABLED = "disabled"
    ENABLED = "enabled"
    FAULT_LOAD = "fault_load"
    FAULT_RUNTIME = "fault_runtime"
    LOADING = "loading"
    ENABLING = "enabling"
    RELOADING = "reloading"
    DISABLING = "disabling"
    UNLOADING = "unloading"


class PluginCodeDrift(str, Enum):
    """插件发现结果与注册表之间的差异状态。"""

    NORMAL = "normal"
    NEEDS_RELOAD = "needs_reload"
    PACKAGE_REMOVED = "package_removed"


class LifecycleContext(str, Enum):
    """写在 PluginRecord 上的生命周期语境（Manager 写入）。"""

    IDLE = ""
    NORMAL = "normal"
    RELOAD = "reload"
    RELOAD_CASCADE = "reload_cascade"
    # 卸载本项内嵌 disable；适配类型表动作与 normal 相同
    UNLOAD = "unload"


@dataclass(frozen=True)
class SourceChange:
    """单个本地插件工程根的变更。"""

    local_dir: str
    code_touched: bool = False


@dataclass(frozen=True)
class SourcesChangedPayload:
    """源码监视防抖后的插件目录变更。"""

    changes: tuple[SourceChange, ...]
