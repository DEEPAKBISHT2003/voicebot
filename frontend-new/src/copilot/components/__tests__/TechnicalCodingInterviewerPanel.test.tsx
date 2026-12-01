import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { TechnicalCodingInterviewerPanel } from '../TechnicalCodingInterviewerPanel';
import * as copilotApi from '../../../api/copilot';

vi.mock('../../../api/copilot', () => ({
  getTechnicalCodingSession: vi.fn(),
  getCandidateLinkStatus: vi.fn(),
  generateCandidateLink: vi.fn(),
  revokeCandidateLink: vi.fn(),
  getTechnicalQuestions: vi.fn(),
  generateTechnicalQuestions: vi.fn(),
  approveTechnicalQuestion: vi.fn(),
  publishTechnicalQuestion: vi.fn(),
  unpublishTechnicalQuestion: vi.fn(),
  deleteTechnicalQuestion: vi.fn(),
  reorderTechnicalQuestions: vi.fn(),
  updateTechnicalQuestion: vi.fn(),
  recommendNextTechnicalQuestion: vi.fn(),
  controlTechnicalCodingRound: vi.fn(),
  addTechnicalCodingTopic: vi.fn(),
}));

const mockQuestions: copilotApi.InterviewerQuestion[] = [
  {
    id: 'q-1',
    session_id: 'sess-123',
    question_number: 1,
    title: 'Two Sum',
    description: 'Find two numbers that add up to target.',
    difficulty: 'easy',
    topic: 'Arrays',
    status: 'GENERATED',
    supported_languages: ['python', 'javascript'],
    constraints: ['2 <= nums.length <= 10^4'],
    examples: [{ input: '[2,7,11,15], 9', output: '[0,1]' }],
    starter_code: { python: 'def twoSum(): pass', javascript: 'function twoSum() {}' },
    visible_test_cases: [{ input: '[2,7,11,15]\n9', expected_output: '[0,1]' }],
    hidden_test_cases: [{ input: '[3,3]\n6', expected_output: '[0,1]' }],
    solution_approach: 'Use hash map',
    evaluation_guidance: 'Look for O(n) solution instead of O(n^2)',
    created_at: new Date().toISOString(),
    published_at: null,
  },
  {
    id: 'q-2',
    session_id: 'sess-123',
    question_number: 2,
    title: 'Valid Palindrome',
    description: 'Check if string is palindrome.',
    difficulty: 'easy',
    topic: 'Strings',
    status: 'APPROVED',
    supported_languages: ['python', 'javascript'],
    constraints: ['1 <= s.length <= 10^5'],
    examples: [{ input: '"racecar"', output: 'true' }],
    starter_code: { python: 'def isPalindrome(): pass', javascript: 'function isPalindrome() {}' },
    visible_test_cases: [{ input: '"racecar"', expected_output: 'true' }],
    hidden_test_cases: [{ input: '"a."', expected_output: 'true' }],
    solution_approach: 'Two pointers',
    evaluation_guidance: 'Ensure non-alphanumeric chars are skipped',
    created_at: new Date().toISOString(),
    published_at: null,
  },
];

describe('TechnicalCodingInterviewerPanel Component', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
    vi.mocked(copilotApi.getTechnicalCodingSession).mockResolvedValue({
      session_id: 'sess-123',
      technical_coding_enabled: true,
      status: 'IN_PROGRESS',
      session: {
        id: 'tech-1',
        copilot_session_id: 'sess-123',
        status: 'IN_PROGRESS',
        configuration: {
          enabled: true,
          topics: ['python', 'sql', 'javascript'],
          query_languages: ['sql'],
          languages: ['python', 'javascript'],
          difficulty: 'moderately_difficult',
          questions_per_topic: 2,
          jd_derived: true,
        },
      },
    });
    vi.mocked(copilotApi.getCandidateLinkStatus).mockResolvedValue({
      session_id: 'sess-123',
      has_link: false,
      status: 'NOT_GENERATED',
      is_expired: false,
      is_revoked: false,
    });
    vi.mocked(copilotApi.getTechnicalQuestions).mockResolvedValue(mockQuestions);
    vi.mocked(copilotApi.recommendNextTechnicalQuestion).mockResolvedValue({
      recommended_question_id: 'q-2',
      recommended_question_number: 2,
      title: 'Valid Palindrome',
      difficulty: 'easy',
      topic: 'Strings',
      reason: "Recommended 'Valid Palindrome' to test string handling.",
    });
  });

  it('1. Renders panel header, questions list, and status badges', async () => {
    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    expect(screen.getByText('Technical Coding Round Management')).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText('Two Sum')).toBeInTheDocument();
      expect(screen.getByText('Valid Palindrome')).toBeInTheDocument();
    });

    expect(screen.getByText('GENERATED')).toBeInTheDocument();
    expect(screen.getByText('APPROVED')).toBeInTheDocument();
  });

  it('2. Displays AI advisory recommendation banner', async () => {
    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByText(/AI Advisory Suggestion/i)).toBeInTheDocument();
      expect(screen.getByText(/Recommended 'Valid Palindrome'/i)).toBeInTheDocument();
    });
  });

  it('3. Approves a generated question when Approve is clicked', async () => {
    vi.mocked(copilotApi.approveTechnicalQuestion).mockResolvedValue({
      ...mockQuestions[0],
      status: 'APPROVED',
    });

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByText('Two Sum')).toBeInTheDocument();
    });

    const approveBtn = screen.getByRole('button', { name: /Approve/i });
    fireEvent.click(approveBtn);

    await waitFor(() => {
      expect(copilotApi.approveTechnicalQuestion).toHaveBeenCalledWith('sess-123', 'q-1');
    });
  });

  it('4. Publishes an approved question to the candidate workspace via in-app confirmation modal', async () => {
    vi.mocked(copilotApi.publishTechnicalQuestion).mockResolvedValue({
      ...mockQuestions[1],
      status: 'PUBLISHED',
      published_at: new Date().toISOString(),
    });

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByText('Valid Palindrome')).toBeInTheDocument();
    });

    const publishBtn = screen.getByRole('button', { name: /^Publish$/i });
    fireEvent.click(publishBtn);

    const dialog = screen.getByTestId('interviewer-confirm-dialog');
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveTextContent('Publish Question?');
    expect(dialog).toHaveTextContent('Valid Palindrome');
    expect(copilotApi.publishTechnicalQuestion).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('interviewer-confirm-dialog-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.publishTechnicalQuestion).toHaveBeenCalledWith('sess-123', 'q-2');
    });
    await waitFor(() => {
      expect(screen.queryByTestId('interviewer-confirm-dialog')).not.toBeInTheDocument();
    });
  });

  it('5. Controls coding round lifecycle: Pause and Resume', async () => {
    vi.mocked(copilotApi.controlTechnicalCodingRound).mockResolvedValue({
      session_id: 'sess-123',
      status: 'PAUSED',
      action: 'PAUSE',
    });

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByText('Two Sum')).toBeInTheDocument();
    });

    const pauseBtn = screen.getByRole('button', { name: /Pause Round/i });
    fireEvent.click(pauseBtn);

    await waitFor(() => {
      expect(copilotApi.controlTechnicalCodingRound).toHaveBeenCalledWith('sess-123', 'PAUSE');
    });
  });

  it('6. Generates AI coding questions in 1-click without a modal popup', async () => {
    vi.mocked(copilotApi.generateTechnicalQuestions).mockResolvedValue([
      ...mockQuestions,
      {
        id: 'q-3',
        session_id: 'sess-123',
        question_number: 3,
        title: 'Binary Search',
        description: 'Find element in sorted array.',
        difficulty: 'medium',
        topic: 'Searching',
        status: 'GENERATED',
        supported_languages: ['python', 'javascript'],
        constraints: [],
        examples: [],
        starter_code: {},
        visible_test_cases: [],
        hidden_test_cases: [],
        created_at: new Date().toISOString(),
      },
    ]);

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByTestId('topic-checkbox-python')).toBeInTheDocument();
    });
    const generateBtn = screen.getByTestId('generate-questions-btn');
    expect(generateBtn).toBeDisabled();

    fireEvent.click(screen.getByTestId('topic-checkbox-python'));
    fireEvent.click(screen.getByTestId('topic-checkbox-sql'));
    expect(generateBtn).not.toBeDisabled();
    fireEvent.click(generateBtn);

    // Verify modal does not exist and API is called with selected topics snapshot + idempotency key
    expect(screen.queryByText('Generate AI Coding Questions')).not.toBeInTheDocument();

    await waitFor(() => {
      expect(copilotApi.generateTechnicalQuestions).toHaveBeenCalledWith(
        'sess-123',
        { topics: ['python', 'sql'] },
        expect.any(String)
      );
    });
  });

  it('7. Preserves topic snapshot and idempotency key on retry after failure, clears on success, and uses a new key for a new batch', async () => {
    vi.mocked(copilotApi.generateTechnicalQuestions)
      .mockRejectedValueOnce(new Error('Network timeout'))
      .mockResolvedValueOnce(mockQuestions)
      .mockResolvedValueOnce(mockQuestions);

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);
    await waitFor(() => {
      expect(screen.getByTestId('topic-checkbox-python')).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId('topic-checkbox-python'));

    const generateBtn = screen.getByTestId('generate-questions-btn');

    // Attempt 1 fails
    fireEvent.click(generateBtn);
    await waitFor(() => {
      expect(copilotApi.generateTechnicalQuestions).toHaveBeenCalledTimes(1);
    });
    const firstKey = vi.mocked(copilotApi.generateTechnicalQuestions).mock.calls[0][2];
    expect(typeof firstKey).toBe('string');
    expect(firstKey!.length).toBeGreaterThan(0);

    // Retry reuses the exact same key and topic snapshot, and succeeds (clearing retry state)
    fireEvent.click(generateBtn);
    await waitFor(() => {
      expect(copilotApi.generateTechnicalQuestions).toHaveBeenCalledTimes(2);
    });
    expect(vi.mocked(copilotApi.generateTechnicalQuestions).mock.calls[1][1]).toEqual({ topics: ['python'] });
    const retryKey = vi.mocked(copilotApi.generateTechnicalQuestions).mock.calls[1][2];
    expect(retryKey).toBe(firstKey);

    // Next deliberate generation uses a fresh key
    fireEvent.click(generateBtn);
    await waitFor(() => {
      expect(copilotApi.generateTechnicalQuestions).toHaveBeenCalledTimes(3);
    });
    const newBatchKey = vi.mocked(copilotApi.generateTechnicalQuestions).mock.calls[2][2];
    expect(newBatchKey).not.toBe(firstKey);
  });

  it('8. Synchronous double-click on Generate sends only one request', async () => {
    let resolvePending!: (val: copilotApi.InterviewerQuestion[]) => void;
    vi.mocked(copilotApi.generateTechnicalQuestions).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePending = resolve;
        })
    );

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);
    await waitFor(() => {
      expect(screen.getByTestId('topic-checkbox-python')).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId('topic-checkbox-python'));

    const generateBtn = screen.getByTestId('generate-questions-btn');

    // Fire two synchronous clicks in the same tick before React re-renders disabled state
    fireEvent.click(generateBtn);
    fireEvent.click(generateBtn);

    expect(copilotApi.generateTechnicalQuestions).toHaveBeenCalledTimes(1);

    resolvePending(mockQuestions);
    await waitFor(() => {
      expect(copilotApi.getTechnicalQuestions).toHaveBeenCalledTimes(2);
    });
  });

  it('9. Hydrates PAUSED status and manages candidate temporary link (generate, copy, active hidden URL, revoke)', async () => {
    vi.mocked(copilotApi.getTechnicalCodingSession).mockResolvedValue({
      session_id: 'sess-123',
      technical_coding_enabled: true,
      status: 'PAUSED',
      session: {
        id: 'tech-1',
        copilot_session_id: 'sess-123',
        status: 'PAUSED',
        configuration: {
          enabled: true,
          topics: ['python', 'sql'],
          query_languages: ['sql'],
          difficulty: 'medium',
          jd_derived: true,
        },
      },
    });
    vi.mocked(copilotApi.getCandidateLinkStatus).mockResolvedValue({
      session_id: 'sess-123',
      has_link: true,
      status: 'ACTIVE',
      is_expired: false,
      is_revoked: false,
    });
    vi.mocked(copilotApi.generateCandidateLink).mockResolvedValue({
      session_id: 'sess-123',
      candidate_url: '/candidate/technical-coding#token=tok-75',
      candidate_token: 'tok-75',
      expires_at: '2026-11-27T15:30:00+00:00',
      status: 'ACTIVE',
      message: 'OK',
    });
    vi.mocked(copilotApi.revokeCandidateLink).mockResolvedValue({
      session_id: 'sess-123',
      status: 'REVOKED',
      message: 'Revoked',
    });

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Resume Round/i })).toBeInTheDocument();
      expect(screen.getByText(/raw URL is hidden after navigation/i)).toBeInTheDocument();
    });

    // Distinguish Query vs Coding badge
    expect(screen.getByText('Query')).toBeInTheDocument();
    expect(screen.getByText('Coding')).toBeInTheDocument();

    // Regenerate -> displays URL & copies
    fireEvent.click(screen.getByTestId('interviewer-generate-link-btn'));
    await waitFor(() => {
      expect(copilotApi.generateCandidateLink).toHaveBeenCalledWith('sess-123', 75);
      expect(screen.getByTestId('interviewer-candidate-link-input')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('interviewer-copy-link-btn'));
    expect(navigator.clipboard.writeText).toHaveBeenCalled();

    // Revoke
    fireEvent.click(screen.getByTestId('interviewer-revoke-link-btn'));
    await waitFor(() => {
      expect(copilotApi.revokeCandidateLink).toHaveBeenCalledWith('sess-123');
      expect(screen.getByTestId('interviewer-link-status-badge')).toHaveTextContent('REVOKED');
    });
  });

  it('allows interviewer to add custom topic with Custom badge while preserving JD topics', async () => {
    vi.mocked(copilotApi.getTechnicalCodingSession).mockResolvedValue({
      session_id: 'sess-123',
      technical_coding_enabled: true,
      status: 'IN_PROGRESS',
      session: {
        id: 'tech-1',
        copilot_session_id: 'sess-123',
        status: 'IN_PROGRESS',
        configuration: {
          enabled: true,
          jd_derived: true,
          topics: ['python'],
          jd_topics: ['python'],
          languages: ['python'],
          query_languages: [],
          topic_details: [
            {
              id: 'python',
              label: 'Python',
              category: 'programming_language',
              source: 'jd_derived',
              execution_capability: { runtime_supported: true, execution_mode: 'run_and_submit' },
            },
          ],
        },
      },
    });
    vi.mocked(copilotApi.addTechnicalCodingTopic).mockResolvedValue({
      topic: {
        id: 'system_design',
        label: 'System Design',
        category: 'system_api_design',
        source: 'interviewer_added',
        response_format: 'text_or_code',
        editor_language: null,
        execution_capability: { runtime_supported: false, execution_mode: 'submit_only' },
      },
      configuration: {
        enabled: true,
        jd_derived: true,
        topics: ['python', 'system_design'],
        jd_topics: ['python'],
        languages: ['python'],
        query_languages: [],
        topic_details: [
          {
            id: 'python',
            label: 'Python',
            category: 'programming_language',
            source: 'jd_derived',
            execution_capability: { runtime_supported: true, execution_mode: 'run_and_submit' },
          },
          {
            id: 'system_design',
            label: 'System Design',
            category: 'system_api_design',
            source: 'interviewer_added',
            response_format: 'text_or_code',
            editor_language: null,
            execution_capability: { runtime_supported: false, execution_mode: 'submit_only' },
          },
        ],
      },
    });

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);
    await waitFor(() => expect(screen.getByTestId('topic-source-python')).toHaveTextContent('JD'));

    fireEvent.change(screen.getByTestId('add-topic-input'), { target: { value: 'System Design' } });
    fireEvent.click(screen.getByTestId('add-topic-btn'));

    await waitFor(() => {
      expect(copilotApi.addTechnicalCodingTopic).toHaveBeenCalledWith('sess-123', { topic: 'System Design' });
      expect(screen.getByTestId('topic-source-system_design')).toHaveTextContent('Custom');
      expect(screen.getByTestId('topic-checkbox-system_design')).toBeChecked();
      expect(screen.getByTestId('topic-source-python')).toHaveTextContent('JD');
    });
  });

  it('12. Cancelling Publish Question modal closes dialog without calling API', async () => {
    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByText('Valid Palindrome')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /^Publish$/i }));
    expect(screen.getByTestId('interviewer-confirm-dialog')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('interviewer-confirm-dialog-cancel-btn'));
    expect(screen.queryByTestId('interviewer-confirm-dialog')).not.toBeInTheDocument();
    expect(copilotApi.publishTechnicalQuestion).not.toHaveBeenCalled();
  });

  it('13. End Coding Round modal requires confirmation and calls END lifecycle action', async () => {
    vi.mocked(copilotApi.controlTechnicalCodingRound).mockResolvedValue({
      session_id: 'sess-123',
      status: 'ENDED',
      action: 'END',
    });

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByText('Two Sum')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /End Round/i }));

    const dialog = screen.getByTestId('interviewer-confirm-dialog');
    expect(dialog).toHaveTextContent('End Technical Coding Round?');
    expect(copilotApi.controlTechnicalCodingRound).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('interviewer-confirm-dialog-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.controlTechnicalCodingRound).toHaveBeenCalledWith('sess-123', 'END');
    });
  });

  it('14. Delete Question modal targets the clicked question and keeps dialog open on error', async () => {
    vi.mocked(copilotApi.deleteTechnicalQuestion).mockRejectedValueOnce(new Error('Delete failed'));

    render(<TechnicalCodingInterviewerPanel sessionId="sess-123" />);

    await waitFor(() => {
      expect(screen.getByText('Two Sum')).toBeInTheDocument();
    });

    const deleteButtons = screen.getAllByTitle('Delete draft question');
    fireEvent.click(deleteButtons[0]);

    const dialog = screen.getByTestId('interviewer-confirm-dialog');
    expect(dialog).toHaveTextContent('Delete Question?');
    expect(dialog).toHaveTextContent('Are you sure you want to delete this question?');

    fireEvent.click(screen.getByTestId('interviewer-confirm-dialog-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.deleteTechnicalQuestion).toHaveBeenCalledWith('sess-123', 'q-1');
      expect(screen.getByTestId('interviewer-confirm-dialog-error')).toHaveTextContent('Delete failed');
    });
    expect(screen.getByTestId('interviewer-confirm-dialog')).toBeInTheDocument();
  });
});
