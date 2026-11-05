# Authentication & Authorization Endpoint Matrix

This matrix documents the entire API surface of the Voicebot / Copilot application, detailing the authentication requirements, authorization dependencies, ownership enforcement, role restrictions, and security assessment test outcomes.

---

## 1. Authentication & User Management Endpoints (`/api/auth/*` & `/api/users/*`)

| Method | Path | Auth Required | Dependency / Role | Tenant / Ownership Check | Test Outcome & Security Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `POST` | `/api/auth/login` | No (Public) | None | N/A (Email + Argon2id check) | **PASS**: Argon2id verified, rate-limited at reverse proxy level. |
| `POST` | `/api/auth/microsoft` | No (Public) | None | Tenant ID (`tid`), App ID (`azp`/`appid`), `scp` | **PASS**: Strict single-tenant RS256/JWKS validation; 409 on unlinked conflict. |
| `GET` | `/api/auth/microsoft/config` | No (Public) | None | N/A | **PASS**: Returns client_id & tenant_id for frontend MSAL setup. |
| `GET` | `/api/auth/microsoft/status` | No (Public) | None | N/A | **PASS**: Returns configuration status boolean. |
| `POST` | `/api/auth/logout` | Yes | `get_current_user` | User Session ID | **PASS**: Marks session inactive and records logout timestamp. |
| `POST` | `/api/auth/heartbeat` | Yes | `get_current_user` | User Session ID | **PASS**: Updates `last_seen_at` and `last_activity_at`. |
| `GET` | `/api/auth/me` | Yes | `get_current_user` | Current authenticated user | **PASS**: Returns user profile and role; never exposes password hashes. |
| `POST` | `/api/users` | Yes | `require_admin` | ADMIN only | **PASS**: Enforces password strength, lowercase email, creates user. |
| `GET` | `/api/users` | Yes | `require_admin` | ADMIN only | **PASS**: Excludes hashes; lists all registered users. |
| `PATCH` | `/api/users/{user_id}` | Yes | `require_admin` | ADMIN only | **PASS**: Protects against disabling or demoting the last admin. |
| `DELETE` | `/api/users/{user_id}` | Yes | `require_admin` | ADMIN only | **PASS**: Blocks self-deletion and deletion of last administrator. |
| `GET` | `/api/admin/users/activity` | Yes | `require_admin` | ADMIN only | **PASS**: Paginated admin overview with presence tracking. |
| `GET` | `/api/admin/users/{id}/sessions` | Yes | `require_admin` | ADMIN only | **PASS**: Session audit trail; no credential leakage. |

---

## 2. Interview & Media Endpoints (`/api/interviews/*` & Media Aliases)

| Method | Path | Auth Required | Dependency / Role | Tenant / Ownership Check | Test Outcome & Security Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `POST` | `/api/interviews/parse-resume` | Yes | `get_current_user` | None (Ephemeral parse) | **PASS**: Validates document format and parses text. |
| `POST` | `/api/interviews/start` | Yes | `get_current_user` | Links `user_id` & `organizer_email` | **PASS**: Starts interview and spawns bot. |
| `GET` | `/api/interviews` | Yes | `get_current_user` | Filtered by `user_id`/`email` unless ADMIN | **PASS**: Standard users only see own interviews; admins see all. |
| `GET` | `/api/interviews/{session_id}` | Yes | `get_current_user` | Checked: `owner_id == user_id` unless ADMIN | **PASS**: Returns 403 if standard user accesses another's session. |
| `GET` | `/api/interviews/{session_id}/recording` | **NO** | **None** | **None** | **FAIL (VULN-03)**: Unauthenticated download of confidential interview audio. |
| `GET` | `/interviews/{session_id}/recording` | **NO** | **None** | **None** | **FAIL (VULN-03)**: Root alias permits unauthenticated audio download. |
| `GET` | `/api/interviews/{session_id}/resume` | **NO** | **None** | **None** | **FAIL (VULN-03)**: Unauthenticated download of candidate resume (PII leak). |
| `GET` | `/interviews/{session_id}/resume` | **NO** | **None** | **None** | **FAIL (VULN-03)**: Root alias permits unauthenticated resume download. |
| `POST` | `/api/interviews/{session_id}/upload-audio` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04/06)**: BOLA allows user to overwrite another's audio; path traversal risk. |
| `WS` | `/ws/interview/{session_id}` | **NO** | **None** | **None** | **FAIL (VULN-02)**: Unauthenticated WebSocket streaming audio & transcripts. |

---

## 3. Copilot Orchestration & Usage Endpoints (`/api/copilot/*`)

| Method | Path | Auth Required | Dependency / Role | Tenant / Ownership Check | Test Outcome & Security Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `POST` | `/api/copilot/start` | Yes | `get_current_user` | Enforces 1 active session per user | **PASS**: Associates `user_id` and blocks duplicate active sessions. |
| `GET` | `/api/copilot` | Yes | `get_current_user` | Filtered by `user_id`/`email` unless ADMIN | **PASS**: Lists user's sessions; admins see all. |
| `GET` | `/api/copilot/active` | Yes | `get_current_user` | Filtered by `user_id`/`email` | **PASS**: Returns active ongoing session for caller. |
| `GET` | `/api/copilot/{session_id}` | Yes | `get_current_user` | Checked: `owner_id == user_id` unless ADMIN | **PASS**: Rejects non-owners with 403 Forbidden. |
| `POST` | `/api/copilot/{session_id}/stop` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04)**: BOLA: Any authenticated user can stop another's interview. |
| `POST` | `/api/copilot/{session_id}/service-off` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04)**: BOLA: Any authenticated user can trigger service-off on any session. |
| `POST` | `/api/copilot/{session_id}/service-off-internal` | **NO** | **None** | **None** | **FAIL (VULN-05)**: Unauthenticated internal route allows external session kill. |
| `POST` | `/api/copilot/{session_id}/transcript` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04)**: BOLA: Any user can inject speech turns into another's session. |
| `PATCH` | `/api/copilot/{session_id}/prompt` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04)**: BOLA: Any user can overwrite prompts of other sessions. |
| `GET` | `/api/copilot/{session_id}/status` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04)**: BOLA: Any user can read real-time intelligence & transcripts. |
| `POST` | `/api/copilot/{session_id}/finalize` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04)**: BOLA: Any user can finalize another user's report. |
| `POST` | `/api/copilot/{session_id}/join-meeting` | Yes | `get_current_user` | **Missing Ownership Check** | **FAIL (VULN-04)**: BOLA: Spawns Playwright bot for arbitrary session IDs. |
| `POST` | `/api/copilot/{session_id}/native-captions` | **NO** | **None** | **None** | **FAIL (VULN-05)**: Unauthenticated caption injection updates transcripts & evaluations. |
| `GET` | `/api/copilot/usage/balance` | **NO** | **None** | **None** | **FAIL (VULN-07)**: Discloses DeepSeek financial credit balance publicly. |
| `GET` | `/api/copilot/usage/summary` | **NO** | **None** | **None** | **FAIL (VULN-07)**: Discloses total token consumption and costs publicly. |
| `GET` | `/api/copilot/usage/sessions` | **NO** | **None** | **None** | **FAIL (VULN-07)**: Discloses session metadata, costs, and token rollups publicly. |
| `GET` | `/api/copilot/usage/sessions/{id}` | **NO** | **None** | **None** | **FAIL (VULN-07)**: Discloses detailed session LLM calls and costs publicly. |
| `WS` | `/api/ws/copilot/{session_id}` | **NO** | **None** | **None** | **FAIL (VULN-02)**: Unauthenticated WebSocket streaming audio & transcripts. |
