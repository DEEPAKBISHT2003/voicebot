import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { UsageDashboard } from '../UsageDashboard';
import * as usageApi from '../../api/usage';
import type { UsageSummary, BalanceResponse, UsageSessionListResponse } from '../../types/usage';

vi.mock('../../api/usage', () => ({
  getUsageBalance: vi.fn(),
  getUsageSummary: vi.fn(),
  getUsageSessions: vi.fn(),
  getUsageSessionDetail: vi.fn(),
}));

describe('UsageDashboard - Multi-Provider Metric Mapping (Phase 3)', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
      },
    });
  });

  const renderDashboard = () => {
    return render(
      <QueryClientProvider client={queryClient}>
        <UsageDashboard />
      </QueryClientProvider>
    );
  };

  it('renders Total LLM Consumption using all-provider total_cost_usd ($0.70) rather than DeepSeek-only balance_consumed_usd ($0.50)', async () => {
    const mockBalance: BalanceResponse = {
      is_available: true,
      balance: 45.25,
      currency: 'USD',
      total_balance: '45.25',
      granted_balance: '10.00',
      topped_up_balance: '35.25',
      balance_infos: [],
      source: 'deepseek',
      cached: false,
      retrieved_at: '2026-10-27T10:00:00Z',
    };

    const mockSummary: UsageSummary = {
      total_cost_usd: 0.70, // All-provider total (DeepSeek $0.50 + Groq $0.20)
      balance_consumed_usd: 0.50, // DeepSeek only
      deepseek_cost_usd: 0.50,
      groq_cost_usd: 0.20,
      total_tokens: 3500,
      prompt_tokens: 2500,
      completion_tokens: 1000,
      total_llm_calls: 5,
      deepseek_llm_calls: 3,
      groq_llm_calls: 2,
      total_meeting_duration_seconds: 1800,
      total_meeting_duration_minutes: 30.0,
      total_sessions: 2,
      sessions_with_usage: 2,
      stage_breakdown: [],
    };

    const mockSessions: UsageSessionListResponse = {
      items: [
        {
          session_id: '11111111-2222-3333-4444-555555555555',
          timestamp: '2026-10-27T09:00:00Z',
          meeting_started_at: '2026-10-27T09:00:00Z',
          meeting_ended_at: '2026-10-27T09:30:00Z',
          meeting_duration_seconds: 1800,
          meeting_duration_minutes: 30.0,
          total_tokens: 3500,
          prompt_tokens: 2500,
          completion_tokens: 1000,
          total_cost_usd: 0.70,
          llm_call_count: 5,
        },
      ],
      page: 1,
      limit: 20,
      total: 1,
      total_pages: 1,
    };

    vi.mocked(usageApi.getUsageBalance).mockResolvedValue(mockBalance);
    vi.mocked(usageApi.getUsageSummary).mockResolvedValue(mockSummary);
    vi.mocked(usageApi.getUsageSessions).mockResolvedValue(mockSessions);

    renderDashboard();

    // 1. Live DeepSeek Balance Card displays $45.25
    await waitFor(() => {
      expect(screen.getByText('$45.25')).toBeDefined();
    });

    // 2. Total LLM Consumption card and session row both reconcile to $0.70
    expect(screen.getAllByText('Total LLM Consumption').length).toBeGreaterThanOrEqual(1);
    const costElements = screen.getAllByText('$0.70');
    expect(costElements.length).toBe(2); // Card 2 + Session table row reconcile!

    // 3. DeepSeek Consumption card header and value $0.50 (in Card 3 and Card 2 sub-breakdown)
    expect(screen.getAllByText('DeepSeek Consumption').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('$0.50').length).toBe(2);

    // 4. All-provider tokens and calls shown under Total Consumption card
    expect(screen.getByText(/3,500 tokens \(5 calls\)/)).toBeDefined();

    // 5. Provider breakdown line displays DeepSeek and Groq subtotals
    expect(screen.getByText(/DeepSeek:/)).toBeDefined();
    expect(screen.getByText(/Groq:/)).toBeDefined();
  });
});
