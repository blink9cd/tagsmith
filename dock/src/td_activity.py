"""Lock-guarded ``last_activity`` and ``close_deadline`` mixin for dock HTTP apps."""

from __future__ import annotations

import threading


class ActivityMixin:
    """Mixin providing thread-safe ``last_activity`` and ``close_deadline`` state.

    Subclasses must initialize ``self._lock``, ``self._last_activity``, and
    ``self._close_deadline`` in ``__init__``.
    """

    _lock: threading.Lock
    _last_activity: float
    _close_deadline: float | None

    @property
    def last_activity(self) -> float:
        """Timestamp of the last request activity, read under ``_lock``."""
        with self._lock:
            return self._last_activity

    @last_activity.setter
    def last_activity(self, value: float) -> None:
        with self._lock:
            self._last_activity = value

    @property
    def close_deadline(self) -> float | None:
        """Optional pagehide close deadline, read under ``_lock``."""
        with self._lock:
            return self._close_deadline

    @close_deadline.setter
    def close_deadline(self, value: float | None) -> None:
        with self._lock:
            self._close_deadline = value

    def _record_activity(
        self, now: float, *, grace_s: float | None = None, clear_deadline: bool = True
    ) -> None:
        """Update ``_last_activity`` and ``_close_deadline`` atomically under ``_lock``."""
        with self._lock:
            self._last_activity = now
            if grace_s is not None:
                self._close_deadline = now + grace_s
            elif clear_deadline:
                self._close_deadline = None
