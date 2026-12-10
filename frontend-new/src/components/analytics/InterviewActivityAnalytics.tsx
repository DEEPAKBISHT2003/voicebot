import React, { useState, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Calendar,
  Clock,
  Video,
  User as UserIcon,
  RefreshCw,
  AlertCircle,
  RotateCcw,
} from 'lucide-react';
import { Card } from '../Card';
import { Button } from '../Button';
import { Skeleton } from '../Loader';
import { useAuth } from '../../context/AuthContext';
import { fetchInterviewSummary, fetchEligibleUsers } from '../../api/analytics';
import type { AnalyticsDatePreset, EligibleUserOption } from '../../types/analytics';
import { formatDateIST } from '../../utils/dateTime';

export interface InterviewActivityAnalyticsProps {
  onFilterChange?: (filters: {
    preset: AnalyticsDatePreset;
    startDate?: string;
    endDate?: string;
    userId?: string;
  }) => void;
}

export const InterviewActivityAnalytics: React.FC<InterviewActivityAnalyticsProps> = ({ onFilterChange }) => {
  const { user } = useAuth();
  const isAdmin = user?.role === 'ADMIN' || user?.role === 'SUPERADMIN';

  // Preset & Range State
  const [selectedPreset, setSelectedPreset] = useState<AnalyticsDatePreset>('all_time');
  const [customStartDate, setCustomStartDate] = useState<string>('');
  const [customEndDate, setCustomEndDate] = useState<string>('');
  const [customError, setCustomError] = useState<string | null>(null);
  const [appliedCustomRange, setAppliedCustomRange] = useState<{ start: string; end: string } | null>(null);

  // Admin Selected User (defaults to "all" for system-wide view, or can select self or others)
  const [selectedUserId, setSelectedUserId] = useState<string>('all');

  // Resolved application timezone
  const appTimezone = useMemo(() => {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Kolkata';
    } catch {
      return 'Asia/Kolkata';
    }
  }, []);

  // Today ISO string for max-date validation
  const todayIso = useMemo(() => {
    return new Date().toISOString().split('T')[0];
  }, []);

  // 1. Fetch Eligible Users for Admin Selection Dropdown (Admin only)
  const { data: eligibleUsers = [], isLoading: isLoadingUsers } = useQuery<EligibleUserOption[]>({
    queryKey: ['eligible-users-analytics'],
    queryFn: fetchEligibleUsers,
    enabled: isAdmin,
    staleTime: 60000,
  });

  // 2. Fetch Interview Activity Analytics Summary
  const queryParams = useMemo(() => {
    const p: {
      preset?: AnalyticsDatePreset;
      start_date?: string;
      end_date?: string;
      user_id?: string;
      timezone: string;
    } = {
      timezone: appTimezone,
    };

    if (selectedPreset === 'custom') {
      if (appliedCustomRange) {
        p.preset = 'custom';
        p.start_date = appliedCustomRange.start;
        p.end_date = appliedCustomRange.end;
      } else {
        // Fallback to all_time if custom dates haven't been applied yet
        p.preset = 'all_time';
      }
    } else {
      p.preset = selectedPreset;
    }

    if (isAdmin && selectedUserId && selectedUserId !== 'all') {
      p.user_id = selectedUserId;
    }

    return p;
  }, [selectedPreset, appliedCustomRange, isAdmin, selectedUserId, appTimezone]);

  const {
    data: summaryResponse,
    isLoading: isLoadingSummary,
    isFetching: isFetchingSummary,
    isError: isErrorSummary,
    error: summaryError,
    refetch: refetchSummary,
  } = useQuery({
    queryKey: ['interview-activity-summary', queryParams],
    queryFn: () => fetchInterviewSummary(queryParams),
    staleTime: 15000,
  });

  const summaryData = summaryResponse?.data;

  // Handle Preset Changes
  const handlePresetChange = (newPreset: AnalyticsDatePreset) => {
    setSelectedPreset(newPreset);
    setCustomError(null);
    if (newPreset !== 'custom') {
      setAppliedCustomRange(null);
      onFilterChange?.({
        preset: newPreset,
        startDate: undefined,
        endDate: undefined,
        userId: selectedUserId,
      });
    }
  };

  // Handle Custom Date Range Apply
  const handleApplyCustom = () => {
    if (!customStartDate || !customEndDate) {
      setCustomError('Please select both start and end dates.');
      return;
    }
    if (customStartDate > customEndDate) {
      setCustomError('Start date cannot be later than end date.');
      return;
    }
    if (customEndDate > todayIso) {
      setCustomError('Future dates are not permitted.');
      return;
    }
    setCustomError(null);
    setAppliedCustomRange({
      start: customStartDate,
      end: customEndDate,
    });
    onFilterChange?.({
      preset: 'custom',
      startDate: customStartDate,
      endDate: customEndDate,
      userId: selectedUserId,
    });
  };

  // Format date range indicator
  const dateRangeIndicator = useMemo(() => {
    if (!summaryData?.date_range) return '';
    const { start_date, end_date, preset } = summaryData.date_range;
    if (preset === 'all_time' || (!start_date && !end_date)) {
      return 'All historical records';
    }
    if (start_date && end_date) {
      if (start_date === end_date) {
        return formatDateIST(start_date);
      }
      return `${formatDateIST(start_date)} – ${formatDateIST(end_date)}`;
    }
    return '';
  }, [summaryData]);

  // Selected user display label
  const selectedUserLabel = useMemo(() => {
    if (!isAdmin) return null;
    if (selectedUserId === 'all') return 'All Users';
    const match = eligibleUsers.find((u) => u.id === selectedUserId);
    if (match) {
      return match.name || match.email;
    }
    return 'Selected User';
  }, [isAdmin, selectedUserId, eligibleUsers]);

  return (
    <div className="space-y-4" data-testid="interview-activity-analytics-section">
      {/* Analytics Header & Controls Bar */}
      <div className="p-4 bg-white rounded-xl border border-border-gray shadow-xs space-y-3">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
          {/* Title and Active Range Indicator */}
          <div>
            <h2 className="text-base font-bold text-primary flex items-center gap-2">
              <span>Interview Activity Analytics</span>
              {isFetchingSummary && (
                <RefreshCw className="h-3.5 w-3.5 text-primary animate-spin" aria-label="Refreshing..." />
              )}
            </h2>
            <p className="text-xs text-muted-gray mt-0.5">
              Track conducted interview volume and cumulative duration.
              {dateRangeIndicator && (
                <span className="ml-1.5 font-medium text-primary">({dateRangeIndicator})</span>
              )}
            </p>
          </div>

          {/* Filters Bar: Date Range Dropdown & Admin User Dropdown */}
          <div className="flex items-center flex-wrap gap-2.5">
            {/* Admin User Selection Dropdown (Visible ONLY for Administrators) */}
            {isAdmin && (
              <div className="flex items-center gap-1.5" data-testid="admin-user-selector-container">
                <UserIcon className="h-4 w-4 text-primary" />
                <label htmlFor="admin-user-select" className="text-xs font-semibold text-primary whitespace-nowrap">
                  Track For:
                </label>
                <select
                  id="admin-user-select"
                  aria-label="Track activity for user"
                  value={selectedUserId}
                  onChange={(e) => {
                    const newUid = e.target.value;
                    setSelectedUserId(newUid);
                    onFilterChange?.({
                      preset: selectedPreset,
                      startDate: appliedCustomRange?.start,
                      endDate: appliedCustomRange?.end,
                      userId: newUid,
                    });
                  }}
                  className="h-9 px-3 py-1.5 text-xs font-medium border border-border-gray rounded-lg bg-white text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary cursor-pointer shadow-xs max-w-[200px] truncate"
                  disabled={isLoadingUsers}
                >
                  <option value="all">All Users</option>
                  {/* Current Admin User First */}
                  {user && (
                    <option value={user.id}>
                      {user.name || user.email} (Current User)
                    </option>
                  )}
                  {/* Other Admins and Regular Users */}
                  {eligibleUsers
                    .filter((u) => u.id !== user?.id)
                    .map((u) => {
                      const label = u.name ? `${u.name} (${u.email})` : u.email;
                      const roleTag = u.role === 'SUPERADMIN' ? ' [Superadmin]' : u.role === 'ADMIN' ? ' [Admin]' : '';
                      return (
                        <option key={u.id} value={u.id}>
                          {label}
                          {roleTag}
                        </option>
                      );
                    })}
                </select>
              </div>
            )}

            {/* Date-Range Dropdown */}
            <div className="flex items-center gap-1.5">
              <Calendar className="h-4 w-4 text-primary" />
              <label htmlFor="date-range-select" className="text-xs font-semibold text-primary whitespace-nowrap">
                Date Range:
              </label>
              <select
                id="date-range-select"
                aria-label="Date Range Filter"
                value={selectedPreset}
                onChange={(e) => handlePresetChange(e.target.value as AnalyticsDatePreset)}
                className="h-9 px-3 py-1.5 text-xs font-medium border border-border-gray rounded-lg bg-white text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary cursor-pointer shadow-xs"
              >
                <option value="today">Today</option>
                <option value="yesterday">Yesterday</option>
                <option value="this_week">This Week</option>
                <option value="this_month">This Month</option>
                <option value="all_time">All Time</option>
                <option value="custom">Custom Range</option>
              </select>
            </div>

            {/* Reset Filter Button if not on default */}
            {(selectedPreset !== 'all_time' || (isAdmin && selectedUserId !== 'all')) && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setSelectedPreset('all_time');
                  setAppliedCustomRange(null);
                  setCustomStartDate('');
                  setCustomEndDate('');
                  setCustomError(null);
                  if (isAdmin) {
                    setSelectedUserId('all');
                  }
                  onFilterChange?.({
                    preset: 'all_time',
                    startDate: undefined,
                    endDate: undefined,
                    userId: 'all',
                  });
                }}
                className="h-9 px-2.5 text-xs text-muted-gray flex items-center gap-1.5"
                title="Reset filters to All Time & All Users"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Reset</span>
              </Button>
            )}
          </div>
        </div>

        {/* Custom Range Date Pickers (Shown only when 'custom' is selected) */}
        {selectedPreset === 'custom' && (
          <div
            className="pt-3 border-t border-border-gray/60 flex flex-wrap items-center gap-3"
            data-testid="custom-date-picker-drawer"
          >
            <div className="flex items-center gap-1.5">
              <label htmlFor="analytics-custom-start-date" className="text-xs font-medium text-muted-gray">
                Start Date:
              </label>
              <input
                id="analytics-custom-start-date"
                type="date"
                max={todayIso}
                value={customStartDate}
                onChange={(e) => {
                  setCustomStartDate(e.target.value);
                  setCustomError(null);
                }}
                className="h-8 px-2.5 text-xs border border-border-gray rounded-lg bg-white text-primary focus:outline-primary"
              />
            </div>

            <div className="flex items-center gap-1.5">
              <label htmlFor="analytics-custom-end-date" className="text-xs font-medium text-muted-gray">
                End Date:
              </label>
              <input
                id="analytics-custom-end-date"
                type="date"
                max={todayIso}
                value={customEndDate}
                onChange={(e) => {
                  setCustomEndDate(e.target.value);
                  setCustomError(null);
                }}
                className="h-8 px-2.5 text-xs border border-border-gray rounded-lg bg-white text-primary focus:outline-primary"
              />
            </div>

            <Button
              size="sm"
              onClick={handleApplyCustom}
              disabled={!customStartDate || !customEndDate}
              className="h-8 px-3.5 text-xs"
            >
              Apply
            </Button>

            {customError && (
              <span className="text-xs text-red-600 font-medium" role="alert">
                {customError}
              </span>
            )}
          </div>
        )}
      </div>

      {/* Error State */}
      {isErrorSummary && (
        <div
          role="alert"
          className="p-4 bg-red-50 border border-red-200 rounded-xl flex items-center justify-between text-xs text-red-800"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0 text-red-600" />
            <span>
              Failed to retrieve interview analytics:{' '}
              {(summaryError as any)?.response?.data?.detail || 'Network or server error.'}
            </span>
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => refetchSummary()}
            className="h-7 text-xs px-2.5 border-red-300 hover:bg-red-100"
          >
            Retry
          </Button>
        </div>
      )}

      {/* Exactly Two KPI Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        {/* Card 1: Total Interviews */}
        <Card
          className="flex flex-col justify-between p-5 bg-white border border-border-gray shadow-xs hover:border-gray-300 transition-colors"
          data-testid="kpi-card-total-interviews"
        >
          <div className="flex items-center justify-between text-muted-gray mb-3">
            <span className="text-xs font-semibold uppercase tracking-wider text-muted-gray">
              Total Interviews
            </span>
            <div className="p-2 rounded-lg bg-blue-50 text-blue-600">
              <Video className="h-5 w-5" />
            </div>
          </div>

          {isLoadingSummary ? (
            <div className="space-y-2 py-1">
              <Skeleton className="h-9 w-20" />
              <Skeleton className="h-3 w-40" />
            </div>
          ) : (
            <div>
              <div className="text-3xl font-extrabold text-primary tracking-tight">
                {summaryData?.total_interviews ?? 0}
              </div>
              <p className="text-xs text-muted-gray mt-1">
                Completed & conducted interviews
                {isAdmin && selectedUserLabel && selectedUserId !== 'all' ? ` for ${selectedUserLabel}` : ''}
              </p>
            </div>
          )}
        </Card>

        {/* Card 2: Total Interview Duration */}
        <Card
          className="flex flex-col justify-between p-5 bg-white border border-border-gray shadow-xs hover:border-gray-300 transition-colors"
          data-testid="kpi-card-total-duration"
        >
          <div className="flex items-center justify-between text-muted-gray mb-3">
            <span className="text-xs font-semibold uppercase tracking-wider text-muted-gray">
              Total Interview Duration
            </span>
            <div className="p-2 rounded-lg bg-purple-50 text-purple-600">
              <Clock className="h-5 w-5" />
            </div>
          </div>

          {isLoadingSummary ? (
            <div className="space-y-2 py-1">
              <Skeleton className="h-9 w-28" />
              <Skeleton className="h-3 w-44" />
            </div>
          ) : (
            <div>
              <div className="text-3xl font-extrabold text-primary tracking-tight font-mono">
                {summaryData?.formatted_duration ?? '00:00'}
              </div>
              <p className="text-xs text-muted-gray mt-1">
                Cumulative interview time (HH:MM)
                {summaryData && summaryData.total_duration_minutes > 0
                  ? ` · ~${summaryData.total_duration_minutes} mins`
                  : ''}
              </p>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
};
