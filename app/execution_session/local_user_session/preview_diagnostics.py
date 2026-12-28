"""Low-frequency graphics diagnostics. Never log arbitrary native messages."""

import re
from time import monotonic

_METRICS = re.compile(
    r"\b(live_sessions|load_addins|static_ch|dyn_ch|gfx_state|gfx_init|hw_compiled|hw_init|hwactive|hw_frames|sw_frames|decode_fail|recovery_pending|fallback|decode_error|decode_codec|decode_policy|decode_effective|teardown_stage)=(\d{1,16})\b"
)
_DECODER = re.compile(r"\bdecoder=\[(d3d11va|dxva2|software|ffmpeg|none)\]", re.I)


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
