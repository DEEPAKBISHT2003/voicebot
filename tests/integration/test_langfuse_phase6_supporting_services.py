"""
Integration Tests for Phase 6: Supporting Services Langfuse Instrumentation
============================================================================
Tests live execution of all 5 newly instrumented supporting LLM operations:
1. CandidateEvaluationService.evaluate_response (stage='qa_accuracy_legacy', name='qa_accuracy_legacy')
2. CandidateEvaluationService.evaluate_accuracy (stage='final_evaluation_legacy', name='final_evaluation_legacy')
3. SessionPreCompiler.compile_session (stage='precompiler', name='precompiler')
4. ConversationalRoleIdentifier.identify_roles (stage='role_identifier', name='role_identifier')
5. UnifiedQAWorker.process_completed_qa (stage='unified_qa', name='unified_qa')

Requires explicit DEEPSEEK_API_KEY configuration; skipped otherwise.
Uses purely synthetic, non-sensitive prompt data.
"""

import os
import uuid
import pytest
from dotenv import load_dotenv

load_dotenv(override=True)

from services.copilot.src.services.evaluation import CandidateEvaluationService
from services.copilot.src.services.precompiler import SessionPreCompiler
from services.copilot.src.services.role_identifier import ConversationalRoleIdentifier
from services.copilot.src.services.unified_qa_worker import UnifiedQAWorker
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


@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.integration
@pytest.mark.asyncio
async def test_01_live_evaluate_response(deepseek_config):
    """Executes live evaluate_response with synthetic response."""
    service = CandidateEvaluationService(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    res = await service.evaluate_response(
        candidate_response="We used Redis cache-aside with a 10-minute TTL to reduce read latency on PostgreSQL.",
        jd="Senior Backend Engineer with Redis and PostgreSQL experience.",
        resume="Software Engineer with 4 years building high-throughput services.",
        question="How did you implement caching?",
        session_id=session_id,
    )

    assert isinstance(res, dict)
    assert "technical_accuracy" in res
    assert "is_complete" in res

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.integration
@pytest.mark.asyncio
async def test_02_live_evaluate_accuracy(deepseek_config):
    """Executes live evaluate_accuracy with synthetic question and answer."""
    service = CandidateEvaluationService(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    res = await service.evaluate_accuracy(
        question="How do you handle database connection pooling?",
        answer="We use PgBouncer in transaction pooling mode to keep connection counts stable under high concurrency.",
        resume="Software Engineer with PostgreSQL background.",
        session_id=session_id,
        call_identifier="live_qa_eval_test",
        stage="final_evaluation_legacy",
    )

    assert res is not None
    assert "accuracy_score" in res
    assert 0 <= res["accuracy_score"] <= 100

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.integration
@pytest.mark.asyncio
async def test_03_live_precompiler(deepseek_config, tmp_path):
    """Executes live compile_session with synthetic JD and resume."""
    from openai import AsyncOpenAI

    client = AsyncOpenAI(
        api_key=deepseek_config["api_key"],
        base_url=deepseek_config["base_url"],
    )
    precompiler = SessionPreCompiler(client=client, model=deepseek_config["model"])
    session_id = str(uuid.uuid4())

    profile = await precompiler.compile_session(
        session_id=session_id,
        jd="Senior Python Backend Engineer with PostgreSQL and Redis expertise.",
        resume="Experienced Developer who built async microservices and event queues.",
        storage_dir=str(tmp_path),
    )

    assert profile is not None
    assert len(profile.initial_questions) == 2
    assert len(profile.scenario_questions) == 5
    assert len(profile.verification_questions) == 5

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.integration
@pytest.mark.asyncio
async def test_04_live_role_identifier(deepseek_config):
    """Executes live identify_roles with synthetic transcript turns."""
    identifier = ConversationalRoleIdentifier(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    transcript = [
        {"speaker": "Interviewer Bob", "text": "Can you describe how you scale Redis in production?"},
        {"speaker": "Candidate Alice", "text": "We deploy Redis cluster with sharding and read replicas."},
    ]

    res = await identifier.identify_roles(
        transcript=transcript,
        participants=["Interviewer Bob", "Candidate Alice"],
        jd="Senior Backend Engineer with Redis expertise.",
        resume="Candidate Alice with 4 years distributed caching experience.",
        session_id=session_id,
    )

    assert isinstance(res, dict)
    assert "speakers" in res

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase6_supporting_services
@pytest.mark.integration
@pytest.mark.asyncio
async def test_05_live_unified_qa(deepseek_config):
    """Executes live process_completed_qa with synthetic Q/A."""
    from openai import AsyncOpenAI

    client = AsyncOpenAI(
        api_key=deepseek_config["api_key"],
        base_url=deepseek_config["base_url"],
    )
    worker = UnifiedQAWorker(client=client, model=deepseek_config["model"])
    session_id = uuid.uuid4()

    res = await worker.process_completed_qa(
        question="How do you handle database migrations with zero downtime?",
        answer="We use expand and contract pattern with backward-compatible column additions and dual-writing.",
        resume="Backend Architect with migration experience.",
        jd="Senior Backend Engineer.",
        session_id=session_id,
        call_identifier="live_unified_qa_test",
    )

    assert res is not None
    assert "accuracy_evaluation" in res

    if langfuse_service.is_configured:
        langfuse_service.flush()
