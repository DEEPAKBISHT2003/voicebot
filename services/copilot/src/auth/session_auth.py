"""
Centralized Session Authorization Service for Collaborative Interviews.

Enforces:
- ADMIN global access (auditable)
- Legacy OWNER access via session.user_id / session.organizer_email
- Explicit participant access via InterviewParticipantModel (OWNER / CO_INTERVIEWER)
- Role-based permission matrix (CO_INTERVIEWER cannot edit prompts, stop, or manage participants)
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional, Set
from fastapi import HTTPException, status
from loguru import logger

from services.auth.src.roles import UserRole, is_admin_role, is_superadmin_role, normalize_role


class SessionPermission(str, Enum):
    VIEW_INTERVIEW = "view_interview"
    VIEW_TRANSCRIPT = "view_transcript"
    VIEW_SUGGESTIONS = "view_suggestions"
    PIN_PERSONAL_QUESTIONS = "pin_personal_questions"
    EDIT_PROMPT = "edit_prompt"
    STOP_INTERVIEW = "stop_interview"
    LIFECYCLE_CONTROLS = "lifecycle_controls"
    MANAGE_PARTICIPANTS = "manage_participants"


class SessionRole(str, Enum):
    SUPERADMIN = "SUPERADMIN"
    ADMIN = "ADMIN"
    OWNER = "OWNER"
    CO_INTERVIEWER = "CO_INTERVIEWER"


class AdminPermission(str, Enum):
    USER_ACCOUNT_DELETE = "USER_ACCOUNT_DELETE"
    ADMIN_ACCOUNT_DELETE = "ADMIN_ACCOUNT_DELETE"
    USER_ROLE_PROMOTE = "USER_ROLE_PROMOTE"
    LIVE_INTERVIEW_ADMIN_DISCONNECT = "LIVE_INTERVIEW_ADMIN_DISCONNECT"


ALL_PERMISSIONS: Set[SessionPermission] = set(SessionPermission)

CO_INTERVIEWER_PERMISSIONS: Set[SessionPermission] = {
    SessionPermission.VIEW_INTERVIEW,
    SessionPermission.VIEW_TRANSCRIPT,
    SessionPermission.VIEW_SUGGESTIONS,
    SessionPermission.PIN_PERSONAL_QUESTIONS,
}

# Observing ADMINs retain global read/join/pin access without lifecycle or mutation controls.
ADMIN_OBSERVER_PERMISSIONS: Set[SessionPermission] = set(CO_INTERVIEWER_PERMISSIONS)

ROLE_PERMISSIONS: Dict[str, Set[SessionPermission]] = {
    SessionRole.SUPERADMIN.value: ADMIN_OBSERVER_PERMISSIONS,
    SessionRole.ADMIN.value: ADMIN_OBSERVER_PERMISSIONS,
    SessionRole.OWNER.value: ALL_PERMISSIONS,
    SessionRole.CO_INTERVIEWER.value: CO_INTERVIEWER_PERMISSIONS,
}


@dataclass
class SessionAccessResult:
    session_id: str
    session: Dict[str, Any]
    effective_role: str
    is_legacy_owner: bool = False
    is_admin: bool = False
    participant: Any = None


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _normalize_session_dict(session_id: str, raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        res = dict(raw)
        res.setdefault("session_id", str(session_id))
        return res
    return {
        "session_id": str(_extract_attr(raw, "session_id", session_id)),
        "user_id": str(_extract_attr(raw, "user_id")) if _extract_attr(raw, "user_id") else None,
        "organizer_email": _extract_attr(raw, "organizer_email"),
        "interviewer": _extract_attr(raw, "interviewer"),
        "candidate_name": _extract_attr(raw, "candidate_name"),
    }


async def resolve_session_record(
    session_id: str,
    active_sessions: Optional[Dict[str, Any]] = None,
    repo: Any = None,
    fallback_repo: Any = None,
) -> Optional[Dict[str, Any]]:
    """Resolve a session dictionary from active memory, repositories, or ORM models."""
    if active_sessions and session_id in active_sessions:
        return _normalize_session_dict(session_id, active_sessions[session_id])

    for r in (repo, fallback_repo):
        if r is not None and hasattr(r, "load_session"):
            try:
                loaded = await r.load_session(session_id)
                if loaded:
                    return _normalize_session_dict(session_id, loaded)
            except FileNotFoundError:
                pass
            except Exception as e:
                logger.debug(f"[SessionAuth] Repo load notice for {session_id}: {e}")

    try:
        from services.copilot.src.models.copilot import CopilotSessionModel
        cs = await CopilotSessionModel.get_or_none(session_id=session_id)
        if cs:
            return _normalize_session_dict(session_id, cs)
    except Exception:
        pass

    try:
        from services.interview.src.models.interview import InterviewSessionModel
        iv = await InterviewSessionModel.get_or_none(session_id=session_id)
        if iv:
            return _normalize_session_dict(session_id, iv)
    except Exception:
        pass

    return None


def _is_legacy_owner(user: Any, session_dict: Dict[str, Any]) -> bool:
    user_id_str = str(getattr(user, "id", "") or "").strip()
    user_email = str(getattr(user, "email", "") or "").strip().lower()

    owner_id = str(session_dict.get("user_id") or "").strip()
    owner_email = str(session_dict.get("organizer_email") or session_dict.get("organizer") or "").strip().lower()

    if owner_id and user_id_str and owner_id == user_id_str:
        return True
    if owner_email and user_email and owner_email == user_email:
        return True
    return False


async def _find_active_participant(session_id: str, user_id: Any) -> Any:
    if not user_id:
        return None
    try:
        from services.copilot.src.models.copilot import InterviewParticipantModel
        participant = await InterviewParticipantModel.get_or_none(
            session_id=str(session_id),
            user_id=str(user_id),
            status="ACTIVE",
        )
        if participant and getattr(participant, "revoked_at", None) is None:
            return participant
    except Exception as e:
        logger.debug(f"[SessionAuth] Participant lookup notice for session={session_id}: {e}")
    return None


async def authorize_session_access(
    user: Any,
    session: Any,
    required_permission: SessionPermission,
    session_id: Optional[str] = None,
) -> SessionAccessResult:
    """
    Centralized session authorization check.

    Args:
        user: Authenticated UserModel (or user-like object with id, email, role, is_active).
        session: Session dict or ORM model. Raises 404 if None.
        required_permission: SessionPermission required for the operation.
        session_id: Optional explicit session_id override.
    """
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found.",
        )

    sid = str(session_id or _extract_attr(session, "session_id", ""))
    session_dict = _normalize_session_dict(sid, session)
    user_role = normalize_role(getattr(user, "role", ""))
    user_id = getattr(user, "id", None)
    is_global_admin = is_admin_role(user_role)

    # 1. Legacy ownership compatibility (session.user_id / session.organizer_email)
    # Checked before global ADMIN fallback so an ADMIN who owns an interview retains OWNER privileges.
    if _is_legacy_owner(user, session_dict):
        effective_role = SessionRole.OWNER.value
        if required_permission not in ROLE_PERMISSIONS[effective_role]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{required_permission.value}' denied.",
            )
        return SessionAccessResult(
            session_id=sid,
            session=session_dict,
            effective_role=effective_role,
            is_legacy_owner=True,
            is_admin=is_global_admin,
        )

    # 2. Explicit participant membership lookup (takes precedence over global ADMIN observer fallback)
    participant = await _find_active_participant(sid, user_id)
    if participant is not None:
        p_role = str(getattr(participant, "role", "") or "").strip().upper()
        allowed = ROLE_PERMISSIONS.get(p_role)
        if allowed is None:
            logger.warning(f"[SessionAuth] Invalid participant role '{p_role}' for user={user_id}, session={sid}")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to access this session.",
            )
        if required_permission not in allowed:
            logger.info(
                f"[Audit][SessionAuth] Permission denied: user_id={user_id}, session_id={sid}, "
                f"role={p_role}, required={required_permission.value}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{required_permission.value}' is not allowed for role '{p_role}'.",
            )
        return SessionAccessResult(
            session_id=sid,
            session=session_dict,
            effective_role=p_role,
            is_admin=is_global_admin,
            participant=participant,
        )

    # 3. Global ADMIN observer access (auditable, read/join/pin only; no lifecycle/prompt/participant mutation)
    if is_global_admin:
        if required_permission not in ADMIN_OBSERVER_PERMISSIONS:
            logger.info(
                f"[Audit][SessionAuth] ADMIN observer permission denied: "
                f"user_id={user_id}, session_id={sid}, required={required_permission.value}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{required_permission.value}' is restricted to the interview owner.",
            )
        logger.info(
            f"[Audit][SessionAuth] ADMIN global access granted: "
            f"user_id={user_id}, session_id={sid}, permission={required_permission.value}"
        )
        return SessionAccessResult(
            session_id=sid,
            session=session_dict,
            effective_role=SessionRole.ADMIN.value,
            is_admin=True,
        )

    # 4. Deny unrelated or revoked users
    logger.info(
        f"[Audit][SessionAuth] Access denied: user_id={user_id}, session_id={sid}, "
        f"required={required_permission.value}"
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to access this session.",
    )


def authorize_admin_action(
    actor: Any,
    permission: AdminPermission,
    target_user: Any = None,
) -> None:
    """
    Centralized RBAC authorization for privileged administrative operations:
      - USER_ACCOUNT_DELETE: SUPERADMIN or ADMIN (target must be USER; self-delete forbidden)
      - ADMIN_ACCOUNT_DELETE: SUPERADMIN only (target must be ADMIN; self-delete forbidden)
      - USER_ROLE_PROMOTE: SUPERADMIN only (target must be USER; self-promote forbidden)
      - LIVE_INTERVIEW_ADMIN_DISCONNECT: SUPERADMIN only

    SUPERADMIN accounts can never be deleted, even by another SUPERADMIN.
    """
    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    actor_role = normalize_role(getattr(actor, "role", ""))
    actor_id = str(getattr(actor, "id", "") or "").strip()

    if permission in (AdminPermission.USER_ACCOUNT_DELETE, AdminPermission.ADMIN_ACCOUNT_DELETE):
        if not is_admin_role(actor_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrative privileges required to delete accounts.",
            )

        if target_user is not None:
            target_id = str(getattr(target_user, "id", "") or "").strip()
            target_role = normalize_role(getattr(target_user, "role", ""))

            if actor_id and target_id and actor_id == target_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Users cannot delete their own account.",
                )

            if target_role == UserRole.SUPERADMIN.value:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="SUPERADMIN accounts are protected and cannot be deleted.",
                )

            if target_role == UserRole.ADMIN.value and not is_superadmin_role(actor_role):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only SUPERADMIN can delete ADMIN accounts.",
                )

            if permission == AdminPermission.ADMIN_ACCOUNT_DELETE and not is_superadmin_role(actor_role):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only SUPERADMIN can delete ADMIN accounts.",
                )
        return

    if permission == AdminPermission.USER_ROLE_PROMOTE:
        if not is_superadmin_role(actor_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only SUPERADMIN can promote users to ADMIN.",
            )

        if target_user is not None:
            target_id = str(getattr(target_user, "id", "") or "").strip()
            target_role = normalize_role(getattr(target_user, "role", ""))

            if actor_id and target_id and actor_id == target_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Users cannot modify their own role.",
                )

            if target_role == UserRole.ADMIN.value:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Target user already has the ADMIN role.",
                )

            if target_role == UserRole.SUPERADMIN.value:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Cannot modify the role of a SUPERADMIN account.",
                )

            if target_role != UserRole.USER.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Only USER accounts can be promoted to ADMIN.",
                )
        return

    if permission == AdminPermission.LIVE_INTERVIEW_ADMIN_DISCONNECT:
        if not is_superadmin_role(actor_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only SUPERADMIN can perform administrative live interview disconnection.",
            )
        return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Insufficient permissions.",
    )
