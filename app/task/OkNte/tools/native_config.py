"""暂存和发布 OK-NTE 原生配置，并记录快照恢复所需的指纹。"""

import os
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from functools import partial
from hashlib import file_digest
from pathlib import Path
from tempfile import mkdtemp

from app.utils import get_logger, io, update_files

from ..config_schema import (
    DAILY_ROUTINE_CONFIGS_FILE,
    DAILY_ROUTINE_TASK_FILE,
    _is_unsafe_path,
    _read_json_object,
    merge_missing_plugin_subconfigs,
    merge_missing_routine_items,
    validate_routine_task_file,
)

logger = get_logger("OK-NTE 原生配置")

_FRAMEWORK_CONFIG_FILES = {"ok-script.json"}
_VALIDATED_MERGE_FILES = {
    DAILY_ROUTINE_TASK_FILE.casefold(),
    DAILY_ROUTINE_CONFIGS_FILE.casefold(),
}
# 记录快照复制（links="follow"）前原生目录中确认安全（非隐藏、非符号链接、无大小写冲突）的 .json 文件名集合，
# 按 (resolved_snapshot_dir, baseline_fingerprint) 绑定，避免第二账号读取 live 时链接信息已丢失。
_SNAPSHOT_SAFE_NAMES: dict[tuple[Path, str], frozenset[str]] = {}


def _is_hidden_entry(entry: os.DirEntry[str]) -> bool:
    if entry.name.startswith("."):
        return True
    hidden_flag = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0)
    if hidden_flag:
        with suppress(OSError):
            attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
            if attrs & hidden_flag:
                return True
    return False


def list_safe_native_json_files(
    directory: Path, *, strict: bool = False
) -> dict[str, Path]:
    """收集目录中可安全参与补齐/覆写的顶层普通 .json 文件（按 casefold 键去重，跳过隐藏、符号链接、框架文件与大小写冲突）。

    ``strict=True`` 时，目录不安全或扫描触发 ``OSError`` 会直接抛出，避免把读取失败误判为无插件文件。
    """
    if _is_unsafe_path(directory):
        if strict:
            raise ValueError(f"OK-NTE 配置目录不安全: {directory}")
        return {}
    native_dir = update_files.native_path(directory, force=True)
    if not os.path.isdir(native_dir):
        if strict:
            raise FileNotFoundError(f"OK-NTE 配置目录不存在: {directory}")
        return {}
    grouped: dict[str, list[os.DirEntry[str]]] = {}
    try:
        with os.scandir(native_dir) as entries:
            for entry in entries:
                if _is_hidden_entry(entry):
                    continue
                key = entry.name.casefold()
                if not key.endswith(".json") or key in _FRAMEWORK_CONFIG_FILES:
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if _is_unsafe_path(Path(entry.path)):
                    continue
                grouped.setdefault(key, []).append(entry)
    except OSError:
        if strict:
            raise
        return {}
    result: dict[str, Path] = {}
    for key in sorted(grouped):
        items = grouped[key]
        if len(items) == 1:
            result[key] = directory / items[0].name
        else:
            names = ", ".join(sorted(item.name for item in items))
            logger.warning(f"跳过 OK-NTE 仅大小写冲突配置文件: {names}")
    return result


def collect_safe_native_json_names(directory: Path) -> frozenset[str]:
    """收集目录中可安全参与补齐/合并的顶层普通 .json 文件名（casefold 键，跳过隐藏、符号链接与大小写冲突）。"""
    return frozenset(list_safe_native_json_files(directory))


def record_snapshot_safe_names(
    snapshot_dir: Path, *, script_id: str, safe_names: frozenset[str]
) -> None:
    """将快照提交前记录的安全文件名集合绑定到已提交快照的基线指纹。"""
    snapshot = io.read_native_config_snapshot(
        snapshot_dir, expected_script_id=script_id
    )
    if snapshot is None or not snapshot.original_exists:
        return
    with suppress(OSError):
        resolved = snapshot_dir.resolve()
        for key in [k for k in _SNAPSHOT_SAFE_NAMES if k[0] == resolved]:
            _SNAPSHOT_SAFE_NAMES.pop(key, None)
        _SNAPSHOT_SAFE_NAMES[(resolved, snapshot.baseline)] = safe_names


def get_snapshot_safe_names(
    native_dir: Path | None, *, script_id: str | None = None
) -> frozenset[str] | None:
    """读取与已提交快照基线绑定的安全文件名集合；无对应快照记录时按目录现场扫描结果返回。"""
    if native_dir is None:
        return None
    snapshot = (
        io.read_native_config_snapshot(native_dir, expected_script_id=script_id)
        if script_id is not None
        else io.read_native_config_snapshot(native_dir)
    )
    if snapshot is not None:
        with suppress(OSError):
            cached = _SNAPSHOT_SAFE_NAMES.get((native_dir.resolve(), snapshot.baseline))
            if cached is not None:
                return cached
    return collect_safe_native_json_names(native_dir)


def copy_safe_native_config_dir(
    source_dir: Path,
    destination_dir: Path,
    *,
    script_id: str | None = None,
) -> None:
    """从原生/快照目录首次初始化账号或 QuickConfig 副本时，仅复制通过安全过滤的普通 .json 文件。"""
    if _is_unsafe_path(source_dir):
        return
    allowed_names = get_snapshot_safe_names(source_dir, script_id=script_id)
    source_native = update_files.native_path(source_dir, force=True)
    if not os.path.isdir(source_native):
        return
    dest_native = Path(update_files.native_path(destination_dir, force=True))
    dest_native.mkdir(parents=True, exist_ok=True)
    try:
        with os.scandir(source_native) as entries:
            items = sorted(entries, key=lambda item: (item.name.casefold(), item.name))
    except OSError:
        return
    for entry in items:
        if _is_hidden_entry(entry) or not entry.is_file(follow_symlinks=False):
            continue
        key = entry.name.casefold()
        if allowed_names is not None and key not in allowed_names:
            continue
        src = Path(entry.path)
        if _is_unsafe_path(src):
            continue
        dst = update_files.native_path(destination_dir / entry.name, force=True)
        shutil.copy2(update_files.native_path(src, force=True), dst)


def resolve_native_baseline_dir(
    snapshot_dir: Path,
    live_dir: Path,
    *,
    script_id: str,
) -> Path | None:
    """定位本次任务前的原生配置目录。

    只要存在属于当前 script_id 的已提交快照标记（Temp.ready.json），就严格只认该快照
    （original_exists=False 或空快照目录一律返回 None，绝不回退到可能已被前一账号改写的 live）。
    仅当尚无已提交快照时才回退到 live_dir。
    """
    snapshot = io.read_native_config_snapshot(
        snapshot_dir, expected_script_id=script_id
    )
    if snapshot is not None:
        if not snapshot.original_exists or _is_unsafe_path(snapshot_dir):
            return None
        native_snap = update_files.native_path(snapshot_dir, force=True)
        if not os.path.isdir(native_snap):
            return None
        with suppress(OSError):
            with os.scandir(native_snap) as entries:
                if any(not _is_hidden_entry(entry) for entry in entries):
                    return snapshot_dir
        return None

    if _is_unsafe_path(live_dir):
        return None
    native_live = update_files.native_path(live_dir, force=True)
    if os.path.isdir(native_live):
        with suppress(OSError):
            with os.scandir(native_live) as entries:
                if any(not _is_hidden_entry(entry) for entry in entries):
                    return live_dir
    return None


def backfill_missing_plugin_configs(
    staged_dir: Path,
    native_baseline: Path | None,
    *,
    script_id: str | None = None,
) -> None:
    """向暂存配置目录补齐原生目录中新安装的第三方插件 JSON 与新增插件日常项。

    - 不覆盖暂存目录中已有的同名文件（大小写不敏感）；
    - 仅补齐原生目录顶层普通非隐藏 .json 文件（跳过符号链接、框架状态文件与仅大小写冲突文件）；
    - 若两边均有 DailyRoutineTask.json / DailyRoutineTaskConfigs.json 且原生文件通过同样安全过滤，
      仅合并原生中新增的插件项，保留暂存目录已有的项顺序、开关状态与自定义值。
    """
    if native_baseline is None or _is_unsafe_path(native_baseline):
        validate_routine_task_file(staged_dir / DAILY_ROUTINE_TASK_FILE)
        return
    staged_native_str = update_files.native_path(staged_dir, force=True)
    baseline_native_str = update_files.native_path(native_baseline, force=True)
    try:
        if Path(staged_native_str).resolve() == Path(baseline_native_str).resolve():
            return
    except OSError:
        return

    if not os.path.isdir(staged_native_str) or not os.path.isdir(baseline_native_str):
        return

    try:
        with os.scandir(staged_native_str) as staged_entries:
            existing_keys = {entry.name.casefold() for entry in staged_entries}
    except OSError:
        return

    allowed_names = get_snapshot_safe_names(native_baseline, script_id=script_id)

    # 若原生存在仅大小写冲突的候选文件，记录告警并跳过该冲突组
    grouped_candidates: dict[str, list[os.DirEntry[str]]] = {}
    try:
        with os.scandir(baseline_native_str) as baseline_entries:
            for entry in baseline_entries:
                if _is_hidden_entry(entry):
                    continue
                key = entry.name.casefold()
                if not key.endswith(".json") or key in _FRAMEWORK_CONFIG_FILES:
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                grouped_candidates.setdefault(key, []).append(entry)
    except OSError as exc:
        logger.warning(f"扫描原生 OK-NTE 配置目录失败，跳过插件配置补齐: {exc}")
        return

    safe_entries: dict[str, os.DirEntry[str]] = {}
    for key in sorted(grouped_candidates):
        entries = grouped_candidates[key]
        if len(entries) > 1:
            names = ", ".join(sorted(item.name for item in entries))
            logger.warning(f"跳过原生 OK-NTE 仅大小写冲突配置文件: {names}")
            continue
        if allowed_names is not None and key not in allowed_names:
            continue
        entry = entries[0]
        src = Path(entry.path)
        if _is_unsafe_path(src):
            continue
        safe_entries[key] = entry
        if key in existing_keys:
            continue
        if key in _VALIDATED_MERGE_FILES:
            data = _read_json_object(src)
            if (
                key == DAILY_ROUTINE_TASK_FILE.casefold()
                and "Routine Items" in data
                and not isinstance(data["Routine Items"], list)
            ):
                raise ValueError(
                    f"原生 OK-NTE 日常任务配置 Routine Items 必须是列表: {src}"
                )
        dst = update_files.native_path(staged_dir / entry.name, force=True)
        shutil.copy2(update_files.native_path(src, force=True), dst)
        existing_keys.add(key)

    routine_key = DAILY_ROUTINE_TASK_FILE.casefold()
    if routine_key in safe_entries:
        merge_missing_routine_items(
            staged_dir / DAILY_ROUTINE_TASK_FILE,
            Path(safe_entries[routine_key].path),
        )
    else:
        validate_routine_task_file(staged_dir / DAILY_ROUTINE_TASK_FILE)
    subconfigs_key = DAILY_ROUTINE_CONFIGS_FILE.casefold()
    if subconfigs_key in safe_entries:
        merge_missing_plugin_subconfigs(
            staged_dir / DAILY_ROUTINE_CONFIGS_FILE,
            Path(safe_entries[subconfigs_key].path),
        )


@contextmanager
def stage_config(source: Path, live_path: Path, *, folder_mode: bool) -> Iterator[Path]:
    """在原生配置旁暂存一份副本，退出时清理暂存目录。"""
    parent = Path(update_files.native_path(live_path.parent, force=True))
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix=".oknte-config-", dir=parent))
    try:
        staged = staging if folder_mode else staging / live_path.name
        if folder_mode:
            update_files.copy_tree(source, staged, dirs_exist_ok=True, links="follow")
        else:
            shutil.copyfile(update_files.native_path(source, force=True), staged)
        yield staged
    finally:
        io.force_rmtree(staging)


def config_file_fingerprint(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def publish_staged_config(
    staged_path: Path,
    live_path: Path,
    snapshot_path: Path,
    *,
    script_id: str,
    folder_mode: bool,
) -> None:
    """先记下待换入指纹，再原子发布已准备完成的配置。"""
    snapshot = io.read_native_config_snapshot(
        snapshot_path, expected_script_id=script_id
    )
    if snapshot is not None:
        fingerprint = io.dir_fingerprint if folder_mode else config_file_fingerprint
        pending = fingerprint(staged_path)
        previous = snapshot.injected
        if (
            snapshot.pending_injected is not None
            and (live_path.is_dir() if folder_mode else live_path.is_file())
            and fingerprint(live_path) == snapshot.pending_injected
        ):
            previous = snapshot.pending_injected
        save_snapshot = partial(
            io.write_native_config_snapshot,
            snapshot_path,
            script_id=script_id,
            original_exists=snapshot.original_exists,
            baseline=snapshot.baseline,
        )
        save_snapshot(injected=previous, pending_injected=pending)

    if folder_mode:
        io.swap_in_dir(staged_path, live_path)
    else:
        update_files.replace_path(staged_path, live_path)

    if snapshot is not None:
        save_snapshot(injected=pending)
