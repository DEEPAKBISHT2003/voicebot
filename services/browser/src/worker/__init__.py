"""
BrowserWorker Subprocess Package
Provides isolated Chromium worker processes, SessionContexts, and central BrowserManager orchestration.
"""

from .browser_worker import BrowserWorker, WorkerState
from .session_context import SessionContext, SessionState
from .worker_pool import WorkerPool, WorkerInfo
from .session_allocator import (
    SessionAllocator,
    CapacityError,
    AllocationTimeoutError,
    Reservation,
    QueuedRequest,
    SessionRecord,
)
from .worker_supervisor import WorkerSupervisor
from .browser_manager import BrowserManager, ManagerState, get_browser_manager

__all__ = [
    "BrowserWorker",
    "WorkerState",
    "SessionContext",
    "SessionState",
    "WorkerPool",
    "WorkerInfo",
    "SessionAllocator",
    "CapacityError",
    "AllocationTimeoutError",
    "Reservation",
    "QueuedRequest",
    "SessionRecord",
    "WorkerSupervisor",
    "BrowserManager",
    "ManagerState",
    "get_browser_manager",
]
