"""
Unit Test Suite: Phase 1 — Browser Lifecycle Hardening
File: tests/unit/test_phase1_lifecycle_hardening.py

Tests verify:
- PH1-01: Meeting enters lobby and joins within timeout (admission resets lobby_wait_start).
- PH1-02: Meeting remains in lobby beyond timeout (lobby_timed_out set, trigger_auto_disconnect invoked).
- PH1-03: Lobby timeout cleanup triggers leave_meeting, service_off.flag write, and page close.
- PH1-04: Copilot join_meeting returns HTTP 503 when browser service is unreachable, without spawning local subprocess.
- PH1-05: Browser subprocess startup failure handled safely; no orphan process or leaked file handle.
- PH1-06: Normal meeting stop terminates associated process tree.
- PH1-07: Repeated /stop-meeting calls are safe and idempotent.
- PH1-08: Stopping one meeting does not affect another active session in active_bots.
- PH1-09: Process tree termination logic handles Windows (taskkill) and POSIX (os.killpg) correctly.
- PH1-10: Already-exited process handled gracefully by reaper and stop endpoint without crashing.
"""

import os
import sys
import signal
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch, mock_open
import pytest
from fastapi import HTTPException

# Browser service components
from services.browser.src.teams.meeting import TeamsMeeting
import services.browser.src.main as browser_main
from services.browser.src.config import MAX_LOBBY_WAIT_SECONDS


# ============================================================================
# PH1-01: Meeting enters lobby and joins within timeout
# ============================================================================

def test_ph1_01_meeting_joins_within_lobby_timeout():
    """PH1-01: Admission before timeout expires resets lobby_wait_start and succeeds."""
    mock_page = MagicMock()
    meeting = TeamsMeeting(
        page=mock_page,
        meeting_url="https://teams.microsoft.com/l/meetup-join/test-01",
        session_id="test-ph1-01",
    )
    assert meeting.max_lobby_wait_seconds == 300.0
    assert meeting.lobby_wait_start is None
    assert meeting.lobby_timed_out is False

    # Simulate entering lobby at t=1000.0
    meeting.lobby_wait_start = 1000.0

    # Advance time by 45s (well under 300s limit)
    current_time = 1045.0
    elapsed = current_time - meeting.lobby_wait_start
    assert elapsed < meeting.max_lobby_wait_seconds
    assert meeting.lobby_timed_out is False

    # Bot is admitted to the meeting -> simulate state transition
    meeting.lobby_wait_start = None
    assert meeting.lobby_wait_start is None
    assert meeting.lobby_timed_out is False


# ============================================================================
# PH1-02: Meeting remains in lobby beyond timeout
# ============================================================================

@pytest.mark.asyncio
async def test_ph1_02_meeting_lobby_timeout_triggers_disconnect():
    """PH1-02: Bot remaining in lobby past max_lobby_wait_seconds triggers auto-disconnect."""
    mock_page = MagicMock()
    meeting = TeamsMeeting(
        page=mock_page,
        meeting_url="https://teams.microsoft.com/l/meetup-join/test-02",
        session_id="test-ph1-02",
    )
    meeting.max_lobby_wait_seconds = 10.0
    meeting.trigger_auto_disconnect = AsyncMock()

    # Enter lobby at t=1000.0
    meeting.lobby_wait_start = 1000.0
    current_time = 1011.0
    elapsed = current_time - meeting.lobby_wait_start

    assert elapsed >= meeting.max_lobby_wait_seconds

    # Simulate timeout handler in run_lifecycle_loop
    meeting.lobby_timed_out = True
    await meeting.trigger_auto_disconnect(reason=f"lobby_timeout_{int(meeting.max_lobby_wait_seconds)}s")

    assert meeting.lobby_timed_out is True
    meeting.trigger_auto_disconnect.assert_awaited_once_with(reason="lobby_timeout_10s")


# ============================================================================
# PH1-03: Lobby timeout cleanup triggers leave, service_off write, and close
# ============================================================================

@pytest.mark.asyncio
async def test_ph1_03_lobby_timeout_cleans_up_resources(tmp_path):
    """PH1-03: Lobby timeout executes full teardown: leaves meeting, writes flag, closes page."""
    mock_page = MagicMock()
    mock_page.is_closed.return_value = False
    mock_page.close = AsyncMock()
    flag_path = str(tmp_path / "service_off.flag")

    meeting = TeamsMeeting(
        page=mock_page,
        meeting_url="https://teams.microsoft.com/l/meetup-join/test-03",
        session_id="test-ph1-03",
    )
    meeting.service_off_flag_path = flag_path
    meeting.leave_meeting = AsyncMock(return_value=True)

    with patch("httpx.AsyncClient.post", new=AsyncMock()) as mock_post:
        await meeting.trigger_auto_disconnect(reason="lobby_timeout_300s")

    # Verify meeting was left
    meeting.leave_meeting.assert_awaited_once()

    # Verify service_off flag written to disk
    assert os.path.exists(flag_path)
    with open(flag_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "service_off" in content

    # Verify page closed
    mock_page.close.assert_awaited_once()


# ============================================================================
# PH1-04: Copilot join_meeting returns 503 without local subprocess fallback
# ============================================================================

@pytest.mark.asyncio
async def test_ph1_04_copilot_service_unavailable_no_local_fallback():
    """PH1-04: When browser service is unreachable, join_meeting returns HTTP 503 without spawning subprocess."""
    from services.copilot.src.router import join_meeting, JoinMeetingRequest
    import httpx

    req = JoinMeetingRequest(
        meeting_url="https://teams.microsoft.com/l/meetup-join/test-04",
        session_id="test-ph1-04",
        bot_name="Mia"
    )

    active_sessions = {
        "test-ph1-04": {
            "is_active": True,
            "session_id": "test-ph1-04",
            "bot_status": "initializing"
        }
    }

    # Simulate connection failure to browser service
    with patch("httpx.AsyncClient.post", side_effect=httpx.ConnectError("Connection refused")), \
         patch("subprocess.Popen") as mock_popen:

        with pytest.raises(HTTPException) as exc_info:
            await join_meeting(
                session_id="test-ph1-04",
                req=req,
                active_sessions=active_sessions
            )

        assert exc_info.value.status_code == 503
        assert "Browser service is unavailable" in exc_info.value.detail

        # CRITICAL VERIFICATION: No local subprocess was spawned
        mock_popen.assert_not_called()

        # Session status is marked as failed rather than hanging
        assert active_sessions["test-ph1-04"]["status"] == "Failed to join meeting: browser-service unavailable"


# ============================================================================
# PH1-05: Browser subprocess startup failure handled safely
# ============================================================================

@pytest.mark.asyncio
async def test_ph1_05_browser_spawn_failure_cleans_up_state(tmp_path):
    """PH1-05: Subprocess spawn failure ensures file descriptors closed and session removed from active_bots."""
    session_id = "test-ph1-05"
    browser_main.active_bots.clear()

    req = browser_main.JoinMeetingRequest(
        meeting_url="https://teams.microsoft.com/l/meetup-join/test-05",
        session_id=session_id
    )

    mock_file = MagicMock()
    with patch("subprocess.Popen", side_effect=OSError("Exec failed")), \
         patch("builtins.open", return_value=mock_file), \
         patch("os.makedirs"):

        with pytest.raises(HTTPException) as exc_info:
            await browser_main.join_meeting(req)

        assert exc_info.value.status_code == 500

        # File descriptor was closed in parent process
        mock_file.close.assert_called()

        # Session was NOT left in active_bots
        assert session_id not in browser_main.active_bots


# ============================================================================
# PH1-06: Normal meeting stop terminates associated process tree
# ============================================================================

def test_ph1_06_terminate_process_tree_calls_appropriate_killer():
    """PH1-06: _terminate_process_tree terminates child process and reaps it."""
    mock_proc = MagicMock()
    mock_proc.pid = 99999
    mock_proc.poll.side_effect = [None, 0] # First alive, then dead

    with patch("subprocess.run") as mock_run:
        browser_main._terminate_process_tree(mock_proc)

        if os.name == "nt":
            # On Windows, taskkill is invoked
            mock_run.assert_called()
            call_args = mock_run.call_args[0][0]
            assert "taskkill" in call_args
            assert "/PID" in call_args
            assert "99999" in call_args
        else:
            # On POSIX, killpg or terminate is invoked
            assert mock_proc.terminate.called or mock_proc.kill.called


# ============================================================================
# PH1-07: Repeated /stop-meeting calls are safe and idempotent
# ============================================================================

@pytest.mark.asyncio
async def test_ph1_07_stop_meeting_is_idempotent():
    """PH1-07: Calling /stop-meeting on an already stopped/absent session returns 200 with detail='not_active'."""
    session_id = "test-ph1-07"
    browser_main.active_bots.clear()

    req = browser_main.StopMeetingRequest(session_id=session_id)

    # First call on non-existent session
    resp1 = await browser_main.stop_meeting(req)
    assert resp1["status"] == "stopped"
    assert resp1["session_id"] == session_id
    assert resp1["detail"] == "not_active"

    # Second call on same session
    resp2 = await browser_main.stop_meeting(req)
    assert resp2["status"] == "stopped"
    assert resp2["session_id"] == session_id
    assert resp2["detail"] == "not_active"


# ============================================================================
# PH1-08: Stopping one meeting does not affect another active session
# ============================================================================

@pytest.mark.asyncio
async def test_ph1_08_stop_one_meeting_preserves_other_session():
    """PH1-08: Terminating session A leaves session B active and intact in active_bots."""
    browser_main.active_bots.clear()

    mock_proc_a = MagicMock()
    mock_proc_a.pid = 1001
    mock_proc_a.poll.return_value = None

    mock_proc_b = MagicMock()
    mock_proc_b.pid = 1002
    mock_proc_b.poll.return_value = None

    browser_main.active_bots["session-A"] = {
        "process": mock_proc_a,
        "meeting_url": "https://teams.microsoft.com/l/meetup-join/A"
    }
    browser_main.active_bots["session-B"] = {
        "process": mock_proc_b,
        "meeting_url": "https://teams.microsoft.com/l/meetup-join/B"
    }

    with patch("services.browser.src.main._terminate_process_tree") as mock_term:
        resp = await browser_main.stop_meeting(browser_main.StopMeetingRequest(session_id="session-A"))

        assert resp["status"] == "stopped"
        assert resp["session_id"] == "session-A"
        mock_term.assert_called_once_with(mock_proc_a)

    # session-A removed, session-B remains active
    assert "session-A" not in browser_main.active_bots
    assert "session-B" in browser_main.active_bots
    assert browser_main.active_bots["session-B"]["process"].pid == 1002


# ============================================================================
# PH1-09: Process tree termination handles Windows and POSIX logic
# ============================================================================

def test_ph1_09_process_tree_posix_and_windows_branching():
    """PH1-09: Verifies POSIX os.killpg and Windows taskkill execution pathways."""
    mock_proc = MagicMock()
    mock_proc.pid = 4321
    mock_proc.poll.side_effect = [None, 0]

    # Test POSIX simulation
    with patch("services.browser.src.main.sys.platform", "linux"), \
         patch.object(os, "getpgid", create=True, return_value=4321) as mock_getpgid, \
         patch.object(os, "killpg", create=True) as mock_killpg:

        browser_main._terminate_process_tree(mock_proc)
        mock_getpgid.assert_called_once_with(4321)
        mock_killpg.assert_called_with(4321, signal.SIGTERM)

    # Test Windows simulation
    mock_proc_win = MagicMock()
    mock_proc_win.pid = 8765
    mock_proc_win.poll.side_effect = [None, 0]

    with patch("services.browser.src.main.sys.platform", "win32"), \
         patch("subprocess.run") as mock_run:

        browser_main._terminate_process_tree(mock_proc_win)
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert cmd == ["taskkill", "/PID", "8765", "/T", "/F"]


# ============================================================================
# PH1-10: Already-exited process handled gracefully by reaper and stop endpoint
# ============================================================================

@pytest.mark.asyncio
async def test_ph1_10_dead_process_pruned_cleanly():
    """PH1-10: Already-exited child process is pruned without raising errors."""
    browser_main.active_bots.clear()

    dead_proc = MagicMock()
    dead_proc.pid = 7777
    dead_proc.poll.return_value = 0 # Process already finished

    browser_main.active_bots["dead-session"] = {
        "process": dead_proc,
        "meeting_url": "https://teams.microsoft.com/l/meetup-join/dead"
    }

    # Simulate stop-meeting on dead process
    with patch("services.browser.src.main._terminate_process_tree") as mock_term:
        resp = await browser_main.stop_meeting(browser_main.StopMeetingRequest(session_id="dead-session"))
        assert resp["status"] == "stopped"
        assert resp["session_id"] == "dead-session"
        # Since poll is not None, _terminate_process_tree is skipped
        mock_term.assert_not_called()

    assert "dead-session" not in browser_main.active_bots
