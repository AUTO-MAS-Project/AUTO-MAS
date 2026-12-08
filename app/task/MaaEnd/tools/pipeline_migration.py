"""MaaEnd 合并 pipeline 的专项迁移策略；通用安装器只调用已声明的回调。"""

import os
import stat
import tempfile
import threading
from pathlib import Path

from app.services.script_install import (
    InstallUnsafeError,
    _check_cancel,
    _reject_link,
    tree_hashes,
)
from app.utils import update_files


def refresh_merged_pipelines(
    ready: Path,
    package: Path,
    directory: Path,
    cancelled: threading.Event,
) -> None:
    """重建官方已合并的 pipeline，保留旧版文件的完整独立备份。

    旧拆分 JSON 与新版 nodes.json 共存会产生同名节点，导致资源加载失败。
    只针对发行包明确包含 resource*/pipeline/nodes.json 的完整资源目录；
    旧文件备份在工作区，不会被 MaaFramework 递归加载。
    """
    backup_root: Path | None = None
    for name in os.listdir(update_files.native_path(package, force=True)):
        _check_cancel(cancelled)
        resource = package / name
        if not name.startswith("resource") or not os.path.isdir(
            update_files.native_path(resource, force=True)
        ):
            continue
        packaged_pipeline = resource / "pipeline"
        if not os.path.isfile(
            update_files.native_path(packaged_pipeline / "nodes.json", force=True)
        ):
            continue
        existing = ready / resource.name / "pipeline"
        if not os.path.lexists(update_files.native_path(existing, force=True)):
            continue
        _reject_link(existing)
        if not os.path.isdir(update_files.native_path(existing, force=True)):
            raise InstallUnsafeError("原 pipeline 路径不是目录，不能安全更新")
        # 没有完整旧清单时也要识别新版已废弃的文件。
        # 即使是用户定制的 JSON 也不丢弃：备份后才从运行目录移出。
        has_obsolete = any(
            stat.S_ISREG(info.st_mode)
            and not os.path.isfile(
                update_files.native_path(packaged_pipeline / relative, force=True)
            )
            for relative, info in update_files.iter_tree(existing)
        )
        if not has_obsolete:
            continue
        if backup_root is None:
            saved = directory / "retired-pipelines"
            os.makedirs(update_files.native_path(saved, force=True), exist_ok=True)
            _reject_link(saved)
            created_dir = tempfile.mkdtemp(
                prefix="pipeline-", dir=update_files.native_path(saved, force=True)
            )
            backup_root = saved / Path(created_dir).name
            with open(
                update_files.native_path(backup_root / "README.txt", force=True),
                "w",
                encoding="utf-8",
            ) as handle:
                handle.write(
                    "旧版 MaaEnd pipeline 已在完整包升级时迁移到此备份。"
                    "这些文件不会再由新版资源加载器读取；需要自定义配置时请手动核对后迁移。\n"
                )
        previous_hashes = tree_hashes(existing, cancelled)
        saved_pipeline = backup_root / resource.name / "pipeline"
        os.makedirs(
            update_files.native_path(saved_pipeline.parent, force=True), exist_ok=True
        )
        try:
            update_files.copy_tree(
                existing, saved_pipeline, links="reject", boundary=directory
            )
        except update_files.UnsafeLinkError as error:
            raise InstallUnsafeError(
                "旧 pipeline 目录包含链接或重解析点，已停止安装"
            ) from error
        if tree_hashes(saved_pipeline, cancelled) != previous_hashes:
            raise InstallUnsafeError("旧 pipeline 备份校验失败，已停止安装")
        _check_cancel(cancelled)
        update_files.remove_tree(existing)
