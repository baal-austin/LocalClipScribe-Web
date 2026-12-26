"""Bounded monitoring only; never use this buffer for authorization state."""
import threading
from collections import deque


class EventBuffer:
    def __init__(self, capacity=4096):
        if type(capacity) is not int or not 1 <= capacity <= 65536:
            raise ValueError('invalid monitoring capacity')
        self.capacity = capacity
        self._items = deque(maxlen=capacity)
        self._lock = threading.RLock()
        self.total = 0

    def append(self, value):
        with self._lock:
            self._items.append(value)
            self.total += 1

    def snapshot(self):
        with self._lock:
            return {'records': list(self._items), 'total': self.total,
                    'evicted': max(0, self.total-self.capacity), 'capacity': self.capacity}

    def __iter__(self):
        return iter(self.snapshot()['records'])

    def __len__(self):
        with self._lock:
            return len(self._items)

    def __getitem__(self, index):
        return self.snapshot()['records'][index]

    def __eq__(self, other):
        return list(self) == other


def write_event(path, fields):
    """New rotating namespace: never rotate/delete pre-R1 acceptance evidence."""
    import json
    import logging
    import msvcrt
    import os
    from logging.handlers import RotatingFileHandler
    from pathlib import Path
    target = Path(str(path) + '.budget-v1.log')
    target.parent.mkdir(parents=True, exist_ok=True)
    allowed = {'event', 'time', 'pid', 'error_type'}
    payload = {k: v for k, v in fields.items() if k in allowed}
    with EventBuffer._file_lock, open(str(target)+'.lock', 'a+b') as lock:
        lock.seek(0)
        # Windows byte locks are mandatory: never read a byte another process
        # may already own. Locking beyond EOF is supported by msvcrt.
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        try:
            if os.fstat(lock.fileno()).st_size == 0:
                lock.write(b'0')
                lock.flush()
            handler = RotatingFileHandler(target, maxBytes=10*1024*1024,
                                          backupCount=5, encoding='utf-8')
            try:
                handler.emit(logging.LogRecord('manager', logging.INFO, '', 0,
                             json.dumps(payload, allow_nan=False), (), None))
            finally:
                handler.close()
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


EventBuffer._file_lock = threading.Lock()
