"""配置路径类型在目录符号链接与 Windows NTFS Junction 下的保留与安全边界测试。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import pytest
from pydantic import BaseModel

from app.config.types import (
    ExecutablePath,
    PathBlockPreset,
    normalize_path_input,
    path_policy,
)


def _create_dir_link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.symlink(target, link, target_is_directory=True)


def test_normalize_and_path_policy_preserve_dir_links(tmp_path: Path) -> None:
    """目录符号链接与 NTFS Junction 在校验、持久化及切换目标后应保留逻辑路径。"""

    version_dir = tmp_path / "apps" / "demo" / "1.0.0"
    version_dir.mkdir(parents=True)
    (version_dir / "demo.exe").touch()
    current_link = tmp_path / "apps" / "demo" / "current"
    _create_dir_link(current_link, version_dir)

    link_exe = current_link / "demo.exe"
    assert (
        normalize_path_input(current_link / ".." / "current" / "demo.exe") == link_exe
    )

    class SampleConfig(BaseModel):
        root: Annotated[
            Path | None,
            path_policy(kind="folder", must_exist=True),
        ] = None
        executable: Annotated[
            Path | None,
            path_policy(kind="file", extensions=("exe",), must_exist=True),
        ] = None
        optional_log: Annotated[
            Path | None,
            path_policy(kind="file", must_exist=False),
        ] = None

    cfg = SampleConfig(
        root=current_link,
        executable=link_exe,
        optional_log=current_link / "debug" / "app.log",
    )
    assert cfg.root == current_link
    assert cfg.executable == link_exe
    assert cfg.optional_log == current_link / "debug" / "app.log"
    assert str(cfg.root) != str(version_dir)

    saved = cfg.model_dump_json()
    updated = version_dir.with_name("1.1.0")
    updated.mkdir()
    (updated / "demo.exe").touch()
    if sys.platform == "win32":
        current_link.rmdir()
    else:
        current_link.unlink()
    _create_dir_link(current_link, updated)
    restored = SampleConfig.model_validate(json.loads(saved))
    assert restored == cfg
    assert restored.executable is not None
    assert restored.executable.samefile(updated / "demo.exe")


@pytest.mark.parametrize(
    ("alias", "target", "accepted"),
    [
        ("launcher.exe", "actual.txt", False),
        ("launcher.txt", "actual.exe", True),
        ("launcher.exe", "actual.exe", True),
    ],
)
def test_executable_link_extension(
    tmp_path: Path, alias: str, target: str, accepted: bool
) -> None:
    """可执行文件按目标后缀校验，通过后保留链接路径。"""

    class Config(BaseModel):
        executable: ExecutablePath = None

    file = tmp_path / target
    file.touch()
    link = tmp_path / alias
    try:
        link.symlink_to(file)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("当前 Windows 用户缺少创建文件符号链接的权限")
        raise
    assert Config(executable=link).executable == (link if accepted else None)


def test_path_policy_blocks_dir_link_pointing_to_blocked_dir(tmp_path: Path) -> None:
    """指向受阻目录的符号链接/Junction 必须仍被 blocked_dirs 拦截，不得绕过校验。"""

    blocked_dir = tmp_path / "forbidden"
    blocked_sub = blocked_dir / "inner"
    blocked_sub.mkdir(parents=True)
    (blocked_sub / "app.exe").touch()

    escape_link = tmp_path / "escape"
    _create_dir_link(escape_link, blocked_sub)

    class RestrictedConfig(BaseModel):
        folder: Annotated[
            Path | None,
            path_policy(
                kind="folder",
                must_exist=True,
                blocked_dirs=(PathBlockPreset.ROOTS, blocked_dir),
            ),
        ] = None
        executable: Annotated[
            Path | None,
            path_policy(
                kind="file",
                extensions=("exe",),
                must_exist=True,
                blocked_dirs=(blocked_dir,),
            ),
        ] = None

    cfg = RestrictedConfig(
        folder=escape_link,
        executable=escape_link / "app.exe",
    )
    assert cfg.folder is None
    assert cfg.executable is None


def test_path_policy_strip_suffix_fallback_preserves_dir_link(tmp_path: Path) -> None:
    """目录规则的去后缀兜底也应保留目录链接路径。"""

    version_dir = tmp_path / "apps" / "demo" / "1.0.0"
    version_dir.mkdir(parents=True)
    current_link = tmp_path / "apps" / "demo" / "current"
    _create_dir_link(current_link, version_dir)

    class FolderConfig(BaseModel):
        folder: Annotated[
            Path | None,
            path_policy(kind="folder", must_exist=True),
        ] = None

    cfg = FolderConfig(folder=current_link.with_suffix(".exe"))
    assert cfg.folder == current_link
