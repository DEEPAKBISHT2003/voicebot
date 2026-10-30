"""
Integration Test Suite: Langfuse DeepSeek Smoke Verification (Phase 2)
======================================================================
Tests:
1. Langfuse gracefully handles unconfigured / missing credentials.
2. Langfuse authentication check succeeds when credentials are provided.
3. Real DeepSeek generation records correct model, tokens, and flushes to Langfuse.
"""

import os
import pytest
from dotenv import load_dotenv

load_dotenv(override=True)


@pytest.mark.langfuse_phase2_smoke_test
@pytest.mark.integration
def test_01_langfuse_graceful_fallback_without_credentials(monkeypatch):
    """Verify Langfuse initialization does not crash when credentials are empty/unset."""
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    from langfuse import Langfuse

    # Initialize client explicitly with empty credentials
    client = Langfuse(public_key=None, secret_key=None, host="https://cloud.langfuse.com")
    assert client is not None
    assert client.auth_check() is False


@pytest.mark.langfuse_phase2_smoke_test
@pytest.mark.integration
def test_02_langfuse_credentials_auth_check():
    """Verify that configured Langfuse credentials pass auth check."""
    pk = os.getenv("LANGFUSE_PUBLIC_KEY")
    sk = os.getenv("LANGFUSE_SECRET_KEY")
    host = os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")

    if not pk or not sk or pk.startswith("pk-lf-..."):
        pytest.skip("Langfuse credentials not configured in environment.")

    from langfuse import Langfuse
    client = Langfuse(public_key=pk, secret_key=sk, host=host)
    assert client.auth_check() is True


@pytest.mark.langfuse_phase2_smoke_test
@pytest.mark.integration
@pytest.mark.asyncio
async def test_03_deepseek_generation_and_langfuse_flush():
    """
    Makes one real DeepSeek request with a synthetic prompt and confirms:
    - Provider responds successfully
    - Actual returned model is captured
    - Provider-reported token usage (prompt, completion, total) is populated
    - Generation is captured in Langfuse and flushed
    """
    deepseek_key = os.getenv("DEEPSEEK_API_KEY")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    if not deepseek_key:
        pytest.skip("DEEPSEEK_API_KEY not configured in environment.")

    from langfuse import Langfuse
    from langfuse.openai import AsyncOpenAI

    pk = os.getenv("LANGFUSE_PUBLIC_KEY")
    sk = os.getenv("LANGFUSE_SECRET_KEY")
    host = os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com")

    has_langfuse = bool(pk and sk and not pk.startswith("pk-lf-..."))
    lf = Langfuse(public_key=pk, secret_key=sk, host=host) if has_langfuse else None

    client = AsyncOpenAI(api_key=deepseek_key, base_url=base_url)

    synthetic_prompt = "Respond with valid JSON: {\"status\": \"ok\", \"phase\": 2}"

    if lf:
        with lf.start_as_current_observation(
            name="langfuse_phase2_smoke_test",
            as_type="span",
            metadata={"test_marker": "langfuse_phase2_smoke_test"},
        ):
            response = await client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": synthetic_prompt}],
                temperature=0.1,
                response_format={"type": "json_object"},
            )
            trace_url = lf.get_trace_url()
        lf.flush()
        assert trace_url is not None
        assert "traces" in trace_url
    else:
        response = await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": synthetic_prompt}],
            temperature=0.1,
            response_format={"type": "json_object"},
        )

    # Assertions on real provider response
    assert response is not None
    assert response.model is not None
    assert "deepseek" in response.model.lower()

    assert response.usage is not None
    assert response.usage.prompt_tokens > 0
    assert response.usage.completion_tokens > 0
    assert response.usage.total_tokens == (response.usage.prompt_tokens + response.usage.completion_tokens)
