"""
Unit Tests for Phase 9: Copilot Langfuse Trace & Session Hierarchy Unification
================================================================================
Verifies:
1. Generations belonging to the same session share the intended deterministic trace.
2. Different sessions remain strictly isolated.
3. Multiple generations and retry attempts remain individually identifiable.
4. Calls without a session ID still work seamlessly with default behavior.
5. Missing credentials and Langfuse errors fail open without disrupting Copilot behavior.
6. Existing token and cost accounting remains completely unchanged.
7. Concurrent sessions cannot accidentally leak or share the wrong trace context.
8. observe_session root context manager creates session span with deterministic trace ID.
"""

import asyncio
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from langfuse import Langfuse
from langfuse._client.attributes import LangfuseOtelSpanAttributes

from services.copilot.src.core.pricing import get_model_pricing
from services.copilot.src.services.langfuse_service import (
    GenerationObservationContext,
    LangfuseService,
    langfuse_service,
)
from services.copilot.src.services.usage_service import CopilotUsageService


@pytest.mark.unit
def test_01_same_session_generations_share_deterministic_trace_id():
    """Generations belonging to the same session share the exact same deterministic 32-hex trace ID."""
    test_sid = str(uuid.uuid4())
    expected_trace_id = Langfuse.create_trace_id(seed=test_sid)
    assert len(expected_trace_id) == 32
    assert all(c in "0123456789abcdef" for c in expected_trace_id)

    mock_client = MagicMock()
    captured_calls = []

    def mock_start_obs(**kwargs):
        captured_calls.append(kwargs)
        mock_span = MagicMock()
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_span
        mock_cm.__exit__.return_value = None
        return mock_cm

    mock_client.start_as_current_observation.side_effect = mock_start_obs

    svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    svc._client = mock_client

    # Generation 1: Initial suggestions
    with svc.observe_generation(
        name="initial_suggestions",
        session_id=test_sid,
        stage="initial_suggestions",
        call_identifier="call_01",
    ) as ctx1:
        assert ctx1.trace_id == expected_trace_id
        assert ctx1.session_id == test_sid

    # Generation 2: Dynamic suggestions
    with svc.observe_generation(
        name="dynamic_suggestions",
        session_id=test_sid,
        stage="dynamic_suggestions",
        call_identifier="call_02",
    ) as ctx2:
        assert ctx2.trace_id == expected_trace_id
        assert ctx2.session_id == test_sid

    # Generation 3: Final evaluation
    with svc.observe_generation(
        name="final_evaluation",
        session_id=test_sid,
        stage="final_evaluation",
        call_identifier="call_03",
    ) as ctx3:
        assert ctx3.trace_id == expected_trace_id
        assert ctx3.session_id == test_sid

    assert len(captured_calls) == 3
    for call_kwargs in captured_calls:
        assert call_kwargs["trace_context"] == {"trace_id": expected_trace_id}
        assert call_kwargs["metadata"]["session_id"] == test_sid
        assert call_kwargs["metadata"]["trace_id"] == expected_trace_id


@pytest.mark.unit
def test_02_different_sessions_remain_strictly_isolated():
    """Different sessions produce different deterministic trace IDs and cannot collide."""
    session_a = str(uuid.uuid4())
    session_b = str(uuid.uuid4())

    trace_a = LangfuseService.get_trace_id_for_session(session_a)
    trace_b = LangfuseService.get_trace_id_for_session(session_b)

    assert trace_a != trace_b
    assert len(trace_a) == 32
    assert len(trace_b) == 32


@pytest.mark.unit
def test_03_multiple_generations_and_retries_remain_individually_identifiable():
    """Primary calls and retries share the session trace but retain distinct call_identifiers and attempts."""
    test_sid = str(uuid.uuid4())
    expected_trace_id = LangfuseService.get_trace_id_for_session(test_sid)

    mock_client = MagicMock()
    spans = []

    def mock_start_obs(**kwargs):
        mock_span = MagicMock()
        mock_span.call_kwargs = kwargs
        spans.append(mock_span)
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_span
        mock_cm.__exit__.return_value = None
        return mock_cm

    mock_client.start_as_current_observation.side_effect = mock_start_obs

    svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    svc._client = mock_client

    call_id_1 = str(uuid.uuid4())
    call_id_2 = str(uuid.uuid4())

    # Attempt 1: Fails
    try:
        with svc.observe_generation(
            name="generate_assistance",
            session_id=test_sid,
            stage="copilot_assistance",
            call_identifier=call_id_1,
            metadata={"attempt": 1},
        ) as ctx1:
            ctx1.record_error(Exception("Parse error"))
            raise ValueError("Parse error")
    except ValueError:
        pass

    # Attempt 2: Retry succeeds
    with svc.observe_generation(
        name="generate_assistance",
        session_id=test_sid,
        stage="copilot_assistance_retry",
        call_identifier=call_id_2,
        metadata={"attempt": 2},
    ) as ctx2:
        comp = SimpleNamespace(
            model="deepseek-flash",
            usage=SimpleNamespace(prompt_tokens=80, completion_tokens=30, total_tokens=110, prompt_tokens_details=None),
        )
        ctx2.record_completion(comp)

    assert len(spans) == 2
    # Both share the same session trace
    assert spans[0].call_kwargs["trace_context"]["trace_id"] == expected_trace_id
    assert spans[1].call_kwargs["trace_context"]["trace_id"] == expected_trace_id

    # Each retains unique call identifier and attempt
    assert spans[0].call_kwargs["metadata"]["call_identifier"] == call_id_1
    assert spans[0].call_kwargs["metadata"]["attempt"] == 1
    assert spans[1].call_kwargs["metadata"]["call_identifier"] == call_id_2
    assert spans[1].call_kwargs["metadata"]["attempt"] == 2

    # Attempt 1 recorded error, Attempt 2 recorded success
    spans[0].update.assert_called_with(
        level="ERROR",
        status_message="Parse error",
        cost_details={"input": 0.0, "output": 0.0, "total": 0.0},
    )
    spans[1].update.assert_called_once()
    assert spans[1].update.call_args.kwargs["usage_details"]["total"] == 110


@pytest.mark.unit
def test_04_calls_without_session_id_preserve_default_behavior():
    """Calls without session_id do not inject trace_context and maintain default unnested observation behavior."""
    mock_client = MagicMock()
    mock_span = MagicMock()
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_span
    mock_cm.__exit__.return_value = None
    mock_client.start_as_current_observation.return_value = mock_cm

    svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    svc._client = mock_client

    with svc.observe_generation(
        name="standalone_call",
        session_id=None,
        stage="standalone",
        call_identifier="call_no_session",
    ) as ctx:
        assert ctx.session_id is None
        assert ctx.trace_id is None

    mock_client.start_as_current_observation.assert_called_once()
    call_kwargs = mock_client.start_as_current_observation.call_args.kwargs
    assert "trace_context" not in call_kwargs
    assert "trace_id" not in call_kwargs["metadata"]
    assert "session_id" not in call_kwargs["metadata"]


@pytest.mark.unit
def test_05_missing_credentials_and_langfuse_errors_fail_open(monkeypatch):
    """Missing credentials or start_as_current_observation exceptions safely fail open."""
    # Subtest A: Unconfigured service (delenv to ensure clean state)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    unconfigured_svc = LangfuseService(public_key="", secret_key="")
    assert unconfigured_svc.is_configured is False
    with unconfigured_svc.observe_generation(name="test", session_id="sid-123") as ctx:
        assert ctx.span is None
        assert ctx.trace_id == LangfuseService.get_trace_id_for_session("sid-123")
        # record_completion does not error
        assert ctx.record_completion(MagicMock()) is None

    # Subtest B: Exception during start_as_current_observation
    mock_client = MagicMock()
    mock_client.start_as_current_observation.side_effect = RuntimeError("Langfuse timeout")
    failing_svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    failing_svc._client = mock_client

    with failing_svc.observe_generation(name="test_err", session_id="sid-456") as ctx:
        assert ctx.span is None
        assert ctx.trace_id == LangfuseService.get_trace_id_for_session("sid-456")


@pytest.mark.unit
def test_06_existing_token_and_cost_accounting_unaffected():
    """Token normalization and cost calculations are unchanged by trace grouping."""
    mock_span = MagicMock()
    fixed_time = datetime(2026, 10, 28, 10, 0, tzinfo=timezone.utc)
    test_sid = str(uuid.uuid4())
    expected_trace_id = LangfuseService.get_trace_id_for_session(test_sid)

    ctx = GenerationObservationContext(
        span=mock_span,
        model="deepseek-flash",
        session_id=test_sid,
        trace_id=expected_trace_id,
    )

    mock_completion = SimpleNamespace(
        model="deepseek-flash",
        usage=SimpleNamespace(
            prompt_tokens=150,
            completion_tokens=50,
            total_tokens=200,
            prompt_tokens_details=SimpleNamespace(cached_tokens=50),
        ),
    )

    result = ctx.record_completion(completion=mock_completion, request_time=fixed_time)
    assert result is not None
    assert result["tokens"]["input"] == 150
    assert result["tokens"]["output"] == 50
    assert result["tokens"]["total"] == 200
    assert result["tokens"]["input_cache_hit"] == 50
    assert result["tokens"]["input_cache_miss"] == 100

    expected_cost = CopilotUsageService.calculate_cost(
        model="deepseek-flash",
        prompt_tokens=150,
        completion_tokens=50,
        cache_hit_tokens=50,
        cache_miss_tokens=100,
        request_time=fixed_time,
    )
    assert result["calculated_cost_dec"] == expected_cost
    mock_span.update.assert_called_once()
    meta = mock_span.update.call_args.kwargs["metadata"]
    assert meta["session_id"] == test_sid
    assert meta["application_calculated_cost"] == str(expected_cost)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_07_concurrent_sessions_do_not_leak_trace_context():
    """Concurrent async sessions execute simultaneously without trace_id crosstalk."""
    session_1 = f"session-concurrent-1-{uuid.uuid4()}"
    session_2 = f"session-concurrent-2-{uuid.uuid4()}"

    expected_trace_1 = LangfuseService.get_trace_id_for_session(session_1)
    expected_trace_2 = LangfuseService.get_trace_id_for_session(session_2)

    recorded_traces = []

    mock_client = MagicMock()

    def mock_start_obs(**kwargs):
        recorded_traces.append((kwargs["metadata"]["session_id"], kwargs["trace_context"]["trace_id"]))
        mock_span = MagicMock()
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_span
        mock_cm.__exit__.return_value = None
        return mock_cm

    mock_client.start_as_current_observation.side_effect = mock_start_obs

    svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    svc._client = mock_client

    async def run_session_generations(sid: str, count: int):
        for i in range(count):
            await asyncio.sleep(0.01)
            with svc.observe_generation(name=f"turn_{i}", session_id=sid):
                pass

    await asyncio.gather(
        run_session_generations(session_1, 5),
        run_session_generations(session_2, 5),
    )

    assert len(recorded_traces) == 10
    for sid, tid in recorded_traces:
        if sid == session_1:
            assert tid == expected_trace_1
        elif sid == session_2:
            assert tid == expected_trace_2
        else:
            pytest.fail(f"Unexpected session ID: {sid}")


@pytest.mark.unit
def test_08_observe_session_span_context_nesting():
    """observe_session creates a session root span with the deterministic trace ID."""
    test_sid = str(uuid.uuid4())
    expected_trace_id = LangfuseService.get_trace_id_for_session(test_sid)

    mock_client = MagicMock()
    mock_span = MagicMock()
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_span
    mock_cm.__exit__.return_value = None
    mock_client.start_as_current_observation.return_value = mock_cm

    svc = LangfuseService(public_key="mock_pk", secret_key="mock_sk")
    svc._client = mock_client

    with svc.observe_session(session_id=test_sid, name="interview_session_root") as s:
        assert s == mock_span

    mock_client.start_as_current_observation.assert_called_once_with(
        name="interview_session_root",
        as_type="span",
        trace_context={"trace_id": expected_trace_id},
        metadata={"session_id": test_sid},
    )
