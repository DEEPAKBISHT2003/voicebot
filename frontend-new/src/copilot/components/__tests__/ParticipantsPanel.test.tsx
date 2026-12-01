import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ParticipantsPanel } from '../ParticipantsPanel';
import * as copilotApi from '../../../api/copilot';

vi.mock('../../../api/copilot', () => ({
  listSessionParticipants: vi.fn(),
  inviteSessionParticipant: vi.fn(),
  revokeSessionParticipant: vi.fn(),
  listUserDirectory: vi.fn(),
}));

describe('ParticipantsPanel Revoke Confirmation Dialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(copilotApi.listSessionParticipants).mockResolvedValue({
      participants: [
        {
          id: 'part-1',
          session_id: 'sess-1',
          user_id: 'u-1',
          name: 'Alice Owner',
          email: 'alice@example.com',
          role: 'OWNER',
          status: 'ACTIVE',
        },
        {
          id: 'part-2',
          session_id: 'sess-1',
          user_id: 'u-2',
          name: 'Bob Reviewer',
          email: 'bob@example.com',
          role: 'CO_INTERVIEWER',
          status: 'ACTIVE',
        },
      ],
    } as any);
    vi.mocked(copilotApi.listUserDirectory).mockResolvedValue([]);
  });

  it('opens confirmation dialog naming the target participant and handles Cancel vs Confirm', async () => {
    vi.mocked(copilotApi.revokeSessionParticipant).mockResolvedValue({} as any);

    render(
      <ParticipantsPanel sessionId="sess-1" isOpen={true} canManage={true} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(screen.getByText('Bob Reviewer')).toBeInTheDocument();
    });

    const revokeBtn = screen.getByRole('button', { name: /Revoke/i });
    fireEvent.click(revokeBtn);

    const dialog = screen.getByTestId('revoke-participant-confirm-dialog');
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveTextContent('Revoke Co-Interviewer Access?');
    expect(dialog).toHaveTextContent('Bob Reviewer');

    // Cancel must not call revoke API
    fireEvent.click(screen.getByTestId('revoke-participant-confirm-dialog-cancel-btn'));
    expect(screen.queryByTestId('revoke-participant-confirm-dialog')).not.toBeInTheDocument();
    expect(copilotApi.revokeSessionParticipant).not.toHaveBeenCalled();

    // Re-open and confirm
    fireEvent.click(revokeBtn);
    fireEvent.click(screen.getByTestId('revoke-participant-confirm-dialog-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.revokeSessionParticipant).toHaveBeenCalledWith('sess-1', 'part-2');
    });
    await waitFor(() => {
      expect(screen.queryByTestId('revoke-participant-confirm-dialog')).not.toBeInTheDocument();
    });
  });

  it('keeps dialog open and shows inline error if revoke fails', async () => {
    vi.mocked(copilotApi.revokeSessionParticipant).mockRejectedValueOnce({
      response: { data: { detail: 'Cannot revoke participant right now.' } },
    });

    render(
      <ParticipantsPanel sessionId="sess-1" isOpen={true} canManage={true} onClose={vi.fn()} />
    );

    await waitFor(() => {
      expect(screen.getByText('Bob Reviewer')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Revoke/i }));
    fireEvent.click(screen.getByTestId('revoke-participant-confirm-dialog-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('revoke-participant-confirm-dialog-error')).toHaveTextContent(
        'Cannot revoke participant right now.'
      );
    });
    expect(screen.getByTestId('revoke-participant-confirm-dialog')).toBeInTheDocument();
  });
});
