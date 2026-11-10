# Authentication & Authorization Remediation Plan

This document outlines the step-by-step, prioritized engineering roadmap to remediate the vulnerabilities identified during the October 2026 Authentication & Authorization Security Assessment.

---

## 1. Prioritization & Remediation Matrix

Remediation efforts are staged across three sequential phases based on risk exposure and system dependencies.

```mermaid
flowchart TD
    subgraph Phase 1: Critical Fixes (Day 1 - 2)
        P1_1["Remove Origin Rewriting Middleware (VULN-01)"]
        P1_2["Secure WebSocket Authentication (VULN-02)"]
        P1_3["Require Auth on Media Endpoints (VULN-03)"]
    end

    subgraph Phase 2: High & Medium Fixes (Day 3 - 5)
        P2_1["Enforce BOLA Ownership on Copilot (VULN-04)"]
        P2_2["Secure Internal Service Endpoints (VULN-05)"]
        P2_3["Sanitize session_id / Prevent Traversal (VULN-06)"]
        P2_4["Require Admin on Usage Analytics (VULN-07)"]
        P2_5["Enforce session_id in JWT Dep (VULN-08)"]
    end

    subgraph Phase 3: Architectural Hardening (Sprint 2)
        P3_1["Migrate JWT to HttpOnly Cookies (VULN-09)"]
        P3_2["Add Standard JWT Claims (iss, aud, jti)"]
        P3_3["Implement User Microsoft Link Endpoint"]
    end

    P1_1 --> P1_2
    P1_2 --> P2_1
    P1_3 --> P2_1
    P2_1 --> P3_1
    P2_2 --> P3_1
```

---

## 2. Phase 1: Critical Perimeter & Confidentiality Fixes (Immediate)

### 1.1 Remove Origin Rewriting Middleware & Enforce WebSocket Origins
- **Targets**: [`services/main.py`](file:///C:/Users/Dell/Desktop/voicebot/services/main.py#L37-L53)
- **Problem**: `AllowAllWebSocketOriginsMiddleware` rewrites `Origin` headers to match `Host`, bypassing Cross-Site WebSocket Hijacking (CSWSH) defenses.
- **Action**:
  1. Delete `AllowAllWebSocketOriginsMiddleware`.
  2. Implement an allowed-origin verification block in WebSocket connection handlers or configure Starlette's `CORSMiddleware` with explicit allowed WebSocket origins.
- **Verification Criteria**:
  An external origin (`http://evil.com`) attempting a WebSocket handshake is rejected with `403 Forbidden` or immediate connection close.

### 1.2 Implement Token Authentication on WebSocket Endpoints
- **Targets**: [`services/copilot/src/websocket/handler.py`](file:///C:/Users/Dell/Desktop/voicebot/services/copilot/src/websocket/handler.py#L63-L75), [`services/interview/src/api/interviews.py`](file:///C:/Users/Dell/Desktop/voicebot/services/interview/src/api/interviews.py#L214-L224)
- **Problem**: Any client can connect to live audio and transcript WebSocket channels without credentials or authorization.
- **Action**:
  1. Extract ticket or JWT from query parameters: `token: Optional[str] = Query(None)`.
  2. Decode and validate the token via `decode_access_token(token)`.
  3. Validate session active status in `UserSessionModel`.
  4. Enforce session ownership: verify that `token_user_id == session.user_id` or `token_role == "ADMIN"`. If unauthorized or token missing, reject connection with WebSocket code `1008 (Policy Violation)`.
- **Verification Criteria**:
  Connecting to `/api/ws/copilot/{session_id}` without a valid token immediately fails. Connecting with User A's token to User B's session fails with 1008.

### 1.3 Require Authentication & Ownership on Media Endpoints
- **Targets**: [`services/interview/src/api/interviews.py`](file:///C:/Users/Dell/Desktop/voicebot/services/interview/src/api/interviews.py#L890-L930), [`services/main.py`](file:///C:/Users/Dell/Desktop/voicebot/services/main.py#L171-L178)
- **Problem**: `/interviews/{session_id}/recording` and `/interviews/{session_id}/resume` allow unauthenticated downloading of candidate resumes and interview recordings.
- **Action**:
  1. Add `current_user: UserModel = Depends(get_current_user)` to `get_recording` and `get_resume`.
  2. Load session metadata from repository and verify `current_user.id == session.user_id` or `current_user.email == session.organizer_email` or `current_user.role == "ADMIN"`.
  3. Return `403 Forbidden` if the caller does not own the interview.
  4. Ensure root aliases in `main.py` inherit the dependency or remove them in favor of `/api/interviews/*`.
- **Verification Criteria**:
  Unauthenticated `curl https://api/interviews/{id}/resume` returns `401 Unauthorized`. Authenticated non-owner returns `403 Forbidden`.

---

## 3. Phase 2: High & Medium Authorization & Hygiene Fixes

### 2.1 Enforce Object-Level Ownership on Copilot Endpoints
- **Targets**: [`services/copilot/src/router.py`](file:///C:/Users/Dell/Desktop/voicebot/services/copilot/src/router.py) (`/stop`, `/prompt`, `/transcript`, `/status`, `/join-meeting`, `/finalize`)
- **Problem**: Endpoints authenticate the user but fail to verify ownership of the target `session_id`.
- **Action**:
  Create and inject an authoritative ownership verification dependency:
  ```python
  async def verify_session_access(
      session_id: str,
      current_user: UserModel = Depends(get_current_user),
      repo: CopilotRepository = Depends(get_copilot_repo),
      active_sessions: Dict[str, Any] = Depends(get_copilot_sessions)
  ) -> dict:
      if current_user.role == "ADMIN":
          return active_sessions.get(session_id) or await repo.load_session(session_id)
      
      sess = active_sessions.get(session_id)
      if not sess:
          sess = await repo.load_session(session_id)
      
      user_id_str = str(current_user.id)
      user_email = (current_user.email or "").strip().lower()
      owner_id = str(sess.get("user_id") or "")
      owner_email = (sess.get("organizer_email") or "").strip().lower()

      if (owner_id and owner_id != user_id_str) and (owner_email and owner_email != user_email):
          raise HTTPException(status_code=403, detail="You do not have permission to access or modify this session.")
      return sess
  ```
- **Verification Criteria**:
  User A sending `POST /api/copilot/{User_B_Session}/stop` receives `403 Forbidden`.

### 2.2 Protect Internal Service Endpoints
- **Targets**: [`services/copilot/src/router.py`](file:///C:/Users/Dell/Desktop/voicebot/services/copilot/src/router.py#L532-L550) (`/{session_id}/service-off-internal`), `/{session_id}/native-captions`
- **Action**:
  Add an internal service header validator:
  ```python
  async def verify_internal_service_key(
      x_internal_key: Optional[str] = Header(None, alias="X-Internal-Service-Key")
  ):
      expected = os.getenv("INTERNAL_SERVICE_SECRET")
      if not expected or not x_internal_key or not hmac.compare_digest(x_internal_key, expected):
          raise HTTPException(status_code=403, detail="Unauthorized internal service call.")
  ```
  Inject this dependency into `/service-off-internal` and `/native-captions`, and configure the Playwright bot / browser service to send this header.

### 2.3 Sanitize `session_id` to Prevent Path Traversal
- **Targets**: `interviews.py` and `router.py` file-path operations
- **Action**:
  Validate `session_id` with `uuid.UUID(session_id)` across all endpoints interacting with the filesystem.

### 2.4 Restrict Usage & Cost Endpoints to Administrators
- **Targets**: [`services/copilot/src/router.py:576-674`](file:///C:/Users/Dell/Desktop/voicebot/services/copilot/src/router.py#L576-L674)
- **Action**:
  Add `current_admin: UserModel = Depends(require_admin)` to `/usage/balance`, `/usage/summary`, `/usage/sessions`, and `/usage/sessions/{session_id}`.

### 2.5 Require `session_id` in Authentication Dependency
- **Targets**: [`services/auth/src/deps.py:72-81`](file:///C:/Users/Dell/Desktop/voicebot/services/auth/src/deps.py#L72-L81)
- **Action**:
  Change `if session_id:` to unconditionally require `session_id`:
  ```python
  session_id: Optional[str] = payload.get("session_id")
  if not session_id:
      raise HTTPException(status_code=401, detail="Malformed token: missing session_id.")
  session = await UserSessionModel.get_or_none(session_id=session_id)
  if not session or not session.is_active:
      raise HTTPException(status_code=401, detail="Session has expired or was revoked.")
  ```

---

## 4. Phase 3: Architectural & Client Hardening (Future Sprint)

1. **Migrate Token Storage from `localStorage` to `HttpOnly` Cookies**:
   - Update `POST /api/auth/login` and `POST /api/auth/microsoft` to issue `Set-Cookie: access_token=...; HttpOnly; Secure; SameSite=Strict; Path=/`.
   - Protects against credential theft in the event of any future Cross-Site Scripting (XSS) vulnerability.
2. **Add Standard RFC 7519 JWT Claims**:
   - Include `iss: "voicebot-auth"`, `aud: "voicebot-api"`, `iat: now`, and `jti: uuid4()` in every minted platform token.
3. **Implement Explicit Account Linking**:
   - Provide an authenticated endpoint `POST /api/auth/link-microsoft` for users who created accounts with passwords to deliberately link their Microsoft work identity.
