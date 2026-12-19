"""全量更新：新包不再自带 agent 声明的解释器时，导入来的那份旧解释器整个去掉。

MAA_bbb v1.13.10 的发行包带 ``python/``，之后的版本不带了。从那时的本地目录导入的副本
一直留着那份解释器：binding 与依赖都停在导入那天，原生库随更新包升到 6.0.0 后 agent
协议对不上。去掉之后新版本按 requirements 建隔离环境，与全新导入这个版本一致。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.task.MaaFW.tools.core.project_update.projection import (
    package_projection_rules,
    package_takeover_dirs,
    takeover_orphans,
)


def _project(root: Path, *, child_exec: str, with_python: bool) -> list[str]:
    (root / "agent").mkdir(parents=True)
    (root / "agent" / "main.py").write_text("print(1)\n", encoding="utf-8")
    pipeline = root / "resource" / "base" / "pipeline"
    pipeline.mkdir(parents=True)
    (pipeline / "a.json").write_text("{}", encoding="utf-8")
    (root / "interface.json").write_text(
        json.dumps(
            {
                "interface_version": 2,
                "name": "demo",
                "version": "v1.0.0",
                "controller": [{"name": "desktop", "type": "Win32"}],
                "resource": [{"name": "base", "path": ["{PROJECT_DIR}/resource/base"]}],
                "agent": {
                    "child_exec": child_exec,
                    "child_args": ["-u", "./agent/main.py"],
                },
                "task": [],
            }
        ),
        encoding="utf-8",
    )
    if with_python:
        interpreter = root / Path(child_exec).parent
        site = interpreter / "Lib" / "site-packages" / "maa"
        site.mkdir(parents=True)
        (interpreter / "python.exe").write_bytes(b"MZ")
        (interpreter / "python312.dll").write_bytes(b"MZ")
        (site / "__init__.py").write_text("", encoding="utf-8")
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


def _takeover(tmp_path: Path, *, child_exec: str, package_has_python: bool):
    old_files = _project(tmp_path / "old", child_exec=child_exec, with_python=True)
    package_files = _project(
        tmp_path / "pkg", child_exec=child_exec, with_python=package_has_python
    )
    rules = package_projection_rules(tmp_path / "pkg", tmp_path / "old")
    dirs = package_takeover_dirs(rules, package_files)
    return dirs, takeover_orphans(old_files, package_files, dirs)


def test_imported_interpreter_dropped_when_package_no_longer_ships_it(
    tmp_path: Path,
) -> None:
    dirs, orphans = _takeover(
        tmp_path, child_exec="./python/python.exe", package_has_python=False
    )

    assert "python" in dirs
    assert orphans == {
        "python/python.exe",
        "python/python312.dll",
        "python/Lib/site-packages/maa/__init__.py",
    }


def test_interpreter_kept_when_package_still_ships_it(tmp_path: Path) -> None:
    _dirs, orphans = _takeover(
        tmp_path, child_exec="./python/python.exe", package_has_python=True
    )

    assert not any(rel.startswith("python/") for rel in orphans)


@pytest.mark.parametrize("child_exec", ["./runtime/python.exe", "./python.exe"])
def test_only_bundled_python_layout_is_dropped(tmp_path: Path, child_exec: str) -> None:
    """planner 只对 ``…/python/python.exe`` 在解释器不在时回落隔离环境；别的写法清掉后
    「Agent 程序不存在」、更新永远换不上来，所以不清（包根 ``python.exe`` 也不当目录）。"""

    dirs, orphans = _takeover(tmp_path, child_exec=child_exec, package_has_python=False)

    assert "runtime" not in dirs and "python.exe" not in dirs
    assert not any(rel.startswith(("runtime/", "python.exe")) for rel in orphans)


def test_interpreter_inside_agent_code_dir_is_never_dropped(tmp_path: Path) -> None:
    """``child_exec: ./agent/python.exe`` 时解释器目录就是 agent 代码目录，不能当接管目录清。"""

    dirs, orphans = _takeover(
        tmp_path, child_exec="./agent/python.exe", package_has_python=False
    )

    assert "agent" not in dirs
    assert not any(rel.startswith("agent/") for rel in orphans)
