from services.copilot.src.auth.session_auth import (
    AdminPermission,
    SessionPermission,
    SessionRole,
    SessionAccessResult,
    ROLE_PERMISSIONS,
    authorize_admin_action,
    authorize_session_access,
    resolve_session_record,
)
from services.copilot.src.auth.ws_tickets import (
    WebSocketTicketError,
    WebSocketTicketManager,
    ws_ticket_manager,
)

__all__ = [
    "AdminPermission",
    "SessionPermission",
    "SessionRole",
    "SessionAccessResult",
    "ROLE_PERMISSIONS",
    "authorize_admin_action",
    "authorize_session_access",
    "resolve_session_record",
    "WebSocketTicketError",
    "WebSocketTicketManager",
    "ws_ticket_manager",
]
