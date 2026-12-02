import os
import socket
from dotenv import load_dotenv

# Force load dotenv values
load_dotenv(override=True)

def get_local_ip() -> str:
    """Retrieve the primary local IP address of the laptop dynamically."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

class Settings:
    """Core environment configurations for Copilot Service."""
    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite://db.sqlite3")

    # CORS
    CORS_ALLOWED_ORIGINS: str = os.getenv("CORS_ALLOWED_ORIGINS", "*")

    # Storage
    DEFAULT_STORAGE_DIR: str = os.getenv("DEFAULT_STORAGE_DIR", "interviews")

    # DeepSeek / OpenAI
    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", os.getenv("GROQ_API_KEY", ""))
    DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-pro")
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    # Groq
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    GROQ_COPILOT_MODEL: str = os.getenv("GROQ_COPILOT_MODEL", "llama-3.1-8b-instant")

    # Optimization Flags
    ENABLE_DETERMINISTIC_ROLE_CLASSIFIER: bool = os.getenv("ENABLE_DETERMINISTIC_ROLE_CLASSIFIER", "true").lower() in ("true", "1", "yes")
    ENABLE_ROLE_CONFLICT_DETECTION: bool = os.getenv("ENABLE_ROLE_CONFLICT_DETECTION", "true").lower() in ("true", "1", "yes")
    ROLE_CONFLICT_AUTO_RESOLVE: bool = os.getenv("ROLE_CONFLICT_AUTO_RESOLVE", "true").lower() in ("true", "1", "yes")
    ROLE_CONFLICT_INT_SCORE_THRESHOLD: float = float(os.getenv("ROLE_CONFLICT_INT_SCORE_THRESHOLD", "3.0"))
    ROLE_CONFLICT_CAND_SCORE_THRESHOLD: float = float(os.getenv("ROLE_CONFLICT_CAND_SCORE_THRESHOLD", "3.0"))
    ENABLE_QA_FSM: bool = os.getenv("ENABLE_QA_FSM", "true").lower() in ("true", "1", "yes")
    QA_FSM_SILENCE_THRESHOLD: float = float(os.getenv("QA_FSM_SILENCE_THRESHOLD", "3.0"))

    # Phase 6 Incremental Provisional Follow-Up Generation Flags
    ENABLE_PROVISIONAL_SUGGESTIONS: bool = os.getenv("ENABLE_PROVISIONAL_SUGGESTIONS", "true").lower() in ("true", "1", "yes")
    PROVISIONAL_MIN_WORDS: int = int(os.getenv("PROVISIONAL_MIN_WORDS", "40"))
    PROVISIONAL_MIN_NEW_WORDS: int = int(os.getenv("PROVISIONAL_MIN_NEW_WORDS", "30"))
    PROVISIONAL_DEBOUNCE_SECONDS: float = float(os.getenv("PROVISIONAL_DEBOUNCE_SECONDS", "3.0"))
    PROVISIONAL_MAX_GENERATIONS_PER_ANSWER: int = int(os.getenv("PROVISIONAL_MAX_GENERATIONS_PER_ANSWER", "3"))
    PROVISIONAL_TIMEOUT_SECONDS: float = float(os.getenv("PROVISIONAL_TIMEOUT_SECONDS", "8.0"))
    ENABLE_UNIFIED_QA_WORKER_SHADOW: bool = os.getenv("ENABLE_UNIFIED_QA_WORKER_SHADOW", "true").lower() in ("true", "1", "yes")
    ENABLE_UNIFIED_QA_WORKER: bool = os.getenv("ENABLE_UNIFIED_QA_WORKER", "true").lower() in ("true", "1", "yes")
    ENABLE_LEGACY_FALLBACK: bool = os.getenv("ENABLE_LEGACY_FALLBACK", "true").lower() in ("true", "1", "yes")
    ENABLE_FINAL_EVAL_SHADOW: bool = os.getenv("ENABLE_FINAL_EVAL_SHADOW", "true").lower() in ("true", "1", "yes")
    ENABLE_OPTIMIZED_FINAL_EVAL: bool = os.getenv("ENABLE_OPTIMIZED_FINAL_EVAL", "true").lower() in ("true", "1", "yes")
    ENABLE_LEGACY_FINAL_EVAL_FALLBACK: bool = os.getenv("ENABLE_LEGACY_FINAL_EVAL_FALLBACK", "true").lower() in ("true", "1", "yes")
    FINAL_EVAL_OPTIMIZED_TIMEOUT: float = float(os.getenv("FINAL_EVAL_OPTIMIZED_TIMEOUT", "90.0"))
    FINAL_EVAL_LEGACY_TIMEOUT: float = float(os.getenv("FINAL_EVAL_LEGACY_TIMEOUT", "120.0"))

    # Technical Coding Round Isolated Code Execution (Piston)
    PISTON_BASE_URL: str = os.getenv("PISTON_BASE_URL", "http://127.0.0.1:2000/api/v2")
    PISTON_REQUEST_TIMEOUT: float = float(os.getenv("PISTON_REQUEST_TIMEOUT", "15.0"))
    PISTON_EXECUTION_ENABLED: bool = os.getenv("PISTON_EXECUTION_ENABLED", "true").lower() in ("true", "1", "yes")
    PISTON_PYTHON_VERSION: str = os.getenv("PISTON_PYTHON_VERSION", "*")
    PISTON_JAVASCRIPT_VERSION: str = os.getenv("PISTON_JAVASCRIPT_VERSION", "*")
    PISTON_RUN_TIMEOUT: int = int(os.getenv("PISTON_RUN_TIMEOUT", "5000"))
    PISTON_RUN_CPU_TIME: int = int(os.getenv("PISTON_RUN_CPU_TIME", "2000"))
    PISTON_COMPILE_TIMEOUT: int = int(os.getenv("PISTON_COMPILE_TIMEOUT", "10000"))
    PISTON_COMPILE_CPU_TIME: int = int(os.getenv("PISTON_COMPILE_CPU_TIME", "10000"))
    PISTON_RUN_MEMORY_LIMIT: int = int(os.getenv("PISTON_RUN_MEMORY_LIMIT", "134217728"))
    PISTON_COMPILE_MEMORY_LIMIT: int = int(os.getenv("PISTON_COMPILE_MEMORY_LIMIT", "268435456"))

    # Technical Coding Round Qualitative AI Evaluation & Stale Sweeper
    TECHNICAL_EVALUATION_TIMEOUT_SECONDS: float = float(os.getenv("TECHNICAL_EVALUATION_TIMEOUT_SECONDS", "90.0"))
    STALE_EVALUATION_TIMEOUT_SECONDS: float = float(os.getenv("STALE_EVALUATION_TIMEOUT_SECONDS", "90.0"))
    MAX_EVALUATION_RETRIES: int = int(os.getenv("MAX_EVALUATION_RETRIES", "3"))
    EVALUATION_RETRY_BACKOFF_SECONDS: float = float(os.getenv("EVALUATION_RETRY_BACKOFF_SECONDS", "60.0"))
    EVALUATION_SWEEPER_INTERVAL_SECONDS: float = float(os.getenv("EVALUATION_SWEEPER_INTERVAL_SECONDS", "60.0"))

    @classmethod
    def validate(cls) -> None:
        pass


from services.copilot.src.core.pricing import (
    ModelPricing,
    DEFAULT_MODEL_PRICING,
    get_model_pricing,
)
