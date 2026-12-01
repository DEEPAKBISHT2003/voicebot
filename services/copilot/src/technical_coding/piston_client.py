import os
import time
from typing import Optional, Dict, Any, List
import httpx
from loguru import logger

from services.copilot.src.technical_coding.constants import ProgrammingLanguage
from services.copilot.src.technical_coding.execution_schemas import (
    CodeExecutionResult,
    MAX_OUTPUT_BYTES,
)

# Execution Sandbox Resource Limits & Targets
DEFAULT_RUN_TIMEOUT_MS = 5000          # 5,000 ms (5.0s) wall-clock limit
DEFAULT_RUN_CPU_TIME_MS = 2000         # 2,000 ms (2.0s) CPU time limit
DEFAULT_RUN_MEMORY_LIMIT = 134217728   # 128 MB (134,217,728 bytes)
DEFAULT_COMPILE_TIMEOUT_MS = 10000     # 10,000 ms (10.0s) compile wall-clock limit
DEFAULT_COMPILE_CPU_TIME_MS = 10000    # 10,000 ms (10.0s) compile CPU time limit
DEFAULT_COMPILE_MEMORY_LIMIT = 268435456 # 256 MB (268,435,456 bytes)
DEFAULT_HTTP_TIMEOUT = 15.0            # 15.0s client timeout (higher than sandbox limits for response delivery)

# Default Runtime Version Selectors ("*" selects latest installed runtime in Piston)
DEFAULT_PYTHON_VERSION = "*"
DEFAULT_JAVASCRIPT_VERSION = "*"
DEFAULT_JAVA_VERSION = "*"
DEFAULT_CSHARP_VERSION = "*"
DEFAULT_TYPESCRIPT_VERSION = "*"


class PistonClient:
    """
    Asynchronous HTTP client adapter for self-hosted Piston execution engines.
    Communicates via Piston API v2 (GET /api/v2/runtimes, POST /api/v2/execute).
    
    Guarantees:
    - Never executes candidate code in FastAPI or local OS subprocesses.
    - Strictly isolates execution inside Piston sandbox (Linux namespaces, cgroups v2, unshare jail).
    - Enforces execution limits (CPU 2s, Wall 5s, Memory 128MB, Output 32KB).
    - Never logs candidate source code, stdin, or API secrets.
    - Cleanly distinguishes provider/network gateway timeouts from sandbox process timeouts.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        run_timeout_ms: Optional[int] = None,
        run_cpu_time_ms: Optional[int] = None,
        run_memory_limit_bytes: Optional[int] = None,
        compile_timeout_ms: Optional[int] = None,
        compile_cpu_time_ms: Optional[int] = None,
        compile_memory_limit_bytes: Optional[int] = None,
        python_version: Optional[str] = None,
        javascript_version: Optional[str] = None,
        java_version: Optional[str] = None,
        csharp_version: Optional[str] = None,
        typescript_version: Optional[str] = None,
    ):
        raw_url = base_url or os.getenv("PISTON_BASE_URL", "http://127.0.0.1:2000/api/v2")
        self.base_url = raw_url.strip().rstrip("/")
        self.timeout = float(timeout or os.getenv("PISTON_REQUEST_TIMEOUT", str(DEFAULT_HTTP_TIMEOUT)))
        self.run_timeout_ms = int(run_timeout_ms if run_timeout_ms is not None else os.getenv("PISTON_RUN_TIMEOUT", str(DEFAULT_RUN_TIMEOUT_MS)))
        self.run_cpu_time_ms = int(run_cpu_time_ms if run_cpu_time_ms is not None else os.getenv("PISTON_RUN_CPU_TIME", str(DEFAULT_RUN_CPU_TIME_MS)))
        self.run_memory_limit_bytes = int(run_memory_limit_bytes if run_memory_limit_bytes is not None else os.getenv("PISTON_RUN_MEMORY_LIMIT", str(DEFAULT_RUN_MEMORY_LIMIT)))
        self.compile_timeout_ms = int(compile_timeout_ms if compile_timeout_ms is not None else os.getenv("PISTON_COMPILE_TIMEOUT", str(DEFAULT_COMPILE_TIMEOUT_MS)))
        self.compile_cpu_time_ms = int(compile_cpu_time_ms if compile_cpu_time_ms is not None else os.getenv("PISTON_COMPILE_CPU_TIME", str(DEFAULT_COMPILE_CPU_TIME_MS)))
        self.compile_memory_limit_bytes = int(compile_memory_limit_bytes if compile_memory_limit_bytes is not None else os.getenv("PISTON_COMPILE_MEMORY_LIMIT", str(DEFAULT_COMPILE_MEMORY_LIMIT)))
        self.python_version = python_version or os.getenv("PISTON_PYTHON_VERSION", DEFAULT_PYTHON_VERSION)
        self.javascript_version = javascript_version or os.getenv("PISTON_JAVASCRIPT_VERSION", DEFAULT_JAVASCRIPT_VERSION)
        self.java_version = java_version or os.getenv("PISTON_JAVA_VERSION", DEFAULT_JAVA_VERSION)
        self.csharp_version = csharp_version or os.getenv("PISTON_CSHARP_VERSION", DEFAULT_CSHARP_VERSION)
        self.typescript_version = typescript_version or os.getenv("PISTON_TYPESCRIPT_VERSION", DEFAULT_TYPESCRIPT_VERSION)

    @property
    def is_configured(self) -> bool:
        """Indicates whether a Piston execution endpoint is configured."""
        return bool(self.base_url)

    def _get_target_language_and_version(self, language: str) -> tuple[Optional[str], Optional[str], str]:
        """
        Maps canonical programming language to Piston runtime identifier, version, and filename.
        Returns: (piston_language_name, version_selector, entrypoint_filename)
        """
        clean = (language or "").lower().strip()
        if clean == ProgrammingLanguage.PYTHON.value:
            return "python", self.python_version, "solution.py"
        if clean == ProgrammingLanguage.JAVASCRIPT.value:
            return "javascript", self.javascript_version, "solution.js"
        if clean == ProgrammingLanguage.JAVA.value:
            return "java-compiled", self.java_version, "Main.java"
        if clean == ProgrammingLanguage.CSHARP.value:
            return "csharp", self.csharp_version, "Program.cs"
        if clean == ProgrammingLanguage.TYPESCRIPT.value:
            return "typescript", self.typescript_version, "solution.ts"
        return None, None, "solution.txt"

    def _truncate_output(self, text: Optional[str]) -> Optional[str]:
        """Safely truncates output to prevent payload bloat or memory exhaustion."""
        if not text:
            return None
        if len(text) > MAX_OUTPUT_BYTES:
            return text[:MAX_OUTPUT_BYTES] + "\n[Output truncated at 32 KB limit]"
        return text

    def normalize_piston_status(
        self,
        compile_stage: Optional[Dict[str, Any]],
        run_stage: Optional[Dict[str, Any]],
    ) -> tuple[str, Optional[str], Optional[int]]:
        """
        Maps Piston compile and run stage results to standardized application status.
        Handles two-letter Piston status codes:
        - TO: Timeout (TIME_LIMIT_EXCEEDED)
        - RE: Runtime error (RUNTIME_ERROR)
        - OL: Stdout length exceeded (OUTPUT_LIMIT_EXCEEDED)
        - EL: Stderr length exceeded (OUTPUT_LIMIT_EXCEEDED)
        - XX: Internal error (INTERNAL_ERROR)
        - SG: Signal termination (distinguished from timeout; conservative runtime/resource status)
        
        Returns: (normalized_status, user_friendly_message, exit_code)
        """
        # 1. Compilation Stage Verification (when present and failed)
        if compile_stage and isinstance(compile_stage, dict):
            compile_code = compile_stage.get("code")
            compile_status = compile_stage.get("status")
            compile_msg = compile_stage.get("message")
            if compile_code is not None and compile_code != 0:
                msg = compile_msg or "Compilation or syntax error occurred during the build stage."
                return "COMPILATION_ERROR", msg, compile_code
            if compile_status == "TO":
                return "TIME_LIMIT_EXCEEDED", "Compilation timed out.", compile_code

        # 2. Run Stage Verification
        if not run_stage or not isinstance(run_stage, dict):
            return "INTERNAL_ERROR", "Malformed execution response: missing run stage.", None

        stage_status = run_stage.get("status")
        stage_signal = run_stage.get("signal")
        stage_code = run_stage.get("code")
        stage_msg = run_stage.get("message")

        # Two-letter status code evaluation
        if stage_status == "TO":
            timeout_sec = self.run_timeout_ms // 1000
            msg = stage_msg or f"Time Limit Exceeded: Your program exceeded the {timeout_sec}s execution limit."
            return "TIME_LIMIT_EXCEEDED", msg, stage_code

        if stage_status == "OL":
            msg = stage_msg or "Output Limit Exceeded: Standard output exceeded the maximum allowed length."
            return "OUTPUT_LIMIT_EXCEEDED", msg, stage_code

        if stage_status == "EL":
            msg = stage_msg or "Output Limit Exceeded: Standard error output exceeded the maximum allowed length."
            return "OUTPUT_LIMIT_EXCEEDED", msg, stage_code

        if stage_status == "RE":
            msg = stage_msg or "Runtime Error: An unhandled exception occurred during program execution."
            return "RUNTIME_ERROR", msg, stage_code

        if stage_status == "XX":
            msg = stage_msg or "Sandbox Internal Error: An unexpected execution engine failure occurred."
            return "INTERNAL_ERROR", msg, stage_code

        if stage_status == "SG" or stage_signal:
            # Distinguish signal termination from timeout; do not automatically assume memory exhaustion
            if stage_signal in ("SIGSEGV", "SIGFPE", "SIGBUS", "SIGILL"):
                msg = f"Runtime Error: Process terminated abnormally by signal {stage_signal}."
                return "RUNTIME_ERROR", msg, stage_code
            elif stage_signal == "SIGKILL":
                # Process terminated forcefully by supervisor
                msg = stage_msg or f"Process terminated by signal {stage_signal} (resource boundary or termination)."
                return "RUNTIME_ERROR", msg, stage_code
            else:
                msg = stage_msg or f"Process terminated by signal {stage_signal or 'unknown'}."
                return "RUNTIME_ERROR", msg, stage_code

        # Clean Exit vs Non-Zero Exit Code
        if stage_code is not None and stage_code != 0:
            msg = stage_msg or f"Process exited with non-zero exit code ({stage_code})."
            return "RUNTIME_ERROR", msg, stage_code

        # Successful Execution
        return "ACCEPTED", None, 0

    async def get_runtimes(self) -> List[Dict[str, Any]]:
        """
        Retrieves available language runtimes from Piston GET /api/v2/runtimes.
        Returns list of runtime dicts: [{"language": "python", "version": "3.10.0", "aliases": ["py"]}, ...]
        """
        if not self.is_configured:
            return []
        
        endpoint = f"{self.base_url}/runtimes"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.get(endpoint)
                if resp.status_code == 200:
                    return resp.json()
                logger.warning(f"[PistonClient] GET /runtimes returned status {resp.status_code}")
                return []
        except Exception as e:
            logger.warning(f"[PistonClient] Failed to query Piston runtimes: {e}")
            return []

    async def execute_code(
        self,
        language: str,
        source_code: str,
        stdin: Optional[str] = "",
        request_id: Optional[str] = None,
    ) -> CodeExecutionResult:
        """
        Submits candidate code to the remote Piston sandbox synchronously via POST /api/v2/execute.
        Enforces execution limits:
        - run_timeout: 5000ms
        - run_cpu_time: 2000ms
        - run_memory_limit: 134217728 bytes (128 MB)
        
        Never logs candidate source code, stdin, or API secrets.
        """
        req_ref = request_id or "exec"

        # 1. Configuration check
        if not self.is_configured:
            logger.warning(f"[PistonClient] Execution unavailable: PISTON_BASE_URL is not configured (req={req_ref})")
            return CodeExecutionResult(
                status="SERVICE_UNAVAILABLE",
                message="Code execution engine is not currently configured or available. Please contact your administrator.",
            )

        # 2. Language & Version resolution
        piston_lang, piston_ver, filename = self._get_target_language_and_version(language)
        if not piston_lang:
            logger.warning(f"[PistonClient] Unsupported language requested: '{language}' (req={req_ref})")
            return CodeExecutionResult(
                status="INTERNAL_ERROR",
                message=f"Unsupported execution runtime for language '{language}'.",
            )

        # 3. Request Payload according to official Piston API v2 spec
        payload = {
            "language": piston_lang,
            "version": piston_ver,
            "files": [
                {
                    "name": filename,
                    "content": source_code,
                }
            ],
            "stdin": stdin or "",
            "run_timeout": self.run_timeout_ms,
            "run_cpu_time": self.run_cpu_time_ms,
            "run_memory_limit": self.run_memory_limit_bytes,
            "compile_timeout": self.compile_timeout_ms,
            "compile_cpu_time": self.compile_cpu_time_ms,
            "compile_memory_limit": self.compile_memory_limit_bytes,
        }

        endpoint = f"{self.base_url}/execute"
        start_t = time.perf_counter()

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(endpoint, json=payload, headers={"Content-Type": "application/json"})

            duration = round(time.perf_counter() - start_t, 3)

            # Handle 400 Bad Request (e.g. language/version not installed)
            if resp.status_code == 400:
                try:
                    err_data = resp.json()
                    err_msg = err_data.get("message", "Invalid execution request or runtime not installed.")
                except Exception:
                    err_msg = "Execution request rejected by sandbox engine."
                logger.warning(f"[PistonClient] Request rejected (400): {err_msg} (req={req_ref})")
                return CodeExecutionResult(
                    status="INTERNAL_ERROR",
                    message=f"Runtime error: {err_msg}",
                    execution_time=duration,
                )

            # Handle 429 Rate Limit / Concurrency Exceeded
            if resp.status_code == 429:
                logger.warning(f"[PistonClient] Sandbox concurrency limit exceeded (req={req_ref}, status=429)")
                return CodeExecutionResult(
                    status="SERVICE_UNAVAILABLE",
                    message="Execution sandbox is currently under heavy load. Please try again shortly.",
                    execution_time=duration,
                )

            # Handle other HTTP errors
            if resp.status_code not in (200, 201):
                logger.error(f"[PistonClient] Provider returned unexpected status {resp.status_code} (req={req_ref})")
                return CodeExecutionResult(
                    status="SERVICE_UNAVAILABLE",
                    message="Execution sandbox returned an unexpected response. Please try again later.",
                    execution_time=duration,
                )

            # 4. Parse Response JSON
            try:
                data = resp.json()
            except Exception as je:
                logger.error(f"[PistonClient] Failed to parse JSON response: {je} (req={req_ref})")
                return CodeExecutionResult(
                    status="INTERNAL_ERROR",
                    message="Invalid JSON response received from execution engine.",
                    execution_time=duration,
                )

            compile_stage = data.get("compile")
            run_stage = data.get("run")

            normalized_status, user_msg, exit_code = self.normalize_piston_status(compile_stage, run_stage)

            # Extract output streams with truncation
            stdout = None
            stderr = None
            compile_output = None

            if compile_stage and isinstance(compile_stage, dict):
                compile_output = self._truncate_output(
                    compile_stage.get("output") or compile_stage.get("stderr") or compile_stage.get("stdout")
                )

            if run_stage and isinstance(run_stage, dict):
                stdout = self._truncate_output(run_stage.get("stdout"))
                stderr = self._truncate_output(run_stage.get("stderr"))
                if not stdout and not stderr and run_stage.get("output"):
                    stdout = self._truncate_output(run_stage.get("output"))

            logger.info(
                f"[PistonClient] Code execution completed: req={req_ref} lang={language} "
                f"status={normalized_status} exit_code={exit_code} duration={duration}s"
            )

            return CodeExecutionResult(
                status=normalized_status,
                stdout=stdout,
                stderr=stderr,
                compile_output=compile_output,
                execution_time=duration,
                memory_used=None,  # Piston standard v2 does not return peak RSS memory
                exit_code=exit_code,
                message=user_msg,
            )

        except httpx.TimeoutException:
            # Important: Never classify an execution as a sandbox timeout merely because the HTTP request timed out.
            duration = round(time.perf_counter() - start_t, 3)
            logger.warning(f"[PistonClient] HTTP gateway request timed out after {self.timeout}s (req={req_ref})")
            return CodeExecutionResult(
                status="SERVICE_UNAVAILABLE",
                message=f"Execution service did not respond within {self.timeout}s (HTTP gateway timeout). Sandbox is unavailable or under heavy load.",
                execution_time=duration,
            )
        except httpx.ConnectError as ce:
            logger.warning(f"[PistonClient] Connection to execution sandbox failed: {ce} (req={req_ref})")
            return CodeExecutionResult(
                status="SERVICE_UNAVAILABLE",
                message="Execution sandbox is currently unreachable. Please verify that the Piston container is running.",
            )
        except Exception as e:
            logger.error(f"[PistonClient] Unexpected error during code execution: {type(e).__name__} (req={req_ref})")
            return CodeExecutionResult(
                status="INTERNAL_ERROR",
                message="An unexpected error occurred while executing candidate code.",
            )


# Global singleton instance for application use
piston_client = PistonClient()

