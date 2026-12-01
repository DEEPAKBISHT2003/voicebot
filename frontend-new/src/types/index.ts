export interface TranscriptEntry {
  role?: 'user' | 'assistant';
  speaker?: string;
  speaker_name?: string;
  speaker_role?: string;
  text: string;
  id?: string;
  turn_id?: number;
  sequence_id?: number;
  timestamp?: string;
  source?: string;
}

export interface InterviewSession {
  session_id: string;
  timestamp: string | null;
  jd: string;
  resume: string;
  custom_prompt: string | null;
  transcript: TranscriptEntry[];
  final_report?: any;
  interviewer?: string;
  organizer?: string;
  organizer_email?: string;
  candidate_name?: string;
  is_ongoing?: boolean;
  access_role?: 'OWNER' | 'CO_INTERVIEWER' | 'ADMIN';
  is_shared?: boolean;
}

export interface SessionParticipant {
  id: string | null;
  session_id: string;
  user_id: string | null;
  email: string | null;
  name: string | null;
  role: 'OWNER' | 'CO_INTERVIEWER' | string;
  global_role?: 'USER' | 'ADMIN' | string | null;
  status: 'ACTIVE' | 'REVOKED' | string;
  invited_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  revoked_at: string | null;
  is_legacy_owner?: boolean;
}

export interface ParticipantsListResponse {
  session_id: string;
  participants: SessionParticipant[];
}

export interface UserDirectoryEntry {
  id: string;
  email: string;
  name: string | null;
  role?: 'USER' | 'ADMIN' | string;
}

export interface StartSessionRequest {
  jd: string;
  resume: string;
  custom_prompt?: string;
  resume_filename?: string;
  resume_base64?: string;
  meeting_url?: string;
  interviewer?: string;
  candidate_name?: string;
}

export interface StartSessionResponse {
  session_id: string;
  status: string;
}

export interface SessionStatusResponse {
  session_id: string;
  is_active: boolean;
  status: string;
  transcript: TranscriptEntry[];
  custom_prompt?: string;
}

export interface PaginatedResponse<T> {
  items: T[];
  page: number;
  limit: number;
  total: number;
  total_pages: number;
}

export type PaginatedInterviewsResponse = PaginatedResponse<InterviewSession>;

export interface ListInterviewsParams {
  page?: number;
  limit?: number;
  search?: string;
  preset?: string;
  start_date?: string;
  end_date?: string;
  user_id?: string;
  timezone?: string;
}

