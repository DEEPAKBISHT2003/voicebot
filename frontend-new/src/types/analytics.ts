export type AnalyticsDatePreset =
  | 'today'
  | 'yesterday'
  | 'this_week'
  | 'this_month'
  | 'all_time'
  | 'custom';

export interface InterviewSummaryUser {
  id: string;
  name?: string | null;
  email?: string;
  role?: string;
}

export interface InterviewSummaryData {
  total_interviews: number;
  total_duration_seconds: number;
  total_duration_minutes: number;
  formatted_duration: string;
  date_range: {
    preset: string;
    start_date: string | null;
    end_date: string | null;
    timezone: string;
  };
  user: InterviewSummaryUser | null;
}

export interface InterviewSummaryResponse {
  success: boolean;
  data: InterviewSummaryData;
}

export interface EligibleUserOption {
  id: string;
  name: string | null;
  email: string;
  role: string;
  is_active: boolean;
}
