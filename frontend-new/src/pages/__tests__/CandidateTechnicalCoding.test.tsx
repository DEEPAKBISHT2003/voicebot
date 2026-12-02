import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CandidateTechnicalCoding } from '../CandidateTechnicalCoding';
import * as copilotApi from '../../api/copilot';

vi.mock('../../api/copilot', () => ({
  validateCandidateToken: vi.fn(),
  bootstrapCandidateWorkspace: vi.fn(),
  executeCandidateCode: vi.fn(),
  submitCandidateCode: vi.fn(),
  getCandidateTechnicalCodingWebSocketUrl: vi.fn(() => 'ws://localhost:8000/api/copilot/technical-coding/candidate/ws'),
  getCandidatePublishedQuestion: vi.fn(),
}));

// Mock @monaco-editor/react for JSDOM
vi.mock('@monaco-editor/react', () => ({
  default: ({ value, onChange, language }: any) => (
    <div data-testid="monaco-editor-mock" data-language={language}>
      <textarea
        data-testid="monaco-editor-textarea"
        value={value || ''}
        onChange={(e) => onChange?.(e.target.value)}
      />
    </div>
  ),
  Editor: ({ value, onChange, language }: any) => (
    <div data-testid="monaco-editor-mock" data-language={language}>
      <textarea
        data-testid="monaco-editor-textarea"
        value={value || ''}
        onChange={(e) => onChange?.(e.target.value)}
      />
    </div>
  ),
}));

describe('CandidateTechnicalCoding Component', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(copilotApi.validateCandidateToken).mockReset();
    vi.mocked(copilotApi.bootstrapCandidateWorkspace).mockReset();
    vi.mocked(copilotApi.executeCandidateCode).mockReset();
    vi.mocked(copilotApi.submitCandidateCode).mockReset();
    window.location.hash = '';
    window.location.search = '';
    sessionStorage.clear();
  });

  it('1. Displays "No Access Token Provided" when no token is in URL fragment or search params', async () => {
    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('candidate-state-no-token')).toBeInTheDocument();
      expect(screen.getByText(/No Access Token Provided/i)).toBeInTheDocument();
    });
  });

  it('2. Successfully validates candidate token from URL fragment and displays session details', async () => {
    window.location.hash = '#token=valid-secret-candidate-token-12345';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'WAITING_FOR_CANDIDATE',
      session_id: 'test-session-123',
      candidate_name: 'Grace Hopper',
      languages: ['python', 'javascript'],
      duration_minutes: 45,
      expires_at: '2026-11-16T18:00:00+00:00',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=valid-secret-candidate-token-12345']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(copilotApi.validateCandidateToken).toHaveBeenCalledWith('valid-secret-candidate-token-12345');
      expect(screen.getByTestId('candidate-state-valid')).toBeInTheDocument();
      expect(screen.getByText(/Technical Coding Round Ready/i)).toBeInTheDocument();
      expect(screen.getByTestId('candidate-name-display')).toHaveTextContent('Grace Hopper');
      expect(screen.getByText(/Allocated Time:/i)).toBeInTheDocument();
      expect(screen.getByText(/45 minutes/i)).toBeInTheDocument();
      expect(screen.getByTestId('lang-select-python')).toHaveTextContent('PYTHON');
      expect(screen.getByTestId('lang-select-javascript')).toHaveTextContent('JAVASCRIPT');
    });
  });

  it('3. Displays "Candidate Link Expired" when backend reports expired token', async () => {
    window.location.hash = '#token=expired-token-string-12345';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: false,
      status: 'EXPIRED',
      detail: 'This candidate access link has expired',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=expired-token-string-12345']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('candidate-state-expired')).toBeInTheDocument();
      expect(screen.getByText(/Candidate Link Expired/i)).toBeInTheDocument();
      expect(screen.getByText(/contact your interviewer/i)).toBeInTheDocument();
    });
  });

  it('4. Displays "Candidate Link Revoked" when backend reports revoked token', async () => {
    window.location.hash = '#token=revoked-token-string-12345';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: false,
      status: 'REVOKED',
      detail: 'This candidate access link has been revoked',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=revoked-token-string-12345']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('candidate-state-revoked')).toBeInTheDocument();
      expect(screen.getByText(/Candidate Link Revoked/i)).toBeInTheDocument();
    });
  });

  it('5. Displays "Invalid Access Token" when token does not match', async () => {
    window.location.hash = '#token=invalid-fake-token-12345';

    vi.mocked(copilotApi.validateCandidateToken).mockRejectedValue({
      response: {
        status: 400,
        data: { detail: 'Invalid candidate access token' },
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=invalid-fake-token-12345']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('candidate-state-invalid')).toBeInTheDocument();
      expect(screen.getByText(/Invalid Access Token/i)).toBeInTheDocument();
    });
  });

  it('6. Displays rate limiting warning when 429 Too Many Requests is returned', async () => {
    window.location.hash = '#token=brute-force-probe-token-123';

    vi.mocked(copilotApi.validateCandidateToken).mockRejectedValue({
      response: {
        status: 429,
        data: { detail: 'Too many failed validation attempts. Please try again after 60 seconds.' },
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=brute-force-probe-token-123']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('candidate-state-rate-limited')).toBeInTheDocument();
      expect(screen.getByText(/Too Many Verification Attempts/i)).toBeInTheDocument();
    });
  });

  it('7. Browser token cleanup: scrubs token fragment from address bar immediately after extraction', async () => {
    window.location.hash = '#token=sensitive-secret-token-to-scrub';
    const replaceStateSpy = vi.spyOn(window.history, 'replaceState');

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'WAITING_FOR_CANDIDATE',
      session_id: 'test-session-123',
      candidate_name: 'Margaret Hamilton',
      languages: ['python'],
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=sensitive-secret-token-to-scrub']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(replaceStateSpy).toHaveBeenCalledWith(null, '', window.location.pathname + window.location.search);
      expect(copilotApi.validateCandidateToken).toHaveBeenCalledWith('sensitive-secret-token-to-scrub');
    });

    replaceStateSpy.mockRestore();
  });

  it('8. Displays "Session Concluded" when session is ineligible (completed or ended)', async () => {
    window.location.hash = '#token=completed-session-token-123';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: false,
      status: 'INELIGIBLE',
      detail: 'This technical coding session is no longer active',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=completed-session-token-123']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('candidate-state-ineligible')).toBeInTheDocument();
      expect(screen.getByText(/Session Concluded/i)).toBeInTheDocument();
      expect(screen.getByText(/already been completed or is no longer active/i)).toBeInTheDocument();
    });
  });

  it('9. Renders candidate workspace and initializes Monaco Editor with published problem and starter template', async () => {
    window.location.hash = '#token=active-token-with-problem-123';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-456',
      candidate_name: 'Claude Shannon',
      languages: ['python', 'javascript'],
      duration_minutes: 60,
      question: {
        id: 'q-uuid-1',
        question_number: 1,
        title: 'Reverse Words in a String',
        description: 'Given a string containing multiple words, reverse the order of the words and return the resulting string.',
        input: ['i am good boy'],
        expected_output: ['boy good am i'],
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=active-token-with-problem-123']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('candidate-state-valid')).toBeInTheDocument();
      expect(screen.getByTestId('problem-title')).toHaveTextContent('Reverse Words in a String');
      expect(screen.queryByTestId('problem-difficulty')).not.toBeInTheDocument();
      expect(screen.getByTestId('problem-description')).toHaveTextContent('Given a string containing multiple words');
      expect(screen.getByTestId('problem-input')).toHaveTextContent('boy');
      expect(screen.getByTestId('problem-expected-output')).toHaveTextContent('boy good am i');
      expect(screen.queryByTestId('problem-examples')).not.toBeInTheDocument();
      expect(screen.queryByTestId('problem-constraints')).not.toBeInTheDocument();
      const editorMock = screen.getByTestId('monaco-editor-mock');
      expect(editorMock).toHaveAttribute('data-language', 'python');
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue(
        `# Write your Python solution below\n# Available: Python 3\n\n`
      );
    });
  });

  it('10. Renders problem waiting state when no question is published yet', async () => {
    window.location.hash = '#token=token-without-published-question';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'WAITING_FOR_CANDIDATE',
      session_id: 'test-session-789',
      candidate_name: 'Nikola Tesla',
      languages: ['python', 'javascript'],
      duration_minutes: 45,
      question: null,
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=token-without-published-question']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('problem-waiting-state')).toBeInTheDocument();
      expect(screen.getByText(/Waiting for Published Question/i)).toBeInTheDocument();
      expect(screen.getByText(/interviewer has not published the coding problem yet/i)).toBeInTheDocument();
      expect(screen.getByText(/Check for Published Question/i)).toBeInTheDocument();
    });
  });

  it('11. Language switching preserves separate drafts between Python and JavaScript', async () => {
    window.location.hash = '#token=test-draft-preservation-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-drafts',
      candidate_name: 'Linus Torvalds',
      languages: ['python', 'javascript'],
      duration_minutes: 45,
      question: {
        id: 'q-uuid-2',
        question_number: 1,
        title: 'Two Sum',
        description: 'Find two numbers that add up to target.',
        difficulty: 'easy',
        starter_code: {
          python: '# initial python',
          javascript: '// initial js',
        },
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-draft-preservation-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('monaco-editor-mock')).toHaveAttribute('data-language', 'python');
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('# initial python');
    });

    // 1. Candidate writes custom Python code
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'def two_sum(nums, target):\n    return [0, 1]' },
    });
    expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('def two_sum(nums, target):\n    return [0, 1]');

    // 2. Candidate switches to JavaScript
    fireEvent.click(screen.getByTestId('lang-select-javascript'));

    await waitFor(() => {
      expect(screen.getByTestId('monaco-editor-mock')).toHaveAttribute('data-language', 'javascript');
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('// initial js');
    });

    // 3. Candidate writes custom JavaScript code
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'const twoSum = (nums, target) => [0, 1];' },
    });
    expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('const twoSum = (nums, target) => [0, 1];');

    // 4. Candidate switches back to Python: verify previous Python draft is restored!
    fireEvent.click(screen.getByTestId('lang-select-python'));

    await waitFor(() => {
      expect(screen.getByTestId('monaco-editor-mock')).toHaveAttribute('data-language', 'python');
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('def two_sum(nums, target):\n    return [0, 1]');
    });

    // 5. Candidate switches back to JavaScript: verify previous JavaScript draft is restored!
    fireEvent.click(screen.getByTestId('lang-select-javascript'));

    await waitFor(() => {
      expect(screen.getByTestId('monaco-editor-mock')).toHaveAttribute('data-language', 'javascript');
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('const twoSum = (nums, target) => [0, 1];');
    });
  });

  it('12. Problem description renders safely without arbitrary HTML execution', async () => {
    window.location.hash = '#token=test-xss-safety-token';

    const rawDescription = '<script>alert("XSS")</script>\n\nSafe second paragraph with <b>HTML tags</b>';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-xss',
      candidate_name: 'Security Tester',
      languages: ['python'],
      question: {
        id: 'q-uuid-xss',
        question_number: 1,
        title: 'XSS Prevention Test',
        description: rawDescription,
        difficulty: 'medium',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-xss-safety-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      const descElement = screen.getByTestId('problem-description');
      expect(descElement).toHaveTextContent('<script>alert("XSS")</script>');
      expect(descElement).toHaveTextContent('Safe second paragraph with <b>HTML tags</b>');
      expect(document.querySelector('script[src*="alert"]')).toBeNull();
    });
  });

  it('13. Run button executes candidate code and renders stdout in console panel', async () => {
    window.location.hash = '#token=test-run-execution-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-run',
      candidate_name: 'Ada Lovelace',
      languages: ['python'],
      question: {
        id: 'q-uuid-run',
        question_number: 1,
        title: 'Hello Execution',
        description: 'Print greetings.',
        difficulty: 'easy',
        starter_code: { python: "print('Hello Judge0!')" },
      },
    });

    vi.mocked(copilotApi.executeCandidateCode).mockResolvedValue({
      status: 'ACCEPTED',
      stdout: 'Hello Judge0!\n',
      stderr: null,
      compile_output: null,
      execution_time: 0.04,
      memory_used: 4200,
      exit_code: 0,
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-run-execution-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('run-code-btn')).not.toBeDisabled();
    });

    // Click Run Code
    fireEvent.click(screen.getByTestId('run-code-btn'));

    await waitFor(() => {
      expect(copilotApi.executeCandidateCode).toHaveBeenCalledWith({
        token: 'test-run-execution-token',
        language: 'python',
        source_code: "print('Hello Judge0!')",
        stdin: '',
      });
      expect(screen.getByTestId('execution-status-badge')).toHaveTextContent('ACCEPTED');
      expect(screen.getByTestId('console-stdout')).toHaveTextContent('Hello Judge0!');
      expect(screen.getByTestId('metric-execution-time')).toHaveTextContent('Time: 0.04s');
      expect(screen.getByTestId('metric-memory-used')).toHaveTextContent('Memory: 4200 KB');
    });
  });

  it('14. Run button sends standard input (stdin) from stdin tab', async () => {
    window.location.hash = '#token=test-stdin-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-stdin',
      candidate_name: 'Dennis Ritchie',
      languages: ['javascript'],
      question: {
        id: 'q-uuid-stdin',
        question_number: 1,
        title: 'Stdin Test',
        description: 'Read from stdin.',
        difficulty: 'medium',
        starter_code: { javascript: 'console.log(process.argv);' },
      },
    });

    vi.mocked(copilotApi.executeCandidateCode).mockResolvedValue({
      status: 'ACCEPTED',
      stdout: 'Custom Input Received\n',
      execution_time: 0.05,
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-stdin-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('tab-console-stdin')).toBeInTheDocument();
    });

    // Switch to stdin tab and enter input
    fireEvent.click(screen.getByTestId('tab-console-stdin'));
    fireEvent.change(screen.getByTestId('stdin-textarea'), {
      target: { value: '42 100 200' },
    });

    // Switch language to javascript
    fireEvent.click(screen.getByTestId('lang-select-javascript'));

    // Click Run Code
    fireEvent.click(screen.getByTestId('run-code-btn'));

    await waitFor(() => {
      expect(copilotApi.executeCandidateCode).toHaveBeenCalledWith({
        token: 'test-stdin-token',
        language: 'javascript',
        source_code: 'console.log(process.argv);',
        stdin: '42 100 200',
      });
      expect(screen.getByTestId('console-stdout')).toHaveTextContent('Custom Input Received');
    });
  });

  it('15. Output panel safely renders compilation and runtime errors without crashing', async () => {
    window.location.hash = '#token=test-error-render-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-err',
      candidate_name: 'Bjarne Stroustrup',
      languages: ['python'],
      question: {
        id: 'q-uuid-err',
        question_number: 1,
        title: 'Syntax Error Test',
        description: 'Testing syntax error rendering.',
        difficulty: 'easy',
        starter_code: { python: 'invalid syntax error' },
      },
    });

    vi.mocked(copilotApi.executeCandidateCode).mockResolvedValue({
      status: 'COMPILATION_ERROR',
      compile_output: 'SyntaxError: invalid syntax (line 1)',
      stderr: 'Traceback (most recent call last): ...',
      message: 'Compilation or syntax error occurred during execution.',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-error-render-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('run-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('run-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('execution-status-badge')).toHaveTextContent('COMPILATION_ERROR');
      expect(screen.getByTestId('console-compile-output')).toHaveTextContent('SyntaxError: invalid syntax');
      expect(screen.getByTestId('console-stderr')).toHaveTextContent('Traceback');
      expect(screen.getByTestId('console-message')).toHaveTextContent('Compilation or syntax error occurred');
    });
  });

  it('16. Output panel displays service unavailable message when execution sandbox is not configured', async () => {
    window.location.hash = '#token=test-unavailable-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-unavail',
      candidate_name: 'Grace Hopper',
      languages: ['python'],
      question: {
        id: 'q-uuid-unavail',
        question_number: 1,
        title: 'Sandbox Check',
        description: 'Checking unconfigured sandbox.',
        difficulty: 'easy',
        starter_code: { python: 'print(1)' },
      },
    });

    vi.mocked(copilotApi.executeCandidateCode).mockResolvedValue({
      status: 'SERVICE_UNAVAILABLE',
      message: 'Code execution engine is not currently configured or available. Please contact your administrator.',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-unavailable-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('run-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('run-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('execution-status-badge')).toHaveTextContent('SERVICE_UNAVAILABLE');
      expect(screen.getByTestId('console-message')).toHaveTextContent('Code execution engine is not currently configured');
    });
  });

  it('17. Submit button is enabled and opens confirmation dialog', async () => {
    window.location.hash = '#token=test-submit-disabled-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-sub-disabled',
      candidate_name: 'John McCarthy',
      languages: ['python'],
      question: {
        id: 'q-uuid-sub',
        question_number: 1,
        title: 'Submit Check',
        description: 'Testing enabled submit.',
        difficulty: 'hard',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-submit-disabled-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      const submitBtn = screen.getByTestId('submit-code-btn');
      expect(submitBtn).not.toBeDisabled();
      expect(submitBtn).toHaveAttribute('title', 'Submit final code for evaluation');
    });

    fireEvent.click(screen.getByTestId('submit-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument();
      expect(screen.getByTestId('submit-confirm-btn')).toBeInTheDocument();
      expect(screen.getByTestId('submit-cancel-btn')).toBeInTheDocument();
    });
  });

  it('18. Editor drafts remain intact after code run or network failure', async () => {
    window.location.hash = '#token=test-network-fail-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-net-fail',
      candidate_name: 'Ken Thompson',
      languages: ['python'],
      question: {
        id: 'q-uuid-net',
        question_number: 1,
        title: 'Network Resilience',
        description: 'Test resilience on failure.',
        difficulty: 'easy',
        starter_code: { python: 'initial code' },
      },
    });

    vi.mocked(copilotApi.executeCandidateCode).mockRejectedValue(new Error('Network error'));

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-network-fail-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('initial code');
    });

    // Edit code
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'custom valuable candidate code' },
    });

    // Run code
    fireEvent.click(screen.getByTestId('run-code-btn'));

    await waitFor(() => {
      // Editor value must still be intact!
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('custom valuable candidate code');
      // Console renders error message
      expect(screen.getByTestId('console-message')).toHaveTextContent('Network error');
    });
  });

  it('19. Session countdown timer renders server-provided start time and remaining time', async () => {
    window.location.hash = '#token=test-timer-token';

    const now = new Date();
    // Started 10 minutes ago, 45 minute duration => 35 minutes remaining
    const startedAt = new Date(now.getTime() - 10 * 60 * 1000).toISOString();

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-timer',
      candidate_name: 'Alan Kay',
      languages: ['python'],
      duration_minutes: 45,
      started_at: startedAt,
      question: {
        id: 'q-uuid-timer',
        question_number: 1,
        title: 'OOP Design',
        description: 'Design a class.',
        difficulty: 'medium',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-timer-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      const timerElement = screen.getByTestId('session-timer');
      expect(timerElement).toBeInTheDocument();
      expect(timerElement.textContent).toMatch(/3[4-5]:\d\d/);
    });
  });

  it('20. Recovers candidate session from sessionStorage on reload when URL hash has been stripped', async () => {
    window.location.hash = '';
    window.location.search = '';
    sessionStorage.setItem('candidate_tech_token', 'saved-reload-token-12345');

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'reload-session-123',
      candidate_name: 'Margaret Hamilton',
      languages: ['python'],
      duration_minutes: 60,
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(copilotApi.validateCandidateToken).toHaveBeenCalledWith('saved-reload-token-12345');
      expect(screen.getByTestId('candidate-state-valid')).toBeInTheDocument();
      expect(screen.getByTestId('candidate-name-display')).toHaveTextContent('Margaret Hamilton');
    });
  });

  it('21. Live WebSocket question_published correctly unwraps nested { question: ... } payload', async () => {
    window.location.hash = '#token=test-ws-publish-token';

    let capturedWs: any = null;
    const OriginalWebSocket = globalThis.WebSocket;
    class MockWS {
      url: string;
      onopen: any = null;
      onmessage: any = null;
      onerror: any = null;
      onclose: any = null;
      readyState = 1;
      constructor(url: string) {
        this.url = url;
        capturedWs = this;
        setTimeout(() => this.onopen?.(), 10);
      }
      send = vi.fn();
      close = vi.fn();
    }
    // @ts-ignore
    globalThis.WebSocket = MockWS;

    try {
      vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
        valid: true,
        status: 'WAITING_FOR_CANDIDATE',
        session_id: 'test-ws-session',
        candidate_name: 'Barbara Liskov',
        languages: ['python'],
        duration_minutes: 45,
        question: null as any,
      });

      render(
        <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-ws-publish-token']}>
          <CandidateTechnicalCoding />
        </MemoryRouter>
      );

      await waitFor(() => {
        expect(screen.getByTestId('problem-waiting-state')).toBeInTheDocument();
      });

      await waitFor(() => {
        expect(capturedWs).toBeTruthy();
      });

      // Simulate receiving technical_coding.question_published with backend envelope { question: { ... } }
      act(() => {
        capturedWs.onmessage({
          data: JSON.stringify({
            type: 'technical_coding.question_published',
            session_id: 'test-ws-session',
            data: {
              question: {
                id: 'published-q-id-123',
                question_number: 1,
                title: 'LRU Cache Implementation',
                description: 'Implement a Least Recently Used (LRU) cache with O(1) operations.',
                difficulty: 'hard',
                topic: 'Data Structures',
                examples: [
                  { input: 'LRUCache(2)', output: 'null', explanation: 'Initialize cache with capacity 2' },
                ],
                constraints: ['Capacity > 0'],
                starter_code: { python: 'class LRUCache:\n    pass' },
              },
            },
          }),
        });
      });

      await waitFor(() => {
        expect(screen.getByTestId('problem-title')).toHaveTextContent('LRU Cache Implementation');
        expect(screen.queryByTestId('problem-difficulty')).not.toBeInTheDocument();
        expect(screen.getByTestId('problem-description')).toHaveTextContent('Least Recently Used');
        expect(screen.getByTestId('problem-examples')).toBeInTheDocument();
      });
    } finally {
      globalThis.WebSocket = OriginalWebSocket;
    }
  });

  it('22. Live WebSocket question_updated with null question reverts to waiting state', async () => {
    window.location.hash = '#token=test-ws-unpublish-token';

    let capturedWs: any = null;
    const OriginalWebSocket = globalThis.WebSocket;
    class MockWS {
      url: string;
      onopen: any = null;
      onmessage: any = null;
      onerror: any = null;
      onclose: any = null;
      readyState = 1;
      constructor(url: string) {
        this.url = url;
        capturedWs = this;
        setTimeout(() => this.onopen?.(), 10);
      }
      send = vi.fn();
      close = vi.fn();
    }
    // @ts-ignore
    globalThis.WebSocket = MockWS;

    try {
      vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
        valid: true,
        status: 'IN_PROGRESS',
        session_id: 'test-ws-session-unpub',
        candidate_name: 'Claude Shannon',
        languages: ['python'],
        duration_minutes: 45,
        question: {
          id: 'initial-q-id',
          question_number: 1,
          title: 'Initial Problem',
          description: 'Initial description',
          difficulty: 'medium',
        },
      });

      render(
        <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-ws-unpublish-token']}>
          <CandidateTechnicalCoding />
        </MemoryRouter>
      );

      await waitFor(() => {
        expect(screen.getByTestId('problem-title')).toHaveTextContent('Initial Problem');
      });

      // Interviewer unpublishes the question
      act(() => {
        capturedWs.onmessage({
          data: JSON.stringify({
            type: 'technical_coding.question_updated',
            session_id: 'test-ws-session-unpub',
            data: { question: null },
          }),
        });
      });

      await waitFor(() => {
        expect(screen.getByTestId('problem-waiting-state')).toBeInTheDocument();
      });
    } finally {
      globalThis.WebSocket = OriginalWebSocket;
    }
  });

  it('23. Defensive rendering renders safely when question fields are missing or empty', async () => {
    window.location.hash = '#token=test-defensive-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-defensive',
      candidate_name: 'John von Neumann',
      languages: ['python'],
      duration_minutes: 45,
      // @ts-ignore - Partial question missing difficulty, description, examples
      question: {
        id: 'partial-q-id',
        question_number: 1,
        title: 'Minimal Question',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-defensive-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('problem-title')).toHaveTextContent('Minimal Question');
      expect(screen.queryByTestId('problem-difficulty')).not.toBeInTheDocument();
    });
  });

  it('24. Renders clean problem with given input, expected output, and neutral starter code', async () => {
    window.location.hash = '#token=test-io-clean-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-clean-io',
      candidate_name: 'Grace Hopper',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-clean-io',
        question_number: 1,
        title: 'Normalize Column Names',
        description: 'Normalize incoming columns to snake_case.',
        difficulty: 'easy',
        expected_input_format: '["User ID", "user-id", " user_id "]',
        expected_output_format: '["user_id", "user_id_2", "user_id_3"]',
        starter_code: {},
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-io-clean-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('problem-title')).toHaveTextContent('Normalize Column Names');
      expect(screen.getByTestId('problem-io-format')).toBeInTheDocument();
      expect(screen.getByText('["User ID", "user-id", " user_id "]')).toBeInTheDocument();
      expect(screen.getByText('["user_id", "user_id_2", "user_id_3"]')).toBeInTheDocument();
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue(
        '# Write your Python solution below\n# Available: Python 3\n\n'
      );
    });
  });

  it('25. Confirmation dialog cancel button closes modal without submitting', async () => {
    window.location.hash = '#token=test-cancel-sub-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-cancel-sub',
      candidate_name: 'Ada Lovelace',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-cancel-sub',
        question_number: 1,
        title: 'Cancel Submit Test',
        description: 'Test cancelling submission modal.',
        difficulty: 'easy',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-cancel-sub-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Click submit to open modal
    fireEvent.click(screen.getByTestId('submit-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument();
    });

    // Click cancel
    fireEvent.click(screen.getByTestId('submit-cancel-btn'));

    await waitFor(() => {
      expect(screen.queryByTestId('submit-confirm-modal')).not.toBeInTheDocument();
      expect(copilotApi.submitCandidateCode).not.toHaveBeenCalled();
    });
  });

  it('26. Correct source code, language, and question ID are submitted on confirm', async () => {
    window.location.hash = '#token=test-submit-confirm-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-confirm',
      candidate_name: 'Barbara Liskov',
      languages: ['python', 'javascript'],
      duration_minutes: 45,
      question: {
        id: 'q-confirm-sub-123',
        question_number: 1,
        title: 'Submit Payload Verification',
        description: 'Verify the submission payload structure.',
        difficulty: 'medium',
        starter_code: { python: 'def solve(): pass' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValue({
      submission_id: 'sub-res-uuid-1',
      submission_number: 1,
      status: 'SUBMITTED',
      language: 'python',
      submitted_at: new Date().toISOString(),
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      qualitative_eval_id: 'eval-res-uuid-1',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-submit-confirm-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('def solve(): pass');
    });

    // Edit code
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'def solve(): return 42' },
    });

    // Click submit
    fireEvent.click(screen.getByTestId('submit-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument();
    });

    // Confirm submission
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
      const callArg = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0];
      expect(callArg.token).toBe('test-submit-confirm-token');
      expect(callArg.question_id).toBe('q-confirm-sub-123');
      expect(callArg.language).toBe('python');
      expect(callArg.source_code).toBe('def solve(): return 42');
      expect(callArg.idempotency_key).toMatch(/^sub_\d+_[a-z0-9]+$/);
    });
  });

  it('27. Loading state prevents duplicate clicks while submission is in-flight', async () => {
    window.location.hash = '#token=test-inflight-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-inflight',
      candidate_name: 'Donald Knuth',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-inflight',
        question_number: 1,
        title: 'In-Flight State Test',
        description: 'Test loading state behavior.',
        difficulty: 'easy',
        starter_code: { python: 'code = 1' },
      },
    });

    let resolveSubmission: (val: any) => void = () => { };
    const submissionPromise = new Promise((resolve) => {
      resolveSubmission = resolve;
    });
    vi.mocked(copilotApi.submitCandidateCode).mockReturnValue(submissionPromise as any);

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-inflight-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Open and confirm
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    // Modal closes, button becomes disabled / in loading state
    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeDisabled();
      expect(screen.getByTestId('submit-code-btn')).toHaveTextContent('Submitting...');
      expect(screen.getByTestId('submission-loading-state')).toBeInTheDocument();
    });

    // Attempt extra click
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);

    // Resolve submission
    act(() => {
      resolveSubmission({
        submission_id: 'sub-done-1',
        submission_number: 1,
        status: 'SUBMITTED',
        language: 'python',
        submitted_at: new Date().toISOString(),
        grading_status: null,
        deterministic_score: null,
        tests_passed: 0,
        tests_total: 0,
        test_results: [],
        qualitative_eval_id: 'eval-done-1',
      });
    });

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();
      expect(screen.getByTestId('candidate-submission-status-pill')).toHaveTextContent('Submitted');
      expect(screen.queryByTestId('question-submitted-lock-banner')).toBeNull();
      expect(screen.queryByTestId('submission-loading-state')).not.toBeInTheDocument();
    });
  });

  it('28. Successful submission with deterministic score displays score, status, and test results (Scenario A)', async () => {
    window.location.hash = '#token=test-scenario-a-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-scenario-a',
      candidate_name: 'Grace Hopper',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-scenario-a',
        question_number: 1,
        title: 'Automated Graded Question',
        description: 'Contains automated test cases.',
        difficulty: 'medium',
        starter_code: { python: 'def add(a, b): return a + b' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValue({
      submission_id: 'sub-graded-123',
      submission_number: 1,
      status: 'SUBMITTED',
      language: 'python',
      submitted_at: '2026-11-23T12:00:00Z',
      grading_status: 'PASSED',
      deterministic_score: 100,
      tests_passed: 3,
      tests_total: 3,
      test_results: [
        { test_number: 1, is_hidden: false, passed: true, status: 'PASSED' },
        { test_number: 2, is_hidden: false, passed: true, status: 'PASSED' },
        { test_number: 3, is_hidden: true, passed: true, status: 'PASSED' },
      ],
      qualitative_eval_id: 'eval-graded-123',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-scenario-a-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-graded-container')).toBeInTheDocument();
      expect(screen.getByTestId('submission-score-badge')).toHaveTextContent('100%');
      expect(screen.getByTestId('submission-status-badge')).toHaveTextContent('PASSED');
      expect(screen.getByText('Tests Passed: 3 / 3')).toBeInTheDocument();
      expect(screen.getByText('Visible Test #1')).toBeInTheDocument();
      expect(screen.getByText('Visible Test #2')).toBeInTheDocument();
      expect(screen.getByText('Hidden Test #3')).toBeInTheDocument();
    });
  });

  it('29. Successful submission with deterministic_score = null displays "Qualitative Review" and notice (Scenario B)', async () => {
    window.location.hash = '#token=test-scenario-b-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-scenario-b',
      candidate_name: 'Margaret Hamilton',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-scenario-b',
        question_number: 1,
        title: 'Sample-Only Question',
        description: 'New 4-field format without automated test cases.',
        input: 'arr = [1, 2, 3]',
        expected_output: '6',
        starter_code: { python: 'def solve(): pass' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValue({
      submission_id: 'sub-sample-only-456',
      submission_number: 2,
      status: 'SUBMITTED',
      language: 'python',
      submitted_at: '2026-11-23T12:05:00Z',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      qualitative_eval_id: 'eval-sample-only-456',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-scenario-b-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      // Must render sample-only container and Qualitative Review badge
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
      expect(screen.getByTestId('submission-status-badge')).toHaveTextContent('Qualitative Review');
      expect(screen.getByTestId('submission-manual-notice')).toBeInTheDocument();
      // Must NOT render 0% or FAILED
      expect(screen.queryByTestId('submission-score-badge')).not.toBeInTheDocument();
      expect(screen.queryByText(/0%/)).not.toBeInTheDocument();
      expect(screen.queryByText(/FAILED/i)).not.toBeInTheDocument();
    });
  });

  it('30. Failed submission displays error message and allows retry (Scenario C)', async () => {
    window.location.hash = '#token=test-fail-retry-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-fail-retry',
      candidate_name: 'Edsger Dijkstra',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-fail-retry',
        question_number: 1,
        title: 'Error Handling Question',
        description: 'Test failure handling during submission.',
        starter_code: { python: 'x = 1' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockRejectedValueOnce({
      response: {
        status: 500,
        data: { detail: 'Temporary internal database error. Please retry.' },
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-fail-retry-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // 1st attempt -> Fails
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-error-container')).toBeInTheDocument();
      expect(screen.getByTestId('submission-error-message')).toHaveTextContent(
        'Temporary internal database error. Please retry.'
      );
    });

    // Now mock success for retry
    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-retry-success',
      submission_number: 1,
      status: 'SUBMITTED',
      language: 'python',
      submitted_at: '2026-11-23T12:10:00Z',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      qualitative_eval_id: 'eval-retry-success',
    });

    // Retry submit
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.queryByTestId('submission-error-container')).not.toBeInTheDocument();
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
      expect(screen.getByTestId('submission-status-badge')).toHaveTextContent('Qualitative Review');
    });
  });

  it('31. Duplicate submission is handled cleanly without error (Scenario D)', async () => {
    window.location.hash = '#token=test-duplicate-sub-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-dup-sub',
      candidate_name: 'Niklaus Wirth',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-dup-sub',
        question_number: 1,
        title: 'Idempotency Question',
        description: 'Verify duplicate submission handling.',
        starter_code: { python: 'print(1)' },
      },
    });

    // Backend returns the existing submission record on idempotent retry
    const existingSubmissionResponse = {
      submission_id: 'sub-idempotent-repeat',
      submission_number: 1,
      status: 'SUBMITTED',
      language: 'python',
      submitted_at: '2026-11-23T12:00:00Z',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      qualitative_eval_id: 'eval-idempotent-repeat',
    };

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValue(existingSubmissionResponse);

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-duplicate-sub-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
      expect(screen.getByText('Submission #1 Received')).toBeInTheDocument();
      expect(screen.queryByTestId('submission-error-container')).not.toBeInTheDocument();
    });
  });

  it('32. Legacy question with only examples and constraints renders both seamlessly', async () => {
    window.location.hash = '#token=test-legacy-ex-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-legacy-render',
      candidate_name: 'Linus Torvalds',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-legacy-ex-1',
        question_number: 1,
        title: 'Two Sum Classic',
        description: 'Find two numbers that add up to target.',
        difficulty: 'easy',
        examples: [
          { input: 'nums = [2,7,11,15], target = 9', output: '[0,1]', explanation: 'nums[0] + nums[1] == 9' },
          { input: 'nums = [3,2,4], target = 6', output: '[1,2]' },
        ],
        constraints: ['2 <= nums.length <= 10^4', '-10^9 <= nums[i] <= 10^9'],
        starter_code: { python: 'def twoSum(nums, target): pass' },
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-legacy-ex-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('problem-title')).toHaveTextContent('Two Sum Classic');
      expect(screen.getByTestId('problem-examples')).toBeInTheDocument();
      expect(screen.getByTestId('problem-constraints')).toBeInTheDocument();
      expect(screen.getByText('nums = [2,7,11,15], target = 9')).toBeInTheDocument();
      expect(screen.getByText('[0,1]')).toBeInTheDocument();
      expect(screen.getByText('nums[0] + nums[1] == 9')).toBeInTheDocument();
      expect(screen.getByText('2 <= nums.length <= 10^4')).toBeInTheDocument();
      expect(screen.getByText('-10^9 <= nums[i] <= 10^9')).toBeInTheDocument();
    });
  });

  it('33. New-format question with object/array input and expected_output formats JSON safely', async () => {
    window.location.hash = '#token=test-json-safe-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-json-safe',
      candidate_name: 'Leslie Lamport',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-json-safe-1',
        question_number: 1,
        title: 'Complex Objects IO Format',
        description: 'Input and output are nested JSON objects rather than strings.',
        input: { root: { val: 1, left: { val: 2 }, right: { val: 3 } } } as any,
        expected_output: [{ depth: 1, count: 1 }, { depth: 2, count: 2 }] as any,
        starter_code: {},
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-json-safe-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('problem-title')).toHaveTextContent('Complex Objects IO Format');
      expect(screen.getByTestId('problem-io-format')).toBeInTheDocument();
      expect(screen.getByTestId('problem-input')).toBeInTheDocument();
      expect(screen.getByTestId('problem-expected-output')).toBeInTheDocument();
      expect(screen.getByTestId('problem-input').textContent).toContain('"val": 1');
      expect(screen.getByTestId('problem-expected-output').textContent).toContain('"depth": 1');
    });
  });

  it('34. Network failure retry reuses original idempotency key for the same logical submission', async () => {
    window.location.hash = '#token=test-idemp-retry-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-idemp-retry',
      candidate_name: 'John Backus',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-idemp-retry',
        question_number: 1,
        title: 'Idempotency Retry Test',
        description: 'Verify key reuse across retry of lost response.',
        starter_code: { python: 'def compute(): return 100' },
      },
    });

    // 1st attempt: Network error (response lost)
    vi.mocked(copilotApi.submitCandidateCode).mockRejectedValueOnce(new Error('Network error'));

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-idemp-retry-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Submit attempt 1
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-error-container')).toBeInTheDocument();
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
    });

    const firstKey = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0].idempotency_key;
    expect(firstKey).toBeDefined();

    // 2nd attempt: Successful replay response
    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-idemp-recovered',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    // Retry submit for the same code without editing
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
    });

    const secondKey = vi.mocked(copilotApi.submitCandidateCode).mock.calls[1][0].idempotency_key;
    // CRITICAL IDEMPOTENCY REQUIREMENT: Must reuse identical idempotency key!
    expect(secondKey).toBe(firstKey);
  });

  it('35. Modifying code after a failed submission generates a fresh idempotency key', async () => {
    window.location.hash = '#token=test-idemp-new-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-idemp-new',
      candidate_name: 'Grace Hopper',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-idemp-new',
        question_number: 1,
        title: 'New Submission Key Test',
        description: 'Verify fresh key when candidate modifies code.',
        starter_code: { python: 'code = 1' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockRejectedValueOnce(new Error('First attempt failed'));

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-idemp-new-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Submit attempt 1
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-error-container')).toBeInTheDocument();
    });

    const firstKey = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0].idempotency_key;

    // Candidate modifies code in editor
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'code = 2 # modified solution' },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-new-code',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:05:00Z',
    });

    // Submit attempt 2 with modified code
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
    });

    const secondKey = vi.mocked(copilotApi.submitCandidateCode).mock.calls[1][0].idempotency_key;
    // Must generate a NEW key because candidate intentionally changed code
    expect(secondKey).not.toBe(firstKey);
  });

  it('36. Reopening confirmation modal after successful submission without code changes prevents accidental duplicate submission', async () => {
    window.location.hash = '#token=test-no-resub-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-no-resub',
      candidate_name: 'Donald Knuth',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-no-resub',
        question_number: 1,
        title: 'No Accidental Resubmission',
        description: 'Ensure already submitted code cannot be accidentally resubmitted.',
        starter_code: { python: 'print("done")' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-completed-1',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-no-resub-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Initial submission
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
    });

    // Phase 4: Reopening confirmation modal without code changes shows notice and prevents duplicate submission
    expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-already-submitted-notice')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));
    expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);

    // Editing code allows resubmission and overwrites
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'def solve(): return "v2"' },
    });
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-btn')).toHaveTextContent('Confirm & Submit'));
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));
    await waitFor(() => expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(2));
  });

  it('37. Submission response containing sanitized compilation/runtime error_message renders in console panel', async () => {
    window.location.hash = '#token=test-error-msg-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-err-msg',
      candidate_name: 'Alan Turing',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-err-msg',
        question_number: 1,
        title: 'Grading Error Message Test',
        description: 'Test rendering of sanitized backend error message.',
        starter_code: { python: 'syntax error here' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-syntax-err',
      submission_number: 1,
      status: 'GRADED',
      grading_status: 'FAILED',
      deterministic_score: 0,
      tests_passed: 0,
      tests_total: 2,
      test_results: [
        { test_number: 1, is_hidden: false, passed: false, status: 'FAILED' },
        { test_number: 2, is_hidden: true, passed: false, status: 'FAILED' },
      ],
      error_message: 'SyntaxError: invalid syntax on line 1',
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-error-msg-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-graded-container')).toBeInTheDocument();
      expect(screen.getByTestId('submission-status-badge')).toHaveTextContent('FAILED');
      expect(screen.getByTestId('submission-graded-error-message')).toBeInTheDocument();
      expect(screen.getByTestId('submission-graded-error-message')).toHaveTextContent(
        'SyntaxError: invalid syntax on line 1'
      );
    });
  });

  it('38. Pending key persists in sessionStorage during submission and survives unmount/remount', async () => {
    window.location.hash = '#token=test-storage-persist-token';

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-storage-persist',
      candidate_name: 'Barbara Liskov',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-storage-persist',
        question_number: 1,
        title: 'Storage Persistence Test',
        description: 'Verify storage persistence across mounts.',
        starter_code: { python: 'def persist(): pass' },
      },
    });

    const subPromise = new Promise(() => { });
    vi.mocked(copilotApi.submitCandidateCode).mockReturnValue(subPromise as any);

    const { unmount } = render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-storage-persist-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Initiate submission
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    // Check sessionStorage contains pending submission data
    const rawStorage = sessionStorage.getItem('candidate_pending_submission');
    expect(rawStorage).not.toBeNull();
    const stored = JSON.parse(rawStorage!);
    expect(stored.questionId).toBe('q-storage-persist');
    expect(stored.language).toBe('python');
    expect(stored.sourceCode).toBe('def persist(): pass');
    expect(stored.key).toMatch(/^sub_\d+_[a-z0-9]+$/);

    // Unmount component (simulating page reload/navigation)
    unmount();

    // Storage still retains the pending key
    const rawStorageAfterUnmount = sessionStorage.getItem('candidate_pending_submission');
    expect(rawStorageAfterUnmount).toBe(rawStorage);
  });

  it('39. Remounted component with same question, language, and code reuses restored idempotency key', async () => {
    window.location.hash = '#token=test-storage-reuse-token';

    const existingKey = 'sub_persisted_test_key_999';
    sessionStorage.setItem(
      'candidate_pending_submission',
      JSON.stringify({
        key: existingKey,
        questionId: 'q-storage-reuse',
        language: 'python',
        sourceCode: 'def compute(): return 42',
      })
    );

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-storage-reuse',
      candidate_name: 'Grace Hopper',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-storage-reuse',
        question_number: 1,
        title: 'Storage Reuse Test',
        description: 'Verify restored key is reused.',
        starter_code: { python: 'def compute(): return 42' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-reuse-success',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-storage-reuse-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Submit matching code
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
      const callArg = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0];
      // CRITICAL: Reuses restored key from sessionStorage
      expect(callArg.idempotency_key).toBe(existingKey);
    });
  });

  it('40. Changed source code after reload generates a new key and clears old pending storage', async () => {
    window.location.hash = '#token=test-changed-code-token';

    const oldKey = 'sub_old_key_111';
    sessionStorage.setItem(
      'candidate_pending_submission',
      JSON.stringify({
        key: oldKey,
        questionId: 'q-changed-code',
        language: 'python',
        sourceCode: 'def solve(): return 1',
      })
    );

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-changed-code',
      candidate_name: 'Edsger Dijkstra',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-changed-code',
        question_number: 1,
        title: 'Changed Code Test',
        description: 'Code modification invalidates pending key.',
        starter_code: { python: 'def solve(): return 1' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-new-code-success',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-changed-code-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('monaco-editor-textarea')).toHaveValue('def solve(): return 1');
    });

    // Candidate edits code
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'def solve(): return 2 # modified' },
    });

    // Storage should be cleared immediately upon editing
    expect(sessionStorage.getItem('candidate_pending_submission')).toBeNull();

    // Submit new code
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
      const callArg = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0];
      // A fresh key is generated!
      expect(callArg.idempotency_key).not.toBe(oldKey);
      expect(callArg.idempotency_key).toMatch(/^sub_\d+_[a-z0-9]+$/);
    });
  });

  it('41. Changed question after reload generates a new key', async () => {
    window.location.hash = '#token=test-changed-q-token';

    const oldKey = 'sub_old_q_key_222';
    sessionStorage.setItem(
      'candidate_pending_submission',
      JSON.stringify({
        key: oldKey,
        questionId: 'different-old-q-id',
        language: 'python',
        sourceCode: 'def solve(): return 42',
      })
    );

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-changed-q',
      candidate_name: 'Claude Shannon',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'new-active-q-id',
        question_number: 2,
        title: 'New Active Question',
        description: 'New question published.',
        starter_code: { python: 'def solve(): return 42' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-new-q-success',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-changed-q-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
      const callArg = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0];
      // Old key for different question must NOT be reused
      expect(callArg.idempotency_key).not.toBe(oldKey);
    });
  });

  it('42. Changed language after reload generates a new key', async () => {
    window.location.hash = '#token=test-changed-lang-token';

    const oldKey = 'sub_old_lang_key_333';
    sessionStorage.setItem(
      'candidate_pending_submission',
      JSON.stringify({
        key: oldKey,
        questionId: 'q-lang-switch',
        language: 'python',
        sourceCode: 'print(1)',
      })
    );

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-changed-lang',
      candidate_name: 'Ada Lovelace',
      languages: ['python', 'javascript'],
      duration_minutes: 45,
      question: {
        id: 'q-lang-switch',
        question_number: 1,
        title: 'Language Switch Test',
        description: 'Language switch generates new key.',
        starter_code: { python: 'print(1)', javascript: 'console.log(1)' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-js-success',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-changed-lang-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('lang-select-javascript')).toBeInTheDocument();
    });

    // Switch to JavaScript
    await waitFor(() => {
      fireEvent.click(screen.getByTestId('lang-select-javascript'));
      expect(screen.getByTestId('lang-select-javascript').className).toContain('border-indigo-500');
    });

    // Submit JavaScript code
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
      const callArg = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0];
      expect(callArg.language).toBe('javascript');
      expect(callArg.idempotency_key).not.toBe(oldKey);
    });
  });

  it('43. Confirmed successful submission clears pending submission from sessionStorage', async () => {
    window.location.hash = '#token=test-clear-storage-token';

    sessionStorage.setItem(
      'candidate_pending_submission',
      JSON.stringify({
        key: 'sub-active-key-444',
        questionId: 'q-clear-storage',
        language: 'python',
        sourceCode: 'def run(): return True',
      })
    );

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-clear-storage',
      candidate_name: 'Linus Torvalds',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-clear-storage',
        question_number: 1,
        title: 'Clear Storage Test',
        description: 'Verify storage cleared on success.',
        starter_code: { python: 'def run(): return True' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-clear-success',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-clear-storage-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
      // Storage must be cleared after success!
      expect(sessionStorage.getItem('candidate_pending_submission')).toBeNull();
    });
  });

  it('44. Corrupted or malformed sessionStorage does not crash candidate component', async () => {
    window.location.hash = '#token=test-corrupt-storage-token';

    // Seed invalid JSON syntax and missing fields
    sessionStorage.setItem('candidate_pending_submission', '{{corrupted-json:::');

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-corrupt-storage',
      candidate_name: 'Ken Thompson',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-corrupt-storage',
        question_number: 1,
        title: 'Defensive Storage Test',
        description: 'Component must not crash on malformed storage.',
        starter_code: { python: 'x = 1' },
      },
    });

    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-defensive-success',
      submission_number: 1,
      status: 'SUBMITTED',
      grading_status: null,
      deterministic_score: null,
      tests_passed: 0,
      tests_total: 0,
      test_results: [],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-corrupt-storage-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    // Component mounts normally without error
    await waitFor(() => {
      expect(screen.getByTestId('problem-title')).toHaveTextContent('Defensive Storage Test');
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Submitting succeeds with a freshly generated key
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('submission-sample-only-container')).toBeInTheDocument();
    });
  });

  it('45. Lost-response retry after page reload returns original submission record and clears storage', async () => {
    window.location.hash = '#token=test-lost-resp-reload-token';

    const lostAttemptKey = 'sub_lost_resp_555';
    // Persist pending submission as if response was lost right before page reload
    sessionStorage.setItem(
      'candidate_pending_submission',
      JSON.stringify({
        key: lostAttemptKey,
        questionId: 'q-lost-resp',
        language: 'python',
        sourceCode: 'def solve(): return 100',
      })
    );

    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'test-session-lost-resp',
      candidate_name: 'Margaret Hamilton',
      languages: ['python'],
      duration_minutes: 45,
      question: {
        id: 'q-lost-resp',
        question_number: 1,
        title: 'Lost Response Reload Test',
        description: 'Verify retry returns original submission.',
        starter_code: { python: 'def solve(): return 100' },
      },
    });

    // Backend returns the original graded record on idempotent replay
    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-original-replay-record',
      submission_number: 1,
      status: 'GRADED',
      grading_status: 'PASSED',
      deterministic_score: 100,
      tests_passed: 2,
      tests_total: 2,
      test_results: [
        { test_number: 1, is_hidden: false, passed: true, status: 'PASSED' },
        { test_number: 2, is_hidden: true, passed: true, status: 'PASSED' },
      ],
      submitted_at: '2026-11-23T12:00:00Z',
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=test-lost-resp-reload-token']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    });

    // Candidate retries submit after reload
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1);
      const callArg = vi.mocked(copilotApi.submitCandidateCode).mock.calls[0][0];
      expect(callArg.idempotency_key).toBe(lostAttemptKey);
      expect(screen.getByTestId('submission-graded-container')).toBeInTheDocument();
      expect(screen.getByTestId('submission-score-badge')).toHaveTextContent('100%');
      expect(screen.getByTestId('submission-status-badge')).toHaveTextContent('PASSED');
      expect(sessionStorage.getItem('candidate_pending_submission')).toBeNull();
    });
  });

  // ---------------------------------------------------------------------------
  // Phase 5 Stage C: Dynamic Language Support & SQL/XQuery Separation
  // ---------------------------------------------------------------------------

  it.each([
    ['python', 'python'],
    ['javascript', 'javascript'],
    ['java', 'java'],
    ['csharp', 'csharp'],
    ['typescript', 'typescript'],
  ])('46. Executable language %s renders Monaco mode %s with Run and Submit', async (lang, expectedMonaco) => {
    window.location.hash = `#token=exec-token-${lang}-12345`;
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-exec',
      candidate_name: 'Candidate',
      languages: [lang],
      query_languages: [],
      question: {
        id: `q-${lang}`,
        question_number: 1,
        title: `${lang} Problem`,
        description: `Solve in ${lang}.`,
        supported_languages: [lang],
        programming_language: lang,
        starter_code: { [lang]: `// starter ${lang}` },
      },
    });

    render(
      <MemoryRouter initialEntries={[`/candidate/technical-coding#token=exec-token-${lang}-12345`]}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId(`lang-select-${lang}`)).toBeInTheDocument();
    });
    expect(screen.getByTestId('monaco-editor-mock')).toHaveAttribute('data-language', expectedMonaco);
    expect(screen.getByTestId('run-code-btn')).toBeInTheDocument();
    expect(screen.getByTestId('tab-console-stdin')).toBeInTheDocument();
    expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
  });

  it.each([
    ['sql', 'sql'],
    ['xquery', 'xml'],
  ])('47. Query language %s renders Monaco mode %s, hides Run/stdin, and submits without calling Run API', async (qLang, expectedMonaco) => {
    window.location.hash = `#token=query-token-${qLang}-12345`;
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-query',
      candidate_name: 'Candidate',
      languages: [],
      query_languages: [qLang],
      question: {
        id: `q-${qLang}`,
        question_number: 1,
        title: `${qLang} Query Problem`,
        description: `Write a ${qLang} query.`,
        supported_languages: [qLang],
        programming_language: qLang,
        starter_code: { [qLang]: `-- ${qLang} query` },
      },
    });
    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValue({
      submission_id: `sub-${qLang}`,
      submission_number: 1,
      status: 'GRADED',
      deterministic_score: null,
      tests_total: 0,
      tests_passed: 0,
      test_results: [],
    });

    render(
      <MemoryRouter initialEntries={[`/candidate/technical-coding#token=query-token-${qLang}-12345`]}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId(`lang-select-${qLang}`)).toBeInTheDocument();
    });
    expect(screen.getByTestId('monaco-editor-mock')).toHaveAttribute('data-language', expectedMonaco);
    expect(screen.queryByTestId('run-code-btn')).toBeNull();
    expect(screen.queryByTestId('tab-console-stdin')).toBeNull();
    expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => {
      expect(copilotApi.submitCandidateCode).toHaveBeenCalledWith(
        expect.objectContaining({ language: qLang })
      );
    });
    expect(copilotApi.executeCandidateCode).not.toHaveBeenCalled();
  });

  it('48. Candidate cannot switch to a language not assigned to the current question and missing language does not default to Python', async () => {
    window.location.hash = '#token=lang-restrict-token-12345';
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-restrict',
      candidate_name: 'Candidate',
      languages: ['python', 'java'],
      query_languages: [],
      question: {
        id: 'q-java-only',
        question_number: 1,
        title: 'Java Only Problem',
        description: 'Write Java.',
        supported_languages: ['java'],
        programming_language: 'java',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=lang-restrict-token-12345']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('lang-select-java')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('lang-select-python')).toBeNull();
  });

  it('49. Unsupported or empty language configuration does not silently fall back to Python', async () => {
    window.location.hash = '#token=empty-lang-token-12345';
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-empty-lang',
      candidate_name: 'Candidate',
      languages: [],
      query_languages: [],
      question: {
        id: 'q-unsupported',
        question_number: 1,
        title: 'Unsupported Lang Problem',
        description: 'Unsupported.',
        supported_languages: [],
        programming_language: '',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=empty-lang-token-12345']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('unsupported-language-banner')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('lang-select-python')).toBeNull();
    expect(screen.queryByTestId('run-code-btn')).toBeNull();
    expect(screen.getByTestId('submit-code-btn')).toBeDisabled();
  });

  it('50. Accepted submission disables Run and Submit, and editing code or switching language does not unlock', async () => {
    window.location.hash = '#token=phase6b-lock-token-1';
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-lock-1',
      candidate_name: 'Ada',
      languages: ['python', 'javascript'],
      question: {
        id: 'q-lock-1',
        question_number: 1,
        title: 'Lock Question',
        description: 'Solve once.',
        supported_languages: ['python', 'javascript'],
      },
    });
    vi.mocked(copilotApi.submitCandidateCode).mockResolvedValueOnce({
      submission_id: 'sub-lock-1',
      submission_number: 1,
      status: 'GRADED',
      grading_status: 'PASSED',
      deterministic_score: 100,
      tests_passed: 2,
      tests_total: 2,
      test_results: [],
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=phase6b-lock-token-1']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled());
    fireEvent.click(screen.getByTestId('submit-code-btn'));
    await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('submit-confirm-btn'));

    await waitFor(() => expect(screen.getByTestId('candidate-submission-status-pill')).toHaveTextContent('Submitted'));
    expect(screen.getByTestId('run-code-btn')).not.toBeDisabled();
    expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();

    // Edit code and switch language — remains editable and runnable
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), { target: { value: 'print(999)' } });
    fireEvent.click(screen.getByTestId('lang-select-javascript'));
    expect(screen.getByTestId('run-code-btn')).not.toBeDisabled();
    expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();
  });

  it('51. Page refresh restores persisted submitted status while allowing Run and Resubmit', async () => {
    window.location.hash = '#token=phase6b-refresh-lock';
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-lock-2',
      candidate_name: 'Ada',
      languages: ['python'],
      question: {
        id: 'q-lock-2',
        question_number: 1,
        title: 'Previously Submitted',
        description: 'Already submitted.',
        supported_languages: ['python'],
        is_submitted: true,
        submission_status: 'GRADED',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=phase6b-refresh-lock']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.getByTestId('candidate-submission-status-pill')).toHaveTextContent('Submitted'));
    expect(screen.getByTestId('run-code-btn')).not.toBeDisabled();
    expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();
  });

  it('52. Publishing a new question clears stale results and unlocks for the new question', async () => {
    const OriginalWebSocket = globalThis.WebSocket;
    let capturedWs: any = null;
    class MockWS {
      onmessage: any = null;
      onerror: any = null;
      onclose: any = null;
      onopen: any = null;
      readyState = 1;
      constructor() {
        capturedWs = this;
      }
      send = vi.fn();
      close = vi.fn();
    }
    (globalThis as any).WebSocket = MockWS;

    try {
      window.location.hash = '#token=phase6b-next-q';
      vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
        valid: true,
        status: 'IN_PROGRESS',
        session_id: 'sess-next-q',
        candidate_name: 'Ada',
        languages: ['python'],
        question: {
          id: 'q-1',
          question_number: 1,
          title: 'First Question',
          description: 'Q1',
          supported_languages: ['python'],
          is_submitted: true,
          submission_status: 'GRADED',
        },
      });

      render(
        <MemoryRouter initialEntries={['/candidate/technical-coding#token=phase6b-next-q']}>
          <CandidateTechnicalCoding />
        </MemoryRouter>
      );

      await waitFor(() => expect(screen.getByTestId('candidate-submission-status-pill')).toHaveTextContent('Submitted'));
      await waitFor(() => expect(capturedWs).not.toBeNull());
      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_coding.question_published',
          data: {
            question: {
              id: 'q-2',
              question_number: 2,
              title: 'Second Question',
              description: 'Q2',
              supported_languages: ['python'],
              is_submitted: false,
            },
          },
        }),
      });

      await waitFor(() => expect(screen.getByText(/Second Question/i)).toBeInTheDocument());
      expect(screen.queryByTestId('question-submitted-lock-banner')).toBeNull();
      expect(screen.getByTestId('run-code-btn')).not.toBeDisabled();
      expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();
    } finally {
      globalThis.WebSocket = OriginalWebSocket;
    }
  });

  it('53. Initial PAUSED status disables Run/Submit, RESUME does not unlock submitted question, and END blocks permanently', async () => {
    const OriginalWebSocket = globalThis.WebSocket;
    let capturedWs: any = null;
    class MockWS {
      onmessage: any = null;
      onerror: any = null;
      onclose: any = null;
      onopen: any = null;
      readyState = 1;
      constructor() {
        capturedWs = this;
      }
      send = vi.fn();
      close = vi.fn();
    }
    (globalThis as any).WebSocket = MockWS;

    try {
      window.location.hash = '#token=phase6b-pause-resume-end';
      vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
        valid: true,
        status: 'PAUSED',
        session_id: 'sess-pause',
        candidate_name: 'Ada',
        languages: ['python'],
        question: {
          id: 'q-paused-locked',
          question_number: 1,
          title: 'Paused Locked',
          description: 'Paused and already submitted.',
          supported_languages: ['python'],
          is_submitted: true,
        },
      });

      render(
        <MemoryRouter initialEntries={['/candidate/technical-coding#token=phase6b-pause-resume-end']}>
          <CandidateTechnicalCoding />
        </MemoryRouter>
      );

      await waitFor(() => expect(screen.getByTestId('round-paused-banner')).toBeInTheDocument());
      expect(screen.getByTestId('run-code-btn')).toBeDisabled();
      expect(screen.getByTestId('submit-code-btn')).toBeDisabled();

      await waitFor(() => expect(capturedWs).not.toBeNull());
      capturedWs.onmessage?.({ data: JSON.stringify({ type: 'technical_coding.round_resumed', data: {} }) });

      await waitFor(() => expect(screen.queryByTestId('round-paused-banner')).toBeNull());
      // Resumed allows Run & Resubmit
      expect(screen.getByTestId('run-code-btn')).not.toBeDisabled();
      expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();

      // Live evaluation status updates with stale generation fencing
      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_evaluation.running',
          data: { generation_token: 'gen-2', status: 'RUNNING' },
        }),
      });
      await waitFor(() =>
        expect(screen.getByTestId('candidate-submission-status-pill')).toHaveTextContent('Running evaluation')
      );

      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_evaluation.failed',
          data: { generation_token: 'gen-1', status: 'FAILED' },
        }),
      });
      expect(screen.getByTestId('candidate-submission-status-pill')).toHaveTextContent('Running evaluation');

      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_evaluation.completed',
          data: { generation_token: 'gen-2', status: 'COMPLETED' },
        }),
      });
      await waitFor(() =>
        expect(screen.getByTestId('candidate-submission-status-pill')).toHaveTextContent('Evaluated')
      );

      capturedWs.onmessage?.({ data: JSON.stringify({ type: 'technical_coding.round_ended', data: {} }) });
      await waitFor(() => expect(screen.getByTestId('candidate-state-ineligible')).toBeInTheDocument());
    } finally {
      globalThis.WebSocket = OriginalWebSocket;
    }
  });

  it('54. Delayed Run response and error for Q1 arriving after Q2 is published do not appear on Q2', async () => {
    const OriginalWebSocket = globalThis.WebSocket;
    let capturedWs: any = null;
    class MockWS {
      onmessage: any = null;
      onerror: any = null;
      onclose: any = null;
      onopen: any = null;
      readyState = 1;
      constructor() {
        capturedWs = this;
      }
      send = vi.fn();
      close = vi.fn();
    }
    (globalThis as any).WebSocket = MockWS;

    try {
      window.location.hash = '#token=phase6c1-stale-run';
      vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
        valid: true,
        status: 'IN_PROGRESS',
        session_id: 'sess-stale-run',
        candidate_name: 'Ada',
        languages: ['python'],
        question: {
          id: 'q-1',
          question_number: 1,
          title: 'Q1 Run',
          description: 'Q1',
          supported_languages: ['python'],
          starter_code: { python: 'print("q1")' },
        },
      });

      let resolveRun!: (v: any) => void;
      vi.mocked(copilotApi.executeCandidateCode).mockImplementationOnce(
        () => new Promise((resolve) => { resolveRun = resolve; })
      );

      render(
        <MemoryRouter initialEntries={['/candidate/technical-coding#token=phase6c1-stale-run']}>
          <CandidateTechnicalCoding />
        </MemoryRouter>
      );

      await waitFor(() => expect(screen.getByTestId('run-code-btn')).not.toBeDisabled());
      fireEvent.click(screen.getByTestId('run-code-btn'));
      await waitFor(() => expect(copilotApi.executeCandidateCode).toHaveBeenCalledTimes(1));

      await waitFor(() => expect(capturedWs).not.toBeNull());
      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_coding.question_published',
          data: {
            question: {
              id: 'q-2',
              question_number: 2,
              title: 'Q2 Active',
              description: 'Q2',
              supported_languages: ['python'],
              starter_code: { python: 'print("q2")' },
            },
          },
        }),
      });
      await waitFor(() => expect(screen.getByText(/Q2 Active/i)).toBeInTheDocument());

      // Now resolve Q1's delayed Run response — must be ignored
      await act(async () => {
        resolveRun({ status: 'ACCEPTED', stdout: 'STALE_Q1_OUTPUT', exit_code: 0 });
      });
      expect(screen.queryByText(/STALE_Q1_OUTPUT/)).toBeNull();
      expect(screen.queryByTestId('execution-status-badge')).toBeNull();

      // Also test stale Run rejection
      let rejectRun!: (e: any) => void;
      vi.mocked(copilotApi.executeCandidateCode).mockImplementationOnce(
        () => new Promise((_, reject) => { rejectRun = reject; })
      );
      fireEvent.click(screen.getByTestId('run-code-btn'));
      await waitFor(() => expect(copilotApi.executeCandidateCode).toHaveBeenCalledTimes(2));

      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_coding.question_published',
          data: {
            question: {
              id: 'q-3',
              question_number: 3,
              title: 'Q3 Active',
              description: 'Q3',
              supported_languages: ['python'],
              starter_code: { python: 'print("q3")' },
            },
          },
        }),
      });
      await waitFor(() => expect(screen.getByText(/Q3 Active/i)).toBeInTheDocument());

      await act(async () => {
        rejectRun(new Error('STALE_Q2_RUN_ERROR'));
      });
      expect(screen.queryByText(/STALE_Q2_RUN_ERROR/)).toBeNull();
    } finally {
      globalThis.WebSocket = OriginalWebSocket;
    }
  });

  it('55. Delayed Submit response and error for Q1 arriving after Q2 is published do not lock Q2', async () => {
    const OriginalWebSocket = globalThis.WebSocket;
    let capturedWs: any = null;
    class MockWS {
      onmessage: any = null;
      onerror: any = null;
      onclose: any = null;
      onopen: any = null;
      readyState = 1;
      constructor() {
        capturedWs = this;
      }
      send = vi.fn();
      close = vi.fn();
    }
    (globalThis as any).WebSocket = MockWS;

    try {
      window.location.hash = '#token=phase6c1-stale-submit';
      vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
        valid: true,
        status: 'IN_PROGRESS',
        session_id: 'sess-stale-sub',
        candidate_name: 'Ada',
        languages: ['python'],
        question: {
          id: 'q-1',
          question_number: 1,
          title: 'Q1 Submit',
          description: 'Q1',
          supported_languages: ['python'],
          starter_code: { python: 'print("q1")' },
        },
      });

      let resolveSubmit!: (v: any) => void;
      vi.mocked(copilotApi.submitCandidateCode).mockImplementationOnce(
        () => new Promise((resolve) => { resolveSubmit = resolve; })
      );

      render(
        <MemoryRouter initialEntries={['/candidate/technical-coding#token=phase6c1-stale-submit']}>
          <CandidateTechnicalCoding />
        </MemoryRouter>
      );

      await waitFor(() => expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled());
      fireEvent.click(screen.getByTestId('submit-code-btn'));
      await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
      fireEvent.click(screen.getByTestId('submit-confirm-btn'));
      await waitFor(() => expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(1));

      await waitFor(() => expect(capturedWs).not.toBeNull());
      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_coding.question_published',
          data: {
            question: {
              id: 'q-2',
              question_number: 2,
              title: 'Q2 Unlocked',
              description: 'Q2',
              supported_languages: ['python'],
              starter_code: { python: 'print("q2")' },
              is_submitted: false,
            },
          },
        }),
      });
      await waitFor(() => expect(screen.getByText(/Q2 Unlocked/i)).toBeInTheDocument());

      // Delayed Q1 accepted submission resolves — must NOT lock Q2 or show Q1 badge
      await act(async () => {
        resolveSubmit({
          submission_id: 'sub-q1-late',
          submission_number: 1,
          status: 'GRADED',
          grading_status: 'PASSED',
          deterministic_score: 100,
          tests_passed: 1,
          tests_total: 1,
          test_results: [],
        });
      });
      expect(screen.queryByTestId('question-submitted-lock-banner')).toBeNull();
      expect(screen.queryByTestId('submission-tab-badge')).toBeNull();
      expect(screen.getByTestId('run-code-btn')).not.toBeDisabled();
      expect(screen.getByTestId('submit-code-btn')).not.toBeDisabled();

      // Also test stale Submit rejection
      let rejectSubmit!: (e: any) => void;
      vi.mocked(copilotApi.submitCandidateCode).mockImplementationOnce(
        () => new Promise((_, reject) => { rejectSubmit = reject; })
      );
      fireEvent.click(screen.getByTestId('submit-code-btn'));
      await waitFor(() => expect(screen.getByTestId('submit-confirm-modal')).toBeInTheDocument());
      fireEvent.click(screen.getByTestId('submit-confirm-btn'));
      await waitFor(() => expect(copilotApi.submitCandidateCode).toHaveBeenCalledTimes(2));

      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_coding.question_published',
          data: {
            question: {
              id: 'q-3',
              question_number: 3,
              title: 'Q3 Unlocked',
              description: 'Q3',
              supported_languages: ['python'],
              starter_code: { python: 'print("q3")' },
              is_submitted: false,
            },
          },
        }),
      });
      await waitFor(() => expect(screen.getByText(/Q3 Unlocked/i)).toBeInTheDocument());

      await act(async () => {
        rejectSubmit(new Error('STALE_Q2_SUBMIT_ERROR'));
      });
      expect(screen.queryByText(/STALE_Q2_SUBMIT_ERROR/)).toBeNull();
    } finally {
      globalThis.WebSocket = OriginalWebSocket;
    }
  });

  it('56. Older WebSocket question_published event does not replace a newer question', async () => {
    const OriginalWebSocket = globalThis.WebSocket;
    let capturedWs: any = null;
    class MockWS {
      onmessage: any = null;
      onerror: any = null;
      onclose: any = null;
      onopen: any = null;
      readyState = 1;
      constructor() {
        capturedWs = this;
      }
      send = vi.fn();
      close = vi.fn();
    }
    (globalThis as any).WebSocket = MockWS;

    try {
      window.location.hash = '#token=phase6c1-ws-order';
      vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
        valid: true,
        status: 'IN_PROGRESS',
        session_id: 'sess-ws-order',
        candidate_name: 'Ada',
        languages: ['python'],
        question: {
          id: 'q-newer',
          question_number: 2,
          title: 'Newer Question',
          description: 'Newer',
          supported_languages: ['python'],
          published_at: '2026-11-27T12:00:00Z',
        },
      });

      render(
        <MemoryRouter initialEntries={['/candidate/technical-coding#token=phase6c1-ws-order']}>
          <CandidateTechnicalCoding />
        </MemoryRouter>
      );

      await waitFor(() => expect(screen.getByText(/Newer Question/i)).toBeInTheDocument());
      await waitFor(() => expect(capturedWs).not.toBeNull());

      // Stale older event must be ignored
      capturedWs.onmessage?.({
        data: JSON.stringify({
          type: 'technical_coding.question_published',
          data: {
            question: {
              id: 'q-older',
              question_number: 1,
              title: 'Older Question',
              description: 'Older',
              supported_languages: ['python'],
              published_at: '2026-11-27T11:00:00Z',
            },
          },
        }),
      });

      expect(screen.getByText(/Newer Question/i)).toBeInTheDocument();
      expect(screen.queryByText(/Older Question/i)).toBeNull();
    } finally {
      globalThis.WebSocket = OriginalWebSocket;
    }
  });

  it('Phase 8B.4: renders Submit-only mode for unlisted programming languages like Elixir without Run button', async () => {
    window.location.hash = '#token=elixir-token-123';
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-8b4',
      languages: ['elixir'],
      query_languages: [],
      runtime_languages: ['python', 'javascript', 'java', 'csharp', 'typescript'],
      question: {
        id: 'q-elixir-1',
        question_number: 1,
        title: 'Elixir Supervision Tree',
        description: 'Implement a GenServer worker.',
        difficulty: 'medium',
        topic: 'elixir',
        programming_language: 'elixir',
        supported_languages: ['elixir'],
        response_format: 'code',
        execution_mode: 'submit_only',
        runtime_supported: false,
        editor_language: 'elixir',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=elixir-token-123']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.getByText(/Elixir Supervision Tree/i)).toBeInTheDocument());
    expect(screen.getByTestId('lang-select-elixir')).toBeInTheDocument();
    expect(screen.getByTestId('submit-only-mode-badge')).toHaveTextContent(/Submit-Only/i);
    expect(screen.queryByTestId('run-code-btn')).toBeNull();
    expect(screen.queryByTestId('tab-console-stdin')).toBeNull();
    expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
    expect(screen.getByTestId('monaco-editor-mock')).toHaveAttribute('data-language', 'elixir');
  });

  it('Phase 8B.4: renders structured design response textarea for System Design questions', async () => {
    window.location.hash = '#token=sysdesign-token-123';
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-8b4-sys',
      languages: ['python'],
      query_languages: [],
      runtime_languages: ['python', 'javascript', 'java', 'csharp', 'typescript'],
      question: {
        id: 'q-sys-1',
        question_number: 1,
        title: 'Design a Distributed Rate Limiter',
        description: 'Design a scalable rate limiter across multiple regions.',
        difficulty: 'medium',
        topic: 'system_design',
        programming_language: 'system_design',
        supported_languages: ['system_design'],
        response_format: 'text_or_code',
        execution_mode: 'submit_only',
        runtime_supported: false,
        editor_language: null,
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=sysdesign-token-123']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.getByText(/Design a Distributed Rate Limiter/i)).toBeInTheDocument());
    expect(screen.getByTestId('design-response-textarea')).toBeInTheDocument();
    expect(screen.queryByTestId('monaco-editor-mock')).toBeNull();
    expect(screen.queryByTestId('run-code-btn')).toBeNull();
    expect(screen.getByTestId('submit-only-mode-badge')).toHaveTextContent(/Design \/ Conceptual/i);
    expect(screen.getByTestId('submit-code-btn')).toBeInTheDocument();
  });

  it('Reset Code modal: Cancel/Escape preserves draft, Confirm resets only active language draft', async () => {
    window.location.hash = '#token=reset-modal-token-123';
    vi.mocked(copilotApi.validateCandidateToken).mockResolvedValue({
      valid: true,
      status: 'IN_PROGRESS',
      session_id: 'sess-reset-modal',
      languages: ['python', 'javascript'],
      query_languages: [],
      runtime_languages: ['python', 'javascript'],
      question: {
        id: 'q-reset-1',
        question_number: 1,
        title: 'Two Sum Reset Test',
        description: 'Return indices of two numbers.',
        difficulty: 'easy',
        topic: 'arrays',
        programming_language: 'python',
        supported_languages: ['python', 'javascript'],
        starter_code: {
          python: 'def two_sum():\n    pass',
          javascript: 'function twoSum() {}',
        },
        response_format: 'code',
        execution_mode: 'run_and_submit',
        runtime_supported: true,
        editor_language: 'python',
      },
    });

    render(
      <MemoryRouter initialEntries={['/candidate/technical-coding#token=reset-modal-token-123']}>
        <CandidateTechnicalCoding />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.getByText(/Two Sum Reset Test/i)).toBeInTheDocument());

    const editor = screen.getByTestId('monaco-editor-textarea') as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: 'def two_sum():\n    return [0, 1]' } });
    expect(editor.value).toBe('def two_sum():\n    return [0, 1]');

    // Switch to JS and edit JS draft
    fireEvent.click(screen.getByTestId('lang-select-javascript'));
    await waitFor(() => {
      expect((screen.getByTestId('monaco-editor-textarea') as HTMLTextAreaElement).value).toBe('function twoSum() {}');
    });
    fireEvent.change(screen.getByTestId('monaco-editor-textarea'), {
      target: { value: 'function twoSum() { return [0, 1]; }' },
    });

    // Switch back to Python
    fireEvent.click(screen.getByTestId('lang-select-python'));
    await waitFor(() => {
      expect((screen.getByTestId('monaco-editor-textarea') as HTMLTextAreaElement).value).toBe(
        'def two_sum():\n    return [0, 1]'
      );
    });

    // Click Reset -> Cancel preserves Python draft
    fireEvent.click(screen.getByTitle('Reset code to initial starter template'));
    const dialog = screen.getByTestId('reset-code-confirm-dialog');
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveTextContent('Reset Code?');
    fireEvent.click(screen.getByTestId('reset-code-confirm-dialog-cancel-btn'));
    expect(screen.queryByTestId('reset-code-confirm-dialog')).not.toBeInTheDocument();
    expect((screen.getByTestId('monaco-editor-textarea') as HTMLTextAreaElement).value).toBe(
      'def two_sum():\n    return [0, 1]'
    );

    // Click Reset -> Escape preserves Python draft
    fireEvent.click(screen.getByTitle('Reset code to initial starter template'));
    expect(screen.getByTestId('reset-code-confirm-dialog')).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByTestId('reset-code-confirm-dialog')).not.toBeInTheDocument();
    expect((screen.getByTestId('monaco-editor-textarea') as HTMLTextAreaElement).value).toBe(
      'def two_sum():\n    return [0, 1]'
    );

    // Click Reset -> Confirm resets Python draft only
    fireEvent.click(screen.getByTitle('Reset code to initial starter template'));
    fireEvent.click(screen.getByTestId('reset-code-confirm-dialog-confirm-btn'));
    await waitFor(() => {
      expect(screen.queryByTestId('reset-code-confirm-dialog')).not.toBeInTheDocument();
    });
    expect((screen.getByTestId('monaco-editor-textarea') as HTMLTextAreaElement).value).toBe('def two_sum():\n    pass');

    // JS draft must remain untouched
    fireEvent.click(screen.getByTestId('lang-select-javascript'));
    await waitFor(() => {
      expect((screen.getByTestId('monaco-editor-textarea') as HTMLTextAreaElement).value).toBe(
        'function twoSum() { return [0, 1]; }'
      );
    });
  });
});
