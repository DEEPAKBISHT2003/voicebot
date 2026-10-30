"""
Langfuse Telemetry & Observability Service for Copilot.
======================================================
Provides a reusable, optional, fail-safe instrumentation layer for recording
LLM generation observations, provider-reported model names, token usage partitions,
and exact application-calculated costs in Langfuse Cloud (v5 SDK).

Guarantees:
- Completely optional: fails open with zero runtime disruption if credentials are absent.
- Reuses centralized pricing (pricing.py) and token extraction (usage_service.py).
- Preserves exact Decimal cost arithmetic without premature rounding.
- Strictly partitions cached vs non-cached tokens (no double counting).
- Avoids duplicate generation observations by managing generation spans explicitly.
- Never prints or commits secret credentials.
- Catches all telemetry errors internally; never crashes live application requests.
"""

import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Generator, Optional, Union
from loguru import logger

from services.copilot.src.core.pricing import (
    UnknownModelPricingError,
    get_model_pricing,
    is_deepseek_peak,
)
from services.copilot.src.services.usage_service import CopilotUsageService


class GenerationObservationContext:
    """
    Active context for a single generation attempt.
    Captures provider completion, partitions token usage, calculates
    deterministic cost, and updates the Langfuse observation span.
    """

    def __init__(
        self,
        span: Optional[Any] = None,
        model: Optional[str] = None,
        stage: Optional[str] = None,
        session_id: Optional[Union[str, uuid.UUID]] = None,
        call_identifier: Optional[str] = None,
        trace_id: Optional[str] = None,
    ):
        self.span = span
        self.model = model
        self.stage = stage
        self.session_id = str(session_id) if session_id else None
        self.call_identifier = call_identifier
        self.trace_id = trace_id
        self.recorded = False

    def record_completion(
        self,
        completion: Any,
        request_time: Optional[datetime] = None,
        duration_ms: int = 0,
    ) -> Optional[Dict[str, Any]]:
        """
        Extracts usage and actual model from the provider completion response,
        computes authoritative cost using application pricing logic, and updates
        the active Langfuse observation.
        """
        if self.span is None or self.recorded:
            return None

        self.recorded = True
        actual_model = getattr(completion, "model", None) or self.model or "unknown"
        usage = getattr(completion, "usage", None)

        if usage is None:
            logger.debug("[LangfuseService] No usage object on completion; skipping cost ingestion.")
            try:
                self.span.update(
                    model=actual_model,
                    metadata={"notice": "No usage object reported by provider"},
                )
            except Exception as e:
                logger.debug(f"[LangfuseService] Error updating span without usage: {e}")
            return None

        # Extract normalized token partitions via usage_service
        metrics = CopilotUsageService.extract_usage_metrics(usage)
        p_tokens = metrics["prompt_tokens"]
        c_tokens = metrics["completion_tokens"]
        tot_tokens = metrics["total_tokens"]
        c_hit = metrics["cache_hit_tokens"]
        c_miss = metrics["cache_miss_tokens"]

        req_dt = request_time or datetime.now(timezone.utc)
        if req_dt.tzinfo is None:
            req_dt = req_dt.replace(tzinfo=timezone.utc)

        # Calculate authoritative application cost
        cost_details: Optional[Dict[str, float]] = None
        calculated_cost_dec: Optional[Decimal] = None
        try:
            pricing = get_model_pricing(actual_model, request_time=req_dt)
            calculated_cost_dec = CopilotUsageService.calculate_cost(
                model=actual_model,
                prompt_tokens=p_tokens,
                completion_tokens=c_tokens,
                cache_hit_tokens=c_hit,
                cache_miss_tokens=c_miss,
                request_time=req_dt,
            )
            input_cost_dec = (
                Decimal(str(c_hit)) * pricing.prompt_cache_hit_per_token
                + Decimal(str(c_miss)) * pricing.prompt_cache_miss_per_token
            )
            output_cost_dec = Decimal(str(c_tokens)) * pricing.completion_per_token

            cost_details = {
                "input": float(input_cost_dec),
                "output": float(output_cost_dec),
                "total": float(calculated_cost_dec),
            }
        except UnknownModelPricingError as pricing_err:
            logger.warning(
                f"[LangfuseService] Unsupported model '{actual_model}' for cost calculation: {pricing_err}. "
                f"No fabricated cost ingested."
            )
        except Exception as calc_err:
            logger.warning(f"[LangfuseService] Error calculating cost for Langfuse: {calc_err}")

        # Ingest into active Langfuse span
        try:
            usage_details = {
                "input": p_tokens,
                "output": c_tokens,
                "total": tot_tokens,
                "input_cache_hit": c_hit,
                "input_cache_miss": c_miss,
            }
            metadata: Dict[str, Any] = {
                "stage": self.stage,
                "session_id": self.session_id,
                "call_identifier": self.call_identifier,
                "duration_ms": duration_ms,
            }
            if calculated_cost_dec is not None:
                metadata["application_calculated_cost"] = str(calculated_cost_dec)
                metadata["peak_window"] = is_deepseek_peak(req_dt)

            self.span.update(
                model=actual_model,
                usage_details=usage_details,
                cost_details=cost_details,
                metadata=metadata,
            )
            return {
                "model": actual_model,
                "tokens": usage_details,
                "cost": cost_details,
                "calculated_cost_dec": calculated_cost_dec,
            }
        except Exception as update_err:
            logger.warning(f"[LangfuseService] Error updating generation span: {update_err}")
            return None

    def record_error(self, error: Exception) -> None:
        """Records error status on the active observation span."""
        if self.span is None:
            return
        try:
            self.span.update(
                level="ERROR",
                status_message=str(error),
                cost_details={"input": 0.0, "output": 0.0, "total": 0.0},
            )
        except Exception as e:
            logger.debug(f"[LangfuseService] Error setting span error status: {e}")


class LangfuseService:
    """
    Singleton service managing Langfuse client lifecycle and observation tracking.
    """

    def __init__(
        self,
        public_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self._public_key = public_key
        self._secret_key = secret_key
        self._base_url = base_url
        self._client: Optional[Any] = None
        self._initialized = False

    @property
    def is_configured(self) -> bool:
        """Checks if valid non-placeholder Langfuse credentials are provided."""
        pk = (self._public_key if self._public_key is not None else os.getenv("LANGFUSE_PUBLIC_KEY", "")).strip()
        sk = (self._secret_key if self._secret_key is not None else os.getenv("LANGFUSE_SECRET_KEY", "")).strip()
        if not pk or not sk:
            return False
        if pk.startswith("pk-lf-...") or "placeholder" in pk.lower() or "placeholder" in sk.lower():
            return False
        return True

    def get_client(self) -> Optional[Any]:
        """Lazy-loads and caches the Langfuse client if configured."""
        if not self.is_configured:
            return None

        if self._client is not None:
            return self._client

        if self._initialized:
            return self._client

        self._initialized = True
        try:
            from langfuse import Langfuse

            pk = self._public_key if self._public_key is not None else os.getenv("LANGFUSE_PUBLIC_KEY", "")
            sk = self._secret_key if self._secret_key is not None else os.getenv("LANGFUSE_SECRET_KEY", "")
            host = (
                self._base_url
                or os.getenv("LANGFUSE_BASE_URL")
                or os.getenv("LANGFUSE_HOST")
                or "https://cloud.langfuse.com"
            )

            client = Langfuse(public_key=pk, secret_key=sk, host=host)
            self._client = client
            logger.info(f"[LangfuseService] Initialized Langfuse client for host: {host}")
            return self._client
        except Exception as init_err:
            logger.warning(f"[LangfuseService] Failed to initialize Langfuse client: {init_err}")
            self._client = None
            return None

    @staticmethod
    def get_trace_id_for_session(session_id: Union[str, uuid.UUID]) -> str:
        """
        Generates a deterministic 32-character lowercase hexadecimal trace ID
        for a given session ID, conforming to OpenTelemetry specifications.
        Uses Langfuse.create_trace_id(seed=sid_str) or equivalent SHA-256 digest.
        """
        sid_str = str(session_id).strip()
        try:
            from langfuse import Langfuse
            return Langfuse.create_trace_id(seed=sid_str)
        except Exception:
            import hashlib
            return hashlib.sha256(sid_str.encode("utf-8")).digest()[:16].hex()

    @contextmanager
    def observe_session(
        self,
        session_id: Union[str, uuid.UUID],
        name: str = "copilot_session",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Generator[Optional[Any], None, None]:
        """
        Creates or binds a root session-level trace/span for the given session ID.
        Any child observations started within this context will automatically
        inherit this trace and nest under this session span.
        """
        sid_str = str(session_id).strip()
        client = None
        try:
            client = self.get_client()
        except Exception as e:
            logger.warning(f"[LangfuseService] Error accessing client in observe_session: {e}")

        if client is None:
            yield None
            return

        trace_id = self.get_trace_id_for_session(sid_str)
        meta = dict(metadata or {})
        meta["session_id"] = sid_str

        span_cm = None
        span = None
        try:
            span_cm = client.start_as_current_observation(
                name=name,
                as_type="span",
                trace_context={"trace_id": trace_id},
                metadata=meta,
            )
            span = span_cm.__enter__()
            if span is not None and hasattr(span, "_otel_span") and span._otel_span is not None:
                try:
                    from langfuse._client.attributes import LangfuseOtelSpanAttributes
                    span._otel_span.set_attribute(LangfuseOtelSpanAttributes.TRACE_SESSION_ID, sid_str)
                    span._otel_span.set_attribute(LangfuseOtelSpanAttributes.TRACE_NAME, name)
                except Exception as attr_err:
                    logger.debug(f"[LangfuseService] Notice setting OTEL span attributes: {attr_err}")
        except Exception as obs_err:
            logger.warning(f"[LangfuseService] Failed to start session trace '{name}': {obs_err}")

        try:
            yield span
        finally:
            if span_cm is not None:
                try:
                    span_cm.__exit__(None, None, None)
                except Exception as exit_err:
                    logger.debug(f"[LangfuseService] Session span exit notice: {exit_err}")

    @contextmanager
    def observe_generation(
        self,
        name: str,
        session_id: Optional[Union[str, uuid.UUID]] = None,
        stage: Optional[str] = None,
        model: Optional[str] = None,
        call_identifier: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
    ) -> Generator[GenerationObservationContext, None, None]:
        """
        Context manager creating exactly ONE Langfuse generation observation.
        When session_id is provided, automatically correlates the generation with
        the session's deterministic trace, enabling unified session-level aggregation
        of latency, tokens, and costs across all Copilot operations.
        Fails open safely when Langfuse is disabled or errors occur.
        """
        sid_str = str(session_id) if session_id else None
        computed_trace_id = trace_id or (self.get_trace_id_for_session(sid_str) if sid_str else None)

        client = None
        try:
            client = self.get_client()
        except Exception as e:
            logger.warning(f"[LangfuseService] Error accessing client: {e}")

        if client is None:
            yield GenerationObservationContext(
                span=None,
                model=model,
                stage=stage,
                session_id=session_id,
                call_identifier=call_identifier,
                trace_id=computed_trace_id,
            )
            return

        meta = dict(metadata or {})
        meta["stage"] = stage
        if sid_str:
            meta["session_id"] = sid_str
        if call_identifier:
            meta["call_identifier"] = call_identifier
        if computed_trace_id:
            meta["trace_id"] = computed_trace_id

        obs_kwargs: Dict[str, Any] = {
            "name": name,
            "as_type": "generation",
            "model": model,
            "metadata": meta,
        }
        if computed_trace_id:
            obs_kwargs["trace_context"] = {"trace_id": computed_trace_id}

        span_cm = None
        span = None
        try:
            span_cm = client.start_as_current_observation(**obs_kwargs)
            span = span_cm.__enter__()
            if span is not None and hasattr(span, "_otel_span") and span._otel_span is not None:
                try:
                    from langfuse._client.attributes import LangfuseOtelSpanAttributes
                    if sid_str:
                        span._otel_span.set_attribute(LangfuseOtelSpanAttributes.TRACE_SESSION_ID, sid_str)
                        span._otel_span.set_attribute(LangfuseOtelSpanAttributes.TRACE_NAME, "copilot_session")
                except Exception as attr_err:
                    logger.debug(f"[LangfuseService] Notice setting OTEL span attributes: {attr_err}")
        except Exception as obs_err:
            logger.warning(f"[LangfuseService] Failed to start observation in '{name}': {obs_err}")

        ctx = GenerationObservationContext(
            span=span,
            model=model,
            stage=stage,
            session_id=session_id,
            call_identifier=call_identifier,
            trace_id=computed_trace_id,
        )

        try:
            yield ctx
        finally:
            if span_cm is not None:
                try:
                    span_cm.__exit__(None, None, None)
                except Exception as exit_err:
                    logger.debug(f"[LangfuseService] Span exit notice: {exit_err}")

    def flush(self) -> None:
        """Flushes pending events safely without raising exceptions."""
        if self._client is not None:
            try:
                self._client.flush()
            except Exception as e:
                logger.debug(f"[LangfuseService] Flush warning: {e}")


# Global singleton instance for application-wide use
langfuse_service = LangfuseService()
