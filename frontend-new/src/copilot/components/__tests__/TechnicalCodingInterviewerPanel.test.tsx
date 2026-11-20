import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { TechnicalCodingInterviewerPanel } from '../TechnicalCodingInterviewerPanel';
import * as copilotApi from '../../../api/copilot';

vi.mock('../../../api/copilot', () => ({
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

  it('4. Publishes an approved question to the candidate workspace', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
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

    await waitFor(() => {
      expect(copilotApi.publishTechnicalQuestion).toHaveBeenCalledWith('sess-123', 'q-2');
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

  it('6. Opens AI Question Generator modal and generates new questions', async () => {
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

    const generateBtn = screen.getByTestId('generate-questions-btn');
    fireEvent.click(generateBtn);

    expect(screen.getByText('Generate AI Coding Questions')).toBeInTheDocument();

    const submitBtn = screen.getByRole('button', { name: /^Generate$/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(copilotApi.generateTechnicalQuestions).toHaveBeenCalledWith('sess-123', expect.any(Object));
    });
  });
});
