import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CandidateTechnicalCoding } from '../CandidateTechnicalCoding';
import * as copilotApi from '../../api/copilot';

vi.mock('../../api/copilot', () => ({
  validateCandidateToken: vi.fn(),
  bootstrapCandidateWorkspace: vi.fn(),
  executeCandidateCode: vi.fn(),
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

  it('17. Submit button remains strictly disabled with explanatory tooltip', async () => {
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
        description: 'Testing disabled submit.',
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
      expect(submitBtn).toBeDisabled();
      expect(submitBtn).toHaveAttribute('title', 'Available in a later phase.');

      // Clicking should do nothing
      fireEvent.click(submitBtn);
      expect(copilotApi.executeCandidateCode).not.toHaveBeenCalled();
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
        expect(screen.queryByTestId('problem-examples')).not.toBeInTheDocument();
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
});
