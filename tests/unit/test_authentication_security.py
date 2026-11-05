import pytest
import os
from fastapi import HTTPException

from services.auth.src.security import (
    hash_password,
    verify_password,
    validate_password_strength,
    validate_jwt_secret_configured,
    create_access_token,
    decode_access_token,
    calculate_shannon_entropy,
)
from services.main import AllowAllWebSocketOriginsMiddleware


def test_password_strength_enforcement():
    """Verify that password policy requires length, upper, lower, and digit."""
    # Too short
    with pytest.raises(HTTPException) as exc:
        validate_password_strength("Short1")
    assert exc.value.status_code == 422

    # No uppercase
    with pytest.raises(HTTPException) as exc:
        validate_password_strength("lowercase123")
    assert exc.value.status_code == 422

    # No lowercase
    with pytest.raises(HTTPException) as exc:
        validate_password_strength("UPPERCASE123")
    assert exc.value.status_code == 422

    # No digit
    with pytest.raises(HTTPException) as exc:
        validate_password_strength("NoDigitsHere")
    assert exc.value.status_code == 422

    # Valid (does not raise)
    validate_password_strength("StrongPassw0rd!")


def test_argon2id_hashing():
    """Verify Argon2id hash generation and verification."""
    password = "SuperSecurePassword123!"
    hashed = hash_password(password)
    assert hashed.startswith("$argon2id$")
    assert verify_password(password, hashed) is True
    assert verify_password("WrongPassword123!", hashed) is False


def test_jwt_secret_entropy_rejection(monkeypatch):
    """Verify that insecure secrets fail startup checks in production."""
    # Test placeholder default in production
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET_KEY", "secret")
    with pytest.raises(RuntimeError):
        validate_jwt_secret_configured()

    # Test short secret in production
    monkeypatch.setenv("JWT_SECRET_KEY", "short_secret_key_123")
    with pytest.raises(RuntimeError):
        validate_jwt_secret_configured()

    # Test repeating low-entropy secret in production
    monkeypatch.setenv("JWT_SECRET_KEY", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    with pytest.raises(RuntimeError):
        validate_jwt_secret_configured()

    # High-entropy valid secret in production
    monkeypatch.setenv("JWT_SECRET_KEY", "Kj8#mN9$vL2@pQ5^xR8*wE1!zT4&yU7(123456")
    validate_jwt_secret_configured()  # Should not raise


def test_jwt_token_minting_and_decoding():
    """Verify platform JWT issuance and claim retrieval."""
    token = create_access_token(
        data={"sub": "user-uuid-123", "email": "test@example.com", "role": "USER", "session_id": "sess-uuid-456"}
    )
    payload = decode_access_token(token)
    assert payload["sub"] == "user-uuid-123"
    assert payload["email"] == "test@example.com"
    assert payload["role"] == "USER"
    assert payload["session_id"] == "sess-uuid-456"
    assert "exp" in payload


@pytest.mark.asyncio
async def test_websocket_origin_middleware_rewrites_origin():
    """
    VULN-01 Demonstration:
    Validates that AllowAllWebSocketOriginsMiddleware modifies incoming Origin headers,
    converting an attacker origin to the target Host header.
    """
    captured_scope = None

    async def dummy_app(scope, receive, send):
        nonlocal captured_scope
        captured_scope = scope

    middleware = AllowAllWebSocketOriginsMiddleware(dummy_app)

    # Simulate an incoming WebSocket connection with an attacker origin
    attacker_scope = {
        "type": "websocket",
        "headers": [
            (b"host", b"voicebot.company.internal"),
            (b"origin", b"http://malicious-website.com"),
        ],
    }

    async def dummy_receive():
        return {}

    async def dummy_send(event):
        pass

    await middleware(attacker_scope, dummy_receive, dummy_send)

    # Verify that the origin header was rewritten from malicious-website.com to http://voicebot.company.internal
    headers_dict = dict(captured_scope["headers"])
    assert headers_dict[b"origin"] == b"http://voicebot.company.internal"
    assert b"malicious-website.com" not in headers_dict[b"origin"]
