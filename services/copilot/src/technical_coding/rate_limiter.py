import time
import threading
from typing import Dict, List, Tuple, Optional, Any
from collections import defaultdict


class CandidateValidationRateLimiter:
    """
    In-memory sliding-window rate limiter for public candidate token validation attempts.
    Thread-safe and concurrency-safe via threading.Lock().
    Protects against token enumeration and brute-force attacks without requiring external dependencies.
    """

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: int = 60,
        lockout_seconds: int = 300,
    ):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self._lock = threading.Lock()
        # Maps client_ip -> list of failure timestamps
        self._failures: Dict[str, List[float]] = defaultdict(list)
        # Maps client_ip -> lockout_until timestamp
        self._lockouts: Dict[str, float] = {}

    def is_rate_limited(self, client_ip: str) -> Tuple[bool, int]:
        """
        Checks whether the client IP is currently rate-limited.
        Returns (is_limited, retry_after_seconds). Thread-safe.
        """
        now = time.time()
        with self._lock:
            # Check existing lockout
            if client_ip in self._lockouts:
                lockout_until = self._lockouts[client_ip]
                if now < lockout_until:
                    retry_after = int(lockout_until - now) + 1
                    return True, retry_after
                else:
                    del self._lockouts[client_ip]
                    self._failures.pop(client_ip, None)

            # Evict timestamps older than window
            timestamps = self._failures.get(client_ip, [])
            valid_timestamps = [ts for ts in timestamps if now - ts < self.window_seconds]
            self._failures[client_ip] = valid_timestamps

            if len(valid_timestamps) >= self.max_attempts:
                # Impose lockout
                self._lockouts[client_ip] = now + self.lockout_seconds
                return True, self.lockout_seconds

            return False, 0

    def record_failure(self, client_ip: str) -> None:
        """Records a failed validation attempt for the client IP. Thread-safe."""
        now = time.time()
        with self._lock:
            self._failures[client_ip].append(now)
            if len(self._failures[client_ip]) >= self.max_attempts:
                self._lockouts[client_ip] = now + self.lockout_seconds

    def record_success(self, client_ip: str) -> None:
        """Clears failures for client IP on successful token validation. Thread-safe."""
        with self._lock:
            self._failures.pop(client_ip, None)
            self._lockouts.pop(client_ip, None)

    def reset(self) -> None:
        """Clears all rate limiting state (useful for tests). Thread-safe."""
        with self._lock:
            self._failures.clear()
            self._lockouts.clear()


def extract_client_ip(request: Optional[Any]) -> str:
    """
    Safely resolves client IP address with trusted proxy validation.
    Only trusts X-Forwarded-For if the direct peer is a trusted local/reverse proxy
    (loopback 127.0.0.1/::1 or private network ranges).
    Otherwise falls back directly to request.client.host to prevent header spoofing.
    """
    if not request or not getattr(request, "client", None):
        return "127.0.0.1"

    peer_ip = getattr(request.client, "host", None) or "127.0.0.1"

    # Recognized trusted reverse-proxy prefixes (loopback, RFC1918 private subnets)
    trusted_proxy_prefixes = (
        "127.", "::1", "localhost", "10.", "192.168.",
        "172.16.", "172.17.", "172.18.", "172.19.", "172.20.",
        "172.21.", "172.22.", "172.23.", "172.24.", "172.25.",
        "172.26.", "172.27.", "172.28.", "172.29.", "172.30.", "172.31."
    )

    is_trusted_proxy = any(peer_ip.startswith(prefix) for prefix in trusted_proxy_prefixes)

    if is_trusted_proxy and hasattr(request, "headers"):
        x_forwarded_for = request.headers.get("x-forwarded-for")
        if x_forwarded_for:
            # First element is client origin in standard proxy chaining
            parts = [p.strip() for p in x_forwarded_for.split(",") if p.strip()]
            if parts:
                return parts[0]

    return peer_ip


# Global singleton instances for application use
candidate_rate_limiter = CandidateValidationRateLimiter()


class CandidateExecutionRateLimiter:
    """
    In-memory rate limiter and concurrency guard for candidate code execution.
    Enforces:
    1. Strict single-execution concurrency per candidate session (max 1 concurrent run).
    2. Sliding-window rate limit (default 30 runs per hour).
    Thread-safe via threading.Lock().
    """

    def __init__(
        self,
        max_runs_per_hour: int = 30,
        window_seconds: int = 3600,
    ):
        self.max_runs_per_hour = max_runs_per_hour
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        # Set of session_ids currently executing
        self._active_executions: set = set()
        # Maps session_id -> list of execution timestamps
        self._execution_history: Dict[str, List[float]] = defaultdict(list)

    def acquire_slot(self, session_id: str) -> bool:
        """
        Attempts to acquire the single concurrency execution slot for this session.
        Returns True if acquired; False if an execution is already running for this session.
        """
        with self._lock:
            if session_id in self._active_executions:
                return False
            self._active_executions.add(session_id)
            return True

    def release_slot(self, session_id: str) -> None:
        """Releases the concurrency slot for this session."""
        with self._lock:
            self._active_executions.discard(session_id)

    def is_rate_limited(self, session_id: str) -> Tuple[bool, int]:
        """
        Checks whether the candidate session has exceeded execution frequency limits.
        Returns (is_limited, retry_after_seconds).
        """
        now = time.time()
        with self._lock:
            history = self._execution_history.get(session_id, [])
            valid_history = [ts for ts in history if now - ts < self.window_seconds]
            self._execution_history[session_id] = valid_history

            if len(valid_history) >= self.max_runs_per_hour:
                oldest = valid_history[0]
                retry_after = max(1, int(self.window_seconds - (now - oldest)))
                return True, retry_after

            return False, 0

    def record_execution(self, session_id: str) -> None:
        """Records an execution attempt for rate limit tracking."""
        now = time.time()
        with self._lock:
            self._execution_history[session_id].append(now)

    def reset(self) -> None:
        """Clears all execution limiter state (useful for tests)."""
        with self._lock:
            self._active_executions.clear()
            self._execution_history.clear()


candidate_execution_rate_limiter = CandidateExecutionRateLimiter()


class CandidateSubmissionRateLimiter(CandidateExecutionRateLimiter):
    """
    In-memory rate limiter and concurrency guard for candidate code submissions.
    Enforces:
    1. Single concurrency slot per candidate session for submission grading.
    2. Sliding-window rate limit (default 20 submissions per hour).
    Thread-safe via threading.Lock().
    """

    def __init__(
        self,
        max_runs_per_hour: int = 20,
        window_seconds: int = 3600,
    ):
        super().__init__(max_runs_per_hour=max_runs_per_hour, window_seconds=window_seconds)


candidate_submission_rate_limiter = CandidateSubmissionRateLimiter()


