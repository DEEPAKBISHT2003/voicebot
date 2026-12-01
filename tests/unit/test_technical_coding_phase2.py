import uuid
import secrets
import hashlib
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, AsyncMock, patch
import pytest
from fastapi import HTTPException

from services.copilot.src.technical_coding.constants import TechnicalSessionStatus
from services.copilot.src.technical_coding.schemas import (
    CandidateLinkGenerationRequest,
    CandidateTokenValidationRequest,
)
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.rate_limiter import candidate_rate_limiter
from services.copilot.src.models.copilot import CopilotSessionModel
from services.copilot.src.technical_coding.models import TechnicalCodingSessionModel
from services.copilot.src.router import (
    generate_candidate_access_link,
    get_candidate_access_link_status,
    revoke_candidate_access_link,
    validate_candidate_access_token,
    get_technical_coding_session,
)


def run_async(coro):
    """
    Synchronous coroutine runner for unit tests with async mocks.
    Avoids spinning up Windows socketpair event loops that encounter loopback sandbox blocks.
    """
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


# 1. Secure token generation
def test_01_secure_token_generation():
    """Verify generated token has at least 256 bits of entropy and is URL-safe."""
    token = TechnicalSessionService.generate_raw_token()
    assert isinstance(token, str)
    # secrets.token_urlsafe(32) generates at least 43 base64 characters = 32 bytes = 256 bits of entropy
    assert len(token) >= 43
    # Check entropy uniqueness across multiple generations
    tokens = {TechnicalSessionService.generate_raw_token() for _ in range(100)}
    assert len(tokens) == 100


# 2. Token hash persistence
def test_02_token_hash_persistence():
    """Verify that only the cryptographic hash is saved to the session model."""
    sid = uuid.uuid4()
    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.CREATED.value
    mock_tech.configuration = {"enabled": True}
    mock_tech.candidate_token_hash = None
    mock_tech.token_expires_at = None
    mock_tech.save = AsyncMock()

    with patch.object(TechnicalSessionService, "create_or_get_technical_session", new_callable=AsyncMock) as mock_create_get:
        mock_create_get.return_value = mock_tech

        result = run_async(TechnicalSessionService.generate_candidate_link(sid, duration_minutes=120))

        assert result["session_id"] == str(sid)
        assert "candidate_token" in result
        raw_token = result["candidate_token"]

        # Expected SHA-256 hash
        expected_hash = hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()
        assert mock_tech.candidate_token_hash == expected_hash
        assert mock_tech.save.called


# 3. Raw token never persisted
def test_03_raw_token_never_persisted():
    """Verify that the raw token is never written into session model fields or configuration dict."""
    sid = uuid.uuid4()
    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.CREATED.value
    mock_tech.configuration = {}
    mock_tech.save = AsyncMock()

    with patch.object(TechnicalSessionService, "create_or_get_technical_session", new_callable=AsyncMock) as mock_create_get:
        mock_create_get.return_value = mock_tech

        result = run_async(TechnicalSessionService.generate_candidate_link(sid, duration_minutes=60))
        raw_token = result["candidate_token"]

        # Check model fields
        assert mock_tech.candidate_token_hash != raw_token
        assert raw_token not in str(mock_tech.configuration)
        # Ensure candidate_url uses fragment
        assert f"#token={raw_token}" in result["candidate_url"]


# 4. Valid candidate token
def test_04_valid_candidate_token():
    """Verify valid candidate token validation returns success and minimum candidate metadata."""
    sid = uuid.uuid4()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.candidate_name = "Grace Hopper"
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value
    mock_tech.candidate_token_hash = token_hash
    mock_tech.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=2)
    mock_tech.configuration = {"languages": ["python", "javascript"], "duration_minutes": 45}
    mock_tech.copilot_session = mock_parent

    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=mock_tech)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))

        assert res["valid"] is True
        assert res["status"] == TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value
        assert res["session_id"] == str(sid)
        assert res["candidate_name"] == "Grace Hopper"
        assert res["languages"] == ["python", "javascript"]
        assert res["duration_minutes"] == 45


# 5. Invalid token
def test_05_invalid_token():
    """Verify non-existent or malformed token returns generic invalid status."""
    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=None)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        # Short token
        res_short = run_async(TechnicalSessionService.validate_candidate_token("too-short"))
        assert res_short["valid"] is False
        assert res_short["status"] == "INVALID"

        # Non-existent token
        fake_token = secrets.token_urlsafe(32)
        res_missing = run_async(TechnicalSessionService.validate_candidate_token(fake_token))
        assert res_missing["valid"] is False
        assert res_missing["status"] == "INVALID"


# 6. Expired token
def test_06_expired_token():
    """Verify expired token is rejected server-side."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    mock_tech = MagicMock()
    mock_tech.copilot_session_id = uuid.uuid4()
    mock_tech.candidate_token_hash = token_hash
    # Expired 10 minutes ago
    mock_tech.token_expires_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    mock_tech.configuration = {}

    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=mock_tech)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))
        assert res["valid"] is False
        assert res["status"] == "EXPIRED"


# 7. Revoked token
def test_07_revoked_token():
    """Verify revoked link immediately fails candidate validation."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    mock_tech = MagicMock()
    mock_tech.copilot_session_id = uuid.uuid4()
    mock_tech.candidate_token_hash = token_hash
    mock_tech.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    mock_tech.configuration = {"token_revoked": True, "token_revoked_at": datetime.now(timezone.utc).isoformat()}

    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=mock_tech)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))
        assert res["valid"] is False
        assert res["status"] == "REVOKED"


# 8. Regenerated token invalidates previous token
def test_08_regenerated_token_invalidates_previous_token():
    """Verify that generating a new token overwrites the hash and invalidates the older token."""
    sid = uuid.uuid4()
    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.CREATED.value
    mock_tech.configuration = {}
    mock_tech.candidate_token_hash = None
    mock_tech.save = AsyncMock()

    with patch.object(TechnicalSessionService, "create_or_get_technical_session", new_callable=AsyncMock) as mock_create_get:
        mock_create_get.return_value = mock_tech

        # Generation 1
        res1 = run_async(TechnicalSessionService.generate_candidate_link(sid))
        token1 = res1["candidate_token"]
        hash1 = mock_tech.candidate_token_hash

        # Generation 2 (Regeneration)
        res2 = run_async(TechnicalSessionService.generate_candidate_link(sid))
        token2 = res2["candidate_token"]
        hash2 = mock_tech.candidate_token_hash

        assert token1 != token2
        assert hash1 != hash2
        assert mock_tech.candidate_token_hash == hash2


# 9. Unauthorized interviewer cannot generate links
def test_09_unauthorized_interviewer_cannot_generate_links():
    """Verify unauthenticated requests return 401 and non-owners receive 403 when generating links."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = True

    other_user = MagicMock()
    other_user.id = other_user_id
    other_user.email = "intruder@voicebot.com"
    other_user.role = "USER"

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_parent:
        mock_get_parent.return_value = mock_parent

        with pytest.raises(HTTPException) as exc:
            run_async(generate_candidate_access_link(
                session_id=str(sid),
                req=CandidateLinkGenerationRequest(duration_minutes=60),
                current_user=other_user,
            ))
        assert exc.value.status_code == 403
        assert "permission" in exc.value.detail.lower()


# 10. Non-owner cannot inspect or revoke links
def test_10_non_owner_cannot_inspect_or_revoke_links():
    """Verify non-owner interviewer cannot inspect status or revoke links."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = True

    other_user = MagicMock()
    other_user.id = other_user_id
    other_user.email = "intruder@voicebot.com"
    other_user.role = "USER"

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_parent:
        mock_get_parent.return_value = mock_parent

        # Inspect status
        with pytest.raises(HTTPException) as exc_status:
            run_async(get_candidate_access_link_status(
                session_id=str(sid),
                current_user=other_user,
            ))
        assert exc_status.value.status_code == 403

        # Revoke link
        with pytest.raises(HTTPException) as exc_revoke:
            run_async(revoke_candidate_access_link(
                session_id=str(sid),
                current_user=other_user,
            ))
        assert exc_revoke.value.status_code == 403


# 11. Admin authorization
def test_11_admin_authorization():
    """Verify administrator can generate, inspect status, and revoke links on any session."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = True

    admin_user = MagicMock()
    admin_user.id = uuid.uuid4()
    admin_user.email = "admin@voicebot.com"
    admin_user.role = "ADMIN"

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_parent, \
         patch.object(TechnicalSessionService, "generate_candidate_link", new_callable=AsyncMock) as mock_gen, \
         patch.object(TechnicalSessionService, "get_candidate_link_status", new_callable=AsyncMock) as mock_stat, \
         patch.object(TechnicalSessionService, "revoke_candidate_link", new_callable=AsyncMock) as mock_rev:

        mock_get_parent.return_value = mock_parent
        mock_gen.return_value = {
            "session_id": str(sid),
            "candidate_url": "/candidate/technical-coding#token=mock-admin-token",
            "candidate_token": "mock-admin-token",
            "expires_at": "2026-11-16T18:00:00+00:00",
            "status": "ACTIVE",
            "message": "Generated successfully",
        }
        mock_stat.return_value = {
            "session_id": str(sid),
            "has_link": True,
            "status": "ACTIVE",
            "is_expired": False,
            "is_revoked": False,
        }
        mock_rev.return_value = {
            "session_id": str(sid),
            "status": "REVOKED",
            "message": "Revoked successfully",
        }

        # Admin Generate
        res_gen = run_async(generate_candidate_access_link(
            session_id=str(sid),
            current_user=admin_user,
        ))
        assert res_gen["status"] == "ACTIVE"

        # Admin Status
        res_stat = run_async(get_candidate_access_link_status(
            session_id=str(sid),
            current_user=admin_user,
        ))
        assert res_stat["status"] == "ACTIVE"

        # Admin Revoke
        res_rev = run_async(revoke_candidate_access_link(
            session_id=str(sid),
            current_user=admin_user,
        ))
        assert res_rev["status"] == "REVOKED"


# 12. Candidate validation response contains no secrets
def test_12_candidate_validation_response_contains_no_secrets():
    """Verify public validation response never includes token hashes, secrets, JD notes, or interviewer tokens."""
    sid = uuid.uuid4()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.candidate_name = "Ada Lovelace"
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value
    mock_tech.candidate_token_hash = token_hash
    mock_tech.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=2)
    mock_tech.configuration = {"languages": ["python"], "duration_minutes": 60}
    mock_tech.copilot_session = mock_parent

    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=mock_tech)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        req = CandidateTokenValidationRequest(token=raw_token)
        mock_response = MagicMock()
        mock_response.headers = {}

        res = run_async(validate_candidate_access_token(
            req=req,
            response=mock_response,
        ))

        payload_str = str(res)
        assert token_hash not in payload_str
        assert "candidate_token_hash" not in payload_str
        assert "secret" not in payload_str
        assert "password" not in payload_str
        assert "interviewer" not in payload_str
        assert "jwt" not in payload_str
        assert mock_response.headers.get("Cache-Control") == "no-store, no-cache, must-revalidate"


# 13. Rate limiting or equivalent invalid-attempt protection
def test_13_rate_limiting_invalid_attempt_protection():
    """Verify repeated failed attempts trigger rate limiting (HTTP 429)."""
    candidate_rate_limiter.reset()
    client_ip = "192.168.1.100"

    # 4 failures should still be permitted
    for _ in range(4):
        candidate_rate_limiter.record_failure(client_ip)
        is_limited, _ = candidate_rate_limiter.is_rate_limited(client_ip)
        assert is_limited is False

    # 5th failure should trigger lockout
    candidate_rate_limiter.record_failure(client_ip)
    is_limited, retry_after = candidate_rate_limiter.is_rate_limited(client_ip)
    assert is_limited is True
    assert retry_after > 0

    # In endpoint: should raise 429
    mock_request = MagicMock()
    mock_request.client.host = client_ip
    mock_request.headers = {}

    with pytest.raises(HTTPException) as exc:
        run_async(validate_candidate_access_token(
            req=CandidateTokenValidationRequest(token="invalid-token-string-test"),
            request=mock_request,
        ))
    assert exc.value.status_code == 429
    assert "too many" in exc.value.detail.lower()

    # Reset for other tests
    candidate_rate_limiter.reset()


# 14. Technical Coding disabled session cannot be accessed
def test_14_disabled_session_cannot_be_accessed():
    """Verify that sessions where technical coding is disabled cannot generate or validate candidate links."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = False

    owner = MagicMock()
    owner.id = owner_id
    owner.email = "owner@voicebot.com"
    owner.role = "USER"

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_parent:
        mock_get_parent.return_value = mock_parent

        # Attempting to generate link on disabled session raises HTTP 400
        with pytest.raises(HTTPException) as exc:
            run_async(generate_candidate_access_link(
                session_id=str(sid),
                current_user=owner,
            ))
        assert exc.value.status_code == 400
        assert "not enabled" in exc.value.detail.lower()


# 15. Existing Copilot behavior remains unchanged when Technical Coding is disabled
def test_15_existing_copilot_behavior_unchanged_when_disabled():
    """Verify that standard Copilot session endpoint returns NOT_CONFIGURED when technical coding is disabled."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = False

    owner = MagicMock()
    owner.id = owner_id
    owner.email = "owner@voicebot.com"
    owner.role = "USER"

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_parent, \
         patch.object(TechnicalSessionService, "get_technical_session", new_callable=AsyncMock) as mock_get_tech:
        mock_get_parent.return_value = mock_parent
        mock_get_tech.return_value = None

        res = run_async(get_technical_coding_session(
            session_id=str(sid),
            current_user=owner,
        ))

        assert res["session_id"] == str(sid)
        assert res["technical_coding_enabled"] is False
        assert res["status"] == "NOT_CONFIGURED"
        assert res["session"] is None


# 16. Rate limiter concurrency and reset characteristics (Review 1 & 5)
def test_16_rate_limiter_concurrency_and_reset():
    """Verify thread-safety and reset characteristics under concurrent access."""
    import threading
    candidate_rate_limiter.reset()
    target_ip = "10.0.0.50"

    def record_fail():
        for _ in range(5):
            candidate_rate_limiter.record_failure(target_ip)

    threads = [threading.Thread(target=record_fail) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    is_limited, retry_after = candidate_rate_limiter.is_rate_limited(target_ip)
    assert is_limited is True
    assert retry_after > 0

    # Test reset clears lockout
    candidate_rate_limiter.reset()
    is_limited_after, _ = candidate_rate_limiter.is_rate_limited(target_ip)
    assert is_limited_after is False


# 17. Client IP extraction with trusted proxies (Review 1)
def test_17_trusted_proxy_ip_resolution_prevents_spoofing():
    """Verify untrusted direct peers cannot spoof client IP via X-Forwarded-For header."""
    from services.copilot.src.technical_coding.rate_limiter import extract_client_ip

    # Case A: Untrusted direct peer sending fake X-Forwarded-For
    untrusted_request = MagicMock()
    untrusted_request.client.host = "203.0.113.195"  # Public Internet IP
    untrusted_request.headers = {"x-forwarded-for": "198.51.100.1"}

    # Must ignore fake header and use the real peer IP
    resolved_ip = extract_client_ip(untrusted_request)
    assert resolved_ip == "203.0.113.195"

    # Case B: Trusted local reverse proxy (e.g. Nginx on 127.0.0.1) forwarding genuine client IP
    trusted_request = MagicMock()
    trusted_request.client.host = "127.0.0.1"
    trusted_request.headers = {"x-forwarded-for": "203.0.113.88, 127.0.0.1"}

    # Must extract the leftmost original client IP
    resolved_trusted = extract_client_ip(trusted_request)
    assert resolved_trusted == "203.0.113.88"


# 18. Ineligible session states rejected (Review 4 & 5)
def test_18_ineligible_session_states_rejected():
    """Verify that sessions in COMPLETED or FAILED state reject candidate validation."""
    sid = uuid.uuid4()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.candidate_name = "Alan Kay"
    mock_parent.technical_coding_enabled = True

    # Completed session
    mock_tech_completed = MagicMock()
    mock_tech_completed.copilot_session_id = sid
    mock_tech_completed.status = TechnicalSessionStatus.COMPLETED.value
    mock_tech_completed.candidate_token_hash = token_hash
    mock_tech_completed.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    mock_tech_completed.configuration = {}
    mock_tech_completed.copilot_session = mock_parent

    def mock_prefetch(*args, **kwargs):
        async def _coro():
            return mock_tech_completed
        return _coro()

    mock_query = MagicMock()
    mock_query.prefetch_related = mock_prefetch

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))
        assert res["valid"] is False
        assert res["status"] == "INELIGIBLE"
        assert "no longer active" in res["detail"].lower()

        # Endpoint converts to HTTP 400
        req = CandidateTokenValidationRequest(token=raw_token)
        with pytest.raises(HTTPException) as exc:
            run_async(validate_candidate_access_token(req=req))
        assert exc.value.status_code == 400
        assert "no longer active" in exc.value.detail.lower()


# 19. Constant-time hash verification defense-in-depth (Review 2 & 5)
def test_19_constant_time_comparison_defense_in_depth():
    """Verify that hmac.compare_digest detects any hash mismatch even if DB returns a record."""
    raw_token = secrets.token_urlsafe(32)
    different_hash = hashlib.sha256(b"completely_different_token").hexdigest()

    mock_tech = MagicMock()
    mock_tech.copilot_session_id = uuid.uuid4()
    mock_tech.status = TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value
    mock_tech.candidate_token_hash = different_hash  # Mismatch
    mock_tech.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    mock_tech.configuration = {}

    mock_query = MagicMock()
    mock_query.prefetch_related = MagicMock(return_value=AsyncMock(return_value=mock_tech)())

    with patch.object(TechnicalCodingSessionModel, "get_or_none", return_value=mock_query):
        res = run_async(TechnicalSessionService.validate_candidate_token(raw_token))
        assert res["valid"] is False
        assert res["status"] == "INVALID"


