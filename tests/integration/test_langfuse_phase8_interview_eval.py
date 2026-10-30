"""
Integration Tests for Phase 8: Interview Evaluation Service Langfuse Instrumentation
=====================================================================================
Tests live execution of:
CandidateEvaluationService.evaluate_response in services/interview/src/services/evaluation.py
(name='interview_candidate_eval', stage='candidate_evaluation')

Requires explicit DEEPSEEK_API_KEY configuration; skipped otherwise.
Uses purely synthetic, non-sensitive prompt data.
"""

import os
import uuid
import pytest
from dotenv import load_dotenv

load_dotenv(override=True)

from services.interview.src.services.evaluation import CandidateEvaluationService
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


@pytest.mark.langfuse_phase8_interview_eval
@pytest.mark.integration
@pytest.mark.asyncio
async def test_01_live_interview_evaluation(deepseek_config):
    """Executes live evaluate_response with synthetic candidate response."""
    service = CandidateEvaluationService(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    res = await service.evaluate_response(
        candidate_response="In our microservices architecture, we maintain database consistency across services using transactional outbox and Kafka event publishing.",
        jd="Staff Distributed Systems Engineer with event-driven architecture experience.",
        resume="Staff Backend Engineer specializing in distributed messaging systems.",
        question="How do you handle multi-service data consistency?",
        session_id=session_id,
        stage="candidate_evaluation",
        call_identifier="candidate_evaluation_live",
    )

    assert res is not None
    assert "technical_accuracy" in res
    assert isinstance(res["technical_accuracy"].get("rating"), int)
    assert 0 <= res["technical_accuracy"]["rating"] <= 100
    assert "is_complete" in res

    # Flush Langfuse if configured
    client = langfuse_service.get_client()
    if client:
        client.flush()
