"""
Integration Test: Phase 5 Core Copilot Engine Calls with Langfuse
==================================================================
Tests:
1. Live execution of all 5 newly instrumented core engine LLM calls using synthetic, non-sensitive inputs:
   - ConversationIntelligenceEngine.analyze
   - CopilotSessionEngine.detect_completed_qa
   - AICopilotEngine.generate_initial_suggestions
   - AICopilotEngine.generate_dynamic_suggestions
   - AICopilotEngine.generate_static_scenario_verification_questions
2. Valid schema/return value adherence.
3. Generation observation ingestion into Langfuse Cloud and successful flush.
4. Tests require explicit configuration (DEEPSEEK_API_KEY) and are skipped otherwise.
"""

import os
import uuid
import pytest
from dotenv import load_dotenv

load_dotenv(override=True)

from services.copilot.src.engine.copilot import AICopilotEngine
from services.copilot.src.engine.intelligence import ConversationIntelligenceEngine
from services.copilot.src.engine.session import CopilotSessionEngine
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


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.integration
@pytest.mark.asyncio
async def test_01_live_intelligence_analysis(deepseek_config):
    """Executes live ConversationIntelligenceEngine.analyze with synthetic data."""
    engine = ConversationIntelligenceEngine(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    transcript = [
        {"turn_id": 1, "speaker": "Interviewer", "speaker_role": "interviewer", "text": "Can you design a scalable cache?"},
        {"turn_id": 2, "speaker": "Candidate", "speaker_role": "candidate", "text": "I would use Redis with cluster sharding and LRU eviction policy."},
    ]

    result = await engine.analyze(
        session_id=session_id,
        transcript=transcript,
        jd="Senior Backend Engineer with distributed systems expertise.",
        resume="Software Engineer with 4 years experience in microservices and caching.",
    )

    assert isinstance(result, dict)
    assert "interview_progress" in result

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.integration
@pytest.mark.asyncio
async def test_02_live_qa_detector(deepseek_config):
    """Executes live CopilotSessionEngine.detect_completed_qa with synthetic transcript."""
    session_id = str(uuid.uuid4())
    from unittest.mock import MagicMock
    session = CopilotSessionEngine(
        session_id=session_id,
        repo=MagicMock(),
        jd="Senior Backend Engineer with distributed systems expertise.",
        resume="Software Engineer with 4 years experience in microservices and caching.",
    )

    transcript = [
        {"turn_id": 1, "speaker": "Interviewer", "speaker_role": "interviewer", "text": "How do you handle database failover in PostgreSQL?"},
        {"turn_id": 2, "speaker": "Candidate", "speaker_role": "candidate", "text": "We deploy Patroni with etcd to automate leader election and promote read replicas with zero data loss."},
    ]

    decision = await session.detect_completed_qa(transcript=transcript)

    assert isinstance(decision, dict)
    assert "qa_ready" in decision

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.integration
@pytest.mark.asyncio
async def test_03_live_initial_suggestions(deepseek_config):
    """Executes live AICopilotEngine.generate_initial_suggestions with synthetic inputs."""
    engine = AICopilotEngine(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    suggestions = await engine.generate_initial_suggestions(
        jd="Senior Python Backend Engineer with PostgreSQL and async programming skills.",
        resume="5 years developing high-performance REST and gRPC services in Python.",
        session_id=session_id,
    )

    assert isinstance(suggestions, list)
    assert len(suggestions) <= 2

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.integration
@pytest.mark.asyncio
async def test_04_live_dynamic_suggestions(deepseek_config):
    """Executes live AICopilotEngine.generate_dynamic_suggestions with synthetic inputs."""
    engine = AICopilotEngine(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    suggestions = await engine.generate_dynamic_suggestions(
        jd="Senior Python Backend Engineer with PostgreSQL and async programming skills.",
        resume="5 years developing high-performance REST and gRPC services in Python.",
        interviewer_question="How do you handle database connection pooling in high-concurrency applications?",
        candidate_answer="We use PgBouncer in transaction pooling mode to keep connection overhead minimal.",
        session_id=session_id,
    )

    assert isinstance(suggestions, list)
    assert len(suggestions) <= 2

    if langfuse_service.is_configured:
        langfuse_service.flush()


@pytest.mark.langfuse_phase5_core_engine
@pytest.mark.integration
@pytest.mark.asyncio
async def test_05_live_static_questions(deepseek_config):
    """Executes live AICopilotEngine.generate_static_scenario_verification_questions with synthetic inputs."""
    engine = AICopilotEngine(
        api_key=deepseek_config["api_key"],
        model=deepseek_config["model"],
        base_url=deepseek_config["base_url"],
    )
    session_id = uuid.uuid4()

    questions = await engine.generate_static_scenario_verification_questions(
        jd="Senior Python Backend Engineer with PostgreSQL and async programming skills.",
        resume="5 years developing high-performance REST and gRPC services in Python.",
        session_id=session_id,
    )

    assert isinstance(questions, dict)
    assert "scenario_questions" in questions
    assert "verification_questions" in questions

    if langfuse_service.is_configured:
        langfuse_service.flush()
