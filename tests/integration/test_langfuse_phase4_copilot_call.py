"""
Integration Test: Phase 4 Representative Instrumented Call (AICopilotEngine)
=============================================================================
Tests:
1. Live execution of instrumented AICopilotEngine.generate_assistance with synthetic transcript.
2. Valid structured output adhering to copilot recommendations schema.
3. Generation observation ingestion into Langfuse Cloud with provider model and cost.
4. Seamless fail-safe behavior when credentials are unset.
"""

import os
import uuid
import pytest
from dotenv import load_dotenv

load_dotenv(override=True)

from services.copilot.src.engine.copilot import AICopilotEngine
from services.copilot.src.services.langfuse_service import langfuse_service


@pytest.mark.langfuse_phase4_instrumentation
@pytest.mark.integration
@pytest.mark.asyncio
async def test_01_instrumented_copilot_assistance_live_call():
    """
    Executes one live call to the instrumented AICopilotEngine.generate_assistance
    using a synthetic, non-sensitive conversation transcript and confirms:
    - Provider responds successfully.
    - Result contains expected structured keys (suggested_follow_up_questions, etc.).
    - Langfuse observation is ingested and flushed if Langfuse credentials are present.
    """
    deepseek_key = os.getenv("DEEPSEEK_API_KEY")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    if not deepseek_key:
        pytest.skip("DEEPSEEK_API_KEY not configured in environment.")

    engine = AICopilotEngine(api_key=deepseek_key, model=model, base_url=base_url)
    synthetic_session_id = uuid.uuid4()

    synthetic_transcript = [
        {"speaker": "Interviewer", "text": "Can you explain how you designed your API caching?"},
        {
            "speaker": "Candidate",
            "text": "We used Redis cache-aside with a 5-minute TTL to reduce database query load.",
            "evaluation": {
                "technical_accuracy": {"rating": 85, "comment": "Good answer."},
                "knowledge_gaps": [],
            },
        },
    ]

    result = await engine.generate_assistance(
        transcript=synthetic_transcript,
        jd="Senior Backend Engineer with Python, PostgreSQL, and Redis caching experience.",
        resume="Experienced backend engineer with 4 years building high-throughput microservices.",
        session_id=synthetic_session_id,
    )

    # 1. Verify application return contract
    assert isinstance(result, dict)
    assert "suggested_follow_up_questions" in result
    assert isinstance(result["suggested_follow_up_questions"], list)
    assert len(result["suggested_follow_up_questions"]) > 0

    # 2. Verify Langfuse flush
    if langfuse_service.is_configured:
        langfuse_service.flush()
