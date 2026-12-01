import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ParticipantsPanel } from '../components/ParticipantsPanel';
import * as copilotApi from '../../api/copilot';

vi.mock('../../api/copilot', async () => {
  const actual = await vi.importActual<typeof import('../../api/copilot')>('../../api/copilot');
  return {
    ...actual,
    listSessionParticipants: vi.fn(),
    inviteSessionParticipant: vi.fn(),
    revokeSessionParticipant: vi.fn(),
    listUserDirectory: vi.fn(),
  };
});

describe('ParticipantsPanel (Phase 2C)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('allows OWNER to view, invite, and revoke co-interviewers', async () => {
    vi.mocked(copilotApi.listSessionParticipants).mockResolvedValue({
      session_id: 'sess-1',
      participants: [
        {
          id: null,
          session_id: 'sess-1',
          user_id: 'u-owner',
          email: 'owner@test.com',
          name: 'Owner',
          role: 'OWNER',
          status: 'ACTIVE',
          invited_by: null,
          created_at: null,
          updated_at: null,
          revoked_at: null,
          is_legacy_owner: true,
        },
        {
          id: 'p-co1',
          session_id: 'sess-1',
          user_id: 'u-co1',
          email: 'co1@test.com',
          name: 'Co One',
          role: 'CO_INTERVIEWER',
          status: 'ACTIVE',
          invited_by: 'u-owner',
          created_at: null,
          updated_at: null,
          revoked_at: null,
        },
      ],
    });
    vi.mocked(copilotApi.listUserDirectory).mockResolvedValue([
      { id: 'u-co2', email: 'co2@test.com', name: 'Co Two' },
    ]);
    vi.mocked(copilotApi.inviteSessionParticipant).mockResolvedValue({} as any);

    render(
      <ParticipantsPanel sessionId="sess-1" isOpen={true} canManage={true} onClose={vi.fn()} />
    );

    await waitFor(() => expect(screen.getByText('Owner')).toBeInTheDocument());
    expect(screen.getByText('Co One')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Invite/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Revoke/i })).toBeInTheDocument();

    const select = screen.getByLabelText('Select co-interviewer');
    fireEvent.change(select, { target: { value: 'u-co2' } });
    fireEvent.click(screen.getByRole('button', { name: /Invite/i }));

    await waitFor(() => {
      expect(copilotApi.inviteSessionParticipant).toHaveBeenCalledWith('sess-1', 'u-co2');
    });
  });

  it('hides invite and revoke controls for CO_INTERVIEWER', async () => {
    vi.mocked(copilotApi.listSessionParticipants).mockResolvedValue({
      session_id: 'sess-1',
      participants: [
        {
          id: null,
          session_id: 'sess-1',
          user_id: 'u-owner',
          email: 'owner@test.com',
          name: 'Owner',
          role: 'OWNER',
          status: 'ACTIVE',
          invited_by: null,
          created_at: null,
          updated_at: null,
          revoked_at: null,
        },
      ],
    });

    render(
      <ParticipantsPanel sessionId="sess-1" isOpen={true} canManage={false} onClose={vi.fn()} />
    );

    await waitFor(() => expect(screen.getByText('Owner')).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: /Invite/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Revoke/i })).not.toBeInTheDocument();
    expect(copilotApi.listUserDirectory).not.toHaveBeenCalled();
  });

  it('shows active USER and ADMIN accounts in dropdown, allows inviting ADMIN as CO_INTERVIEWER, and re-inviting revoked ADMIN', async () => {
    vi.mocked(copilotApi.listSessionParticipants)
      .mockResolvedValueOnce({
        session_id: 'sess-1',
        participants: [
          {
            id: null,
            session_id: 'sess-1',
            user_id: 'u-owner',
            email: 'owner@test.com',
            name: 'Owner',
            role: 'OWNER',
            global_role: 'USER',
            status: 'ACTIVE',
            invited_by: null,
            created_at: null,
            updated_at: null,
            revoked_at: null,
          },
          {
            id: 'p-rev-adm',
            session_id: 'sess-1',
            user_id: 'u-adm-rev',
            email: 'revadm@test.com',
            name: 'Revoked Admin',
            role: 'CO_INTERVIEWER',
            global_role: 'ADMIN',
            status: 'REVOKED',
            invited_by: 'u-owner',
            created_at: null,
            updated_at: null,
            revoked_at: '2026-12-01T10:00:00Z',
          },
        ],
      })
      .mockResolvedValueOnce({
        session_id: 'sess-1',
        participants: [
          {
            id: null,
            session_id: 'sess-1',
            user_id: 'u-owner',
            email: 'owner@test.com',
            name: 'Owner',
            role: 'OWNER',
            global_role: 'USER',
            status: 'ACTIVE',
            invited_by: null,
            created_at: null,
            updated_at: null,
            revoked_at: null,
          },
          {
            id: 'p-adm-1',
            session_id: 'sess-1',
            user_id: 'u-adm-1',
            email: 'ankit@test.com',
            name: 'Ankit',
            role: 'CO_INTERVIEWER',
            global_role: 'ADMIN',
            status: 'ACTIVE',
            invited_by: 'u-owner',
            created_at: null,
            updated_at: null,
            revoked_at: null,
          },
        ],
      });

    vi.mocked(copilotApi.listUserDirectory).mockResolvedValue([
      { id: 'u-usr-1', email: 'rahul@test.com', name: 'Rahul', role: 'USER' },
      { id: 'u-adm-1', email: 'ankit@test.com', name: 'Ankit', role: 'ADMIN' },
    ]);
    vi.mocked(copilotApi.inviteSessionParticipant).mockResolvedValue({
      id: 'p-adm-1',
      session_id: 'sess-1',
      user_id: 'u-adm-1',
      email: 'ankit@test.com',
      name: 'Ankit',
      role: 'CO_INTERVIEWER',
      global_role: 'ADMIN',
      status: 'ACTIVE',
      invited_by: 'u-owner',
      created_at: null,
      updated_at: null,
      revoked_at: null,
    });

    render(
      <ParticipantsPanel sessionId="sess-1" isOpen={true} canManage={true} onClose={vi.fn()} />
    );

    const select = await screen.findByLabelText('Select co-interviewer');
    expect(screen.getByRole('option', { name: /Rahul.*\[USER\]/i })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /Ankit.*\[ADMIN\]/i })).toBeInTheDocument();

    // Re-invite button visible for revoked ADMIN
    expect(screen.getByRole('button', { name: /Re-invite/i })).toBeInTheDocument();

    fireEvent.change(select, { target: { value: 'u-adm-1' } });
    fireEvent.click(screen.getByRole('button', { name: /^Invite$/i }));

    await waitFor(() => {
      expect(copilotApi.inviteSessionParticipant).toHaveBeenCalledWith('sess-1', 'u-adm-1');
    });
    await waitFor(() => {
      expect(screen.getByText('Ankit')).toBeInTheDocument();
      expect(screen.getByText('CO_INTERVIEWER')).toBeInTheDocument();
      expect(screen.getByText('ADMIN')).toBeInTheDocument();
    });
  });
});
