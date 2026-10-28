"""
Copilot Usage & Credit Dashboard Service.
=========================================
Provides:
1. DeepSeek balance retrieval with in-memory TTL caching and safe error isolation.
2. Global usage aggregation across sessions and stages.
3. Paginated session usage summaries with meeting duration and token/cost rollups.
4. Detailed per-session breakdown with stage-level aggregation and chronological immutable call records.
"""

import time
import uuid
import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple, Union
import httpx
from loguru import logger
from tortoise.functions import Sum, Count
from tortoise.expressions import Q
import zoneinfo
from datetime import date, time as dt_time, timedelta, timezone

from services.copilot.src.core.config import Settings
from services.copilot.src.models.copilot import (
    CopilotSessionModel,
    CopilotLLMUsageRecordModel,
)


def parse_date_range(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    preset: Optional[str] = None,
    timezone_str: str = "UTC"
) -> Tuple[Optional[datetime.datetime], Optional[datetime.datetime], str, str]:
    """
    Parses and calculates date range boundaries using half-open intervals:
    start_datetime <= timestamp < day_after_end_datetime.
    
    Returns:
        (start_dt_utc, end_dt_utc, applied_preset, resolved_timezone)
    """
    try:
        tz = zoneinfo.ZoneInfo(timezone_str) if timezone_str else zoneinfo.ZoneInfo("UTC")
        resolved_tz_name = timezone_str or "UTC"
    except Exception:
        tz = zoneinfo.ZoneInfo("UTC")
        resolved_tz_name = "UTC"

    now_tz = datetime.datetime.now(tz)
    today_d = now_tz.date()

    # 1. Check explicit custom range
    if start_date and end_date:
        def _parse_endpoint(val: str, is_end: bool) -> datetime.datetime:
            val = val.strip()
            if "T" in val:
                dt_val = datetime.datetime.fromisoformat(val.replace("Z", "+00:00"))
                if dt_val.tzinfo is None:
                    dt_val = dt_val.replace(tzinfo=tz)
                return dt_val
            else:
                d_val = date.fromisoformat(val)
                if is_end:
                    return datetime.datetime.combine(d_val + timedelta(days=1), dt_time.min, tzinfo=tz)
                else:
                    return datetime.datetime.combine(d_val, dt_time.min, tzinfo=tz)

        start_dt = _parse_endpoint(start_date, is_end=False)
        end_dt = _parse_endpoint(end_date, is_end=True)

        if start_dt > end_dt:
            raise ValueError("Start date cannot be after end date")

        return (
            start_dt.astimezone(timezone.utc),
            end_dt.astimezone(timezone.utc),
            "custom",
            resolved_tz_name
        )

    # 2. Handle Presets
    effective_preset = (preset or "last_7_days").strip().lower()

    if effective_preset in ("all", "all_time"):
        return (None, None, "all_time", resolved_tz_name)
    elif effective_preset == "today":
        start_dt = datetime.datetime.combine(today_d, dt_time.min, tzinfo=tz)
        end_dt = datetime.datetime.combine(today_d + timedelta(days=1), dt_time.min, tzinfo=tz)
    elif effective_preset == "yesterday":
        yest_d = today_d - timedelta(days=1)
        start_dt = datetime.datetime.combine(yest_d, dt_time.min, tzinfo=tz)
        end_dt = datetime.datetime.combine(today_d, dt_time.min, tzinfo=tz)
    elif effective_preset == "last_7_days":
        start_d = today_d - timedelta(days=6)
        start_dt = datetime.datetime.combine(start_d, dt_time.min, tzinfo=tz)
        end_dt = datetime.datetime.combine(today_d + timedelta(days=1), dt_time.min, tzinfo=tz)
    elif effective_preset == "last_30_days":
        start_d = today_d - timedelta(days=29)
        start_dt = datetime.datetime.combine(start_d, dt_time.min, tzinfo=tz)
        end_dt = datetime.datetime.combine(today_d + timedelta(days=1), dt_time.min, tzinfo=tz)
    elif effective_preset == "this_month":
        start_d = date(today_d.year, today_d.month, 1)
        start_dt = datetime.datetime.combine(start_d, dt_time.min, tzinfo=tz)
        end_dt = datetime.datetime.combine(today_d + timedelta(days=1), dt_time.min, tzinfo=tz)
    else:
        effective_preset = "last_7_days"
        start_d = today_d - timedelta(days=6)
        start_dt = datetime.datetime.combine(start_d, dt_time.min, tzinfo=tz)
        end_dt = datetime.datetime.combine(today_d + timedelta(days=1), dt_time.min, tzinfo=tz)

    return (
        start_dt.astimezone(timezone.utc),
        end_dt.astimezone(timezone.utc),
        effective_preset,
        resolved_tz_name
    )


class CopilotDashboardUsageService:
    """
    Manages usage aggregation and external DeepSeek credit balance queries.
    """

    def __init__(self, cache_ttl_seconds: float = 60.0):
        self._cache_ttl_seconds: float = cache_ttl_seconds
        self._cached_balance: Optional[Dict[str, Any]] = None
        self._cache_expiry_monotonic: float = 0.0

    def clear_balance_cache(self) -> None:
        """Utility for testing: resets the in-memory balance cache."""
        self._cached_balance = None
        self._cache_expiry_monotonic = 0.0

    async def get_deepseek_balance(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Retrieves current DeepSeek credit/account balance with in-memory TTL caching.
        
        Guarantees:
        - Never logs or exposes API keys or Authorization headers.
        - Uses short HTTP timeout (5.0s).
        - Returns normalized response shape.
        - Isolates failures to never throw unhandled exceptions to callers.
        - Returns cached response if within TTL.
        """
        now_mono = time.monotonic()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        # 1. Return cached balance if still valid and not forcing refresh
        if not force_refresh and self._cached_balance is not None and now_mono < self._cache_expiry_monotonic:
            cached_copy = dict(self._cached_balance)
            cached_copy["cached"] = True
            return cached_copy

        api_key = Settings.DEEPSEEK_API_KEY
        if not api_key:
            logger.warning("[UsageDashboard] DeepSeek API key is not configured.")
            return {
                "is_available": False,
                "balance": None,
                "currency": "USD",
                "total_balance": None,
                "granted_balance": None,
                "topped_up_balance": None,
                "balance_infos": [],
                "error": "DeepSeek API key is not configured",
                "source": "deepseek",
                "cached": False,
                "retrieved_at": now_iso,
            }

        base_url = (Settings.DEEPSEEK_BASE_URL or "https://api.deepseek.com").rstrip("/")
        balance_url = f"{base_url}/user/balance"

        try:
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            }
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(balance_url, headers=headers)

            if resp.status_code != 200:
                logger.warning(
                    f"[UsageDashboard] DeepSeek balance endpoint returned HTTP {resp.status_code}"
                )
                if self._cached_balance is not None:
                    stale_copy = dict(self._cached_balance)
                    stale_copy["cached"] = True
                    stale_copy["stale"] = True
                    return stale_copy
                return {
                    "is_available": False,
                    "balance": None,
                    "currency": "USD",
                    "total_balance": None,
                    "granted_balance": None,
                    "topped_up_balance": None,
                    "balance_infos": [],
                    "error": f"Provider error (HTTP {resp.status_code})",
                    "source": "deepseek",
                    "cached": False,
                    "retrieved_at": now_iso,
                }

            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("Malformed balance response: expected JSON object")

            is_avail = bool(data.get("is_available", True))
            balance_infos = data.get("balance_infos", [])

            # Parse primary balance
            primary_balance_val: Optional[float] = None
            primary_currency: str = "USD"
            total_bal_str: Optional[str] = None
            granted_bal_str: Optional[str] = None
            topped_bal_str: Optional[str] = None

            if isinstance(balance_infos, list) and len(balance_infos) > 0:
                # Prefer USD entry if present
                selected_info = balance_infos[0]
                for info in balance_infos:
                    if isinstance(info, dict) and info.get("currency") == "USD":
                        selected_info = info
                        break

                if isinstance(selected_info, dict):
                    primary_currency = selected_info.get("currency", "USD")
                    total_bal_str = str(selected_info.get("total_balance", "0"))
                    granted_bal_str = str(selected_info.get("granted_balance", "0"))
                    topped_bal_str = str(selected_info.get("topped_up_balance", "0"))
                    try:
                        primary_balance_val = float(total_bal_str)
                    except (ValueError, TypeError):
                        primary_balance_val = 0.0
            elif "total_balance" in data or "balance" in data:
                raw_bal = data.get("total_balance", data.get("balance"))
                total_bal_str = str(raw_bal) if raw_bal is not None else None
                primary_currency = str(data.get("currency", "USD"))
                try:
                    primary_balance_val = float(raw_bal) if raw_bal is not None else None
                except (ValueError, TypeError):
                    primary_balance_val = None

            normalized = {
                "is_available": is_avail,
                "balance": primary_balance_val,
                "currency": primary_currency,
                "total_balance": total_bal_str,
                "granted_balance": granted_bal_str,
                "topped_up_balance": topped_bal_str,
                "balance_infos": balance_infos if isinstance(balance_infos, list) else [],
                "source": "deepseek",
                "cached": False,
                "retrieved_at": now_iso,
            }

            # Cache successful response
            self._cached_balance = dict(normalized)
            self._cache_expiry_monotonic = now_mono + self._cache_ttl_seconds
            return normalized

        except httpx.TimeoutException:
            logger.warning("[UsageDashboard] Timeout querying DeepSeek balance.")
            if self._cached_balance is not None:
                stale_copy = dict(self._cached_balance)
                stale_copy["cached"] = True
                stale_copy["stale"] = True
                return stale_copy
            return {
                "is_available": False,
                "balance": None,
                "currency": "USD",
                "total_balance": None,
                "granted_balance": None,
                "topped_up_balance": None,
                "balance_infos": [],
                "error": "Request timed out",
                "source": "deepseek",
                "cached": False,
                "retrieved_at": now_iso,
            }
        except Exception as err:
            logger.warning(f"[UsageDashboard] Error retrieving DeepSeek balance: {err}")
            if self._cached_balance is not None:
                stale_copy = dict(self._cached_balance)
                stale_copy["cached"] = True
                stale_copy["stale"] = True
                return stale_copy
            return {
                "is_available": False,
                "balance": None,
                "currency": "USD",
                "total_balance": None,
                "granted_balance": None,
                "topped_up_balance": None,
                "balance_infos": [],
                "error": f"Failed to retrieve balance: {type(err).__name__}",
                "source": "deepseek",
                "cached": False,
                "retrieved_at": now_iso,
            }

    async def get_usage_summary(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        preset: Optional[str] = None,
        timezone_str: str = "UTC"
    ) -> Dict[str, Any]:
        """
        Calculates dashboard-level usage totals from immutable records and sessions
        filtered by half-open interval: start_datetime <= timestamp < day_after_end_datetime.
        """
        start_utc, end_utc, applied_preset, tz_name = parse_date_range(
            start_date=start_date,
            end_date=end_date,
            preset=preset,
            timezone_str=timezone_str
        )

        # 1. Aggregate usage metrics across filtered LLM usage records
        rec_query = CopilotLLMUsageRecordModel.all()
        if start_utc:
            rec_query = rec_query.filter(created_at__gte=start_utc)
        if end_utc:
            rec_query = rec_query.filter(created_at__lt=end_utc)

        all_records = await rec_query

        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_tokens = 0
        total_cache_hit_tokens = 0
        total_cache_miss_tokens = 0
        total_cost_dec = Decimal("0.000000")
        deepseek_cost_dec = Decimal("0.000000")
        groq_cost_dec = Decimal("0.000000")
        other_cost_dec = Decimal("0.000000")
        total_llm_calls = len(all_records)
        deepseek_llm_calls = 0
        groq_llm_calls = 0
        other_llm_calls = 0
        deepseek_prompt_tokens = 0
        deepseek_completion_tokens = 0
        deepseek_cache_hit_tokens = 0
        deepseek_cache_miss_tokens = 0
        groq_prompt_tokens = 0
        groq_completion_tokens = 0
        groq_total_tokens = 0

        # Stage level map
        stage_map: Dict[str, Dict[str, Any]] = {}
        sessions_with_usage_set = set()

        for rec in all_records:
            hit_tok = int(rec.cache_hit_tokens or 0)
            miss_tok = int(rec.cache_miss_tokens or 0)
            p_tok = int(rec.prompt_tokens or 0)
            c_tok = int(rec.completion_tokens or 0)
            t_tok = int(rec.total_tokens or 0)
            cost_d = Decimal(str(rec.cost_usd or 0))
            dur_ms = int(rec.duration_ms or 0)

            total_prompt_tokens += p_tok
            total_completion_tokens += c_tok
            total_tokens += t_tok
            total_cache_hit_tokens += hit_tok
            total_cache_miss_tokens += miss_tok
            total_cost_dec += cost_d

            # Model & Provider Attribution
            model_name = str(rec.model or "").strip().lower()
            is_deepseek = model_name.startswith("deepseek")
            is_groq = model_name.startswith("llama") or "groq" in model_name

            if is_deepseek:
                deepseek_cost_dec += cost_d
                deepseek_llm_calls += 1
                deepseek_prompt_tokens += p_tok
                deepseek_completion_tokens += c_tok
                deepseek_cache_hit_tokens += hit_tok
                deepseek_cache_miss_tokens += miss_tok
            elif is_groq:
                groq_cost_dec += cost_d
                groq_llm_calls += 1
                groq_prompt_tokens += p_tok
                groq_completion_tokens += c_tok
                groq_total_tokens += t_tok
            else:
                other_cost_dec += cost_d
                other_llm_calls += 1

            if rec.session_id:
                sessions_with_usage_set.add(str(rec.session_id))

            st = rec.stage or "unknown"
            if st not in stage_map:
                stage_map[st] = {
                    "stage": st,
                    "calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "cost_dec": Decimal("0.000000"),
                    "duration_ms": 0,
                }
            stage_map[st]["calls"] += 1
            stage_map[st]["prompt_tokens"] += p_tok
            stage_map[st]["completion_tokens"] += c_tok
            stage_map[st]["total_tokens"] += t_tok
            stage_map[st]["cost_dec"] += cost_d
            stage_map[st]["duration_ms"] += dur_ms

        stage_breakdown = []
        for st_name, sdata in stage_map.items():
            stage_breakdown.append({
                "stage": st_name,
                "calls": sdata["calls"],
                "prompt_tokens": sdata["prompt_tokens"],
                "completion_tokens": sdata["completion_tokens"],
                "total_tokens": sdata["total_tokens"],
                "cost_usd": float(round(sdata["cost_dec"], 6)),
                "duration_ms": sdata["duration_ms"],
            })

        # Sort stages deterministically by cost descending, then stage name
        stage_breakdown.sort(key=lambda x: (-x["cost_usd"], x["stage"]))

        # 2. Aggregate session counts and meeting durations
        sess_query = CopilotSessionModel.all()
        if start_utc and end_utc:
            sess_query = sess_query.filter(
                (Q(meeting_started_at__gte=start_utc) & Q(meeting_started_at__lt=end_utc))
                | (Q(meeting_started_at__isnull=True) & Q(timestamp__gte=start_utc) & Q(timestamp__lt=end_utc))
                | Q(session_id__in=sessions_with_usage_set)
            )
        all_sessions = await sess_query
        total_sessions = len(all_sessions)
        total_meeting_seconds = 0
        seen_sessions = set()

        for sess in all_sessions:
            if sess.session_id not in seen_sessions:
                seen_sessions.add(sess.session_id)
                if sess.meeting_duration_seconds is not None and sess.meeting_duration_seconds > 0:
                    total_meeting_seconds += int(sess.meeting_duration_seconds)

        total_meeting_minutes = round(total_meeting_seconds / 60.0, 1)

        return {
            "total_cost_usd": float(round(total_cost_dec, 6)),
            "balance_consumed_usd": float(round(deepseek_cost_dec, 6)),
            "deepseek_cost_usd": float(round(deepseek_cost_dec, 6)),
            "groq_cost_usd": float(round(groq_cost_dec, 6)),
            "other_cost_usd": float(round(other_cost_dec, 6)),
            "total_tokens": total_tokens,
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "cache_hit_tokens": total_cache_hit_tokens,
            "cache_miss_tokens": total_cache_miss_tokens,
            "total_llm_calls": total_llm_calls,
            "deepseek_llm_calls": deepseek_llm_calls,
            "groq_llm_calls": groq_llm_calls,
            "other_llm_calls": other_llm_calls,
            "deepseek_prompt_tokens": deepseek_prompt_tokens,
            "deepseek_completion_tokens": deepseek_completion_tokens,
            "deepseek_cache_hit_tokens": deepseek_cache_hit_tokens,
            "deepseek_cache_miss_tokens": deepseek_cache_miss_tokens,
            "groq_prompt_tokens": groq_prompt_tokens,
            "groq_completion_tokens": groq_completion_tokens,
            "groq_total_tokens": groq_total_tokens,
            "total_meeting_duration_seconds": total_meeting_seconds,
            "total_meeting_duration_minutes": total_meeting_minutes,
            "total_sessions": total_sessions,
            "sessions_with_usage": len(sessions_with_usage_set),
            "stage_breakdown": stage_breakdown,
            "start_date": start_utc.isoformat() if start_utc else None,
            "end_date": end_utc.isoformat() if end_utc else None,
            "applied_preset": applied_preset,
            "timezone": tz_name,
            "cost_accounting_status": "application_estimated",
            "provider_billing_model": Settings.DEEPSEEK_MODEL,
            "provider_usage_api_available": False,
        }

    async def get_session_usage_list(
        self,
        page: int = 1,
        limit: int = 20,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        preset: Optional[str] = None,
        timezone_str: str = "UTC"
    ) -> Dict[str, Any]:
        """
        Provides paginated session-level usage list, optionally filtered by date range.
        """
        if page < 1:
            raise ValueError("Page must be greater than or equal to 1")
        if limit < 1 or limit > 100:
            raise ValueError("Limit must be between 1 and 100")

        start_utc, end_utc, applied_preset, tz_name = parse_date_range(
            start_date=start_date,
            end_date=end_date,
            preset=preset,
            timezone_str=timezone_str
        )

        sess_query = CopilotSessionModel.all()
        if start_utc and end_utc:
            active_usage_session_ids = await CopilotLLMUsageRecordModel.filter(
                created_at__gte=start_utc,
                created_at__lt=end_utc,
                session_id__isnull=False
            ).distinct().values_list("session_id", flat=True)

            sess_query = sess_query.filter(
                (Q(meeting_started_at__gte=start_utc) & Q(meeting_started_at__lt=end_utc))
                | (Q(meeting_started_at__isnull=True) & Q(timestamp__gte=start_utc) & Q(timestamp__lt=end_utc))
                | Q(session_id__in=active_usage_session_ids)
            )

        total_sessions = await sess_query.count()
        total_pages = (total_sessions + limit - 1) // limit if total_sessions > 0 else 0

        offset = (page - 1) * limit
        # Order by session timestamp descending so newest sessions always appear first
        sessions = (
            await sess_query
            .order_by("-timestamp")
            .offset(offset)
            .limit(limit)
        )

        if not sessions:
            return {
                "items": [],
                "page": page,
                "limit": limit,
                "total": total_sessions,
                "total_pages": total_pages,
            }

        session_ids = [s.session_id for s in sessions]

        # Batch fetch all lifetime usage records for this page of sessions (unfiltered by date)
        # to ensure the meeting's true lifetime cost is preserved.
        records = await CopilotLLMUsageRecordModel.filter(session_id__in=session_ids).all()

        session_usage_map: Dict[str, Dict[str, Any]] = {}
        for r in records:
            sid_str = str(r.session_id)
            if sid_str not in session_usage_map:
                session_usage_map[sid_str] = {
                    "lifetime_tokens": 0,
                    "lifetime_prompt_tokens": 0,
                    "lifetime_completion_tokens": 0,
                    "lifetime_cost_dec": Decimal("0.000000"),
                    "lifetime_calls": 0,
                    "period_tokens": 0,
                    "period_cost_dec": Decimal("0.000000"),
                    "period_calls": 0,
                }

            c_dec = Decimal(str(r.cost_usd or 0))
            t_tok = int(r.total_tokens or 0)
            p_tok = int(r.prompt_tokens or 0)
            comp_tok = int(r.completion_tokens or 0)

            # Accumulate lifetime metrics for this session
            session_usage_map[sid_str]["lifetime_tokens"] += t_tok
            session_usage_map[sid_str]["lifetime_prompt_tokens"] += p_tok
            session_usage_map[sid_str]["lifetime_completion_tokens"] += comp_tok
            session_usage_map[sid_str]["lifetime_cost_dec"] += c_dec
            session_usage_map[sid_str]["lifetime_calls"] += 1

            # Accumulate period-specific metrics if record falls within selected window
            in_period = True
            rec_created = getattr(r, "created_at", None)
            if start_utc and isinstance(rec_created, datetime.datetime):
                in_period = in_period and (rec_created >= start_utc)
            if end_utc and isinstance(rec_created, datetime.datetime):
                in_period = in_period and (rec_created < end_utc)

            if in_period:
                session_usage_map[sid_str]["period_tokens"] += t_tok
                session_usage_map[sid_str]["period_cost_dec"] += c_dec
                session_usage_map[sid_str]["period_calls"] += 1

        items = []
        for s in sessions:
            sid_str = str(s.session_id)
            usage_data = session_usage_map.get(sid_str, {
                "lifetime_tokens": 0,
                "lifetime_prompt_tokens": 0,
                "lifetime_completion_tokens": 0,
                "lifetime_cost_dec": Decimal("0.000000"),
                "lifetime_calls": 0,
                "period_tokens": 0,
                "period_cost_dec": Decimal("0.000000"),
                "period_calls": 0,
            })

            dur_sec = s.meeting_duration_seconds
            dur_min = round(dur_sec / 60.0, 1) if dur_sec is not None else None

            lifetime_cost = float(round(usage_data["lifetime_cost_dec"], 6))
            period_cost = float(round(usage_data["period_cost_dec"], 6))

            items.append({
                "session_id": sid_str,
                "timestamp": s.timestamp.isoformat() if s.timestamp else None,
                "meeting_started_at": s.meeting_started_at.isoformat() if s.meeting_started_at else None,
                "meeting_ended_at": s.meeting_ended_at.isoformat() if s.meeting_ended_at else None,
                "meeting_duration_seconds": dur_sec,
                "meeting_duration_minutes": dur_min,
                "total_tokens": usage_data["lifetime_tokens"],
                "prompt_tokens": usage_data["lifetime_prompt_tokens"],
                "completion_tokens": usage_data["lifetime_completion_tokens"],
                "total_meeting_cost_usd": lifetime_cost,
                "total_cost_usd": lifetime_cost,
                "period_cost_usd": period_cost,
                "period_tokens": usage_data["period_tokens"],
                "period_llm_call_count": usage_data["period_calls"],
                "llm_call_count": usage_data["lifetime_calls"],
            })

        return {
            "items": items,
            "page": page,
            "limit": limit,
            "total": total_sessions,
            "total_pages": total_pages,
            "start_date": start_utc.isoformat() if start_utc else None,
            "end_date": end_utc.isoformat() if end_utc else None,
            "applied_preset": applied_preset,
            "timezone": tz_name,
            "cost_accounting_status": "application_estimated",
        }

    async def get_session_usage_detail(self, session_id: Union[str, uuid.UUID]) -> Optional[Dict[str, Any]]:
        """
        Provides complete session detail with stage breakdown and individual immutable call records.
        """
        try:
            if isinstance(session_id, uuid.UUID):
                sid_uuid = session_id
            else:
                sid_uuid = uuid.UUID(str(session_id))
        except (ValueError, TypeError):
            return None

        session = await CopilotSessionModel.get_or_none(session_id=sid_uuid)
        if not session:
            return None

        # Fetch immutable records in chronological order
        records = await CopilotLLMUsageRecordModel.filter(session_id=sid_uuid).order_by("created_at")

        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_tokens = 0
        total_cost_dec = Decimal("0.000000")

        stage_map: Dict[str, Dict[str, Any]] = {}
        calls_list = []

        for r in records:
            p_tok = int(r.prompt_tokens or 0)
            c_tok = int(r.completion_tokens or 0)
            t_tok = int(r.total_tokens or 0)
            cost_d = Decimal(str(r.cost_usd or 0))
            dur_ms = int(r.duration_ms or 0)

            total_prompt_tokens += p_tok
            total_completion_tokens += c_tok
            total_tokens += t_tok
            total_cost_dec += cost_d

            st = r.stage or "unknown"
            if st not in stage_map:
                stage_map[st] = {
                    "stage": st,
                    "calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "cost_dec": Decimal("0.000000"),
                    "duration_ms": 0,
                }
            stage_map[st]["calls"] += 1
            stage_map[st]["prompt_tokens"] += p_tok
            stage_map[st]["completion_tokens"] += c_tok
            stage_map[st]["total_tokens"] += t_tok
            stage_map[st]["cost_dec"] += cost_d
            stage_map[st]["duration_ms"] += dur_ms

            calls_list.append({
                "id": str(r.id),
                "stage": r.stage,
                "call_identifier": r.call_identifier,
                "model": r.model,
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": t_tok,
                "cache_hit_tokens": int(r.cache_hit_tokens or 0),
                "cache_miss_tokens": int(r.cache_miss_tokens or 0),
                "cost_usd": float(round(cost_d, 6)),
                "duration_ms": dur_ms,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            })

        stage_breakdown = []
        for st_name, sdata in stage_map.items():
            stage_breakdown.append({
                "stage": st_name,
                "calls": sdata["calls"],
                "prompt_tokens": sdata["prompt_tokens"],
                "completion_tokens": sdata["completion_tokens"],
                "total_tokens": sdata["total_tokens"],
                "cost_usd": float(round(sdata["cost_dec"], 6)),
                "duration_ms": sdata["duration_ms"],
            })
        stage_breakdown.sort(key=lambda x: (-x["cost_usd"], x["stage"]))

        dur_sec = session.meeting_duration_seconds
        dur_min = round(dur_sec / 60.0, 1) if dur_sec is not None else None

        return {
            "session_id": str(session.session_id),
            "timestamp": session.timestamp.isoformat() if session.timestamp else None,
            "meeting_started_at": session.meeting_started_at.isoformat() if session.meeting_started_at else None,
            "meeting_ended_at": session.meeting_ended_at.isoformat() if session.meeting_ended_at else None,
            "meeting_duration_seconds": dur_sec,
            "meeting_duration_minutes": dur_min,
            "total_tokens": total_tokens,
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "total_meeting_cost_usd": float(round(total_cost_dec, 6)),
            "total_cost_usd": float(round(total_cost_dec, 6)),
            "llm_call_count": len(records),
            "stage_breakdown": stage_breakdown,
            "calls": calls_list,
        }


# Global dashboard service singleton
dashboard_service = CopilotDashboardUsageService()
