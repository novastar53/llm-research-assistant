"""Bounded, idle-expiring caches for Explorer reads."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from functools import wraps
from threading import Lock
from time import monotonic
from typing import Generic, TypeVar
from weakref import ref

K = TypeVar("K")
V = TypeVar("V")
IDLE_SECONDS = 30 * 60


class RecentCache(Generic[K, V]):
    """LRU with an optional weight budget. Never hold the lock across I/O."""

    def __init__(self, limit: int, *, budget: int | None = None) -> None:
        if limit < 1 or (budget is not None and budget < 1):
            raise ValueError("cache limits must be positive")
        self.limit = limit
        self.budget = budget
        self._lock = Lock()
        self._items: OrderedDict[K, tuple[V, int, float]] = OrderedDict()
        self._weight = 0

    def _remove_oldest(self) -> None:
        _, (_, weight, _) = self._items.popitem(last=False)
        self._weight -= weight

    def _expire(self, now: float) -> None:
        while self._items and now - next(iter(self._items.values()))[2] >= IDLE_SECONDS:
            self._remove_oldest()

    def expire(self) -> None:
        with self._lock:
            self._expire(monotonic())

    def get(self, key: K) -> V | None:
        with self._lock:
            now = monotonic()
            self._expire(now)
            item = self._items.get(key)
            if item is None:
                return None
            value, weight, _ = item
            self._items[key] = (value, weight, now)
            self._items.move_to_end(key)
            return value

    def pop(self, key: K) -> V | None:
        with self._lock:
            self._expire(monotonic())
            item = self._items.pop(key, None)
            if item is None:
                return None
            self._weight -= item[1]
            return item[0]

    def put(self, key: K, value: V, weight: int = 1) -> bool:
        with self._lock:
            now = monotonic()
            self._expire(now)
            previous = self._items.pop(key, None)
            if previous:
                self._weight -= previous[1]
            if self.budget is not None and weight > self.budget:
                return False
            self._items[key] = (value, weight, now)
            self._weight += weight
            while len(self._items) > self.limit or (
                self.budget is not None and self._weight > self.budget
            ):
                self._remove_oldest()
            return True


class RepositoryReads(RecentCache[tuple, tuple]):
    """Cache a single read function without keeping its repository or server alive."""

    def memoize(self, read: Callable) -> Callable:
        @wraps(read)
        def cached(repo, *args):
            key = (ref(repo), *args)
            result = self.get(key)
            if result is None:
                result = read(repo, *args)
                self.put(key, result)
            return result

        return cached
