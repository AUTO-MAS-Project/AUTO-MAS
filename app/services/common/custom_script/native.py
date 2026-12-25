"""共享脚本解释器约定；未知后缀交由系统默认程序打开。"""

import os
import sys
from pathlib import Path

from app.utils import UnsupportedPlatformError


def macos_script_command(path: Path) -> list[str] | None:
    interpreter = {
        ".py": sys.executable,
        ".sh": "/bin/bash",
        ".zsh": "/bin/zsh",
    }.get(path.suffix.lower())
    if interpreter is None:
        return None
    path = path.absolute()
    if os.access(path, os.X_OK):
        # 有执行权限且声明了解释器时，保留用户指定的环境（如 venv）。
        with path.open("rb") as script:
            if script.read(2) == b"#!":
                return [str(path)]
    return [interpreter, str(path)]


def build(script_path: Path) -> list[str] | None:
    suffix = script_path.suffix.lower()
    if sys.platform == "darwin" and (command := macos_script_command(script_path)):
        return command
    if suffix in {".bat", ".cmd"}:
        raise UnsupportedPlatformError("windows_batch_script")
    if suffix == ".py":
        return [sys.executable, str(script_path)]
    if suffix == ".exe":
        return [str(script_path)]
    if suffix == ".ps1":
        return [
            "pwsh",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ]
    if suffix == ".js":
        return ["node", str(script_path)]
    if suffix == ".sh":
        return ["bash", str(script_path)]
    if sys.platform == "darwin":
        if os.access(script_path, os.X_OK):
            return [str(script_path)]
        raise ValueError("所选文件没有执行权限，也没有可识别的脚本解释器")
    return None
