from typing import List, Optional
from fastapi import APIRouter, HTTPException, Depends, Request, status
from loguru import logger
from tortoise.expressions import Q

from services.auth.src.models.user import UserModel
from services.auth.src.schemas import UserResponse, UserCreateRequest, UserUpdateRequest
from services.auth.src.security import hash_password, validate_password_strength
from services.auth.src.deps import get_current_user, require_admin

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
    is_admin = (str(getattr(current_user, "role", "") or "").upper() == "ADMIN")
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

    users = await UserModel.filter(is_active=True, role__in=["USER", "ADMIN"]).order_by("name", "email")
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
      - Prevents disabling the last active ADMIN.
      - Prevents changing role of the last active ADMIN to USER.
    """
    target_user = await UserModel.get_or_none(id=user_id)
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with ID '{user_id}' not found.",
        )

    # Check if target is an active admin
    is_target_active_admin = (target_user.role == "ADMIN" and target_user.is_active is True)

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


@router.delete("/{user_id}")
async def delete_user(
    user_id: str,
    current_admin: UserModel = Depends(require_admin),
):
    """
    Admin-only: Delete a user record.
    Guards:
      - Self-delete protection: Administrator cannot delete their own account.
      - Last admin protection: Cannot delete the last administrator.
    """
    target_user = await UserModel.get_or_none(id=user_id)
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with ID '{user_id}' not found.",
        )

    # Self-delete protection
    if str(target_user.id) == str(current_admin.id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Administrators cannot delete their own account.",
        )

    # Last admin protection
    if target_user.role == "ADMIN":
        total_admin_count = await UserModel.filter(role="ADMIN").count()
        if total_admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot delete the last administrator.",
            )

    deleted_email = target_user.email
    await target_user.delete()
    logger.info(f"[Auth] Admin {current_admin.email} deleted user {deleted_email}")

    return {"message": "User deleted successfully", "id": user_id, "email": deleted_email}
