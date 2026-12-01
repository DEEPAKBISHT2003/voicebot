import asyncio
import time
import pytest
from unittest.mock import MagicMock, patch

from services.copilot.src.core.config import Settings
from services.copilot.src.services.final_evaluation_comparator import FinalEvaluationComparator
from services.copilot.src.services.final_evaluation import FinalEvaluationService
from services.copilot.src.engine.session import CopilotSessionEngine


def run_sync(coro):
    """
    Step through an async coroutine stack synchronously without relying on
    Windows loopback socket pairs (which are restricted in sandboxed environments).
    """
    stack = [coro]
    val = None
    while stack:
        try:
            curr = stack[-1]
            if asyncio.iscoroutine(val):
                stack.append(val)
                val = None
                continue
            val = curr.send(val)
            if asyncio.iscoroutine(val):
                stack.append(val)
                val = None
        except StopIteration as e:
            stack.pop()
            val = e.value
    return val


def test_01_timeout_settings_defaults():
    """Verify that timeout settings default to 90.0s and 120.0s."""
    assert Settings.FINAL_EVAL_OPTIMIZED_TIMEOUT == 90.0
    assert Settings.FINAL_EVAL_LEGACY_TIMEOUT == 120.0


def test_02_evaluator_client_timeouts():
    """Verify that the underlying AsyncOpenAI clients are initialized with 90s and 120s timeouts."""
    comparator = FinalEvaluationComparator()
    legacy_service = FinalEvaluationService()

    assert comparator.client.timeout == 90.0
    assert legacy_service.client.timeout == 120.0


def test_03_primary_evaluator_passes_configured_timeout():
    """Verify that evaluate_optimized_interview passes timeout=90.0 to create() and wait_for()."""
    mock_client = MagicMock()
    mock_client.timeout = 90.0
    mock_response = MagicMock()
    mock_response.choices = [
        MagicMock(message=MagicMock(content="""{
            "holistic_competency": {
                "dimensions": {
                    "technical_depth": {"score": 85, "summary": "Strong"},
                    "practical_experience": {"score": 80, "summary": "Good"},
                    "problem_solving": {"score": 90, "summary": "Great"},
                    "communication_clarity": {"score": 85, "summary": "Clear"}
                }
            },
            "strengths": ["Architecture"],
            "development_areas": ["Cloud"],
            "jd_analysis": {"covered_skills": [], "remaining_skills": [], "summary": ""},
            "resume_validation": {"verified_projects": [], "unverified_projects": [], "summary": ""},
            "question_analysis": [],
            "conversation_summary": "Solid interview",
            "observer_notes": []
        }"""))
    ]
    mock_response.usage = None
    mock_client.chat.completions.create = MagicMock(return_value=mock_response)

    recorded_timeouts = []
    async def mock_wait_for(fut, timeout):
        recorded_timeouts.append(timeout)
        return fut

    with patch("asyncio.wait_for", side_effect=mock_wait_for):
        comparator = FinalEvaluationComparator(client=mock_client)
        res = run_sync(comparator.evaluate_optimized_interview(
            compact_profile=None,
            confirmed_qa_pairs=[],
            intelligence={},
            assistance={},
            transcript=[]
        ))

        assert res is not None
        assert "report" in res
        assert res["report"]["holistic_competency"]["score"] == 85
        call_kwargs = mock_client.chat.completions.create.call_args.kwargs
        assert call_kwargs.get("timeout") == 90.0
        assert recorded_timeouts[-1] == 90.0


def test_04_fallback_evaluator_passes_configured_timeout():
    """Verify that evaluate_final_interview passes timeout=120.0 to create() and wait_for()."""
    mock_client = MagicMock()
    mock_client.timeout = 120.0
    mock_response = MagicMock()
    mock_response.choices = [
        MagicMock(message=MagicMock(content="""{
            "holistic_competency": {
                "dimensions": {
                    "technical_depth": {"score": 80, "summary": "Solid"},
                    "practical_experience": {"score": 75, "summary": "Good"},
                    "problem_solving": {"score": 85, "summary": "Strong"},
                    "communication_clarity": {"score": 80, "summary": "Clear"}
                }
            },
            "strengths": ["Java", "Distributed Systems"],
            "development_areas": ["Kubernetes"],
            "jd_analysis": {"covered_skills": ["Java"], "remaining_skills": [], "summary": "Good fit"},
            "resume_validation": {"verified_projects": ["Payment API"], "unverified_projects": [], "summary": "Verified"},
            "question_analysis": [],
            "conversation_summary": "Comprehensive discussion",
            "observer_notes": ["Good communicator"]
        }"""))
    ]
    mock_response.usage = None
    mock_client.chat.completions.create = MagicMock(return_value=mock_response)

    recorded_timeouts = []
    async def mock_wait_for(fut, timeout):
        recorded_timeouts.append(timeout)
        return fut

    with patch("asyncio.wait_for", side_effect=mock_wait_for):
        legacy_service = FinalEvaluationService(client=mock_client)
        res = run_sync(legacy_service.evaluate_final_interview(
            transcript=[{"turn_id": 1, "speaker": "Interviewer", "text": "Hello"}],
            confirmed_qa_pairs=[]
        ))

        assert res is not None
        assert "holistic_competency" in res
        assert res["holistic_competency"]["score"] == 80
        call_kwargs = mock_client.chat.completions.create.call_args.kwargs
        assert call_kwargs.get("timeout") == 120.0
        assert recorded_timeouts[-1] == 120.0


def test_05_36_question_interview_generation_and_scoring():
    """Verify that a 36-question interview produces a valid final report and 70/30 deterministic score."""
    mock_repo = MagicMock()
    mock_repo.directory = "interviews"
    async def mock_save(*args, **kwargs):
        return True
    mock_repo.save_session = mock_save

    # Generate 36 confirmed Q&A pairs matching session 801f4ae9 shape
    qa_pairs = [
        {
            "pair_id": f"QA_{i}",
            "question": f"Question {i} regarding system design and algorithms?",
            "answer": f"Answer {i} explaining my implementation details.",
            "accuracy_score": 80 + (i % 20)
        }
        for i in range(1, 37)
    ]

    engine = CopilotSessionEngine(
        session_id="801f4ae9-test-36q",
        repo=mock_repo,
        initial_transcript=[{"turn_id": i, "speaker": "Candidate", "text": f"turn {i}"} for i in range(1, 73)],
        confirmed_qa_pairs=qa_pairs
    )
    engine.enable_final_eval_shadow = False

    mock_opt_report = {
        "holistic_competency": {
            "score": 88,
            "dimensions": {
                "technical_depth": {"score": 90, "summary": "Expert"},
                "practical_experience": {"score": 85, "summary": "Hands-on"},
                "problem_solving": {"score": 90, "summary": "Methodical"},
                "communication_clarity": {"score": 87, "summary": "Clear"}
            }
        },
        "strengths": ["Distributed architecture", "Resilience"],
        "development_areas": ["Edge cases"],
        "jd_analysis": {"covered_skills": ["Python", "Docker"], "remaining_skills": [], "summary": ""},
        "resume_validation": {"verified_projects": ["Fintech"], "unverified_projects": [], "summary": ""},
        "question_analysis": [
            {"pair_id": qa["pair_id"], "accuracy_score": qa["accuracy_score"], "observations": "Strong answer"}
            for qa in qa_pairs
        ],
        "conversation_summary": "Extensive 36-question technical session completed successfully.",
        "observer_notes": []
    }

    async def mock_eval_opt(**kwargs):
        return {"report": mock_opt_report, "meta": {"duration_ms": 1200, "estimated_tokens": 4000}}

    engine.final_evaluation_comparator.evaluate_optimized_interview = mock_eval_opt

    res = run_sync(engine.finalize_report())

    assert res is not None
    assert res.get("is_finalized") is True
    assert res.get("session_id") == "801f4ae9-test-36q"
    assert "executive_summary" in res

    exec_summary = res["executive_summary"]
    assert exec_summary["qa_evaluated_count"] == 36
    # 70% QA average + 30% Holistic score
    qa_avg = exec_summary["qa_accuracy_average"]
    holistic = exec_summary["holistic_competency_score"]
    expected_overall = round((qa_avg * 0.70) + (holistic * 0.30))
    assert exec_summary["overall_score"] == expected_overall

    # Verify idempotency: calling finalize_report() again returns cached report immediately
    res_cached = run_sync(engine.finalize_report())
    assert res_cached is res
