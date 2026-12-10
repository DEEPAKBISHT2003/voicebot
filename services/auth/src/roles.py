"""Centralized Role-Based Access Control (RBAC) definitions and helpers."""

from enum import Enum
from typing import Optional, Set


class UserRole(str, Enum):
    SUPERADMIN = "SUPERADMIN"
    ADMIN = "ADMIN"
    USER = "USER"


VALID_USER_ROLES: Set[str] = {r.value for r in UserRole}
ADMIN_PRIVILEGED_ROLES: Set[str] = {UserRole.SUPERADMIN.value, UserRole.ADMIN.value}


def normalize_role(role: Optional[str]) -> str:
    """Normalize a role string to uppercase without surrounding whitespace."""
    return str(role or "").strip().upper()


def is_admin_role(role: Optional[str]) -> bool:
    """Return True if the role has administrative privileges (ADMIN or SUPERADMIN)."""
    return normalize_role(role) in ADMIN_PRIVILEGED_ROLES


def is_superadmin_role(role: Optional[str]) -> bool:
    """Return True only if the role is SUPERADMIN."""
    return normalize_role(role) == UserRole.SUPERADMIN.value
