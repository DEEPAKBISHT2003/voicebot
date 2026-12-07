"""
Internal Service-to-Service Authentication & Input Hardening Utilities.

Provides:
- Constant-time X-Internal-Service-Token verification for microservice HTTP calls.
- Session-scoped, time-limited HMAC-SHA256 tokens for in-browser WebSocket / HTTP bot transports.
- Strict UUID validation to prevent path traversal and code injection via session_id.
- Strict Microsoft Teams meeting URL validation with DNS/IP SSRF protections.
"""

import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
import time
import uuid
from typing import Optional, Set
from urllib.parse import urlparse

from fastapi import Header, HTTPException, status


DEFAULT_ALLOWED_MEETING_DOMAINS: Set[str] = {
    "teams.microsoft.com",
    "teams.live.com",
}


def get_internal_service_token() -> str:
    """Retrieve INTERNAL_SERVICE_TOKEN from environment without hardcoded fallbacks."""
    return os.getenv("INTERNAL_SERVICE_TOKEN", "").strip()


def get_internal_service_headers() -> dict:
    """Build outbound X-Internal-Service-Token header if configured."""
    token = get_internal_service_token()
    if not token:
        return {}
    return {"X-Internal-Service-Token": token}


async def verify_internal_service_token(
    x_internal_service_token: Optional[str] = Header(None, alias="X-Internal-Service-Token"),
) -> None:
    """
    FastAPI dependency enforcing service-to-service authentication via X-Internal-Service-Token.
    Fails closed if INTERNAL_SERVICE_TOKEN is unconfigured or the header is missing/invalid.
    """
    expected = get_internal_service_token()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal service authentication is not configured.",
        )
    if not x_internal_service_token or not hmac.compare_digest(
        x_internal_service_token.strip(), expected
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing internal service token.",
        )


def create_internal_ws_token(
    session_id: str,
    mode: str,
    ttl_seconds: int = 14400,
) -> str:
    """
    Mint an HMAC-SHA256 token bound to (session_id, mode, exp) for in-browser
    WebSocket and caption-bridge transports where custom headers cannot be set.
    """
    secret = get_internal_service_token()
    if not secret:
        raise RuntimeError("INTERNAL_SERVICE_TOKEN is not configured.")
    exp = int(time.time()) + max(60, ttl_seconds)
    nonce = secrets.token_hex(8)
    msg = f"{session_id}:{mode}:{exp}:{nonce}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{nonce}.{sig}"


def verify_internal_ws_token(
    token: Optional[str],
    session_id: str,
    mode: str,
) -> bool:
    """
    Verify an HMAC-SHA256 internal WebSocket/caption token in constant time.
    """
    secret = get_internal_service_token()
    if not secret or not token or not isinstance(token, str):
        return False
    parts = token.strip().split(".")
    if len(parts) != 3:
        return False
    exp_str, nonce, provided_sig = parts
    try:
        exp = int(exp_str)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    msg = f"{session_id}:{mode}:{exp}:{nonce}".encode("utf-8")
    expected_sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided_sig, expected_sig)


def validate_strict_uuid(value: str, field_name: str = "session_id") -> str:
    """
    Validate that a path/body identifier is a canonical UUID, preventing path
    traversal (../) and script/HTML injection.
    """
    if not value or not isinstance(value, str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name}: must be a valid UUID.",
        )
    try:
        parsed = uuid.UUID(value.strip())
        return str(parsed)
    except (ValueError, AttributeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name}: must be a valid UUID.",
        )


def _is_disallowed_ip(ip_str: str) -> bool:
    """Return True if the IP is loopback, private, link-local, multicast, or unspecified."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        return (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )
    except ValueError:
        return True


def _get_allowed_meeting_domains() -> Set[str]:
    raw = os.getenv("ALLOWED_MEETING_DOMAINS", "").strip()
    if not raw:
        return set(DEFAULT_ALLOWED_MEETING_DOMAINS)
    return {d.strip().lower().lstrip(".") for d in raw.split(",") if d.strip()}


def validate_meeting_url(meeting_url: str, resolve_dns: bool = True) -> str:
    """
    Validate a meeting URL against SSRF attacks:
    - Requires https:// scheme
    - Rejects embedded credentials (user:pass@)
    - Enforces Teams domain allowlist (teams.microsoft.com, teams.live.com, or subdomains)
    - Rejects literal private/loopback/link-local IPs and DNS resolutions to disallowed IPs
    """
    if not meeting_url or not isinstance(meeting_url, str):
        raise HTTPException(status_code=400, detail="meeting_url is required.")
    cleaned = meeting_url.strip()
    if len(cleaned) > 2048:
        raise HTTPException(status_code=400, detail="meeting_url exceeds maximum length.")

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise HTTPException(
            status_code=400,
            detail="Invalid meeting_url: only https:// URLs are permitted.",
        )
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=400,
            detail="Invalid meeting_url: embedded credentials are not permitted.",
        )
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise HTTPException(status_code=400, detail="Invalid meeting_url: missing hostname.")

    # Reject raw IP addresses
    try:
        ipaddress.ip_address(hostname)
        raise HTTPException(
            status_code=400,
            detail="Invalid meeting_url: IP addresses are not permitted.",
        )
    except ValueError:
        pass

    allowed_domains = _get_allowed_meeting_domains()
    if not any(
        hostname == dom or hostname.endswith(f".{dom}")
        for dom in allowed_domains
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid meeting_url: domain is not an allowed Microsoft Teams domain.",
        )

    if resolve_dns:
        try:
            addr_info = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
            for _, _, _, _, sockaddr in addr_info:
                ip_str = sockaddr[0]
                if _is_disallowed_ip(ip_str):
                    raise HTTPException(
                        status_code=400,
                        detail="Invalid meeting_url: resolves to a restricted network address.",
                    )
        except HTTPException:
            raise
        except socket.gaierror:
            # Allow if offline/DNS unavailable in isolated test environments,
            # while domain allowlist still restricts hostname.
            pass

    return cleaned
