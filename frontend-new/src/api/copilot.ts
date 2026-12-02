import axios from 'axios';
import copilotApi from './copilot-axios';
import api from './axios';
import type {
  TranscriptEntry,
  ParticipantsListResponse,
  SessionParticipant,
  UserDirectoryEntry,
} from '../types';
import type { CopilotFinalReport } from '../types/copilot-report';

export interface TopicExecutionCapability {
  runtime_supported: boolean;
  execution_mode: 'run_and_submit' | 'submit_only' | string;
}

export interface TopicDescriptor {
  id: string;
  label: string;
  category:
    | 'programming_language'
    | 'query_generalized'
    | 'data_coding_domain'
    | 'algorithm_data_structure'
    | 'system_api_design'
    | string;
  source: 'jd_derived' | 'interviewer_added' | string;
  context_technologies?: string[];
  response_format?: 'code' | 'query' | 'text_or_code' | string;
  editor_language?: string | null;
  execution_capability?: TopicExecutionCapability | null;
}

export interface AddTechnicalCodingTopicRequest {
  topic: string;
  category?: TopicDescriptor['category'];
  response_format?: TopicDescriptor['response_format'];
}

export interface AddTechnicalCodingTopicResponse {
  topic: TopicDescriptor;
  configuration: TechnicalCodingConfig;
}

export interface TechnicalCodingConfig {
  enabled: boolean;
  query_languages?: string[] | null;
  languages?: string[];
  difficulty?: 'easy' | 'medium' | 'moderately_difficult' | 'hard' | string;
  number_of_questions?: number;
  topics?: string[] | null;
  jd_topics?: string[] | null;
  topic_details?: TopicDescriptor[] | null;
  original_technologies?: string[] | null;
  non_coding_skills?: string[] | null;
  jd_experience_years?: number | null;
  questions_per_topic?: number;
  jd_derived?: boolean;
  duration_minutes?: number | null;
}

export interface StartCopilotRequest {
  jd: string;
  resume: string;
  custom_prompt?: string;
  session_id?: string;
  interviewer?: string;
  candidate_name?: string;
  technical_coding_enabled?: boolean;
  technical_coding?: TechnicalCodingConfig;
}

export interface StartCopilotResponse {
  session_id: string;
  status: string;
  technical_coding_enabled?: boolean;
}

export interface InterviewReadiness {
  state: 'BOT_JOINING' | 'IN_MEETING' | 'CAPTION_STREAM_CONNECTED' | 'TRANSCRIPT_ENGINE_READY' | 'CAPTIONS_FLOWING' | 'INTERVIEW_READY' | string;
  interview_ready: boolean;
  readiness_confirmed: boolean;
  bot_joined: boolean;
  caption_socket_connected: boolean;
  transcript_processor_initialized: boolean;
  first_caption_received: boolean;
  caption_count: number;
  unique_speakers: string[];
  unique_speakers_detected: number;
  has_proven_transcript?: boolean;
  first_caption_timestamp?: number | null;
  last_caption_time?: number | null;
  caption_seconds_ago?: number | null;
}

export interface CopilotStatusResponse {
  session_id?: string;
  access_role?: 'OWNER' | 'CO_INTERVIEWER' | 'ADMIN';
  is_active?: boolean;
  service_off?: boolean;
  status: string;
  transcript: TranscriptEntry[];
  custom_prompt?: string;
  final_report?: CopilotFinalReport | null;
  intelligence?: any;
  assistance?: any;
  session_state?: string;
  report_ready?: boolean;
  report_status?: string;
  report_error?: string | null;
  readiness?: InterviewReadiness;
  interview_ready?: boolean;
  readiness_confirmed?: boolean;
  readiness_state?: string;
  bot_joined?: boolean;
  caption_socket_connected?: boolean;
  transcript_processor_initialized?: boolean;
  first_caption_received?: boolean;
  has_proven_transcript?: boolean;
  caption_count?: number;
  unique_speakers_detected?: number;
  first_caption_timestamp?: number | null;
  technical_coding_enabled?: boolean;
}

export interface TechnicalCodingSessionData {
  id: string;
  copilot_session_id: string;
  status: string;
  configuration: TechnicalCodingConfig;
  created_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface TechnicalCodingResponse {
  session_id: string;
  technical_coding_enabled: boolean;
  status: string;
  session?: TechnicalCodingSessionData | null;
}

export const getTechnicalCodingSession = async (sessionId: string): Promise<TechnicalCodingResponse> => {
  const res = await copilotApi.get<TechnicalCodingResponse>(`/copilot/${sessionId}/technical-coding`);
  return res.data;
};

export interface CandidateLinkResponse {
  session_id: string;
  candidate_url: string;
  candidate_token: string;
  expires_at: string;
  status: string;
  message: string;
}

export interface CandidateLinkStatusResponse {
  session_id: string;
  has_link: boolean;
  status: 'ACTIVE' | 'EXPIRED' | 'REVOKED' | 'NOT_GENERATED' | string;
  expires_at?: string | null;
  created_at?: string | null;
  revoked_at?: string | null;
  is_expired: boolean;
  is_revoked: boolean;
}

export interface CandidateQuestionExample {
  input: string;
  output: string;
  explanation?: string | null;
}

export interface CandidateQuestion {
  id: string;
  question_number: number;
  title: string;
  description: string;
  input?: any;
  expected_output?: any;
  difficulty?: 'easy' | 'medium' | 'hard' | string;
  topic?: string | null;
  examples?: CandidateQuestionExample[];
  constraints?: string[];
  expected_input_format?: string | null;
  expected_output_format?: string | null;
  starter_code?: Record<string, string>;
  programming_language?: string | null;
  supported_languages?: string[];
  published_at?: string | null;
  is_submitted?: boolean;
  submitted_at?: string | null;
  submission_status?: string | null;
  response_format?: 'code' | 'query' | 'text_or_code' | string | null;
  execution_mode?: 'run_and_submit' | 'submit_only' | string | null;
  runtime_supported?: boolean | null;
  editor_language?: string | null;
}

export interface CandidateValidationResponse {
  valid: boolean;
  status: string;
  session_id?: string;
  candidate_name?: string;
  languages?: string[];
  query_languages?: string[];
  runtime_languages?: string[];
  topic_details?: TopicDescriptor[];
  duration_minutes?: number;
  started_at?: string | null;
  expires_at?: string | null;
  question?: CandidateQuestion | null;
  detail?: string | null;
}

export const addTechnicalCodingTopic = async (
  sessionId: string,
  payload: AddTechnicalCodingTopicRequest
): Promise<AddTechnicalCodingTopicResponse> => {
  const res = await copilotApi.post<AddTechnicalCodingTopicResponse>(
    `/copilot/${sessionId}/technical-coding/topics`,
    payload
  );
  return res.data;
};

export const generateCandidateLink = async (
  sessionId: string,
  durationMinutes: number = 75
): Promise<CandidateLinkResponse> => {
  const res = await copilotApi.post<CandidateLinkResponse>(
    `/copilot/${sessionId}/technical-coding/access-link`,
    { duration_minutes: durationMinutes }
  );
  return res.data;
};

export const getCandidateLinkStatus = async (
  sessionId: string
): Promise<CandidateLinkStatusResponse> => {
  const res = await copilotApi.get<CandidateLinkStatusResponse>(
    `/copilot/${sessionId}/technical-coding/access-link`
  );
  return res.data;
};

export const revokeCandidateLink = async (
  sessionId: string
): Promise<{ session_id: string; status: string; message: string }> => {
  const res = await copilotApi.delete<{ session_id: string; status: string; message: string }>(
    `/copilot/${sessionId}/technical-coding/access-link`
  );
  return res.data;
};

export const validateCandidateToken = async (
  token: string
): Promise<CandidateValidationResponse> => {
  const res = await axios.post<CandidateValidationResponse>(
    '/api/copilot/technical-coding/candidate/validate',
    { token },
    {
      headers: {
        'Content-Type': 'application/json',
      },
    }
  );
  return res.data;
};

export const bootstrapCandidateWorkspace = async (
  token: string
): Promise<CandidateValidationResponse> => {
  const res = await axios.post<CandidateValidationResponse>(
    '/api/copilot/technical-coding/candidate/bootstrap',
    { token },
    {
      headers: {
        'Content-Type': 'application/json',
      },
    }
  );
  return res.data;
};

export interface CandidateCodeExecutionRequest {
  token: string;
  language: string;
  source_code: string;
  stdin?: string;
}

export interface CodeExecutionResult {
  status:
  | 'ACCEPTED'
  | 'COMPILATION_ERROR'
  | 'RUNTIME_ERROR'
  | 'TIME_LIMIT_EXCEEDED'
  | 'MEMORY_LIMIT_EXCEEDED'
  | 'INTERNAL_ERROR'
  | 'SERVICE_UNAVAILABLE'
  | string;
  stdout?: string | null;
  stderr?: string | null;
  compile_output?: string | null;
  execution_time?: number | null;
  memory_used?: number | null;
  exit_code?: number | null;
  message?: string | null;
}

export const executeCandidateCode = async (
  req: CandidateCodeExecutionRequest
): Promise<CodeExecutionResult> => {
  const res = await axios.post<CodeExecutionResult>(
    '/api/copilot/technical-coding/candidate/run',
    req,
    {
      headers: {
        'Content-Type': 'application/json',
      },
    }
  );
  return res.data;
};

export interface CandidateSubmissionRequest {
  token: string;
  question_id?: string;
  language: string;
  source_code: string;
  idempotency_key?: string;
  execution_contract?: string;
}

export interface CandidateSafeTestResult {
  test_number: number;
  is_hidden: boolean;
  passed: boolean;
  status: string;
  executed?: boolean;
  input?: string | null;
  expected_output?: string | null;
  actual_output?: string | null;
  candidate_stdout?: string | null;
  execution_time_ms?: number;
  error_message?: string | null;
}

export interface CandidateSubmissionResponse {
  submission_id: string;
  submission_number: number;
  status: string;
  execution_status?: string | null;
  grading_status?: string | null;
  deterministic_score?: number | null;
  tests_total: number;
  tests_passed: number;
  visible_tests_passed?: number;
  visible_tests_total?: number;
  hidden_tests_passed?: number;
  hidden_tests_total?: number;
  test_results: CandidateSafeTestResult[];
  error_message?: string | null;
  submitted_at?: string | null;
  graded_at?: string | null;
  language?: string;
  qualitative_eval_id?: string | null;
}

export const submitCandidateCode = async (
  req: CandidateSubmissionRequest
): Promise<CandidateSubmissionResponse> => {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  if (req.idempotency_key) {
    headers['X-Idempotency-Key'] = req.idempotency_key;
  }
  const res = await axios.post<CandidateSubmissionResponse>(
    '/api/copilot/technical-coding/candidate/submit',
    req,
    { headers }
  );
  return res.data;
};

// =============================================================================
// Phase 5: AI Coding Question Generation and Interviewer Controls
// =============================================================================

export interface QuestionTestCaseItem {
  input: string;
  expected_output: string;
  is_hidden?: boolean;
  explanation?: string;
}

export interface QuestionExampleItem {
  input: string;
  output: string;
  explanation?: string;
}

export interface InterviewerQuestion {
  id: string;
  session_id: string;
  question_number: number;
  title: string;
  description: string;
  difficulty: 'easy' | 'medium' | 'hard' | string;
  topic?: string | null;
  status: 'DRAFT' | 'GENERATED' | 'APPROVED' | 'PUBLISHED' | 'COMPLETED' | 'ARCHIVED' | string;
  supported_languages: string[];
  input_format?: string | null;
  output_format?: string | null;
  constraints: string[];
  examples: QuestionExampleItem[];
  starter_code: Record<string, string>;
  visible_test_cases: QuestionTestCaseItem[];
  hidden_test_cases: QuestionTestCaseItem[];
  solution_approach?: string | null;
  expected_time_complexity?: string | null;
  expected_space_complexity?: string | null;
  evaluation_guidance?: string | null;
  created_at?: string | null;
  published_at?: string | null;
  submission_state?: QuestionSubmissionState;
  latest_submission?: InterviewerLatestSubmission | null;
}

export type QuestionSubmissionState =
  | 'NOT_SUBMITTED'
  | 'SUBMITTED'
  | 'RUNNING_EVALUATION'
  | 'EVALUATED'
  | 'EVALUATION_FAILED';

export interface InterviewerLatestSubmission {
  submission_id: string;
  status: string;
  execution_status?: string | null;
  grading_status?: string | null;
  programming_language?: string | null;
  deterministic_score?: number | null;
  tests_passed?: number;
  tests_total?: number;
  submitted_at?: string | null;
  graded_at?: string | null;
  evaluation_status?: string | null;
  overall_qualitative_score?: number | null;
  evaluation_feedback?: string | null;
  evaluation_error?: string | null;
  evaluated_at?: string | null;
  generation_token?: string | null;
}

export interface QuestionGenerationPayload {
  topics?: string[];
  difficulty?: 'easy' | 'medium' | 'hard' | string;
  number_of_questions?: number;
  custom_instructions?: string;
}

export interface QuestionUpdatePayload {
  title?: string;
  description?: string;
  difficulty?: string;
  topic?: string;
  input_format?: string;
  output_format?: string;
  constraints?: string[];
  examples?: QuestionExampleItem[];
  starter_code?: Record<string, string>;
  visible_test_cases?: QuestionTestCaseItem[];
  hidden_test_cases?: QuestionTestCaseItem[];
  solution_approach?: string;
  expected_time_complexity?: string;
  expected_space_complexity?: string;
  evaluation_guidance?: string;
}

export interface QuestionOrderItem {
  question_id: string;
  question_number: number;
}

export interface QuestionRecommendation {
  recommended_question_id: string | null;
  recommended_question_number: number | null;
  title: string | null;
  difficulty: string | null;
  topic: string | null;
  reason: string;
}

export interface RoundControlResponse {
  session_id: string;
  status: string;
  action: string;
  started_at?: string | null;
  completed_at?: string | null;
  message?: string;
}

export const generateTechnicalQuestions = async (
  sessionId: string,
  payload?: QuestionGenerationPayload,
  idempotencyKey?: string
): Promise<InterviewerQuestion[]> => {
  const res = await copilotApi.post<InterviewerQuestion[]>(
    `/copilot/${sessionId}/technical-coding/questions/generate`,
    payload || {},
    idempotencyKey ? { headers: { 'X-Idempotency-Key': idempotencyKey } } : undefined
  );
  return res.data;
};

export const getTechnicalQuestions = async (
  sessionId: string
): Promise<InterviewerQuestion[]> => {
  const res = await copilotApi.get<InterviewerQuestion[]>(
    `/copilot/${sessionId}/technical-coding/questions`
  );
  return res.data;
};

export const getTechnicalQuestionDetail = async (
  sessionId: string,
  questionId: string
): Promise<InterviewerQuestion> => {
  const res = await copilotApi.get<InterviewerQuestion>(
    `/copilot/${sessionId}/technical-coding/questions/${questionId}`
  );
  return res.data;
};

export const updateTechnicalQuestion = async (
  sessionId: string,
  questionId: string,
  payload: QuestionUpdatePayload
): Promise<InterviewerQuestion> => {
  const res = await copilotApi.put<InterviewerQuestion>(
    `/copilot/${sessionId}/technical-coding/questions/${questionId}`,
    payload
  );
  return res.data;
};

export const approveTechnicalQuestion = async (
  sessionId: string,
  questionId: string
): Promise<InterviewerQuestion> => {
  const res = await copilotApi.post<InterviewerQuestion>(
    `/copilot/${sessionId}/technical-coding/questions/${questionId}/approve`
  );
  return res.data;
};

export const publishTechnicalQuestion = async (
  sessionId: string,
  questionId: string
): Promise<InterviewerQuestion> => {
  const res = await copilotApi.post<InterviewerQuestion>(
    `/copilot/${sessionId}/technical-coding/questions/${questionId}/publish`
  );
  return res.data;
};

export const unpublishTechnicalQuestion = async (
  sessionId: string,
  questionId: string
): Promise<InterviewerQuestion> => {
  const res = await copilotApi.post<InterviewerQuestion>(
    `/copilot/${sessionId}/technical-coding/questions/${questionId}/unpublish`
  );
  return res.data;
};

export const reorderTechnicalQuestions = async (
  sessionId: string,
  orders: QuestionOrderItem[]
): Promise<InterviewerQuestion[]> => {
  const res = await copilotApi.post<InterviewerQuestion[]>(
    `/copilot/${sessionId}/technical-coding/questions/reorder`,
    { orders }
  );
  return res.data;
};

export const deleteTechnicalQuestion = async (
  sessionId: string,
  questionId: string
): Promise<{ status: string; deleted: boolean; question_id: string }> => {
  const res = await copilotApi.delete<{ status: string; deleted: boolean; question_id: string }>(
    `/copilot/${sessionId}/technical-coding/questions/${questionId}`
  );
  return res.data;
};

export const recommendNextTechnicalQuestion = async (
  sessionId: string
): Promise<QuestionRecommendation> => {
  const res = await copilotApi.get<QuestionRecommendation>(
    `/copilot/${sessionId}/technical-coding/questions/recommend`
  );
  return res.data;
};

export const controlTechnicalCodingRound = async (
  sessionId: string,
  action: 'PAUSE' | 'RESUME' | 'END'
): Promise<RoundControlResponse> => {
  const res = await copilotApi.post<RoundControlResponse>(
    `/copilot/${sessionId}/technical-coding/control`,
    { action }
  );
  return res.data;
};

export const getCandidatePublishedQuestion = async (
  token: string
): Promise<CandidateQuestion | null> => {
  const res = await axios.get<CandidateQuestion | null>(
    `/api/copilot/technical-coding/candidate/question?token=${encodeURIComponent(token)}`
  );
  return res.data;
};

export const getCandidateTechnicalCodingWebSocketUrl = (_token?: string): string => {
  const base = import.meta.env.VITE_COPILOT_URL || '';
  if (base) {
    try {
      const parsedUrl = new URL(base);
      const wsProtocol = parsedUrl.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${wsProtocol}//${parsedUrl.host}/api/copilot/technical-coding/candidate/ws`;
    } catch (e) {
      console.warn('[CandidateWS] Failed to parse VITE_COPILOT_URL', e);
    }
  }

  const host = window.location.host;
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${host}/api/copilot/technical-coding/candidate/ws`;
};

export const getInterviewerTechnicalCodingWebSocketUrl = (sessionId: string): string => {
  const base = import.meta.env.VITE_COPILOT_URL || '';
  if (base) {
    try {
      const parsedUrl = new URL(base);
      const wsProtocol = parsedUrl.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${wsProtocol}//${parsedUrl.host}/api/copilot/${sessionId}/technical-coding/ws`;
    } catch (e) {
      console.warn('[InterviewerWS] Failed to parse VITE_COPILOT_URL', e);
    }
  }

  const host = window.location.host;
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${host}/api/copilot/${sessionId}/technical-coding/ws`;
};

export const startCopilot = async (data: StartCopilotRequest): Promise<StartCopilotResponse> => {
  const res = await copilotApi.post<StartCopilotResponse>('/copilot/start', data);
  return res.data;
};

export const stopCopilot = async (sessionId: string): Promise<{ status: string }> => {
  const res = await copilotApi.post<{ status: string }>(`/copilot/${sessionId}/stop`);
  return res.data;
};

export const serviceOffCopilot = async (sessionId: string): Promise<{ status: string }> => {
  const res = await copilotApi.post<{ status: string }>(`/copilot/${sessionId}/service-off`);
  return res.data;
};

export interface ActiveCopilotSessionResponse {
  has_active_session: boolean;
  session_id: string | null;
  candidate_name?: string | null;
  interviewer?: string | null;
  timestamp?: string | null;
}

export const getActiveCopilotSession = async (): Promise<ActiveCopilotSessionResponse> => {
  const res = await copilotApi.get<ActiveCopilotSessionResponse>('/copilot/active');
  return res.data;
};

export const getCopilotStatus = async (sessionId: string): Promise<CopilotStatusResponse> => {
  const res = await copilotApi.get<CopilotStatusResponse>(`/copilot/${sessionId}/status`);
  return res.data;
};

export const finalizeCopilotReport = async (sessionId: string): Promise<CopilotFinalReport> => {
  const res = await copilotApi.post<CopilotFinalReport>(`/copilot/${sessionId}/finalize`);
  return res.data;
};

export const downloadReportPdf = async (sessionId: string): Promise<Blob> => {
  const res = await copilotApi.get(`/reports/${sessionId}/pdf`, { responseType: 'blob' });
  return res.data;
};


export const updateCopilotPrompt = async (sessionId: string, custom_prompt: string): Promise<{ status: string; custom_prompt: string }> => {
  const res = await copilotApi.patch<{ status: string; custom_prompt: string }>(`/copilot/${sessionId}/prompt`, {
    custom_prompt,
  });
  return res.data;
};

export const uploadSimulationAudio = async (sessionId: string, file: File): Promise<{ status: string }> => {
  const formData = new FormData();
  formData.append('file', file);
  const res = await copilotApi.post<{ status: string }>(`/copilot/${sessionId}/upload-audio`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return res.data;
};

export interface JoinCopilotMeetingRequest {
  meeting_url: string;
  bot_role?: string;
  bot_name?: string;
}

export interface JoinCopilotMeetingResponse {
  status: string;
  session_id: string;
  pid?: number;
  bot_name?: string;
  bot_role?: string;
}

export const joinCopilotMeeting = async (
  sessionId: string,
  meetingUrl: string,
  botRole: string = 'observer',
  botName: string = 'Appz Meeting Observer'
): Promise<JoinCopilotMeetingResponse> => {
  const res = await copilotApi.post<JoinCopilotMeetingResponse>(`/copilot/${sessionId}/join-meeting`, {
    meeting_url: meetingUrl,
    bot_role: botRole,
    bot_name: botName,
  });
  return res.data;
};

export interface WebSocketTicketResponse {
  ticket: string;
  expires_in: number;
  session_id: string;
  role: string;
}

export const getCopilotWebSocketTicket = async (sessionId: string): Promise<WebSocketTicketResponse> => {
  const res = await copilotApi.post<WebSocketTicketResponse>(`/copilot/${sessionId}/ws-ticket`);
  return res.data;
};

export const listSessionParticipants = async (sessionId: string): Promise<ParticipantsListResponse> => {
  const res = await copilotApi.get<ParticipantsListResponse>(`/copilot/${sessionId}/participants`);
  return res.data;
};

export const inviteSessionParticipant = async (
  sessionId: string,
  userId: string
): Promise<SessionParticipant> => {
  const res = await copilotApi.post<SessionParticipant>(`/copilot/${sessionId}/participants`, {
    user_id: userId,
  });
  return res.data;
};

export const revokeSessionParticipant = async (
  sessionId: string,
  participantId: string
): Promise<SessionParticipant & { already_revoked?: boolean }> => {
  const res = await copilotApi.delete<SessionParticipant & { already_revoked?: boolean }>(
    `/copilot/${sessionId}/participants/${participantId}`
  );
  return res.data;
};

export const listUserDirectory = async (sessionId?: string): Promise<UserDirectoryEntry[]> => {
  const res = await api.get<UserDirectoryEntry[]>('/users/directory', {
    params: sessionId ? { session_id: sessionId } : undefined,
  });
  return res.data;
};

export const getCopilotWebSocketUrl = (sessionId: string, ticket?: string): string => {
  const query = ticket ? `?ticket=${encodeURIComponent(ticket)}` : '';
  // Always use unified port 8000 for copilot WebSocket
  const base = import.meta.env.VITE_COPILOT_URL || '';
  if (base) {
    try {
      const parsedUrl = new URL(base);
      const wsProtocol = parsedUrl.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${wsProtocol}//${parsedUrl.host}/api/ws/copilot/${sessionId}${query}`;
    } catch (e) {
      console.warn('[CopilotWS] Failed to parse VITE_COPILOT_URL, using default backend port 8000', e);
    }
  }

  const host = window.location.host;
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${host}/api/ws/copilot/${sessionId}${query}`;
};

export const getSimulationWebSocketUrl = (sessionId: string): string => {
  const base = import.meta.env.VITE_COPILOT_URL || '';
  if (base) {
    try {
      const parsedUrl = new URL(base);
      const wsProtocol = parsedUrl.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${wsProtocol}//${parsedUrl.host}/api/ws/copilot/${sessionId}/simulate`;
    } catch (e) {
      console.warn('[SimulationWS] Failed to parse VITE_COPILOT_URL, using default backend port 8000', e);
    }
  }

  const host = window.location.host;
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${host}/api/ws/copilot/${sessionId}/simulate`;
};
