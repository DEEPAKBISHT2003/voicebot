import os
from dotenv import load_dotenv

# Load .env file with override=False so runtime environment variables passed by caller take precedence
load_dotenv(override=False)


class BrowserConfig:
    """Core environment configurations for the Browser Service & Teams Bot."""

    # WebSocket endpoints
    BACKEND_WS_BASE: str = os.getenv("COPILOT_WS_BASE", os.getenv("BACKEND_WS_BASE", "ws://127.0.0.1:8000"))
    LOCAL_AUDIO_WS_BASE: str = os.getenv("LOCAL_AUDIO_WS_BASE", "ws://127.0.0.1:8000")

    # Shared namespace: when True, skip AudioProxy and connect directly to FastAPI via localhost:8000
    USE_SHARED_NAMESPACE: bool = os.getenv("USE_SHARED_NAMESPACE", "true").lower() == "true"

    # Bot Identity & Role
    BOT_DISPLAY_NAME: str = os.getenv("BOT_DISPLAY_NAME", "Mia - Appz Interviewer")
    BOT_ROLE: str = os.getenv("BOT_ROLE", "interviewer")

    # Browser Execution Settings
    BOT_HEADLESS: bool = os.getenv("BOT_HEADLESS", "true").lower() == "true"
    BOT_PREJOIN_TIMEOUT_MS: int = int(os.getenv("BOT_PREJOIN_TIMEOUT_MS", "75000"))

    # Audio & Join Timing / Buffering
    MIA_JOIN_ONLY: bool = os.getenv("MIA_JOIN_ONLY", "false").lower() == "true"
    MIA_INITIAL_BUFFER_MS: int = int(os.getenv("MIA_INITIAL_BUFFER_MS", "350"))
    MIA_RECOVERY_BUFFER_MS: int = int(os.getenv("MIA_RECOVERY_BUFFER_MS", "250"))

    # Proxy Host / Port (for legacy non-shared namespace relay)
    BACKEND_HOST: str = os.getenv("BACKEND_HOST", "backend-services")
    COPILOT_PORT: int = int(os.getenv("COPILOT_PORT", "8000"))

    # Automatic Disconnect Settings (When Bot is Alone in Meeting)
    ENABLE_AUTO_DISCONNECT_ALONE: bool = os.getenv("ENABLE_AUTO_DISCONNECT_ALONE", "true").lower() == "true"
    AUTO_DISCONNECT_ALONE_GRACE_SECONDS: float = float(os.getenv("AUTO_DISCONNECT_ALONE_GRACE_SECONDS", "30.0"))
    AUTO_DISCONNECT_CONSECUTIVE_EMPTY_OBSERVATIONS: int = int(os.getenv("AUTO_DISCONNECT_CONSECUTIVE_EMPTY_OBSERVATIONS", "3"))
    AUTO_DISCONNECT_RECENT_SPEECH_WINDOW_SECONDS: float = float(os.getenv("AUTO_DISCONNECT_RECENT_SPEECH_WINDOW_SECONDS", "15.0"))

    # Teams Lobby / Pre-join Waiting Timeout (Phase 1 Bounded Lobby)
    _raw_lobby_wait: float = float(os.getenv("MAX_LOBBY_WAIT_SECONDS", "300.0"))
    MAX_LOBBY_WAIT_SECONDS: float = _raw_lobby_wait if _raw_lobby_wait > 0 else 300.0

    # Browser Worker Pool Configurations (Phase 2)
    ENABLE_BROWSER_WORKER_POOL: bool = os.getenv("ENABLE_BROWSER_WORKER_POOL", "false").lower() == "true"
    BROWSER_MIN_WORKERS: int = int(os.getenv("BROWSER_MIN_WORKERS", "2"))
    BROWSER_MAX_WORKERS: int = int(os.getenv("BROWSER_MAX_WORKERS", "5"))
    BROWSER_MAX_SESSIONS_PER_WORKER: int = int(os.getenv("BROWSER_MAX_SESSIONS_PER_WORKER", "2"))
    BROWSER_WORKER_DRAIN_SESSIONS: int = int(os.getenv("BROWSER_WORKER_DRAIN_SESSIONS", "10"))
    BROWSER_WORKER_DRAIN_UPTIME_HOURS: float = float(os.getenv("BROWSER_WORKER_DRAIN_UPTIME_HOURS", "4.0"))
    BROWSER_WORKER_IDLE_TTL_SECONDS: float = float(os.getenv("BROWSER_WORKER_IDLE_TTL_SECONDS", "600.0"))
    BROWSER_POOL_QUEUE_CAPACITY: int = int(os.getenv("BROWSER_POOL_QUEUE_CAPACITY", "5"))
    BROWSER_POOL_QUEUE_TIMEOUT_SECONDS: float = float(os.getenv("BROWSER_POOL_QUEUE_TIMEOUT_SECONDS", "30.0"))
    BROWSER_WORKER_STARTUP_TIMEOUT_SECONDS: float = float(os.getenv("BROWSER_WORKER_STARTUP_TIMEOUT_SECONDS", "15.0"))
    BROWSER_WORKER_ALLOCATION_TIMEOUT_SECONDS: float = float(os.getenv("BROWSER_WORKER_ALLOCATION_TIMEOUT_SECONDS", "10.0"))
    BROWSER_WORKER_HEALTH_TIMEOUT_SECONDS: float = float(os.getenv("BROWSER_WORKER_HEALTH_TIMEOUT_SECONDS", "3.0"))
    BROWSER_SUPERVISOR_INTERVAL_SECONDS: float = float(os.getenv("BROWSER_SUPERVISOR_INTERVAL_SECONDS", "5.0"))

    @classmethod
    def get_ws_url(cls, session_id: str, bot_role: str | None = None) -> str:
        """Construct the target WebSocket URL based on bot_role ('interviewer' vs 'observer')."""
        role = (bot_role or cls.BOT_ROLE).lower()
        if role == "interviewer":
            return f"{cls.LOCAL_AUDIO_WS_BASE}/api/ws/interview/{session_id}"
        return f"{cls.LOCAL_AUDIO_WS_BASE}/api/ws/copilot/{session_id}?mode=audio_stream"


# Singleton instance
config = BrowserConfig()

# Expose module-level constants
BACKEND_WS_BASE = config.BACKEND_WS_BASE
LOCAL_AUDIO_WS_BASE = config.LOCAL_AUDIO_WS_BASE
USE_SHARED_NAMESPACE = config.USE_SHARED_NAMESPACE
BOT_DISPLAY_NAME = config.BOT_DISPLAY_NAME
BOT_ROLE = config.BOT_ROLE
BOT_HEADLESS = config.BOT_HEADLESS
BOT_PREJOIN_TIMEOUT_MS = config.BOT_PREJOIN_TIMEOUT_MS
MIA_JOIN_ONLY = config.MIA_JOIN_ONLY
MIA_INITIAL_BUFFER_MS = config.MIA_INITIAL_BUFFER_MS
MIA_RECOVERY_BUFFER_MS = config.MIA_RECOVERY_BUFFER_MS
BACKEND_HOST = config.BACKEND_HOST
COPILOT_PORT = config.COPILOT_PORT
ENABLE_AUTO_DISCONNECT_ALONE = config.ENABLE_AUTO_DISCONNECT_ALONE
AUTO_DISCONNECT_ALONE_GRACE_SECONDS = config.AUTO_DISCONNECT_ALONE_GRACE_SECONDS
AUTO_DISCONNECT_CONSECUTIVE_EMPTY_OBSERVATIONS = config.AUTO_DISCONNECT_CONSECUTIVE_EMPTY_OBSERVATIONS
AUTO_DISCONNECT_RECENT_SPEECH_WINDOW_SECONDS = config.AUTO_DISCONNECT_RECENT_SPEECH_WINDOW_SECONDS
MAX_LOBBY_WAIT_SECONDS = config.MAX_LOBBY_WAIT_SECONDS
ENABLE_BROWSER_WORKER_POOL = config.ENABLE_BROWSER_WORKER_POOL
BROWSER_MIN_WORKERS = config.BROWSER_MIN_WORKERS
BROWSER_MAX_WORKERS = config.BROWSER_MAX_WORKERS
BROWSER_MAX_SESSIONS_PER_WORKER = config.BROWSER_MAX_SESSIONS_PER_WORKER
BROWSER_WORKER_DRAIN_SESSIONS = config.BROWSER_WORKER_DRAIN_SESSIONS
BROWSER_WORKER_DRAIN_UPTIME_HOURS = config.BROWSER_WORKER_DRAIN_UPTIME_HOURS
BROWSER_WORKER_IDLE_TTL_SECONDS = config.BROWSER_WORKER_IDLE_TTL_SECONDS
BROWSER_POOL_QUEUE_CAPACITY = config.BROWSER_POOL_QUEUE_CAPACITY
BROWSER_POOL_QUEUE_TIMEOUT_SECONDS = config.BROWSER_POOL_QUEUE_TIMEOUT_SECONDS
BROWSER_WORKER_STARTUP_TIMEOUT_SECONDS = config.BROWSER_WORKER_STARTUP_TIMEOUT_SECONDS
BROWSER_WORKER_ALLOCATION_TIMEOUT_SECONDS = config.BROWSER_WORKER_ALLOCATION_TIMEOUT_SECONDS
BROWSER_WORKER_HEALTH_TIMEOUT_SECONDS = config.BROWSER_WORKER_HEALTH_TIMEOUT_SECONDS
BROWSER_SUPERVISOR_INTERVAL_SECONDS = config.BROWSER_SUPERVISOR_INTERVAL_SECONDS
