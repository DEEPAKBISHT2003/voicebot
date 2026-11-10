import api from './axios';
import type {
  InterviewSummaryResponse,
  AnalyticsDatePreset,
  EligibleUserOption,
} from '../types/analytics';

export interface FetchInterviewSummaryParams {
  preset?: AnalyticsDatePreset;
  start_date?: string;
  end_date?: string;
  user_id?: string;
  timezone?: string;
}

export const fetchInterviewSummary = async (
  params: FetchInterviewSummaryParams
): Promise<InterviewSummaryResponse> => {
  const queryParams: Record<string, string> = {};

  if (params.preset) {
    queryParams.preset = params.preset;
  }
  if (params.start_date) {
    queryParams.start_date = params.start_date;
  }
  if (params.end_date) {
    queryParams.end_date = params.end_date;
  }
  if (params.user_id && params.user_id !== 'all') {
    queryParams.user_id = params.user_id;
  }
  if (params.timezone) {
    queryParams.timezone = params.timezone;
  }

  const res = await api.get<InterviewSummaryResponse>('/v1/analytics/interview-summary', {
    params: queryParams,
  });
  return res.data;
};

export const fetchEligibleUsers = async (): Promise<EligibleUserOption[]> => {
  const res = await api.get<EligibleUserOption[]>('/users');
  return res.data;
};
