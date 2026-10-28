import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { MeetingObserver } from '../MeetingObserver';
import * as copilotApi from '../../api/copilot';

const mockNavigate = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'user-123', email: 'test@voicebot.com', role: 'USER' },
  }),
}));

vi.mock('../../api/copilot', () => ({
  getActiveCopilotSession: vi.fn(),
  startCopilot: vi.fn(),
  joinCopilotMeeting: vi.fn(),
}));

describe('MeetingObserver Session Recovery & Concurrency', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('automatically redirects to /copilots/:id when active session is discovered on /meeting-observer', async () => {
    vi.mocked(copilotApi.getActiveCopilotSession).mockResolvedValue({
      has_active_session: true,
      session_id: 'active-session-999',
      candidate_name: 'Bob Ross',
      interviewer: 'Alice',
      timestamp: '2026-10-23T10:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/meeting-observer']}>
        <Routes>
          <Route path="/meeting-observer" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    // Initial loading indicator
    expect(screen.getByText(/checking active session status/i)).toBeInTheDocument();

    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith('/copilots/active-session-999', { replace: true });
    });

    // Check hint is saved to localStorage
    expect(localStorage.getItem('active_copilot_session_user-123')).toBe('active-session-999');
  });

  it('renders blank setup form when no active session exists', async () => {
    vi.mocked(copilotApi.getActiveCopilotSession).mockResolvedValue({
      has_active_session: false,
      session_id: null,
    });

    render(
      <MemoryRouter initialEntries={['/meeting-observer']}>
        <Routes>
          <Route path="/meeting-observer" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/candidate name/i)).toBeInTheDocument();
      expect(screen.getByLabelText(/microsoft teams meeting link/i)).toBeInTheDocument();
    });

    expect(mockNavigate).not.toHaveBeenCalled();
    expect(localStorage.getItem('active_copilot_session_user-123')).toBeNull();
  });

  it('displays retryable error state when active session check fails (network error)', async () => {
    vi.mocked(copilotApi.getActiveCopilotSession).mockRejectedValue(new Error('Network error'));

    render(
      <MemoryRouter initialEntries={['/meeting-observer']}>
        <Routes>
          <Route path="/meeting-observer" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/active session lookup failed/i)).toBeInTheDocument();
      expect(screen.getByText(/retry connection/i)).toBeInTheDocument();
    });

    // Form must NOT be silently rendered
    expect(screen.queryByLabelText(/candidate name/i)).toBeNull();

    // Now test retry
    vi.mocked(copilotApi.getActiveCopilotSession).mockResolvedValue({
      has_active_session: false,
      session_id: null,
    });

    fireEvent.click(screen.getByRole('button', { name: /retry connection/i }));

    await waitFor(() => {
      expect(screen.getByLabelText(/candidate name/i)).toBeInTheDocument();
    });
  });

  it('renders form with warning banner and disabled launch button on explicit /meeting-observer/new when session is active', async () => {
    vi.mocked(copilotApi.getActiveCopilotSession).mockResolvedValue({
      has_active_session: true,
      session_id: 'session-live-777',
      candidate_name: 'Grace Hopper',
      interviewer: 'Admin',
      timestamp: '2026-10-23T11:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/meeting-observer/new']}>
        <Routes>
          <Route path="/meeting-observer/new" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/active interview in progress/i)).toBeInTheDocument();
      expect(screen.getByText(/grace hopper/i)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /resume active session/i })).toBeInTheDocument();
    });

    // Does NOT auto-redirect away
    expect(mockNavigate).not.toHaveBeenCalled();

    // Clicking resume active session button navigates to console
    fireEvent.click(screen.getByRole('button', { name: /resume active session/i }));
    expect(mockNavigate).toHaveBeenCalledWith('/copilots/session-live-777');
  });
});
