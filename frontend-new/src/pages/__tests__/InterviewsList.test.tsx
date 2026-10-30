import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { InterviewsList } from '../InterviewsList';
import * as interviewApi from '../../api/interview';

// Mock AuthContext
vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'test-admin-id', email: 'admin@voicebot.com', role: 'ADMIN', name: 'Admin User' },
    isAuthenticated: true,
  }),
}));

// Mock interview API functions
vi.mock('../../api/interview', () => ({
  listInterviews: vi.fn(),
  getRecordingUrl: vi.fn((id) => `/api/interviews/${id}/recording`),
  getResumeUrl: vi.fn((id) => `/api/interviews/${id}/resume`),
}));

const createMockSession = (id: string, name: string) => ({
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

  it('4. Changing the page size resets the page to 1', async () => {
    vi.mocked(interviewApi.listInterviews).mockImplementation(async (params) => {
      const page = params?.page ?? 1;
      const limit = params?.limit ?? 20;
      return {
        items: [createMockSession(`sess-${page}-${limit}`, `Candidate ${page}`)],
        page,
        limit,
        total: 60,
        total_pages: Math.ceil(60 / limit),
      };
    });

    renderComponent();

    expect(await screen.findByText('Candidate 1')).toBeInTheDocument();

    // First go to Page 2
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    expect(await screen.findByText('Candidate 2')).toBeInTheDocument();

    // Change page size to 50
    const select = screen.getByRole('combobox');
    fireEvent.change(select, { target: { value: '50' } });

    // Should reset to page 1 with limit 50
    await waitFor(() => {
      expect(interviewApi.listInterviews).toHaveBeenLastCalledWith({
        page: 1,
        limit: 50,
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

    expect(await screen.findByText('Filtered Candidate')).toBeInTheDocument();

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
