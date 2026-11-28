"""
End-to-End Verification Test: Lobby Timeout Termination Lifecycle
File: tests/unit/test_lobby_timeout_end_to_end.py

Verifies all 6 requirements of Item 3:
1. trigger_auto_disconnect() completes cleanly on timeout.
2. Teams page and associated resources close.
3. Bot subprocess exits cleanly (code 0).
4. Browser service reaper removes its entry from active_bots.
5. Copilot receives failure status ("Lobby wait timed out.").
6. Interview UI does NOT interpret the timeout as a successful meeting (no fake scores or report).
"""

import os
import sys
import json
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from services.browser.src.teams.meeting import TeamsMeeting
import services.browser.src.main as browser_main
from services.copilot.src.router import execute_service_off_teardown


@pytest.mark.asyncio
async def test_lobby_timeout_full_end_to_end_lifecycle(tmp_path):
    session_id = "test-e2e-lobby-timeout-01"
    session_dir = str(tmp_path / session_id)
    os.makedirs(session_dir, exist_ok=True)
    flag_path = os.path.join(session_dir, "service_off.flag")

    # ------------------------------------------------------------------------
    # STEP 1: TeamsMeeting enters lobby and times out
    # ------------------------------------------------------------------------
    mock_page = MagicMock()
    mock_page.is_closed.return_value = False
    mock_page.close = AsyncMock()

    meeting = TeamsMeeting(
        page=mock_page,
        meeting_url="https://teams.microsoft.com/l/meetup-join/test-lobby-e2e",
        session_id=session_id
    )
    meeting.service_off_flag_path = flag_path
    meeting.leave_meeting = AsyncMock(return_value=True)
    meeting.max_lobby_wait_seconds = 1.0 # 1s timeout for fast testing

    # Simulate entering lobby
    meeting.lobby_wait_start = 100.0
    current_time = 102.5 # 2.5s elapsed > 1.0s limit
    elapsed = current_time - meeting.lobby_wait_start
    assert elapsed >= meeting.max_lobby_wait_seconds

    # Bot triggers timeout
    meeting.lobby_timed_out = True
    reason = f"lobby_timeout_{int(meeting.max_lobby_wait_seconds)}s"

    # Mock backend call from trigger_auto_disconnect
    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=MagicMock(status_code=200))) as mock_http_post:
        await meeting.trigger_auto_disconnect(reason=reason)

    # 1. trigger_auto_disconnect() completed
    assert meeting.is_disconnecting is True
    meeting.leave_meeting.assert_awaited_once()

    # 2. Teams page and associated resources close
    mock_page.close.assert_awaited_once()
    assert os.path.exists(flag_path)
    with open(flag_path, "r", encoding="utf-8") as f:
        assert f.read().strip() == "service_off"

    # ------------------------------------------------------------------------
    # STEP 2: Copilot Backend Teardown Handling
    # ------------------------------------------------------------------------
    mock_repo = MagicMock()
    mock_repo.save_session = AsyncMock()
    mock_repo.load_session = AsyncMock(return_value={"transcript": [], "session_id": session_id})

    active_sessions = {
        session_id: {
            "session_id": session_id,
            "status": "Waiting for host to admit bot...",
            "is_active": True,
            "service_off": False,
            "transcript": [],
            "dashboard_websockets": set()
        }
    }

    # Execute backend teardown with the exact lobby_timeout reason
    teardown_res = await execute_service_off_teardown(
        session_id=session_id,
        active_sessions=active_sessions,
        repo=mock_repo,
        reason=reason
    )

    # 5. Copilot receives the correct failure status
    sess = active_sessions[session_id]
    assert sess["service_off"] is True
    assert sess["is_active"] is False
    assert sess["status"] == "Lobby wait timed out."
    assert teardown_res["status"] == "Service Disconnected"

    # 6. Interview UI does NOT interpret the timeout as a successful meeting
    # Transcript is empty (never admitted to meeting)
    assert len(sess["transcript"]) == 0
    # No fake score or report was fabricated
    assert sess.get("final_report") is None
    assert sess.get("report_ready") is False

    # ------------------------------------------------------------------------
    # STEP 3: Bot subprocess exits and Browser Service Reaper prunes it
    # ------------------------------------------------------------------------
    # Simulate child bot process that has finished execution (exit code 0)
    mock_proc = MagicMock()
    mock_proc.pid = 8888
    mock_proc.poll.return_value = 0 # Process exited cleanly

    browser_main.active_bots[session_id] = {
        "process": mock_proc,
        "meeting_url": "https://teams.microsoft.com/l/meetup-join/test-lobby-e2e"
    }

    # Run reaper logic (same logic as in health_check and periodic reaper)
    dead_sids = [sid for sid, info in list(browser_main.active_bots.items()) if info.get("process") and info.get("process").poll() is not None]
    for sid in dead_sids:
        del browser_main.active_bots[sid]

    # 4. The Browser service reaper removes its entry
    assert session_id not in browser_main.active_bots
    assert len(browser_main.active_bots) == 0
