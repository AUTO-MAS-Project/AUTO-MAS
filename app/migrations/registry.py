"""用户数据总清单（Data Registry）。

本模块仅依赖 Python 标准库，不导入业务模型、插件或运行时单例。
所有持久化数据路径（``config/``、``data/``、``history/``）在此集中登记，
避免迁移、备份与文档各自维护一份路径表而发生漂移。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DataCategory = Literal[
    "host_single",  # 宿主单文件配置
    "plugin_collection",  # 混装业务集合
    "plugin_private",  # 插件专属设置与运行目录（内部格式归插件自己）
    "sqlite_db",  # SQLite 数据库
    "history_assets",  # 历史附件、截图、录像目录（仅移路径或改索引，不整包读入内存）
    "legacy_only",  # 仅保留给 legacy 一次性导入的历史文件
]

DATA_DIRECTORIES: tuple[str, ...] = ("config", "data", "history")


@dataclass(frozen=True)
class DataSpec:
    """一项持久化用户数据的声明。"""

    key: str
    relative_path: str
    category: DataCategory
    backup: bool = True
    description: str = ""


DATA_REGISTRY: tuple[DataSpec, ...] = (
    # 1. 宿主单文件配置
    DataSpec(
        key="setting",
        relative_path="config/setting.yaml",
        category="host_single",
        description="全局应用设置",
    ),
    DataSpec(
        key="queues",
        relative_path="config/queues.yaml",
        category="host_single",
        description="调度队列与对托管/账号 UID 的引用",
    ),
    DataSpec(
        key="plugin_registry",
        relative_path="config/plugin_registry.yaml",
        category="host_single",
        description="插件安装记录与启停意愿",
    ),
    DataSpec(
        key="plugin_catalog",
        relative_path="config/plugin_catalog.yaml",
        category="host_single",
        backup=False,
        description="插件市场缓存（可重新拉取）",
    ),
    # 2. 多实例业务集合（含插件定义记录）
    DataSpec(
        key="scripts",
        relative_path="config/scripts.yaml",
        category="plugin_collection",
        description="托管及其嵌套账号配置",
    ),
    DataSpec(
        key="plans",
        relative_path="config/plans.yaml",
        category="plugin_collection",
        description="周计划 / 任务计划配置",
    ),
    DataSpec(
        key="games",
        relative_path="config/games.yaml",
        category="plugin_collection",
        description="游戏目标、设备与删除占位",
    ),
    DataSpec(
        key="plugin_tools",
        relative_path="config/plugin_tools.yaml",
        category="plugin_collection",
        description="插件工具配置",
    ),
    # 3. 插件专属配置与磁盘目录
    DataSpec(
        key="plugin_private_configs",
        relative_path="config/plugins",
        category="plugin_private",
        description="各插件独立 YAML 设置，由插件自身维护迁移",
    ),
    DataSpec(
        key="script_runtime_data",
        relative_path="data",
        category="plugin_private",
        description="托管与账号的外部运行数据目录（宿主不解释内部格式，仅保身份不误删）",
    ),
    # 4. SQLite 数据库与历史附件目录
    DataSpec(
        key="database",
        relative_path="data/data.db",
        category="sqlite_db",
        description="Alembic 版本账本（alembic_version）与 legacy version 表",
    ),
    DataSpec(
        key="history_database",
        relative_path="data/history.db",
        category="sqlite_db",
        description="任务历史记录数据库（records / attachments / pending_files）",
    ),
    DataSpec(
        key="history_assets",
        relative_path="history",
        category="history_assets",
        description="历史附件、截图与录像目录（迁移仅做路径移动或索引调整）",
    ),
    # 5. 仅用于 legacy 一次性导入的遗留文件
    DataSpec(
        key="legacy_emulators",
        relative_path="config/emulators.yaml",
        category="legacy_only",
        description="旧版模拟器配置（由 legacy/ 冻结导入）",
    ),
    DataSpec(
        key="legacy_tools",
        relative_path="config/tools.yaml",
        category="legacy_only",
        description="旧版工具配置（由 legacy/ 冻结导入）",
    ),
    DataSpec(
        key="legacy_game_sign_accounts",
        relative_path="config/game_sign_accounts.yaml",
        category="legacy_only",
        description="旧版游戏签到账号（由 legacy/ 冻结导入）",
    ),
)

_BY_KEY: dict[str, DataSpec] = {spec.key: spec for spec in DATA_REGISTRY}
_BY_RELPATH: dict[str, DataSpec] = {spec.relative_path: spec for spec in DATA_REGISTRY}


def get_data_spec(key: str) -> DataSpec:
    """按注册键取得数据声明。"""
    return _BY_KEY[key]


def unregistered_paths(paths: tuple[str, ...] | list[str]) -> list[str]:
    """返回未登记到 ``DATA_REGISTRY`` 的相对路径列表，供契约测试防漏项。"""
    return sorted(p for p in paths if p not in _BY_RELPATH)


def backup_paths(*, include_private: bool = True) -> list[str]:
    """返回参与备份的相对路径列表。"""
    return [
        spec.relative_path
        for spec in DATA_REGISTRY
        if spec.backup and (include_private or spec.category != "plugin_private")
    ]
