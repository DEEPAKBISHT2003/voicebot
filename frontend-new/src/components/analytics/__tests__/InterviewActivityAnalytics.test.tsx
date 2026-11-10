import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { InterviewActivityAnalytics } from '../InterviewActivityAnalytics';
import * as analyticsApi from '../../../api/analytics';
import * as authContext from '../../../context/AuthContext';

vi.mock('../../../api/analytics', () => ({
  fetchInterviewSummary: vi.fn(),
  fetchEligibleUsers: vi.fn(),
}));

describe('InterviewActivityAnalytics Component', () => {
  let queryClient: QueryClient;

  const mockAdminUser = {
    id: 'admin-uuid-123',
    email: 'admin@voicebot.com',
    name: 'Ankit Kumar',
    role: 'ADMIN',
  };

  const mockRegularUser = {
    id: 'user-uuid-456',
    email: 'user@voicebot.com',
    name: 'Regular Developer',
    role: 'USER',
  };

  const mockSummarySuccess = {
    success: true,
    data: {
      total_interviews: 42,
      total_duration_seconds: 91800,
      total_duration_minutes: 1530,
      formatted_duration: '25:30',
      date_range: {
        preset: 'all_time',
        start_date: null,
        end_date: null,
        timezone: 'Asia/Kolkata',
      },
      user: null,
    },
  };

  const mockEligibleUsers = [
    {
      id: 'admin-uuid-123',
      name: 'Ankit Kumar',
      email: 'admin@voicebot.com',
      role: 'ADMIN',
      is_active: true,
    },
    {
      id: 'admin-uuid-999',
      name: 'Admin Two',
      email: 'admin2@voicebot.com',
      role: 'ADMIN',
      is_active: true,
    },
    {
      id: 'user-uuid-456',
      name: 'Regular Developer',
      email: 'user@voicebot.com',
      role: 'USER',
      is_active: true,
    },
  ];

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

    vi.spyOn(authContext, 'useAuth').mockReturnValue({
      user: mockAdminUser as any,
      token: 'mock-token',
      login: vi.fn(),
      logout: vi.fn(),
      isLoading: false,
      isAuthenticated: true,
    });

    vi.mocked(analyticsApi.fetchInterviewSummary).mockResolvedValue(mockSummarySuccess);
    vi.mocked(analyticsApi.fetchEligibleUsers).mockResolvedValue(mockEligibleUsers);
  });

  const renderComponent = () => {
    return render(
      <QueryClientProvider client={queryClient}>
        <InterviewActivityAnalytics />
      </QueryClientProvider>
    );
  };

  it('renders both KPI cards with correct metric values', async () => {
    renderComponent();

    // Verify card titles
    expect(screen.getByText('Total Interviews')).toBeInTheDocument();
    expect(screen.getByText('Total Interview Duration')).toBeInTheDocument();

    // Wait for query to complete and verify formatted values
    await waitFor(() => {
      expect(screen.getByText('42')).toBeInTheDocument();
      expect(screen.getByText('25:30')).toBeInTheDocument();
    });
  });

  it('provides all required date presets in the dropdown', async () => {
    renderComponent();

    const dateSelect = screen.getByLabelText('Date Range Filter') as HTMLSelectElement;
    expect(dateSelect).toBeInTheDocument();

    const options = Array.from(dateSelect.options).map((opt) => opt.value);
    expect(options).toEqual([
      'today',
      'yesterday',
      'this_week',
      'this_month',
      'all_time',
      'custom',
    ]);
  });

  it('changing date preset triggers analytics refresh with new preset', async () => {
    renderComponent();

    await waitFor(() => {
      expect(screen.getByText('42')).toBeInTheDocument();
    });

    const dateSelect = screen.getByLabelText('Date Range Filter');
    fireEvent.change(dateSelect, { target: { value: 'this_week' } });

    await waitFor(() => {
      expect(analyticsApi.fetchInterviewSummary).toHaveBeenCalledWith(
        expect.objectContaining({ preset: 'this_week' })
      );
    });
  });

  it('custom date range validation: shows error when start > end', async () => {
    renderComponent();

    const dateSelect = screen.getByLabelText('Date Range Filter');
    fireEvent.change(dateSelect, { target: { value: 'custom' } });

    // Drawer inputs should appear
    const startInput = screen.getByLabelText('Start Date:');
    const endInput = screen.getByLabelText('End Date:');
    const applyButton = screen.getByRole('button', { name: 'Apply' });

    // Enter start later than end
    fireEvent.change(startInput, { target: { value: '2026-11-05' } });
    fireEvent.change(endInput, { target: { value: '2026-11-01' } });
    fireEvent.click(applyButton);

    expect(screen.getByRole('alert')).toHaveTextContent('Start date cannot be later than end date.');
  });

  it('custom date range validation: rejects future dates', async () => {
    renderComponent();

    const dateSelect = screen.getByLabelText('Date Range Filter');
    fireEvent.change(dateSelect, { target: { value: 'custom' } });

    const startInput = screen.getByLabelText('Start Date:');
    const endInput = screen.getByLabelText('End Date:');
    const applyButton = screen.getByRole('button', { name: 'Apply' });

    // Future date
    fireEvent.change(startInput, { target: { value: '2026-11-01' } });
    fireEvent.change(endInput, { target: { value: '2099-12-31' } });
    fireEvent.click(applyButton);

    expect(screen.getByRole('alert')).toHaveTextContent('Future dates are not permitted.');
  });

  it('custom date range apply: triggers query with start_date and end_date', async () => {
    renderComponent();

    const dateSelect = screen.getByLabelText('Date Range Filter');
    fireEvent.change(dateSelect, { target: { value: 'custom' } });

    const startInput = screen.getByLabelText('Start Date:');
    const endInput = screen.getByLabelText('End Date:');
    const applyButton = screen.getByRole('button', { name: 'Apply' });

    fireEvent.change(startInput, { target: { value: '2026-11-01' } });
    fireEvent.change(endInput, { target: { value: '2026-11-05' } });
    fireEvent.click(applyButton);

    await waitFor(() => {
      expect(analyticsApi.fetchInterviewSummary).toHaveBeenCalledWith(
        expect.objectContaining({
          preset: 'custom',
          start_date: '2026-11-01',
          end_date: '2026-11-05',
        })
      );
    });
  });

  it('admin user selection dropdown is visible to ADMIN and includes current admin, other admins, and regular users', async () => {
    renderComponent();

    await waitFor(() => {
      expect(screen.getByText(/Admin Two/)).toBeInTheDocument();
    });

    const userSelect = screen.getByLabelText('Track activity for user') as HTMLSelectElement;
    expect(userSelect).toBeInTheDocument();

    const optionTexts = Array.from(userSelect.options).map((o) => o.text);
    // Should contain All Users
    expect(optionTexts).toContain('All Users');
    // Should contain Current Admin with marker
    expect(optionTexts.some((t) => t.includes('Ankit Kumar') && t.includes('(Current User)'))).toBe(true);
    // Should contain Other Admin
    expect(optionTexts.some((t) => t.includes('Admin Two'))).toBe(true);
    // Should contain Regular User
    expect(optionTexts.some((t) => t.includes('Regular Developer'))).toBe(true);
  });

  it('selecting a specific user in admin dropdown updates query parameters and refreshes KPIs', async () => {
    renderComponent();

    await waitFor(() => {
      expect(screen.getByText(/Regular Developer/)).toBeInTheDocument();
    });

    const userSelect = screen.getByLabelText('Track activity for user');
    fireEvent.change(userSelect, { target: { value: 'user-uuid-456' } });

    await waitFor(() => {
      expect(analyticsApi.fetchInterviewSummary).toHaveBeenCalledWith(
        expect.objectContaining({
          user_id: 'user-uuid-456',
        })
      );
    });
  });

  it('admin user selection dropdown is NOT rendered for regular USER', async () => {
    vi.spyOn(authContext, 'useAuth').mockReturnValue({
      user: mockRegularUser as any,
      token: 'mock-token',
      login: vi.fn(),
      logout: vi.fn(),
      isLoading: false,
      isAuthenticated: true,
    });

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText('Total Interviews')).toBeInTheDocument();
    });

    // Admin user selector container must NOT be in the DOM
    expect(screen.queryByTestId('admin-user-selector-container')).toBeNull();
    expect(screen.queryByLabelText('Track activity for user')).toBeNull();
  });

  it('displays error alert with retry button when analytics fetch fails', async () => {
    vi.mocked(analyticsApi.fetchInterviewSummary).mockRejectedValueOnce(new Error('Network failure'));

    renderComponent();

    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });

    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('handles empty state (0 interviews, 00:00 duration) gracefully', async () => {
    vi.mocked(analyticsApi.fetchInterviewSummary).mockResolvedValueOnce({
      success: true,
      data: {
        total_interviews: 0,
        total_duration_seconds: 0,
        total_duration_minutes: 0,
        formatted_duration: '00:00',
        date_range: {
          preset: 'today',
          start_date: '2026-11-06',
          end_date: '2026-11-06',
          timezone: 'Asia/Kolkata',
        },
        user: null,
      },
    });

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText('0')).toBeInTheDocument();
      expect(screen.getByText('00:00')).toBeInTheDocument();
    });
  });
});
