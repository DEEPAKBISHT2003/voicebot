"""
Canonical Queue Instrumentation for Phase 2F Allocator Tests.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.

Provides a polymorphic drop-in replacement for SessionAllocator._queue (built-in list)
to achieve deterministic, zero-sleep queue admission synchronization during concurrent
allocation and capacity testing.
"""

import asyncio
import time
from typing import Any, Dict, List, Optional
from loguru import logger


class InstrumentedQueue(list):
    """
    Polymorphic drop-in replacement for SessionAllocator._queue (built-in list).
    Intercepts append() inside SessionAllocator's locked critical section and signals
    a per-session asyncio.Event created within the active test coroutine.

    Audited SessionAllocator queue operations (100% polymorphic):
    1. len(self._queue) -> supported via list.__len__
    2. bool(self._queue) -> supported via list.__len__ != 0
    3. self._queue[0] -> supported via list.__getitem__
    4. self._queue.pop(0) -> supported via list.pop(0)
    5. self._queue.append(req) -> intercepted to signal admission_events under lock
    6. req in self._queue -> supported via list.__contains__
    7. self._queue.remove(req) -> supported via list.remove
    """

    def __init__(self, initial: Optional[List[Any]] = None):
        super().__init__(initial or [])
        self.admission_events: Dict[str, asyncio.Event] = {}
        self.admission_log: List[Dict[str, Any]] = []

    def register_session(self, session_id: str, event: asyncio.Event) -> None:
        """
        Register a per-session asyncio.Event created in the active test coroutine.
        When SessionAllocator._queue.append() is called for this session, the event
        is set immediately while SessionAllocator._lock is held.
        """
        self.admission_events[session_id] = event

    def append(self, item: Any) -> None:
        """
        Intercepts queue insertion under SessionAllocator's lock.
        Appends item, logs admission, and triggers registered event.
        """
        super().append(item)
        sid = getattr(item, "session_id", None)
        timestamp = time.time()
        self.admission_log.append({
            "session_id": sid,
            "request_id": getattr(item, "request_id", None),
            "timestamp": timestamp,
            "queue_depth_after": len(self),
        })
        logger.debug(f"[InstrumentedQueue] Enqueued session_id={sid}, depth={len(self)}")
        if sid in self.admission_events:
            self.admission_events[sid].set()

    def remove(self, item: Any) -> None:
        """Logs removal (cancellation or unblock)."""
        super().remove(item)
        sid = getattr(item, "session_id", None)
        logger.debug(f"[InstrumentedQueue] Removed session_id={sid}, depth={len(self)}")

    def pop(self, index: int = -1) -> Any:
        """Logs pop operation (FIFO dispatch)."""
        item = super().pop(index)
        sid = getattr(item, "session_id", None)
        logger.debug(f"[InstrumentedQueue] Popped session_id={sid}, depth={len(self)}")
        return item

    async def wait_for_admission(self, session_id: str, timeout: float = 5.0) -> bool:
        """
        Convenience coroutine: awaits admission of a registered session up to timeout.
        Returns True if admitted, raises asyncio.TimeoutError if expired.
        """
        if session_id not in self.admission_events:
            raise KeyError(f"Session {session_id} not registered with InstrumentedQueue")
        event = self.admission_events[session_id]
        await asyncio.wait_for(event.wait(), timeout=timeout)
        return True
