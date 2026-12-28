"""在独立进程组运行工作树源码，复用已有解释器，绝不同步或改写共享环境。"""

import runpy
import sys
import tomllib
from importlib.metadata import version
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet


def check(root: Path) -> None:
    project = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
    if ".".join(map(str, sys.version_info[:3])) not in SpecifierSet(
        project["requires-python"]
    ):
        raise RuntimeError("Python 版本与工作树不兼容")
    for raw in project["dependencies"]:
        req = Requirement(raw)
        if req.marker and not req.marker.evaluate():
            continue
        if version(req.name) not in req.specifier:
            raise RuntimeError(f"依赖版本不匹配：{req}")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    if sys.argv[1:] == ["--check"]:
        check(root)
    else:
        sys.path.insert(0, str(root))
        from app.utils.macos.desktop import watch_desktop_parent

        watch_desktop_parent()
        runpy.run_path(str(root / "main.py"), run_name="__main__")
