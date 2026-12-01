import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { CopilotSession } from '../pages/CopilotSession';
import * as copilotApi from '../../api/copilot';

const mockStopConnection = vi.fn();
const mockStartConnection = vi.fn();
const mockUpdateState = vi.fn();
const mockNavigate = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'u-1', email: 'actor@test.com', role: 'ADMIN' },
  }),
}));

vi.mock('../hooks/useCopilotAudio', () => ({
  useCopilotAudio: () => ({
    status: 'connected',
    error: null,
    accessDenied: false,
    transcript: [],
    intelligence: null,
    questions: [],
    previousAnswer: null,
    togglePinQuestion: vi.fn(),
    startConnection: mockStartConnection,
    stopConnection: mockStopConnection,
    updateState: mockUpdateState,
    reportReady: false,
    reportStatus: 'not_ready',
    setReportStatus: vi.fn(),
    reportError: null,
    setReportError: vi.fn(),
    readiness: {
      interviewReady: true,
      state: 'interview_ready',
      readinessConfirmed: true,
      botJoined: true,
      captionSocketConnected: true,
      transcriptProcessorInitialized: true,
      firstCaptionReceived: true,
    },
  }),
}));

vi.mock('../../api/copilot', async () => {
  const actual = await vi.importActual<typeof import('../../api/copilot')>('../../api/copilot');
  return {
    ...actual,
    getCopilotStatus: vi.fn(),
    serviceOffCopilot: vi.fn(),
    listSessionParticipants: vi.fn().mockResolvedValue({ session_id: 'sess-123', participants: [] }),
  };
});

function renderSession() {
  return render(
    <MemoryRouter initialEntries={['/copilot/sess-123']}>
      <Routes>
        <Route path="/copilot/:id" element={<CopilotSession />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('CopilotSession Lifecycle Controls by Role', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Element.prototype.scrollTo = vi.fn();
  });

  it('shows Disconnect button for OWNER and invokes serviceOffCopilot on click', async () => {
    vi.mocked(copilotApi.getCopilotStatus).mockResolvedValue({
      session_id: 'sess-123',
      access_role: 'OWNER',
      is_active: true,
      status: 'Connected',
      session_state: 'IN_MEETING',
    } as any);
    vi.mocked(copilotApi.serviceOffCopilot).mockResolvedValue({ status: 'Service Disconnected' });

    renderSession();

    const disconnectBtn = await screen.findByRole('button', { name: /disconnect/i });
    expect(disconnectBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /leave interview/i })).not.toBeInTheDocument();

    fireEvent.click(disconnectBtn);
    await waitFor(() => {
      expect(copilotApi.serviceOffCopilot).toHaveBeenCalledWith('sess-123');
    });
  });

  it('hides Disconnect button for CO_INTERVIEWER while keeping local back-exit available', async () => {
    vi.mocked(copilotApi.getCopilotStatus).mockResolvedValue({
      session_id: 'sess-123',
      access_role: 'CO_INTERVIEWER',
      is_active: true,
      status: 'Connected',
      session_state: 'IN_MEETING',
    } as any);

    renderSession();

    await screen.findByText(/co-interviewer/i);
    expect(screen.queryByRole('button', { name: /disconnect/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /leave interview/i })).not.toBeInTheDocument();

    const backBtn = screen.getByTitle('Back to Directory');
    fireEvent.click(backBtn);
    expect(mockStopConnection).toHaveBeenCalledTimes(1);
    expect(copilotApi.serviceOffCopilot).not.toHaveBeenCalled();
    expect(mockNavigate).toHaveBeenCalledWith('/');
  });

  it('shows Leave Interview (no Disconnect) for ADMIN observing another user interview and executes local exit only', async () => {
    vi.mocked(copilotApi.getCopilotStatus).mockResolvedValue({
      session_id: 'sess-123',
      access_role: 'ADMIN',
      is_active: true,
      status: 'Connected',
      session_state: 'IN_MEETING',
    } as any);

    renderSession();

    const leaveBtn = await screen.findByRole('button', { name: /leave interview/i });
    expect(leaveBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /disconnect/i })).not.toBeInTheDocument();

    fireEvent.click(leaveBtn);
    expect(mockStopConnection).toHaveBeenCalledTimes(1);
    expect(copilotApi.serviceOffCopilot).not.toHaveBeenCalled();
    expect(mockNavigate).toHaveBeenCalledWith('/');
  });

  it('shows Disconnect for an ADMIN who actually owns the interview (backend returns access_role OWNER)', async () => {
    vi.mocked(copilotApi.getCopilotStatus).mockResolvedValue({
      session_id: 'sess-123',
      access_role: 'OWNER',
      is_active: true,
      status: 'Connected',
      session_state: 'IN_MEETING',
    } as any);

    renderSession();

    const disconnectBtn = await screen.findByRole('button', { name: /disconnect/i });
    expect(disconnectBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /leave interview/i })).not.toBeInTheDocument();
  });
});
