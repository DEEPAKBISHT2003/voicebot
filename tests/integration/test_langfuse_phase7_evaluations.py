"""
Integration Tests for Phase 7: Final Evaluation and Shadow Evaluation Langfuse Instrumentation
==============================================================================================
Tests live execution of:
1. FinalEvaluationService.evaluate_final_interview (name='final_evaluation')
2. FinalEvaluationComparator.evaluate_optimized_interview (name='final_eval_shadow')

Requires explicit DEEPSEEK_API_KEY configuration; skipped otherwise.
Uses purely synthetic, non-sensitive prompt data.
"""

import os
import uuid
import pytest
from dotenv import load_dotenv

load_dotenv(override=True)

from services.copilot.src.services.final_evaluation import FinalEvaluationService
from services.copilot.src.services.final_evaluation_comparator import FinalEvaluationComparator
from services.copilot.src.services.langfuse_service import langfuse_service


@pytest.fixture(scope="module")
def deepseek_config():
    """Validates that DeepSeek credentials are present; skips test if not configured."""
    api_key = os.getenv("DEEPSEEK_API_KEY")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    if not api_key:
        pytest.skip("DEEPSEEK_API_KEY not configured in environment.")

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
    }


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.integration
@pytest.mark.asyncio
async def test_01_live_final_evaluation(deepseek_config):
    """Executes live evaluate_final_interview with synthetic transcript data."""
    service = FinalEvaluationService(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    synthetic_transcript = [
        {"turn_id": 1, "speaker": "Interviewer", "text": "Can you explain how database indexing works?"},
        {
            "turn_id": 2,
            "speaker": "Candidate",
            "text": "B-Tree indexes organize sorted keys in balanced tree nodes, allowing O(log N) lookups, range scans, and insert operations while balancing tree depth."
        },
    ]
    synthetic_qa = [
        {
            "pair_id": "QA_1",
            "question": "Can you explain how database indexing works?",
            "answer": "B-Tree indexes organize sorted keys in balanced tree nodes, allowing O(log N) lookups, range scans, and insert operations.",
            "accuracy_score": 90,
        }
    ]

    res = await service.evaluate_final_interview(
        transcript=synthetic_transcript,
        jd="Senior Backend Engineer with strong SQL database performance tuning knowledge.",
        resume="Software Engineer with 4 years building scalable database backends.",
        confirmed_qa_pairs=synthetic_qa,
        session_id=session_id,
        stage="final_evaluation",
    )

    assert res is not None
    assert "holistic_competency" in res
    assert 0 <= res["holistic_competency"]["score"] <= 100
    assert len(res["question_analysis"]) == 1

    # Flush Langfuse if configured
    client = langfuse_service.get_client()
    if client:
        client.flush()


@pytest.mark.langfuse_phase7_evaluations
@pytest.mark.integration
@pytest.mark.asyncio
async def test_02_live_shadow_evaluation(deepseek_config):
    """Executes live evaluate_optimized_interview with synthetic structured dossier."""
    comparator = FinalEvaluationComparator(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    synthetic_qa = [
        {
            "pair_id": "QA_1",
            "question": "How do you design an idempotent payment processing API?",
            "answer": "Use client-generated idempotency keys stored in Redis or PostgreSQL with unique constraints and state-machine transitions.",
            "accuracy_score": 92,
        }
    ]

    res = await comparator.evaluate_optimized_interview(
        compact_profile=None,
        confirmed_qa_pairs=synthetic_qa,
        intelligence={"covered_skills": ["API Design", "Distributed Systems"]},
        assistance={"interview_notes": ["Good practical answers"]},
        transcript=[
            {"turn_id": 1, "speaker": "Candidate", "text": "We store idempotency keys in Redis with a 24-hour TTL."}
        ],
        jd="Staff Distributed Systems Engineer.",
        resume="Staff Backend Engineer specializing in financial transaction pipelines.",
        session_id=session_id,
        stage="final_eval_shadow",
        call_identifier="dossier_synthesis_shadow",
    )

    assert res is not None
    assert "report" in res
    assert "meta" in res
    assert 0 <= res["report"]["holistic_competency"]["score"] <= 100

    # Flush Langfuse if configured
    client = langfuse_service.get_client()
    if client:
        client.flush()
