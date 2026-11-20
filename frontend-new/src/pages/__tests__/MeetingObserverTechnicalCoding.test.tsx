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
  generateCandidateLink: vi.fn(),
  getCandidateLinkStatus: vi.fn(),
  revokeCandidateLink: vi.fn(),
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
    vi.mocked(copilotApi.generateCandidateLink).mockResolvedValue({
      session_id: 'copilot-tech-session-123',
      candidate_url: '/candidate/technical-coding#token=mock-generated-token-12345',
      candidate_token: 'mock-generated-token-12345',
      expires_at: '2026-11-16T18:00:00+00:00',
      status: 'ACTIVE',
      message: 'Generated successfully',
    });
    vi.mocked(copilotApi.getCandidateLinkStatus).mockResolvedValue({
      session_id: 'copilot-tech-session-123',
      has_link: false,
      status: 'NOT_GENERATED',
      is_expired: false,
      is_revoked: false,
    });
    vi.mocked(copilotApi.revokeCandidateLink).mockResolvedValue({
      session_id: 'copilot-tech-session-123',
      status: 'REVOKED',
      message: 'Revoked successfully',
    });
  });

  it('1. Technical coding toggle defaults to disabled and configuration fields are hidden', async () => {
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

    // Configuration fields should not be present
    expect(screen.queryByTestId('technical-coding-fields')).toBeNull();
    expect(screen.queryByText(/Supported Languages/i)).toBeNull();
  });

  it('2. Checking the toggle reveals technical coding configuration fields with defaults', async () => {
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

    // Fields should now appear
    expect(screen.getByTestId('technical-coding-fields')).toBeInTheDocument();
    expect(screen.getByText(/Supported Languages/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Problem Difficulty/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Number of Questions/i)).toBeInTheDocument();

    // Default values
    const difficultySelect = screen.getByLabelText(/Problem Difficulty/i) as HTMLSelectElement;
    expect(difficultySelect.value).toBe('medium');

    const questionsInput = screen.getByLabelText(/Number of Questions/i) as HTMLInputElement;
    expect(questionsInput.value).toBe('2');
  });

  it('3. Unchecking the toggle hides technical coding configuration fields', async () => {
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
    fireEvent.click(toggle); // Enable
    expect(screen.getByTestId('technical-coding-fields')).toBeInTheDocument();

    fireEvent.click(toggle); // Disable
    expect(toggle.checked).toBe(false);
    expect(screen.queryByTestId('technical-coding-fields')).toBeNull();
  });

  it('4. Submits form with technical coding configuration when enabled', async () => {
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

    // Fill standard mandatory fields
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

    // Enable technical coding round
    const toggle = screen.getByTestId('technical-coding-toggle');
    fireEvent.click(toggle);

    // Modify difficulty and topics
    fireEvent.change(screen.getByLabelText(/Problem Difficulty/i), {
      target: { value: 'hard' },
    });
    fireEvent.change(screen.getByLabelText(/Preferred Topics/i), {
      target: { value: 'Trees, Graphs, Concurrency' },
    });

    // Submit
    const submitBtn = screen.getByText(/Launch Meeting Observer/i);
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          candidate_name: 'Grace Hopper',
          technical_coding_enabled: true,
          technical_coding: expect.objectContaining({
            enabled: true,
            difficulty: 'hard',
            number_of_questions: 2,
            topics: ['Trees', 'Graphs', 'Concurrency'],
          }),
        })
      );
    });

    expect(mockNavigate).toHaveBeenCalledWith('/copilots/copilot-tech-session-123');
  });

  it('5. Existing interview creation submits with technical_coding_enabled: false when toggle is disabled', async () => {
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
      target: { value: 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_regular' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Name/i), {
      target: { value: 'Alan Turing' },
    });
    fireEvent.change(screen.getByLabelText(/Job Description/i), {
      target: { value: 'Systems Architect with extensive cryptography knowledge' },
    });
    fireEvent.change(screen.getByLabelText(/Candidate Resume Content/i), {
      target: { value: 'Theoretical computer science and cryptanalysis pioneer.' },
    });

    const submitBtn = screen.getByText(/Launch Meeting Observer/i);
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(copilotApi.startCopilot).toHaveBeenCalledWith(
        expect.objectContaining({
          candidate_name: 'Alan Turing',
          technical_coding_enabled: false,
        })
      );
    });
  });

  it('6. Renders candidate access link panel when technical coding toggle is enabled', async () => {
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

    expect(screen.getByTestId('candidate-link-management-panel')).toBeInTheDocument();
    expect(screen.getByText(/Candidate Temporary Access Link/i)).toBeInTheDocument();
    expect(screen.getByTestId('generate-candidate-link-btn')).toBeInTheDocument();
    expect(screen.getByTestId('candidate-link-status-badge')).toHaveTextContent(/Not Generated/i);
  });

  it('7. Generates candidate link, displays the link, and shows Active badge', async () => {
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

    const toggle = screen.getByTestId('technical-coding-toggle');
    fireEvent.click(toggle);

    const generateBtn = screen.getByTestId('generate-candidate-link-btn');
    fireEvent.click(generateBtn);

    await waitFor(() => {
      expect(copilotApi.generateCandidateLink).toHaveBeenCalled();
      expect(screen.getByTestId('candidate-link-input')).toBeInTheDocument();
      expect(screen.getByTestId('copy-candidate-link-btn')).toBeInTheDocument();
      expect(screen.getByTestId('candidate-link-status-badge')).toHaveTextContent(/Active/i);
    });
  });

  it('8. Copies candidate link to clipboard when Copy Link is clicked', async () => {
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, {
      clipboard: {
        writeText: writeTextMock,
      },
    });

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

    fireEvent.click(screen.getByTestId('technical-coding-toggle'));
    fireEvent.click(screen.getByTestId('generate-candidate-link-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('copy-candidate-link-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('copy-candidate-link-btn'));

    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalled();
      expect(screen.getByText(/Copied!/i)).toBeInTheDocument();
    });
  });

  it('9. Revokes candidate link when Revoke button is clicked', async () => {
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

    fireEvent.click(screen.getByTestId('technical-coding-toggle'));
    fireEvent.click(screen.getByTestId('generate-candidate-link-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('revoke-candidate-link-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('revoke-candidate-link-btn'));

    await waitFor(() => {
      expect(copilotApi.revokeCandidateLink).toHaveBeenCalled();
      expect(screen.getByTestId('candidate-link-status-badge')).toHaveTextContent(/Revoked/i);
      expect(screen.queryByTestId('candidate-link-input')).toBeNull();
    });
  });
});

