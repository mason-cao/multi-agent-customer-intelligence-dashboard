"""In-process sliding-window limits.

The API runs as a single process (generation workers are threads in it), so
limits live in memory. They are global rather than per client: behind the
Vercel and Railway proxies, the connecting address is a proxy, and a client
address read from X-Forwarded-For can be forged.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Hashable


class SlidingWindow:
    """Remembers entries for `seconds` and reports when `limit` are held.

    A limit of 0 or less disables the cap; entries are still remembered.
    """

    def __init__(self, limit: int, seconds: float, clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.seconds = seconds
        self._clock = clock
        self._entries: deque[tuple[float, Hashable]] = deque()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        while self._entries and now - self._entries[0][0] >= self.seconds:
            self._entries.popleft()

    def retry_after(self) -> int | None:
        """Seconds until the oldest entry ages out, or None if not full."""
        with self._lock:
            now = self._clock()
            self._prune(now)
            if self.limit <= 0 or len(self._entries) < self.limit:
                return None
            return max(1, math.ceil(self.seconds - (now - self._entries[0][0])))

    def add(self, key: Hashable = None) -> None:
        with self._lock:
            now = self._clock()
            self._prune(now)
            self._entries.append((now, key))

    def contains(self, key: Hashable) -> bool:
        with self._lock:
            self._prune(self._clock())
            return any(entry_key == key for _, entry_key in self._entries)

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()
