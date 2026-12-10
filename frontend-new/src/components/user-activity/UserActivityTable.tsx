import React, { useState, useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { Clock, Shield, ChevronRight, Trash2, UserPlus, PhoneOff, MoreVertical } from 'lucide-react';
import { Skeleton } from '../Loader';
import { EmptyState } from '../EmptyState';
import type { UserActivityItem } from '../../api/activity';
import { isAdminRole, isSuperAdminRole, normalizeRole } from '../../utils/roles';

interface UserActivityTableProps {
  users: UserActivityItem[];
  isLoading: boolean;
  onSelectUser: (user: UserActivityItem) => void;
  sortBy?: string;
  sortOrder?: 'asc' | 'desc';
  onSortChange?: (field: string) => void;
  currentUserRole?: string;
  currentUserId?: string;
  onPromoteUser?: (user: UserActivityItem) => void;
  onDeleteUser?: (user: UserActivityItem) => void;
  onDisconnectLive?: (user: UserActivityItem) => void;
  pendingUserId?: string | null;
}

export const formatTimeAgo = (isoString: string | null): string => {
  if (!isoString) return 'Never';
  try {
    const date = new Date(isoString);
    const now = new Date();
    const diffSec = Math.floor((now.getTime() - date.getTime()) / 1000);

    if (diffSec < 0) return 'Just now';
    if (diffSec < 60) return `${diffSec} sec ago`;
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin} min ago`;
    const diffHours = Math.floor(diffMin / 60);
    if (diffHours < 24) return `${diffHours} hr${diffHours > 1 ? 's' : ''} ago`;
    const diffDays = Math.floor(diffHours / 24);
    if (diffDays === 1) return 'Yesterday';
    if (diffDays < 7) return `${diffDays} days ago`;
    return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  } catch {
    return 'Invalid date';
  }
};

export const formatAbsoluteTime = (isoString: string | null): string => {
  if (!isoString) return 'Never recorded';
  try {
    return new Date(isoString).toLocaleString();
  } catch {
    return isoString;
  }
};

export const UserActivityTable: React.FC<UserActivityTableProps> = ({
  users,
  isLoading,
  onSelectUser,
  currentUserRole,
  currentUserId,
  onPromoteUser,
  onDeleteUser,
  onDisconnectLive,
  pendingUserId,
}) => {
  const showActionsColumn = isAdminRole(currentUserRole);
  const actorIsSuperAdmin = isSuperAdminRole(currentUserRole);
  const actorIsAdmin = normalizeRole(currentUserRole) === 'ADMIN';

  const [openMenu, setOpenMenu] = useState<{
    user: UserActivityItem;
    top: number;
    left: number;
    openUpward: boolean;
  } | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!openMenu) return;

    const handleOutsideClick = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (menuRef.current && target && menuRef.current.contains(target)) {
        return;
      }
      if (target && target.closest('[data-row-action-trigger="true"]')) {
        return;
      }
      setOpenMenu(null);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpenMenu(null);
      }
    };

    const handleScrollOrResize = () => {
      setOpenMenu(null);
    };

    document.addEventListener('mousedown', handleOutsideClick);
    document.addEventListener('keydown', handleKeyDown);
    window.addEventListener('resize', handleScrollOrResize);
    window.addEventListener('scroll', handleScrollOrResize, true);

    return () => {
      document.removeEventListener('mousedown', handleOutsideClick);
      document.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('resize', handleScrollOrResize);
      window.removeEventListener('scroll', handleScrollOrResize, true);
    };
  }, [openMenu]);

  const getRowPermissions = (targetUser: UserActivityItem) => {
    const targetRole = normalizeRole(targetUser.role);
    const isSelf = Boolean(currentUserId && targetUser.user_id === currentUserId);
    const canPromote = Boolean(
      actorIsSuperAdmin && !isSelf && targetRole === 'USER' && onPromoteUser
    );
    const canDisconnect = Boolean(
      actorIsSuperAdmin && targetUser.active_live_session_id && onDisconnectLive
    );
    const canDelete = Boolean(
      !isSelf &&
      targetRole !== 'SUPERADMIN' &&
      onDeleteUser &&
      (actorIsSuperAdmin || (actorIsAdmin && targetRole === 'USER'))
    );
    return { targetRole, isSelf, canPromote, canDisconnect, canDelete };
  };

  const handleToggleMenu = (
    e: React.MouseEvent<HTMLButtonElement>,
    targetUser: UserActivityItem
  ) => {
    e.stopPropagation();
    if (openMenu?.user.user_id === targetUser.user_id) {
      setOpenMenu(null);
      return;
    }

    const rect = e.currentTarget.getBoundingClientRect();
    const menuWidth = 192;
    const estimatedHeight = 140;
    const openUpward =
      rect.bottom + estimatedHeight > window.innerHeight - 12 && rect.top > estimatedHeight;
    const top = openUpward ? rect.top - 4 : rect.bottom + 4;
    const left = Math.max(12, Math.min(rect.right - menuWidth, window.innerWidth - menuWidth - 12));

    setOpenMenu({ user: targetUser, top, left, openUpward });
  };
  if (isLoading) {
    return (
      <div className="border border-border-gray rounded-lg bg-white overflow-hidden p-4 space-y-3">
        {[1, 2, 3, 4, 5].map((i) => (
          <div key={i} className="flex items-center justify-between gap-4 py-3 border-b border-border-gray/50 last:border-none">
            <div className="flex items-center gap-3">
              <Skeleton className="h-9 w-9 rounded-full" />
              <div className="space-y-1.5">
                <Skeleton className="h-4 w-32" />
                <Skeleton className="h-3 w-48" />
              </div>
            </div>
            <Skeleton className="h-6 w-20 rounded-full" />
            <Skeleton className="h-4 w-24" />
            <Skeleton className="h-4 w-24" />
            <Skeleton className="h-6 w-16 rounded-full" />
          </div>
        ))}
      </div>
    );
  }

  if (users.length === 0) {
    return (
      <div className="border border-border-gray rounded-lg bg-white p-8">
        <EmptyState
          title="No users found"
          description="No users matched the specified activity or role criteria. Try adjusting your filters."
        />
      </div>
    );
  }

  return (
    <div className="border border-border-gray rounded-lg overflow-hidden bg-white shadow-2xs">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[760px] text-left border-collapse table-fixed">
          <thead>
            <tr className="border-b border-border-gray bg-secondary text-xs font-semibold text-primary">
              <th className={`px-3.5 py-3.5 whitespace-nowrap ${showActionsColumn ? 'w-[19%]' : 'w-[21%]'}`}>Name</th>
              <th className={`px-3.5 py-3.5 whitespace-nowrap ${showActionsColumn ? 'w-[22%]' : 'w-[25%]'}`}>Email</th>
              <th className="px-2.5 py-3.5 w-[11%] whitespace-nowrap">Role</th>
              <th className="px-2.5 py-3.5 w-[11%] whitespace-nowrap">Status</th>
              <th className="px-2.5 py-3.5 w-[11%] whitespace-nowrap">Last Login</th>
              <th className="px-2.5 py-3.5 w-[11%] whitespace-nowrap">Last Activity</th>
              <th className="px-2.5 py-3.5 w-[8%] text-right whitespace-nowrap">Sessions</th>
              {showActionsColumn && (
                <th className="px-3 py-3.5 w-[7%] text-right whitespace-nowrap">Actions</th>
              )}
            </tr>
          </thead>
        <tbody className="divide-y border-border-gray text-xs">
          {users.map((user) => {
            const initials = (user.name || user.email)
              .split(' ')
              .map((n) => n[0])
              .join('')
              .substring(0, 2)
              .toUpperCase();

            return (
              <tr
                key={user.user_id}
                onClick={() => onSelectUser(user)}
                className="hover:bg-secondary/60 transition-colors cursor-pointer group"
              >
                {/* Name */}
                <td className="px-3.5 py-3 font-medium text-primary overflow-hidden">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <div className="h-7 w-7 rounded-full bg-slate-100 border border-slate-200 text-slate-700 flex items-center justify-center text-[11px] font-bold shrink-0">
                      {initials}
                    </div>
                    <span className="truncate block font-semibold text-slate-800" title={user.name}>
                      {user.name}
                    </span>
                  </div>
                </td>

                {/* Email */}
                <td className="px-3.5 py-3 text-muted-gray overflow-hidden">
                  <span className="truncate block font-mono text-[11px]" title={user.email}>
                    {user.email}
                  </span>
                </td>

                {/* Role */}
                <td className="px-3 py-3 whitespace-nowrap overflow-hidden">
                  {normalizeRole(user.role) === 'SUPERADMIN' ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-50 text-amber-800 border border-amber-200">
                      <Shield className="h-2.5 w-2.5 shrink-0" />
                      Superadmin
                    </span>
                  ) : normalizeRole(user.role) === 'ADMIN' ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-indigo-50 text-indigo-700 border border-indigo-200">
                      <Shield className="h-2.5 w-2.5 shrink-0" />
                      Admin
                    </span>
                  ) : (
                    <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium bg-slate-100 text-slate-700 border border-slate-200">
                      User
                    </span>
                  )}
                </td>

                {/* Online Status */}
                <td className="px-3 py-3 whitespace-nowrap">
                  {user.is_online ? (
                    <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                      <span className="relative flex h-2 w-2">
                        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
                        <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500" />
                      </span>
                      Online
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-100 text-slate-500 border border-slate-200">
                      <span className="h-1.5 w-1.5 rounded-full bg-slate-400" />
                      Offline
                    </span>
                  )}
                </td>

                {/* Last Login */}
                <td
                  className="px-3 py-3 text-muted-gray whitespace-nowrap"
                  title={formatAbsoluteTime(user.last_login_at)}
                >
                  <div className="flex items-center gap-1 text-[11px]">
                    <Clock className="h-3 w-3 text-slate-400 shrink-0" />
                    <span>{formatTimeAgo(user.last_login_at)}</span>
                  </div>
                </td>

                {/* Last Activity */}
                <td
                  className="px-3 py-3 text-primary font-medium whitespace-nowrap"
                  title={formatAbsoluteTime(user.last_activity_at)}
                >
                  <span className="text-[11px]">{formatTimeAgo(user.last_activity_at)}</span>
                </td>

                {/* Active Session Count */}
                <td className="px-3 py-3 text-right whitespace-nowrap">
                  <div className="inline-flex items-center gap-1 justify-end">
                    <span
                      className={`inline-flex items-center justify-center min-w-[20px] h-5 px-1.5 rounded-full text-[11px] font-bold ${
                        user.active_session_count > 0
                          ? 'bg-purple-100 text-purple-800 border border-purple-200'
                          : 'bg-slate-100 text-slate-500'
                      }`}
                    >
                      {user.active_session_count}
                    </span>
                    <ChevronRight className="h-3.5 w-3.5 text-slate-300 group-hover:text-primary transition-colors" />
                  </div>
                </td>

                {/* Role-Based Actions */}
                {showActionsColumn && (() => {
                  const { targetRole, isSelf, canPromote, canDisconnect, canDelete } =
                    getRowPermissions(user);
                  const isRowPending = pendingUserId === user.user_id;
                  const hasActions = canPromote || canDisconnect || canDelete;
                  const isMenuOpen = openMenu?.user.user_id === user.user_id;

                  return (
                    <td
                      className="px-3 py-3 text-right whitespace-nowrap"
                      onClick={(e) => e.stopPropagation()}
                    >
                      {hasActions ? (
                        <button
                          type="button"
                          data-row-action-trigger="true"
                          disabled={isRowPending}
                          onClick={(e) => handleToggleMenu(e, user)}
                          aria-label={`Actions for ${user.name}`}
                          aria-haspopup="menu"
                          aria-expanded={isMenuOpen}
                          title={`Actions for ${user.email}`}
                          className={`inline-flex items-center justify-center h-7 w-7 rounded-md border transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary ${
                            isMenuOpen
                              ? 'bg-slate-100 border-slate-300 text-primary'
                              : 'bg-white border-transparent text-slate-500 hover:bg-slate-100 hover:text-primary hover:border-slate-200'
                          } disabled:opacity-50 disabled:cursor-not-allowed`}
                        >
                          <MoreVertical className="h-4 w-4" />
                        </button>
                      ) : (
                        <span className="text-[11px] text-slate-400 italic">
                          {isSelf ? '' : targetRole === 'SUPERADMIN' ? 'Protected' : '—'}
                        </span>
                      )}
                    </td>
                  );
                })()}
              </tr>
            );
          })}
        </tbody>
      </table>
      </div>

      {/* Portal Dropdown Menu (never clipped by table overflow containers) */}
      {openMenu &&
        (() => {
          const { canPromote, canDisconnect, canDelete } = getRowPermissions(openMenu.user);
          const isRowPending = pendingUserId === openMenu.user.user_id;
          const menuStyle: React.CSSProperties = {
            position: 'fixed',
            top: `${openMenu.top}px`,
            left: `${openMenu.left}px`,
            transform: openMenu.openUpward ? 'translateY(-100%)' : undefined,
          };

          return createPortal(
            <div
              ref={menuRef}
              role="menu"
              aria-label={`Actions for ${openMenu.user.name}`}
              style={menuStyle}
              className="z-50 w-48 rounded-lg bg-white border border-slate-200 shadow-lg py-1 text-xs"
            >
              {canPromote && (
                <button
                  type="button"
                  role="menuitem"
                  disabled={isRowPending}
                  onClick={() => {
                    const target = openMenu.user;
                    setOpenMenu(null);
                    onPromoteUser?.(target);
                  }}
                  className="w-full flex items-center gap-2.5 px-3 py-2 text-left text-slate-700 hover:bg-indigo-50 hover:text-indigo-700 transition-colors disabled:opacity-50"
                >
                  <UserPlus className="h-3.5 w-3.5 text-indigo-600 shrink-0" />
                  <span>Promote to Admin</span>
                </button>
              )}

              {canDisconnect && (
                <button
                  type="button"
                  role="menuitem"
                  disabled={isRowPending}
                  onClick={() => {
                    const target = openMenu.user;
                    setOpenMenu(null);
                    onDisconnectLive?.(target);
                  }}
                  className="w-full flex items-center gap-2.5 px-3 py-2 text-left text-amber-700 hover:bg-amber-50 transition-colors disabled:opacity-50"
                >
                  <PhoneOff className="h-3.5 w-3.5 text-amber-600 shrink-0" />
                  <span>Disconnect Live Interview</span>
                </button>
              )}

              {(canPromote || canDisconnect) && canDelete && (
                <div className="my-1 border-t border-slate-100" />
              )}

              {canDelete && (
                <button
                  type="button"
                  role="menuitem"
                  disabled={isRowPending}
                  onClick={() => {
                    const target = openMenu.user;
                    setOpenMenu(null);
                    onDeleteUser?.(target);
                  }}
                  className="w-full flex items-center gap-2.5 px-3 py-2 text-left text-rose-600 hover:bg-rose-50 transition-colors disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5 text-rose-600 shrink-0" />
                  <span>Delete Account</span>
                </button>
              )}
            </div>,
            document.body
          );
        })()}
    </div>
  );
};
