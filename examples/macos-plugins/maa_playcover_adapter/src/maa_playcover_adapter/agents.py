"""检查发行包中能静态定位的 Agent，启动和参数解释由原生运行器负责。"""

import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def agent_environment() -> Iterator[dict[str, str]]:
    # Darwin 的本地域套接字路径最多 103 字节，MaaFramework 还会附加 UUID。
    # 桌面后端在 Application Support 下的 TMPDIR 对原生 Agent 过长。
    with tempfile.TemporaryDirectory(
        prefix="mas-", dir="/tmp" if sys.platform == "darwin" else None
    ) as directory:
        yield {**os.environ, "TMPDIR": directory, "TMP": directory, "TEMP": directory}


def check_agent_paths(root: Path, project: dict) -> None:
    agents = project.get("agent") or []
    for agent in [agents] if isinstance(agents, dict) else agents:
        command = agent["child_exec"]
        # 裸命令按原生进程的 PATH 查找。配置表达式同样保持原样传给项目。
        if "/" not in command or any(marker in command for marker in ("$", "{", "%")):
            continue
        executable = root / command
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"发行包声明的 Agent 无法执行：{command}")
