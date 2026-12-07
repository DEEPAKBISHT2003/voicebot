"""
Self-contained security utilities for Browser Microservice:
- X-Internal-Service-Token verification
- HMAC-SHA256 internal WebSocket / caption token generation
- Strict session_id validation (prevents path traversal & JS injection)
- Strict meeting_url SSRF validation (scheme, Teams domain allowlist, private IP blocking)
"""

import hashlib
import hmac
import ipaddress
import os
import posixpath
import re
import secrets
import socket
import time
import uuid
from typing import Any, Iterable, Optional, Set
from urllib.parse import parse_qs, unquote, urlparse

from fastapi import Header, HTTPException, status

DEFAULT_ALLOWED_MEETING_DOMAINS: Set[str] = {
    "teams.microsoft.com",
    "teams.live.com",
}

SAFE_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")


def get_internal_service_token() -> str:
    return os.getenv("INTERNAL_SERVICE_TOKEN", "").strip()


async def verify_internal_service_token(
    x_internal_service_token: Optional[str] = Header(None, alias="X-Internal-Service-Token"),
) -> None:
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
) -> Optional[str]:
    secret = get_internal_service_token()
    if not secret:
        return None
    exp = int(time.time()) + max(60, ttl_seconds)
    nonce = secrets.token_hex(8)
    msg = f"{session_id}:{mode}:{exp}:{nonce}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{nonce}.{sig}"


def validate_session_id(session_id: str) -> str:
    """
    Validate session_id is a strict UUID (or safe alphanumeric/hyphen/underscore
    identifier without path separators, dots, or quotes).
    """
    if not session_id or not isinstance(session_id, str):
        raise HTTPException(status_code=400, detail="Invalid session_id.")
    cleaned = session_id.strip()
    try:
        return str(uuid.UUID(cleaned))
    except (ValueError, AttributeError):
        if SAFE_SESSION_ID_RE.match(cleaned) and ".." not in cleaned:
            return cleaned
        raise HTTPException(status_code=400, detail="Invalid session_id format.")


def is_disallowed_ip(ip_str: str) -> bool:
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


_LOCALHOST_BRIDGE_HOSTS: Set[str] = {"127.0.0.1", "localhost"}
_LOCALHOST_BRIDGE_PORT = 8000
_ALLOWED_COPILOT_WS_MODES: Set[str] = {"audio_stream", "native_captions"}


def _is_valid_bridge_session_id(session_id: str) -> bool:
    if not session_id or not isinstance(session_id, str):
        return False
    cleaned = session_id.strip()
    try:
        uuid.UUID(cleaned)
        return True
    except (ValueError, AttributeError):
        return bool(SAFE_SESSION_ID_RE.match(cleaned) and ".." not in cleaned)


def _has_encoded_traversal_or_backslash(raw_value: str) -> bool:
    """Detect raw, percent-encoded, or double-encoded traversal ('..'), '\\', or NUL."""
    current = raw_value
    for _ in range(3):
        if "\\" in current or "\x00" in current:
            return True
        if "/../" in current or current.endswith("/..") or current.startswith("../") or current == "..":
            return True
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    if "\\" in current or "\x00" in current:
        return True
    segments = [seg for seg in current.split("/") if seg]
    return any(seg in (".", "..") for seg in segments)


def _is_nonstandard_ipv4_host(hostname: str) -> bool:
    """Detect decimal (2130706433), hex (0x7f000001), or octal (0177.0.0.1) IPv4 forms."""
    if not hostname:
        return False
    try:
        socket.inet_aton(hostname)
        return True
    except OSError:
        return False


def _is_allowed_localhost_bridge(
    parsed: Any,
    scheme: str,
    hostname: str,
    method: Optional[str] = None,
    resource_type: Optional[str] = None,
) -> bool:
    if hostname not in _LOCALHOST_BRIDGE_HOSTS:
        return False
    if parsed.port != _LOCALHOST_BRIDGE_PORT:
        return False
    if parsed.username or parsed.password:
        return False
    if resource_type and resource_type.lower() in ("document", "subdocument", "iframe"):
        return False

    raw_path = parsed.path or ""
    if _has_encoded_traversal_or_backslash(raw_path):
        return False

    normalized_path = posixpath.normpath(unquote(raw_path))
    parts = [p for p in normalized_path.split("/") if p]

    if scheme == "ws":
        if len(parts) == 4 and parts[:3] == ["api", "ws", "interview"] and _is_valid_bridge_session_id(parts[3]):
            return True
        if len(parts) == 4 and parts[:3] == ["api", "ws", "copilot"] and _is_valid_bridge_session_id(parts[3]):
            qs = parse_qs(parsed.query)
            modes = qs.get("mode")
            if modes and any(m not in _ALLOWED_COPILOT_WS_MODES for m in modes):
                return False
            return True
        return False

    if scheme == "http":
        if method and method.upper() != "POST":
            return False
        if (
            len(parts) == 4
            and parts[0] == "api"
            and parts[1] == "copilot"
            and _is_valid_bridge_session_id(parts[2])
            and parts[3] == "native-captions"
        ):
            return True
        return False

    return False


def is_safe_navigation_url(
    url: str,
    method: Optional[str] = None,
    resource_type: Optional[str] = None,
) -> bool:
    """
    Runtime Playwright route guard:
    - Blocks file://, msteams://, intent://, javascript:, ftp://, gopher://, etc.
    - Blocks embedded credentials, backslashes, and encoded path traversal
    - Blocks all private/loopback/link-local/metadata IP addresses and non-standard IP encodings
    - Permits ONLY the explicit localhost:8000 audio/caption WebSocket and POST endpoints
    """
    if not url or not isinstance(url, str):
        return False
    stripped = url.strip()
    if "\\" in stripped or "\x00" in stripped:
        return False
    parsed = urlparse(stripped)
    scheme = parsed.scheme.lower()
    if scheme in ("msteams", "intent", "file", "ftp", "gopher", "javascript"):
        return False
    if scheme not in ("https", "http", "ws", "wss", "blob", "data", "about"):
        return False
    if scheme in ("http", "https", "ws", "wss"):
        if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
            return False
        hostname = (parsed.hostname or "").strip().lower().rstrip(".")
        if not hostname:
            return False
        if hostname in ("localhost", "127.0.0.1"):
            return _is_allowed_localhost_bridge(
                parsed, scheme, hostname, method=method, resource_type=resource_type
            )
        if hostname in ("localhost.localdomain", "metadata.google.internal"):
            return False
        try:
            ipaddress.ip_address(hostname)
            if is_disallowed_ip(hostname):
                return False
        except ValueError:
            if _is_nonstandard_ipv4_host(hostname):
                return False
    return True


def is_safe_redirect_chain(
    urls: Iterable[str],
    method: Optional[str] = None,
    resource_type: Optional[str] = None,
) -> bool:
    """Validate every hop in a redirect chain against is_safe_navigation_url."""
    url_list = list(urls)
    if not url_list:
        return False
    for idx, hop_url in enumerate(url_list):
        is_final = idx == len(url_list) - 1
        if not is_safe_navigation_url(
            hop_url,
            method=method if is_final else None,
            resource_type=resource_type,
        ):
            return False
    return True


def is_safe_navigation_request(request: Any) -> bool:
    """Validate a Playwright Request (including its full redirected_from chain)."""
    chain = []
    cur = request
    seen = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        url = getattr(cur, "url", None)
        if not url:
            return False
        chain.append(url)
        cur = getattr(cur, "redirected_from", None)
    chain.reverse()
    method = getattr(request, "method", None)
    resource_type = getattr(request, "resource_type", None)
    return is_safe_redirect_chain(chain, method=method, resource_type=resource_type)


def validate_meeting_url(meeting_url: str, resolve_dns: bool = True) -> str:
    """
    Strict SSRF validation for meeting_url:
    - Requires https:// scheme
    - Rejects embedded credentials
    - Enforces Teams domain allowlist
    - Rejects literal IPs and DNS resolutions to private/loopback/link-local IPs
    """
    if not meeting_url or not isinstance(meeting_url, str):
        raise HTTPException(status_code=400, detail="meeting_url is required.")
    cleaned = meeting_url.strip()
    if "\\" in cleaned or "\x00" in cleaned:
        raise HTTPException(status_code=400, detail="Invalid meeting_url: disallowed characters.")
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

    try:
        ipaddress.ip_address(hostname)
        raise HTTPException(
            status_code=400,
            detail="Invalid meeting_url: IP addresses are not permitted.",
        )
    except ValueError:
        if _is_nonstandard_ipv4_host(hostname):
            raise HTTPException(
                status_code=400,
                detail="Invalid meeting_url: IP addresses are not permitted.",
            )

    raw_allowed = os.getenv("ALLOWED_MEETING_DOMAINS", "").strip()
    allowed_domains = (
        {d.strip().lower().lstrip(".") for d in raw_allowed.split(",") if d.strip()}
        if raw_allowed
        else DEFAULT_ALLOWED_MEETING_DOMAINS
    )
    if not any(hostname == dom or hostname.endswith(f".{dom}") for dom in allowed_domains):
        raise HTTPException(
            status_code=400,
            detail="Invalid meeting_url: domain is not an allowed Microsoft Teams domain.",
        )

    if resolve_dns:
        try:
            addr_info = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
            for _, _, _, _, sockaddr in addr_info:
                if is_disallowed_ip(sockaddr[0]):
                    raise HTTPException(
                        status_code=400,
                        detail="Invalid meeting_url: resolves to a restricted network address.",
                    )
        except HTTPException:
            raise
        except socket.gaierror:
            pass

    return cleaned
