"""Session-owned deduplication of concurrent computations."""

from collections.abc import Callable, Hashable
from threading import Event, Lock
from typing import Generic, TypeVar

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class SingleFlight(Generic[K, V]):
    """Allow at most one active computation per key, without retaining results.

    Successful values must be published by ``compute`` to an external cache.
    If a value is absent there (failed, cancelled, rejected or evicted), a
    waiting caller may become the next leader and compute it again.
    Reentrant calls for the same key are not supported.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._flights: dict[K, Event] = {}

    def run(
        self,
        key: K,
        lookup: Callable[[], V | None],
        compute: Callable[[], V],
        check: Callable[[], None],
    ) -> V:
        """Return a cached value or compute it as the sole leader for ``key``.

        ``check`` raises to abort this caller on cancellation or source
        mutation. Callbacks are never invoked while the internal lock is held.
        """
        while True:
            check()
            value = lookup()
            if value is not None:
                return value

            with self._lock:
                event = self._flights.get(key)
                leader = event is None
                if event is None:
                    event = self._flights[key] = Event()

            if leader:
                try:
                    check()
                    value = lookup()
                    return value if value is not None else compute()
                finally:
                    with self._lock:
                        del self._flights[key]
                    event.set()

            while not event.wait(0.05):
                check()
