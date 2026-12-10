"""暂存和发布 OK-NTE 原生配置，并记录快照恢复所需的指纹。"""

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from hashlib import file_digest
from pathlib import Path
from tempfile import mkdtemp

from app.utils import io, update_files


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
