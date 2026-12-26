"""Bounded in-process development limiter; not a distributed production control."""
from collections import OrderedDict
from threading import Lock
from time import monotonic


class LocalLimiter:
    def __init__(self, limit=20, window=60, capacity=4096, clock=monotonic):
        self.limit, self.window, self.capacity, self.clock = limit, window, capacity, clock
        self.entries = OrderedDict()
        self.lock = Lock()

    def allow(self, key):
        with self.lock:
            now = self.clock()
            while self.entries:
                first = next(iter(self.entries))
                if self.entries[first][0] + self.window > now:
                    break
                self.entries.popitem(last=False)
            entry = self.entries.get(key)
            if entry is None:
                if len(self.entries) >= self.capacity:
                    return False
                self.entries[key] = (now, 1)
                return True
            start, count = entry
            if count >= self.limit:
                return False
            self.entries[key] = (start, count + 1)
            return True
