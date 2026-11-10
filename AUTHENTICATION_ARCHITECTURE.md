# Voicebot Platform: Authentication & Authorization Architecture

## 1. Architectural Overview & Trust Boundaries

The Voicebot / Copilot Interview Platform is an enterprise application providing automated and human-supervised interview intelligence. Its authentication and authorization architecture spans a React frontend (Single Page Application), a FastAPI backend API gateway, Microsoft Entra ID (Single Sign-On / OIDC), an SQLite/PostgreSQL relational database (Tortoise-ORM), and an asynchronous Playwright-based browser microservice.

```mermaid
flowchart TD
    subgraph Untrusted Browser Client
        UI["React SPA (frontend-new)"]
        LS["localStorage (voicebot_token)"]
        MSAL["MSAL.js / sessionStorage"]
    end

    subgraph Perimeter & Network Edge
        CORS["CORS Middleware\n(Localhost origins)"]
        WS_ORIGIN["AllowAllWebSocketOriginsMiddleware\n(Origin Rewriting)"]
        ACT_TRACK["ActivityTrackingMiddleware\n(Heartbeat & Presence)"]
    end

    subgraph Identity & Authentication
        ENTRA["Microsoft Entra ID (Azure AD)\nSingle-Tenant OIDC / JWKS"]
        ARGON["Argon2id Password Hasher\n(time_cost=2, mem=100MB)"]
        JWT_MGR["Local JWT Manager (PyJWT)\nHS256 (480-minute TTL)"]
    end

    subgraph Backend Core (FastAPI)
        AUTH_ROUTER["/api/auth/* & /api/users/*\n(Identity & RBAC)"]
        COPILOT_ROUTER["/api/copilot/*\n(Session Orchestration & Usage)"]
        INTERVIEW_ROUTER["/api/interviews/*\n(Session Records & Media)"]
        WS_HANDLER["/api/ws/*\n(Live Audio & Turn Streaming)"]
    end

    subgraph Persistence Layer
        DB[("Database (SQLite/PostgreSQL)\nusers, sessions, external_identities")]
        FS["Local File System (interviews/)\nrecordings, resumes, captions"]
    end

    subgraph Supporting Microservices
        BROWSER["Browser Microservice / Playwright Bot\n(:8002 / teams_bot.py)"]
    end

    %% Client flows
    UI -->|Stores Platform JWT| LS
    UI -->|MSAL Token Request| ENTRA
    UI -->|REST API Requests with Bearer JWT| CORS
    UI -->|WebSocket Connections| WS_ORIGIN

    %% Middleware flows
    CORS --> ACT_TRACK
    WS_ORIGIN --> WS_HANDLER
    ACT_TRACK --> AUTH_ROUTER
    ACT_TRACK --> COPILOT_ROUTER
    ACT_TRACK --> INTERVIEW_ROUTER

    %% Auth interactions
    AUTH_ROUTER -->|Verify Bearer / Credentials| ARGON
    AUTH_ROUTER -->|Fetch JWKS & Verify RS256| ENTRA
    AUTH_ROUTER -->|Issue & Verify Platform JWT| JWT_MGR
    AUTH_ROUTER -->|Read/Write Users & Sessions| DB

    %% Core Services interactions
    COPILOT_ROUTER --> DB
    INTERVIEW_ROUTER --> DB
    INTERVIEW_ROUTER --> FS
    COPILOT_ROUTER --> FS
    COPILOT_ROUTER -->|Spawn / Stop Bot| BROWSER
    BROWSER -->|Native Captions & Service-Off| COPILOT_ROUTER
    BROWSER -->|Audio Stream| WS_HANDLER
```

---

## 2. Authentication Lifecycles 

### 2.1 Password Authentication (Local Accounts)
1. **Request**: The client submits `POST /api/auth/login` with `email` and `password`.
2. **Normalization & Lookup**: The email is stripped, lowercased, and queried in `UserModel`.
3. **Password Verification**: Passwords are verified using **Argon2id** (`argon2.PasswordHasher(time_cost=2, memory_cost=102400, parallelism=8)`).
4. **Session Registration**:
   - An active session entry is created in `UserSessionModel` with a generated UUID4 `session_id`.
   - `last_login_at` and `last_activity_at` are stamped on `UserModel`.
5. **Token Generation**:
   - A platform JWT is generated using `HS256` signed by `JWT_SECRET_KEY`.
   - Payload: `{"sub": user.id, "email": user.email, "role": user.role, "session_id": session_id, "exp": now + 480m}`.
6. **Client Storage**: The token is returned in JSON (`access_token`) and saved by React into `localStorage.setItem('voicebot_token')`.

### 2.2 Microsoft Entra ID SSO (OIDC Federated Flow)
1. **Client Authorization**: The user clicks "Sign in with Microsoft". `msal.js` opens a popup or redirect against `https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/authorize` with scope `api://{client_id}/access_as_user` and `openid profile email`.
2. **Access Token Delivery**: The client receives an Entra ID delegated access token and submits `POST /api/auth/microsoft` with `{"access_token": token}`.
3. **Token Verification (`services/auth/src/microsoft.py`)**:
   - Retrieves Microsoft public keys from `https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys`.
   - Validates `RS256` signature and expiration.
   - Enforces single-tenant isolation: `tid` claim MUST equal configured `MICROSOFT_TENANT_ID`.
   - Verifies audience matches `MICROSOFT_CLIENT_ID` or `api://{MICROSOFT_CLIENT_ID}`.
   - Enforces delegated scope: rejects application tokens (`roles` only) and un-scoped tokens.
   - Validates client application identifier (`azp` or `appid`).
   - Validates email domain against configured `MICROSOFT_ALLOWED_DOMAINS`.
4. **Account Linking & Provisioning**:
   - Queries `UserExternalIdentityModel` by `(provider="microsoft", tenant_id, provider_user_id)`.
   - If not found, checks `UserModel` by email. If an existing local password user exists without prior linkage, authentication is **rejected with 409 Conflict** (prevents pre-account takeover).
   - If user does not exist, an account is auto-provisioned with `role="USER"` and linked atomically.
5. **Session Issuance**: Generates a platform JWT with `UserSessionModel` tracking identical to local login.

### 2.3 Session Maintenance & Termination
- **Heartbeat**: Active tabs send `POST /api/auth/heartbeat` every 60s while visible. `ActivityTrackingMiddleware` updates `last_seen_at` in `UserSessionModel` and `last_activity_at` in `UserModel`.
- **Logout**: `POST /api/auth/logout` sets `is_active=False` and `logout_at=now` on `UserSessionModel`.
- **Validation**: On every authenticated request, `get_current_user` extracts `session_id` from the JWT and confirms `UserSessionModel.is_active is True`.

---

## 3. Trust Boundaries & Security Enclaves

| Boundary Level | Component | Ingress Mechanism | Trust Classification |
| :--- | :--- | :--- | :--- |
| **Tier 0 (External)** | Internet User Agent / Browser | Browser HTTPS / WSS | Untrusted. Stores tokens in JavaScript `localStorage`. |
| **Tier 1 (Perimeter)** | FastAPI Middleware Stack | Starlette ASGI Middleware | Perimeter. Controls CORS, modifies WebSocket headers, extracts auth context. |
| **Tier 2 (Auth Core)** | `/api/auth/*`, `/api/users/*` | FastAPI Routers with Dependencies | Trusted. Enforces RBAC (`require_admin`), manages credentials and sessions. |
| **Tier 3 (Application)** | `/api/copilot/*`, `/api/interviews/*` | REST Controllers | Partially Protected. Mix of authenticated, unauthenticated, and BOLA-vulnerable routes. |
| **Tier 4 (Realtime WS)** | `/api/ws/*` | Raw ASGI WebSockets | **Compromised Boundary**. Bypasses origin validation and lacks token verification. |
| **Tier 5 (Service Core)** | Browser Bot / Playwright | Internal HTTP / Subprocess | Internal Orchestration. Assumes trusted network; lacks internal mutual auth. |
| **Tier 6 (Data Store)** | SQLite / PostgreSQL / File Storage | Tortoise-ORM & File IO | Authoritative Persistence. Stores encrypted hashes, session records, PII, audio. |

---

## 4. Authorization Model & RBAC Matrix

The system implements a two-tier Role-Based Access Control model:
- `ADMIN`: Granted system-wide visibility, user management (`/api/users/*`), global analytics (`/api/admin/users/*`, `/usage/*`), and the ability to view/manage all interviews.
- `USER`: Standard operational role intended only to view, start, and manage interviews owned by themselves (`user_id == current_user.id` or `organizer_email == current_user.email`).

```mermaid
graph LR
    subgraph Roles
        A["ADMIN"]
        U["USER"]
        ANON["Anonymous (Unauthenticated)"]
    end

    subgraph Permissions
        P1["User Management (Create, Update, Delete)"]
        P2["Admin Presence & Session Audits"]
        P3["Financial Dashboard & DeepSeek Costs"]
        P4["Create New Interview / Copilot"]
        P5["List & View Own Interviews"]
        P6["List & View Any Interview"]
        P7["Download Recording & Resume"]
        P8["Connect to WebSocket Audio/Turn Streams"]
    end

    A --> P1
    A --> P2
    A --> P3
    A --> P4
    A --> P5
    A --> P6
    A --> P7
    A --> P8

    U --> P4
    U --> P5
    U -.->|BOLA Leak| P6
    U -.->|Unprotected| P3
    U --> P7
    U --> P8

    ANON -.->|Flawed Routing| P7
    ANON -.->|Flawed Routing| P3
    ANON -.->|Flawed WS Auth| P8
```

---

## 5. Architectural Attack Surface & Weaknesses

1. **Origin Header Forgery (`AllowAllWebSocketOriginsMiddleware`)**:
   - `services/main.py` explicitly overwrites `headers[b"origin"] = f"http://{host}".encode("latin-1")`.
   - This invalidates browser-enforced origin boundaries, exposing internal WebSockets to Cross-Site WebSocket Hijacking (CSWSH).
2. **Missing Token Verification on WebSocket Handshakes**:
   - Neither `/api/ws/copilot/{session_id}` nor `/ws/interview/{session_id}` validate query parameters or headers for a JWT.
3. **Unauthenticated Public Aliases for Candidate PII**:
   - `/interviews/{session_id}/recording` and `/interviews/{session_id}/resume` are registered without authentication.
4. **BOLA / IDOR on Runtime Session Mutation**:
   - Endpoints like `/api/copilot/{session_id}/stop`, `/prompt`, and `/join-meeting` check authentication but fail to verify session ownership.
