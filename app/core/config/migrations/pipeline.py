"""声明式版本迁移流水线：纯函数变换链、检查点推进与未来版本拒写。

本模块仅依赖 Python 标准库，不引入业务模型、插件或运行时单例。
宿主配置版本段（``v1.11 → v2.0 → ... → v2.5``）与后续单记录文档
（``schema_version: 1 → 2 → ...``）共用同一套线性执行与校验机制。
"""

from __future__ import annotations

import copy
import inspect
import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, TypeVar

TVersion = TypeVar("TVersion", str, int)
DocumentTransform = Callable[[dict[str, Any]], dict[str, Any]]
CheckpointAction = Callable[[Any], Awaitable[None] | None]


class MigrationError(ValueError):
    """版本迁移路径缺失、版本倒挂或注册图非法。"""


class UnsupportedFutureVersionError(MigrationError):
    """磁盘数据版本高于当前程序支持的目标版本，拒绝降级或覆盖。"""

    def __init__(self, current: Any, target: Any) -> None:
        super().__init__(
            f"数据版本 {current!r} 高于当前程序支持的目标版本 {target!r}，拒绝降级覆盖"
        )
        self.current = current
        self.target = target


@dataclass(frozen=True)
class VersionEdge(Generic[TVersion]):
    """一条单步迁移边 ``from_version → to_version``。"""

    from_version: TVersion
    to_version: TVersion
    name: str
    description: str = ""
    action: CheckpointAction | None = None


class VersionPipeline(Generic[TVersion]):
    """线性版本迁移注册表与检查点执行器。

    约束：
    - 每个 ``from_version`` 最多登记一条出边，避免形成难以验证的交叉跳转图。
    - 禁止成环；若无法从 ``current`` 沿唯一链路走到 ``target``，直接报 ``MigrationError``。
    - 每一步成功后才写入对应版本检查点；中途失败时数据库停在最后成功版本。
    """

    def __init__(
        self, *, target: TVersion, known_versions: tuple[TVersion, ...]
    ) -> None:
        if target not in known_versions:
            raise MigrationError(f"目标版本 {target!r} 不在已知版本序列中")
        self.target = target
        self.known_versions = known_versions
        self._rank: dict[TVersion, int] = {
            ver: idx for idx, ver in enumerate(known_versions)
        }
        self._edges: dict[TVersion, VersionEdge[TVersion]] = {}

    def register(
        self,
        from_version: TVersion,
        to_version: TVersion,
        *,
        name: str,
        description: str = "",
        action: CheckpointAction | None = None,
    ) -> VersionEdge[TVersion]:
        """登记单步迁移边，立即校验无重复、无倒退、无跳级成环。"""
        if from_version not in self._rank:
            raise MigrationError(f"未知源版本: {from_version!r}")
        if to_version not in self._rank:
            raise MigrationError(f"未知目标版本: {to_version!r}")
        if self._rank[to_version] <= self._rank[from_version]:
            raise MigrationError(
                f"迁移边必须向前推进: {from_version!r} → {to_version!r}"
            )
        if from_version in self._edges:
            raise MigrationError(f"源版本 {from_version!r} 已登记出边")
        edge = VersionEdge(
            from_version=from_version,
            to_version=to_version,
            name=name,
            description=description,
            action=action,
        )
        self._edges[from_version] = edge
        return edge

    def step(
        self,
        from_version: TVersion,
        to_version: TVersion,
        *,
        name: str | None = None,
        description: str = "",
    ) -> Callable[[CheckpointAction], CheckpointAction]:
        """装饰器形式登记单步检查点动作。"""

        def decorator(fn: CheckpointAction) -> CheckpointAction:
            self.register(
                from_version,
                to_version,
                name=name or fn.__name__,
                description=description,
                action=fn,
            )
            return fn

        return decorator

    def plan(
        self, current: TVersion, target: TVersion | None = None
    ) -> list[VersionEdge[TVersion]]:
        """计算从 ``current`` 到 ``target`` 的唯一线性迁移步骤。"""
        goal = self.target if target is None else target
        if goal not in self._rank:
            raise MigrationError(f"未知目标版本: {goal!r}")
        if current not in self._rank:
            raise MigrationError(f"不支持的数据版本: {current!r}")
        if self._rank[current] > self._rank[goal]:
            raise UnsupportedFutureVersionError(current, goal)
        if current == goal:
            return []

        steps: list[VersionEdge[TVersion]] = []
        cursor = current
        seen: set[TVersion] = set()
        while cursor != goal:
            if cursor in seen:
                raise MigrationError(f"迁移链存在环: {cursor!r}")
            seen.add(cursor)
            edge = self._edges.get(cursor)
            if edge is None:
                raise MigrationError(f"缺少从 {cursor!r} 到 {goal!r} 的迁移步骤")
            if self._rank[edge.to_version] > self._rank[goal]:
                raise MigrationError(
                    f"迁移步骤 {edge.from_version!r} → {edge.to_version!r} 越过了目标版本 {goal!r}"
                )
            steps.append(edge)
            cursor = edge.to_version
        return steps

    @staticmethod
    def write_sqlite_checkpoint(database_path: Path, version: str) -> None:
        """原子提交单个 SQLite 数据版本检查点。"""
        with closing(sqlite3.connect(database_path)) as database:
            database.execute("UPDATE version SET v = ?", (version,))
            database.commit()

    async def run_checkpoints(
        self,
        *,
        current: TVersion,
        database_path: Path,
        context: Any = None,
        target: TVersion | None = None,
        action_overrides: dict[str, CheckpointAction] | None = None,
    ) -> TVersion:
        """按顺序执行迁移步骤并在每步成功后推进 SQLite 检查点。

        ``action_overrides`` 允许测试或调用方按步骤名注入动作而不修改全局注册表。
        """
        steps = self.plan(current, target)
        version = current
        for edge in steps:
            fn = (action_overrides or {}).get(edge.name, edge.action)
            if fn is not None:
                result = fn(context)
                if inspect.isawaitable(result):
                    await result
            self.write_sqlite_checkpoint(database_path, str(edge.to_version))
            version = edge.to_version
        return version


class DocumentPipeline:
    """面向单条 JSON/YAML 配置文档的纯函数迁移链（``v(n) → v(n+1)``）。

    设计约束：
    - 迁移函数只操作深拷贝后的原始 ``dict``，禁止修改入参，也无需导入业务模型。
    - 每条文档自带版本键（默认 ``schema_version``），缺失时按 ``initial_version`` 处理。
    - 遇到高于 ``target`` 的文档版本直接拒绝，防止旧版本程序覆盖新字段。
    """

    def __init__(
        self,
        *,
        target: int | None = None,
        version_key: str = "schema_version",
        initial_version: int = 1,
    ) -> None:
        if target is not None and target < initial_version:
            raise MigrationError(
                f"目标版本 {target} 不能低于初始版本 {initial_version}"
            )
        self._explicit_target = target
        self.version_key = version_key
        self.initial_version = initial_version
        self._steps: dict[int, tuple[int, DocumentTransform]] = {}

    @property
    def target(self) -> int:
        """未显式指定时，由已登记迁移步骤自动推导目标版本（零手动维护）。"""
        if self._explicit_target is not None:
            return self._explicit_target
        if not self._steps:
            return self.initial_version
        return max(dest for dest, _ in self._steps.values())

    def add_step(self, fn: DocumentTransform) -> DocumentTransform:
        """按当前链尾自动追加下一跳纯函数（无需手写版本号）。"""
        src = (
            self.initial_version
            if not self._steps
            else max(dest for dest, _ in self._steps.values())
        )
        dest = src + 1
        if self._explicit_target is not None and dest > self._explicit_target:
            raise MigrationError(
                f"追加步骤 {src} → {dest} 超过了显式目标版本 {self._explicit_target}"
            )
        self._steps[src] = (dest, fn)
        return fn

    @property
    def target(self) -> int:
        """未显式指定时，由已登记迁移步骤自动推导目标版本（零手动维护）。"""
        if self._explicit_target is not None:
            return self._explicit_target
        if not self._steps:
            return self.initial_version
        return max(dest for dest, _ in self._steps.values())

    def add_step(self, fn: DocumentTransform) -> DocumentTransform:
        """按当前链尾自动追加下一跳纯函数（无需手写版本号）。"""
        src = (
            self.initial_version
            if not self._steps
            else max(dest for dest, _ in self._steps.values())
        )
        dest = src + 1
        if self._explicit_target is not None and dest > self._explicit_target:
            raise MigrationError(
                f"追加步骤 {src} → {dest} 超过了显式目标版本 {self._explicit_target}"
            )
        self._steps[src] = (dest, fn)
        return fn

    def step(
        self, from_version: int, to_version: int | None = None
    ) -> Callable[[DocumentTransform], DocumentTransform]:
        """登记单步文档纯函数变换，默认递增 1。"""
        dest = from_version + 1 if to_version is None else to_version
        if dest <= from_version:
            raise MigrationError(f"文档迁移步骤必须递增: {from_version} → {dest}")
        if from_version in self._steps:
            raise MigrationError(f"文档源版本 {from_version} 已登记迁移函数")

        def decorator(fn: DocumentTransform) -> DocumentTransform:
            self._steps[from_version] = (dest, fn)
            return fn

        return decorator

    def migrate(
        self, document: dict[str, Any], *, target: int | None = None
    ) -> dict[str, Any]:
        """在不修改入参的前提下将文档按线性链迁移至 ``target``。"""
        goal = self.target if target is None else target
        raw_version = document.get(self.version_key, self.initial_version)
        if not isinstance(raw_version, int) or isinstance(raw_version, bool):
            raise MigrationError(
                f"文档版本字段 {self.version_key!r} 必须为整数，收到 {raw_version!r}"
            )
        if raw_version > goal:
            raise UnsupportedFutureVersionError(raw_version, goal)

        current = copy.deepcopy(document)
        version = raw_version
        while version < goal:
            entry = self._steps.get(version)
            if entry is None:
                raise MigrationError(f"缺少文档迁移步骤: {version} → {goal}")
            expected_next, transform = entry
            if expected_next > goal:
                raise MigrationError(
                    f"文档迁移步骤 {version} → {expected_next} 越过了目标版本 {goal}"
                )
            transformed = transform(current)
            if not isinstance(transformed, dict):
                raise MigrationError(
                    f"迁移函数 {version} → {expected_next} 必须返回 dict"
                )
            transformed[self.version_key] = expected_next
            current = transformed
            version = expected_next
        current.setdefault(self.version_key, goal)
        return current

    def migrate_file(
        self,
        path: Path,
        *,
        loader: Callable[[str], dict[str, Any]] | None = None,
        dumper: Callable[[dict[str, Any]], str] | None = None,
        backup_dir: Path | None = None,
        target: int | None = None,
    ) -> bool:
        """原子迁移单个 JSON/YAML 文件。返回是否实际改写。

        约束：
        - 文件不存在时直接返回 ``False``。
        - 版本已等于 ``target`` 且无待跑步骤时，零写入、不改文件时间戳与字节。
        - 任意解析/迁移/序列化失败都保留原件，不留下半成品临时文件。
        """
        if not path.is_file():
            return False
        goal = self.target if target is None else target
        read_fn = loader or json.loads
        write_fn = dumper or (
            lambda data: json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        )
        raw_text = path.read_text(encoding="utf-8")
        document = read_fn(raw_text)
        if not isinstance(document, dict):
            raise MigrationError(f"配置文件顶层必须为对象: {path}")

        raw_version = document.get(self.version_key, self.initial_version)
        if not isinstance(raw_version, int) or isinstance(raw_version, bool):
            raise MigrationError(
                f"文档版本字段 {self.version_key!r} 必须为整数，收到 {raw_version!r}"
            )
        if raw_version > goal:
            raise UnsupportedFutureVersionError(raw_version, goal)
        if raw_version == goal and self.version_key in document:
            return False

        migrated = self.migrate(document, target=goal)
        rendered = write_fn(migrated)

        if backup_dir is not None:
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backup_dir / path.name
            if not backup_path.exists():
                shutil.copy2(path, backup_path)

        fd, tmp_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return True


# AUTO-MAS 宿主数据版本主链（保持与现有 SQLite `version.v` 历史值完全兼容）。
KNOWN_DATA_VERSIONS: tuple[str, ...] = (
    "v1.11",
    "v2.0",
    "v2.1",
    "v2.2",
    "v2.3",
    "v2.4",
    "v2.5",
)
LATEST_DATA_VERSION = KNOWN_DATA_VERSIONS[-1]


def build_data_version_pipeline(
    *,
    clear_legacy_history: CheckpointAction | None = None,
) -> VersionPipeline[str]:
    """构造 ``v1.11 → v2.5`` 的声明式宿主数据版本主链。"""
    pipeline: VersionPipeline[str] = VersionPipeline(
        target=LATEST_DATA_VERSION,
        known_versions=KNOWN_DATA_VERSIONS,
    )
    pipeline.register(
        "v1.11",
        "v2.0",
        name="json_to_yaml",
        description="JSON→YAML 文档转换、当前类型激活及最终保存已成功",
    )
    pipeline.register(
        "v2.0",
        "v2.1",
        name="clear_legacy_history",
        description="清除旧历史存储，清理失败不推进该段版本",
        action=clear_legacy_history,
    )
    pipeline.register(
        "v2.1",
        "v2.2",
        name="pluginize_core_adapters",
        description="专项插件化，激活、载荷接手及最终保存已成功",
    )
    pipeline.register(
        "v2.2",
        "v2.3",
        name="pluginize_remaining_adapters_and_games",
        description="其余专项和游戏插件化，配置及游戏资源已成功激活并保存",
    )
    pipeline.register(
        "v2.3",
        "v2.4",
        name="new_collections_activated",
        description="新集合已通过激活和保存，提交检查点",
    )
    pipeline.register(
        "v2.4",
        "v2.5",
        name="games_and_scripts_persisted",
        description="游戏与托管均已激活并持久化",
    )
    return pipeline
