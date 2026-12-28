"""使用宿主的进程归属、取消和超时回收机制运行 maa-cli。"""

import asyncio
import os
import re
import shutil
import sys
from pathlib import Path

from auto_mas_core import (
    AutoProxyWorker,
    DeviceHandle,
    ModeWorker,
    TaskUserItem,
    UserEntry,
    UserExpander,
)
from auto_mas_core.host.utils_common_process_runner import ProcessRunner
from maa_mac_common import record_results

from .config import MaaCliConfig, MaaCliUserConfig, config_name

_playcover_lock = asyncio.Lock()
_ansi = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_summary_row = re.compile(
    r"\[.*\] (?:\d{2}:\d{2}:\d{2} - (?:\d{2}:\d{2}:\d{2} \([^)]*\) )?"
    r"|- \d{2}:\d{2}:\d{2} )?(Completed|Stopped|Error|Unfinished|Unstarted)"
)


def _executable(configured: Path | None) -> str:
    if configured is not None:
        if configured.is_file() and os.access(configured, os.X_OK):
            return str(configured)
        raise ValueError(f"maa-cli 无法执行：{configured}")
    # Finder 启动的应用通常不会继承用户 shell 的 Homebrew PATH。
    for candidate in ("maa", "/opt/homebrew/bin/maa", "/usr/local/bin/maa"):
        if path := shutil.which(candidate):
            return path
    raise ValueError("找不到 maa-cli，请在托管设置中选择 maa 可执行文件。")


def _task_summary(stdout: str) -> str:
    # maa-cli prints "Summary", followed by a divider and a status row per task.
    # Ordinary log records and per-task detail lines are outside those status rows.
    lines = iter(_ansi.sub("", stdout).splitlines())
    if not any(line == "Summary" for line in lines):
        raise RuntimeError("maa-cli 没有返回可确认的任务摘要。")
    rows, incomplete = [], []
    for line in lines:
        if line != "-" * 40:
            continue
        row = next(lines, "")
        matched = _summary_row.fullmatch(row)
        if not matched:
            raise RuntimeError(f"maa-cli 任务回执缺失或格式未知：{row!r}")
        rows.append(row)
        if matched[1] != "Completed":
            incomplete.append(row)
    if incomplete:
        raise RuntimeError("MAA 子任务未完成\n" + "\n".join(incomplete))
    if not rows:
        raise RuntimeError("maa-cli 摘要没有返回任何任务结果。")
    return "\n".join(rows)


async def run_cli(script: MaaCliConfig, user: MaaCliUserConfig) -> str:
    if sys.platform != "darwin":
        raise ValueError("此专项需要在 macOS 上运行。")
    executable = _executable(script.cli.executable)
    root = script.config_directory()
    if not root.is_dir():
        raise ValueError(f"maa-cli 配置目录不存在：{root}")
    name, profile = config_name(user.task.name), config_name(user.task.profile)
    args = ["run", name, "--profile", profile, "--batch"]
    if user.task.dry_run:
        args.append("--dry-run")

    # 即使属于不同 MAS 托管，本机的同一游戏也只能接受一条控制流。
    async with _playcover_lock:
        try:
            result = await ProcessRunner.run_process(
                executable,
                *args,
                cwd=root,
                env={**os.environ, "MAA_CONFIG_DIR": str(root)},
                timeout=script.cli.timeout_minutes * 60,
                kill_tree_on_cancel=True,
            )
        except TimeoutError as exc:
            raise RuntimeError(
                f"maa-cli 超过 {script.cli.timeout_minutes} 分钟时限。"
            ) from exc

    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()[-4:]
        raise RuntimeError(f"maa-cli 退出码 {result.returncode}\n" + "\n".join(detail))
    if user.task.dry_run:
        return f"maa-cli 校验通过：{name}（{profile}）"

    return _task_summary(result.stdout)


class MaaCliWorker(AutoProxyWorker):
    async def main_logic(self) -> None:
        script = self.expander.script_config
        user = self.user_config
        if not isinstance(script, MaaCliConfig) or not isinstance(
            user, MaaCliUserConfig
        ):
            raise ValueError("请先创建并选择 maa-cli 账号。")
        await self.script_info.set_log(
            f"maa-cli：{user.task.name}（{user.task.profile}）"
        )
        reason = await run_cli(script, user)
        await self.expander.record_user_state(
            self.user_info, status="完成", reason=reason
        )


class MaaCliExpander(UserExpander[MaaCliConfig]):
    async def finish(self) -> None:
        await record_results(self.script_info)

    def build_worker(
        self,
        user: TaskUserItem,
        config: UserEntry | None,
        *,
        device: DeviceHandle | None,
    ) -> ModeWorker:
        return MaaCliWorker(self, user, config, device=device)
