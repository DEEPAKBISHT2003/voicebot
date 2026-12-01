import uuid
import time
import secrets
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Tuple
from loguru import logger

from services.copilot.src.technical_coding.constants import (
    SubmissionStatus,
    ExecutionStatus,
    GradingStatus,
    ExecutionContract,
)
from services.copilot.src.technical_coding.models import TechnicalCodingSubmissionModel
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
from services.copilot.src.technical_coding.piston_client import PistonClient, piston_client
from services.copilot.src.technical_coding.harness import build_test_harness
from services.copilot.src.technical_coding.output_comparator import (
    compare_outputs,
    extract_harness_output,
)


def calculate_deterministic_score(
    visible_passed: int,
    visible_total: int,
    hidden_passed: int,
    hidden_total: int,
    visible_weight: float = 0.30,
    hidden_weight: float = 0.70,
) -> Optional[int]:
    """
    Computes deterministic correctness score on a 0-100 integer scale:
    - Default weights: 30% visible test cases, 70% hidden test cases.
    - If only visible tests exist: 100% visible test score.
    - If only hidden tests exist: 100% hidden test score.
    - If no test cases exist: None (indicates automated testing is not configured).
    - Result is bounded in [0, 100].
    """
    total_tests = visible_total + hidden_total
    if total_tests == 0:
        return None

    if visible_total > 0 and hidden_total > 0:
        vis_ratio = visible_passed / visible_total
        hid_ratio = hidden_passed / hidden_total
        raw_score = (visible_weight * vis_ratio + hidden_weight * hid_ratio) * 100.0
    elif visible_total > 0 and hidden_total == 0:
        raw_score = (visible_passed / visible_total) * 100.0
    elif visible_total == 0 and hidden_total > 0:
        raw_score = (hidden_passed / hidden_total) * 100.0
    else:
        raw_score = 0.0

    score = round(raw_score)
    return max(0, min(100, score))


def build_candidate_safe_test_result(
    test_number: int,
    is_hidden: bool,
    passed: bool,
    status: str,
    executed: bool,
    input_val: Optional[str] = None,
    expected_output_val: Optional[str] = None,
    actual_output_val: Optional[str] = None,
    candidate_stdout_val: Optional[str] = None,
    execution_time_ms: int = 0,
    error_message: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Constructs candidate-safe test result payload via EXPLICIT ALLOWLISTING.
    
    Guarantees:
    - Hidden test inputs, expected outputs, actual outputs, stderr, and tracebacks
      are NEVER included in the candidate result structure.
    - Unexecuted tests truthfully declare executed=False.
    - Safe candidate debug stdout logs are included only for visible test cases.
    """
    if is_hidden:
        return {
            "test_number": test_number,
            "is_hidden": True,
            "passed": passed,
            "status": "PASSED" if passed else ("SKIPPED" if not executed else "FAILED"),
            "executed": executed,
        }

    res: Dict[str, Any] = {
        "test_number": test_number,
        "is_hidden": False,
        "passed": passed,
        "status": status,
        "executed": executed,
        "input": input_val or "",
        "expected_output": expected_output_val or "",
        "actual_output": actual_output_val,
        "execution_time_ms": execution_time_ms,
        "error_message": error_message if not passed else None,
    }
    if candidate_stdout_val:
        res["candidate_stdout"] = candidate_stdout_val
    return res


class DeterministicGradingService:
    """
    Executes and deterministically grades candidate submissions against snapshotted test cases.
    
    Guarantees:
    - Never executes candidate code in the FastAPI process or host shell.
    - Uses submission's snapshotted test cases and frozen question context.
    - Isolates candidate-safe results from full interviewer diagnostics (zero hidden test leakage).
    - Distinguishes sandbox infrastructure failures from candidate code failures.
    - Cryptographically authenticates output envelopes with per-test tokens and SHA-256 HMACs.
    - Candidate print/console.log statements cannot spoof or corrupt machine-readable results.
    - Never logs candidate source code, stdin, or hidden test inputs/outputs.
    """

    def __init__(self, execution_client: Optional[PistonClient] = None):
        self.execution_client = execution_client or piston_client

    async def grade_submission(
        self,
        submission_id: uuid.UUID,
    ) -> Dict[str, Any]:
        """
        Main entrypoint for evaluating a candidate submission snapshot.
        1. Retrieves immutable submission record and frozen snapshots.
        2. Synthesizes language-specific execution harness.
        3. Executes all visible and hidden test cases against isolated sandbox.
        4. Compares outputs deterministically.
        5. Computes score and partitions candidate vs interviewer results.
        6. Persists updates via TechnicalSubmissionService controlled boundary.
        """
        submission = await TechnicalCodingSubmissionModel.get_or_none(id=submission_id)
        if not submission:
            logger.error(f"[DeterministicGrader] Submission {submission_id} not found.")
            raise ValueError(f"Submission {submission_id} not found.")

        # Update status to RUNNING_TESTS
        submission.status = SubmissionStatus.RUNNING_TESTS.value
        submission.execution_status = ExecutionStatus.RUNNING.value
        submission.grading_status = GradingStatus.PENDING.value
        await submission.save()

        lang = submission.programming_language
        contract = submission.execution_contract or ExecutionContract.FUNCTION.value
        candidate_code = submission.candidate_code
        q_snapshot = submission.question_snapshot or {}
        test_cases = submission.test_cases_snapshot or []

        # Extract starter code if available for entrypoint derivation
        starter_code_dict = q_snapshot.get("starter_code") or {}
        starter_code = starter_code_dict.get(lang) if isinstance(starter_code_dict, dict) else None

        candidate_results: List[Dict[str, Any]] = []
        full_results: List[Dict[str, Any]] = []

        visible_total = 0
        visible_passed = 0
        hidden_total = 0
        hidden_passed = 0
        actual_piston_executions = 0
        total_exec_time_ms = 0
        has_compilation_error = False
        cached_compilation_error_msg: Optional[str] = None
        infrastructure_failure: Optional[str] = None
        interrupted_at_index: Optional[int] = None

        req_prefix = str(submission_id)[:8]

        for idx, tc in enumerate(test_cases):
            test_num = idx + 1

            # Validate test case structure
            if not isinstance(tc, dict) or "expected_output" not in tc:
                is_hidden = bool(tc.get("is_hidden", False)) if isinstance(tc, dict) else False
                if is_hidden:
                    hidden_total += 1
                else:
                    visible_total += 1

                full_tc = {
                    "test_number": test_num,
                    "is_hidden": is_hidden,
                    "passed": False,
                    "status": "INVALID_TEST_CASE",
                    "executed": False,
                    "input": str(tc.get("input", "")) if isinstance(tc, dict) else "",
                    "expected_output": str(tc.get("expected_output", "")) if isinstance(tc, dict) else "",
                    "actual_output": None,
                    "candidate_stdout": None,
                    "execution_time_ms": 0,
                    "error_message": "Malformed test case definition.",
                }
                full_results.append(full_tc)
                candidate_results.append(
                    build_candidate_safe_test_result(
                        test_number=test_num,
                        is_hidden=is_hidden,
                        passed=False,
                        status="INVALID_TEST_CASE",
                        executed=False,
                        input_val=full_tc["input"],
                        expected_output_val=full_tc["expected_output"],
                        error_message="Malformed test case definition.",
                    )
                )
                continue

            tc_input = str(tc.get("input", ""))
            tc_expected = str(tc.get("expected_output", ""))
            is_hidden = bool(tc.get("is_hidden", False))

            if is_hidden:
                hidden_total += 1
            else:
                visible_total += 1

            # Circuit breaker: unexecuted subsequent test cases after compilation error
            if has_compilation_error:
                full_tc = {
                    "test_number": test_num,
                    "is_hidden": is_hidden,
                    "passed": False,
                    "status": "SKIPPED_COMPILATION_ERROR",
                    "executed": False,
                    "input": tc_input,
                    "expected_output": tc_expected,
                    "actual_output": None,
                    "candidate_stdout": None,
                    "execution_time_ms": 0,
                    "error_message": "Skipped due to prior compilation/syntax error.",
                }
                full_results.append(full_tc)
                candidate_results.append(
                    build_candidate_safe_test_result(
                        test_number=test_num,
                        is_hidden=is_hidden,
                        passed=False,
                        status="SKIPPED",
                        executed=False,
                        input_val=tc_input,
                        expected_output_val=tc_expected,
                        error_message="Skipped due to syntax error.",
                    )
                )
                continue

            # Generate fresh, unguessable single-use token for this test case
            run_token = secrets.token_hex(16)

            # Build runner harness for this execution
            try:
                executable_code, is_wrapped = build_test_harness(
                    language=lang,
                    contract=contract,
                    candidate_code=candidate_code,
                    starter_code=starter_code,
                    run_token=run_token,
                )
            except Exception as e:
                logger.error(f"[DeterministicGrader] Harness generation failed on test {test_num}: {type(e).__name__}")
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=submission_id,
                    status=SubmissionStatus.ERROR.value,
                    execution_status=ExecutionStatus.ERROR.value,
                    grading_status=GradingStatus.ERROR.value,
                    deterministic_score=None,
                    tests_total=len(test_cases),
                    tests_passed=0,
                    visible_tests_passed=0,
                    visible_tests_total=0,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[],
                    full_test_results=[],
                    error_details=f"Harness generation failure: {str(e)}",
                    graded_at=None,
                )
                return {
                    "success": False,
                    "status": SubmissionStatus.ERROR.value,
                    "error": f"Harness generation failure: {str(e)}",
                }

            # Execute test case against Piston sandbox
            t_start = time.perf_counter()
            exec_res = await self.execution_client.execute_code(
                language=lang,
                source_code=executable_code,
                stdin=tc_input,
                request_id=f"grade-{req_prefix}-{test_num}",
            )
            exec_duration_ms = int((time.perf_counter() - t_start) * 1000)
            total_exec_time_ms += exec_duration_ms
            actual_piston_executions += 1

            # 1. Check for infrastructure failures (service unavailable / gateway timeout)
            if exec_res.status == "SERVICE_UNAVAILABLE":
                infrastructure_failure = exec_res.message or "Execution sandbox service unavailable."
                interrupted_at_index = idx
                logger.warning(
                    f"[DeterministicGrader] Infrastructure failure on test {test_num} for submission {submission_id}: {infrastructure_failure}"
                )
                full_tc = {
                    "test_number": test_num,
                    "is_hidden": is_hidden,
                    "passed": False,
                    "status": "INFRASTRUCTURE_ERROR",
                    "executed": True,
                    "input": tc_input,
                    "expected_output": tc_expected,
                    "actual_output": None,
                    "candidate_stdout": None,
                    "execution_time_ms": exec_duration_ms,
                    "error_message": infrastructure_failure,
                }
                full_results.append(full_tc)
                candidate_results.append(
                    build_candidate_safe_test_result(
                        test_number=test_num,
                        is_hidden=is_hidden,
                        passed=False,
                        status="INFRASTRUCTURE_ERROR",
                        executed=True,
                        input_val=tc_input,
                        expected_output_val=tc_expected,
                        execution_time_ms=exec_duration_ms,
                        error_message="Execution service unavailable. Please retry.",
                    )
                )
                break

            # 2. Check for compilation error
            if exec_res.status == "COMPILATION_ERROR":
                has_compilation_error = True
                cached_compilation_error_msg = exec_res.compile_output or exec_res.message or "Compilation error."
                full_tc = {
                    "test_number": test_num,
                    "is_hidden": is_hidden,
                    "passed": False,
                    "status": "COMPILATION_ERROR",
                    "executed": True,
                    "input": tc_input,
                    "expected_output": tc_expected,
                    "actual_output": None,
                    "candidate_stdout": None,
                    "execution_time_ms": exec_duration_ms,
                    "error_message": cached_compilation_error_msg,
                }
                full_results.append(full_tc)
                candidate_results.append(
                    build_candidate_safe_test_result(
                        test_number=test_num,
                        is_hidden=is_hidden,
                        passed=False,
                        status="COMPILATION_ERROR",
                        executed=True,
                        input_val=tc_input,
                        expected_output_val=tc_expected,
                        execution_time_ms=exec_duration_ms,
                        error_message=cached_compilation_error_msg,
                    )
                )
                continue

            # 3. Check for execution errors (timeout, runtime error, output limit)
            if exec_res.status != "ACCEPTED":
                err_msg = exec_res.stderr or exec_res.message or f"Execution failed ({exec_res.status})"
                _, cand_logs = extract_harness_output(
                    exec_res.stdout,
                    execution_contract=contract,
                    expected_token=run_token,
                )
                full_tc = {
                    "test_number": test_num,
                    "is_hidden": is_hidden,
                    "passed": False,
                    "status": exec_res.status,
                    "executed": True,
                    "input": tc_input,
                    "expected_output": tc_expected,
                    "actual_output": exec_res.stdout,
                    "candidate_stdout": cand_logs,
                    "execution_time_ms": exec_duration_ms,
                    "error_message": err_msg,
                }
                full_results.append(full_tc)
                candidate_results.append(
                    build_candidate_safe_test_result(
                        test_number=test_num,
                        is_hidden=is_hidden,
                        passed=False,
                        status=exec_res.status,
                        executed=True,
                        input_val=tc_input,
                        expected_output_val=tc_expected,
                        actual_output_val=exec_res.stdout,
                        candidate_stdout_val=cand_logs,
                        execution_time_ms=exec_duration_ms,
                        error_message=err_msg,
                    )
                )
                continue

            # 4. Successful execution - extract payload and candidate debug stdout with token authentication
            result_payload, cand_logs = extract_harness_output(
                exec_res.stdout,
                execution_contract=contract,
                expected_token=run_token,
            )
            if result_payload is None:
                is_match, norm_actual = False, None
            else:
                is_match, norm_actual = compare_outputs(
                    actual=result_payload,
                    expected=tc_expected,
                    execution_contract=contract,
                    expected_token=None,
                )

            if is_match:
                if is_hidden:
                    hidden_passed += 1
                else:
                    visible_passed += 1

            tc_status = "PASSED" if is_match else "FAILED"

            full_tc = {
                "test_number": test_num,
                "is_hidden": is_hidden,
                "passed": is_match,
                "status": tc_status,
                "executed": True,
                "input": tc_input,
                "expected_output": tc_expected,
                "actual_output": norm_actual,
                "candidate_stdout": cand_logs,
                "execution_time_ms": exec_duration_ms,
                "error_message": None if is_match else "Output mismatch",
            }
            full_results.append(full_tc)
            candidate_results.append(
                build_candidate_safe_test_result(
                    test_number=test_num,
                    is_hidden=is_hidden,
                    passed=is_match,
                    status=tc_status,
                    executed=True,
                    input_val=tc_input,
                    expected_output_val=tc_expected,
                    actual_output_val=norm_actual,
                    candidate_stdout_val=cand_logs,
                    execution_time_ms=exec_duration_ms,
                    error_message=None if is_match else "Output mismatch",
                )
            )

        # Handle infrastructure failure during test execution
        if infrastructure_failure:
            logger.warning(
                f"[DeterministicGrader] Submission {submission_id} interrupted due to infrastructure failure: {infrastructure_failure}"
            )
            if interrupted_at_index is not None:
                for rem_idx in range(interrupted_at_index + 1, len(test_cases)):
                    rem_tc = test_cases[rem_idx]
                    rem_num = rem_idx + 1
                    rem_is_hidden = bool(rem_tc.get("is_hidden", False)) if isinstance(rem_tc, dict) else False
                    if rem_is_hidden:
                        hidden_total += 1
                    else:
                        visible_total += 1

                    full_results.append({
                        "test_number": rem_num,
                        "is_hidden": rem_is_hidden,
                        "passed": False,
                        "status": "SKIPPED_INFRASTRUCTURE_ERROR",
                        "executed": False,
                        "input": str(rem_tc.get("input", "")) if isinstance(rem_tc, dict) else "",
                        "expected_output": str(rem_tc.get("expected_output", "")) if isinstance(rem_tc, dict) else "",
                        "actual_output": None,
                        "candidate_stdout": None,
                        "execution_time_ms": 0,
                        "error_message": "Execution aborted due to sandbox outage.",
                    })
                    candidate_results.append(
                        build_candidate_safe_test_result(
                            test_number=rem_num,
                            is_hidden=rem_is_hidden,
                            passed=False,
                            status="SKIPPED",
                            executed=False,
                            input_val=str(rem_tc.get("input", "")) if isinstance(rem_tc, dict) else "",
                            expected_output_val=str(rem_tc.get("expected_output", "")) if isinstance(rem_tc, dict) else "",
                            error_message="Execution aborted due to sandbox outage.",
                        )
                    )

            await TechnicalSubmissionService.update_submission_grading_results(
                submission_id=submission_id,
                status=SubmissionStatus.ERROR.value,
                execution_status=ExecutionStatus.ERROR.value,
                grading_status=GradingStatus.ERROR.value,
                deterministic_score=None,
                tests_total=len(test_cases),
                tests_passed=visible_passed + hidden_passed,
                visible_tests_passed=visible_passed,
                visible_tests_total=visible_total,
                hidden_tests_passed=hidden_passed,
                hidden_tests_total=hidden_total,
                candidate_test_results=candidate_results,
                full_test_results=full_results,
                total_execution_time_ms=total_exec_time_ms,
                error_details=f"Infrastructure outage: {infrastructure_failure}",
                graded_at=None,
            )
            return {
                "success": False,
                "status": SubmissionStatus.ERROR.value,
                "deterministic_score": None,
                "tests_executed": actual_piston_executions,
                "tests_total": len(test_cases),
                "error": infrastructure_failure,
                "candidate_test_results": candidate_results,
                "full_test_results": full_results,
            }

        # Calculate final deterministic score
        total_passed = visible_passed + hidden_passed
        total_tests_count = visible_total + hidden_total

        if total_tests_count == 0:
            score = None
            grading_status = None
        else:
            score = calculate_deterministic_score(
                visible_passed=visible_passed,
                visible_total=visible_total,
                hidden_passed=hidden_passed,
                hidden_total=hidden_total,
            )
            if total_passed == total_tests_count:
                grading_status = GradingStatus.PASSED.value
            elif total_passed > 0:
                grading_status = GradingStatus.PARTIAL.value
            else:
                grading_status = GradingStatus.FAILED.value

        execution_status = (
            ExecutionStatus.FAILED.value if has_compilation_error else ExecutionStatus.SUCCESS.value
        )

        now = datetime.now(timezone.utc)

        await TechnicalSubmissionService.update_submission_grading_results(
            submission_id=submission_id,
            status=SubmissionStatus.GRADED.value,
            execution_status=execution_status,
            grading_status=grading_status,
            deterministic_score=score,
            tests_total=total_tests_count,
            tests_passed=total_passed,
            visible_tests_passed=visible_passed,
            visible_tests_total=visible_total,
            hidden_tests_passed=hidden_passed,
            hidden_tests_total=hidden_total,
            candidate_test_results=candidate_results,
            full_test_results=full_results,
            total_execution_time_ms=total_exec_time_ms,
            error_details=cached_compilation_error_msg if has_compilation_error else None,
            graded_at=now,
        )

        logger.info(
            f"[DeterministicGrader] Submission {submission_id} graded: "
            f"score={score}% ({total_passed}/{total_tests_count} passed, {actual_piston_executions} executed), "
            f"visible={visible_passed}/{visible_total}, hidden={hidden_passed}/{hidden_total}, "
            f"duration={total_exec_time_ms}ms"
        )

        return {
            "success": True,
            "status": SubmissionStatus.GRADED.value,
            "deterministic_score": score,
            "grading_status": grading_status,
            "tests_passed": total_passed,
            "tests_total": total_tests_count,
            "tests_executed": actual_piston_executions,
            "visible_tests_passed": visible_passed,
            "visible_tests_total": visible_total,
            "hidden_tests_passed": hidden_passed,
            "hidden_tests_total": hidden_total,
            "candidate_test_results": candidate_results,
            "full_test_results": full_results,
        }


# Global singleton instance
deterministic_grading_service = DeterministicGradingService()
