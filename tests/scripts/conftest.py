"""仓库脚本的隔离运行环境。"""

import subprocess
import sys
import sysconfig
import venv
from pathlib import Path

import pytest


@pytest.fixture
def plugin_venv(tmp_path):
    """插件安装类测试共用的可写解释器，目标目录与当前开发环境隔离。"""
    env_dir = tmp_path / "venv"
    venv.create(env_dir, with_pip=False)
    venv_python = env_dir / (
        "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    )
    venv_site = Path(
        subprocess.check_output(
            [
                str(venv_python),
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
    )
    # 继承当前解释器依赖（含 pywin32.pth 等嵌套 .pth）以导入宿主代码，同时让
    # site.getsitepackages() 只扫描隔离 venv 自身的 site-packages，避免污染当前环境。
    (venv_site / "_test_parent_deps.pth").write_text(
        f"import site; site.addsitedir({sysconfig.get_path('purelib')!r})\n",
        encoding="utf-8",
    )
    return env_dir, venv_python, venv_site
