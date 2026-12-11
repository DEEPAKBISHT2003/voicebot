import datetime
from typing import List, Optional
from fastapi import APIRouter, HTTPException, Depends, Request, status
from loguru import logger
from tortoise.expressions import Q
from tortoise.transactions import in_transaction

from services.auth.src.audit import record_admin_audit_event
from services.auth.src.models.user import UserModel, UserSessionModel, UserExternalIdentityModel
from services.auth.src.roles import UserRole, is_admin_role, is_superadmin_role, normalize_role
from services.auth.src.schemas import UserResponse, UserCreateRequest, UserUpdateRequest, UserPromoteResponse
from services.auth.src.security import hash_password, validate_password_strength
from services.auth.src.deps import get_current_user, require_admin, require_superadmin
from services.copilot.src.auth.session_auth import AdminPermission, authorize_admin_action

router = APIRouter(prefix="/api/users", tags=["User Management"])


@router.get("/directory")
async def list_user_directory(
    request: Request,
    session_id: Optional[str] = None,
    current_user: UserModel = Depends(get_current_user),
):
    """
    Authenticated user directory for co-interviewer selection.
    Restricted to ADMIN or interview OWNERs (checked against session_id when provided,
    or verified ownership of at least one session otherwise).
    Returns only active USER accounts with minimal safe fields (id, email, name).
    """
    is_admin = is_admin_role(getattr(current_user, "role", ""))
    if not is_admin:
        if session_id:
            from services.copilot.src.auth import (
                SessionPermission,
                authorize_session_access,
                resolve_session_record,
            )
            app_state = getattr(request.app, "state", None)
            sess_rec = await resolve_session_record(
                session_id,
                active_sessions=getattr(app_state, "copilot_sessions", None) if app_state else None,
                repo=getattr(app_state, "copilot_repo", None) if app_state else None,
            )
            await authorize_session_access(
                current_user,
                sess_rec,
                SessionPermission.MANAGE_PARTICIPANTS,
                session_id=session_id,
            )
        else:
            from services.copilot.src.models.copilot import CopilotSessionModel, InterviewParticipantModel
            from services.interview.src.models.interview import InterviewSessionModel

            uid = current_user.id
            email = (current_user.email or "").strip()
            owner_filter = Q(user_id=uid) | (Q(organizer_email__iexact=email) if email else Q(user_id=uid))
            owns_copilot = await CopilotSessionModel.filter(owner_filter).exists()
            owns_interview = owns_copilot or await InterviewSessionModel.filter(owner_filter).exists()
            explicit_owner = owns_interview or await InterviewParticipantModel.filter(
                user_id=uid, role="OWNER", status="ACTIVE", revoked_at__isnull=True
            ).exists()
            if not explicit_owner:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only interview owners or administrators can access the user directory.",
                )

    users = await UserModel.filter(is_active=True, role__in=["USER", "ADMIN", "SUPERADMIN"]).order_by("name", "email")
    return [
        {
            "id": str(u.id),
            "email": u.email,
            "name": u.name,
            "role": u.role,
        }
        for u in users
        if str(u.id) != str(current_user.id)
    ]


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    req: UserCreateRequest,
    current_admin: UserModel = Depends(require_admin),
):
    """
    Admin-only: Create a new user.
    - Normalizes email to lowercase.
    - Validates password strength policy.
    - Enforces unique email.
    """
    normalized_email = req.email.strip().lower()

    # Check for existing user with normalized email
    existing_user = await UserModel.get_or_none(email=normalized_email)
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"User with email '{normalized_email}' already exists.",
        )

    # Validate password against security policy
    validate_password_strength(req.password)

    password_hash = hash_password(req.password)
    new_user = await UserModel.create(
        email=normalized_email,
        name=req.name,
        password_hash=password_hash,
        role=req.role,
        is_active=True,
    )

    logger.info(f"[Auth] Admin {current_admin.email} created user: {new_user.email} (Role: {new_user.role})")
    return {
        "id": str(new_user.id),
        "email": new_user.email,
        "name": new_user.name,
        "role": new_user.role,
        "is_active": new_user.is_active,
        "last_login_at": new_user.last_login_at.isoformat() if new_user.last_login_at else None,
        "last_activity_at": new_user.last_activity_at.isoformat() if new_user.last_activity_at else None,
        "created_at": new_user.created_at.isoformat() if new_user.created_at else None,
        "updated_at": new_user.updated_at.isoformat() if new_user.updated_at else None,
    }


@router.get("", response_model=List[UserResponse])
async def list_users(
    current_admin: UserModel = Depends(require_admin),
):
    """
    Admin-only: List all users in the system.
    Never exposes password hashes.
    """
    users = await UserModel.all().order_by("-created_at")
    return [
        {
            "id": str(u.id),
            "email": u.email,
            "name": u.name,
            "role": u.role,
            "is_active": u.is_active,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "last_activity_at": u.last_activity_at.isoformat() if u.last_activity_at else None,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "updated_at": u.updated_at.isoformat() if u.updated_at else None,
        }
        for u in users
    ]


@router.patch("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: str,
    req: UserUpdateRequest,
    current_admin: UserModel = Depends(require_admin),
):
    """
    Admin-only: Update user role, active status, or name.
    Guards:
      - SUPERADMIN accounts cannot be modified or disabled by non-SUPERADMINs or demoted.
      - Only SUPERADMIN can change roles (e.g. promote USER to ADMIN).
      - Prevents disabling the last active ADMIN.
      - Prevents changing role of the last active ADMIN to USER.
    """
    target_user = await UserModel.get_or_none(id=user_id)
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with ID '{user_id}' not found.",
        )

    target_role = normalize_role(target_user.role)
    if target_role == UserRole.SUPERADMIN.value and not is_superadmin_role(current_admin.role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only SUPERADMIN can modify a SUPERADMIN profile.",
        )

    if req.role is not None and normalize_role(req.role) != target_role:
        if not is_superadmin_role(current_admin.role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only SUPERADMIN can modify user roles.",
            )
        if target_role == UserRole.SUPERADMIN.value:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="SUPERADMIN role cannot be changed.",
            )

    if target_role == UserRole.SUPERADMIN.value and req.is_active is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="SUPERADMIN accounts cannot be disabled.",
        )

    # Check if target is an active admin
    is_target_active_admin = (target_role == UserRole.ADMIN.value and target_user.is_active is True)

    if is_target_active_admin:
        active_admin_count = await UserModel.filter(role="ADMIN", is_active=True).count()

        # Prevent disabling the last active admin
        if req.is_active is False and active_admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot disable the last active administrator.",
            )

        # Prevent demoting the last active admin
        if req.role == "USER" and active_admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot change role of the last active administrator.",
            )

    if req.name is not None:
        target_user.name = req.name

    if req.role is not None:
        target_user.role = req.role

    if req.is_active is not None:
        target_user.is_active = req.is_active

    await target_user.save()
    logger.info(f"[Auth] Admin {current_admin.email} updated user {target_user.email} (Role: {target_user.role}, Active: {target_user.is_active})")

    return {
        "id": str(target_user.id),
        "email": target_user.email,
        "name": target_user.name,
        "role": target_user.role,
        "is_active": target_user.is_active,
        "last_login_at": target_user.last_login_at.isoformat() if target_user.last_login_at else None,
        "last_activity_at": target_user.last_activity_at.isoformat() if target_user.last_activity_at else None,
        "created_at": target_user.created_at.isoformat() if target_user.created_at else None,
        "updated_at": target_user.updated_at.isoformat() if target_user.updated_at else None,
    }


@router.post("/{user_id}/promote", response_model=UserPromoteResponse)
async def promote_user_to_admin(
    user_id: str,
    current_superadmin: UserModel = Depends(require_superadmin),
):
    """
    SUPERADMIN-only: Promote a USER account to ADMIN.
    - Validates target existence and current role (must be USER).
    - Revokes active UserSessions for the target user so stale JWT role claims cannot persist.
    - Persists role change and audit log transactionally.
    """
    target_user = await UserModel.get_or_none(id=user_id)
    if not target_user:
        await record_admin_audit_event(
            actor=current_superadmin,
            operation=AdminPermission.USER_ROLE_PROMOTE.value,
            target_type="USER",
            target_id=user_id,
            outcome="FAILURE",
            reason="Target user not found",
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with ID '{user_id}' not found.",
        )

    try:
        authorize_admin_action(
            current_superadmin,
            AdminPermission.USER_ROLE_PROMOTE,
            target_user=target_user,
        )
    except HTTPException as exc:
        await record_admin_audit_event(
            actor=current_superadmin,
            operation=AdminPermission.USER_ROLE_PROMOTE.value,
            target_type="USER",
            target_id=str(target_user.id),
            target_email=target_user.email,
            outcome="FAILURE",
            reason=str(exc.detail),
        )
        raise

    now = datetime.datetime.now(datetime.timezone.utc)
    previous_role = target_user.role

    async with in_transaction() as conn:
        target_user.role = UserRole.ADMIN.value
        await target_user.save(using_db=conn, update_fields=["role", "updated_at"])

        revoked_count = await UserSessionModel.filter(
            user_id=target_user.id,
            is_active=True,
        ).using_db(conn).update(is_active=False, logout_at=now)

        await record_admin_audit_event(
            actor=current_superadmin,
            operation=AdminPermission.USER_ROLE_PROMOTE.value,
            target_type="USER",
            target_id=str(target_user.id),
            target_email=target_user.email,
            outcome="SUCCESS",
            details={
                "previous_role": previous_role,
                "new_role": UserRole.ADMIN.value,
                "revoked_sessions_count": revoked_count,
            },
            using_db=conn,
        )

    logger.info(
        f"[Auth] SUPERADMIN {current_superadmin.email} promoted user {target_user.email} "
        f"from {previous_role} to ADMIN (revoked {revoked_count} active sessions)"
    )

    return {
        "message": f"User '{target_user.email}' promoted to ADMIN.",
        "revoked_sessions_count": revoked_count,
        "user": {
            "id": str(target_user.id),
            "email": target_user.email,
            "name": target_user.name,
            "role": target_user.role,
            "is_active": target_user.is_active,
            "last_login_at": target_user.last_login_at.isoformat() if target_user.last_login_at else None,
            "last_activity_at": target_user.last_activity_at.isoformat() if target_user.last_activity_at else None,
            "created_at": target_user.created_at.isoformat() if target_user.created_at else None,
            "updated_at": target_user.updated_at.isoformat() if target_user.updated_at else None,
        },
    }


@router.delete("/{user_id}")
async def delete_user(
    user_id: str,
    request: Request,
    current_admin: UserModel = Depends(require_admin),
):
    """
    Role-guarded account deletion:
      - SUPERADMIN can delete USER and ADMIN accounts.
      - ADMIN can delete USER accounts only.
      - SUPERADMIN accounts can never be deleted.
      - Users cannot delete their own account.
      - Preserves historical interview sessions/reports; safely cleans up user sessions,
        external identities, and participant memberships in a transaction.
    """
    target_user = await UserModel.get_or_none(id=user_id)
    if not target_user:
        await record_admin_audit_event(
            actor=current_admin,
            operation=AdminPermission.USER_ACCOUNT_DELETE.value,
            target_type="USER",
            target_id=user_id,
            outcome="FAILURE",
            reason="Target user not found",
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with ID '{user_id}' not found.",
        )

    target_role = normalize_role(target_user.role)
    audit_op = (
        AdminPermission.ADMIN_ACCOUNT_DELETE.value
        if target_role == UserRole.ADMIN.value
        else AdminPermission.USER_ACCOUNT_DELETE.value
    )
    required_perm = (
        AdminPermission.ADMIN_ACCOUNT_DELETE
        if target_role == UserRole.ADMIN.value
        else AdminPermission.USER_ACCOUNT_DELETE
    )

    try:
        authorize_admin_action(current_admin, required_perm, target_user=target_user)
    except HTTPException as exc:
        await record_admin_audit_event(
            actor=current_admin,
            operation=audit_op,
            target_type="USER",
            target_id=str(target_user.id),
            target_email=target_user.email,
            outcome="FAILURE",
            reason=str(exc.detail),
            details={"target_role": target_role},
        )
        raise

    # Prevent deleting a user who currently has an active live interview
    app_state = getattr(request.app, "state", None)
    active_copilot_sessions = getattr(app_state, "copilot_sessions", {}) if app_state else {}
    for sid, sess in (active_copilot_sessions or {}).items():
        if not isinstance(sess, dict):
            continue
        is_live = not sess.get("service_off", False) and sess.get("session_state") not in (
            "DISCONNECT_REQUESTED",
            "FINALIZING",
            "GENERATING_REPORT",
            "REPORT_READY",
            "SERVICE_DISCONNECTED",
        )
        if not is_live:
            continue
        sess_uid = str(sess.get("user_id") or "")
        sess_org = str(sess.get("organizer_email") or "").strip().lower()
        if sess_uid == str(target_user.id) or (target_user.email and sess_org == target_user.email.strip().lower()):
            await record_admin_audit_event(
                actor=current_admin,
                operation=audit_op,
                target_type="USER",
                target_id=str(target_user.id),
                target_email=target_user.email,
                outcome="FAILURE",
                reason="User has an active live interview",
                details={"active_session_id": str(sid), "target_role": target_role},
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot delete user while they have an active live interview. Disconnect the live interview first.",
            )

    deleted_email = target_user.email
    deleted_id = str(target_user.id)

    async with in_transaction() as conn:
        await UserSessionModel.filter(user_id=target_user.id).using_db(conn).delete()
        await UserExternalIdentityModel.filter(user_id=target_user.id).using_db(conn).delete()

        try:
            from services.copilot.src.models.copilot import InterviewParticipantModel
            await InterviewParticipantModel.filter(user_id=target_user.id).using_db(conn).delete()
            await InterviewParticipantModel.filter(invited_by=target_user.id).using_db(conn).update(invited_by=None)
        except Exception as part_err:
            logger.debug(f"[Auth] Participant cleanup notice during user deletion ({deleted_id}): {part_err}")

        await target_user.delete(using_db=conn)

        await record_admin_audit_event(
            actor=current_admin,
            operation=audit_op,
            target_type="USER",
            target_id=deleted_id,
            target_email=deleted_email,
            outcome="SUCCESS",
            details={"deleted_role": target_role},
            using_db=conn,
        )

    logger.info(f"[Auth] {current_admin.role} {current_admin.email} deleted {target_role} user {deleted_email}")

    return {"message": "User deleted successfully", "id": user_id, "email": deleted_email}
