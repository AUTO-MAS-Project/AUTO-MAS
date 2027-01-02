"""存储无关的迁移执行上下文（文档、SQLite 与沙箱路径移动）。

本模块仅依赖 Python 标准库与 ``.registry`` / ``.pipeline``。
YAML 解析器由宿主调用方注入，保证 ``app/migrations/`` 内核与业务模型、第三方库解耦。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath
from typing import Any

from .pipeline import MigrationError
from .registry import DATA_DIRECTORIES, DATA_REGISTRY, DataSpec

DocLoader = Callable[[str], dict[str, Any]]
DocDumper = Callable[[dict[str, Any]], str]


def _default_json_dumper(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


class MigrationContext:
    """向单个迁移步骤 ``upgrade(ctx)`` 暴露的沙箱化数据操作接口。"""

    def __init__(
        self,
        data_root: Path,
        *,
        registry: tuple[DataSpec, ...] = DATA_REGISTRY,
        allowed_roots: tuple[str, ...] = DATA_DIRECTORIES,
        yaml_loader: DocLoader | None = None,
        yaml_dumper: DocDumper | None = None,
        json_loader: DocLoader = json.loads,
        json_dumper: DocDumper = _default_json_dumper,
    ) -> None:
        self.data_root = data_root.resolve()
        self._by_key = {spec.key: spec for spec in registry}
        self._allowed_roots = frozenset(allowed_roots)
        self._yaml_loader = yaml_loader
        self._yaml_dumper = yaml_dumper
        self._json_loader = json_loader
        self._json_dumper = json_dumper

    def resolve_path(self, relative_path: str) -> Path:
        """解析并校验相对路径，拒绝绝对路径、``..`` 穿越及未登记顶层目录。"""
        if not relative_path or "\\" in relative_path:
            raise MigrationError(f"非法迁移相对路径: {relative_path!r}")
        pure = PurePosixPath(relative_path)
        if pure.is_absolute() or any(part == ".." for part in pure.parts):
            raise MigrationError(f"禁止越界或使用绝对路径: {relative_path!r}")
        if not pure.parts or pure.parts[0] not in self._allowed_roots:
            raise MigrationError(
                f"路径顶层目录不在允许清单 {sorted(self._allowed_roots)} 内: {relative_path!r}"
            )
        resolved = (self.data_root / Path(*pure.parts)).resolve()
        try:
            resolved.relative_to(self.data_root)
        except ValueError as exc:
            raise MigrationError(f"路径逃逸出 data_root: {relative_path!r}") from exc
        return resolved

    def resolve_key(self, key: str) -> Path:
        """按 ``DATA_REGISTRY`` 键取得受沙箱保护的实际路径。"""
        spec = self._by_key.get(key)
        if spec is None:
            raise MigrationError(f"未在 DATA_REGISTRY 中登记的数据键: {key!r}")
        return self.resolve_path(spec.relative_path)

    def exists(self, key_or_path: str) -> bool:
        target = (
            self.resolve_key(key_or_path)
            if key_or_path in self._by_key
            else self.resolve_path(key_or_path)
        )
        return target.exists()

    def _codec_for(self, path: Path) -> tuple[DocLoader, DocDumper]:
        suffix = path.suffix.lower()
        if suffix == ".json":
            return self._json_loader, self._json_dumper
        if suffix in (".yaml", ".yml"):
            if self._yaml_loader is None or self._yaml_dumper is None:
                raise MigrationError(
                    f"读写 YAML 文件需要调用方注入 yaml_loader / yaml_dumper: {path.name}"
                )
            return self._yaml_loader, self._yaml_dumper
        raise MigrationError(f"不支持的文档格式: {path.name}")

    def read_doc(self, key: str) -> dict[str, Any] | None:
        """读取指定键对应的 JSON/YAML 对象；文件不存在时返回 ``None``。"""
        path = self.resolve_key(key)
        if not path.is_file():
            return None
        loader, _ = self._codec_for(path)
        document = loader(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise MigrationError(f"配置文档顶层必须为对象: {path.name}")
        return document

    def write_doc(self, key: str, document: dict[str, Any]) -> bool:
        """原子写入 JSON/YAML 对象；内容未变化时零写入并返回 ``False``。"""
        if not isinstance(document, dict):
            raise MigrationError(f"配置文档顶层必须为对象: {key!r}")
        path = self.resolve_key(key)
        _, dumper = self._codec_for(path)
        rendered = dumper(document)
        if path.is_file() and path.read_text(encoding="utf-8") == rendered:
            return False

        path.parent.mkdir(parents=True, exist_ok=True)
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

    @contextmanager
    def sqlite(self, key: str) -> Iterator[sqlite3.Connection]:
        """在事务上下文中打开已登记的 SQLite 数据库（成功提交，异常回滚）。"""
        path = self.resolve_key(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn:
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def move_path(self, src_rel: str, dst_rel: str) -> bool:
        """在沙箱目录内移动文件或目录；源不存在时返回 ``False``。"""
        src = self.resolve_path(src_rel)
        dst = self.resolve_path(dst_rel)
        if not src.exists():
            return False
        if dst.exists():
            raise MigrationError(f"目标路径已存在，拒绝覆盖: {dst_rel!r}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(src, dst)
        except OSError:
            shutil.move(str(src), str(dst))
        return True
