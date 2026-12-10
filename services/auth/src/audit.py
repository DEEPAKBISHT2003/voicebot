"""Centralized audit logging service for privileged administrative operations."""

from typing import Any, Dict, Optional
from loguru import logger

from services.auth.src.models.user import AdminAuditLogModel
from services.auth.src.roles import normalize_role


async def record_admin_audit_event(
    *,
    actor: Any,
    operation: str,
    target_type: str,
    target_id: str,
    outcome: str,
    target_email: Optional[str] = None,
    reason: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    using_db: Any = None,
) -> None:
    """
    Persist an immutable audit log entry for a privileged operation.
    Never raises or leaks tokens/credentials; logs failures defensively.
    """
    actor_id = getattr(actor, "id", None) if actor is not None else None
    actor_email = getattr(actor, "email", None) if actor is not None else None
    actor_role = normalize_role(getattr(actor, "role", "")) if actor is not None else "ANONYMOUS"

    try:
        kwargs: Dict[str, Any] = {
            "actor_user_id": actor_id,
            "actor_email": actor_email,
            "actor_role": actor_role or "UNKNOWN",
            "operation": operation,
            "target_type": target_type,
            "target_id": str(target_id),
            "target_email": target_email,
            "outcome": outcome,
            "reason": reason,
            "details": details,
        }
        if using_db is not None:
            await AdminAuditLogModel.create(**kwargs, using_db=using_db)
        else:
            await AdminAuditLogModel.create(**kwargs)
    except Exception as exc:
        logger.warning(
            f"[Audit] Failed to persist audit log event (op={operation}, target={target_id}, outcome={outcome}): {exc}"
        )
