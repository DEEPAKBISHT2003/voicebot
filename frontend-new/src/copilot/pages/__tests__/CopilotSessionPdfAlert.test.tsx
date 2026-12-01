import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { CopilotSession } from '../CopilotSession';
import * as copilotApi from '../../../api/copilot';

vi.mock('../../../api/copilot', () => ({
  serviceOffCopilot: vi.fn(),
  getCopilotStatus: vi.fn(),
  finalizeCopilotReport: vi.fn(),
  downloadReportPdf: vi.fn(),
  getCandidateLinkStatus: vi.fn(),
}));

vi.mock('../../hooks/useCopilotAudio', () => ({
  useCopilotAudio: () => ({
    status: 'disconnected',
    error: null,
    accessDenied: false,
    transcript: [],
    intelligence: null,
    questions: [],
    previousAnswer: null,
    togglePinQuestion: vi.fn(),
    startConnection: vi.fn(),
    stopConnection: vi.fn(),
    updateState: vi.fn(),
    reportReady: true,
    reportStatus: 'READY',
    setReportStatus: vi.fn(),
    reportError: null,
    setReportError: vi.fn(),
    readiness: {
      interviewReady: true,
      sessionCreated: true,
      sessionState: 'REPORT_READY',
      deepgramConnected: false,
      audioStreamActive: false,
      transcriptReceiving: false,
      lastTranscriptAt: null,
    },
  }),
  getTranscriptEntryKey: (entry: any, idx: number) => entry?.id || String(idx),
}));

vi.mock('../../../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'u-1', name: 'Interviewer', email: 'int@example.com' },
  }),
}));

vi.mock('../../components/InterviewReadinessPanel', () => ({
  InterviewReadinessPanel: () => <div data-testid="mock-readiness" />,
}));

vi.mock('../../components/ParticipantsPanel', () => ({
  ParticipantsPanel: () => null,
}));

vi.mock('../../components/TechnicalCodingInterviewerPanel', () => ({
  TechnicalCodingInterviewerPanel: () => null,
}));

vi.mock('../../components/TechnicalCodingReportSection', () => ({
  TechnicalCodingReportSection: () => null,
}));

describe('CopilotSession PDF Download Error Notification', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    HTMLElement.prototype.scrollTo = vi.fn();
    vi.mocked(copilotApi.getCopilotStatus).mockResolvedValue({
      session_id: 'sess-pdf-1',
      status: 'Service Off',
      session_state: 'REPORT_READY',
      service_off: true,
      report_ready: true,
      technical_coding_enabled: false,
      final_report: {
        is_finalized: true,
        candidate_name: 'Jane Doe',
        overall_recommendation: 'Hire',
        overall_score: 88,
        summary: 'Strong performance.',
        competency_scores: [],
        strengths: [],
        concerns: [],
      },
    } as any);
  });

  it('shows dismissible in-app error notification instead of browser alert when PDF download fails', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.mocked(copilotApi.downloadReportPdf).mockRejectedValueOnce(new Error('PDF failed'));

    render(
      <MemoryRouter initialEntries={['/copilot/sess-pdf-1']}>
        <Routes>
          <Route path="/copilot/:id" element={<CopilotSession />} />
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Download PDF/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Download PDF/i }));

    await waitFor(() => {
      expect(screen.getByTestId('pdf-download-error-toast')).toBeInTheDocument();
    });

    const toast = screen.getByTestId('pdf-download-error-toast');
    expect(toast).toHaveAttribute('role', 'alert');
    expect(toast).toHaveTextContent('Failed to download PDF report. Please ensure the evaluation is finalized.');
    expect(alertSpy).not.toHaveBeenCalled();
    expect(consoleErrorSpy).toHaveBeenCalled();

    // Button re-enables (setIsDownloadingPdf(false) preserved)
    expect(screen.getByRole('button', { name: /Download PDF/i })).not.toBeDisabled();

    // Dismissing hides the toast
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss error notification' }));
    expect(screen.queryByTestId('pdf-download-error-toast')).not.toBeInTheDocument();

    alertSpy.mockRestore();
    consoleErrorSpy.mockRestore();
  });
});
