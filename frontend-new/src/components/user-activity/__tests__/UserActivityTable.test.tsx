import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { UserActivityTable } from '../UserActivityTable';
import type { UserActivityItem } from '../../../api/activity';

const mockUsers: UserActivityItem[] = [
  {
    user_id: 'sa-1',
    name: 'Root Superadmin',
    email: 'superadmin@voicebot.com',
    role: 'SUPERADMIN',
    is_online: true,
    last_login_at: null,
    last_activity_at: null,
    active_session_count: 1,
    created_at: null,
    active_live_session_id: null,
  },
  {
    user_id: 'adm-1',
    name: 'Alice Admin',
    email: 'alice@voicebot.com',
    role: 'ADMIN',
    is_online: true,
    last_login_at: null,
    last_activity_at: null,
    active_session_count: 1,
    created_at: null,
    active_live_session_id: null,
  },
  {
    user_id: 'usr-1',
    name: 'Bob User',
    email: 'bob@voicebot.com',
    role: 'USER',
    is_online: true,
    last_login_at: null,
    last_activity_at: null,
    active_session_count: 1,
    created_at: null,
    active_live_session_id: 'live-sess-1',
    active_live_session_candidate: 'Candidate X',
  },
];

describe('UserActivityTable Role-Based Actions Dropdown Menu', () => {
  it('renders three-dot trigger for eligible rows and shows Promote, Disconnect, and Delete for SUPERADMIN', () => {
    const onSelectUser = vi.fn();
    const onPromoteUser = vi.fn();
    const onDeleteUser = vi.fn();
    const onDisconnectLive = vi.fn();

    render(
      <UserActivityTable
        users={mockUsers}
        isLoading={false}
        onSelectUser={onSelectUser}
        currentUserRole="SUPERADMIN"
        currentUserId="sa-1"
        onPromoteUser={onPromoteUser}
        onDeleteUser={onDeleteUser}
        onDisconnectLive={onDisconnectLive}
      />
    );

    expect(screen.getByText('Actions')).toBeInTheDocument();

    // Self SUPERADMIN row shows "You" instead of trigger
    expect(screen.getByText('You')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Actions for Root Superadmin' })).toBeNull();

    // Open dropdown for Bob User (USER with active live interview)
    const bobTrigger = screen.getByRole('button', { name: 'Actions for Bob User' });
    fireEvent.click(bobTrigger);
    expect(onSelectUser).not.toHaveBeenCalled();

    const menu = screen.getByRole('menu', { name: 'Actions for Bob User' });
    expect(menu).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /Promote to Admin/i })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /Disconnect Live Interview/i })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /Delete Account/i })).toBeInTheDocument();

    // Clicking Promote invokes callback and closes menu
    fireEvent.click(screen.getByRole('menuitem', { name: /Promote to Admin/i }));
    expect(onPromoteUser).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('menu')).toBeNull();

    // Open dropdown for Alice Admin (ADMIN -> only Delete Account)
    const aliceTrigger = screen.getByRole('button', { name: 'Actions for Alice Admin' });
    fireEvent.click(aliceTrigger);
    expect(screen.getByRole('menuitem', { name: /Delete Account/i })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Promote to Admin/i })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: /Disconnect Live Interview/i })).toBeNull();
  });

  it('closes dropdown on Escape key and outside click', () => {
    render(
      <UserActivityTable
        users={mockUsers}
        isLoading={false}
        onSelectUser={vi.fn()}
        currentUserRole="SUPERADMIN"
        currentUserId="sa-1"
        onPromoteUser={vi.fn()}
        onDeleteUser={vi.fn()}
        onDisconnectLive={vi.fn()}
      />
    );

    const bobTrigger = screen.getByRole('button', { name: 'Actions for Bob User' });
    fireEvent.click(bobTrigger);
    expect(screen.getByRole('menu')).toBeInTheDocument();

    // Escape closes menu
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();

    // Reopen and click outside
    fireEvent.click(bobTrigger);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('renders Delete Account ONLY for USER accounts when actor is ADMIN', () => {
    render(
      <UserActivityTable
        users={mockUsers}
        isLoading={false}
        onSelectUser={vi.fn()}
        currentUserRole="ADMIN"
        currentUserId="adm-1"
        onPromoteUser={vi.fn()}
        onDeleteUser={vi.fn()}
        onDisconnectLive={vi.fn()}
      />
    );

    expect(screen.getByText('Actions')).toBeInTheDocument();
    expect(screen.getByText('You')).toBeInTheDocument();
    expect(screen.getByText('Protected')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Actions for Alice Admin' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Actions for Root Superadmin' })).toBeNull();

    const bobTrigger = screen.getByRole('button', { name: 'Actions for Bob User' });
    fireEvent.click(bobTrigger);

    expect(screen.getByRole('menuitem', { name: /Delete Account/i })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Promote to Admin/i })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: /Disconnect Live Interview/i })).toBeNull();
  });

  it('hides Actions column for USER role', () => {
    render(
      <UserActivityTable
        users={mockUsers}
        isLoading={false}
        onSelectUser={vi.fn()}
        currentUserRole="USER"
        currentUserId="usr-1"
      />
    );

    expect(screen.queryByText('Actions')).toBeNull();
  });
});
