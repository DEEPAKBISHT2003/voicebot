import uuid
import secrets
import hashlib
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, AsyncMock, patch
import pytest
from fastapi import HTTPException
import httpx

from services.copilot.src.technical_coding.constants import TechnicalSessionStatus
from services.copilot.src.technical_coding.execution_schemas import (
    CandidateCodeExecutionRequest,
    CodeExecutionResult,
    MAX_SOURCE_CODE_BYTES,
    MAX_STDIN_BYTES,
    MAX_OUTPUT_BYTES,
)
from services.copilot.src.technical_coding.piston_client import PistonClient
from services.copilot.src.technical_coding.execution_service import TechnicalExecutionService
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.rate_limiter import (
    CandidateExecutionRateLimiter,
    candidate_execution_rate_limiter,
)


def run_async(coro):
    """Synchronous coroutine runner for unit tests with async mocks."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


def make_mock_http_client(resp=None, side_effect=None):
    """Creates a mock httpx.AsyncClient context manager."""
    client_mock = AsyncMock()
    client_mock.__aenter__.return_value = client_mock
    if side_effect:
        client_mock.post.side_effect = side_effect
        client_mock.get.side_effect = side_effect
    elif resp:
        client_mock.post.return_value = resp
        client_mock.get.return_value = resp
    return client_mock


# Fixture: valid session authorization mock
def mock_valid_auth(session_id: str = "sess-123"):
    return {
        "valid": True,
        "status": TechnicalSessionStatus.IN_PROGRESS.value,
        "session_id": session_id,
        "candidate_name": "Alan Turing",
        "languages": ["python", "javascript"],
        "question": {
            "id": "q-123",
            "title": "Sample Problem",
            "description": "Solve this problem",
            "supported_languages": ["python", "javascript"],
        },
    }


# 1. Valid Python execution request via Piston
def test_01_valid_python_execution_request():
    """Verify that a valid Python execution request dispatches to Piston POST /api/v2/execute and returns normalized ACCEPTED result."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    service = TechnicalExecutionService(execution_client=client)

    candidate_execution_rate_limiter.reset()

    req = CandidateCodeExecutionRequest(
        token=secrets.token_urlsafe(32),
        language="python",
        source_code="print('Hello World')",
        stdin="",
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "language": "python",
        "version": "3.10.0",
        "run": {
            "stdout": "Hello World\n",
            "stderr": "",
            "output": "Hello World\n",
            "code": 0,
            "signal": None,
            "status": None,
        },
    }

    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_auth:
        mock_auth.return_value = mock_valid_auth()

        with patch("httpx.AsyncClient", return_value=mock_http_client):
            result = run_async(service.execute_code(req, client_ip="127.0.0.1"))

            assert result.status == "ACCEPTED"
            assert result.stdout == "Hello World\n"
            assert result.exit_code == 0
            assert result.execution_time is not None

            # Verify request payload format according to Piston API v2
            call_kwargs = mock_http_client.post.call_args[1]
            json_payload = call_kwargs["json"]
            assert json_payload["language"] == "python"
            assert json_payload["files"][0]["name"] == "solution.py"
            assert json_payload["files"][0]["content"] == "print('Hello World')"
            assert json_payload["run_timeout"] == 5000
            assert json_payload["run_cpu_time"] == 2000
            assert json_payload["run_memory_limit"] == 134217728


# 2. Valid JavaScript execution request via Piston
def test_02_valid_javascript_execution_request():
    """Verify that a valid JavaScript execution request dispatches to Piston with JS runtime."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    service = TechnicalExecutionService(execution_client=client)

    candidate_execution_rate_limiter.reset()

    req = CandidateCodeExecutionRequest(
        token=secrets.token_urlsafe(32),
        language="javascript",
        source_code="console.log('JS execution');",
        stdin="test-stdin",
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "language": "javascript",
        "version": "18.15.0",
        "run": {
            "stdout": "JS execution\n",
            "stderr": "",
            "code": 0,
            "signal": None,
            "status": None,
        },
    }

    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_auth:
        mock_auth.return_value = mock_valid_auth()

        with patch("httpx.AsyncClient", return_value=mock_http_client):
            result = run_async(service.execute_code(req, client_ip="127.0.0.1"))

            assert result.status == "ACCEPTED"
            assert result.stdout == "JS execution\n"
            call_kwargs = mock_http_client.post.call_args[1]
            assert call_kwargs["json"]["language"] == "javascript"
            assert call_kwargs["json"]["stdin"] == "test-stdin"
            assert call_kwargs["json"]["files"][0]["name"] == "solution.js"


# 3. Standard input properly passed
def test_03_standard_input_passed():
    """Verify that stdin string is correctly forwarded to Piston payload."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "run": {
            "stdout": "Received: 42\n",
            "stderr": "",
            "code": 0,
        }
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "import sys; print(f'Received: {sys.stdin.read()}')", stdin="42"))
        assert res.status == "ACCEPTED"
        assert "Received: 42" in res.stdout
        payload = mock_http_client.post.call_args[1]["json"]
        assert payload["stdin"] == "42"


# 4. Runtime error normalized
def test_04_runtime_error_normalized():
    """Verify that Piston RE status or non-zero exit code maps to RUNTIME_ERROR."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "run": {
            "stdout": "",
            "stderr": "ZeroDivisionError: division by zero\n",
            "code": 1,
            "signal": None,
            "status": "RE",
        }
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "print(1/0)"))
        assert res.status == "RUNTIME_ERROR"
        assert "ZeroDivisionError" in res.stderr
        assert res.exit_code == 1


# 5. Compilation error normalized
def test_05_compilation_error_normalized():
    """Verify that a failed compile stage maps to COMPILATION_ERROR."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "compile": {
            "output": "SyntaxError: invalid syntax",
            "code": 1,
            "status": "RE",
        },
        "run": {
            "stdout": "",
            "stderr": "",
            "code": None,
        }
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "def invalid"))
        assert res.status == "COMPILATION_ERROR"
        assert "SyntaxError" in res.compile_output
        assert res.exit_code == 1


# 6. Timeout status normalized
def test_06_timeout_status_normalized():
    """Verify that Piston TO status maps to TIME_LIMIT_EXCEEDED."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2", run_timeout_ms=5000)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "run": {
            "stdout": "",
            "stderr": "",
            "code": None,
            "signal": "SIGKILL",
            "status": "TO",
            "message": "Time limit exceeded",
        }
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "while True: pass"))
        assert res.status == "TIME_LIMIT_EXCEEDED"
        assert "time limit exceeded" in res.message.lower()


# 7. Signal termination handled (SG)
def test_07_signal_termination_handled():
    """Verify that signal terminations (SIGSEGV) map to RUNTIME_ERROR without assuming OOM."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "run": {
            "stdout": "",
            "stderr": "Segmentation fault",
            "code": None,
            "signal": "SIGSEGV",
            "status": "SG",
        }
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "test"))
        assert res.status == "RUNTIME_ERROR"
        assert "SIGSEGV" in res.message


# 8. Output limit exceeded (OL / EL)
def test_08_output_limit_exceeded():
    """Verify that Piston OL (stdout exceeded) maps to OUTPUT_LIMIT_EXCEEDED."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "run": {
            "stdout": "output flood",
            "stderr": "",
            "code": None,
            "signal": "SIGKILL",
            "status": "OL",
            "message": "Output limit exceeded",
        }
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "while True: print('x')"))
        assert res.status == "OUTPUT_LIMIT_EXCEEDED"
        assert "output limit exceeded" in res.message.lower()


# 9. Missing runtime rejected by Piston (HTTP 400)
def test_09_missing_runtime_rejected():
    """Verify that Piston HTTP 400 (runtime not installed) maps to INTERNAL_ERROR with descriptive message."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 400
    mock_resp.json.return_value = {
        "message": "language 'python' is not installed"
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "print(1)"))
        assert res.status == "INTERNAL_ERROR"
        assert "not installed" in res.message


# 10. Malformed JSON response handled
def test_10_malformed_response_handled():
    """Verify that invalid/non-JSON response from sandbox maps to INTERNAL_ERROR."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.side_effect = ValueError("Invalid JSON")
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "print(1)"))
        assert res.status == "INTERNAL_ERROR"
        assert "Invalid JSON" in res.message


# 11. Piston connection failure handled
def test_11_piston_unavailable_handled():
    """Verify that connection failure to Piston returns SERVICE_UNAVAILABLE."""
    client = PistonClient(base_url="http://unreachable-piston:2000/api/v2")
    mock_http_client = make_mock_http_client(side_effect=httpx.ConnectError("Connection refused"))

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "print(1)"))
        assert res.status == "SERVICE_UNAVAILABLE"
        assert "unreachable" in res.message.lower()


# 12. Provider HTTP timeout is distinguished from sandbox program timeout
def test_12_provider_http_timeout_distinguished():
    """Verify that HTTP gateway timeout returns SERVICE_UNAVAILABLE, NOT TIME_LIMIT_EXCEEDED."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2", timeout=15.0)
    mock_http_client = make_mock_http_client(side_effect=httpx.TimeoutException("Gateway read timed out"))

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "print(1)"))
        # Critical security & behavioral requirement: Never classify as timeout merely because HTTP timed out
        assert res.status == "SERVICE_UNAVAILABLE"
        assert "HTTP gateway timeout" in res.message


# 13. Invalid candidate token rejected
def test_13_invalid_token_rejected():
    """Verify that an invalid candidate token raises HTTP 400 before reaching Piston."""
    service = TechnicalExecutionService()
    req = CandidateCodeExecutionRequest(
        token="invalid-token-candidate-xyz",
        language="python",
        source_code="print(1)",
    )

    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_auth:
        mock_auth.return_value = {"valid": False, "status": "INVALID", "detail": "Invalid candidate access token"}

        with pytest.raises(HTTPException) as exc:
            run_async(service.execute_code(req, client_ip="127.0.0.1"))

        assert exc.value.status_code == 400
        assert "Invalid candidate access token" in exc.value.detail


# 14. Expired session rejected
def test_14_expired_session_rejected():
    """Verify that an expired token raises HTTP 400 before reaching Piston."""
    service = TechnicalExecutionService()
    req = CandidateCodeExecutionRequest(
        token=secrets.token_urlsafe(32),
        language="python",
        source_code="print(1)",
    )

    with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_auth:
        mock_auth.return_value = {"valid": False, "status": "EXPIRED", "detail": "This candidate access link has expired"}

        with pytest.raises(HTTPException) as exc:
            run_async(service.execute_code(req, client_ip="127.0.0.1"))

        assert exc.value.status_code == 400
        assert "expired" in exc.value.detail.lower()


# 15. Same-session concurrency restriction
def test_15_same_session_concurrency_restriction():
    """Verify that a candidate session cannot run two executions concurrently (single-concurrency slot)."""
    limiter = CandidateExecutionRateLimiter()
    service = TechnicalExecutionService(execution_client=PistonClient(base_url="http://test.local"))

    sess_id = "test-concurrency-session"
    assert limiter.acquire_slot(sess_id) is True

    with patch("services.copilot.src.technical_coding.execution_service.candidate_execution_rate_limiter", limiter):
        req = CandidateCodeExecutionRequest(
            token=secrets.token_urlsafe(32),
            language="python",
            source_code="print(1)",
        )

        with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_auth:
            mock_auth.return_value = mock_valid_auth(session_id=sess_id)

            with pytest.raises(HTTPException) as exc:
                run_async(service.execute_code(req, client_ip="127.0.0.1"))

            assert exc.value.status_code == 429
            assert "already in progress" in exc.value.detail.lower()

    # Release slot
    limiter.release_slot(sess_id)
    assert limiter.acquire_slot(sess_id) is True
    limiter.release_slot(sess_id)


# 16. Rate limiting enforced (max 30 runs per hour)
def test_16_rate_limiting_enforced():
    """Verify that a candidate session exceeding max runs per hour is throttled with HTTP 429."""
    limiter = CandidateExecutionRateLimiter(max_runs_per_hour=3, window_seconds=60)
    service = TechnicalExecutionService(execution_client=PistonClient(base_url="http://test.local"))

    with patch("services.copilot.src.technical_coding.execution_service.candidate_execution_rate_limiter", limiter):
        sess_id = "test-rate-limit-session"

        # Record 3 runs
        limiter.record_execution(sess_id)
        limiter.record_execution(sess_id)
        limiter.record_execution(sess_id)

        req = CandidateCodeExecutionRequest(
            token=secrets.token_urlsafe(32),
            language="python",
            source_code="print(1)",
        )

        with patch.object(TechnicalSessionService, "validate_candidate_token", new_callable=AsyncMock) as mock_auth:
            mock_auth.return_value = mock_valid_auth(session_id=sess_id)

            with pytest.raises(HTTPException) as exc:
                run_async(service.execute_code(req, client_ip="127.0.0.1"))

            assert exc.value.status_code == 429
            assert "rate limit exceeded" in exc.value.detail.lower()


# 17. Output safely truncated at 32 KB
def test_17_output_safely_truncated():
    """Verify that stdout larger than 32KB is truncated to MAX_OUTPUT_BYTES."""
    client = PistonClient(base_url="http://test.local")
    huge_stdout = "x" * (MAX_OUTPUT_BYTES + 500)

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "run": {
            "stdout": huge_stdout,
            "stderr": "",
            "code": 0,
        }
    }
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        res = run_async(client.execute_code("python", "print('x'*100000)"))
        assert len(res.stdout) < len(huge_stdout)
        assert "[Output truncated at 32 KB limit]" in res.stdout


# 18. Payload size boundaries enforced
def test_18_payload_size_boundaries_enforced():
    """Verify that oversized source code (>50KB) and stdin (>10KB) are rejected."""
    oversized_code = "x" * (MAX_SOURCE_CODE_BYTES + 1)
    with pytest.raises(Exception):
        CandidateCodeExecutionRequest(
            token=secrets.token_urlsafe(32),
            language="python",
            source_code=oversized_code,
        )

    oversized_stdin = "y" * (MAX_STDIN_BYTES + 1)
    with pytest.raises(Exception):
        CandidateCodeExecutionRequest(
            token=secrets.token_urlsafe(32),
            language="python",
            source_code="print(1)",
            stdin=oversized_stdin,
        )


# 19. Zero source code logging policy
def test_19_zero_source_code_logging():
    """Verify that candidate code is not interpolated into logger messages during execution."""
    client = PistonClient(base_url="http://test.local")
    secret_code = "SUPER_SECRET_ALGORITHM_PATENT_PENDING_XYZ"

    with patch("loguru.logger.info") as mock_info:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"run": {"code": 0, "stdout": "ok"}}
        mock_http_client = make_mock_http_client(resp=mock_resp)

        with patch("httpx.AsyncClient", return_value=mock_http_client):
            run_async(client.execute_code("python", secret_code, request_id="sec-piston-req"))

            for call in mock_info.call_args_list:
                log_message = str(call[0][0])
                assert secret_code not in log_message


# 20. GET /api/v2/runtimes discovery
def test_20_get_runtimes_discovery():
    """Verify that get_runtimes queries Piston GET /api/v2/runtimes successfully."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = [
        {"language": "python", "version": "3.10.0", "aliases": ["py"]},
        {"language": "javascript", "version": "18.15.0", "aliases": ["js", "node"]},
    ]
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        runtimes = run_async(client.get_runtimes())
        assert len(runtimes) == 2
        assert runtimes[0]["language"] == "python"
        assert runtimes[1]["language"] == "javascript"


# 21. Alignment of client execution limits with Piston container configuration
def test_21_server_client_resource_limit_alignment():
    """Verify that PistonClient default limits match Phase 4.1.2.1 container specifications."""
    client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
    assert client.run_timeout_ms == 5000
    assert client.run_cpu_time_ms == 2000
    assert client.run_memory_limit_bytes == 134217728
    assert client.compile_timeout_ms == 10000
    assert client.compile_cpu_time_ms == 10000
    assert client.compile_memory_limit_bytes == 268435456

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"run": {"code": 0, "stdout": "ok"}}
    mock_http_client = make_mock_http_client(resp=mock_resp)

    with patch("httpx.AsyncClient", return_value=mock_http_client):
        run_async(client.execute_code("python", "print('test')", request_id="lim-test"))
        call_kwargs = mock_http_client.post.call_args[1]
        json_payload = call_kwargs["json"]
        assert json_payload["run_timeout"] == 5000
        assert json_payload["run_cpu_time"] == 2000
        assert json_payload["run_memory_limit"] == 134217728
        assert json_payload["compile_timeout"] == 10000
        assert json_payload["compile_cpu_time"] == 10000
        assert json_payload["compile_memory_limit"] == 268435456


# 22. Environment variable overrides for Piston execution limits
def test_22_env_var_override_execution_limits():
    """Verify that environment variables dynamically override PistonClient execution limits."""
    env_overrides = {
        "PISTON_RUN_TIMEOUT": "7000",
        "PISTON_RUN_CPU_TIME": "3000",
        "PISTON_RUN_MEMORY_LIMIT": "268435456",
        "PISTON_COMPILE_TIMEOUT": "15000",
        "PISTON_COMPILE_CPU_TIME": "12000",
        "PISTON_COMPILE_MEMORY_LIMIT": "536870912",
    }
    with patch.dict("os.environ", env_overrides):
        client = PistonClient(base_url="http://piston-test.local:2000/api/v2")
        assert client.run_timeout_ms == 7000
        assert client.run_cpu_time_ms == 3000
        assert client.run_memory_limit_bytes == 268435456
        assert client.compile_timeout_ms == 15000
        assert client.compile_cpu_time_ms == 12000
        assert client.compile_memory_limit_bytes == 536870912

