"""Small in-memory cache with the get/set(timeout=) interface of flask_caching."""

from __future__ import annotations

import threading
import time


class SimpleCache:
    """Thread safe dict with expiry; a host can pass its own flask_caching ``Cache`` instead"""

    def __init__(self, default_timeout: float = 300, max_entries: int = 10_000):
        self.default_timeout = default_timeout
        self.max_entries = max_entries
        self._data: dict = {}
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expires, value = item
            if expires and expires < time.time():
                del self._data[key]
                return None
            return value

    def set(self, key, value, timeout: float | None = None):
        timeout = self.default_timeout if timeout is None else timeout
        with self._lock:
            if len(self._data) >= self.max_entries:
                now = time.time()
                self._data = {k: v for k, v in self._data.items() if not v[0] or v[0] >= now}
                if len(self._data) >= self.max_entries:
                    self._data.pop(next(iter(self._data)))
            self._data[key] = (time.time() + timeout if timeout else 0, value)
        return True

    def delete(self, key):
        with self._lock:
            return self._data.pop(key, None) is not None

    def clear(self):
        with self._lock:
            self._data.clear()
        return True
