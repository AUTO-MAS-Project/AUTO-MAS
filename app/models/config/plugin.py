#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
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

"""插件注册表、插件目录（市场）与插件自有配置基类。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, ClassVar

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field, PrivateAttr, field_validator

from app.config import (
    ConfigCollection,
    ConfigEntry,
    ConfigGroup,
    ConfigNode,
    Trigger,
    UiVisibility,
    Virtual,
    trigger_field,
    ui,
    virtual_field,
)
from app.config.shortcuts import ui_visibility
from app.plugin.base.plugin import BasePlugin
from app.plugin.runtime.version_plugins import config_signal_adapter_minimum
from app.plugin.types import (
    LifecycleContext,
    PluginCodeDrift,
    PluginState,
    plugin_locale,
    restricted_plugin_names,
)


class PluginConfig(ConfigEntry):
    """插件自有配置根；由注册项持有，API 凭注册项定位，根 UID 独立。"""


class PluginRecord(ConfigEntry):
    """已安装插件注册表项：元数据 + 状态由 Manager 回写；四 Trigger 仅开闸。

    不用配置信号维护级联/状态。前端 update 须剔除非 Trigger 字段。

    运行时一律挂本 live 条目的 PrivateAttr（不落盘）：
    ``_plugin`` / ``_plugin_cls`` / ``_config`` / ``_degraded_wants`` / ``_project_dir``。
    """

    class Info(ConfigGroup):
        package_name: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="发行包名"
        )
        plugin_name: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="插件名"
        )
        version: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="版本"
        )
        docs_url: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="文档 URL"
        )
        homepage: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="主页 URL"
        )
        repository: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="源码仓库 URL"
        )
        author: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="作者"
        )
        license: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="许可证"
        )
        requires_dist: Annotated[list[str], ui(visibility=UiVisibility.DISABLE)] = (
            Field(default_factory=list, description="发行包依赖")
        )
        display_name_i18n: Annotated[
            dict[str, str], ui(visibility=UiVisibility.HIDE)
        ] = Field(default_factory=dict)
        description_i18n: Annotated[
            dict[str, str], ui(visibility=UiVisibility.HIDE)
        ] = Field(default_factory=dict)
        tags_i18n: Annotated[dict[str, list[str]], ui(visibility=UiVisibility.HIDE)] = (
            Field(default_factory=dict)
        )
        display_name: Virtual[str] = None
        description: Virtual[str] = None
        tags: Virtual[list[str]] = None
        import_name: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="",
            description="可 import 的顶层包名；发现刷新写入；load 读 __init__.PLUGIN",
        )
        requires: Annotated[list[str], ui(visibility=UiVisibility.DISABLE)] = Field(
            default_factory=list,
            description="硬依赖服务名（load 后由类属性写入；启用级联）",
        )
        wants: Annotated[list[str], ui(visibility=UiVisibility.DISABLE)] = Field(
            default_factory=list,
            description="弱依赖服务名（load 后由类属性写入；缺失降级）",
        )
        # 使用普通字符串暴露 OpenAPI，避免代码生成器无法表示空字符串枚举成员。
        # 运行期仍由发现器写入 installed / local，空值表示尚未发现来源。
        source: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="发现源：installed | local"
        )
        state: Annotated[PluginState, ui(visibility=UiVisibility.DISABLE)] = Field(
            default=PluginState.UNLOADED,
            description="插件状态（PluginState；Manager 回写）",
        )
        # OpenAPI 客户端不支持值为空字符串的枚举成员；生命周期值仍沿用
        # LifecycleContext 常量，由 Manager 写入并在运行期按字符串比较。
        lifecycle_context: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default=LifecycleContext.IDLE,
            description="生命周期语境（LifecycleContext；Manager 写入，非 Trigger）",
        )
        pending_context: Annotated[dict[str, str], ui(visibility=UiVisibility.HIDE)] = (
            Field(
                default_factory=dict, description="仅同一批次验证启动可消费的重载语境"
            )
        )
        enabled: Annotated[bool, ui(visibility=UiVisibility.DISABLE)] = Field(
            default=False, description="是否启用（意图；Manager 回写）"
        )
        auto_registered: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = Field(
            default=False,
            description="发现时自动登记、尚未启用成功且用户没改过启停；启用成功或用户停用后清除",
        )
        config_types: Annotated[dict[str, str], ui(visibility=UiVisibility.HIDE)] = (
            Field(
                default_factory=dict,
                description="最近启用时登记的配置类型，供离线问题包校验归属",
            )
        )
        last_error: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="最近错误"
        )
        is_core: Annotated[bool, ui(visibility=UiVisibility.DISABLE)] = Field(
            default=False, description="是否核心插件"
        )
        is_local: Annotated[bool, ui(visibility=UiVisibility.DISABLE)] = Field(
            default=False, description="是否本地目录插件"
        )
        code_drift: Annotated[PluginCodeDrift, ui(visibility=UiVisibility.DISABLE)] = (
            Field(
                default=PluginCodeDrift.NORMAL,
                description="与最近一次发现/磁盘的差异：normal=一致；needs_reload=需重载；package_removed=包缺失",
            )
        )
        enable: Trigger = Field(default=None, description="启用（写 True 开闸）")
        disable: Trigger = Field(default=None, description="禁用（写 True 开闸）")
        reload: Trigger = Field(default=None, description="重载（写 True 开闸）")
        uninstall: Trigger = Field(default=None, description="卸载（写 True 开闸）")

        @field_validator("code_drift", mode="before")
        @classmethod
        def normalize_code_drift(cls, value: object) -> object:
            """将配置输入的空源码差异值规范化为正常状态，供枚举字段继续校验。"""
            return PluginCodeDrift.NORMAL if value == "" else value

        @field_validator("lifecycle_context", mode="before")
        @classmethod
        def normalize_lifecycle_context(cls, value: object) -> object:
            """兼容早期迁移配置里的 idle 写法。"""
            return LifecycleContext.IDLE if value == "idle" else value

    info: Info = Field(default_factory=Info, description="插件注册表项")

    # ── 运行时（只写 live；勿写工作区壳）──
    _plugin: BasePlugin | None = PrivateAttr(default=None)
    _plugin_cls: type[BasePlugin] | None = PrivateAttr(default=None)
    _config: PluginConfig | None = PrivateAttr(default=None)  # 插件自有配置实例
    _degraded_wants: list[str] = PrivateAttr(default_factory=list)
    # 来源搜索根：本地为 src，已安装包为 site-packages；由 discover.refresh 写入。
    _project_dir: Path | None = PrivateAttr(default=None)

    @virtual_field("info.display_name")
    def compute_display_name(self) -> str:
        """按当前语言选择已安装插件的展示名称，缺失时回退到插件标识。"""
        return (
            PluginMeta._pick_str(self.info.display_name_i18n) or self.info.plugin_name
        )

    @virtual_field("info.description")
    def compute_description(self) -> str:
        """按当前语言及回退顺序生成已安装插件的描述文本。"""
        return PluginMeta._pick_str(self.info.description_i18n)

    @virtual_field("info.tags")
    def compute_tags(self) -> list[str]:
        """按当前语言及回退顺序生成已安装插件的展示标签。"""
        return PluginMeta._pick_tags(self.info.tags_i18n)

    @trigger_field("info.enable", finish_on_cancel=True)
    async def on_enable(self) -> None:
        """将启用触发器交给宿主插件管理器，激活当前插件及所需依赖。"""
        from app.core.plugin import Plugin

        await Plugin.enable(self)

    @trigger_field("info.disable", finish_on_cancel=True)
    async def on_disable(self) -> None:
        """将停用触发器交给宿主插件管理器，协调当前插件及依赖者的停用。"""
        from app.core.plugin import Plugin

        await Plugin.disable(self)

    @trigger_field("info.reload", finish_on_cancel=True)
    async def on_reload(self) -> None:
        """将重载触发器交给宿主插件管理器，按重载语义重新建立当前插件实例。"""
        from app.core.plugin import Plugin

        await Plugin.reload(self)

    @trigger_field("info.uninstall", finish_on_cancel=True)
    async def on_uninstall(self) -> None:
        """将卸载触发器交给宿主插件管理器，移除当前插件及其配置。"""
        from app.core.plugin import Plugin

        await Plugin.uninstall(self)

    def _lifecycle_busy(self) -> bool:
        """××中不可开闸。"""
        return self.effective.info.state in {
            PluginState.LOADING,
            PluginState.ENABLING,
            PluginState.DISABLING,
            PluginState.RELOADING,
            PluginState.UNLOADING,
        }

    @ui_visibility("info.enable")
    def _vis_enable(self) -> UiVisibility:
        """仅禁用 / runtime 故障可启用。"""
        info = self.effective.info
        if info.is_core or self._lifecycle_busy():
            return UiVisibility.DISABLE
        if info.state in {PluginState.DISABLED, PluginState.FAULT_RUNTIME}:
            return UiVisibility.SHOW
        return UiVisibility.DISABLE

    @ui_visibility("info.disable")
    def _vis_disable(self) -> UiVisibility:
        """运行中或仍留着启用意图的可停用；核心与过渡态不可。"""
        info = self.effective.info
        if info.is_core or self._lifecycle_busy():
            return UiVisibility.DISABLE
        if info.state == PluginState.ENABLED or info.enabled:
            return UiVisibility.SHOW
        return UiVisibility.DISABLE

    @ui_visibility("info.reload")
    def _vis_reload(self) -> UiVisibility:
        """已加载稳态（含 runtime 故障）可重载；核心 / load 故障 / ××中不可。"""
        info = self.effective.info
        if info.is_core or self._lifecycle_busy():
            return UiVisibility.DISABLE
        if info.state == PluginState.FAULT_LOAD:
            return UiVisibility.DISABLE
        if info.state in {
            PluginState.ENABLED,
            PluginState.DISABLED,
            PluginState.FAULT_RUNTIME,
        }:
            return UiVisibility.SHOW
        return UiVisibility.DISABLE

    @ui_visibility("info.uninstall")
    def _vis_uninstall(self) -> UiVisibility:
        """受保护、核心、本地和过渡态的插件不可卸载。"""
        info = self.effective.info
        if info.plugin_name in restricted_plugin_names():
            return UiVisibility.DISABLE
        if info.is_core or info.is_local or self._lifecycle_busy():
            return UiVisibility.DISABLE
        if info.state in {
            PluginState.ENABLED,
            PluginState.DISABLED,
            PluginState.FAULT_LOAD,
            PluginState.FAULT_RUNTIME,
        }:
            return UiVisibility.SHOW
        return UiVisibility.DISABLE


class PluginRegistryCollection(ConfigCollection[PluginRecord]):
    """插件注册表集合，提供按插件名查找的专用接口。"""

    _default_entry_types: ClassVar[tuple[type[ConfigNode], ...]] = (PluginRecord,)

    def by_name(self, name: str) -> PluginRecord | None:
        """按 ``plugin_name`` 查找注册表项；没有匹配项时返回 ``None``。"""
        for record in self.values():
            if record.info.plugin_name == name:
                return record
        return None


class PluginReleaseNote(BaseModel):
    """数据站提供的单个发行版本的 Markdown 更新说明。"""

    version: str
    body: str


class PluginChangelogVersions(BaseModel):
    """各页签使用的版本键，共享目录正文并按 PEP 440 匹配安装版本。"""

    target: str | None = None
    installed: str | None = None
    updates: list[str] = Field(default_factory=list)


class PluginMeta(ConfigEntry):
    """插件目录（市场）条目：刷新写入；install Trigger 开闸安装。

    展示字段：隐藏 ``*_i18n`` 字典 + Virtual 按 ``setting.language.locale`` 暴露。
    """

    class Info(ConfigGroup):
        package_name: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="包名"
        )
        plugin_name: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="插件名"
        )
        version: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="版本"
        )
        changelog: Annotated[
            list[PluginReleaseNote], ui(visibility=UiVisibility.DISABLE)
        ] = Field(default_factory=list, description="最近五个发行版本内的更新说明")
        changelog_versions: Annotated[
            Virtual[PluginChangelogVersions], ui(visibility=UiVisibility.DISABLE)
        ] = None
        docs_url: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="文档 URL"
        )
        homepage: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="主页 URL"
        )
        repository: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="源码仓库 URL"
        )
        author: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="作者"
        )
        license: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
            default="", description="许可证"
        )
        requires_dist: Annotated[list[str], ui(visibility=UiVisibility.DISABLE)] = (
            Field(default_factory=list, description="Requires-Dist 列表")
        )
        display_name_i18n: Annotated[
            dict[str, str], ui(visibility=UiVisibility.HIDE)
        ] = Field(default_factory=dict, description="展示名 i18n 字典")
        description_i18n: Annotated[
            dict[str, str], ui(visibility=UiVisibility.HIDE)
        ] = Field(default_factory=dict, description="描述 i18n 字典")
        tags_i18n: Annotated[dict[str, list[str]], ui(visibility=UiVisibility.HIDE)] = (
            Field(default_factory=dict, description="标签 i18n 字典")
        )
        display_name: Annotated[Virtual[str], ui(visibility=UiVisibility.DISABLE)] = (
            None
        )
        description: Annotated[Virtual[str], ui(visibility=UiVisibility.DISABLE)] = None
        tags: Annotated[Virtual[list[str]], ui(visibility=UiVisibility.DISABLE)] = None
        icon_png: Annotated[str | None, ui(visibility=UiVisibility.DISABLE)] = Field(
            default=None, description="市场发布版本的 PNG 头像"
        )
        publisher_organization: Annotated[
            str | None, ui(visibility=UiVisibility.DISABLE)
        ] = Field(default=None, description="官方目录核对的 PyPI 组织")
        # 从当前注册记录投影安装版本，随安装结果回读，不写入市场目录。
        installed_version: Annotated[
            Virtual[str | None], ui(visibility=UiVisibility.DISABLE)
        ] = None
        # 同一市场发行包存在更高版本时允许升级，操作权限另由触发器 UI 属性声明。
        update_available: Annotated[
            Virtual[bool], ui(visibility=UiVisibility.DISABLE)
        ] = None
        install: Trigger = Field(default=None, description="安装（写 True 开闸）")

    info: Info = Field(default_factory=Info, description="目录项")

    @staticmethod
    def _locale_fallbacks() -> tuple[str, ...]:
        """名称、描述和标签使用同一回退顺序，兼容插件旧词表的别名。"""
        fallbacks = {
            "zh-CN": ("zh-CN", "zh_CN", "en-US", "en"),
            "zh-TW": ("zh-TW", "zh_TW", "zh-CN", "zh_CN", "en-US", "en"),
            "en-US": ("en-US", "en"),
            "ja-JP": ("ja-JP", "ja", "en-US", "en"),
            "de-DE": ("de-DE", "de_DE", "de", "en-US", "en"),
            "sv-SE": ("sv-SE", "sv_SE", "sv", "en-US", "en"),
        }
        return fallbacks.get(plugin_locale.get(), fallbacks["en-US"])

    @staticmethod
    def _pick_str(mapping: dict[str, str]) -> str:
        """按当前语言和固定回退顺序选择非空文本，均缺失时返回空串。"""
        for key in PluginMeta._locale_fallbacks():
            value = mapping.get(key)
            if isinstance(value, str) and value:
                return value
        return ""

    @staticmethod
    def _pick_tags(mapping: dict[str, list[str]]) -> list[str]:
        """按当前语言和固定回退顺序选择非空标签列表，返回独立副本，无可用标签时返回空列表。"""
        for key in PluginMeta._locale_fallbacks():
            value = mapping.get(key)
            if isinstance(value, list) and value:
                return list(value)
        return []

    @virtual_field("info.display_name")
    def compute_display_name(self) -> str:
        """从市场条目的多语言名称中选择当前请求对应的展示文本。"""
        return self._pick_str(self.info.display_name_i18n)

    @virtual_field("info.description")
    def compute_description(self) -> str:
        """从市场条目的多语言描述中选择当前请求对应的展示文本。"""
        return self._pick_str(self.info.description_i18n)

    @virtual_field("info.tags")
    def compute_tags(self) -> list[str]:
        """从市场条目的多语言标签中选择当前请求对应的展示列表。"""
        return self._pick_tags(self.info.tags_i18n)

    def _installed_record(self) -> PluginRecord | None:
        """按插件或发行身份查找当前实现，已确认移除的记录按待安装处理。"""
        from app.core.config import Config

        info = self.effective.info
        record = Config.plugin_registry.by_name(info.plugin_name)
        if record is None:
            package = canonicalize_name(info.package_name)
            record = next(
                (
                    item
                    for item in Config.plugin_registry.values()
                    if canonicalize_name(item.info.package_name) == package
                ),
                None,
            )
        if (
            record is not None
            and record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
        ):
            return None
        return record

    @virtual_field("info.installed_version")
    def compute_installed_version(self) -> str | None:
        """返回当前实现的版本，供市场与插件中心共同展示升级前后的版本。"""
        record = self._installed_record()
        return record.info.version if record is not None else None

    def _installed_package_version(self) -> Version | None:
        """只返回同一市场发行包的有效安装版本，本地源码与核心插件不参与。"""
        record = self._installed_record()
        if record is None:
            return None
        info, installed = self.effective.info, record.effective.info
        if (
            installed.is_core
            or installed.is_local
            or installed.source != "installed"
            or info.plugin_name != installed.plugin_name
            or canonicalize_name(info.package_name)
            != canonicalize_name(installed.package_name)
        ):
            return None
        try:
            return Version(installed.version)
        except InvalidVersion:
            return None

    @virtual_field("info.changelog_versions")
    def compute_changelog_versions(self) -> PluginChangelogVersions:
        """按市场目标和本机发行身份选取安装、回看及跨版本升级所需的说明。"""
        selected = PluginChangelogVersions()
        info = self.effective.info
        if not info.changelog:
            return selected
        target = Version(info.version)
        installed = self._installed_package_version()
        for note in info.changelog:
            version = Version(note.version)
            if version == target:
                selected.target = note.version
            if installed is not None:
                if installed == version:
                    selected.installed = note.version
                elif installed < version <= target:
                    selected.updates.append(note.version)
        return selected

    @virtual_field("info.update_available")
    def compute_update_available(self) -> bool:
        """按 PEP 440 比较同一市场插件的版本，核心与本地实现由各自源码维护。"""
        installed = self._installed_package_version()
        if installed is None:
            return False
        try:
            info = self.effective.info
            minimum = config_signal_adapter_minimum(info.plugin_name)
            return Version(info.version) > installed or (
                minimum is not None and installed < minimum
            )
        except InvalidVersion:
            return False

    @ui_visibility("info.install")
    def _vis_install(self) -> UiVisibility:
        """允许新装与更新版本安装，生命周期处理中保持安装触发器禁用。"""
        record = self._installed_record()
        if record is None:
            return UiVisibility.SHOW
        if record._lifecycle_busy():
            return UiVisibility.DISABLE
        return (
            UiVisibility.SHOW
            if self.compute_update_available()
            else UiVisibility.DISABLE
        )

    @trigger_field("info.install", finish_on_cancel=True)
    async def on_install(self) -> None:
        """执行前复查市场条目的安装权限，再复用预检、安装及升级加载流程。"""
        from app.core.plugin import Plugin
        from app.mystery.gate import is_unlocked
        from app.plugin.errors import PluginPrecheckError

        if self._vis_install() != UiVisibility.SHOW:
            raise PluginPrecheckError("当前插件不可安装或升级，请刷新市场后重试")
        # 受控插件与市场可见性同源，绕过市场的直接安装请求同样被拒。
        if self.effective.info.plugin_name in restricted_plugin_names():
            if not is_unlocked():
                raise PluginPrecheckError("该插件需要先在神秘入口解锁后才能安装")
        await Plugin.install(self)
