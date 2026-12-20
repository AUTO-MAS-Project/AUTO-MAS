"""AUTO-MAS workers that map AP lifecycle and WebUI logs to task state."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from auto_mas_core import (
    AutoProxyWorker,
    ScriptViewWorker,
    TaskMode,
    TaskUserItem,
    UserEntry,
    UserExpander,
)

from .client import AzurPilotApiError, AzurPilotClient, AzurPilotEndpoint
from .config import AzurPilotScriptConfig


class _AzurPilotWorkerMixin:
    """Shared AP lifecycle implementation for AutoProxy and ScriptView."""

    _ap_process: Any = None
    _ap_started_here = False
    _ap_instance = ""

    async def _run_azurpilot(self) -> None:
        script = self.expander.script_config
        runtime = script.Runtime
        run = script.Run
        user_config = self.user_config
        instance = (
            user_config.info.instance
            if user_config is not None and getattr(user_config.info, "instance", "")
            else "ap"
        )
        task = (
            user_config.info.task.strip()
            if user_config is not None and getattr(user_config.info, "task", "")
            else run.Task.strip()
        )
        self._ap_instance = instance
        client = AzurPilotClient(
            AzurPilotEndpoint(
                host=runtime.Host,
                port=runtime.Port,
                key=runtime.Key,
                timeout=max(5.0, float(runtime.StartupTimeoutSeconds)),
            )
        )
        self._ap_process = await client.ensure_available(
            runtime.RootPath,
            launch_on_demand=runtime.LaunchOnDemand,
            startup_timeout=float(runtime.StartupTimeoutSeconds),
        )
        overview = await client.overview(instance)
        was_running = overview.get("status") == "running"
        if not was_running:
            await client.start(instance, task or None)
            self._ap_started_here = True
        else:
            await self.expander.script_info.append_log(
                f"AzurPilot instance {instance!r} was already running; monitoring it.\n"
            )

        cursor = 0
        started_at = time.monotonic()
        interval = float(run.PollIntervalSeconds)
        while True:
            if run.TimeoutSeconds and time.monotonic() - started_at >= run.TimeoutSeconds:
                raise TimeoutError(f"AzurPilot task exceeded {run.TimeoutSeconds}s")
            try:
                log_result = await client.logs(instance, cursor)
                cursor = _cursor(log_result, cursor)
                await self._append_logs(log_result)
            except AzurPilotApiError as error:
                # Log retention can reset the cursor.  A reset response is
                # expected and should not turn a healthy AP run into failure.
                if error.code not in {"INVALID_PARAMS", "LOG_NOT_FOUND"}:
                    raise
                cursor = 0
            overview = await client.overview(instance)
            status = str(overview.get("status", "unknown"))
            if status not in {"running", "updating"}:
                if status == "error":
                    raise RuntimeError(f"AzurPilot instance {instance!r} entered error state")
                break
            await asyncio.sleep(interval)

        await self.expander.record_user_state(
            self.user_info,
            status="完成",
            reason=f"AzurPilot instance {instance!r} finished ({status})",
        )

    async def _append_logs(self, payload: dict[str, Any]) -> None:
        entries = payload.get("entries", [])
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            text = str(entry.get("text", "")).rstrip()
            if not text:
                continue
            level = str(entry.get("level", "INFO")).upper()
            await self.expander.script_info.append_log(f"[{level}] {text}\n")

    async def finish(self) -> None:
        try:
            if self._ap_started_here and self.expander.script_config.Run.StopAfterRun:
                client = AzurPilotClient(
                    AzurPilotEndpoint(
                        host=self.expander.script_config.Runtime.Host,
                        port=self.expander.script_config.Runtime.Port,
                        key=self.expander.script_config.Runtime.Key,
                    )
                )
                # AP naturally returns to ``stopped`` after a task finishes;
                # only issue scheduler.stop while it is still alive.  Calling
                # stop on an already-finished process is reported as
                # STOP_FAILED by AP and would incorrectly fail this task's
                # otherwise successful finalization.
                overview = await client.overview(self._ap_instance)
                if overview.get("status") in {"running", "updating"}:
                    await client.stop(self._ap_instance)
        finally:
            if self._ap_process is not None:
                await self._ap_process.kill()
                self._ap_process = None


class AzurPilotAutoProxyWorker(_AzurPilotWorkerMixin, AutoProxyWorker):
    async def main_logic(self) -> None:
        await self._run_azurpilot()


class AzurPilotViewWorker(_AzurPilotWorkerMixin, ScriptViewWorker):
    async def main_logic(self) -> None:
        await self._run_azurpilot()


class AzurPilotExpander(UserExpander[AzurPilotScriptConfig]):
    def build_worker(
        self,
        user: TaskUserItem,
        config: UserEntry | None,
        *,
        device=None,
    ) -> AzurPilotAutoProxyWorker | AzurPilotViewWorker:
        if self.task_info.mode == TaskMode.SCRIPT_VIEW:
            return AzurPilotViewWorker(expander=self, user=user, config=config, device=device)
        return AzurPilotAutoProxyWorker(expander=self, user=user, config=config, device=device)


def _cursor(payload: dict[str, Any], fallback: int) -> int:
    value = payload.get("cursor", fallback)
    return value if isinstance(value, int) and value >= 0 else fallback


__all__ = ["AzurPilotAutoProxyWorker", "AzurPilotExpander", "AzurPilotViewWorker"]
