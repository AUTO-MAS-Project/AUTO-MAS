"""共享增量基线池（BaselineStore）：按逻辑资源键沉淀校验通过的 ZIP 基线并保护 stable 锚点。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from app.utils.common.update_files import native_path


@dataclass
class BaselineRecord:
    """基线池中的单条已校验归档记录。"""

    key: str
    channel: Literal["stable", "prerelease"]
    sha256: str
    size: int
    filename: str
    updated_at: float
    version: str | None = None


class BaselineStore:
    """集中管理所有脚本与组件可复用的增量基线归档。

    - 仅收纳通过官方 SHA-256 校验（或可信直链）的完整归档；
    - 同一 ``key`` 可同时保留 ``stable`` 锚点与最新 ``prerelease``，防止测试版更新冲掉稳定版基线；
    - 按 ``max_bytes`` 执行 LRU 淘汰，优先淘汰非 stable 锚点与最久未访问条目。
    """

    INDEX_FILE = "index.json"

    def __init__(self, root: Path, *, max_bytes: int = 2048 * 1024**2) -> None:
        self._root = Path(native_path(root.resolve(), force=True))
        self._max_bytes = max(64 * 1024**2, int(max_bytes))
        self._records: dict[str, BaselineRecord] = {}
        self._loaded = False

    @property
    def root(self) -> Path:
        return self._root

    def _slot_id(self, key: str, channel: Literal["stable", "prerelease"]) -> str:
        return f"{key}::{channel}"

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        self._root.mkdir(parents=True, exist_ok=True)
        index_path = self._root / self.INDEX_FILE
        if not index_path.is_file():
            return
        try:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        items = raw.get("records", {}) if isinstance(raw, dict) else {}
        if not isinstance(items, dict):
            return
        for slot, payload in items.items():
            if not isinstance(payload, dict):
                continue
            try:
                record = BaselineRecord(
                    key=str(payload["key"]),
                    channel="prerelease"
                    if payload.get("channel") == "prerelease"
                    else "stable",
                    sha256=str(payload["sha256"]).lower(),
                    size=int(payload["size"]),
                    filename=str(payload["filename"]),
                    updated_at=float(payload.get("updated_at", 0.0)),
                    version=str(payload["version"])
                    if payload.get("version") is not None
                    else None,
                )
            except (KeyError, TypeError, ValueError):
                continue
            file_path = self._root / record.filename
            if file_path.is_file() and file_path.stat().st_size == record.size:
                self._records[slot] = record

    def _save_index(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "records": {slot: asdict(rec) for slot, rec in self._records.items()},
        }
        tmp_path = self._root / f"{self.INDEX_FILE}.tmp.{os.getpid()}"
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp_path, self._root / self.INDEX_FILE)

    def get(
        self,
        key: str,
        *,
        preferred_channel: Literal["stable", "prerelease"] | None = None,
    ) -> tuple[Path, BaselineRecord] | None:
        """按逻辑资源键查找最新可用基线（优先匹配同渠道，其次回退到另一渠道）。"""
        self._ensure_loaded()
        order: list[Literal["stable", "prerelease"]] = (
            ["prerelease", "stable"]
            if preferred_channel == "prerelease"
            else ["stable", "prerelease"]
        )
        candidates: list[tuple[str, BaselineRecord, Path]] = []
        for channel in order:
            slot = self._slot_id(key, channel)
            record = self._records.get(slot)
            if record is None:
                continue
            path = self._root / record.filename
            if path.is_file() and path.stat().st_size == record.size:
                candidates.append((slot, record, path))
            else:
                self._records.pop(slot, None)
        if not candidates:
            return None
        slot, record, path = candidates[0]
        record.updated_at = time.time()
        return path, record

    def put(
        self,
        key: str,
        source_path: Path,
        *,
        sha256: str | None = None,
        channel: Literal["stable", "prerelease"] = "stable",
        version: str | None = None,
        max_bytes: int | None = None,
    ) -> BaselineRecord:
        """原子沉淀已验证归档至共享基线池，并按容量配额执行淘汰。"""
        self._ensure_loaded()
        if not source_path.is_file():
            raise FileNotFoundError(f"基线源文件不存在: {source_path}")
        digest = (sha256 or "").strip().lower()
        if not digest:
            with source_path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        size = source_path.stat().st_size
        key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        filename = f"{key_hash}-{channel}-{digest[:16]}.zip"
        dest_path = self._root / filename
        self._root.mkdir(parents=True, exist_ok=True)
        if not (dest_path.is_file() and dest_path.stat().st_size == size):
            tmp_path = self._root / f".{filename}.tmp.{os.getpid()}"
            try:
                shutil.copyfile(source_path, tmp_path)
                os.replace(tmp_path, dest_path)
            finally:
                tmp_path.unlink(missing_ok=True)

        slot = self._slot_id(key, channel)
        previous = self._records.get(slot)
        if previous is not None and previous.filename != filename:
            old_path = self._root / previous.filename
            # 确认没有其他槽位引用该物理文件再删除
            still_used = any(
                other_slot != slot and other.filename == previous.filename
                for other_slot, other in self._records.items()
            )
            if not still_used:
                old_path.unlink(missing_ok=True)

        record = BaselineRecord(
            key=key,
            channel=channel,
            sha256=digest,
            size=size,
            filename=filename,
            updated_at=time.time(),
            version=version,
        )
        self._records[slot] = record
        self.evict(max_bytes=max_bytes)
        self._save_index()
        return record

    def total_bytes(self) -> int:
        self._ensure_loaded()
        seen: set[str] = set()
        total = 0
        for rec in self._records.values():
            if rec.filename in seen:
                continue
            seen.add(rec.filename)
            path = self._root / rec.filename
            if path.is_file():
                total += path.stat().st_size
        return total

    def list_records(self) -> list[BaselineRecord]:
        self._ensure_loaded()
        return sorted(self._records.values(), key=lambda r: r.updated_at, reverse=True)

    def evict(self, *, max_bytes: int | None = None) -> int:
        """按容量配额清理旧基线，优先淘汰 prerelease 再淘汰最旧的 stable。返回释放字节数。"""
        self._ensure_loaded()
        limit = self._max_bytes if max_bytes is None else max(0, int(max_bytes))
        current = self.total_bytes()
        if current <= limit:
            return 0
        freed = 0
        # 优先淘汰 prerelease（保护 stable 锚点），同渠道按最久未访问淘汰
        ordered = sorted(
            tuple(self._records.items()),
            key=lambda item: (
                0 if item[1].channel == "prerelease" else 1,
                item[1].updated_at,
            ),
        )
        for slot, rec in ordered:
            if current <= limit:
                break
            self._records.pop(slot, None)
            still_used = any(
                other.filename == rec.filename for other in self._records.values()
            )
            if not still_used:
                path = self._root / rec.filename
                if path.is_file():
                    file_size = path.stat().st_size
                    path.unlink(missing_ok=True)
                    current -= file_size
                    freed += file_size
        self._save_index()
        return freed

    def clear_all(self) -> int:
        """清空所有基线文件，返回释放字节数。"""
        self._ensure_loaded()
        freed = self.total_bytes()
        for rec in tuple(self._records.values()):
            (self._root / rec.filename).unlink(missing_ok=True)
        self._records.clear()
        self._save_index()
        return freed
