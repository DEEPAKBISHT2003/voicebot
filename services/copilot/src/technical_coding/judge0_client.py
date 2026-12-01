import os
import time
from typing import Optional, Dict, Any
from urllib.parse import urlparse
import httpx
from loguru import logger

from services.copilot.src.technical_coding.constants import ProgrammingLanguage
from services.copilot.src.technical_coding.execution_schemas import (
    CodeExecutionResult,
    MAX_OUTPUT_BYTES,
)

# Execution Sandbox Resource Limits
DEFAULT_CPU_TIME_LIMIT = 2.0       # 2 seconds
DEFAULT_WALL_TIME_LIMIT = 5.0      # 5 seconds
DEFAULT_MEMORY_LIMIT = 128000      # 128 MB (128,000 KB)
DEFAULT_REQUEST_TIMEOUT = 10.0     # 10 seconds HTTP client timeout

# Standard Judge0 Language IDs
DEFAULT_PYTHON_LANG_ID = 71        # Python (3.8.1 / 3.10)
DEFAULT_JAVASCRIPT_LANG_ID = 63    # JavaScript (Node.js)


class Judge0Client:
    """
    HTTP client adapter for Judge0-compatible code execution engines.
    Ensures safe remote sandbox execution without exposing infrastructure credentials,
    logging candidate source code, or invoking local subprocesses.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: Optional[float] = None,
        python_lang_id: Optional[int] = None,
        javascript_lang_id: Optional[int] = None,
    ):
        self.base_url = (base_url or os.getenv("JUDGE0_BASE_URL", "")).strip().rstrip("/")
        self.api_key = (api_key or os.getenv("JUDGE0_API_KEY", "")).strip()
        self.timeout = float(timeout or os.getenv("JUDGE0_REQUEST_TIMEOUT", str(DEFAULT_REQUEST_TIMEOUT)))
        self.python_lang_id = int(python_lang_id or os.getenv("JUDGE0_PYTHON_LANGUAGE_ID", str(DEFAULT_PYTHON_LANG_ID)))
        self.javascript_lang_id = int(javascript_lang_id or os.getenv("JUDGE0_JAVASCRIPT_LANGUAGE_ID", str(DEFAULT_JAVASCRIPT_LANG_ID)))

    @property
    def is_configured(self) -> bool:
        """Indicates whether an external Judge0 execution endpoint is configured."""
        return bool(self.base_url)

    def get_language_id(self, language: str) -> Optional[int]:
        """Maps canonical programming language to the configured Judge0 language ID."""
        clean = (language or "").lower().strip()
        if clean == ProgrammingLanguage.PYTHON.value:
            return self.python_lang_id
        if clean == ProgrammingLanguage.JAVASCRIPT.value:
            return self.javascript_lang_id
        return None

    def _build_headers(self) -> Dict[str, str]:
        """Constructs secure HTTP request headers without exposing keys in logs."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            if "rapidapi.com" in self.base_url.lower():
                headers["X-RapidAPI-Key"] = self.api_key
                parsed = urlparse(self.base_url)
                if parsed.netloc:
                    headers["X-RapidAPI-Host"] = parsed.netloc
            else:
                headers["X-Auth-Token"] = self.api_key
        return headers

    def _truncate_output(self, text: Optional[str]) -> Optional[str]:
        """Safely truncates output to prevent payload bloat or memory exhaustion."""
        if not text:
            return None
        if len(text) > MAX_OUTPUT_BYTES:
            return text[:MAX_OUTPUT_BYTES] + "\n[Output truncated at 32KB limit]"
        return text

    def normalize_judge0_status(self, status_id: int, description: str) -> str:
        """
        Maps Judge0 numeric status IDs to standardized application statuses.
        Status IDs:
        1: In Queue, 2: Processing
        3: Accepted, 4: Wrong Answer (treated as Accepted for run command)
        5: Time Limit Exceeded
        6: Compilation Error
        7-12: Runtime Error (SIGSEGV, SIGXFSZ, SIGFPE, SIGABRT, NZEC, Other)
        13-14: Internal Error, Exec Format Error
        """
        if status_id in (3, 4):
            return "ACCEPTED"
        elif status_id == 5:
            return "TIME_LIMIT_EXCEEDED"
        elif status_id == 6:
            return "COMPILATION_ERROR"
        elif 7 <= status_id <= 12:
            return "RUNTIME_ERROR"
        elif status_id in (13, 14):
            return "INTERNAL_ERROR"
        elif status_id in (1, 2):
            return "PROCESSING"
        return "RUNTIME_ERROR"

    async def execute_code(
        self,
        language: str,
        source_code: str,
        stdin: Optional[str] = "",
        request_id: Optional[str] = None,
    ) -> CodeExecutionResult:
        """
        Submits candidate code to the remote Judge0 sandbox synchronously.
        Enforces execution limits (CPU 2s, Wall 5s, Memory 128MB).
        Never logs source code, stdin, or API keys.
        """
        req_ref = request_id or "exec"

        # 1. Verification of sandbox configuration
        if not self.is_configured:
            logger.warning(f"[Judge0Client] Execution unavailable: JUDGE0_BASE_URL is not configured (req={req_ref})")
            return CodeExecutionResult(
                status="SERVICE_UNAVAILABLE",
                message="Code execution engine is not currently configured or available. Please contact your administrator.",
            )

        # 2. Language ID resolution
        lang_id = self.get_language_id(language)
        if not lang_id:
            logger.warning(f"[Judge0Client] Unsupported language requested: '{language}' (req={req_ref})")
            return CodeExecutionResult(
                status="INTERNAL_ERROR",
                message=f"Unsupported execution runtime for language '{language}'.",
            )

        # 3. Payload preparation
        payload = {
            "source_code": source_code,
            "language_id": lang_id,
            "stdin": stdin or "",
            "cpu_time_limit": DEFAULT_CPU_TIME_LIMIT,
            "wall_time_limit": DEFAULT_WALL_TIME_LIMIT,
            "memory_limit": DEFAULT_MEMORY_LIMIT,
            "max_file_size": 1024,
        }

        endpoint = f"{self.base_url}/submissions?base64_encoded=false&wait=true"
        headers = self._build_headers()
        start_t = time.perf_counter()

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(endpoint, json=payload, headers=headers)

            duration = round(time.perf_counter() - start_t, 3)

            if resp.status_code == 429:
                logger.warning(f"[Judge0Client] Provider rate limit exceeded (req={req_ref}, status=429)")
                return CodeExecutionResult(
                    status="SERVICE_UNAVAILABLE",
                    message="Execution sandbox is currently under heavy load. Please try again shortly.",
                )

            if resp.status_code not in (200, 201):
                logger.error(f"[Judge0Client] Provider returned unexpected status {resp.status_code} (req={req_ref})")
                return CodeExecutionResult(
                    status="SERVICE_UNAVAILABLE",
                    message="Execution sandbox returned an unexpected response. Please try again later.",
                )

            data = resp.json()
            raw_status = data.get("status", {})
            status_id = raw_status.get("id", 0)
            status_desc = raw_status.get("description", "Unknown")

            normalized_status = self.normalize_judge0_status(status_id, status_desc)

            stdout = self._truncate_output(data.get("stdout"))
            stderr = self._truncate_output(data.get("stderr"))
            compile_output = self._truncate_output(data.get("compile_output"))
            exec_time = float(data.get("time")) if data.get("time") is not None else None
            mem_used = int(data.get("memory")) if data.get("memory") is not None else None
            exit_code = data.get("exit_code")

            logger.info(
                f"[Judge0Client] Code execution completed: req={req_ref} lang={language} "
                f"status={normalized_status} (id={status_id}) duration={duration}s"
            )

            # Build user-friendly message for edge status
            msg = None
            if normalized_status == "TIME_LIMIT_EXCEEDED":
                msg = f"Time Limit Exceeded: Your program exceeded the {DEFAULT_WALL_TIME_LIMIT}s wall-clock limit."
            elif normalized_status == "MEMORY_LIMIT_EXCEEDED":
                msg = f"Memory Limit Exceeded: Your program exceeded the {DEFAULT_MEMORY_LIMIT // 1000}MB memory limit."
            elif normalized_status == "COMPILATION_ERROR":
                msg = "Compilation or syntax error occurred during execution."

            return CodeExecutionResult(
                status=normalized_status,
                stdout=stdout,
                stderr=stderr,
                compile_output=compile_output,
                execution_time=exec_time,
                memory_used=mem_used,
                exit_code=exit_code,
                message=msg,
            )

        except httpx.TimeoutException:
            logger.warning(f"[Judge0Client] HTTP request timed out after {self.timeout}s (req={req_ref})")
            return CodeExecutionResult(
                status="TIME_LIMIT_EXCEEDED",
                message=f"Execution timed out: The sandbox did not respond within {self.timeout} seconds.",
            )
        except httpx.ConnectError as ce:
            logger.warning(f"[Judge0Client] Connection to execution sandbox failed: {ce} (req={req_ref})")
            return CodeExecutionResult(
                status="SERVICE_UNAVAILABLE",
                message="Execution sandbox is currently unreachable. Please try again later.",
            )
        except Exception as e:
            logger.error(f"[Judge0Client] Unexpected error during code execution: {type(e).__name__} (req={req_ref})")
            return CodeExecutionResult(
                status="INTERNAL_ERROR",
                message="An unexpected error occurred while executing candidate code.",
            )

