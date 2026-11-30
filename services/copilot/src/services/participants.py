"""
Participant Management Service for Collaborative Interviews (Phase 2A).

Provides transaction-safe:
- Invitation of registered USERs as CO_INTERVIEWER
- Re-invitation (in-place reactivation) of previously REVOKED participants
- Participant listing with effective legacy OWNER resolution (no duplicates, no sensitive fields)
- Idempotent revocation preserving audit history and preventing cross-session/OWNER revocation
"""

import datetime
import uuid
from typing import Any, Dict, List, Optional
from fastapi import HTTPException, status
from loguru import logger
from tortoise.exceptions import IntegrityError
from tortoise.transactions import in_transaction

from services.auth.src.models.user import UserModel
from services.copilot.src.models.copilot import InterviewParticipantModel


def _parse_uuid(value: str, field_name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid UUID format for {field_name}.",
        )


def _is_effective_owner_user(user: UserModel, session_dict: Dict[str, Any]) -> bool:
    owner_id = str(session_dict.get("user_id") or "").strip()
    owner_email = str(session_dict.get("organizer_email") or session_dict.get("organizer") or "").strip().lower()
    if owner_id and str(user.id) == owner_id:
        return True
    if owner_email and user.email and user.email.strip().lower() == owner_email:
        return True
    return False


def _serialize_participant(
    participant: InterviewParticipantModel,
    user: Optional[UserModel] = None,
) -> Dict[str, Any]:
    u = user or getattr(participant, "user", None)
    return {
        "id": str(participant.id),
        "session_id": str(participant.session_id),
        "user_id": str(participant.user_id),
        "email": getattr(u, "email", None) if u else None,
        "name": getattr(u, "name", None) if u else None,
        "role": participant.role,
        "status": participant.status,
        "invited_by": str(participant.invited_by) if participant.invited_by else None,
        "created_at": participant.created_at.isoformat() if participant.created_at else None,
        "updated_at": participant.updated_at.isoformat() if participant.updated_at else None,
        "revoked_at": participant.revoked_at.isoformat() if participant.revoked_at else None,
        "is_legacy_owner": False,
    }


async def invite_co_interviewer(
    session_id: str,
    session_dict: Dict[str, Any],
    target_user_id: str,
    actor_user: UserModel,
) -> Dict[str, Any]:
    """
    Invite an existing registered USER as CO_INTERVIEWER, or reactivate a REVOKED record.
    Never allows assigning OWNER or ADMIN, and never creates duplicate (session_id, user_id) rows.
    """
    sid_uuid = _parse_uuid(session_id, "session_id")
    target_uuid = _parse_uuid(target_user_id, "user_id")

    target_user = await UserModel.get_or_none(id=target_uuid)
    if not target_user or not target_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Target user not found or inactive.",
        )

    if str(target_user.role or "").strip().upper() == "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Administrator accounts already have global access and cannot be invited as co-interviewers.",
        )

    if _is_effective_owner_user(target_user, session_dict):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Session owner cannot be invited as a co-interviewer.",
        )

    actor_id = getattr(actor_user, "id", None)
    action_taken = "INVITED"

    async with in_transaction():
        existing = await InterviewParticipantModel.get_or_none(
            session_id=sid_uuid,
            user_id=target_uuid,
        )
        if existing is not None:
            if existing.status == "ACTIVE" and existing.revoked_at is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="User is already an active participant in this session.",
                )
            # Re-invitation policy: reactivate existing revoked row preserving id & created_at
            existing.status = "ACTIVE"
            existing.role = "CO_INTERVIEWER"
            existing.invited_by = actor_id
            existing.revoked_at = None
            await existing.save()
            participant = existing
            action_taken = "REACTIVATED"
        else:
            try:
                participant = await InterviewParticipantModel.create(
                    session_id=sid_uuid,
                    user_id=target_uuid,
                    role="CO_INTERVIEWER",
                    status="ACTIVE",
                    invited_by=actor_id,
                    revoked_at=None,
                )
            except IntegrityError:
                # Concurrent invitation race: re-fetch authoritative row
                raced = await InterviewParticipantModel.get_or_none(
                    session_id=sid_uuid,
                    user_id=target_uuid,
                )
                if raced and raced.status == "ACTIVE" and raced.revoked_at is None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="User is already an active participant in this session.",
                    )
                if raced:
                    raced.status = "ACTIVE"
                    raced.role = "CO_INTERVIEWER"
                    raced.invited_by = actor_id
                    raced.revoked_at = None
                    await raced.save()
                    participant = raced
                    action_taken = "REACTIVATED"
                else:
                    raise

    logger.info(
        f"[Audit][Participant] {action_taken}: session_id={sid_uuid}, "
        f"participant_id={participant.id}, target_user_id={target_uuid}, "
        f"role=CO_INTERVIEWER, actor_user_id={actor_id}"
    )
    return _serialize_participant(participant, user=target_user)


async def list_session_participants(
    session_id: str,
    session_dict: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Return all participants for a session, including the effective OWNER
    (derived from legacy session fields if no explicit OWNER participant row exists),
    without duplicate OWNER entries or sensitive user fields.
    """
    sid_uuid = _parse_uuid(session_id, "session_id")
    rows = await InterviewParticipantModel.filter(session_id=sid_uuid).order_by("created_at")

    user_ids = {r.user_id for r in rows if r.user_id}
    owner_uid_str = str(session_dict.get("user_id") or "").strip()
    owner_email = str(session_dict.get("organizer_email") or session_dict.get("organizer") or "").strip().lower()

    owner_uuid: Optional[uuid.UUID] = None
    if owner_uid_str:
        try:
            owner_uuid = uuid.UUID(owner_uid_str)
            user_ids.add(owner_uuid)
        except ValueError:
            owner_uuid = None

    users_by_id: Dict[str, UserModel] = {}
    if user_ids:
        fetched = await UserModel.filter(id__in=list(user_ids))
        users_by_id = {str(u.id): u for u in fetched}

    owner_user: Optional[UserModel] = users_by_id.get(str(owner_uuid)) if owner_uuid else None
    if owner_user is None and owner_email:
        owner_user = await UserModel.get_or_none(email=owner_email)

    serialized: List[Dict[str, Any]] = []
    has_explicit_owner = False

    for row in rows:
        u = users_by_id.get(str(row.user_id))
        if row.role == "OWNER" and row.status == "ACTIVE":
            has_explicit_owner = True
        serialized.append(_serialize_participant(row, user=u))

    if not has_explicit_owner and (owner_uuid or owner_email):
        legacy_owner_entry = {
            "id": None,
            "session_id": str(sid_uuid),
            "user_id": str(owner_user.id) if owner_user else (str(owner_uuid) if owner_uuid else None),
            "email": owner_user.email if owner_user else (owner_email or None),
            "name": owner_user.name if owner_user else None,
            "role": "OWNER",
            "status": "ACTIVE",
            "invited_by": None,
            "created_at": session_dict.get("timestamp"),
            "updated_at": None,
            "revoked_at": None,
            "is_legacy_owner": True,
        }
        serialized.insert(0, legacy_owner_entry)

    return {
        "session_id": str(sid_uuid),
        "participants": serialized,
    }


async def _close_revoked_user_sockets(
    session_id: str,
    target_user_id: Any,
    active_sessions: Optional[Dict[str, Any]],
) -> int:
    """Close only the revoked user's dashboard WebSockets for this session (code 1008)."""
    if not active_sessions or str(session_id) not in active_sessions:
        return 0
    sess = active_sessions[str(session_id)]
    principals = sess.get("dashboard_principals") or {}
    dash_sockets = sess.get("dashboard_websockets")
    closed_count = 0

    for ws, info in list(principals.items()):
        if str(info.get("user_id") or "") == str(target_user_id):
            try:
                await ws.close(code=1008, reason="Access revoked")
            except Exception:
                pass
            if isinstance(dash_sockets, set):
                dash_sockets.discard(ws)
            principals.pop(ws, None)
            closed_count += 1
    return closed_count


async def revoke_participant(
    session_id: str,
    session_dict: Dict[str, Any],
    participant_id: str,
    actor_user: UserModel,
    active_sessions: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Idempotently revoke a participant's access, preserving the DB row and setting revoked_at.
    Rejects cross-session participant IDs (404) and attempts to revoke the effective OWNER (409).
    """
    sid_uuid = _parse_uuid(session_id, "session_id")
    pid_uuid = _parse_uuid(participant_id, "participant_id")

    participant = await InterviewParticipantModel.get_or_none(id=pid_uuid)
    if participant is None or str(participant.session_id) != str(sid_uuid):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Participant not found in this session.",
        )

    target_user = await UserModel.get_or_none(id=participant.user_id)
    if participant.role == "OWNER" or (target_user and _is_effective_owner_user(target_user, session_dict)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot revoke access for the effective session owner.",
        )

    actor_id = getattr(actor_user, "id", None)
    if participant.status == "REVOKED" and participant.revoked_at is not None:
        closed = await _close_revoked_user_sockets(str(sid_uuid), participant.user_id, active_sessions)
        return {
            **_serialize_participant(participant, user=target_user),
            "already_revoked": True,
            "closed_sockets": closed,
        }

    participant.status = "REVOKED"
    participant.revoked_at = datetime.datetime.now(datetime.timezone.utc)
    await participant.save()

    closed = await _close_revoked_user_sockets(str(sid_uuid), participant.user_id, active_sessions)

    logger.info(
        f"[Audit][Participant] REVOKED: session_id={sid_uuid}, "
        f"participant_id={participant.id}, target_user_id={participant.user_id}, "
        f"actor_user_id={actor_id}, closed_sockets={closed}"
    )
    return {
        **_serialize_participant(participant, user=target_user),
        "already_revoked": False,
        "closed_sockets": closed,
    }
