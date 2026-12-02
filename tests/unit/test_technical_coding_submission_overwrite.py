import asyncio
import json
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from tortoise import Tortoise

from services.copilot.src.technical_coding.constants import (
    EvaluationStatus,
    ExecutionStatus,
    GradingStatus,
    QuestionStatus,
    SubmissionStatus,
    TechnicalSessionStatus,
)
from services.copilot.src.technical_coding.evaluation_service import TechnicalEvaluationService
from services.copilot.src.technical_coding.models import (
    TechnicalCodingEvaluationModel,
    TechnicalCodingQuestionModel,
    TechnicalCodingSessionModel,
    TechnicalCodingSubmissionModel,
)
from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService


async def _init_live_sqlite_db():
    await Tortoise.init(
        db_url="sqlite://:memory:",
        modules={
            "models": [
                "services.interview.src.models.interview",
                "services.copilot.src.models.copilot",
                "services.auth.src.models.user",
                "services.copilot.src.technical_coding.models",
            ]
        },
    )
    await Tortoise.generate_schemas()


async def _seed_session_and_question():
    copilot_sid = uuid.uuid4()
    tech_session = await TechnicalCodingSessionModel.create(
        id=uuid.uuid4(),
        copilot_session_id=copilot_sid,
        status=TechnicalSessionStatus.IN_PROGRESS.value,
        configuration={
            "languages": ["python", "javascript"],
            "runtime_languages": ["python", "javascript"],
            "query_languages": [],
        },
    )
    question = await TechnicalCodingQuestionModel.create(
        id=uuid.uuid4(),
        technical_session_id=tech_session.id,
        question_number=1,
        title="Two Sum",
        description="Return indices of two numbers adding to target.",
        difficulty="easy",
        topic="arrays",
        status=QuestionStatus.PUBLISHED.value,
        question_data={
            "supported_languages": ["python", "javascript"],
            "visible_test_cases": [{"input": "1", "expected_output": "1"}],
            "hidden_test_cases": [{"input": "2", "expected_output": "2"}],
            "starter_code": {"python": "def solve(): pass", "javascript": "function solve() {}"},
        },
    )
    return tech_session, question


class TestLiveDBSubmissionOverwriteAndEvaluationFencing:
    """
    Live SQLite Tortoise ORM integration tests for submission overwrite,
    row locking/concurrency, idempotency, and stale evaluation fencing.
    """

    def test_live_db_overwrite_preserves_id_replaces_code_and_resets_grading_and_evaluation(self):
        async def _test():
            await _init_live_sqlite_db()
            try:
                tech_session, question = await _seed_session_and_question()

                # 1. Initial submission creates 1 record (submission_number=1)
                sub1, is_replay1 = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="python",
                    candidate_code="def solve(): return 1",
                    idempotency_key="idem-1",
                )
                assert is_replay1 is False
                assert sub1.submission_number == 1
                assert await TechnicalCodingSubmissionModel.filter(question_id=question.id).count() == 1

                # Simulate grading + completed evaluation for sub1
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub1.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=100,
                    tests_total=2,
                    tests_passed=2,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=1,
                    hidden_tests_total=1,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}, {"passed": True}],
                    total_execution_time_ms=42,
                    graded_at=datetime.now(timezone.utc),
                )
                eval_rec = await TechnicalCodingEvaluationModel.create(
                    submission_id=sub1.id,
                    status=EvaluationStatus.COMPLETED.value,
                    code_quality_score=9,
                    problem_solving_score=9,
                    algorithmic_efficiency_score=9,
                    overall_qualitative_score=9,
                    feedback="Old feedback",
                    evaluated_at=datetime.now(timezone.utc),
                    duration_ms=500,
                )

                # 2. Resubmission with new code/language/key updates same record ID
                sub2, is_replay2 = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="javascript",
                    candidate_code="function solve() { return 2; }",
                    idempotency_key="idem-2",
                )
                assert is_replay2 is False
                assert sub2.id == sub1.id
                assert sub2.submission_number == 1
                assert await TechnicalCodingSubmissionModel.filter(question_id=question.id).count() == 1
                assert sub2.candidate_code == "function solve() { return 2; }"
                assert sub2.programming_language == "javascript"
                assert sub2.status == SubmissionStatus.SUBMITTED.value
                assert sub2.execution_status == ExecutionStatus.PENDING.value
                assert sub2.grading_status == GradingStatus.PENDING.value
                assert sub2.deterministic_score is None
                assert sub2.tests_passed == 0
                assert sub2.tests_total == 0
                assert sub2.graded_at is None
                assert sub2.candidate_test_results == []
                assert sub2.full_test_results == []

                # 3. Mark graded and dispatch fresh evaluation -> resets linked evaluation to PENDING
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub2.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=80,
                    tests_total=2,
                    tests_passed=1,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=0,
                    hidden_tests_total=1,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}, {"passed": False}],
                    graded_at=datetime.now(timezone.utc),
                )
                updated_sub2 = await TechnicalSubmissionService.get_submission_by_id(sub2.id)
                with patch.object(TechnicalEvaluationService, "evaluate_submission_async", AsyncMock()), \
                     patch.object(TechnicalEvaluationService, "_safe_broadcast_event", AsyncMock()):
                    reset_eval = await TechnicalEvaluationService.dispatch_evaluation(updated_sub2, reset_existing=True)

                assert reset_eval is not None
                assert reset_eval.id == eval_rec.id
                assert reset_eval.status == EvaluationStatus.PENDING.value
                assert reset_eval.overall_qualitative_score is None
                assert reset_eval.code_quality_score is None
                assert reset_eval.feedback is None
                assert reset_eval.evaluated_at is None

                # 4. Identical idempotent replay does not trigger another evaluation
                sub_replay, is_replay3 = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="javascript",
                    candidate_code="function solve() { return 2; }",
                    idempotency_key="idem-2",
                )
                assert is_replay3 is True
                assert sub_replay.id == sub1.id

                # 5. Reusing idempotency key with changed payload raises conflict
                with pytest.raises(ValueError, match="Idempotency conflict"):
                    await TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=tech_session.id,
                        question_id=question.id,
                        programming_language="javascript",
                        candidate_code="function solve() { return 999; }",
                        idempotency_key="idem-2",
                    )
            finally:
                await Tortoise.close_connections()

        asyncio.run(_test())

    def test_live_db_concurrent_first_submissions_and_resubmissions_create_only_one_record(self):
        async def _test():
            await _init_live_sqlite_db()
            try:
                tech_session, question = await _seed_session_and_question()

                # Concurrent initial submissions
                r1, r2 = await asyncio.gather(
                    TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=tech_session.id,
                        question_id=question.id,
                        programming_language="python",
                        candidate_code="def solve(): return 'a'",
                        idempotency_key="conc-1",
                    ),
                    TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=tech_session.id,
                        question_id=question.id,
                        programming_language="python",
                        candidate_code="def solve(): return 'b'",
                        idempotency_key="conc-2",
                    ),
                )
                assert r1[0].id == r2[0].id
                assert await TechnicalCodingSubmissionModel.filter(question_id=question.id).count() == 1

                # Concurrent resubmissions
                r3, r4 = await asyncio.gather(
                    TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=tech_session.id,
                        question_id=question.id,
                        programming_language="python",
                        candidate_code="def solve(): return 'c'",
                        idempotency_key="conc-3",
                    ),
                    TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=tech_session.id,
                        question_id=question.id,
                        programming_language="javascript",
                        candidate_code="function solve() { return 'd'; }",
                        idempotency_key="conc-4",
                    ),
                )
                assert r3[0].id == r4[0].id == r1[0].id
                assert await TechnicalCodingSubmissionModel.filter(question_id=question.id).count() == 1
            finally:
                await Tortoise.close_connections()

        asyncio.run(_test())

    def test_live_db_stale_in_flight_evaluation_cannot_overwrite_newer_evaluation_and_failure_preserves_answer(self):
        async def _test():
            await _init_live_sqlite_db()
            try:
                tech_session, question = await _seed_session_and_question()

                sub, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'v1'",
                    idempotency_key="eval-race-1",
                )
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=100,
                    tests_total=1,
                    tests_passed=1,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}],
                    graded_at=datetime.now(timezone.utc),
                )

                old_started = asyncio.Event()
                allow_old_finish = asyncio.Event()

                async def slow_old_llm(**kwargs):
                    old_started.set()
                    await allow_old_finish.wait()
                    msg = MagicMock(
                        content=json.dumps(
                            {
                                "dimensions": {
                                    "problem_solving": {"score": 2, "explanation": "old"},
                                    "code_quality": {"score": 2, "explanation": "old"},
                                    "time_complexity": {"score": 2, "explanation": "old"},
                                    "space_complexity": {"score": 2, "explanation": "old"},
                                }
                            }
                        )
                    )
                    resp = MagicMock()
                    resp.choices = [MagicMock(message=msg)]
                    resp.usage = None
                    return resp

                old_client = MagicMock()
                old_client.chat.completions.create = AsyncMock(side_effect=slow_old_llm)
                old_svc = TechnicalEvaluationService(client=old_client)

                await TechnicalCodingEvaluationModel.create(
                    submission_id=sub.id,
                    status=EvaluationStatus.PENDING.value,
                    evaluation_data={"retry_count": 0, "retry_eligible": True},
                )

                old_task = asyncio.create_task(old_svc.evaluate_submission(sub.id))
                await old_started.wait()

                # Candidate overwrites answer while old LLM call is still in-flight
                sub_v2, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'v2'",
                    idempotency_key="eval-race-2",
                )
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub_v2.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=100,
                    tests_total=1,
                    tests_passed=1,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}],
                    graded_at=datetime.now(timezone.utc),
                )
                with patch.object(TechnicalEvaluationService, "evaluate_submission_async", AsyncMock()), \
                     patch.object(TechnicalEvaluationService, "_safe_broadcast_event", AsyncMock()):
                    updated_sub_v2 = await TechnicalSubmissionService.get_submission_by_id(sub_v2.id)
                    await TechnicalEvaluationService.dispatch_evaluation(updated_sub_v2, reset_existing=True)

                # New evaluation completes with score 9
                async def fast_new_llm(**kwargs):
                    msg = MagicMock(
                        content=json.dumps(
                            {
                                "dimensions": {
                                    "problem_solving": {"score": 9, "explanation": "new"},
                                    "code_quality": {"score": 9, "explanation": "new"},
                                    "time_complexity": {"score": 9, "explanation": "new"},
                                    "space_complexity": {"score": 9, "explanation": "new"},
                                }
                            }
                        )
                    )
                    resp = MagicMock()
                    resp.choices = [MagicMock(message=msg)]
                    resp.usage = None
                    return resp

                new_client = MagicMock()
                new_client.chat.completions.create = AsyncMock(side_effect=fast_new_llm)
                new_svc = TechnicalEvaluationService(client=new_client)
                await new_svc.evaluate_submission(sub_v2.id)

                # Now let old_task finish; its write must be fenced out
                allow_old_finish.set()
                await old_task

                final_eval = await TechnicalCodingEvaluationModel.get(submission_id=sub.id)
                assert final_eval.status == EvaluationStatus.COMPLETED.value
                assert final_eval.overall_qualitative_score == 9

                # Evaluation failure preserves latest accepted answer
                fail_client = MagicMock()
                fail_client.chat.completions.create = AsyncMock(side_effect=RuntimeError("LLM down"))
                fail_svc = TechnicalEvaluationService(client=fail_client)
                await fail_svc.evaluate_submission(sub_v2.id, force_recheck=True)

                latest_sub = await TechnicalCodingSubmissionModel.get(id=sub.id)
                assert latest_sub.candidate_code == "def solve(): return 'v2'"
            finally:
                await Tortoise.close_connections()

        asyncio.run(_test())

    def test_live_db_old_evaluation_finishing_while_newer_evaluation_is_running_is_fenced(self):
        async def _test():
            await _init_live_sqlite_db()
            try:
                tech_session, question = await _seed_session_and_question()
                sub, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'v1'",
                    idempotency_key="fence-race-1",
                )
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=100,
                    tests_total=1,
                    tests_passed=1,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}],
                    graded_at=datetime.now(timezone.utc),
                )

                old_started = asyncio.Event()
                allow_old_finish = asyncio.Event()
                new_started = asyncio.Event()
                allow_new_finish = asyncio.Event()

                async def slow_old_llm(**kwargs):
                    old_started.set()
                    await allow_old_finish.wait()
                    msg = MagicMock(
                        content=json.dumps(
                            {
                                "dimensions": {
                                    "problem_solving": {"score": 1, "explanation": "stale"},
                                    "code_quality": {"score": 1, "explanation": "stale"},
                                    "time_complexity": {"score": 1, "explanation": "stale"},
                                    "space_complexity": {"score": 1, "explanation": "stale"},
                                }
                            }
                        )
                    )
                    resp = MagicMock()
                    resp.choices = [MagicMock(message=msg)]
                    resp.usage = None
                    return resp

                async def slow_new_llm(**kwargs):
                    new_started.set()
                    await allow_new_finish.wait()
                    msg = MagicMock(
                        content=json.dumps(
                            {
                                "dimensions": {
                                    "problem_solving": {"score": 10, "explanation": "fresh"},
                                    "code_quality": {"score": 10, "explanation": "fresh"},
                                    "time_complexity": {"score": 10, "explanation": "fresh"},
                                    "space_complexity": {"score": 10, "explanation": "fresh"},
                                }
                            }
                        )
                    )
                    resp = MagicMock()
                    resp.choices = [MagicMock(message=msg)]
                    resp.usage = None
                    return resp

                old_client = MagicMock()
                old_client.chat.completions.create = AsyncMock(side_effect=slow_old_llm)
                old_svc = TechnicalEvaluationService(client=old_client)

                await TechnicalCodingEvaluationModel.create(
                    submission_id=sub.id,
                    status=EvaluationStatus.PENDING.value,
                    evaluation_data={"retry_count": 0, "retry_eligible": True, "generation_token": "gen-1"},
                )

                old_task = asyncio.create_task(old_svc.evaluate_submission(sub.id))
                await old_started.wait()

                # Overwrite submission and reset evaluation with gen-2 while old_task is in flight
                sub_v2, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'v2'",
                    idempotency_key="fence-race-2",
                )
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub_v2.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=100,
                    tests_total=1,
                    tests_passed=1,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}],
                    graded_at=datetime.now(timezone.utc),
                )
                with patch.object(TechnicalEvaluationService, "evaluate_submission_async", AsyncMock()), \
                     patch.object(TechnicalEvaluationService, "_safe_broadcast_event", AsyncMock()):
                    updated_sub_v2 = await TechnicalSubmissionService.get_submission_by_id(sub_v2.id)
                    await TechnicalEvaluationService.dispatch_evaluation(updated_sub_v2, reset_existing=True)

                # Start newer evaluation (stays RUNNING)
                new_client = MagicMock()
                new_client.chat.completions.create = AsyncMock(side_effect=slow_new_llm)
                new_svc = TechnicalEvaluationService(client=new_client)
                new_task = asyncio.create_task(new_svc.evaluate_submission(sub_v2.id))
                await new_started.wait()

                # Let old_task complete WHILE new_task is still RUNNING
                allow_old_finish.set()
                await old_task

                mid_eval = await TechnicalCodingEvaluationModel.get(submission_id=sub.id)
                assert mid_eval.status == EvaluationStatus.RUNNING.value
                assert mid_eval.overall_qualitative_score is None

                # Let new_task complete
                allow_new_finish.set()
                await new_task

                final_eval = await TechnicalCodingEvaluationModel.get(submission_id=sub.id)
                assert final_eval.status == EvaluationStatus.COMPLETED.value
                assert final_eval.overall_qualitative_score == 10
            finally:
                await Tortoise.close_connections()

        asyncio.run(_test())

    def test_live_db_old_evaluation_failure_after_new_reset_cannot_corrupt_new_evaluation(self):
        async def _test():
            await _init_live_sqlite_db()
            try:
                tech_session, question = await _seed_session_and_question()
                sub, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'v1'",
                    idempotency_key="fail-race-1",
                )
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=100,
                    tests_total=1,
                    tests_passed=1,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}],
                    graded_at=datetime.now(timezone.utc),
                )

                old_started = asyncio.Event()
                allow_old_fail = asyncio.Event()

                async def failing_old_llm(**kwargs):
                    old_started.set()
                    await allow_old_fail.wait()
                    raise asyncio.TimeoutError("Old LLM timed out")

                old_client = MagicMock()
                old_client.chat.completions.create = AsyncMock(side_effect=failing_old_llm)
                old_svc = TechnicalEvaluationService(client=old_client)

                await TechnicalCodingEvaluationModel.create(
                    submission_id=sub.id,
                    status=EvaluationStatus.PENDING.value,
                    evaluation_data={"retry_count": 0, "retry_eligible": True, "generation_token": "gen-old"},
                )

                old_task = asyncio.create_task(old_svc.evaluate_submission(sub.id))
                await old_started.wait()

                # Overwrite submission and reset evaluation while old_task is still in-flight
                sub_v2, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=question.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'v2'",
                    idempotency_key="fail-race-2",
                )
                await TechnicalSubmissionService.update_submission_grading_results(
                    submission_id=sub_v2.id,
                    status=SubmissionStatus.GRADED.value,
                    execution_status=ExecutionStatus.SUCCESS.value,
                    grading_status=GradingStatus.PASSED.value,
                    deterministic_score=100,
                    tests_total=1,
                    tests_passed=1,
                    visible_tests_passed=1,
                    visible_tests_total=1,
                    hidden_tests_passed=0,
                    hidden_tests_total=0,
                    candidate_test_results=[{"passed": True}],
                    full_test_results=[{"passed": True}],
                    graded_at=datetime.now(timezone.utc),
                )
                with patch.object(TechnicalEvaluationService, "evaluate_submission_async", AsyncMock()), \
                     patch.object(TechnicalEvaluationService, "_safe_broadcast_event", AsyncMock()):
                    updated_sub_v2 = await TechnicalSubmissionService.get_submission_by_id(sub_v2.id)
                    await TechnicalEvaluationService.dispatch_evaluation(updated_sub_v2, reset_existing=True)

                # Start & hold newer evaluation in RUNNING state
                new_started = asyncio.Event()
                allow_new_finish = asyncio.Event()

                async def slow_new_llm(**kwargs):
                    new_started.set()
                    await allow_new_finish.wait()
                    msg = MagicMock(
                        content=json.dumps(
                            {
                                "dimensions": {
                                    "problem_solving": {"score": 8, "explanation": "good"},
                                    "code_quality": {"score": 8, "explanation": "good"},
                                    "time_complexity": {"score": 8, "explanation": "good"},
                                    "space_complexity": {"score": 8, "explanation": "good"},
                                }
                            }
                        )
                    )
                    resp = MagicMock()
                    resp.choices = [MagicMock(message=msg)]
                    resp.usage = None
                    return resp

                new_client = MagicMock()
                new_client.chat.completions.create = AsyncMock(side_effect=slow_new_llm)
                new_svc = TechnicalEvaluationService(client=new_client)
                new_task = asyncio.create_task(new_svc.evaluate_submission(sub_v2.id))
                await new_started.wait()

                # Let old_task fail while new_task is RUNNING; _persist_failure must be fenced out
                allow_old_fail.set()
                await old_task

                mid_eval = await TechnicalCodingEvaluationModel.get(submission_id=sub.id)
                assert mid_eval.status == EvaluationStatus.RUNNING.value
                assert mid_eval.error_message is None

                # Let new_task finish; new evaluation completes cleanly
                allow_new_finish.set()
                await new_task

                final_eval = await TechnicalCodingEvaluationModel.get(submission_id=sub.id)
                assert final_eval.status == EvaluationStatus.COMPLETED.value
                assert final_eval.overall_qualitative_score == 8
                assert final_eval.error_message is None
            finally:
                await Tortoise.close_connections()

        asyncio.run(_test())

    def test_live_db_question_api_hydrates_submission_states_without_history(self):
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService

        async def _test():
            await _init_live_sqlite_db()
            try:
                tech_session, q1 = await _seed_session_and_question()
                q2 = await TechnicalCodingQuestionModel.create(
                    id=uuid.uuid4(),
                    technical_session_id=tech_session.id,
                    question_number=2,
                    title="Valid Parentheses",
                    description="Check balanced brackets.",
                    difficulty="medium",
                    topic="arrays",
                    status=QuestionStatus.APPROVED.value,
                    question_data={"supported_languages": ["python"]},
                )

                # Before any submission -> both NOT_SUBMITTED
                initial = await TechnicalQuestionService.serialize_questions_with_submission_state(
                    tech_session.id, [q1, q2]
                )
                assert initial[0]["submission_state"] == "NOT_SUBMITTED"
                assert initial[0]["latest_submission"] is None
                assert initial[1]["submission_state"] == "NOT_SUBMITTED"

                # Submit q1 -> SUBMITTED
                sub1, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=q1.id,
                    programming_language="python",
                    candidate_code="def solve(): return 1",
                    idempotency_key="hyd-1",
                )
                after_sub = await TechnicalQuestionService.serialize_questions_with_submission_state(
                    tech_session.id, [q1, q2]
                )
                assert after_sub[0]["submission_state"] == "SUBMITTED"
                assert after_sub[0]["latest_submission"]["submission_id"] == str(sub1.id)
                assert after_sub[1]["submission_state"] == "NOT_SUBMITTED"

                # Pending/Running evaluation -> RUNNING_EVALUATION
                ev = await TechnicalCodingEvaluationModel.create(
                    submission_id=sub1.id,
                    status=EvaluationStatus.RUNNING.value,
                    evaluation_data={"generation_token": "gen-hyd-1"},
                )
                after_run = await TechnicalQuestionService.serialize_questions_with_submission_state(
                    tech_session.id, [q1, q2]
                )
                assert after_run[0]["submission_state"] == "RUNNING_EVALUATION"
                assert after_run[0]["latest_submission"]["generation_token"] == "gen-hyd-1"

                # Completed evaluation -> EVALUATED
                await TechnicalCodingEvaluationModel.filter(id=ev.id).update(
                    status=EvaluationStatus.COMPLETED.value,
                    overall_qualitative_score=9,
                    evaluated_at=datetime.now(timezone.utc),
                )
                after_eval = await TechnicalQuestionService.serialize_questions_with_submission_state(
                    tech_session.id, [q1, q2]
                )
                assert after_eval[0]["submission_state"] == "EVALUATED"
                assert after_eval[0]["latest_submission"]["overall_qualitative_score"] == 9
            finally:
                await Tortoise.close_connections()

        asyncio.run(_test())

    def test_live_db_unpublish_blocks_and_republish_allows_overwrite_and_run_preserves_submission(self):
        from services.copilot.src.technical_coding.execution_service import TechnicalExecutionService
        from services.copilot.src.technical_coding.execution_schemas import CandidateCodeExecutionRequest
        from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
        from services.copilot.src.technical_coding.rate_limiter import candidate_execution_rate_limiter

        async def _test():
            await _init_live_sqlite_db()
            try:
                tech_session, q1 = await _seed_session_and_question()
                # 1. Initial submission
                sub1, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=q1.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'saved'",
                    idempotency_key="pub-cycle-1",
                )

                # 2. Run Code succeeds after accepted submission and does NOT alter saved submission
                mock_client = MagicMock()
                mock_client.execute_code = AsyncMock(
                    return_value=MagicMock(
                        status="ACCEPTED",
                        stdout="ok",
                        stderr="",
                        compile_output="",
                        execution_time_ms=5,
                        memory_used_kb=512,
                    )
                )
                exec_svc = TechnicalExecutionService(execution_client=mock_client)
                run_req = CandidateCodeExecutionRequest(token="t" * 24, language="python", source_code="print('scratch')")
                with patch(
                    "services.copilot.src.technical_coding.execution_service.TechnicalSessionService.validate_candidate_token",
                    AsyncMock(return_value={
                        "valid": True,
                        "status": TechnicalSessionStatus.IN_PROGRESS.value,
                        "session_id": str(tech_session.copilot_session_id),
                        "technical_session_id": str(tech_session.id),
                        "languages": ["python"],
                        "question": {"id": str(q1.id), "supported_languages": ["python"], "is_submitted": True},
                    }),
                ), patch.object(candidate_execution_rate_limiter, "is_rate_limited", return_value=(False, 0)), \
                   patch.object(candidate_execution_rate_limiter, "acquire_slot", return_value=True), \
                   patch.object(candidate_execution_rate_limiter, "release_slot"), \
                   patch.object(candidate_execution_rate_limiter, "record_execution"):
                    run_res = await exec_svc.execute_code(run_req, client_ip="127.0.0.1")
                    assert run_res.status == "ACCEPTED"

                saved_after_run = await TechnicalCodingSubmissionModel.get(id=sub1.id)
                assert saved_after_run.candidate_code == "def solve(): return 'saved'"

                # 3. Run Code fails when question is unpublished or session ended
                with patch(
                    "services.copilot.src.technical_coding.execution_service.TechnicalSessionService.validate_candidate_token",
                    AsyncMock(return_value={
                        "valid": True,
                        "status": TechnicalSessionStatus.IN_PROGRESS.value,
                        "session_id": str(tech_session.copilot_session_id),
                        "technical_session_id": str(tech_session.id),
                        "languages": ["python"],
                        "question": None,
                    }),
                ):
                    with pytest.raises(HTTPException) as unpub_exc:
                        await exec_svc.execute_code(run_req, client_ip="127.0.0.1")
                    assert unpub_exc.value.status_code == 400

                with patch(
                    "services.copilot.src.technical_coding.execution_service.TechnicalSessionService.validate_candidate_token",
                    AsyncMock(return_value={
                        "valid": False,
                        "status": TechnicalSessionStatus.COMPLETED.value,
                        "detail": "Session completed",
                    }),
                ):
                    with pytest.raises(HTTPException) as ended_exc:
                        await exec_svc.execute_code(run_req, client_ip="127.0.0.1")
                    assert ended_exc.value.status_code == 400

                # 4. Unpublish -> submission blocked -> Republish -> resubmission overwrites same ID
                with patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", AsyncMock()):
                    await TechnicalQuestionService.unpublish_question(tech_session.id, q1.id)
                with pytest.raises(ValueError, match="only PUBLISHED questions"):
                    await TechnicalSubmissionService.create_submission_snapshot(
                        technical_session_id=tech_session.id,
                        question_id=q1.id,
                        programming_language="python",
                        candidate_code="def solve(): return 'blocked'",
                        idempotency_key="pub-cycle-blocked",
                    )

                with patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", AsyncMock()):
                    await TechnicalQuestionService.publish_question(tech_session.id, q1.id)
                sub2, _ = await TechnicalSubmissionService.create_submission_snapshot(
                    technical_session_id=tech_session.id,
                    question_id=q1.id,
                    programming_language="python",
                    candidate_code="def solve(): return 'republished'",
                    idempotency_key="pub-cycle-2",
                )
                assert sub2.id == sub1.id
                assert sub2.candidate_code == "def solve(): return 'republished'"
                assert await TechnicalCodingSubmissionModel.filter(question_id=q1.id).count() == 1
            finally:
                await Tortoise.close_connections()

        asyncio.run(_test())
