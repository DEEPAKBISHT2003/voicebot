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
});
