import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psutil
import pytest

from app.utils.common.process import operations
from app.utils.common.process.manager import ProcessInfo, ProcessManager, match_process


@pytest.mark.asyncio
@pytest.mark.parametrize("other_attributes", [["name"], ["exe", "create_time"]])
async def test_search_process_survives_an_overlapping_scan(
    monkeypatch, other_attributes
):
    process = psutil.Process()
    process_iter = psutil.process_iter
    # 先填充 psutil 缓存，确保两次枚举取到同一个 Process 对象。
    list(process_iter())

    def scan_with_overlap(attrs=None):
        candidate = next(
            proc for proc in process_iter(attrs) if proc.pid == process.pid
        )
        # 在查询方读取字段前，插入另一轮只取部分字段的真实扫描。
        next(proc for proc in process_iter(other_attributes) if proc.pid == process.pid)
        yield candidate

    monkeypatch.setattr(psutil, "process_iter", scan_with_overlap)
    manager = ProcessManager()

    await manager.search_process(
        ProcessInfo(pid=process.pid, name=process.name(), exe=process.exe()),
        timeout_seconds=3,
        min_create_time=process.create_time(),
        owned=False,
    )

    assert manager.main_pid == process.pid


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


@pytest.mark.asyncio
async def test_process_path_operations_and_match_resolve_dir_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """目录为符号链接/NTFS Junction 时，进程运行判定、退出检查、终止与追踪均应命中真实进程。"""

    v1 = tmp_path / "apps" / "demo" / "1.0.0"
    v1.mkdir(parents=True)
    real_exe = v1 / "demo.exe"
    real_exe.touch()

    current = tmp_path / "apps" / "demo" / "current"
    _create_dir_link(current, v1)
    link_exe = current / "demo.exe"

    # 独立安装目录的同名进程，不得被误匹配或误杀。
    other_exe = tmp_path / "other" / "demo.exe"
    other_exe.parent.mkdir(parents=True)
    other_exe.touch()

    target_proc = SimpleNamespace(pid=os.getpid())
    other_proc = SimpleNamespace(pid=999999)

    def fake_iter_process_info(_attrs):
        yield other_proc, {"name": "demo.exe", "exe": str(other_exe)}
        yield target_proc, {"name": "demo.exe", "exe": str(real_exe.resolve())}

    monkeypatch.setattr(operations, "iter_process_info", fake_iter_process_info)
    monkeypatch.setattr(operations, "matches_session", lambda _pid, _sid: True)

    assert await operations.is_process_running(link_exe) is True
    assert await operations.is_process_stopped(link_exe, all_sessions=False) is False
    assert await operations.is_process_stopped(link_exe, all_sessions=True) is False

    kill_pid = AsyncMock(return_value=True)
    monkeypatch.setattr(operations, "kill_process_by_pid", kill_pid)
    assert await operations.kill_process(link_exe) is True
    kill_pid.assert_awaited_once_with(target_proc.pid, kill_tree=True)

    # ProcessManager.match_process 也应兼容 Junction 路径与解析后物理路径，且不误匹配其他目录。
    assert match_process(
        target_proc,
        ProcessInfo(exe=str(link_exe)),
        info={"name": "demo.exe", "exe": str(real_exe.resolve())},
    )
    assert not match_process(
        other_proc,
        ProcessInfo(exe=str(link_exe)),
        info={"name": "demo.exe", "exe": str(other_exe)},
    )


@pytest.mark.asyncio
async def test_is_process_stopped_treats_unresolvable_same_name_candidate_as_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同名进程路径解析抛 OSError 时，is_process_stopped 必须保守返回 False。"""

    target_exe = tmp_path / "demo.exe"
    target_exe.touch()
    other_exe = tmp_path / "other" / "demo.exe"
    other_exe.parent.mkdir()
    other_exe.touch()

    proc = SimpleNamespace(pid=os.getpid())
    monkeypatch.setattr(
        operations,
        "iter_process_info",
        lambda _attrs: iter([(proc, {"name": "demo.exe", "exe": str(other_exe)})]),
    )
    monkeypatch.setattr(operations, "matches_session", lambda _pid, _sid: True)

    real_resolve = Path.resolve

    def fail_on_other(self: Path, strict: bool = False) -> Path:
        if self == other_exe:
            raise OSError("access denied")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fail_on_other)
    assert await operations.is_process_stopped(target_exe, all_sessions=False) is False


@pytest.mark.asyncio
async def test_is_process_stopped_treats_unresolvable_target_with_readable_candidate_as_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """目标路径解析抛 OSError 且进程路径可读时，未精确命中的同名候选不得判为已退出；精确命中仍可识别。"""

    v1 = tmp_path / "apps" / "demo" / "1.0.0"
    v1.mkdir(parents=True)
    real_exe = v1 / "demo.exe"
    real_exe.touch()
    current = tmp_path / "apps" / "demo" / "current"
    _create_dir_link(current, v1)
    link_exe = current / "demo.exe"

    proc = SimpleNamespace(pid=os.getpid())
    monkeypatch.setattr(operations, "matches_session", lambda _pid, _sid: True)

    real_resolve = Path.resolve

    def fail_on_target(self: Path, strict: bool = False) -> Path:
        # 模拟 Windows ntpath.realpath：strict=True 抛出 PermissionError，strict=False 返回未解析路径。
        if self == link_exe:
            if strict:
                raise PermissionError("access denied")
            return self
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fail_on_target)

    # 进程报告可读真实路径：目标解析失败时不能误判已退出。
    monkeypatch.setattr(
        operations,
        "iter_process_info",
        lambda _attrs: iter([(proc, {"name": "demo.exe", "exe": str(real_exe)})]),
    )
    assert await operations.is_process_stopped(link_exe, all_sessions=True) is False
    assert await operations.is_process_stopped(link_exe, all_sessions=False) is False

    # 即使系统中没有与原路径同名的进程（例如目标本身是改名链接），也不能误判已退出。
    monkeypatch.setattr(
        operations,
        "iter_process_info",
        lambda _attrs: iter([(proc, {"name": "renamed.exe", "exe": str(tmp_path / "renamed.exe")})]),
    )
    assert await operations.is_process_stopped(link_exe, all_sessions=True) is False
    assert await operations.is_process_stopped(link_exe, all_sessions=False) is False

    # 若进程报告的路径与目标精确一致，仍应正常识别为运行中。
    monkeypatch.setattr(
        operations,
        "iter_process_info",
        lambda _attrs: iter([(proc, {"name": "demo.exe", "exe": str(link_exe)})]),
    )
    assert await operations.is_process_running(link_exe) is True

    # 正常不存在的可选文件（FileNotFoundError）仍可正常判停，不被拦截。
    missing_exe = current / "missing.exe"
    monkeypatch.setattr(operations, "iter_process_info", lambda _attrs: iter([]))
    assert await operations.is_process_stopped(missing_exe, all_sessions=True) is True
    assert await operations.is_process_stopped(missing_exe, all_sessions=False) is True


def test_same_executable_path_preserves_platform_path_semantics(
    tmp_path: Path,
) -> None:
    """same_executable_path 应遵循 Path 平台原生比较语义，不因 casefold 混淆不同目录。"""

    sharp_s = tmp_path / "straße" / "demo.exe"
    double_s = tmp_path / "strasse" / "demo.exe"
    assert not operations.same_executable_path(sharp_s, double_s)
    if os.name != "nt":
        assert not operations.same_executable_path(
            tmp_path / "Demo" / "app.exe",
            tmp_path / "demo" / "app.exe",
        )
