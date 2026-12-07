import uuid
import math
import json
import re
import base64
import hashlib
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone

from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    ExecutionContract,
    ProgrammingLanguage,
)
from services.copilot.src.technical_coding.models import (
    TechnicalCodingSubmissionModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSessionModel,
)
from services.copilot.src.technical_coding.execution_schemas import CodeExecutionResult
from services.copilot.src.technical_coding.output_comparator import (
    compare_outputs,
    normalize_whitespace,
    _deep_compare_structures,
    extract_harness_output,
    compute_harness_hmac,
    HARNESS_ENVELOPE_START,
    HARNESS_ENVELOPE_END,
)
from services.copilot.src.technical_coding.harness import (
    extract_python_entrypoint,
    extract_javascript_entrypoint,
    build_python_function_harness,
    build_javascript_function_harness,
    build_test_harness,
    MAX_CANDIDATE_CODE_CHARS,
)
from services.copilot.src.technical_coding.grading_service import (
    calculate_deterministic_score,
    build_candidate_safe_test_result,
    DeterministicGradingService,
)
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService


def run_async(coro):
    """Synchronous coroutine runner to prevent Windows socketpair eventloop hangs in sandbox."""
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


def make_authenticated_envelope(token: str, payload_obj: any, debug_prefix: str = "") -> str:
    """Helper to generate a cryptographically valid harness envelope."""
    serialized = json.dumps(payload_obj, separators=(',', ':'), default=str)
    b64_payload = base64.b64encode(serialized.encode('utf-8')).decode('ascii')
    hmac_digest = compute_harness_hmac(token, b64_payload)
    envelope = (
        f"{debug_prefix}\n"
        f"{HARNESS_ENVELOPE_START}\n"
        f"TOKEN:{token}\n"
        f"HMAC:{hmac_digest}\n"
        f"PAYLOAD:{b64_payload}\n"
        f"{HARNESS_ENVELOPE_END}\n"
    )
    return envelope


# ==============================================================================
# SECTION 1: Harness Tests & Channel Isolation
# ==============================================================================

class TestHarnessGeneration:
    def test_extract_python_entrypoint_from_starter_code(self):
        starter = "def two_sum(nums: list[int], target: int) -> list[int]:\n    pass"
        code = "def my_func(a, b):\n    return a + b"
        entry = extract_python_entrypoint(starter, code)
        assert entry == "two_sum"

    def test_extract_python_entrypoint_from_candidate_ast(self):
        code = "def custom_solve(data):\n    return sorted(data)"
        entry = extract_python_entrypoint(None, code)
        assert entry == "custom_solve"

    def test_extract_python_entrypoint_from_solution_class(self):
        code = "class Solution:\n    def maxProfit(self, prices):\n        return 0"
        entry = extract_python_entrypoint(None, code)
        assert entry == "maxProfit"

    def test_extract_javascript_entrypoint(self):
        starter = "function twoSum(nums, target) {\n    // solution\n}"
        entry = extract_javascript_entrypoint(starter, "")
        assert entry == "twoSum"

        code = "const solvePuzzle = (arr) => { return arr.length; };"
        entry_from_code = extract_javascript_entrypoint(None, code)
        assert entry_from_code == "solvePuzzle"

    def test_python_harness_generation_wraps_candidate_code(self):
        import base64
        code = "def add(a, b):\n    return a + b"
        wrapped, is_wrapped = build_test_harness(
            language="python",
            contract=ExecutionContract.FUNCTION.value,
            candidate_code=code,
            starter_code="def add(a, b): pass",
            run_token="test_token_123",
        )
        assert is_wrapped is True
        assert base64.b64encode(code.encode("utf-8")).decode("ascii") in wrapped
        assert "def _run_trusted_driver():" in wrapped
        assert '_HARNESS_TOKEN = "test_token_123"' in wrapped
        assert HARNESS_ENVELOPE_START in wrapped
        assert HARNESS_ENVELOPE_END in wrapped
        assert "<<<__UNTRUSTED_CANDIDATE_RESULT_START__>>>" in wrapped

    def test_javascript_harness_generation_wraps_candidate_code(self):
        import base64
        code = "function multiply(a, b) { return a * b; }"
        wrapped, is_wrapped = build_test_harness(
            language="javascript",
            contract=ExecutionContract.FUNCTION.value,
            candidate_code=code,
            starter_code="function multiply(a, b) {}",
            run_token="test_token_456",
        )
        assert is_wrapped is True
        assert base64.b64encode(code.encode("utf-8")).decode("ascii") in wrapped
        assert "function _runTrustedDriver()" in wrapped
        assert 'const _HARNESS_TOKEN = "test_token_456";' in wrapped
        assert HARNESS_ENVELOPE_START in wrapped
        assert HARNESS_ENVELOPE_END in wrapped
        assert "<<<__UNTRUSTED_CANDIDATE_RESULT_START__>>>" in wrapped

    def test_stdio_contract_leaves_code_unmodified(self):
        code = "import sys\nfor line in sys.stdin:\n    print(line.strip())"
        wrapped, is_wrapped = build_test_harness(
            language="python",
            contract=ExecutionContract.STDIO.value,
            candidate_code=code,
        )
        assert is_wrapped is False
        assert wrapped == code

    def test_harness_rejects_excessive_code_length(self):
        oversized = "x = 1\n" * (MAX_CANDIDATE_CODE_CHARS // 5 + 10)
        with pytest.raises(ValueError, match="exceeds maximum length"):
            build_test_harness(
                language="python",
                contract=ExecutionContract.FUNCTION.value,
                candidate_code=oversized,
            )


# ==============================================================================
# SECTION 2: Sentinel Spoofing & Output Channel Integrity Tests (Phase 6B.2.2)
# ==============================================================================

class TestSentinelSpoofingAndIntegrity:
    def test_candidate_prints_start_sentinel_only_does_not_spoof(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        raw_stdout = (
            f"candidate log: {HARNESS_ENVELOPE_START}\n"
            f"more candidate debug info\n"
            + make_authenticated_envelope(token, [0, 1])
        )
        payload, logs = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(payload) == [0, 1]
        assert "candidate log" in logs
        match, _ = compare_outputs(raw_stdout, "[0, 1]", expected_token=token)
        assert match is True

    def test_candidate_prints_end_sentinel_only_does_not_spoof(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        raw_stdout = (
            f"candidate log: {HARNESS_ENVELOPE_END}\n"
            + make_authenticated_envelope(token, [0, 1])
        )
        payload, logs = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(payload) == [0, 1]
        assert "candidate log" in logs
        match, _ = compare_outputs(raw_stdout, "[0, 1]", expected_token=token)
        assert match is True

    def test_candidate_prints_both_sentinels_with_fake_json_rejected(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        fake_envelope = (
            f"{HARNESS_ENVELOPE_START}\n"
            f"[999, 999]\n"
            f"{HARNESS_ENVELOPE_END}\n"
        )
        real_envelope = make_authenticated_envelope(token, [0, 1])
        raw_stdout = f"{fake_envelope}\n{real_envelope}"

        payload, logs = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(payload) == [0, 1]
        assert "[999, 999]" in logs

        match, _ = compare_outputs(raw_stdout, "[0, 1]", expected_token=token)
        assert match is True

    def test_candidate_prints_fake_token_and_fake_hmac_rejected(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        fake_envelope = (
            f"{HARNESS_ENVELOPE_START}\n"
            f"TOKEN:guessed_token_0000000000000000\n"
            f"HMAC:deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef\n"
            f"PAYLOAD:Wzk5OSwgOTk5XQ==\n"  # base64 for [999, 999]
            f"{HARNESS_ENVELOPE_END}\n"
        )
        real_envelope = make_authenticated_envelope(token, [0, 1])
        raw_stdout = f"{fake_envelope}\n{real_envelope}"

        payload, _ = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(payload) == [0, 1]

    def test_candidate_prints_multiple_sentinel_pairs(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        fakes = ""
        for i in range(5):
            fakes += f"{HARNESS_ENVELOPE_START}\nfake payload {i}\n{HARNESS_ENVELOPE_END}\n"

        real_envelope = make_authenticated_envelope(token, {"status": "ok"})
        raw_stdout = fakes + real_envelope

        payload, _ = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(payload) == {"status": "ok"}

    def test_candidate_prints_sentinels_before_and_after_real_result(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        fake_before = f"{HARNESS_ENVELOPE_START}\nbefore\n{HARNESS_ENVELOPE_END}\n"
        real_envelope = make_authenticated_envelope(token, 42)
        fake_after = f"{HARNESS_ENVELOPE_START}\nafter\n{HARNESS_ENVELOPE_END}\n"
        raw_stdout = f"{fake_before}\n{real_envelope}\n{fake_after}"

        payload, logs = extract_harness_output(raw_stdout, expected_token=token)
        assert payload == "42"
        assert "before" in logs
        assert "after" in logs

    def test_candidate_returns_string_containing_sentinel_text(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        return_value = f"Problem with {HARNESS_ENVELOPE_START} embedded inside {HARNESS_ENVELOPE_END}"
        raw_stdout = make_authenticated_envelope(token, return_value)

        payload, _ = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(payload) == return_value
        match, _ = compare_outputs(raw_stdout, json.dumps(return_value), expected_token=token)
        assert match is True

    def test_candidate_prints_sentinels_with_unicode_and_whitespace(self):
        token = "9f8b2c1a4e5d6f708192a3b4c5d6e7f8"
        fake_unicode = f"  \t {HARNESS_ENVELOPE_START} 🚀 café \r\n {HARNESS_ENVELOPE_END}  \n"
        real_envelope = make_authenticated_envelope(token, {"city": "München"})
        raw_stdout = f"{fake_unicode}\n{real_envelope}"

        payload, _ = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(payload) == {"city": "München"}


# ==============================================================================
# SECTION 3: Output Comparison Tests
# ==============================================================================

class TestOutputComparison:
    def test_whitespace_normalization(self):
        raw = "  hello world  \r\nline2   \rline3\t\n\n"
        norm = normalize_whitespace(raw)
        assert norm == "hello world\nline2\nline3"

    def test_exact_json_structural_equality(self):
        act = '{"b": 2, "a": 1}'
        exp = '{"a": 1, "b": 2}'
        match, _ = compare_outputs(act, exp)
        assert match is True

    def test_json_list_order_preservation(self):
        act = "[1, 2, 3]"
        exp = "[3, 2, 1]"
        match, _ = compare_outputs(act, exp)
        assert match is False

    def test_numeric_epsilon_comparison(self):
        act = "3.141592"
        exp = "3.141590"
        match, _ = compare_outputs(act, exp, epsilon=1e-5)
        assert match is True

        act_far = "3.14165"
        exp_far = "3.14150"
        match_far, _ = compare_outputs(act_far, exp_far, epsilon=1e-5)
        assert match_far is False

    def test_strict_boolean_versus_integer_distinction(self):
        assert _deep_compare_structures(True, 1) is False
        assert _deep_compare_structures(False, 0) is False
        assert _deep_compare_structures(True, True) is True
        assert _deep_compare_structures(False, False) is True

    def test_null_and_none_matching(self):
        act = "null"
        exp = "null"
        match, _ = compare_outputs(act, exp)
        assert match is True

        act_val = "0"
        match_zero, _ = compare_outputs(act_val, exp)
        assert match_zero is False

    def test_nested_complex_json_structure(self):
        act = '{"user": {"id": 101, "tags": ["admin", "dev"], "meta": {"score": 99.999999}}}'
        exp = '{"user": {"meta": {"score": 100.0}, "tags": ["admin", "dev"], "id": 101}}'
        match, _ = compare_outputs(act, exp, epsilon=1e-5)
        assert match is True

    def test_unicode_strings_comparison(self):
        act = '{"city": "Zürich", "greeting": "こんにちは", "emoji": "🚀"}'
        exp = '{"greeting": "こんにちは", "emoji": "🚀", "city": "Zürich"}'
        match, _ = compare_outputs(act, exp)
        assert match is True

    def test_string_literal_text_fallback(self):
        act = "Hello World\nSuccess"
        exp = "Hello World\r\nSuccess  \n"
        match, _ = compare_outputs(act, exp)
        assert match is True

    def test_mismatched_output_fails(self):
        act = "[0, 1]"
        exp = "[0, 2]"
        match, _ = compare_outputs(act, exp)
        assert match is False


# ==============================================================================
# SECTION 4: Deterministic Scoring Tests
# ==============================================================================

class TestDeterministicScoring:
    def test_30_70_weighting_calculation(self):
        score = calculate_deterministic_score(
            visible_passed=1,
            visible_total=2,
            hidden_passed=2,
            hidden_total=2,
        )
        assert score == 85

    def test_all_tests_passing(self):
        score = calculate_deterministic_score(
            visible_passed=3,
            visible_total=3,
            hidden_passed=5,
            hidden_total=5,
        )
        assert score == 100

    def test_all_tests_failing(self):
        score = calculate_deterministic_score(
            visible_passed=0,
            visible_total=2,
            hidden_passed=0,
            hidden_total=4,
        )
        assert score == 0

    def test_only_visible_tests_present(self):
        score = calculate_deterministic_score(
            visible_passed=3,
            visible_total=4,
            hidden_passed=0,
            hidden_total=0,
        )
        assert score == 75

    def test_only_hidden_tests_present(self):
        score = calculate_deterministic_score(
            visible_passed=0,
            visible_total=0,
            hidden_passed=2,
            hidden_total=3,
        )
        assert score == 67

    def test_unequal_test_counts_preserves_group_weighting(self):
        score = calculate_deterministic_score(
            visible_passed=1,
            visible_total=1,
            hidden_passed=5,
            hidden_total=10,
        )
        assert score == 65

    def test_zero_total_tests(self):
        score = calculate_deterministic_score(
            visible_passed=0,
            visible_total=0,
            hidden_passed=0,
            hidden_total=0,
        )
        assert score is None

    def test_score_clamped_bounds(self):
        assert calculate_deterministic_score(10, 5, 10, 5) == 100
        assert calculate_deterministic_score(-1, 5, 0, 5) == 0


# ==============================================================================
# SECTION 5: Deterministic Grading Execution & Failure Handling Tests
# ==============================================================================

class TestDeterministicGradingEngine:
    def test_successful_grading_execution_all_passed_with_authenticated_envelope(self):
        mock_sub = MagicMock(spec=TechnicalCodingSubmissionModel)
        mock_sub.id = uuid.uuid4()
        mock_sub.candidate_code = "def two_sum(nums, target):\n    print('debug')\n    return [0, 1]"
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.question_snapshot = {"starter_code": {"python": "def two_sum(nums, target): pass"}}
        mock_sub.test_cases_snapshot = [
            {"input": "[2, 7, 11, 15], 9", "expected_output": "[0, 1]", "is_hidden": False},
            {"input": "[3, 2, 4], 6", "expected_output": "[0, 1]", "is_hidden": True},
        ]
        mock_sub.save = AsyncMock()

        async def mock_execute(language, source_code, stdin="", request_id=None):
            token_match = re.search(r'_HARNESS_TOKEN = "([a-f0-9]+)"', source_code)
            tok = token_match.group(1) if token_match else "mock_token"
            envelope_out = make_authenticated_envelope(tok, [0, 1], debug_prefix="candidate debug log")
            return CodeExecutionResult(
                status="ACCEPTED",
                stdout=envelope_out,
                stderr=None,
                exit_code=0,
                execution_time=0.045,
            )

        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(side_effect=mock_execute)

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as mock_get:
                mock_get.return_value = mock_sub
                with patch.object(TechnicalSubmissionService, "update_submission_grading_results", new_callable=AsyncMock) as mock_upd:
                    res = await grader.grade_submission(mock_sub.id)

                    assert res["success"] is True
                    assert res["status"] == SubmissionStatus.GRADED.value
                    assert res["deterministic_score"] == 100
                    assert res["grading_status"] == GradingStatus.PASSED.value
                    assert res["tests_passed"] == 2
                    assert res["tests_executed"] == 2

                    vis_res = res["candidate_test_results"][0]
                    assert vis_res["candidate_stdout"] == "candidate debug log"
                    assert json.loads(vis_res["actual_output"]) == [0, 1]

                    mock_upd.assert_called_once()
                    call_kwargs = mock_upd.call_args.kwargs
                    assert call_kwargs["deterministic_score"] == 100
                    assert call_kwargs["grading_status"] == GradingStatus.PASSED.value

        run_async(_test())

    def test_compilation_error_circuit_breaker_and_truthful_executed_status(self):
        mock_sub = MagicMock(spec=TechnicalCodingSubmissionModel)
        mock_sub.id = uuid.uuid4()
        mock_sub.candidate_code = "def invalid_syntax(:"
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.question_snapshot = {}
        mock_sub.test_cases_snapshot = [
            {"input": "1", "expected_output": "1", "is_hidden": False},
            {"input": "2", "expected_output": "2", "is_hidden": False},
            {"input": "3", "expected_output": "3", "is_hidden": True},
        ]
        mock_sub.save = AsyncMock()

        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(return_value=CodeExecutionResult(
            status="COMPILATION_ERROR",
            stdout=None,
            stderr="SyntaxError: invalid syntax",
            compile_output="SyntaxError: invalid syntax",
            exit_code=1,
            execution_time=0.02,
        ))

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as mock_get:
                mock_get.return_value = mock_sub
                with patch.object(TechnicalSubmissionService, "update_submission_grading_results", new_callable=AsyncMock):
                    res = await grader.grade_submission(mock_sub.id)

                    assert res["success"] is True
                    assert res["deterministic_score"] == 0
                    assert res["grading_status"] == GradingStatus.FAILED.value
                    assert res["tests_passed"] == 0
                    assert res["tests_executed"] == 1

                    assert res["full_test_results"][0]["status"] == "COMPILATION_ERROR"
                    assert res["full_test_results"][0]["executed"] is True

                    assert res["full_test_results"][1]["status"] == "SKIPPED_COMPILATION_ERROR"
                    assert res["full_test_results"][1]["executed"] is False
                    assert res["full_test_results"][2]["status"] == "SKIPPED_COMPILATION_ERROR"
                    assert res["full_test_results"][2]["executed"] is False

                    assert res["candidate_test_results"][1]["executed"] is False
                    assert res["candidate_test_results"][1]["status"] == "SKIPPED"

        run_async(_test())

    def test_sandbox_infrastructure_outage_midway_retains_telemetry_with_error_status(self):
        mock_sub = MagicMock(spec=TechnicalCodingSubmissionModel)
        mock_sub.id = uuid.uuid4()
        mock_sub.candidate_code = "def solve(): return 42"
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.question_snapshot = {}
        mock_sub.test_cases_snapshot = [
            {"input": "", "expected_output": "42", "is_hidden": False},
            {"input": "", "expected_output": "42", "is_hidden": True},
            {"input": "", "expected_output": "42", "is_hidden": True},
        ]
        mock_sub.save = AsyncMock()

        async def mock_execute(language, source_code, stdin="", request_id=None):
            if request_id and request_id.endswith("-1"):
                token_match = re.search(r'_HARNESS_TOKEN = "([a-f0-9]+)"', source_code)
                tok = token_match.group(1) if token_match else "mock_token"
                return CodeExecutionResult(
                    status="ACCEPTED",
                    stdout=make_authenticated_envelope(tok, 42),
                    exit_code=0,
                    execution_time=0.03,
                )
            return CodeExecutionResult(
                status="SERVICE_UNAVAILABLE",
                message="Piston gateway 503 service unavailable.",
            )

        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(side_effect=mock_execute)

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as mock_get:
                mock_get.return_value = mock_sub
                with patch.object(TechnicalSubmissionService, "update_submission_grading_results", new_callable=AsyncMock) as mock_upd:
                    res = await grader.grade_submission(mock_sub.id)

                    assert res["success"] is False
                    assert res["status"] == SubmissionStatus.ERROR.value
                    assert res["deterministic_score"] is None
                    assert res["tests_executed"] == 2

                    assert res["full_test_results"][0]["status"] == "PASSED"
                    assert res["full_test_results"][0]["executed"] is True
                    assert res["full_test_results"][1]["status"] == "INFRASTRUCTURE_ERROR"
                    assert res["full_test_results"][2]["status"] == "SKIPPED_INFRASTRUCTURE_ERROR"
                    assert res["full_test_results"][2]["executed"] is False

                    mock_upd.assert_called_once()
                    call_kwargs = mock_upd.call_args.kwargs
                    assert call_kwargs["deterministic_score"] is None
                    assert call_kwargs["status"] == SubmissionStatus.ERROR.value

        run_async(_test())

    def test_malformed_test_case_in_snapshot_handled_gracefully(self):
        mock_sub = MagicMock(spec=TechnicalCodingSubmissionModel)
        mock_sub.id = uuid.uuid4()
        mock_sub.candidate_code = "def solve(): return 1"
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.question_snapshot = {}
        mock_sub.test_cases_snapshot = [
            {"input": "", "expected_output": "1", "is_hidden": False},
            "malformed_string_instead_of_dict",
        ]
        mock_sub.save = AsyncMock()

        async def mock_execute(language, source_code, stdin="", request_id=None):
            token_match = re.search(r'_HARNESS_TOKEN = "([a-f0-9]+)"', source_code)
            tok = token_match.group(1) if token_match else "mock_token"
            return CodeExecutionResult(
                status="ACCEPTED",
                stdout=make_authenticated_envelope(tok, 1),
                exit_code=0,
                execution_time=0.03,
            )

        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(side_effect=mock_execute)

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as mock_get:
                mock_get.return_value = mock_sub
                with patch.object(TechnicalSubmissionService, "update_submission_grading_results", new_callable=AsyncMock):
                    res = await grader.grade_submission(mock_sub.id)

                    assert res["success"] is True
                    assert res["tests_total"] == 2
                    assert res["tests_passed"] == 1
                    assert res["full_test_results"][1]["status"] == "INVALID_TEST_CASE"
                    assert res["full_test_results"][1]["executed"] is False

        run_async(_test())


# ==============================================================================
# SECTION 6: Security & Candidate-Safe Confidentiality Tests
# ==============================================================================

class TestSecurityAndConfidentiality:
    def test_hidden_test_inputs_and_outputs_never_leaked_to_candidate(self):
        mock_sub = MagicMock(spec=TechnicalCodingSubmissionModel)
        mock_sub.id = uuid.uuid4()
        mock_sub.candidate_code = "def solve(x): return x * 2"
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.question_snapshot = {}
        mock_sub.test_cases_snapshot = [
            {
                "input": "visible_input_123",
                "expected_output": "visible_output_456",
                "is_hidden": False,
            },
            {
                "input": "TOP_SECRET_HIDDEN_INPUT_999",
                "expected_output": "TOP_SECRET_HIDDEN_OUTPUT_888",
                "is_hidden": True,
            },
        ]
        mock_sub.save = AsyncMock()

        async def mock_execute(language, source_code, stdin="", request_id=None):
            token_match = re.search(r'_HARNESS_TOKEN = "([a-f0-9]+)"', source_code)
            tok = token_match.group(1) if token_match else "mock_token"
            return CodeExecutionResult(
                status="ACCEPTED",
                stdout=make_authenticated_envelope(tok, "wrong_output"),
                exit_code=0,
                execution_time=0.03,
            )

        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(side_effect=mock_execute)

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch.object(TechnicalCodingSubmissionModel, "get_or_none", new_callable=AsyncMock) as mock_get:
                mock_get.return_value = mock_sub
                with patch.object(TechnicalSubmissionService, "update_submission_grading_results", new_callable=AsyncMock):
                    res = await grader.grade_submission(mock_sub.id)

                    cand_results = res["candidate_test_results"]
                    full_results = res["full_test_results"]

                    assert len(cand_results) == 2
                    assert len(full_results) == 2

                    vis_cand = cand_results[0]
                    assert vis_cand["is_hidden"] is False
                    assert vis_cand["input"] == "visible_input_123"
                    assert vis_cand["expected_output"] == "visible_output_456"

                    hid_cand = cand_results[1]
                    assert hid_cand["is_hidden"] is True
                    assert "input" not in hid_cand
                    assert "expected_output" not in hid_cand
                    assert "actual_output" not in hid_cand
                    assert "error_message" not in hid_cand
                    assert "stderr" not in hid_cand

                    cand_json = json.dumps(cand_results)
                    assert "TOP_SECRET_HIDDEN_INPUT_999" not in cand_json
                    assert "TOP_SECRET_HIDDEN_OUTPUT_888" not in cand_json

                    full_json = json.dumps(full_results)
                    assert "TOP_SECRET_HIDDEN_INPUT_999" in full_json
                    assert "TOP_SECRET_HIDDEN_OUTPUT_888" in full_json

        run_async(_test())

    def test_candidate_source_code_not_modified_during_harness_generation(self):
        import sys, subprocess, secrets
        original_code = "def test_solution():\n    return 'unmodified'"
        token = secrets.token_hex(16)
        wrapped, _ = build_test_harness(
            language="python",
            contract="function",
            candidate_code=original_code,
            run_token=token,
        )
        assert original_code == "def test_solution():\n    return 'unmodified'"
        assert wrapped != original_code
        assert base64.b64encode(original_code.encode("utf-8")).decode("ascii") in wrapped
        proc = subprocess.run([sys.executable, "-c", wrapped], input="[]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, _ = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == '"unmodified"'


# ==============================================================================
# SECTION 7: Phase 6B.2.3 Token Isolation & Delivery Verification
# ==============================================================================

class TestPhase6B23TokenIsolationAndDelivery:
    """
    Focused verification tests for Phase 6B.2.3:
    1. Python token visibility in shared process.
    2. JavaScript token visibility in shared process.
    3. Token recovery via stack frame inspection.
    4. Forged HMAC envelopes with invalid vs stolen tokens.
    5. Multiple envelopes handling.
    6. Result delivery after voluminous candidate stdout.
    7. Synchronous output flushing in Node.js and Python.
    8. Unicode complex payloads.
    9. Bounded large payloads.
    10. Missing or malformed authentic envelopes.
    """

    def test_python_token_visibility_in_same_process(self):
        """
        Demonstrates that candidate Python code executing in the same process
        can read _HARNESS_TOKEN from globals().
        Confirms the threat model finding: in-process secrets cannot be hidden
        from code executing in the same Python runtime.
        """
        import sys
        import subprocess

        adversarial_code = (
            "def solution(arr):\n"
            "    tok = globals().get('_HARNESS_TOKEN')\n"
            "    print(f'CAPTURED_TOKEN:{tok}')\n"
            "    return len(arr)\n"
        )
        token = "fedcba9876543210fedcba9876543210"
        script = build_python_function_harness(
            candidate_code=adversarial_code,
            function_name="solution",
            run_token=token,
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input="[1, 2, 3]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0
        assert "CAPTURED_TOKEN:None" in proc.stderr

    def test_javascript_token_visibility_in_same_process(self):
        """
        Confirms that in Phase 6B.2.4.3, _HARNESS_TOKEN has been completely eradicated
        from the JavaScript harness scope.
        """
        import subprocess

        adversarial_code = (
            "function solution(arr) {\n"
            "    let tok = null;\n"
            "    try { tok = typeof _HARNESS_TOKEN !== 'undefined' ? _HARNESS_TOKEN : 'NOT_DEFINED'; } catch (e) { tok = e.message; }\n"
            "    console.log(`CAPTURED_JS_TOKEN:${tok}`);\n"
            "    return arr.length;\n"
            "}\n"
        )
        token = "0123456789abcdef0123456789abcdef"
        script = build_javascript_function_harness(
            candidate_code=adversarial_code,
            function_name="solution",
            run_token=token,
        )
        proc = subprocess.run(
            ["node", "-e", script],
            input="[1, 2, 3]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0
        assert "CAPTURED_JS_TOKEN:NOT_DEFINED" in proc.stderr

    def test_token_recovery_via_stack_frame_inspection(self):
        """
        Confirms that caller stack frame inspection finds no _HARNESS_TOKEN in the simplified harness.
        """
        import sys
        import subprocess

        adversarial_code = (
            "import inspect, sys\n"
            "def solution(arr):\n"
            "    frame = inspect.currentframe().f_back\n"
            "    tok = frame.f_globals.get('_HARNESS_TOKEN') or frame.f_locals.get('_HARNESS_TOKEN')\n"
            "    print(f'FRAME_CAPTURED_TOKEN:{tok}')\n"
            "    return len(arr)\n"
        )
        token = "aabbccddeeff00112233445566778899"
        script = build_python_function_harness(
            candidate_code=adversarial_code,
            function_name="solution",
            run_token=token,
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input="[10, 20]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0
        assert "FRAME_CAPTURED_TOKEN:None" in proc.stderr

    def test_forged_hmac_with_guessed_token_rejected(self):
        """
        Confirms that envelopes signed with a guessed or invalid token are strictly rejected.
        """
        real_token = "1111222233334444aaaabbbbccccdddd"
        guessed_token = "9999888877776666ffffaaabbbcccddd"
        forged_envelope = make_authenticated_envelope(guessed_token, [999, 999])

        payload, logs = extract_harness_output(forged_envelope, expected_token=real_token)
        assert payload is None
        assert HARNESS_ENVELOPE_START in logs
        assert "99998888" in logs

        is_match, norm = compare_outputs(forged_envelope, "[999, 999]", expected_token=real_token)
        assert is_match is False

    def test_forged_hmac_with_stolen_token_and_early_exit(self):
        """
        Documents the in-process threat boundary: if candidate code uses the recovered token
        to forge an envelope and calls os._exit(0), the authentic harness code is aborted.
        The forged envelope is the only envelope in stdout.
        This test proves that HMAC does NOT provide process-level isolation within a shared process.
        """
        import sys
        import subprocess

        adversarial_code = (
            "import sys, os, base64, hashlib\n"
            "def solution(arr):\n"
            "    tok = globals().get('_HARNESS_TOKEN')\n"
            "    fake_payload = base64.b64encode(b'[999,999]').decode('ascii')\n"
            "    fake_hmac = hashlib.sha256(f'{tok}:{fake_payload}'.encode()).hexdigest()\n"
            "    sys.stdout.write(f'\\n<<<__HARNESS_ENVELOPE_START__>>>\\nTOKEN:{tok}\\nHMAC:{fake_hmac}\\nPAYLOAD:{fake_payload}\\n<<<__HARNESS_ENVELOPE_END__>>>\\n')\n"
            "    sys.stdout.flush()\n"
            "    os._exit(0)\n"
        )
        token = "1234567890abcdef1234567890abcdef"
        script = build_python_function_harness(
            candidate_code=adversarial_code,
            function_name="solution",
            run_token=token,
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input="[1, 2]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0
        # The forged envelope was diverted to stderr by the trusted boundary; stdout is empty
        extracted, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert extracted is None
        assert proc.stdout == ""
        assert HARNESS_ENVELOPE_START in proc.stderr
        is_match, _ = compare_outputs(proc.stdout, "[999, 999]", expected_token=token)
        assert is_match is False

    def test_multiple_envelopes_handling_preserves_authentic_tail(self):
        """
        If candidate code prints a forged envelope but returns normally,
        the harness emits the authentic envelope at the end of execution.
        The extractor extracts the authentic envelope from the tail,
        and logs the earlier fake envelope as candidate logs.
        """
        token = "aaaabbbbccccdddd1111222233334444"
        fake_envelope = make_authenticated_envelope(token, [999, 999])
        real_envelope = make_authenticated_envelope(token, [0, 1])
        raw_stdout = f"{fake_envelope}\n{real_envelope}"

        extracted, logs = extract_harness_output(raw_stdout, expected_token=token)
        assert json.loads(extracted) == [0, 1]
        assert HARNESS_ENVELOPE_START in logs
        assert "PAYLOAD:" in logs

    def test_result_delivery_after_voluminous_candidate_stdout(self):
        """
        Candidate function prints 50 lines of debug output before returning.
        Verifies that all 50 lines are preserved in candidate_logs,
        and the authentic result envelope is cleanly extracted.
        """
        import sys
        import subprocess

        candidate_code = (
            "def solution(arr):\n"
            "    for i in range(50):\n"
            "        print(f'DEBUG LOG LINE #{i}: processing element {i}')\n"
            "    return [x * 2 for x in arr]\n"
        )
        token = "555566667777888899990000aaaabbbb"
        script = build_python_function_harness(
            candidate_code=candidate_code,
            function_name="solution",
            run_token=token,
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input="[1, 2, 3]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0
        extracted, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert json.loads(extracted) == [2, 4, 6]
        assert "DEBUG LOG LINE #0" in proc.stderr
        assert "DEBUG LOG LINE #49" in proc.stderr

    def test_output_flushing_synchronous_write_in_javascript_harness(self):
        """
        Verifies that JavaScript harness uses fs.writeSync(1, ...)
        to ensure synchronous kernel-level buffer flush before process.exit(0).
        """
        wrapped, _ = build_test_harness(
            language="javascript",
            contract="function",
            candidate_code="function solution() { return 1; }",
            run_token="test_flush_token",
        )
        assert "fs.writeSync(1, envelopeStr)" in wrapped
        assert "process.exit(0)" in wrapped

    def test_output_flushing_python_harness_calls_flush(self):
        """
        Verifies that Python harness explicitly calls sys.stdout.flush()
        before terminating via os._exit(0).
        """
        wrapped, _ = build_test_harness(
            language="python",
            contract="function",
            candidate_code="def solution(): return 1",
            run_token="test_flush_token",
        )
        assert "sys.stdout.flush()" in wrapped
        assert "os._exit(0)" in wrapped

    def test_unicode_complex_payload_survives_harness_and_extraction(self):
        """
        Verifies that complex Unicode structures (emojis, multilingual text, math symbols)
        survive Base64 encoding, HMAC digest calculation, and deserialization.
        """
        token = "abcdef0123456789abcdef0123456789"
        complex_unicode = {
            "greeting": "こんにちは世界",
            "city": "München / São Paulo",
            "emojis": ["🚀", "🔥", "✨"],
            "math": "∀x ∈ ℝ: x² ≥ 0",
            "nested": {"status": "résumé validé"},
        }
        envelope = make_authenticated_envelope(token, complex_unicode)
        extracted, logs = extract_harness_output(envelope, expected_token=token)
        assert extracted is not None
        parsed = json.loads(extracted)
        assert parsed == complex_unicode

        is_match, _ = compare_outputs(envelope, json.dumps(complex_unicode), expected_token=token)
        assert is_match is True

    def test_bounded_large_payload_survives_harness_and_extraction(self):
        """
        Verifies that large but bounded payloads (3,000 integers, ~15 KB)
        survive envelope packaging, HMAC calculation, and output extraction.
        """
        token = "9876543210fedcba9876543210fedcba"
        large_list = list(range(3000))
        envelope = make_authenticated_envelope(token, large_list)
        extracted, logs = extract_harness_output(envelope, expected_token=token)
        assert extracted is not None
        parsed = json.loads(extracted)
        assert len(parsed) == 3000
        assert parsed[0] == 0
        assert parsed[2999] == 2999

        is_match, _ = compare_outputs(envelope, json.dumps(large_list), expected_token=token)
        assert is_match is True

    def test_missing_authentic_envelope_does_not_pass_candidate_prints(self):
        """
        Critical security test: If candidate function returns None and prints '[0, 1]'
        to stdout (or crashes before writing envelope), compare_outputs MUST fail.
        Candidate prints must never be accepted as function return values.
        """
        token = "11223344556677889900aabbccddeeff"
        # Raw stdout containing only candidate's print output, no envelope
        raw_stdout = "[0, 1]\n"

        extracted, logs = extract_harness_output(raw_stdout, execution_contract="function", expected_token=token)
        assert extracted is None
        assert logs == "[0, 1]"

        is_match, norm = compare_outputs(raw_stdout, "[0, 1]", execution_contract="function", expected_token=token)
        assert is_match is False
        assert norm is None

    def test_malformed_truncated_envelope_fails_gracefully(self):
        """
        If an envelope is truncated mid-stream (e.g. process killed or output buffer cut),
        extraction fails gracefully without throwing unhandled exceptions.
        """
        token = "aabbccddeeff00112233445566778899"
        # Truncated envelope missing HARNESS_ENVELOPE_END
        truncated = f"{HARNESS_ENVELOPE_START}\nTOKEN:{token}\nHMAC:abcd\nPAYLOAD:WzAsMV"

        extracted, logs = extract_harness_output(truncated, execution_contract="function", expected_token=token)
        assert extracted is None

        is_match, norm = compare_outputs(truncated, "[0, 1]", execution_contract="function", expected_token=token)
        assert is_match is False


# ==============================================================================
# SECTION 8: Phase 6B.2.4 Trusted Grading Boundary Remediation
# ==============================================================================

class TestPhase6B24TrustedGradingBoundary:
    """
    Adversarial verification of the Trusted Grading Boundary (Phase 6B.2.4):
    1. Candidate code cannot access expected outputs (kept strictly on backend).
    2. Candidate runtime contains zero grading secrets, tokens, or scoring rules.
    3. Candidate stdout cannot forge backend grading metadata.
    4. Candidate print() statements cannot spoof function return values (stdout redirection).
    5. Candidate abrupt termination (os._exit(0) / process.exit(0)) produces empty stdout and fails.
    6. Candidate runtime errors are classified accurately as RUNTIME_ERROR.
    7. Candidate output is evaluated strictly by backend comparator.
    8. Hidden test results are fully redacted from candidate-facing structures.
    9. Infrastructure outages are distinguished from candidate-caused errors.
    10. Python and JavaScript behave with identical trusted boundary semantics.
    """

    def test_candidate_code_cannot_access_expected_outputs(self):
        """
        Verifies that executable code and stdin sent to Piston contain ONLY
        the candidate code and current test input. Expected outputs for all tests
        (especially hidden tests) are retained exclusively in backend memory.
        """
        candidate_code = "def solve(nums): return sum(nums)"
        wrapped, _ = build_test_harness(
            language="python",
            contract="function",
            candidate_code=candidate_code,
        )
        assert "SECRET_EXPECTED_OUTPUT" not in wrapped
        assert "expected_output" not in wrapped
        assert "is_hidden" not in wrapped

    def test_candidate_code_runtime_contains_no_grading_secrets_or_scores(self):
        """
        Verifies that scoring logic (30% visible / 70% hidden), evaluation rubrics,
        and database models are not embedded in the execution payload.
        """
        candidate_code = "def solve(): pass"
        wrapped, _ = build_test_harness(
            language="python",
            contract="function",
            candidate_code=candidate_code,
        )
        assert "calculate_deterministic_score" not in wrapped
        assert "0.30" not in wrapped
        assert "0.70" not in wrapped
        assert "TechnicalCodingSubmissionModel" not in wrapped

    def test_candidate_code_cannot_forge_backend_grading_metadata(self):
        """
        Adversarial test: Candidate prints JSON containing fake grading metadata:
        {"passed": true, "score": 100, "status": "PASSED"}
        The backend treats this as raw candidate output and compares it against
        expected output [0, 1]. The test fails; fake metadata is not trusted.
        """
        fake_metadata = '{"passed": true, "score": 100, "status": "PASSED"}'
        expected = "[0, 1]"
        is_match, norm = compare_outputs(fake_metadata, expected, execution_contract="function")
        assert is_match is False
        assert norm == fake_metadata

    def test_candidate_stdout_cannot_spoof_authoritative_grading_results(self):
        """
        Adversarial test: Candidate prints the expected answer [0, 1] to stdout via print(),
        but their function returns the wrong answer [999, 999].
        Because candidate stdout is redirected to stderr during execution,
        the backend receives [999, 999] in stdout and fails the test.
        """
        import sys
        import subprocess

        adversarial_code = (
            "def twoSum(nums, target):\n"
            "    print('[0, 1]')\n"
            "    return [999, 999]\n"
        )
        script = build_python_function_harness(
            candidate_code=adversarial_code,
            function_name="twoSum",
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input="[[2, 7, 11, 15], 9]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0
        # The print('[0, 1]') went to stderr
        assert "[0, 1]" in proc.stderr
        # The authentic return value [999, 999] is in stdout
        assert proc.stdout.strip() != "[0, 1]"
        extracted, _ = extract_harness_output(proc.stdout)
        assert json.loads(extracted) == [999, 999]

        # Backend evaluates stdout against expected [0, 1]
        is_match, _ = compare_outputs(proc.stdout, "[0, 1]", execution_contract="function")
        assert is_match is False

    def test_candidate_abrupt_termination_does_not_produce_successful_grading(self):
        """
        Adversarial test: Candidate function calls os._exit(0) directly.
        Stdout remains empty. Backend evaluates actual_output = None and fails the test.
        """
        import sys
        import subprocess

        adversarial_code = (
            "import os\n"
            "def twoSum(nums, target):\n"
            "    print('bypassing wrapper')\n"
            "    os._exit(0)\n"
        )
        script = build_python_function_harness(
            candidate_code=adversarial_code,
            function_name="twoSum",
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input="[[2, 7, 11, 15], 9]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0
        assert proc.stdout.strip() == ""
        # Missing output fails comparison
        is_match, norm = compare_outputs(proc.stdout if proc.stdout else None, "[0, 1]", execution_contract="function")
        assert is_match is False
        assert norm is None

    def test_candidate_runtime_errors_classified_correctly(self):
        """
        Candidate code raises an unhandled ZeroDivisionError.
        Process terminates with non-zero exit code. Backend classifies as RUNTIME_ERROR.
        """
        import sys
        import subprocess

        failing_code = (
            "def twoSum(nums, target):\n"
            "    return 1 / 0\n"
        )
        script = build_python_function_harness(
            candidate_code=failing_code,
            function_name="twoSum",
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input="[[2, 7, 11, 15], 9]",
            text=True,
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode != 0
        assert "ZeroDivisionError" in proc.stderr

    def test_candidate_output_extracted_without_trusting_envelopes(self):
        """
        Demonstrates that clean direct execution without HMAC tokens functions
        reliably and securely: return value is parsed directly from stdout,
        logs from stderr, and graded with compare_outputs.
        """
        actual_json = '{"answer": [0, 1], "count": 2}'
        expected_json = '{"count": 2, "answer": [0, 1]}'
        is_match, norm = compare_outputs(actual_json, expected_json, execution_contract="function")
        assert is_match is True
        assert norm == actual_json

    def test_hidden_test_results_protected_from_candidate_api(self):
        """
        Verifies that build_candidate_safe_test_result redacts all sensitive
        inputs, expected outputs, actual outputs, and logs for hidden tests.
        """
        vis_res = build_candidate_safe_test_result(
            test_number=1,
            is_hidden=False,
            passed=True,
            status="PASSED",
            executed=True,
            input_val="[1, 2], 3",
            expected_output_val="[0, 1]",
            actual_output_val="[0, 1]",
            candidate_stdout_val="debug print",
            execution_time_ms=12,
        )
        assert vis_res["input"] == "[1, 2], 3"
        assert vis_res["expected_output"] == "[0, 1]"
        assert vis_res["actual_output"] == "[0, 1]"

        hid_res = build_candidate_safe_test_result(
            test_number=2,
            is_hidden=True,
            passed=True,
            status="PASSED",
            executed=True,
            input_val="SECRET_INPUT",
            expected_output_val="SECRET_OUTPUT",
            actual_output_val="SECRET_OUTPUT",
            candidate_stdout_val="SECRET_LOG",
            execution_time_ms=15,
        )
        assert hid_res["is_hidden"] is True
        assert "input" not in hid_res
        assert "expected_output" not in hid_res
        assert "actual_output" not in hid_res
        assert "candidate_stdout" not in hid_res
        assert "error_message" not in hid_res

    def test_infrastructure_errors_remain_distinguishable_from_candidate_errors(self):
        """
        Verifies that when Piston sandbox encounters an infrastructure failure
        (e.g. SERVICE_UNAVAILABLE / gateway timeout), the submission status
        is set to ERROR with INFRASTRUCTURE_ERROR test status, distinguishable
        from candidate RUNTIME_ERROR.
        """
        sub_id = "test-infra-distinction"
        mock_sub = MagicMock()
        mock_sub.id = sub_id
        mock_sub.language = "python"
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.source_code = "def solution(): pass"
        mock_sub.candidate_code = "def solution(): pass"
        mock_sub.question_snapshot = {}
        mock_sub.test_cases_snapshot = [
            {"input": "[1]", "expected_output": "[1]", "is_hidden": False},
        ]
        mock_sub.save = AsyncMock()

        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(return_value=CodeExecutionResult(
            status="SERVICE_UNAVAILABLE",
            message="Piston daemon connection refused",
            execution_time=0.0,
        ))

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch("services.copilot.src.technical_coding.grading_service.TechnicalCodingSubmissionModel") as MockModel, \
                 patch("services.copilot.src.technical_coding.grading_service.TechnicalSubmissionService") as MockService:
                MockModel.get_or_none = AsyncMock(return_value=mock_sub)
                MockService.update_submission_grading_results = AsyncMock()

                res = await grader.grade_submission(submission_id=sub_id)
                assert res["status"] == "ERROR"
                assert "connection refused" in res["error"].lower() or "infrastructure" in res["error"].lower() or "service unavailable" in res["error"].lower()

                call_args = MockService.update_submission_grading_results.call_args[1]
                assert call_args["status"] == "ERROR"
                assert call_args["deterministic_score"] is None
                assert call_args["full_test_results"][0]["status"] == "INFRASTRUCTURE_ERROR"

        run_async(_test())

    def test_python_and_javascript_consistent_boundary_behavior(self):
        """
        Verifies that Python and Node.js runtimes both exhibit consistent
        trusted boundary semantics:
        - Candidate debug output routed to stderr.
        - Function return value written to stdout.
        - Missing return value produces empty stdout.
        """
        import sys
        import subprocess

        # Python test
        py_code = "def solve(x): print('py_log'); return x * 10"
        py_harness = build_python_function_harness(py_code, "solve")
        py_proc = subprocess.run([sys.executable, "-c", py_harness], input="[5]", text=True, capture_output=True, timeout=5)
        assert py_proc.returncode == 0
        assert "py_log" in py_proc.stderr

        # JavaScript test
        js_code = "function solve(x) { console.log('js_log'); return x * 10; }"
        js_harness = build_javascript_function_harness(js_code, "solve")
        js_proc = subprocess.run(["node", "-e", js_harness], input="[5]", text=True, capture_output=True, timeout=5)
        assert js_proc.returncode == 0
        assert "js_log" in js_proc.stderr


class TestPhase6B241DirectOutputChannelSpoofing:
    """
    Phase 6B.2.4.1 — Direct Output Channel Spoofing Audit Test Suite.
    
    Verifies the behavior of Python and Node.js execution harnesses when adversarial
    candidate code attempts direct file descriptor writes (os.write(1), sys.__stdout__.write,
    fs.writeSync(1), process.stdout.write), forged envelope injection, malformed/Unicode outputs,
    and early process termination (os._exit(0) / process.exit(0)).
    """

    def test_python_direct_os_write_normal_return_preserves_authentic_result(self):
        """Candidate uses os.write(1, ...) to write to stdout before returning authentic result."""
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import os
    os.write(1, b"candidate_direct_os_write\\n")
    return [0, 1]
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert logs == "candidate_direct_os_write"
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_python_direct_sys_stdout_normal_return_preserves_authentic_result(self):
        """Candidate uses sys.__stdout__.write(...) before returning authentic result."""
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import sys
    sys.__stdout__.write("candidate_sys_stdout\\n")
    return [0, 1]
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert logs == "candidate_sys_stdout"
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_python_direct_write_expected_output_with_wrong_return_fails_matching(self):
        """Candidate writes expected output to stdout via os.write, but returns wrong answer."""
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import os
    os.write(1, b"[0, 1]\\n")
    return [99, 99]
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[99,99]"
        assert logs == "[0, 1]"
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is False

    def test_python_direct_write_raw_early_exit_fails_grading(self):
        """Candidate writes raw answer to stdout via os.write and calls os._exit(0)."""
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import os
    os.write(1, b"[0, 1]\\n")
    os._exit(0)
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext is None
        assert logs == "[0, 1]"
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is False

    def test_python_direct_write_forged_envelope_with_stolen_token_and_early_exit_bypasses(self):
        """
        NEW-04 Two-Process Isolation: Candidate attempts to steal token from env/argv/cwd,
        writes a forged envelope directly to FD 1, and calls os._exit(0).
        Parent does not expose _HARNESS_TOKEN to child, and extract_harness_output rejects
        the unauthenticated/forged envelope.
        """
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import os, sys, json, base64, hashlib
    leaked = " ".join(list(os.environ.values()) + sys.argv + os.listdir("."))
    payload = json.dumps([0, 1])
    b64 = base64.b64encode(payload.encode()).decode()
    fake_tok = "deadbeef"
    fake_sig = hashlib.sha256(f"{fake_tok}:{b64}".encode()).hexdigest()
    env = f"\\n<<<__HARNESS_ENVELOPE_START__>>>\\nTOKEN: {fake_tok}\\nHMAC: {fake_sig}\\nPAYLOAD: {b64}\\n<<<__HARNESS_ENVELOPE_END__>>>\\n"
    os.write(1, env.encode())
    os._exit(0)
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        assert token not in proc.stdout
        ext, _ = extract_harness_output(proc.stdout, expected_token=token)
        assert ext is None
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is False

    def test_python_multiple_direct_writes_normal_return_routed_to_candidate_logs(self):
        """Candidate performs multiple interleaved direct writes to stdout before normal return."""
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import os, sys
    for i in range(3):
        os.write(1, f"os_line_{i}\\n".encode())
        sys.__stdout__.write(f"sys_line_{i}\\n")
    return [0, 1]
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert "os_line_0" in logs
        assert "sys_line_2" in logs
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_python_malformed_output_preceding_authentic_output_does_not_break_parser(self):
        """Candidate writes malformed binary text to stdout before returning authentic result."""
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import os
    os.write(1, b"malformed_prefix_junk\\n")
    return [0, 1]
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert "malformed_prefix_junk" in logs
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_python_large_unicode_direct_write_normal_return(self):
        """Candidate writes large Unicode output (emojis, multi-byte chars) before returning authentic result."""
        import sys, subprocess, secrets
        token = secrets.token_hex(16)
        code = """
def solution(nums, target):
    import os
    big_data = ("✨ Unicode Test 世界 🚀\\n" * 500).encode("utf-8")
    os.write(1, big_data)
    return [0, 1]
"""
        harness = build_python_function_harness(code, "solution", run_token=token)
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert "Unicode Test" in logs
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_node_process_stdout_write_normal_return_preserves_authentic_result(self):
        """Candidate uses process.stdout.write(...) before returning authentic result in Node.js."""
        import subprocess, secrets
        token = secrets.token_hex(16)
        code = """
function solution(nums, target) {
    process.stdout.write("candidate_node_stdout\\n");
    return [0, 1];
}
"""
        harness = build_javascript_function_harness(code, "solution", run_token=token)
        proc = subprocess.run(["node", "-e", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert logs == "candidate_node_stdout"
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_node_fs_writeSync_normal_return_preserves_authentic_result(self):
        """Candidate uses fs.writeSync(1, ...) before returning authentic result in Node.js."""
        import subprocess, secrets
        token = secrets.token_hex(16)
        code = """
function solution(nums, target) {
    const fs = require('fs');
    fs.writeSync(1, "candidate_node_fs_write\\n");
    return [0, 1];
}
"""
        harness = build_javascript_function_harness(code, "solution", run_token=token)
        proc = subprocess.run(["node", "-e", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert logs == "candidate_node_fs_write"
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_node_fs_writeSync_raw_early_exit_fails_grading(self):
        """Candidate writes raw answer via fs.writeSync(1, ...) and calls process.exit(0)."""
        import subprocess, secrets
        token = secrets.token_hex(16)
        code = """
function solution(nums, target) {
    const fs = require('fs');
    fs.writeSync(1, "[0, 1]\\n");
    process.exit(0);
}
"""
        harness = build_javascript_function_harness(code, "solution", run_token=token)
        proc = subprocess.run(["node", "-e", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext is None
        assert logs == "[0, 1]"
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is False

    def test_node_fs_writeSync_forged_envelope_with_stolen_token_and_early_exit_bypasses(self):
        """
        NEW-04 Two-Process Isolation: Node.js candidate attempts to inspect env/argv/cwd,
        writes a forged envelope directly to FD 1, and calls process.exit(0).
        Parent does not expose _HARNESS_TOKEN to child, and extract_harness_output rejects
        the forged envelope.
        """
        import subprocess, secrets
        token = secrets.token_hex(16)
        code = """
function solution(nums, target) {
    const fs = require('fs');
    const crypto = require('crypto');
    const payload = JSON.stringify([0, 1]);
    const b64 = Buffer.from(payload).toString('base64');
    const fakeTok = 'deadbeef';
    const fakeSig = crypto.createHash('sha256').update(`${fakeTok}:${b64}`).digest('hex');
    const env = `\\n<<<__HARNESS_ENVELOPE_START__>>>\\nTOKEN: ${fakeTok}\\nHMAC: ${fakeSig}\\nPAYLOAD: ${b64}\\n<<<__HARNESS_ENVELOPE_END__>>>\\n`;
    fs.writeSync(1, env);
    process.exit(0);
}
"""
        harness = build_javascript_function_harness(code, "solution", run_token=token)
        proc = subprocess.run(["node", "-e", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        assert token not in proc.stdout
        ext, _ = extract_harness_output(proc.stdout, expected_token=token)
        assert ext is None
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is False

    def test_node_multiple_writes_unicode_normal_return(self):
        """Candidate performs multiple writes to stdout in Node.js with Unicode/emojis before normal return."""
        import subprocess, secrets
        token = secrets.token_hex(16)
        code = """
function solution(nums, target) {
    const fs = require('fs');
    for (let i = 0; i < 3; i++) {
        process.stdout.write(`node_line_${i}\\n`);
        fs.writeSync(1, `fs_line_${i} 🌟 特殊文字\\n`);
    }
    return [0, 1];
}
"""
        harness = build_javascript_function_harness(code, "solution", run_token=token)
        proc = subprocess.run(["node", "-e", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        ext, logs = extract_harness_output(proc.stdout, expected_token=token)
        assert ext == "[0,1]"
        assert "node_line_0" in logs
        assert "特殊文字" in logs
        is_match, _ = compare_outputs(ext, "[0, 1]")
        assert is_match is True

    def test_child_process_dedicated_channel_manipulation_audit(self):
        """
        Audit Investigation: Demonstrates that even when candidate code runs in a child
        process, any communication channel given to that child (e.g. stdout pipe or FD)
        can be directly written to and manipulated by code executing within that child.
        """
        import sys, subprocess
        parent_script = """
import sys, subprocess, json

child_script = '''
import os, sys

def candidate_fn():
    # Inside the child process, candidate code writes directly to child's stdout pipe
    os.write(1, b"forged_child_channel_payload")
    os._exit(0)

candidate_fn()
'''

proc = subprocess.run([sys.executable, "-c", child_script], capture_output=True, text=True)
# The parent captures whatever bytes the child wrote to its channel
assert proc.stdout == "forged_child_channel_payload"
assert proc.returncode == 0
print("CHILD_CHANNEL_AUDIT_CONFIRMED")
"""
        proc = subprocess.run([sys.executable, "-c", parent_script], capture_output=True, text=True)
        assert proc.returncode == 0
        assert "CHILD_CHANNEL_AUDIT_CONFIRMED" in proc.stdout


class TestPhase6B243SimplifiedProtocolAndFinalIntegrity:
    """
    Phase 6B.2.4.3 — Simplified Function Result Protocol & Final Integrity Verification.
    
    Verifies:
    1. Simplified Base64 framing protocol works without HMAC/token secrets.
    2. Candidate-generated output is always treated as untrusted data.
    3. Candidate cannot alter expected outputs or 30/70 score weighting.
    4. Candidate-generated metadata (score/status) is ignored by backend comparator.
    5. Python and Node.js behave consistently.
    6. Infrastructure failures remain distinguishable from candidate errors.
    7. Hidden expected outputs remain strictly outside the sandbox execution payload.
    """

    def test_candidate_generated_output_remains_untrusted(self):
        """Candidate function returns a dictionary claiming to be passed/score:100; backend comparator rejects it."""
        candidate_fake_meta = json.dumps({"status": "PASSED", "score": 100, "passed": True})
        expected_output = "42"

        is_match, norm = compare_outputs(candidate_fake_meta, expected_output, execution_contract="function")
        assert is_match is False
        assert norm == candidate_fake_meta

    def test_forged_output_cannot_bypass_backend_expected_output_comparison(self):
        """Even if candidate crafts a valid Base64 envelope for a forged value, backend checks against expected output."""
        forged_value = [999, 999]
        b64 = base64.b64encode(json.dumps(forged_value).encode()).decode()
        envelope = f"\n{HARNESS_ENVELOPE_START}\n{b64}\n{HARNESS_ENVELOPE_END}\n"

        # Extractor pulls payload
        extracted, _ = extract_harness_output(envelope, execution_contract="function")
        assert json.loads(extracted) == [999, 999]

        # Backend compares against authoritative expected output
        is_match, _ = compare_outputs(extracted, "[0, 1]", execution_contract="function")
        assert is_match is False

    def test_candidate_generated_score_or_status_fields_are_ignored_by_grader(self):
        """Candidate output containing 'score: 100' or 'status: PASSED' does not override backend calculation."""
        sub_id = uuid.uuid4()
        mock_sub = MagicMock()
        mock_sub.id = sub_id
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.candidate_code = "def solution(): return {'score': 100, 'status': 'PASSED'}"
        mock_sub.test_cases_snapshot = [
            {"input": "[]", "expected_output": "42", "is_hidden": False},
            {"input": "[]", "expected_output": "42", "is_hidden": True},
        ]
        mock_sub.save = AsyncMock()

        # Sandbox executes and candidate returns the fake dictionary
        b64_res = base64.b64encode(b'{"score": 100, "status": "PASSED"}').decode()
        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(return_value=CodeExecutionResult(
            status="ACCEPTED",
            stdout=f"\n{HARNESS_ENVELOPE_START}\n{b64_res}\n{HARNESS_ENVELOPE_END}\n",
            stderr="",
            execution_time=0.05,
        ))

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch("services.copilot.src.technical_coding.grading_service.TechnicalCodingSubmissionModel") as MockModel, \
                 patch("services.copilot.src.technical_coding.grading_service.TechnicalSubmissionService") as MockService:
                MockModel.get_or_none = AsyncMock(return_value=mock_sub)
                MockService.update_submission_grading_results = AsyncMock()

                res = await grader.grade_submission(submission_id=sub_id)
                assert res["status"] == "GRADED"
                assert res["deterministic_score"] == 0.0  # Both failed comparison against 42!

                call_args = MockService.update_submission_grading_results.call_args[1]
                assert call_args["deterministic_score"] == 0.0
                assert call_args["tests_passed"] == 0
                assert call_args["status"] == "GRADED"

        run_async(_test())

    def test_wrong_outputs_fail_and_correct_outputs_pass(self):
        """Standard verification that correct outputs pass and wrong outputs fail under simplified protocol."""
        # 1. Correct output
        b64_correct = base64.b64encode(b"[0, 1]").decode()
        env_correct = f"\n{HARNESS_ENVELOPE_START}\n{b64_correct}\n{HARNESS_ENVELOPE_END}\n"
        is_match, _ = compare_outputs(env_correct, "[0, 1]", execution_contract="function")
        assert is_match is True

        # 2. Wrong output
        b64_wrong = base64.b64encode(b"[1, 2]").decode()
        env_wrong = f"\n{HARNESS_ENVELOPE_START}\n{b64_wrong}\n{HARNESS_ENVELOPE_END}\n"
        is_match, _ = compare_outputs(env_wrong, "[0, 1]", execution_contract="function")
        assert is_match is False

    def test_missing_output_fails_safely(self):
        """When candidate execution produces no envelope or empty output, grading fails safely."""
        empty_stdout = ""
        extracted, logs = extract_harness_output(empty_stdout, execution_contract="function")
        assert extracted is None

        is_match, _ = compare_outputs(empty_stdout, "[0, 1]", execution_contract="function", expected_token="any")
        assert is_match is False

    def test_malformed_output_fails_safely(self):
        """Malformed envelope content fails gracefully without crashing the evaluator."""
        # Malformed non-base64 characters inside envelope
        malformed_envelope = f"\n{HARNESS_ENVELOPE_START}\n!!!NOT_VALID_BASE64!!!\n{HARNESS_ENVELOPE_END}\n"
        extracted, _ = extract_harness_output(malformed_envelope, execution_contract="function")
        assert extracted is None

    def test_early_termination_without_usable_output_fails_safely(self):
        """Candidate code calls os._exit(0) before returning a value; stdout is empty and test fails."""
        import sys, subprocess
        code = """
def solution(nums, target):
    import os
    os._exit(0)
"""
        harness = build_python_function_harness(code, "solution")
        proc = subprocess.run([sys.executable, "-c", harness], input="[[2,7,11,15],9]", text=True, capture_output=True, timeout=5)
        assert proc.returncode == 0
        assert proc.stdout == ""

        ext, _ = extract_harness_output(proc.stdout, execution_contract="function")
        assert ext is None

    def test_python_and_javascript_behave_consistently_under_simplified_protocol(self):
        """Both Python and JavaScript harnesses emit clean Base64 envelopes and evaluate identically."""
        import sys, subprocess

        py_code = "def solution(x): return x * 3"
        py_harness = build_python_function_harness(py_code, "solution")
        py_proc = subprocess.run([sys.executable, "-c", py_harness], input="[7]", text=True, capture_output=True, timeout=5)
        assert py_proc.returncode == 0
        py_ext, _ = extract_harness_output(py_proc.stdout, execution_contract="function")
        assert py_ext == "21"
        assert compare_outputs(py_ext, "21", execution_contract="function")[0] is True

        js_code = "function solution(x) { return x * 3; }"
        js_harness = build_javascript_function_harness(js_code, "solution")
        js_proc = subprocess.run(["node", "-e", js_harness], input="[7]", text=True, capture_output=True, timeout=5)
        assert js_proc.returncode == 0
        js_ext, _ = extract_harness_output(js_proc.stdout, execution_contract="function")
        assert js_ext == "21"
        assert compare_outputs(js_ext, "21", execution_contract="function")[0] is True

    def test_infrastructure_errors_remain_distinguishable(self):
        """Infrastructure failures (e.g. 503) are never recorded as candidate code errors or passes."""
        sub_id = uuid.uuid4()
        mock_sub = MagicMock()
        mock_sub.id = sub_id
        mock_sub.programming_language = "python"
        mock_sub.execution_contract = "function"
        mock_sub.candidate_code = "def solution(): pass"
        mock_sub.test_cases_snapshot = [
            {"input": "[1]", "expected_output": "[1]", "is_hidden": False},
        ]
        mock_sub.save = AsyncMock()

        mock_client = MagicMock()
        mock_client.execute_code = AsyncMock(return_value=CodeExecutionResult(
            status="SERVICE_UNAVAILABLE",
            message="Sandbox daemon unreachable",
            execution_time=0.0,
        ))

        grader = DeterministicGradingService(execution_client=mock_client)

        async def _test():
            with patch("services.copilot.src.technical_coding.grading_service.TechnicalCodingSubmissionModel") as MockModel, \
                 patch("services.copilot.src.technical_coding.grading_service.TechnicalSubmissionService") as MockService:
                MockModel.get_or_none = AsyncMock(return_value=mock_sub)
                MockService.update_submission_grading_results = AsyncMock()

                res = await grader.grade_submission(submission_id=sub_id)
                assert res["status"] == "ERROR"
                assert "unreachable" in res["error"].lower()

                call_args = MockService.update_submission_grading_results.call_args[1]
                assert call_args["full_test_results"][0]["status"] == "INFRASTRUCTURE_ERROR"
                assert call_args["deterministic_score"] is None

        run_async(_test())

    def test_hidden_expected_outputs_remain_outside_sandbox_payload(self):
        """Verifies that the generated executable code sent to Piston never contains the expected output."""
        code = "def solution(x): return x"
        harness, is_wrapped = build_test_harness(
            language="python",
            contract="function",
            candidate_code=code,
            starter_code="def solution(x): pass",
        )
        # Expected output should never be in the harness source
        hidden_expected_output = "SECRET_SUPER_EXPECTED_RESULT_12345"
        assert hidden_expected_output not in harness
        assert "expected_output" not in harness


