"""进程级日志配置从启动起生效，不修改 pytest 进程的全局 Loguru sink。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("level", "visible"),
    [
        ("DEBUG", ["DEBUG", "INFO", "WARNING", "ERROR"]),
        ("INFO", ["INFO", "WARNING", "ERROR"]),
        ("WARNING", ["WARNING", "ERROR"]),
        ("ERROR", ["ERROR"]),
        ("invalid", ["INFO", "WARNING", "ERROR"]),
    ],
)
def test_log_output_level(tmp_path: Path, level: str, visible: list[str]):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
from app.utils import get_logger

logger = get_logger("test")
for level in ("DEBUG", "INFO", "WARNING", "ERROR"):
    logger.log(level, "level-probe:" + level)
logger.complete()
""",
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "AUTO_MAS_LOG_LEVEL": level,
            "AUTO_MAS_LOGFLOW_WORKER": "0",
            "PYTHONIOENCODING": "utf-8",
        },
        check=True,
        capture_output=True,
        timeout=20,
    )
    for output in (
        result.stderr.decode("utf-8"),
        (tmp_path / "debug" / "app.log").read_text(encoding="utf-8"),
    ):
        assert [
            line.split("level-probe:")[1]
            for line in output.splitlines()
            if "level-probe:" in line
        ] == visible
