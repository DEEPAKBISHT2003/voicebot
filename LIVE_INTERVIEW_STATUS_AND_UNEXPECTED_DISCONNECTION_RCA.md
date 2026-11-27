# Root Cause Analysis: Incorrect Interview Status and Unauthorized Bot Disconnection from Dashboard

**Document Name:** `LIVE_INTERVIEW_STATUS_AND_UNEXPECTED_DISCONNECTION_RCA.md`  
**Date:** November 23, 2026  
**Status:** Investigation Complete — No Source Code Modified  
**Target Systems:** Interview Service, Copilot Service, Browser Microservice (Teams Bot), Frontend React Dashboard  

---

## 1. Executive Summary

A critical issue was reported in the **Interviews & Meetings Directory Dashboard** where interviews actively in progress failed to display the expected **"ONGOING..."** badge and instead showed **"Completed"** or **"No Transcript"**, rendering the **"Results"** and **"View"** action buttons. 

More critically, when an administrator who is not managing the active interview clicks **"Results"** from the dashboard, the meeting bot unexpectedly disconnects and leaves the live Microsoft Teams meeting, terminating the active interview.

### Key Investigation Findings

1. **Root Cause of Status Regression (Displaying "Results" / "View" instead of "ONGOING...")**:
   - In commit `79192b2190c1d9f925404308e7dcecdbfb323f04`, an authoritative helper `is_session_ongoing(session_id, rec, active_sessions, copilot_active)` was created, and `rec["is_ongoing"]` was assigned for each session in `services/interview/src/api/interviews.py`.
   - In subsequent commit `3a1ad15fbe5e9b1adc05c81651d546ae366d02a0` ("pagination"), the `list_interviews` endpoint was refactored to support database-level unified pagination (`query_unified_page`). During this refactor:
     - In the unified database pagination path (`query_unified_page`), `rec["is_ongoing"]` was **completely omitted**.
     - In the in-memory fallback slicing path, the code comment `# Resolve actual interviewer name, organizer fields, authoritative is_ongoing status, and normalized timestamp for every record` was retained, but the line `rec["is_ongoing"] = is_session_ongoing(...)` was **accidentally deleted**.
   - As a result, the `GET /api/interviews` response contains no `is_ongoing` property (`undefined` on the frontend).
   - In `frontend-new/src/pages/InterviewsList.tsx` (lines 606–642), when `session.is_ongoing` is falsy, the component defaults to displaying `Completed` (if `transcript.length > 0`) or `No Transcript`, and unconditionally displays the interactive **"View"** and **"Results"** buttons instead of hiding them and showing `"Live interview in progress"`.

2. **Root Cause of Unauthorized Bot Disconnection**:
   - **Architectural Routing Misalignment**: The "Results" button in `InterviewsList.tsx` (line 635) executes `navigate('/copilots/' + session.session_id)`. Rather than navigating to a dedicated read-only dossier/report view, it routes directly to the live interactive moderator console (`frontend-new/src/copilot/pages/CopilotSession.tsx`).
   - **The "Exit Room" Trap (`<ArrowLeft>`)**: In `CopilotSession.tsx` (lines 474–480), the header's back navigation button (`<ArrowLeft>`) is wired to `handleEndSession()`:
     ```tsx
     const handleEndSession = async () => {
       stopConnection();
       if (id) {
         try { await stopCopilot(id); } catch (e) { ... }
       }
       navigate('/');
     };
     ```
     When an administrator clicks "Results" expecting to see a candidate dossier, realizes the interview is live, and clicks the top-left back arrow to return to the dashboard, `handleEndSession()` invokes `POST /api/copilot/{session_id}/stop`.
   - **Broken Object-Level Authorization (BOLA)**: The backend endpoint `POST /api/copilot/{session_id}/stop` in `services/copilot/src/router.py` (lines 187–235) contains **no session ownership verification**. Any authenticated user (including an observing administrator) can stop any session.
   - **Direct Bot Subprocess Termination**: `stop_copilot` sends an HTTP request to `http://browser-service:8002/stop-meeting` (which runs `taskkill /PID {pid} /T /F` or `proc.terminate()`) and terminates the local `bot_process` subprocess. This forcibly kills the Playwright Teams bot process, disconnecting it from the Teams meeting immediately.
   - **Secondary Disconnection Vector**: If the administrator clicks "Disconnect" or "View Final Results", `POST /api/copilot/{session_id}/service-off` or `POST /api/copilot/{session_id}/finalize` is triggered, both of which instruct the bot to leave the meeting or terminate its process (lines 461–500 and 2276–2284 in `router.py`).
   - **Third Disconnection Vector (Draft Report Collision)**: In `services/copilot/src/websocket/handler.py` (lines 186–218), connecting to `/api/ws/copilot/{session_id}` checks `has_final_report = bool(sess.get("final_report"))`. If a partial/unfinalized evaluation dictionary exists on the record, the websocket handler erroneously treats the session as finished, marks `sess["is_active"] = False`, terminates the monitor task, and initiates background teardown (`_execute_service_off_finalization`).

---

## 2. Expected vs. Actual Behavior

| Capability / Scenario | Expected Behavior | Actual Observed Behavior |
| :--- | :--- | :--- |
| **Status Badge for Active Interviews** | Live interviews must display `<Badge variant="ongoing">ONGOING</Badge>`. | Displays `<Badge variant="success">Completed</Badge>` or `<Badge variant="warning">No Transcript</Badge>`. |
| **Action Column for Active Interviews** | The Actions column must render an informational non-clickable pill: `<span ...>Live interview in progress</span>`. Action buttons ("View" and "Results") must be hidden. | Renders interactive `<Button>View</Button>` and `<Button>Results</Button>`. |
| **Backend API Contract (`GET /api/interviews`)** | Every session record returned in the paginated envelope must include `is_ongoing: true` (if active) or `is_ongoing: false`. | `is_ongoing` property is omitted (`undefined` in frontend JSON). |
| **Results Action Destination** | Clicking "Results" must open a strictly read-only candidate evaluation dossier. If the interview is ongoing, the button should be disabled. | Navigates directly to `/copilots/{session_id}`, which is the live interactive moderator console with live control capabilities. |
| **Back Button Navigation in Live Console** | Clicking the back navigation arrow (`<ArrowLeft>`) must navigate back to `/` without side effects. | Calls `handleEndSession()`, which issues `POST /api/copilot/{session_id}/stop` and terminates the meeting bot. |
| **Bot Disconnection Authorization** | Bot disconnection must strictly require explicit authorization by the session owner or conducting interviewer. | `POST /api/copilot/{session_id}/stop`, `/service-off`, and `/finalize` have no ownership checks; any administrator or user can trigger them. |
| **Multi-Administrator Concurrency** | Administrators inspecting active meetings must be read-only subscribers and never interfere with the session. | Opening the console binds dashboard WebSockets, overwrites `engine.active_websocket`, and exposes destructive controls. |

---

## 3. Frontend Investigation Findings

### 3.1 Status Determination and Rendering in `InterviewsList.tsx`

In [frontend-new/src/pages/InterviewsList.tsx](file:///C:/Users/Dell/Desktop/voicebot/frontend-new/src/pages/InterviewsList.tsx#L606-L642):

```tsx
<td className="px-2.5 py-3 whitespace-nowrap">
  {session.is_ongoing ? (
    <Badge variant="ongoing">ONGOING</Badge>
  ) : session.transcript.length > 0 ? (
    <Badge variant="success">Completed</Badge>
  ) : (
    <Badge variant="warning">No Transcript</Badge>
  )}
</td>
<td className="px-3 py-3 text-right whitespace-nowrap">
  {session.is_ongoing ? (
    <span className="inline-flex items-center text-xs font-medium text-amber-700 bg-amber-50 border border-amber-200/80 px-2.5 py-1 rounded-md select-none">
      Live interview in progress
    </span>
  ) : (
    <div className="flex items-center justify-end gap-1.5">
      <Button
        variant="outline"
        size="sm"
        className="px-2.5 py-1 text-xs shrink-0"
        onClick={() => setSelectedSession(session)}
      >
        <Eye className="h-3.5 w-3.5 mr-1" />
        View
      </Button>
      <Button
        variant="primary"
        size="sm"
        className="px-2.5 py-1 text-xs shrink-0"
        onClick={() => navigate(`/copilots/${session.session_id}`)}
      >
        <FileText className="h-3.5 w-3.5 mr-1" />
        Results
      </Button>
    </div>
  )}
</td>
```

#### Observations:
1. The frontend relies exclusively on `session.is_ongoing` from the backend `GET /api/interviews` response.
2. The frontend does not calculate `is_ongoing` locally. If `session.is_ongoing` is missing or `undefined`, JavaScript evaluates it as falsy.
3. When falsy, the frontend checks `session.transcript.length > 0`. Because active interviews generate real-time transcript entries via live captions, `session.transcript.length` is greater than 0, causing the dashboard to render **"Completed"** with a green badge.
4. Consequently, the action buttons `<Button>View</Button>` and `<Button>Results</Button>` are rendered.

### 3.2 What Happens When an Administrator Clicks "Results"

1. Clicking "Results" triggers:
   ```tsx
   onClick={() => navigate(`/copilots/${session.session_id}`)}
   ```
2. The user is redirected to the route `/copilots/:id`, which renders `<CopilotSession />` in [frontend-new/src/copilot/pages/CopilotSession.tsx](file:///C:/Users/Dell/Desktop/voicebot/frontend-new/src/copilot/pages/CopilotSession.tsx).
3. The component mounts and triggers:
   - `getCopilotStatus(id)` -> `GET /api/copilot/{session_id}/status`.
   - `startConnection()` -> opens WebSocket `ws://host/api/ws/copilot/{session_id}`.
4. The administrator is presented with the **Appz Moderator Console** (`uiMode === 'live'`), including real-time speech feeds and session control actions.
5. In the top-left corner, an arrow icon button is rendered:
   ```tsx
   <button
     onClick={handleEndSession}
     className="flex items-center justify-center p-2 rounded-lg hover:bg-border-gray/30 text-muted-gray hover:text-primary transition-all"
     title="Exit Room"
   >
     <ArrowLeft className="h-5 w-5" />
   </button>
   ```
6. The `handleEndSession` callback is defined in [frontend-new/src/copilot/pages/CopilotSession.tsx](file:///C:/Users/Dell/Desktop/voicebot/frontend-new/src/copilot/pages/CopilotSession.tsx#L433-L446):
   ```tsx
   const handleEndSession = async () => {
     stopConnection();
     try {
       localStorage.removeItem(storageKey);
     } catch {}
     if (id) {
       try {
         await stopCopilot(id);
       } catch (e) {
         console.error('Failed to stop copilot session on backend:', e);
       }
     }
     navigate('/');
   };
   ```
7. When the administrator clicks `<ArrowLeft>` to return to the dashboard, `stopCopilot(id)` is sent to the backend.

---

## 4. Backend and API Investigation

### 4.1 Request Flow: Administrator Clicks "Results" and Navigates Back

```mermaid
sequenceDiagram
    autonumber
    actor Admin as Administrator Browser
    participant List as InterviewsList (Dashboard)
    participant Console as CopilotSession (Console UI)
    participant Backend as Voicebot Backend API (/api/copilot)
    participant BrowserSvc as Browser Microservice (:8002)
    participant TeamsBot as Playwright Teams Bot Process
    participant Teams as Microsoft Teams Meeting

    Note over Admin, List: 1. Live Interview erroneously displays "Results" & "View"
    Admin->>List: Clicks "Results" Button
    List->>Console: navigate('/copilots/{session_id}')
    Console->>Backend: GET /api/copilot/{session_id}/status
    Backend-->>Console: 200 OK (is_active: true, report_ready: false)
    Console->>Backend: WS Connect /api/ws/copilot/{session_id}
    Backend-->>Console: WS Accepted (Registered as dashboard subscriber)
    Note over Admin, Console: Admin lands in live interview room instead of results dossier
    Admin->>Console: Clicks Back Arrow (<ArrowLeft> "Exit Room")
    Note over Console: handleEndSession() is triggered!
    Console->>Backend: POST /api/copilot/{session_id}/stop
    Note over Backend: stop_copilot executed (NO OWNER CHECK / BOLA)
    Backend->>BrowserSvc: POST /stop-meeting {session_id}
    BrowserSvc->>TeamsBot: Terminate Process Tree (taskkill / PID)
    TeamsBot->>Teams: Bot abruptly drops out of meeting
    Backend->>TeamsBot: bot_process.terminate() (fallback local kill)
    Backend->>Backend: active_sessions[session_id]["is_active"] = False
    Backend-->>Console: 200 OK {"status": "stopped"}
    Console->>List: navigate('/')
    Note over Teams: Interviewer and Candidate left stranded; Bot has left call
```

### 4.2 Endpoint Analysis: `POST /api/copilot/{session_id}/stop`

In [services/copilot/src/router.py](file:///C:/Users/Dell/Desktop/voicebot/services/copilot/src/router.py#L187-L235):

```python
@router.post("/{session_id}/stop")
async def stop_copilot(
    session_id: str,
    active_sessions: Dict[str, Any] = Depends(get_copilot_sessions),
    repo: CopilotRepository = Depends(get_copilot_repo),
    current_user=Depends(get_current_user),
):
    if session_id in active_sessions:
        # Mark inactive
        active_sessions[session_id]["is_active"] = False
        active_sessions[session_id]["status"] = "Session stopped."
        
        # Terminate Playwright bot subprocess if active locally or via browser-service
        browser_url = os.getenv("BROWSER_SERVICE_URL", os.getenv("BROWSER_URL", "http://browser-service:8002"))
        try:
            import httpx
            async with httpx.AsyncClient(timeout=3.0) as client:
                await client.post(f"{browser_url}/stop-meeting", json={"session_id": session_id})
        except Exception:
            pass

        bot_process = active_sessions[session_id].get("bot_process")
        if bot_process and bot_process.poll() is None:
            logger.info(f"[TeamsBot] Terminating local bot subprocess for session {session_id} (PID: {bot_process.pid})")
            try:
                bot_process.terminate()
                try:
                    bot_process.wait(timeout=3.0)
                except Exception:
                    logger.warning(f"[TeamsBot] Process {bot_process.pid} did not exit gracefully, killing...")
                    bot_process.kill()
            except Exception as pe:
                logger.warning(f"[TeamsBot] Error terminating bot subprocess: {pe}")
        active_sessions[session_id]["bot_process"] = None

        ws = active_sessions[session_id].get("websocket")
        if ws:
            try:
                await ws.close()
            except Exception:
                pass
        await _safe_finalize_duration(repo, session_id)
        logger.info(f"Stopped AI Copilot Session: {session_id}")
        return {"status": "stopped"}
```

#### Deficiencies Identified:
1. **Broken Object-Level Authorization (BOLA)**: The endpoint takes `current_user=Depends(get_current_user)` but performs **zero checks** to verify whether `current_user` is the creator, organizer, or assigned interviewer for `session_id`.
2. **Side Effect on Exit**: The frontend calls this endpoint as a generic "exit room" action, conflating "leaving the browser view" with "terminating the active interview session".
3. **Hard Process Kill**: The endpoint immediately invokes `taskkill` or `bot_process.terminate()` without checking whether other active participants or interviewers are connected.

---

## 5. Bot Lifecycle and Disconnection Analysis

### 5.1 Bot Architecture and Connection Mechanism

The meeting bot operates as an independent Playwright process orchestrated via `services/browser/src/pipeline/teams_bot.py`:

```
+------------------------------------------------------------------+
|                     Microsoft Teams Meeting                      |
+------------------------------------------------------------------+
                                ▲
                                │ WebRTC Audio / Video & Native Captions
                                ▼
+------------------------------------------------------------------+
|      services/browser (Playwright Headless Chromium Instance)     |
|   - TeamsMeeting.run_lifecycle_loop()                             |
|   - AudioBridge (interceptor script)                              |
|   - native_captions.js (DOM MutationObserver)                     |
+------------------------------------------------------------------+
           │                                      ▲
           │ mode=native_captions                 │ POST /stop-meeting
           ▼                                      │ POST /service-off
+------------------------------------------------------------------+
|            services/copilot (FastAPI Backend :8000)              |
|   - copilot_sessions: Dict[session_id, session_state]            |
|   - CopilotSessionEngine (LLM prompt & analysis)                 |
|   - NativeTurnAggregator / NativeLogicalTurnAggregator           |
|   - dashboard_websockets: Set[WebSocket]                         |
+------------------------------------------------------------------+
           ▲                                      ▲
           │ WebSocket (Interviewer)              │ WebSocket (Administrator)
           ▼                                      ▼
+-----------------------+              +---------------------------+
|  Active Interviewer   |              |  Observer Administrator   |
|   (/copilots/:id)     |              |   (/copilots/:id via      |
|                       |              |     dashboard Results)    |
+-----------------------+              +---------------------------+
```

### 5.2 Disconnection Pathways

The bot leaves a meeting under three distinct pathways:

1. **Pathway A: Graceful Auto-Disconnect (Alone in Meeting)**:
   - In `services/browser/src/teams/meeting.py` (lines 1544–1550), if all human participants leave and the bot remains alone for `AUTO_DISCONNECT_ALONE_GRACE_SECONDS` (30 seconds), `trigger_auto_disconnect()` is invoked.
   - Clicks the Teams **Leave** button, creates `service_off.flag`, notifies `/service-off-internal`, and closes the page.
   - *Confirmed: This pathway was not triggered by the administrator action directly, but is the expected automated teardown mechanism.*

2. **Pathway B: Destructive Teardown (`POST /api/copilot/{session_id}/stop`)**:
   - Invoked when `handleEndSession()` is triggered by the `<ArrowLeft>` button in `CopilotSession.tsx`.
   - Calls `POST http://browser-service:8002/stop-meeting`.
   - Executes `taskkill /PID {pid} /T /F` on Windows or `proc.terminate()` on Linux.
   - Immediately terminates the Chromium browser and kills the bot without graceful Teams notification.

3. **Pathway C: Finalize Teardown (`POST /api/copilot/{session_id}/finalize`)**:
   - In `services/copilot/src/router.py` (lines 2276–2284):
     ```python
     bot_process = sess.get("bot_process")
     if bot_process and bot_process.poll() is None:
         bot_process.terminate()
     sess["bot_process"] = None
     ```
   - If an administrator clicks "View Final Results" or "Retry", the finalize endpoint explicitly kills the bot process before compiling the report.

4. **Pathway D: Draft Report Teardown in `websocket/handler.py`**:
   - In `services/copilot/src/websocket/handler.py` (lines 186–218):
     ```python
     has_final_report = bool(sess.get("final_report"))
     if has_final_report or is_service_off or sess.get("is_active") is False:
         sess["is_active"] = False
         sess["status"] = "Session completed."
     ```
   - If `final_report` is populated with any truthy object (e.g., intermediate evaluation data), connecting to the websocket marks `sess["is_active"] = False`.
   - When the websocket closes or disconnects, line 764 evaluates `is_session_ended = True`, cancels the native monitor, and dispatches `_execute_service_off_finalization`, terminating the bot.

---

## 6. Interview Status Determination Logic

### 6.1 The Authoritative Backend Specification

The authoritative helper `is_session_ongoing` in [services/interview/src/api/interviews.py](file:///C:/Users/Dell/Desktop/voicebot/services/interview/src/api/interviews.py#L558-L610) defines a strict hierarchy of precedence:

1. **Terminal State 1 (Finalized Report)**: If `rec.get("final_report")` exists and `final_report.get("is_finalized") is True`, return `False`. (A partial or draft report must NOT evaluate to `False`).
2. **Terminal State 2 (`service_off.flag`)**: If `service_off.flag` exists in session storage or on disk, return `False`.
3. **Terminal State 3 (`is_active == False`)**: If runtime state explicitly marks `is_active == False`, return `False`.
4. **Process Health Check**: If `bot_process` exists and `bot_process.poll() is not None` (process exited or crashed), return `False`.
5. **Active Runtime State**:
   - If present in `copilot_active` with `is_active is True`, not `service_off`, no finalized report, and live bot: return `True`.
   - If present in `active_sessions` with `is_active is True`, not `service_off`, and live bot: return `True`.
6. **Default Persisted State**: If none of the active runtime conditions are satisfied, return `False`.

### 6.2 The Regression in `list_interviews`

In [services/interview/src/api/interviews.py](file:///C:/Users/Dell/Desktop/voicebot/services/interview/src/api/interviews.py#L868-L874):

```python
# Primary Paginated DB Query Path (Lines 868-874):
if rec is not None:
    rec["interviewer"] = resolve_actual_interviewer(rec)
    if not rec.get("organizer_email") and not rec.get("organizer"):
        rec["organizer_email"] = "admin@voicebot.com" if is_admin else user_email
        rec["organizer"] = rec["organizer_email"]
    # BUG: rec["is_ongoing"] is NEVER computed or assigned here!
    page_records.append(rec)

if is_paginated:
    return {
        "items": page_records,
        "page": target_page,
        "limit": page_size,
        "total": total,
        "total_pages": total_pages,
    }
```

And in the fallback slicing branch (lines 988–994):

```python
# Fallback Slicing Path (Lines 988-994):
# Resolve actual interviewer name, organizer fields, authoritative is_ongoing status, and normalized timestamp for every record
for rec in records_by_id.values():
    rec["interviewer"] = resolve_actual_interviewer(rec)
    if not rec.get("organizer_email") and not rec.get("organizer"):
        rec["organizer_email"] = "admin@voicebot.com" if is_admin else user_email
        rec["organizer"] = rec["organizer_email"]
    # BUG: The comment states "authoritative is_ongoing status", but the code line was deleted!
```

Because `is_session_ongoing` is never called on either path, every item in `GET /api/interviews` has `is_ongoing = None / omitted`.

---

## 7. Root Causes with Supporting Code References

### Summary of Root Causes

```
+-----------------------------------------------------------------------------------------------------------------+
|                                                   ROOT CAUSE 1                                                  |
| Commit 3a1ad15 ("pagination") dropped `rec["is_ongoing"] = is_session_ongoing(...)` in `list_interviews`.      |
| Location: `services/interview/src/api/interviews.py` (Lines 868-874 and Lines 988-994).                        |
| Consequence: Dashboard receives `is_ongoing: undefined` and renders "Results" and "View" for live meetings.    |
+-----------------------------------------------------------------------------------------------------------------+
                                                       │
                                                       ▼
+-----------------------------------------------------------------------------------------------------------------+
|                                                   ROOT CAUSE 2                                                  |
| "Results" button navigates to live console (`/copilots/:id`) instead of a read-only results dossier.           |
| Location: `frontend-new/src/pages/InterviewsList.tsx` (Line 635).                                               |
| Consequence: Administrator is placed into the live active interview room.                                       |
+-----------------------------------------------------------------------------------------------------------------+
                                                       │
                                                       ▼
+-----------------------------------------------------------------------------------------------------------------+
|                                                   ROOT CAUSE 3                                                  |
| Header back navigation button (`<ArrowLeft>`) is wired to `handleEndSession()` which calls `stopCopilot(id)`.   |
| Location: `frontend-new/src/copilot/pages/CopilotSession.tsx` (Lines 433-446, 474-480).                        |
| Consequence: Admin clicking "back" or "exit" sends `POST /api/copilot/{session_id}/stop`.                       |
+-----------------------------------------------------------------------------------------------------------------+
                                                       │
                                                       ▼
+-----------------------------------------------------------------------------------------------------------------+
|                                                   ROOT CAUSE 4                                                  |
| Broken Object-Level Authorization (BOLA) in `stop_copilot` kills Teams bot subprocess without ownership check.  |
| Location: `services/copilot/src/router.py` (Lines 187-235).                                                     |
| Consequence: Meeting bot is terminated via taskkill / terminate(), immediately leaving the Teams meeting.     |
+-----------------------------------------------------------------------------------------------------------------+
```

---

## 8. Relevant Files, Functions, and API Endpoints

### 8.1 Backend Services

| Component | File Path | Function / Class | Line Reference | Issue Description |
| :--- | :--- | :--- | :--- | :--- |
| **Interview API** | `services/interview/src/api/interviews.py` | `list_interviews` | Lines 868–874, 988–994 | Omission of `rec["is_ongoing"] = is_session_ongoing(...)` and timestamp normalization. |
| **Interview API** | `services/interview/src/api/interviews.py` | `is_session_ongoing` | Lines 558–610 | Authoritative helper (working correctly, but bypassed by `list_interviews`). |
| **Copilot Router** | `services/copilot/src/router.py` | `stop_copilot` | Lines 187–235 | Missing ownership authorization; kills bot subprocess upon request. |
| **Copilot Router** | `services/copilot/src/router.py` | `finalize_copilot_report` | Lines 2200–2300 | Explicitly terminates bot process on report finalization. |
| **Copilot Router** | `services/copilot/src/router.py` | `execute_service_off_teardown` | Lines 400–520 | Writes `service_off.flag` and instructs browser service to disconnect. |
| **Copilot WS** | `services/copilot/src/websocket/handler.py` | `websocket_endpoint` | Lines 186–218, 764–804 | Uses unverified `bool(sess.get("final_report"))` to force session inactive. |
| **Copilot Engine** | `services/copilot/src/engine/session.py` | `CopilotSessionEngine` | Line 173, Line 488 | Single `self.active_websocket` reference overwritten by secondary viewers. |
| **Browser Service**| `services/browser/src/main.py` | `stop_meeting` | Lines 115–125 | Executes `_terminate_process_tree(proc)` with `taskkill /PID {pid} /T /F`. |
| **Teams Bot** | `services/browser/src/teams/meeting.py` | `TeamsMeeting.run_lifecycle_loop` | Lines 1358–1378 | Leaves meeting when `service_off.flag` is detected on disk. |

### 8.2 Frontend Components

| Component | File Path | Function / Element | Line Reference | Issue Description |
| :--- | :--- | :--- | :--- | :--- |
| **Interviews Directory** | `frontend-new/src/pages/InterviewsList.tsx` | Status Badge & Actions Cell | Lines 606–642 | Relies on missing `is_ongoing` prop; renders "Results" and "View" for live meetings. |
| **Interviews Directory** | `frontend-new/src/pages/InterviewsList.tsx` | Results Button | Line 635 | Hardcoded navigation to `/copilots/${session.session_id}` instead of a read-only dossier. |
| **Copilot Console** | `frontend-new/src/copilot/pages/CopilotSession.tsx` | `<ArrowLeft>` Exit Button | Lines 474–480 | Top-left back button is bound to `handleEndSession()`. |
| **Copilot Console** | `frontend-new/src/copilot/pages/CopilotSession.tsx` | `handleEndSession` | Lines 433–446 | Invocates `await stopCopilot(id)` instead of harmless route navigation. |
| **Copilot Audio Hook**| `frontend-new/src/copilot/hooks/useCopilotAudio.ts` | `useCopilotAudio` | Lines 821–835 | `stopConnection()` correctly closes socket, but `CopilotSession` couples it with `stopCopilot()`. |

---

## 9. Regression Analysis

### 9.1 Commit Timeline

1. **Commit `79192b2190c1d9f925404308e7dcecdbfb323f04`**  
   *Author: ankitkumarr07* | *Date: Thu Oct 22 00:23:54 2026*  
   *Message: "fixed bug in the UI that was letting others see ongoing interview and time is now in ISTin dashboard"*  
   - Implemented `is_session_ongoing` in `services/interview/src/api/interviews.py`.
   - Correctly applied `rec["is_ongoing"] = is_session_ongoing(...)` and `rec["timestamp"] = normalize_iso_timestamp(...)` to all session records in `list_interviews`.
   - Created comprehensive unit tests in `tests/unit/test_interview_ongoing_status.py` verifying that ongoing sessions receive `is_ongoing: true`.

2. **Commit `3a1ad15fbe5e9b1adc05c81651d546ae366d02a0` (Regression Introduced)**  
   *Author: deepak* | *Date: Fri Oct 30 15:17:09 2026*  
   *Message: "pagination"*  
   - Replaced flat array generation with `repo.query_unified_page` and sliced records.
   - **Bug**: In the new `query_unified_page` block (lines 868–874), `rec["is_ongoing"]` was never added.
   - **Bug**: In the fallback slicing block (lines 988–994), the assignment line was accidentally deleted while leaving the comment intact.

---

## 10. Recommended Fixes

> [!IMPORTANT]
> In accordance with Phase 1 constraints, no code changes have been implemented. The following recommendations provide the safest architectural approach for Phase 2 implementation upon authorization.

### Fix 1: Restore Authoritative `is_ongoing` in `list_interviews`
In `services/interview/src/api/interviews.py`:
- In the `query_unified_page` loop (around line 869):
  ```python
  rec["interviewer"] = resolve_actual_interviewer(rec)
  rec["is_ongoing"] = is_session_ongoing(rec["session_id"], rec, active_sessions, copilot_active)
  rec["timestamp"] = normalize_iso_timestamp(rec.get("timestamp"))
  ```
- In the fallback in-memory slice loop (around line 990):
  ```python
  rec["interviewer"] = resolve_actual_interviewer(rec)
  rec["is_ongoing"] = is_session_ongoing(rec["session_id"], rec, active_sessions, copilot_active)
  rec["timestamp"] = normalize_iso_timestamp(rec.get("timestamp"))
  ```

### Fix 2: Decouple Back Navigation from Session Termination in `CopilotSession.tsx`
In `frontend-new/src/copilot/pages/CopilotSession.tsx`:
- The top-left `<ArrowLeft>` button should simply navigate back to `/`:
  ```tsx
  <button
    onClick={() => navigate('/')}
    className="flex items-center justify-center p-2 rounded-lg hover:bg-border-gray/30 text-muted-gray hover:text-primary transition-all"
    title="Back to Directory"
  >
    <ArrowLeft className="h-5 w-5" />
  </button>
  ```
- The destructive action `handleEndSession()` (which calls `stopCopilot(id)`) must only be triggered by an explicit, confirmed **"End Interview Session"** modal or button accessible exclusively by the interview host.

### Fix 3: Enforce Strict Object-Level Authorization (BOLA Protection)
In `services/copilot/src/router.py`:
- In `stop_copilot`, `service_off_copilot`, and `finalize_copilot_report`, verify caller identity:
  ```python
  is_admin = getattr(current_user, "role", "") == "ADMIN"
  sess = active_sessions.get(session_id)
  if sess:
      owner_id = str(sess.get("user_id") or "")
      owner_email = sess.get("organizer_email")
      if not is_admin and owner_id != str(current_user.id) and owner_email != current_user.email:
          raise HTTPException(status_code=403, detail="Only the interview organizer can modify session state.")
  ```
- Furthermore, even for administrators, an administrative view of an active session must be restricted to **read-only observer mode**; administrative users must not be permitted to terminate an interview in progress unless explicitly using a dedicated administrative override.

### Fix 4: Validate Final Report Finalization State in WebSocket Handler
In `services/copilot/src/websocket/handler.py`:
- Replace `has_final_report = bool(sess.get("final_report"))` with:
  ```python
  rep = sess.get("final_report")
  has_final_report = bool(rep and isinstance(rep, dict) and rep.get("is_finalized") is True)
  ```
- This ensures draft or intermediate evaluation reports generated in background tasks do not prematurely close active WebSocket streams or trigger bot shutdown.

### Fix 5: Multi-Subscriber WebSocket Support in Session Engine
In `services/copilot/src/engine/session.py`:
- Replace `self.active_websocket = websocket` with a subscriber collection or rely exclusively on `dashboard_websockets` managed at the session level to avoid reference overwriting.

---

## 11. Potential Side Effects and Risk Assessment

| Potential Risk | Severity | Mitigation Strategy |
| :--- | :--- | :--- |
| **Performance overhead in `list_interviews`** | Low | `is_session_ongoing` runs in $O(1)$ memory lookup against `active_sessions` and `copilot_active`. Only checks disk flag for the sliced page records. |
| **Admins unable to stop runaway bots** | Medium | Provide an explicit, permission-gated "Emergency Terminate" modal in an Admin Control Panel with a confirmation prompt, rather than binding termination to back navigation. |
| **Interviewer accidentally closing tab** | Low | Closing a browser tab only disconnects the dashboard subscriber WebSocket (`dashboard_websockets.discard(ws)`). The Teams bot and audio pipeline remain active in the meeting until the interview naturally ends or auto-disconnects after 30s alone. |

---

## 12. Proposed Regression Test Cases

### Test Case 1: Backend Pagination Preserves `is_ongoing` Status
- **Test File:** `tests/unit/test_interview_ongoing_status.py`
- **Steps:**
  1. Initialize mock active session in `app.state.copilot_sessions` with `is_active=True`.
  2. Request `GET /api/interviews?page=1&limit=20`.
  3. Validate response envelope has `items` array.
  4. Assert `items[0]["is_ongoing"] is True`.
  5. Assert `items[0]["timestamp"]` matches ISO 8601 UTC format.

### Test Case 2: Dashboard UI Suppresses Action Buttons for Ongoing Interviews
- **Test File:** `frontend-new/src/pages/__tests__/InterviewsList.test.tsx`
- **Steps:**
  1. Render `InterviewsList` with an active session (`is_ongoing: true`).
  2. Verify badge displays `ONGOING` with amber variant.
  3. Verify text `Live interview in progress` is rendered.
  4. Verify `screen.queryByRole('button', { name: /results/i })` is `null`.
  5. Verify `screen.queryByRole('button', { name: /view/i })` is `null`.

### Test Case 3: Back Button Navigation Does Not Disconnect Meeting Bot
- **Test File:** `frontend-new/src/copilot/pages/__tests__/CopilotSessionNavigation.test.tsx`
- **Steps:**
  1. Mount `CopilotSession` with an active session ID.
  2. Click the `<ArrowLeft>` back button.
  3. Verify `navigate('/')` is called.
  4. Verify `stopCopilot` API is **NOT** called.

### Test Case 4: Authorization Check Prevents Unauthorized Session Disconnect
- **Test File:** `tests/unit/test_copilot_authorization.py`
- **Steps:**
  1. User A starts an active interview session.
  2. User B (different user, non-owner) issues `POST /api/copilot/{User_A_Session_ID}/stop`.
  3. Assert response status is `403 Forbidden`.
  4. Assert User A's session remains `is_active=True` and `bot_process` is not terminated.
