import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { TechnicalCodingReportSection } from '../TechnicalCodingReportSection';
import type {
  TechnicalCodingReportQuestionAssessment,
  TechnicalCodingReportResponse,
} from '../../../types/copilot-report';

const mockCompletedReport: TechnicalCodingReportResponse = {
  has_technical_coding: true,
  session_id: 'tc-sess-123',
  coding_round_status: 'COMPLETED',
  coding_round_score: 8.8,
  session_summary: {
    coding_round_status: 'COMPLETED',
    question_title: 'Two Sum Problem',
    problem_description:
      'Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target.',
    programming_language: 'python',
    submission_attempts_count: 2,
    latest_submission_status: 'GRADED',
  },
  qualitative_evaluation: {
    evaluation_status: 'COMPLETED',
    overall_score: 8.8,
    problem_solving_score: 9,
    code_quality_score: 9,
    time_complexity_score: 9,
    space_complexity_score: 8,
    error: null,
  },
  selected_submission: {
    submission_id: 'sub-2',
    submission_number: 2,
    submitted_at: '2026-11-23T10:05:00Z',
    programming_language: 'python',
    source_code:
      'def twoSum(nums, target):\n    seen = {}\n    for i, num in enumerate(nums):\n        complement = target - num\n        if complement in seen:\n            return [seen[complement], i]\n        seen[num] = i',
    is_latest: true,
    selection_reason: 'latest_submission',
  },
  submissions: [
    {
      submission_id: 'sub-1',
      submission_number: 1,
      submitted_at: '2026-11-23T10:00:00Z',
      programming_language: 'python',
      source_code:
        'def twoSum(nums, target):\n    for i in range(len(nums)):\n        for j in range(i+1, len(nums)):\n            if nums[i] + nums[j] == target:\n                return [i, j]',
      status: 'GRADED',
      execution_status: 'SUCCESS',
      total_test_cases: 0,
      passed_test_cases: 0,
      failed_test_cases: 0,
      visible_tests_passed: 0,
      visible_tests_total: 0,
      hidden_tests_passed: 0,
      hidden_tests_total: 0,
      evaluation_status: 'COMPLETED',
      overall_qualitative_score: 5.5,
    },
    {
      submission_id: 'sub-2',
      submission_number: 2,
      submitted_at: '2026-11-23T10:05:00Z',
      programming_language: 'python',
      source_code:
        'def twoSum(nums, target):\n    seen = {}\n    for i, num in enumerate(nums):\n        complement = target - num\n        if complement in seen:\n            return [seen[complement], i]\n        seen[num] = i',
      status: 'GRADED',
      execution_status: 'SUCCESS',
      total_test_cases: 0,
      passed_test_cases: 0,
      failed_test_cases: 0,
      visible_tests_passed: 0,
      visible_tests_total: 0,
      hidden_tests_passed: 0,
      hidden_tests_total: 0,
      evaluation_status: 'COMPLETED',
      overall_qualitative_score: 8.8,
    },
  ],
  questions: [
    {
      question_id: 'q-1',
      question_number: 1,
      title: 'Two Sum Problem',
      description:
        'Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target.',
      difficulty: 'MEDIUM',
      programming_language: 'python',
      status: 'COMPLETED',
    },
  ],
};

describe('TechnicalCodingReportSection Component (Phase 2.3.14)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('1. Returns null when technicalCoding is null or undefined', () => {
    const { container, rerender } = render(<TechnicalCodingReportSection technicalCoding={null} />);
    expect(container.firstChild).toBeNull();

    rerender(<TechnicalCodingReportSection technicalCoding={undefined} />);
    expect(container.firstChild).toBeNull();
  });

  it('2. Returns null when has_technical_coding is false', () => {
    const disabledReport = { ...mockCompletedReport, has_technical_coding: false };
    const { container } = render(<TechnicalCodingReportSection technicalCoding={disabledReport} />);
    expect(container.firstChild).toBeNull();
  });

  it('3. Displays overall coding score, question score, and ONLY the 4 required dimensions', () => {
    render(<TechnicalCodingReportSection technicalCoding={mockCompletedReport} />);

    expect(screen.getByTestId('technical-coding-report')).toBeInTheDocument();
    expect(screen.getByTestId('coding-round-score')).toHaveTextContent('Coding Round Score: 8.8 / 10');
    expect(screen.getByTestId('coding-round-status')).toHaveTextContent('COMPLETED');
    expect(screen.getByTestId('question-score')).toHaveTextContent('8.8 / 10');

    // Exactly 4 dimensions
    const rubric = screen.getByTestId('qualitative-rubric');
    expect(within(rubric).getByTestId('rubric-problem-solving')).toHaveTextContent('9/10');
    expect(within(rubric).getByTestId('rubric-code-quality')).toHaveTextContent('9/10');
    expect(within(rubric).getByTestId('rubric-time-complexity')).toHaveTextContent('9/10');
    expect(within(rubric).getByTestId('rubric-space-complexity')).toHaveTextContent('8/10');

    // Removed sections must NOT appear
    expect(screen.queryByTestId('rubric-best-practices')).not.toBeInTheDocument();
    expect(screen.queryByTestId('deterministic-evaluation')).not.toBeInTheDocument();
    expect(screen.queryByTestId('qualitative-feedback-columns')).not.toBeInTheDocument();
    expect(screen.queryByTestId('qualitative-feedback-text')).not.toBeInTheDocument();
    expect(screen.queryByText(/Best Practices/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Strengths/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Areas for Improvement/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Automated Test/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/N\/A/)).not.toBeInTheDocument();

    // Submission history shows language and execution status
    expect(screen.getByTestId('execution-status-1')).toHaveTextContent('SUCCESS');
    expect(screen.getByTestId('execution-status-2')).toHaveTextContent('SUCCESS');
    expect(screen.getByText('Selected Solution')).toBeInTheDocument();
  });

  it('4. Represents PENDING and RUNNING evaluations cleanly with Pending coding round score', () => {
    const pendingReport: TechnicalCodingReportResponse = {
      ...mockCompletedReport,
      coding_round_score: null,
      qualitative_evaluation: {
        evaluation_status: 'PENDING',
        overall_score: null,
        problem_solving_score: null,
        code_quality_score: null,
        time_complexity_score: null,
        space_complexity_score: null,
        error: null,
      },
    };

    render(<TechnicalCodingReportSection technicalCoding={pendingReport} />);

    expect(screen.getByTestId('coding-round-score')).toHaveTextContent('Coding Round Score: Pending');
    expect(screen.getByTestId('qualitative-status-badge')).toHaveTextContent('PENDING');
    expect(screen.queryByTestId('question-score')).not.toBeInTheDocument();
    expect(screen.queryByTestId('qualitative-rubric')).not.toBeInTheDocument();
  });

  it('5. Renders FAILED evaluation error safely without crashing', () => {
    const failedReport: TechnicalCodingReportResponse = {
      ...mockCompletedReport,
      coding_round_score: null,
      qualitative_evaluation: {
        evaluation_status: 'FAILED',
        overall_score: null,
        problem_solving_score: null,
        code_quality_score: null,
        time_complexity_score: null,
        space_complexity_score: null,
        error: 'LLM request timed out after 30s',
      },
    };

    render(<TechnicalCodingReportSection technicalCoding={failedReport} />);

    expect(screen.getByTestId('coding-round-score')).toHaveTextContent('Coding Round Score: Pending');
    expect(screen.getByTestId('qualitative-status-badge')).toHaveTextContent('FAILED');
    expect(screen.getByText('Evaluation Failed')).toBeInTheDocument();
    expect(screen.getByText('LLM request timed out after 30s')).toBeInTheDocument();
  });

  it('6. Renders legacy 5-dimension report snapshots safely without displaying removed fields', () => {
    const legacyReport: TechnicalCodingReportResponse = {
      ...mockCompletedReport,
      coding_round_score: undefined,
      deterministic_evaluation: {
        deterministic_score: 100,
        total_test_cases: 10,
        passed_test_cases: 10,
        failed_test_cases: 0,
        visible_tests_passed: 3,
        visible_tests_total: 3,
        hidden_tests_passed: 7,
        hidden_tests_total: 7,
        grading_status: 'PASSED',
      },
      qualitative_evaluation: {
        evaluation_status: 'COMPLETED',
        overall_score: 8,
        problem_solving_score: 9,
        code_quality_score: 8,
        time_complexity_score: 7,
        space_complexity_score: 6,
        best_practices_score: 8,
        time_complexity_analysis: 'O(N) hash map',
        space_complexity_analysis: 'O(N) aux space',
        strengths: ['Legacy strength should be hidden'],
        areas_for_improvement: ['Legacy improvement should be hidden'],
        feedback: 'Legacy feedback should be hidden',
        error: null,
      },
    };

    render(<TechnicalCodingReportSection technicalCoding={legacyReport} />);

    // Computed from the 4 dimensions: 9*0.35 + 8*0.25 + 7*0.20 + 6*0.20 = 7.75
    expect(screen.getByTestId('coding-round-score')).toHaveTextContent('Coding Round Score: 7.75 / 10');
    expect(screen.getByTestId('question-score')).toHaveTextContent('7.75 / 10');

    expect(screen.queryByText(/Best Practices/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Legacy strength should be hidden/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Legacy improvement should be hidden/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Legacy feedback should be hidden/)).not.toBeInTheDocument();
    expect(screen.queryByText(/O\(N\) hash map/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Automated Test/i)).not.toBeInTheDocument();
  });

  it('7. Toggles code expansion and copies source code independently', async () => {
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      writable: true,
      configurable: true,
    });

    render(<TechnicalCodingReportSection technicalCoding={mockCompletedReport} />);

    expect(screen.queryByTestId('source-code-1')).not.toBeInTheDocument();
    expect(screen.getByTestId('source-code-2')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('toggle-code-1'));
    expect(screen.getByTestId('source-code-1')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('copy-code-2'));
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledTimes(1);
    });
    expect(screen.getByText('Copied')).toBeInTheDocument();
  });

  it('8. Distinguishes selected submission from latest submission when they differ', () => {
    const diffReport: TechnicalCodingReportResponse = {
      ...mockCompletedReport,
      selected_submission: {
        ...mockCompletedReport.selected_submission!,
        submission_id: 'sub-1',
        submission_number: 1,
        is_latest: false,
        selection_reason: 'interviewer_selected',
      },
      latest_submission: {
        submission_id: 'sub-2',
        submission_number: 2,
        submitted_at: '2026-11-23T10:05:00Z',
        programming_language: 'python',
        source_code: 'pass',
        status: 'GRADED',
        execution_status: 'SUCCESS',
      },
    };

    render(<TechnicalCodingReportSection technicalCoding={diffReport} />);

    expect(screen.getByTestId('selected-badge-1')).toHaveTextContent('Selected Solution');
    expect(screen.getByTestId('latest-badge-2')).toHaveTextContent('Latest Attempt');
  });

  it('9. Renders multi-question report with independent question scores and aggregate score', () => {
    const q1: TechnicalCodingReportQuestionAssessment = {
      question_id: 'q-1',
      question_number: 1,
      question_title: 'Two Sum',
      language: 'python',
      status: 'COMPLETED',
      attempts_count: 1,
      question_score: 8.5,
      submission_history: [],
      qualitative_evaluation: {
        evaluation_status: 'COMPLETED',
        overall_score: 8.5,
        problem_solving_score: 9,
        code_quality_score: 8,
        time_complexity_score: 8,
        space_complexity_score: 9,
      },
    };
    const q2: TechnicalCodingReportQuestionAssessment = {
      question_id: 'q-2',
      question_number: 2,
      question_title: 'Valid Parentheses',
      language: 'javascript',
      status: 'COMPLETED',
      attempts_count: 1,
      question_score: 7.5,
      submission_history: [],
      qualitative_evaluation: {
        evaluation_status: 'COMPLETED',
        overall_score: 7.5,
        problem_solving_score: 8,
        code_quality_score: 7,
        time_complexity_score: 8,
        space_complexity_score: 7,
      },
    };

    const multiReport: TechnicalCodingReportResponse = {
      ...mockCompletedReport,
      coding_round_score: 8.0,
      question_reports: [q1, q2],
    };

    render(<TechnicalCodingReportSection technicalCoding={multiReport} />);

    expect(screen.getByTestId('coding-round-score')).toHaveTextContent('Coding Round Score: 8 / 10');
    const q1Block = screen.getByTestId('question-report-1');
    const q2Block = screen.getByTestId('question-report-2');
    expect(within(q1Block).getByTestId('question-score')).toHaveTextContent('8.5 / 10');
    expect(within(q2Block).getByTestId('question-score')).toHaveTextContent('7.5 / 10');
  });

  it('10. Clipboard API unavailable and empty submissions degrade gracefully', () => {
    Object.defineProperty(navigator, 'clipboard', {
      value: undefined,
      writable: true,
      configurable: true,
    });
    const emptyReport: TechnicalCodingReportResponse = {
      ...mockCompletedReport,
      coding_round_score: null,
      submissions: [],
      selected_submission: null,
      qualitative_evaluation: {
        evaluation_status: 'NOT_STARTED',
        overall_score: null,
        problem_solving_score: null,
        code_quality_score: null,
        time_complexity_score: null,
        space_complexity_score: null,
      },
    };

    render(<TechnicalCodingReportSection technicalCoding={emptyReport} />);
    expect(screen.getByTestId('coding-round-score')).toHaveTextContent('Coding Round Score: Pending');
    expect(
      screen.getByText('No candidate submissions were recorded during this session.')
    ).toBeInTheDocument();
  });

  it('11. SQL/XQuery submission with zero tests, null execution_status, and null deterministic_score renders without claiming execution verification', () => {
    const sqlReport: TechnicalCodingReportResponse = {
      ...mockCompletedReport,
      session_summary: {
        ...mockCompletedReport.session_summary,
        programming_language: 'sql',
      },
      submissions: [
        {
          submission_id: 'sub-sql-1',
          question_id: 'q-sql-1',
          question_number: 1,
          submission_number: 1,
          submitted_at: '2026-11-27T10:15:00Z',
          programming_language: 'sql',
          source_code: 'SELECT id, name FROM users ORDER BY created_at DESC;',
          status: 'GRADED',
          execution_status: null,
          grading_status: null,
          deterministic_score: null,
          total_test_cases: 0,
          passed_test_cases: 0,
          failed_test_cases: 0,
          visible_tests_passed: 0,
          visible_tests_total: 0,
          hidden_tests_passed: 0,
          hidden_tests_total: 0,
          evaluation_status: 'COMPLETED',
          overall_qualitative_score: 8.5,
        },
      ],
      selected_submission: {
        submission_id: 'sub-sql-1',
        question_id: 'q-sql-1',
        question_number: 1,
        submission_number: 1,
        submitted_at: '2026-11-27T10:15:00Z',
        programming_language: 'sql',
        source_code: 'SELECT id, name FROM users ORDER BY created_at DESC;',
        is_latest: true,
        selection_reason: 'latest_submission',
      },
      deterministic_evaluation: {
        deterministic_score: null,
        total_test_cases: 0,
        passed_test_cases: 0,
        failed_test_cases: 0,
        visible_tests_passed: 0,
        visible_tests_total: 0,
        hidden_tests_passed: 0,
        hidden_tests_total: 0,
        grading_status: null,
      },
    };

    render(<TechnicalCodingReportSection technicalCoding={sqlReport} />);

    expect(screen.getByTestId('execution-status-1')).toHaveTextContent('GRADED');
    expect(screen.queryByText(/PASSED/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/execution-verified/i)).not.toBeInTheDocument();
  });
});
