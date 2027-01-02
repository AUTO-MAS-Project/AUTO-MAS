"""子进程与启动链路的环境变量隔离（纯标准库，无导入副作用）。"""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping
from typing import Any

_LEAKED_UV_ENV_VARS = ("UV", "UV_PROJECT_ENVIRONMENT", "UV_RUN_RECURSION_DEPTH")
_LEAKED_RUNTIME_ENV_VARS = ("ELECTRON_RUN_AS_NODE", "NODE_OPTIONS")
_COMPAT_LAYER_ENV = "__COMPAT_LAYER"


def _pop_env(
    env: MutableMapping[str, str], name: str, *, case_insensitive: bool
) -> str | None:
    if not case_insensitive:
        return env.pop(name, None)
    target_upper = name.upper()
    matched_keys = [key for key in list(env.keys()) if key.upper() == target_upper]
    value: str | None = None
    for key in matched_keys:
        popped = env.pop(key, None)
        if value is None and popped is not None:
            value = popped
    return value


def sanitize_child_runtime_environment(
    env: MutableMapping[str, str] | None = None,
    *,
    logger: Any = None,
    case_insensitive: bool | None = None,
) -> None:
    """清理当前进程中的 Windows 兼容层及 Electron/Node 泄漏变量。

    供主程序与独立桌面 Worker 在启动阶段调用，避免通过 `os.startfile`、
    `ShellExecute` 等无法传入自定义 `env` 的路径向下游传递污染变量。
    """
    target_env: MutableMapping[str, str] = os.environ if env is None else env
    ignore_case = (os.name == "nt") if case_insensitive is None else case_insensitive

    leaked_compat = _pop_env(
        target_env, _COMPAT_LAYER_ENV, case_insensitive=ignore_case
    )
    if leaked_compat and logger is not None:
        logger.warning(
            f"检测到启动链路继承了 Windows 兼容层 __COMPAT_LAYER={leaked_compat}，"
            f"已清理以避免污染子进程"
        )

    cleaned_runtime = [
        name
        for name in _LEAKED_RUNTIME_ENV_VARS
        if _pop_env(target_env, name, case_insensitive=ignore_case) is not None
    ]
    if cleaned_runtime and logger is not None:
        logger.info(f"已清理启动链路注入的运行时环境变量: {', '.join(cleaned_runtime)}")


def sanitize_startup_environment(
    env: MutableMapping[str, str] | None = None,
    *,
    logger: Any = None,
    case_insensitive: bool | None = None,
) -> None:
    """清理启动链路（Runtime / Electron / uv run / 快捷方式）注入的污染环境变量。

    MAS 后端自身不消费这些变量，但进程环境会原样传给所有被 MAS 拉起的子进程
    （包括专项脚本启动器、游戏与提权 ShellExecute）：
    - Python/uv 变量会让外部脚本把环境解析到 MAS 的 runtime venv 上甚至损坏 venv；
    - Windows `__COMPAT_LAYER` 会把宿主/启动器的高 DPI 缩放或兼容模式遗传给子进程，
      导致下游游戏或工具渲染异常；
    - Electron/Node 变量会干扰下游基于 Electron/Node 的第三方工具。
    """
    target_env: MutableMapping[str, str] = os.environ if env is None else env
    ignore_case = (os.name == "nt") if case_insensitive is None else case_insensitive

    leaked_venv = _pop_env(target_env, "VIRTUAL_ENV", case_insensitive=ignore_case)
    for leaked_name in _LEAKED_UV_ENV_VARS:
        _pop_env(target_env, leaked_name, case_insensitive=ignore_case)
    if leaked_venv is not None:
        if logger is not None:
            logger.info(f"已清理启动链路注入的环境变量: VIRTUAL_ENV={leaked_venv}")
        # <venv>/Scripts（内含 python.exe/pip.exe）插在 PATH 里不摘的话，任何经
        # PATH 裸调 python/pip 的子进程都会命中 MAS 的 runtime venv；按该值精确
        # 摘除对应段，PATH 其余内容不动
        venv_scripts = os.path.normcase(
            os.path.join(leaked_venv, "Scripts" if os.name == "nt" else "bin").rstrip(
                "\\/"
            )
        )
        path_key = (
            next((key for key in target_env.keys() if key.upper() == "PATH"), "PATH")
            if ignore_case
            else "PATH"
        )
        path_value = target_env.get(path_key, "")
        path_entries = path_value.split(os.pathsep) if path_value else []
        kept_entries = [
            entry
            for entry in path_entries
            if os.path.normcase(entry.rstrip("\\/")) != venv_scripts
        ]
        if kept_entries != path_entries:
            target_env[path_key] = os.pathsep.join(kept_entries)
            if logger is not None:
                logger.info(f"已从 PATH 摘除启动链路注入的段: {venv_scripts}")

    sanitize_child_runtime_environment(
        target_env, logger=logger, case_insensitive=ignore_case
    )


def strip_compat_layer_env(
    env: Mapping[str, str] | None,
) -> Mapping[str, str] | None:
    """剥离子进程环境中的 Windows ``__COMPAT_LAYER``，防止宿主兼容设置向下污染。

    未传入 ``env`` 且当前进程环境不含该变量时原样返回 ``None``，保持零额外拷贝；
    传入自定义 ``env`` 时不修改调用方字典。
    """
    if env is None:
        if not any(key.upper() == _COMPAT_LAYER_ENV for key in os.environ):
            return None
        return {
            key: value
            for key, value in os.environ.items()
            if key.upper() != _COMPAT_LAYER_ENV
        }
    if not any(key.upper() == _COMPAT_LAYER_ENV for key in env):
        return env
    return {
        key: value for key, value in env.items() if key.upper() != _COMPAT_LAYER_ENV
    }
