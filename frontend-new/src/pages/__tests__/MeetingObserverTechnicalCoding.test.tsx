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
    user: { id: 'user-tech-1', email: 'tech_lead@voicebot.com', role: 'USER' },
  }),
}));

vi.mock('../../api/copilot', () => ({
  getActiveCopilotSession: vi.fn(),
  startCopilot: vi.fn(),
  joinCopilotMeeting: vi.fn(),
}));

describe('MeetingObserver Technical Coding Round Configuration', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.mocked(copilotApi.getActiveCopilotSession).mockResolvedValue({
      has_active_session: false,
      session_id: null,
    });
    vi.mocked(copilotApi.startCopilot).mockResolvedValue({
      session_id: 'copilot-tech-session-123',
      status: 'Connecting to audio stream...',
      technical_coding_enabled: true,
    });
    vi.mocked(copilotApi.joinCopilotMeeting).mockResolvedValue({
      status: 'bot_spawned',
    } as any);
  });

  it('1. Technical coding toggle defaults to disabled and no manual coding fields are rendered', async () => {
    render(
      <MemoryRouter initialEntries={['/meeting-observer/new']}>
        <Routes>
          <Route path="/meeting-observer/new" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument();
    });

    const toggle = screen.getByTestId('technical-coding-toggle') as HTMLInputElement;
    expect(toggle).toBeInTheDocument();
    expect(toggle.checked).toBe(false);

    expect(screen.queryByTestId('technical-coding-fields')).toBeNull();
    expect(screen.queryByText(/Supported Languages/i)).toBeNull();
    expect(screen.queryByLabelText(/Problem Difficulty/i)).toBeNull();
    expect(screen.queryByLabelText(/Number of Questions/i)).toBeNull();
    expect(screen.queryByLabelText(/Preferred Topics/i)).toBeNull();
  });

  it('2. Enabling the toggle does not display manual language, difficulty, count, duration, or topic fields', async () => {
    render(
      <MemoryRouter initialEntries={['/meeting-observer/new']}>
        <Routes>
          <Route path="/meeting-observer/new" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument();
    });

    const toggle = screen.getByTestId('technical-coding-toggle') as HTMLInputElement;
    fireEvent.click(toggle);
    expect(toggle.checked).toBe(true);

    expect(screen.queryByTestId('technical-coding-fields')).toBeNull();
    expect(screen.queryByText(/Supported Languages/i)).toBeNull();
    expect(screen.queryByLabelText(/Problem Difficulty/i)).toBeNull();
    expect(screen.queryByLabelText(/Number of Questions/i)).toBeNull();
    expect(screen.queryByLabelText(/Coding Round Duration/i)).toBeNull();
    expect(screen.queryByLabelText(/Preferred Topics/i)).toBeNull();
  });

  it('3. Submits with technical_coding_enabled: true and zero manual coding configuration', async () => {
    render(
      <MemoryRouter initialEntries={['/meeting-observer/new']}>
        <Routes>
          <Route path="/meeting-observer/new" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_test' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Grace Hopper' },
    });
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: 'Senior Backend Distributed Systems Software Engineer' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Experienced in Python and JavaScript compilers and distributed databases.' },
    });

    fireEvent.click(screen.getByTestId('technical-coding-toggle'));
    fireEvent.click(screen.getByText(/Launch Meeting Observer/i));

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledTimes(1);
    });
    const payload = vi.mocked(copilotApi.startCopilot).mock.calls[0][0] as any;
    expect(payload.technical_coding_enabled).toBe(true);
    expect(payload.technical_coding).toBeUndefined();
  });

  it('4. Submits with technical_coding_enabled: false when toggle is disabled', async () => {
    render(
      <MemoryRouter initialEntries={['/meeting-observer/new']}>
        <Routes>
          <Route path="/meeting-observer/new" element={<MeetingObserver />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/Launch Meeting Observer/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/Microsoft Teams Meeting Link/i), {
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_disabled' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Alan Turing' },
    });
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: 'Senior Software Engineer' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Mathematics and computation systems.' },
    });

    fireEvent.click(screen.getByText(/Launch Meeting Observer/i));

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          candidate_name: 'Alan Turing',
          technical_coding_enabled: false,
        })
      );
    });
    const payload = vi.mocked(copilotApi.startCopilot).mock.calls[0][0] as any;
    expect(payload.technical_coding).toBeUndefined();
  });
});
