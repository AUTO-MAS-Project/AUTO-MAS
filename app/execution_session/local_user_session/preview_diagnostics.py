"""Local login and graphics diagnostics. Never log arbitrary native messages."""

import re
from datetime import datetime
from time import monotonic

_METRICS = re.compile(
    r"\b(live_sessions|load_addins|static_ch|dyn_ch|gfx_state|gfx_init|hw_compiled|hw_init|hwactive|hw_frames|sw_frames|decode_fail|recovery_pending|fallback|decode_error|decode_codec|decode_policy|decode_effective|teardown_stage)=(\d{1,16})\b"
)
_DECODER = re.compile(r"\bdecoder=\[(d3d11va|dxva2|software|ffmpeg|none)\]", re.I)


def login_diagnostics(started: datetime, username: str, sid: str) -> dict:
    """仅记录目标账户的失败码和同一时段的系统配置文件事件编号。"""
    result: dict[str, object] = {}
    try:
        import win32api

        from ..child_session.logon_events import recent_failure

        account = f"{win32api.GetComputerName()}\\{username}"
        failure = recent_failure(started, account, sid, remote=True)
        if failure:
            result["logonFailure"] = (failure["status"], failure["substatus"])
    except Exception as exc:
        result["logonQueryError"] = type(exc).__name__
    try:
        from ..child_session.system_diagnostics import recent_events

        # 配置文件日志是系统范围的，只作时间线参考，不据此判断登录结果。
        events = recent_events(
            "Microsoft-Windows-User Profile Service/Operational", started
        )
        result["systemProfileEvents"] = [row["id"] for row in events["events"]]
    except Exception as exc:
        result["profileQueryError"] = type(exc).__name__
    return result


class PreviewDiagnostics:
    def __init__(self):
        self.latest = {}
        self._signature = None
        self._last = None

    def observe(self, detail: str):
        sample = detail[:8192]
        metrics = dict(_METRICS.findall(sample))
        decoder = _DECODER.search(sample)
        if decoder:
            metrics["decoder"] = decoder[1].lower()
        if not metrics:
            return
        self.latest = metrics
        signature = tuple(
            metrics.get(k)
            for k in (
                "decoder",
                "hwactive",
                "gfx_state",
                "decode_effective",
                "decode_codec",
                "fallback",
                "recovery_pending",
                "decode_error",
            )
        )
        now = monotonic()
        if (
            self._last is None
            or (signature != self._signature and now - self._last >= 2)
            or now - self._last >= 60
        ):
            self._signature = signature
            self._last = now
            self._log("sample")

    def _log(self, stage):
        from app.utils import get_logger

        get_logger("本地多用户").info("RDP graphics {}: {}", stage, self.latest)

    def finish(self):
        if self.latest:
            self._log("end")
