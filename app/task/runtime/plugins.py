"""按已启用的插件声明生成运行清单，执行端只装配本轮依赖。"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from importlib import import_module
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame

from .services import WorkerPlugin

if TYPE_CHECKING:
    from app.models.config import ScriptEntry
    from app.models.task import TaskScriptItem


def _uses_services(cls: type) -> bool:
    return bool(
        getattr(cls, "requires", ())
        or getattr(cls, "wants", ())
        or getattr(cls, "provides_services", None)
    )


def service_plan(plugin, request, specs):
    for phase in ("before", "after"):
        if phase == "after" and _uses_services(plugin):
            yield (
                request.get("plugin_name") or plugin.__name__,
                plugin,
                request.get("plugin_config"),
            )
        for item in specs:
            if item.get("phase", "before") == phase:
                yield (
                    item["name"],
                    _import_plugin_class(item["module"]),
                    item.get("config"),
                )


def _import_plugin_class(spec: str) -> type:
    module, _, name = spec.partition(":")
    return getattr(import_module(module), name or "PLUGIN")


async def _enable_worker_plugin(
    *,
    name: str,
    plugin_cls: type,
    config_payload: Frame | None,
    configs: Frame | None = None,
    service_registry: object,
    worker_plugin: WorkerPlugin,
    max_operations: int,
) -> tuple[str, object, object]:
    from app.core import BackgroundTaskManager

    plugin_config = None
    config_cls = getattr(plugin_cls, "config_class", None)
    if config_cls is not None:
        managed = (configs or {}).get(name)
        from .config_client import ConfigClient

        if managed and (client := ConfigClient.current()) is not None:
            plugin_config = client.mount(cls=config_cls, view=managed)
        else:
            if config_payload is None:
                raise SessionUnavailable("缺少服务插件配置")
            plugin_config = config_cls.build(payload=config_payload)
            await plugin_config.activate()
    instance = plugin_cls(config=plugin_config)
    bg_group = BackgroundTaskManager.register_group(
        f"worker-plugin:{name}:{uuid4()}",
        max_running=max_operations,
        max_retained=max_operations,
    )
    try:
        instance.bind_background_tasks(bg_group)
        instance.bind_services(worker_plugin.services)
        await instance.pre_enable()
        from app.plugin.execution import enable_services

        await enable_services(instance, service_registry, owner=name)
    except BaseException:
        service_registry.unregister_owner(name)
        await BackgroundTaskManager.unregister_group(bg_group)
        raise
    return name, instance, bg_group


def collect_worker_game_modules(
    entry: "ScriptEntry",
    script: "TaskScriptItem",
    reserved_game: Frame | None = None,
) -> set[str]:
    """收集本次任务（托管及本次账号）实际绑定的客户端游戏适配器顶层模块名。"""
    from app.config import UiVisibility
    from app.core import Config

    modules: set[str] = set()
    if reserved_game is not None:
        for key in ("config", "control"):
            pair = reserved_game.get(key)
            if isinstance(pair, (list, tuple)) and pair and pair[0]:
                modules.add(str(pair[0]).split(".", 1)[0])

    # 独立账号可能在运行期通过 acquire_user_game 绑定不同的客户端游戏适配器。
    game_config = getattr(Config, "GameConfig", None)
    if game_config is None:
        return modules
    for user in script.users.values():
        owner = entry.users.get(user.info.user_id)
        if (
            owner is None
            or owner._ui_visibility("game", "game_id") == UiVisibility.HIDE
        ):
            continue
        binding = getattr(owner, "game", None)
        if binding is None or binding.game_id in ("-", "@parent"):
            continue
        game = game_config.get(binding.game_id)
        if game is None or game.info.type != "client":
            continue
        modules.add(type(game).__module__.split(".", 1)[0])
        control = getattr(game, "_control", None)
        if control is not None:
            modules.add(type(control).__module__.split(".", 1)[0])
    return modules


def collect_worker_local_plugins(
    plugin_names: Iterable[str],
    import_names: Iterable[str] = (),
    *,
    installed: set[str] | None = None,
) -> list[Frame]:
    """核对并收集本次子执行器实际用到的本地源码插件入口。

    仅检查本次任务依赖的插件（专项、依赖服务及实际绑定的游戏适配器）；
    先检查待重载状态再判断来源，避免移走本地覆盖或修改源码后，
    宿主与分身运行不同版本的插件。
    """
    from app.core import Plugin
    from app.plugin.types import PluginCodeDrift, PluginState

    wanted_names = {name for name in plugin_names if name}
    wanted_imports = {name for name in import_names if name}
    if not wanted_names and not wanted_imports:
        return []
    entries: list[Frame] = []
    seen: set[tuple[str, str]] = set()
    for record in Plugin.list_plugins():
        if record.info.state != PluginState.ENABLED or record.info.is_core:
            continue
        import_name = str(record.info.import_name or "").strip()
        if record.info.plugin_name not in wanted_names and (
            not import_name or import_name not in wanted_imports
        ):
            continue
        # 必须在过滤 source == "local" 之前检查：移走本地覆盖目录后，
        # 发现流程会把来源切回安装包并标为 NEEDS_RELOAD，此时宿主仍跑旧代码。
        if record.info.code_drift == PluginCodeDrift.NEEDS_RELOAD:
            raise SessionUnavailable(
                f"插件 `{record.info.plugin_name}` 已变动但尚未重载，请先重载插件后再使用桌面分身"
            )
        if record.info.source != "local":
            if installed is not None and import_name:
                installed.add(import_name)
            continue
        if not import_name or record._project_dir is None:
            continue
        project_dir = record._project_dir.resolve()
        if not project_dir.is_dir():
            continue
        key = (import_name, os.path.normcase(str(project_dir)))
        if key in seen:
            continue
        seen.add(key)
        entries.append({"name": import_name, "import_root": str(project_dir)})
    return entries


def collect_worker_import_roots(local_plugins: Iterable[Frame] = ()) -> list[str]:
    """收集子执行器导入根目录，仅前置本次实际用到的本地源码插件目录。"""
    roots: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        if not raw:
            return
        resolved = os.path.abspath(raw)
        key = os.path.normcase(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)

    for item in local_plugins:
        add(str(item["import_root"]))
    for path in sys.path:
        add(path)
    return roots


def collect_service_plugins(
    entry: "ScriptEntry",
) -> tuple[str | None, list[Frame], Frame | None]:
    """收集当前托管适配器在子执行器内所需的已启用依赖服务/引擎插件（含脱敏只读配置）。"""
    from app.config.task_projection import task_snapshot
    from app.core import Plugin
    from app.models.notification import report_view
    from app.plugin.base.extension import ExtensionPlugin
    from app.plugin.base.game import GameAdapterPlugin
    from app.plugin.base.script import ScriptAdapterPlugin
    from app.plugin.types import PluginState

    enabled = [
        record
        for record in Plugin.list_plugins()
        if record.info.state == PluginState.ENABLED
        and record._plugin_cls is not None
        and not record.info.is_core
    ]
    root_record = None
    for record in enabled:
        registration = Plugin.registered_script(record)
        if registration is not None and registration[1].script_type is type(entry):
            root_record = record
            break
    if root_record is None:
        return None, [], None

    provider_by_service: dict[str, object] = {}
    for record in enabled:
        provides = getattr(record._plugin_cls, "provides_services", None) or {}
        for service_name in provides:
            provider_by_service[service_name] = record

    ordered: list[tuple[object, str]] = []
    visited: set[UUID] = {root_record.uid}
    visiting: set[UUID] = set()

    def visit_upstream(record: object, phase: str) -> None:
        uid = record.uid
        if uid in visited or uid in visiting:
            return
        cls = record._plugin_cls
        if cls is None or issubclass(cls, GameAdapterPlugin):
            return
        visiting.add(uid)
        for service_name in (*record.info.requires, *record.info.wants):
            provider = provider_by_service.get(service_name)
            if provider is not None:
                visit_upstream(provider, phase)
        visiting.remove(uid)
        visited.add(uid)
        ordered.append((record, phase))

    for service_name in (*root_record.info.requires, *root_record.info.wants):
        provider = provider_by_service.get(service_name)
        if provider is not None:
            visit_upstream(provider, "before")

    # 依赖当前脚本服务的扩展必须在根插件之后启用。
    provided_services = set(
        (getattr(root_record._plugin_cls, "provides_services", None) or {}).keys()
    )
    grown = bool(provided_services)
    while grown:
        grown = False
        for record in enabled:
            if record.uid in visited:
                continue
            cls = record._plugin_cls
            if (
                cls is None
                or not issubclass(cls, ExtensionPlugin)
                or issubclass(cls, (ScriptAdapterPlugin, GameAdapterPlugin))
            ):
                continue
            provides = getattr(cls, "provides_services", None) or {}
            if not provides:
                continue
            deps = (*record.info.requires, *record.info.wants)
            if not any(svc in provided_services for svc in deps):
                continue
            for service_name in deps:
                provider = provider_by_service.get(service_name)
                if provider is not None and provider.uid not in visited:
                    visit_upstream(provider, "after")
            if record.uid not in visited:
                visited.add(record.uid)
                ordered.append((record, "after"))
                provided_services.update(provides.keys())
                grown = True

    serialized: list[Frame] = []
    for record, phase in ordered:
        cls = record._plugin_cls
        assert cls is not None
        serialized.append(
            {
                "name": record.info.plugin_name,
                "module": f"{cls.__module__}:{cls.__name__}",
                "phase": phase,
                "config": task_snapshot(
                    record._config, "service", excluded_groups=report_view.SOURCE_GROUPS
                )
                if record._config is not None
                else None,
            }
        )
    # 根服务也从插件配置构造，不能用托管配置或默认值替代。只下发服务所需的脱敏快照。
    cls = root_record._plugin_cls
    root_config = None
    if root_record._config is not None and _uses_services(cls):
        root_config = task_snapshot(
            root_record._config, "service", excluded_groups=report_view.SOURCE_GROUPS
        )
    return root_record.info.plugin_name, serialized, root_config
