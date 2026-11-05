# Microsoft Entra ID SSO Security Review

**Target**: Microsoft Entra ID (Azure Active Directory) Single Sign-On Implementation  
**Backend Handler**: [`services/auth/src/microsoft.py`](file:///C:/Users/Dell/Desktop/voicebot/services/auth/src/microsoft.py)  
**Frontend Client**: [`frontend-new/src/config/msal.ts`](file:///C:/Users/Dell/Desktop/voicebot/frontend-new/src/config/msal.ts) / [`frontend-new/src/pages/Login.tsx`](file:///C:/Users/Dell/Desktop/voicebot/frontend-new/src/pages/Login.tsx)  
**Protocol**: OpenID Connect (OIDC) / OAuth 2.0 Authorization Code Flow with PKCE  

---

## 1. Executive Summary

A comprehensive architectural and cryptographic security review was conducted on the Microsoft Entra ID Single Sign-On (SSO) integration. The application integrates Microsoft Entra ID for enterprise single-tenant authentication.

Overall, the Entra ID verification module ([`services/auth/src/microsoft.py`](file:///C:/Users/Dell/Desktop/voicebot/services/auth/src/microsoft.py)) is **exceptionally well-engineered against common enterprise identity vulnerabilities**. It implements strict tenant isolation, cryptographic signature verification using official Microsoft JWKS, audience enforcement, delegated scope requirements, and critical defenses against pre-account takeover attacks.

Specific observations and hardening recommendations are detailed below.

---

## 2. SSO Authentication Flow Architecture

```mermaid
sequenceDiagram
    autonumber
    actor User as Interviewer / Employee
    participant SPA as React Frontend (MSAL.js)
    participant Entra as Microsoft Entra ID (login.microsoftonline.com)
    participant Backend as FastAPI Backend (/api/auth/microsoft)
    participant DB as Database (Tortoise-ORM)

    User->>SPA: Click "Sign in with Microsoft"
    SPA->>Entra: OIDC Auth Request (PKCE, tenant_id, client_id, scp)
    Entra-->>User: Microsoft Credential Challenge + MFA
    User->>Entra: Submit Credentials & MFA
    Entra-->>SPA: Return Entra ID Delegated Access Token (RS256)
    
    SPA->>Backend: POST /api/auth/microsoft { access_token }
    
    rect rgb(240, 248, 255)
        Note over Backend,Entra: Verification Pipeline
        Backend->>Entra: Fetch JWKS Discovery Keys (/discovery/v2.0/keys)
        Backend->>Backend: Verify RS256 Signature (x5t / kid)
        Backend->>Backend: Check Expiration (exp), Not Before (nbf)
        Backend->>Backend: Verify tid == MICROSOFT_TENANT_ID (Single-Tenant Isolation)
        Backend->>Backend: Verify aud in [CLIENT_ID, api://CLIENT_ID]
        Backend->>Backend: Verify scp claim contains access_as_user (Reject App Tokens)
        Backend->>Backend: Verify azp/appid == MICROSOFT_CLIENT_ID
        Backend->>Backend: Verify email domain against MICROSOFT_ALLOWED_DOMAINS
    end

    rect rgb(245, 255, 245)
        Note over Backend,DB: Identity Linking & Account Takeover Defense
        Backend->>DB: Query UserExternalIdentityModel (provider="microsoft", tid, oid)
        alt Identity Found
            Backend->>DB: Update last_login_at
        else Identity Not Found
            Backend->>DB: Check UserModel for matching email
            alt Existing Local Password User
                Backend-->>SPA: 409 Conflict: Pre-Account Takeover Blocked!
            else New User
                Backend->>DB: Auto-provision UserModel (role="USER")
                Backend->>DB: Link UserExternalIdentityModel
            end
        end
    end

    Backend->>DB: Create UserSessionModel (new session_id)
    Backend->>Backend: Issue Platform JWT (HS256, 480m)
    Backend-->>SPA: Return { access_token, user, role }
    SPA->>SPA: Store token in localStorage
```

---

## 3. Cryptographic & Token Claim Verification Audit

| Token Claim / Check | Verification Implementation | Security Assessment & Status |
| :--- | :--- | :--- |
| **Signature Algorithm** | `algorithms=["RS256"]` enforced in `jwt.decode` | **SECURE**: Disallows `none`, `HS256`, and insecure cipher suites. |
| **Public Key Discovery** | Fetched dynamically from `https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys` using `kid` match | **SECURE**: Automatically rotates keys with 12-hour TTL cache; invalid keys trigger cache invalidation. |
| **Tenant Isolation (`tid`)** | `if claims.get("tid") != self.settings.tenant_id: raise HTTPException(401)` | **SECURE**: Enforces strict single-tenant boundary. Multi-tenant tokens or foreign Azure AD tokens are rejected. |
| **Audience (`aud`)** | Validates against `MICROSOFT_CLIENT_ID` and `api://{MICROSOFT_CLIENT_ID}` | **SECURE**: Rejects tokens minted for other enterprise applications. |
| **Delegated Scope (`scp`)** | Verifies `scp` exists and contains required scope (e.g. `access_as_user`) | **SECURE**: Rejects client credential application-only tokens (`roles` only) and tokens lacking delegated user consent. |
| **Client App ID (`azp`/`appid`)** | Verifies `azp` or `appid` matches configured `MICROSOFT_CLIENT_ID` | **SECURE**: Prevents token reuse generated by other apps registered in the same Azure AD tenant. |
| **Domain Restriction** | Optional validation against `MICROSOFT_ALLOWED_DOMAINS` | **SECURE**: Rejects guest accounts (e.g. external Gmail accounts invited to tenant) if domain restriction is active. |

---

## 4. Threat Modeling: SSO Attack Vectors & Validation

### 4.1 Pre-Account Takeover Defense
- **Threat**: An attacker discovers the email of a target user on the platform. The attacker registers the same email in a personal Entra ID tenant or changes their Azure AD UPN/email. If the backend matches solely by email and automatically links the accounts, the attacker gains full control over the existing user's platform account and data.
- **Defensive Implementation**:
  ```python
  # services/auth/src/microsoft.py:165-177
  existing_user = await UserModel.get_or_none(email=email)
  if existing_user:
      logger.warning(
          f"[Auth] Rejected Microsoft login: Account takeover prevention. "
          f"User '{email}' exists with password authentication but has not linked their Microsoft identity."
      )
      raise HTTPException(
          status_code=status.HTTP_409_CONFLICT,
          detail=(
              f"An account with email '{email}' already exists with password authentication. "
              "To link your Microsoft identity, sign in with your password first."
          ),
      )
  ```
- **Audit Conclusion**: **PASS**. The application completely blocks unlinked account merges with a `409 Conflict`.

### 4.2 Cross-Tenant Impersonation
- **Threat**: An attacker creates their own Azure tenant, registers an enterprise app, creates a user with the same target email, and submits an access token signed by Microsoft's legitimate JWKS.
- **Defensive Implementation**:
  The backend strictly validates `tid == MICROSOFT_TENANT_ID`. Even though the signature is valid for Microsoft's JWKS, the backend rejects foreign tenants immediately with `401 Unauthorized`.
- **Audit Conclusion**: **PASS**.

### 4.3 Application-Only Token Privilege Escalation
- **Threat**: A service principal or daemon with an application-only token (`scp` is absent, `roles` contains application permissions) attempts to call the user login endpoint.
- **Defensive Implementation**:
  The backend explicitly checks for delegated scopes (`scp`) and rejects application-only tokens:
  ```python
  if "scp" not in claims:
      raise HTTPException(
          status_code=status.HTTP_401_UNAUTHORIZED,
          detail="Application-only tokens (roles) are not permitted; a delegated user token is required."
      )
  ```
- **Audit Conclusion**: **PASS**.

### 4.4 Token Replay & Lifetime
- **Current Behavior**:
  The Entra ID token is exchanged once for a local platform JWT. The platform does not track consumed Entra ID token `jti` values in an ephemeral cache (e.g. Redis). However, because the endpoint generates a session for the user identified by the token, replaying the valid token merely signs in the legitimate user again.
- **Hardening Recommendation**:
  For zero-trust compliance, record Entra ID `jti` or token signatures in an in-memory cache with expiration matching `exp` to ensure each Entra ID assertion can only be submitted once.

---

## 5. Summary of SSO Hardening Recommendations

1. **Exchange Entra ID Token for HttpOnly Session Cookie**:
   The current implementation returns a local JWT which React stores in `localStorage`. Migrate the return payload to a `Set-Cookie` header (`HttpOnly`, `SameSite=Strict`, `Secure`).
2. **Implement Explicit Account Linking Endpoint**:
   While pre-account takeover is safely prevented with `409 Conflict`, there is currently no authenticated endpoint (`POST /api/auth/link-microsoft`) allowing an existing password user to intentionally link their Entra ID account. Implementing this will enable smooth onboarding for users transitioning from passwords to SSO.
3. **Nonce & Replay Defenses**:
   Verify MSAL nonce validation in the frontend redirect handling to ensure tokens intercepted on client devices cannot be replayed.
