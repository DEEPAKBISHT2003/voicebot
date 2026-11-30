"""
Load Generator for Phase 2F Synthetic Test Harness.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.

Dispatches concurrent synthetic session allocation requests, measures latency distributions
(warm vs cold), and supports deterministic barrier synchronization without arbitrary sleeps.
"""

import time
import asyncio
import uuid
from typing import List, Dict, Any, Optional
from dataclasses import dataclass, field
from loguru import logger


@dataclass
class AllocationResult:
    session_id: str
    status_code: int
    duration_seconds: float
    start_time: float
    end_time: float
    success: bool
    is_warm: bool = True
    response_data: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None


class LoadGenerator:
    """
    Coordinates asynchronous concurrent allocation load against BrowserManager or FastAPI client.
    """

    def __init__(self):
        self.results: List[AllocationResult] = []

    async def submit_single_join(
        self,
        target: Any,  # AsyncClient or BrowserManager
        session_id: str,
        meeting_url: str = "https://teams.microsoft.com/l/meetup-join/mock-test",
        bot_name: str = "TestBot",
        bot_role: str = "assistant",
        barrier: Optional[asyncio.Barrier] = None,
        is_warm: bool = True,
    ) -> AllocationResult:
        """
        Dispatches a single join request. If a barrier is provided, waits for all
        concurrent participants before proceeding.
        """
        if barrier:
            await barrier.wait()

        start = time.time()
        success = False
        status_code = 0
        resp_data = None
        err_msg = None

        try:
            # Check if target is an httpx.AsyncClient or BrowserManager
            if hasattr(target, "post"):
                resp = await target.post(
                    "/join-meeting",
                    json={
                        "session_id": session_id,
                        "meeting_url": meeting_url,
                        "bot_name": bot_name,
                        "bot_role": bot_role,
                    },
                    timeout=35.0,
                )
                status_code = resp.status_code
                try:
                    resp_data = resp.json()
                except Exception:
                    resp_data = {"text": resp.text}
                success = (status_code == 200)
                if not success:
                    err_msg = resp_data.get("detail", str(resp_data))
            else:
                # BrowserManager directly
                if hasattr(target, "allocate_session"):
                    res = await target.allocate_session(
                        session_id=session_id,
                        meeting_url=meeting_url,
                        bot_name=bot_name,
                        bot_role=bot_role,
                    )
                else:
                    res = await target.join_meeting(
                        session_id=session_id,
                        meeting_url=meeting_url,
                        bot_name=bot_name,
                        bot_role=bot_role,
                    )
                status_code = 200
                success = True
                resp_data = res
        except Exception as e:
            status_code = 500
            success = False
            err_msg = str(e)

        end = time.time()
        duration = end - start

        res_obj = AllocationResult(
            session_id=session_id,
            status_code=status_code,
            duration_seconds=round(duration, 3),
            start_time=start,
            end_time=end,
            success=success,
            is_warm=is_warm,
            response_data=resp_data,
            error_message=err_msg,
        )
        self.results.append(res_obj)
        logger.debug(
            f"[LoadGenerator] Session {session_id}: status={status_code}, duration={duration:.3f}s, success={success}"
        )
        return res_obj

    async def generate_concurrent_joins(
        self,
        target: Any,
        session_ids: List[str],
        use_barrier: bool = True,
        is_warm: bool = True,
    ) -> List[AllocationResult]:
        """
        Dispatches multiple session requests simultaneously.
        Uses asyncio.Barrier to guarantee concurrent departure.
        """
        n = len(session_ids)
        barrier = asyncio.Barrier(n) if use_barrier else None

        tasks = [
            asyncio.create_task(
                self.submit_single_join(
                    target=target,
                    session_id=sid,
                    barrier=barrier,
                    is_warm=is_warm,
                )
            )
            for sid in session_ids
        ]

        results = await asyncio.gather(*tasks, return_exceptions=False)
        return results
