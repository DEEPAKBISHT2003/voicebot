import uuid
import datetime
from datetime import date, time as dt_time, timedelta, timezone
from typing import Optional, Dict, Any, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, status
from loguru import logger
from tortoise import Tortoise

from services.auth.src.models.user import UserModel
from services.auth.src.deps import get_current_user

router = APIRouter()

DEFAULT_APP_TIMEZONE = "Asia/Kolkata"


def get_resolved_timezone(timezone_str: Optional[str] = None) -> Tuple[datetime.tzinfo, str]:
    """
    Safely resolves timezone string to a tzinfo instance, defaulting to Asia/Kolkata.
    Falls back gracefully if zoneinfo / tzdata is unavailable on Windows.
    """
    tz_name = (timezone_str or DEFAULT_APP_TIMEZONE).strip()
    try:
        import zoneinfo
        tz = zoneinfo.ZoneInfo(tz_name)
        return tz, tz_name
    except Exception:
        if tz_name in ("Asia/Kolkata", "Asia/Calcutta", "IST"):
            return timezone(timedelta(hours=5, minutes=30)), "Asia/Kolkata"
        elif tz_name.upper() == "UTC":
            return timezone.utc, "UTC"
        else:
            logger.warning(f"[Analytics] Timezone '{tz_name}' not resolved, falling back to Asia/Kolkata.")
            return timezone(timedelta(hours=5, minutes=30)), DEFAULT_APP_TIMEZONE


def parse_analytics_date_boundaries(
    preset: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    timezone_str: Optional[str] = None,
) -> Tuple[Optional[datetime.datetime], Optional[datetime.datetime], str, str, Optional[str], Optional[str]]:
    """
    Calculates timezone-aware half-open intervals [start_utc, end_utc) for interview analytics.

    Presets supported:
      - 'today': Current calendar day (00:00:00 to 23:59:59.999999 local)
      - 'yesterday': Previous calendar day
      - 'this_week': Current week, Monday to Sunday
      - 'this_month': First day of current month to last day of current month
      - 'all_time': Entire historical interview history (no date filter)
      - 'custom': User-selected start_date and end_date (inclusive calendar days)

    Validations:
      - start_date and end_date must be valid ISO YYYY-MM-DD
      - start_date cannot be after end_date
      - Future dates are rejected (end_date cannot exceed today)

    Returns:
      (start_utc, end_utc, effective_preset, resolved_tz_name, start_date_str, end_date_str)
    """
    tz, tz_name = get_resolved_timezone(timezone_str)
    now_local = datetime.datetime.now(tz)
    today_d = now_local.date()

    # Normalize preset string
    norm_preset = (preset or "").strip().lower()

    # 1. Custom Range
    if norm_preset == "custom" or (start_date and end_date):
        if not start_date or not end_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Both 'start_date' and 'end_date' are required when using custom date range.",
            )
        try:
            start_d = date.fromisoformat(start_date.strip())
            end_d = date.fromisoformat(end_date.strip())
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid date format. Expected YYYY-MM-DD for 'start_date' and 'end_date'.",
            )

        if start_d > end_d:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Validation error: 'start_date' cannot be later than 'end_date'.",
            )

        if end_d > today_d:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Validation error: Future dates are not permitted.",
            )

        start_local = datetime.datetime.combine(start_d, dt_time.min, tzinfo=tz)
        end_local = datetime.datetime.combine(end_d + timedelta(days=1), dt_time.min, tzinfo=tz)

        return (
            start_local.astimezone(timezone.utc),
            end_local.astimezone(timezone.utc),
            "custom",
            tz_name,
            start_d.isoformat(),
            end_d.isoformat(),
        )

    # 2. Preset Selection (Default: 'all_time' if not specified)
    effective_preset = norm_preset or "all_time"

    if effective_preset in ("all_time", "all"):
        return (None, None, "all_time", tz_name, None, None)

    elif effective_preset == "today":
        start_local = datetime.datetime.combine(today_d, dt_time.min, tzinfo=tz)
        end_local = datetime.datetime.combine(today_d + timedelta(days=1), dt_time.min, tzinfo=tz)
        return (
            start_local.astimezone(timezone.utc),
            end_local.astimezone(timezone.utc),
            "today",
            tz_name,
            today_d.isoformat(),
            today_d.isoformat(),
        )

    elif effective_preset == "yesterday":
        yesterday_d = today_d - timedelta(days=1)
        start_local = datetime.datetime.combine(yesterday_d, dt_time.min, tzinfo=tz)
        end_local = datetime.datetime.combine(today_d, dt_time.min, tzinfo=tz)
        return (
            start_local.astimezone(timezone.utc),
            end_local.astimezone(timezone.utc),
            "yesterday",
            tz_name,
            yesterday_d.isoformat(),
            yesterday_d.isoformat(),
        )

    elif effective_preset in ("this_week", "week"):
        # Monday to Sunday (weekday: Monday is 0, Sunday is 6)
        monday_d = today_d - timedelta(days=today_d.weekday())
        sunday_d = monday_d + timedelta(days=6)
        next_monday_d = monday_d + timedelta(days=7)

        start_local = datetime.datetime.combine(monday_d, dt_time.min, tzinfo=tz)
        end_local = datetime.datetime.combine(next_monday_d, dt_time.min, tzinfo=tz)
        return (
            start_local.astimezone(timezone.utc),
            end_local.astimezone(timezone.utc),
            "this_week",
            tz_name,
            monday_d.isoformat(),
            sunday_d.isoformat(),
        )

    elif effective_preset in ("this_month", "month"):
        first_day_d = date(today_d.year, today_d.month, 1)
        if today_d.month == 12:
            next_month_d = date(today_d.year + 1, 1, 1)
        else:
            next_month_d = date(today_d.year, today_d.month + 1, 1)
        last_day_d = next_month_d - timedelta(days=1)

        start_local = datetime.datetime.combine(first_day_d, dt_time.min, tzinfo=tz)
        end_local = datetime.datetime.combine(next_month_d, dt_time.min, tzinfo=tz)
        return (
            start_local.astimezone(timezone.utc),
            end_local.astimezone(timezone.utc),
            "this_month",
            tz_name,
            first_day_d.isoformat(),
            last_day_d.isoformat(),
        )

    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid preset '{preset}'. Supported options: today, yesterday, this_week, this_month, all_time, custom.",
        )


def format_duration_hh_mm(total_seconds: int) -> str:
    """
    Formats cumulative seconds into HH:MM string.
    Rules:
      - Hours must not reset after 24 hours (e.g. 125 hours 45 mins -> 125:45).
      - Minutes must always be two digits (e.g. 05).
      - Zero duration -> 00:00.
    """
    if total_seconds <= 0:
        return "00:00"
    total_minutes = total_seconds // 60
    hours = total_minutes // 60
    minutes = total_minutes % 60
    return f"{hours:02d}:{minutes:02d}"


@router.get("/analytics/interview-summary")
@router.get("/v1/analytics/interview-summary")
async def get_interview_summary(
    preset: Optional[str] = Query(None, description="Preset: today, yesterday, this_week, this_month, all_time, custom"),
    start_date: Optional[str] = Query(None, description="Start date YYYY-MM-DD (custom range)"),
    end_date: Optional[str] = Query(None, description="End date YYYY-MM-DD (custom range)"),
    user_id: Optional[str] = Query(None, description="Target user ID (admin only) or 'all'"),
    timezone: Optional[str] = Query(DEFAULT_APP_TIMEZONE, description="Timezone for boundary alignment (default: Asia/Kolkata)"),
    current_user: UserModel = Depends(get_current_user),
):
    """
    Interview Activity Analytics Endpoint.

    Returns:
      1. total_interviews: Count of completed/conducted interviews within date range.
      2. total_duration_minutes: Cumulative duration in whole minutes.
      3. formatted_duration: Duration formatted as HH:MM.
      4. date_range: Applied start and end date boundaries and timezone.
      5. user: Target user info (or null for all users).

    RBAC:
      - Regular users (role='USER') can ONLY query their own interview analytics.
      - Administrators (role='ADMIN') can query for themselves, other admins, regular users, or 'all'.
    """
    is_admin = (current_user.role == "ADMIN")
    current_uid_str = str(current_user.id)
    current_email = current_user.email

    target_user_info: Optional[Dict[str, Any]] = None
    query_user_id: Optional[str] = None
    query_user_email: Optional[str] = None
    filter_all_users = False

    # RBAC Enforcement on Target User
    if not is_admin:
        # Non-admin users are strictly confined to their own activity
        if user_id and str(user_id).strip().lower() not in (current_uid_str.lower(), "me"):
            logger.warning(
                f"[Analytics RBAC] Non-admin user {current_email} attempted to access analytics for user_id={user_id}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: Regular users can only access their own interview analytics.",
            )
        query_user_id = current_uid_str
        query_user_email = current_email
        target_user_info = {
            "id": current_uid_str,
            "name": current_user.name or current_user.email,
            "email": current_user.email,
            "role": current_user.role,
        }
    else:
        # Admin User Selection
        if user_id:
            uid_param = str(user_id).strip()
            if uid_param.lower() in ("all", "all_users", "*"):
                filter_all_users = True
                target_user_info = None
            else:
                # Find specified user in UserModel (by UUID or email)
                target_user = None
                try:
                    target_uuid = uuid.UUID(uid_param)
                    target_user = await UserModel.get_or_none(id=target_uuid)
                except ValueError:
                    target_user = await UserModel.get_or_none(email=uid_param.lower())

                if not target_user:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"User with ID or email '{uid_param}' not found.",
                    )

                query_user_id = str(target_user.id)
                query_user_email = target_user.email
                target_user_info = {
                    "id": str(target_user.id),
                    "name": target_user.name or target_user.email,
                    "email": target_user.email,
                    "role": target_user.role,
                }
        else:
            # Default for admin when user_id is omitted: All Users
            filter_all_users = True
            target_user_info = None

    # Calculate date boundaries
    start_utc, end_utc, applied_preset, resolved_tz, start_display, end_display = parse_analytics_date_boundaries(
        preset=preset,
        start_date=start_date,
        end_date=end_date,
        timezone_str=timezone,
    )

    # Database-level aggregation across copilot_sessions and interview_sessions
    conn = Tortoise.get_connection("default")
    dialect = getattr(conn.capabilities, "dialect", "")

    # Build SQL clauses
    # Qualifying criteria for conducted interviews:
    # 1. actual start timestamp is not null
    # 2. actual end timestamp is not null
    # 3. end >= start
    # 4. authoritative duration is not null and > 0
    where_conditions = [
        "meeting_started_at IS NOT NULL",
        "meeting_ended_at IS NOT NULL",
        "meeting_ended_at >= meeting_started_at",
        "meeting_duration_seconds IS NOT NULL",
        "meeting_duration_seconds > 0",
    ]
    params: list = []

    # User filter (if not querying all users)
    if not filter_all_users and query_user_id:
        if dialect == "postgres":
            where_conditions.append("(user_id = ? OR organizer_email = ?)")
            params.extend([uuid.UUID(query_user_id), query_user_email])
        else:
            where_conditions.append("(user_id = ? OR organizer_email = ?)")
            params.extend([query_user_id, query_user_email])

    # Date range filter on actual interview start time
    if start_utc and end_utc:
        if dialect == "postgres":
            where_conditions.append("meeting_started_at >= ? AND meeting_started_at < ?")
            params.extend([start_utc, end_utc])
        else:
            # SQLite stores ISO strings or naive timestamps
            where_conditions.append("meeting_started_at >= ? AND meeting_started_at < ?")
            params.extend([start_utc.isoformat(), end_utc.isoformat()])

    base_where_sql = " AND ".join(where_conditions)

    # Format parameter placeholders for target dialect ($1, $2 vs ?)
    def format_sql(sql: str) -> str:
        if dialect == "postgres":
            parts = sql.split("?")
            out = []
            for i, part in enumerate(parts[:-1]):
                out.append(part)
                out.append(f"${i+1}")
            out.append(parts[-1])
            return "".join(out)
        return sql

    # Deduplicated aggregation across copilot_sessions and interview_sessions
    # Using GROUP BY session_id ensures identical sessions are never counted twice
    union_sql = f"""
    SELECT
        COUNT(*) AS total_interviews,
        COALESCE(SUM(duration), 0) AS total_duration_seconds
    FROM (
        SELECT
            session_id,
            MAX(meeting_duration_seconds) AS duration
        FROM (
            SELECT CAST(session_id AS TEXT) AS session_id, meeting_duration_seconds
            FROM copilot_sessions
            WHERE {base_where_sql}
            UNION ALL
            SELECT CAST(session_id AS TEXT) AS session_id, meeting_duration_seconds
            FROM interview_sessions
            WHERE {base_where_sql}
        ) all_conducted
        GROUP BY session_id
    ) deduped;
    """

    all_params = params + params  # once for copilot_sessions, once for interview_sessions

    try:
        rows = await conn.execute_query_dict(format_sql(union_sql), all_params)
        total_interviews = int(rows[0]["total_interviews"]) if rows else 0
        total_duration_seconds = int(rows[0]["total_duration_seconds"]) if rows else 0
    except Exception as query_err:
        logger.error(f"[Analytics] Error aggregating interview activity: {query_err}")
        # Safe fallback in case interview_sessions lacks duration columns
        fallback_sql = f"""
        SELECT
            COUNT(DISTINCT session_id) AS total_interviews,
            COALESCE(SUM(meeting_duration_seconds), 0) AS total_duration_seconds
        FROM copilot_sessions
        WHERE {base_where_sql};
        """
        try:
            rows = await conn.execute_query_dict(format_sql(fallback_sql), params)
            total_interviews = int(rows[0]["total_interviews"]) if rows else 0
            total_duration_seconds = int(rows[0]["total_duration_seconds"]) if rows else 0
        except Exception as fb_err:
            logger.error(f"[Analytics] Fallback query failed: {fb_err}")
            total_interviews = 0
            total_duration_seconds = 0

    total_duration_minutes = total_duration_seconds // 60
    formatted_duration = format_duration_hh_mm(total_duration_seconds)

    return {
        "success": True,
        "data": {
            "total_interviews": total_interviews,
            "total_duration_seconds": total_duration_seconds,
            "total_duration_minutes": total_duration_minutes,
            "formatted_duration": formatted_duration,
            "date_range": {
                "preset": applied_preset,
                "start_date": start_display,
                "end_date": end_display,
                "timezone": resolved_tz,
            },
            "user": target_user_info,
        },
    }
