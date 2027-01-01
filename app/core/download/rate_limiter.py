"""墙钟无漂移异步令牌桶限速器，支持动态热改限速与限速窗口观测。"""

from __future__ import annotations

import asyncio
from time import monotonic


class TokenBucket:
    """按墙钟耗时补发令牌的异步限速器。

    - ``limit_bps <= 0`` 表示不限速（零等待）；
    - ``set_limit_bps`` 支持运行时热改限速或立刻解除限速（例如预下载提权为前台），
      并立即唤醒正在等待令牌的协程；
    - ``throttle_waits`` 记录发生令牌等待的累计次数，供慢镜像检测器识别“被限速”窗口，
      避免将主动限速误判为镜像源掉速。
    """

    def __init__(self, limit_bps: int = 0, *, burst_ms: int = 250) -> None:
        self._limit_bps = max(0, int(limit_bps))
        self._burst_ms = max(50, int(burst_ms))
        self._tokens = float(self._capacity())
        self._last_refill = monotonic()
        self._throttle_waits = 0
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()

    def _capacity(self) -> int:
        if self._limit_bps <= 0:
            return 0
        return max(16 * 1024, int(self._limit_bps * (self._burst_ms / 1000.0)))

    @property
    def limit_bps(self) -> int:
        return self._limit_bps

    @property
    def limit_kbps(self) -> int:
        return self._limit_bps // 1024 if self._limit_bps > 0 else 0

    @property
    def throttle_waits(self) -> int:
        return self._throttle_waits

    def set_limit_bps(self, limit_bps: int) -> None:
        """热更新限速上限（0 为不限速），并立即唤醒等待中的消费者。"""
        normalized = max(0, int(limit_bps))
        self._refill_unlocked()
        self._limit_bps = normalized
        if normalized <= 0:
            self._tokens = 0.0
        else:
            self._tokens = min(self._tokens, float(self._capacity()))
        self._wake.set()

    def set_limit_kbps(self, limit_kbps: int) -> None:
        self.set_limit_bps(max(0, int(limit_kbps)) * 1024)

    def _refill_unlocked(self) -> None:
        now = monotonic()
        elapsed = max(0.0, now - self._last_refill)
        self._last_refill = now
        if self._limit_bps <= 0:
            return
        cap = float(self._capacity())
        self._tokens = min(cap, self._tokens + elapsed * self._limit_bps)

    async def consume(self, byte_count: int) -> None:
        """消费指定字节对应的令牌；限速生效时按墙钟平滑等待，支持取消与热解限。"""
        remaining = max(0, int(byte_count))
        if remaining == 0 or self._limit_bps <= 0:
            return

        while remaining > 0:
            wait_seconds = 0.0
            async with self._lock:
                self._refill_unlocked()
                limit = self._limit_bps
                if limit <= 0:
                    return
                # 每次最多消耗一个桶容量，避免单次大块长期阻塞，同时保证取消/提权快速响应
                cap = float(self._capacity())
                step = min(float(remaining), cap)
                if self._tokens >= step:
                    self._tokens -= step
                    remaining -= int(step)
                    continue
                if self._tokens > 0:
                    taken = int(self._tokens)
                    self._tokens -= taken
                    remaining -= taken
                deficit = min(float(remaining), cap) - self._tokens
                wait_seconds = max(0.01, min(0.2, deficit / limit))
                self._throttle_waits += 1
                self._wake.clear()

            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait_seconds)
            except TimeoutError:
                pass


class PriorityRateLimiter:
    """按任务优先级动态切换限速桶：foreground 永远不限速，prefetch 走共享预下载桶。"""

    def __init__(
        self, prefetch_bucket: TokenBucket, priority: str = "foreground"
    ) -> None:
        self._prefetch_bucket = prefetch_bucket
        self._priority = priority
        self._promoted = asyncio.Event()
        if priority == "foreground":
            self._promoted.set()

    @property
    def priority(self) -> str:
        return self._priority

    @property
    def active_limit_bps(self) -> int:
        if self._priority == "foreground":
            return 0
        return self._prefetch_bucket.limit_bps

    @property
    def active_limit_kbps(self) -> int:
        bps = self.active_limit_bps
        return bps // 1024 if bps > 0 else 0

    @property
    def throttle_waits(self) -> int:
        if self._priority == "foreground":
            return 0
        return self._prefetch_bucket.throttle_waits

    def promote_to_foreground(self) -> None:
        """动态提权为前台全速，立即解除限速并唤醒等待中的消费协程。"""
        self._priority = "foreground"
        self._promoted.set()
        self._prefetch_bucket._wake.set()

    async def consume(self, byte_count: int) -> None:
        if self._priority == "foreground" or byte_count <= 0:
            return
        consume_task = asyncio.create_task(self._prefetch_bucket.consume(byte_count))
        promote_task = asyncio.create_task(self._promoted.wait())
        try:
            done, pending = await asyncio.wait(
                {consume_task, promote_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if consume_task in done and not consume_task.cancelled():
                consume_task.result()
        except asyncio.CancelledError:
            consume_task.cancel()
            promote_task.cancel()
            await asyncio.gather(consume_task, promote_task, return_exceptions=True)
            raise
