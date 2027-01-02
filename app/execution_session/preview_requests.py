"""Prevent a late registration from resurrecting an already retired preview."""

from collections import OrderedDict
from time import monotonic


class RetiredPreviewRequests:
    # Larger than the maximum local HTTP attach timeout (135s). All accesses
    # are synchronous on the backend event loop. Overflow refuses new opens
    # temporarily rather than letting an evicted, still-in-flight request win.
    ttl = 180
    limit = 512

    def __init__(self) -> None:
        self._expires: OrderedDict[object, float] = OrderedDict()
        self._quarantine_until = 0.0

    def retire(self, key: object) -> None:
        now = monotonic()
        while self._expires and next(iter(self._expires.values())) < now:
            self._expires.popitem(last=False)
        self._expires[key] = now + self.ttl
        self._expires.move_to_end(key)
        if len(self._expires) > self.limit:
            _, until = self._expires.popitem(last=False)
            self._quarantine_until = max(self._quarantine_until, until)

    def contains(self, key: object) -> bool:
        return max(self._quarantine_until, self._expires.get(key, 0)) >= monotonic()
