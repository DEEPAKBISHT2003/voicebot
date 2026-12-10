import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { InterviewsList } from '../InterviewsList';
import * as interviewApi from '../../api/interview';
import type { InterviewSession } from '../../types';

// Mock AuthContext
const { mockAuth } = vi.hoisted(() => ({
  mockAuth: {
    user: { id: 'test-admin-id', email: 'admin@voicebot.com', role: 'ADMIN', name: 'Admin User' } as {
      id: string;
      email: string;
      role: string;
      name: string;
    } | null,
    isAuthenticated: true,
  },
}));

vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'test-admin-id', email: 'admin@voicebot.com', role: 'ADMIN', name: 'Admin User' },
    isAuthenticated: true,
  }),
}));

// Mock analytics API functions for InterviewActivityAnalytics integration
vi.mock('../../api/analytics', () => ({
  fetchInterviewSummary: vi.fn().mockResolvedValue({
    success: true,
    data: {
      total_interviews: 10,
      total_duration_seconds: 3600,
      total_duration_minutes: 60,
      formatted_duration: '01:00',
      date_range: { preset: 'all_time', start_date: null, end_date: null, timezone: 'Asia/Kolkata' },
      user: null,
    },
  }),
  fetchEligibleUsers: vi.fn().mockResolvedValue([
    { id: 'user-alice-123', name: 'Alice Developer', email: 'alice@voicebot.com', role: 'USER', is_active: true },
    { id: 'user-bob-456', name: 'Bob Developer', email: 'bob@voicebot.com', role: 'USER', is_active: true },
  ]),
}));

// Mock interview API functions
vi.mock('../../api/interview', () => ({
  listInterviews: vi.fn(),
  getRecordingUrl: vi.fn((id: string) => `/api/interviews/${id}/recording`),
  getResumeUrl: vi.fn((id: string) => `/api/interviews/${id}/resume`),
}));

const createMockSession = (id: string, name: string): InterviewSession => ({
  session_id: id,
  candidate_name: name,
  interviewer: 'Interviewer Dave',
  organizer_email: 'organizer@voicebot.com',
  organizer: 'organizer@voicebot.com',
  timestamp: '2026-10-20T10:00:00Z',
  jd: 'Software Engineer',
  resume: `${name}\nSoftware Engineer Resume`,
  custom_prompt: null,
  transcript: [{ role: 'assistant' as const, text: 'Hello', speaker: 'Interviewer Dave' }],
});

describe('InterviewsList Server-Side Pagination and Navigation', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: {
        queries: {
          retry: false,
          gcTime: 0,
        },
      },
    });
  });

  const renderComponent = () => {
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <InterviewsList />
        </MemoryRouter>
      </QueryClientProvider>
    );
  };

  it('1. Initial request uses page 1 and limit 20', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => ({
      items: [createMockSession('sess-1', 'Alice')],
      page: params?.page ?? 1,
      limit: params?.limit ?? 20,
      total: 1,
      total_pages: 1,
    }));

    renderComponent();

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith({
        page: 1,
        limit: 20,
        search: undefined,
      });
    });

    expect(await screen.findByText('Alice')).toBeInTheDocument();
  });

  it('2. Clicking Next requests the next page', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const page = params?.page ?? 1;
      return {
        items: page === 1 ? [createMockSession('sess-1', 'Alice')] : [createMockSession('sess-2', 'Bob')],
        page,
        limit: params?.limit ?? 20,
        total: 45,
        total_pages: 3,
      };
    });

    renderComponent();

    expect(await screen.findByText('Alice')).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.textContent?.trim() === 'Page 1 of 3')).toBeInTheDocument();

    const nextButton = screen.getByRole('button', { name: /next/i });
    expect(nextButton).not.toBeDisabled();
    fireEvent.click(nextButton);

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith({
        page: 2,
        limit: 20,
        search: undefined,
      });
    });

    expect(await screen.findByText('Bob')).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.textContent?.trim() === 'Page 2 of 3')).toBeInTheDocument();
  });

  it('3. Clicking Previous requests the preceding page', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const page = params?.page ?? 1;
      return {
        items: page === 1 ? [createMockSession('sess-1', 'Alice')] : [createMockSession('sess-2', 'Bob')],
        page,
        limit: params?.limit ?? 20,
        total: 40,
        total_pages: 2,
      };
    });

    renderComponent();

    expect(await screen.findByText('Alice')).toBeInTheDocument();

    // Go to Page 2
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    expect(await screen.findByText('Bob')).toBeInTheDocument();

    // Click Previous
    const prevButton = screen.getByRole('button', { name: /previous/i });
    expect(prevButton).not.toBeDisabled();
    fireEvent.click(prevButton);

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenLastCalledWith({
        page: 1,
        limit: 20,
        search: undefined,
      });
    });

    expect(await screen.findByText('Alice')).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.textContent?.trim() === 'Page 1 of 2')).toBeInTheDocument();
  });

  it('4. Page size is fixed at 20 items per request', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const page = params?.page ?? 1;
      return {
        items: [createMockSession(`sess-${page}`, `Candidate ${page}`)],
        page,
        limit: params?.limit ?? 20,
        total: 60,
        total_pages: 3,
      };
    });

    renderComponent();

    expect(await screen.findByText('Candidate 1')).toBeInTheDocument();

    // Navigate to Page 2
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    expect(await screen.findByText('Candidate 2')).toBeInTheDocument();

    // Verify limit remains fixed at 20
    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenLastCalledWith({
        page: 2,
        limit: 20,
        search: undefined,
      });
    });
  });

  it('5. Changing the search term resets the page to 1 and debounces requests', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const search = params?.search;
      if (search) {
        return {
          items: [createMockSession('sess-99', 'Special Candidate')],
          page: 1,
          limit: params?.limit ?? 20,
          total: 1,
          total_pages: 1,
        };
      }
      return {
        items: [createMockSession('sess-1', 'Alice')],
        page: params?.page ?? 1,
        limit: params?.limit ?? 20,
        total: 10,
        total_pages: 1,
      };
    });

    renderComponent();

    expect(await screen.findByText('Alice')).toBeInTheDocument();

    const searchInput = screen.getByPlaceholderText(/search by candidate/i);
    fireEvent.change(searchInput, { target: { value: 'Special' } });

    await waitFor(
      () => {
        expect(interviewApi.listInterviews).toHaveBeenCalledWith({
          page: 1,
          limit: 20,
          search: 'Special',
        });
      },
      { timeout: 1500 }
    );

    expect(await screen.findByText('Special Candidate')).toBeInTheDocument();
  });

  it('6. Search results and pagination metadata come from the backend', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async () => ({
      items: [
        createMockSession('sess-10', 'Candidate Ten'),
        createMockSession('sess-11', 'Candidate Eleven'),
      ],
      page: 1,
      limit: 20,
      total: 82,
      total_pages: 5,
    }));

    renderComponent();

    expect(await screen.findByText('Candidate Ten')).toBeInTheDocument();
    expect(screen.getByText('Candidate Eleven')).toBeInTheDocument();
    expect(screen.getByText(/82/)).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.textContent?.trim() === 'Page 1 of 5')).toBeInTheDocument();
  });

  it('7. Previous button is disabled on page 1', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async () => ({
      items: [createMockSession('sess-1', 'Alice')],
      page: 1,
      limit: 20,
      total: 30,
      total_pages: 2,
    }));

    renderComponent();

    await screen.findByText('Alice');
    const prevButton = screen.getByRole('button', { name: /previous/i });
    expect(prevButton).toBeDisabled();

    const nextButton = screen.getByRole('button', { name: /next/i });
    expect(nextButton).not.toBeDisabled();
  });

  it('8. Next button is disabled on the last page', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const page = params?.page ?? 1;
      return {
        items: page === 1 ? [createMockSession('sess-1', 'Alice')] : [createMockSession('sess-2', 'Bob')],
        page,
        limit: 20,
        total: 25,
        total_pages: 2,
      };
    });

    renderComponent();

    await screen.findByText('Alice');
    // Navigate to page 2 (last page)
    fireEvent.click(screen.getByRole('button', { name: /next/i }));

    await screen.findByText('Bob');
    const nextButton = screen.getByRole('button', { name: /next/i });
    expect(nextButton).toBeDisabled();

    const prevButton = screen.getByRole('button', { name: /previous/i });
    expect(prevButton).not.toBeDisabled();
  });

  it('9. Empty results render without invalid page indicators', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async () => ({
      items: [],
      page: 1,
      limit: 20,
      total: 0,
      total_pages: 0,
    }));

    renderComponent();

    expect(await screen.findByText('No meeting sessions')).toBeInTheDocument();
    expect(screen.queryByText(/page 1 of/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /next/i })).not.toBeInTheDocument();
  });

  it('10. The 10-second polling behavior remains configured on useQuery', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => ({
      items: [createMockSession('sess-1', 'Alice')],
      page: params?.page ?? 1,
      limit: params?.limit ?? 20,
      total: 1,
      total_pages: 1,
    }));

    renderComponent();

    await screen.findByText('Alice');

    // Inspect the query configured in QueryCache
    const query = queryClient.getQueryCache().find({ queryKey: ['interviews', 1, 20, ''] });
    expect(query).toBeDefined();
    const options = (query?.options || {}) as any;
    // Verify refetchInterval is 10,000ms
    expect(options.refetchInterval).toBe(10000);
    expect(options.staleTime).toBe(10000);
  });

  it('11. Changing search term while on page 3 resets to page 1 with zero transient requests', async () => {
    const requestedCalls: any[] = [];
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      requestedCalls.push({ ...params });
      const page = params?.page ?? 1;
      return {
        items: [createMockSession(`sess-${page}`, `Candidate ${page}`)],
        page,
        limit: 20,
        total: 100,
        total_pages: 5,
      };
    });

    renderComponent();

    expect(await screen.findByText('Candidate 1')).toBeInTheDocument();

    // Navigate to Page 3
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    expect(await screen.findByText('Candidate 2')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    expect(await screen.findByText('Candidate 3')).toBeInTheDocument();

    requestedCalls.length = 0; // Clear history

    // Now type into search input while on Page 3
    const searchInput = screen.getByPlaceholderText(/search by candidate/i);
    fireEvent.change(searchInput, { target: { value: 'Zeta' } });

    // Wait for debounced search
    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith({
        page: 1,
        limit: 20,
        search: 'Zeta',
      });
    });

    // Verify no transient call occurred with page: 3 and search: 'Zeta'
    const invalidTransientCalls = requestedCalls.filter(
      (c) => c.page === 3 && c.search === 'Zeta'
    );
    expect(invalidTransientCalls).toHaveLength(0);
  });

  it('12. Clearing search via clear button resets search and recovers page 1', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => ({
      items: [createMockSession('sess-1', params?.search ? 'Filtered Candidate' : 'Default Candidate')],
      page: params?.page ?? 1,
      limit: 20,
      total: 1,
      total_pages: 1,
    }));

    renderComponent();

    expect(await screen.findByText('Default Candidate')).toBeInTheDocument();

    // Type search
    const searchInput = screen.getByPlaceholderText(/search by candidate/i);
    fireEvent.change(searchInput, { target: { value: 'Filtered' } });

    expect(await screen.findByText('Filtered Candidate', {}, { timeout: 3000 })).toBeInTheDocument();

    // Click clear button (X)
    const clearButton = screen.getByLabelText('Clear search');
    expect(clearButton).toBeInTheDocument();
    fireEvent.click(clearButton);

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenLastCalledWith({
        page: 1,
        limit: 20,
        search: undefined,
      });
    });

    expect(await screen.findByText('Default Candidate')).toBeInTheDocument();
  });

  it('13. Automatic page recovery when total_pages decreases below currentPage', async () => {
    let currentTotal = 60; // 3 pages of 20
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const page = params?.page ?? 1;
      const totalPages = Math.ceil(currentTotal / 20);
      return {
        items: [createMockSession(`sess-${page}`, `Item on Page ${page}`)],
        page,
        limit: 20,
        total: currentTotal,
        total_pages: totalPages,
      };
    });

    renderComponent();

    // Go to page 3
    fireEvent.click(await screen.findByRole('button', { name: /next/i }));
    expect(await screen.findByText('Item on Page 2')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    expect(await screen.findByText('Item on Page 3')).toBeInTheDocument();

    // Simulate record deletion where total drops from 60 to 15 (only 1 page remains)
    currentTotal = 15;
    // Trigger refetch by re-querying
    queryClient.invalidateQueries({ queryKey: ['interviews'] });

    // Component should detect currentPage (3) > totalPages (1) and safely recover to page 1
    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenLastCalledWith({
        page: 1,
        limit: 20,
        search: undefined,
      });
    });

    expect(await screen.findByText('Item on Page 1')).toBeInTheDocument();
  });
});

describe('InterviewsList Component - Live Status & Actions Restriction', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
      },
    });
  });

  const renderWithProviders = () => {
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <InterviewsList />
        </MemoryRouter>
      </QueryClientProvider>
    );
  };

  it('displays ONGOING badge, disables View & Results buttons, and shows "Live interview in progress" message when session is_ongoing', async () => {
    const ongoingSession: InterviewSession = {
      session_id: '11111111-2222-3333-4444-555555555555',
      timestamp: '2026-10-21T10:00:00Z',
      candidate_name: 'John Doe',
      interviewer: 'Jane Interviewer',
      organizer_email: 'admin@voicebot.com',
      organizer: 'admin@voicebot.com',
      jd: 'Senior Python Engineer',
      resume: 'John Doe resume',
      custom_prompt: '',
      transcript: [],
      is_ongoing: true,
    };

    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [ongoingSession],
      page: 1,
      limit: 20,
      total: 1,
      total_pages: 1,
    });

    renderWithProviders();

    await waitFor(() => {
      expect(screen.getByText('John Doe')).toBeInTheDocument();
    });

    // 1. Check for ONGOING badge
    const badge = screen.getByText('ONGOING');
    expect(badge).toBeInTheDocument();
    expect(badge.className).toContain('bg-amber-50');

    // 2. Check for informational message
    expect(screen.getByText('Live interview in progress')).toBeInTheDocument();

    // 3. Ensure View and Results buttons are NOT rendered
    expect(screen.queryByRole('button', { name: /view/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /results/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /resume/i })).toBeNull();
  });

  it('displays "No Transcript" badge and renders View & Results buttons when interview is ended without transcript', async () => {
    const noTranscriptSession: InterviewSession = {
      session_id: '22222222-3333-4444-5555-666666666666',
      timestamp: '2026-10-21T09:00:00Z',
      candidate_name: 'Alice Smith',
      interviewer: 'Bob Interviewer',
      organizer_email: 'admin@voicebot.com',
      organizer: 'admin@voicebot.com',
      jd: 'Frontend Developer',
      resume: 'Alice Smith resume',
      custom_prompt: '',
      transcript: [],
      is_ongoing: false,
    };

    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [noTranscriptSession],
      page: 1,
      limit: 20,
      total: 1,
      total_pages: 1,
    });

    renderWithProviders();

    await waitFor(() => {
      expect(screen.getByText('Alice Smith')).toBeInTheDocument();
    });

    // 1. Check for No Transcript badge
    expect(screen.getByText('No Transcript')).toBeInTheDocument();
    expect(screen.queryByText('ONGOING')).toBeNull();

    // 2. Informational live message should NOT be present
    expect(screen.queryByText('Live interview in progress')).toBeNull();

    // 3. View and Results buttons SHOULD be present
    expect(screen.getByRole('button', { name: /view/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /results/i })).toBeInTheDocument();
  });

  it('displays "Completed" badge and renders View & Results buttons when session has transcript and is not ongoing', async () => {
    const completedSession: InterviewSession = {
      session_id: '33333333-4444-5555-6666-777777777777',
      timestamp: '2026-10-21T08:00:00Z',
      candidate_name: 'Carol White',
      interviewer: 'David Interviewer',
      organizer_email: 'admin@voicebot.com',
      organizer: 'admin@voicebot.com',
      jd: 'Fullstack Dev',
      resume: 'Carol White resume',
      custom_prompt: '',
      transcript: [
        { speaker: 'Interviewer', text: 'Hello Carol' },
        { speaker: 'Carol', text: 'Hi, happy to be here' },
      ],
      is_ongoing: false,
    };

    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [completedSession],
      page: 1,
      limit: 20,
      total: 1,
      total_pages: 1,
    });

    renderWithProviders();

    await waitFor(() => {
      expect(screen.getByText('Carol White')).toBeInTheDocument();
    });

    // 1. Check for Completed badge
    expect(screen.getByText('Completed')).toBeInTheDocument();
    expect(screen.queryByText('ONGOING')).toBeNull();
    expect(screen.queryByText('No Transcript')).toBeNull();

    // 2. Buttons should be present
    expect(screen.getByRole('button', { name: /view/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /results/i })).toBeInTheDocument();
  });
});

describe('InterviewsList Header Badges', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    mockAuth.user = { id: 'test-admin-id', email: 'admin@voicebot.com', role: 'ADMIN', name: 'Admin User' };
    mockAuth.isAuthenticated = true;
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
      },
    });
  });

  const renderComponent = () => {
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <InterviewsList />
        </MemoryRouter>
      </QueryClientProvider>
    );
  };

  it('does not render "Admin View (All Meetings)" badge for admin user', async () => {
    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [],
      page: 1,
      limit: 20,
      total: 0,
      total_pages: 0,
    });

    renderComponent();

    expect(screen.getByText('Interviews & Meetings Directory')).toBeInTheDocument();
    expect(screen.queryByText('Admin View (All Meetings)')).toBeNull();
  });

  it('renders "My Organized Meetings" badge and not "Admin View (All Meetings)" for non-admin user', async () => {
    mockAuth.user = { id: 'test-user-id', email: 'user@voicebot.com', role: 'MEMBER', name: 'Non-Admin User' };
    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [],
      page: 1,
      limit: 20,
      total: 0,
      total_pages: 0,
    });

    renderComponent();

    expect(screen.getByText('Interviews & Meetings Directory')).toBeInTheDocument();
    expect(screen.getByText('My Organized Meetings')).toBeInTheDocument();
    expect(screen.queryByText('Admin View (All Meetings)')).toBeNull();
  });
});

describe('InterviewsList Filter Synchronization with Summary Metrics', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: {
        queries: {
          retry: false,
          gcTime: 0,
        },
      },
    });

    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [createMockSession('sess-1', 'Default Candidate')],
      page: 1,
      limit: 20,
      total: 1,
      total_pages: 1,
    });
  });

  const renderComponent = () => {
    return render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <InterviewsList />
        </MemoryRouter>
      </QueryClientProvider>
    );
  };

  it('1. Changing Track For dropdown updates directory table with selected user_id and resets to page 1', async () => {
    renderComponent();

    expect(await screen.findByText('Default Candidate')).toBeInTheDocument();

    const userSelect = (await screen.findByLabelText('Track activity for user')) as HTMLSelectElement;
    expect(userSelect).toBeInTheDocument();

    // Select Alice
    fireEvent.change(userSelect, { target: { value: 'user-alice-123' } });

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith(
        expect.objectContaining({
          page: 1,
          limit: 20,
          user_id: 'user-alice-123',
        })
      );
    });
  });

  it('2. Changing Date Range dropdown updates directory table with preset and timezone', async () => {
    renderComponent();

    expect(await screen.findByText('Default Candidate')).toBeInTheDocument();

    const dateSelect = screen.getByLabelText('Date Range Filter') as HTMLSelectElement;
    expect(dateSelect).toBeInTheDocument();

    // Select this_week
    fireEvent.change(dateSelect, { target: { value: 'this_week' } });

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith(
        expect.objectContaining({
          page: 1,
          limit: 20,
          preset: 'this_week',
        })
      );
    });
  });

  it('3. Changing filter while on page 2 resets page to 1 and requests filtered dataset', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const page = params?.page ?? 1;
      return {
        items: [createMockSession(`sess-${page}`, `Candidate Page ${page}`)],
        page,
        limit: 20,
        total: 40,
        total_pages: 2,
      };
    });

    renderComponent();

    expect(await screen.findByText('Candidate Page 1')).toBeInTheDocument();

    // Click Next to navigate to Page 2
    const nextBtn = screen.getByRole('button', { name: /next page/i });
    fireEvent.click(nextBtn);

    expect(await screen.findByText('Candidate Page 2')).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.textContent?.trim() === 'Page 2 of 2')).toBeInTheDocument();

    // Now change Date Range to 'today'
    const dateSelect = screen.getByLabelText('Date Range Filter');
    fireEvent.change(dateSelect, { target: { value: 'today' } });

    // Table should reset to page 1 and query with preset: 'today'
    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith(
        expect.objectContaining({
          page: 1,
          preset: 'today',
        })
      );
    });
  });

  it('4. Resetting filters restores All Time and All Users without filter parameters', async () => {
    renderComponent();

    expect(await screen.findByText('Default Candidate')).toBeInTheDocument();

    const dateSelect = screen.getByLabelText('Date Range Filter');
    fireEvent.change(dateSelect, { target: { value: 'today' } });

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith(
        expect.objectContaining({ preset: 'today' })
      );
    });

    // Click Reset button
    const resetBtn = await screen.findByTitle('Reset filters to All Time & All Users');
    fireEvent.click(resetBtn);

    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenCalledWith({
        page: 1,
        limit: 20,
        search: undefined,
      });
    });
  });

  it('5. Empty state displays helpful message when active filters match 0 results', async () => {
    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [],
      page: 1,
      limit: 20,
      total: 0,
      total_pages: 0,
    });

    renderComponent();

    const dateSelect = screen.getByLabelText('Date Range Filter');
    fireEvent.change(dateSelect, { target: { value: 'yesterday' } });

    expect(await screen.findByText('No matching records')).toBeInTheDocument();
    expect(
      screen.getByText('No interview sessions match the selected filters. Try choosing a different date range or user.')
    ).toBeInTheDocument();
  });
});

describe('InterviewsList Shared Co-Interviewer Badge Layout', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false, gcTime: 0 },
      },
    });
  });

  const renderComponent = () =>
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <InterviewsList />
        </MemoryRouter>
      </QueryClientProvider>
    );

  it('renders Shared Co-Interviewer badge inside its own Status cell without overlapping View/Results actions', async () => {
    const sharedSession: InterviewSession = {
      ...createMockSession('shared-sess-1', 'Shared Candidate'),
      is_shared: true,
      access_role: 'CO_INTERVIEWER',
      is_ongoing: false,
    };

    vi.mocked(interviewApi.listInterviews).mockResolvedValue({
      items: [sharedSession],
      page: 1,
      limit: 20,
      total: 1,
      total_pages: 1,
    });

    renderComponent();

    expect(await screen.findByText('Shared Candidate')).toBeInTheDocument();

    const sharedBadge = screen.getByTitle('Shared • Co-Interviewer');
    expect(sharedBadge).toBeInTheDocument();
    expect(sharedBadge).toHaveTextContent('Shared');
    expect(sharedBadge).toHaveTextContent('Co-Interviewer');
    expect(sharedBadge).toHaveClass('max-w-full', 'overflow-hidden', 'whitespace-nowrap');

    const statusCell = sharedBadge.closest('td');
    expect(statusCell).toHaveClass('overflow-hidden');

    const viewBtn = screen.getByRole('button', { name: /view/i });
    const resultsBtn = screen.getByRole('button', { name: /results/i });
    expect(viewBtn).toBeInTheDocument();
    expect(resultsBtn).toBeInTheDocument();

    const actionsCell = viewBtn.closest('td');
    expect(actionsCell).not.toBe(statusCell);
    expect(actionsCell).toHaveClass('overflow-hidden');
  });
});
