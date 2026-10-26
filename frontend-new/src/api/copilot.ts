import copilotApi from './copilot-axios';
import type { TranscriptEntry } from '../types';
import type { CopilotFinalReport } from '../types/copilot-report';

export interface StartCopilotRequest {
  jd: string;
  resume: string;
  custom_prompt?: string;
  session_id?: string;
  interviewer?: string;
  candidate_name?: string;
}

export interface StartCopilotResponse {
  session_id: string;
  status: string;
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
}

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

export const getCopilotWebSocketUrl = (sessionId: string): string => {
  // Always use unified port 8000 for copilot WebSocket
  const base = import.meta.env.VITE_COPILOT_URL || '';
  if (base) {
    try {
      const parsedUrl = new URL(base);
      const wsProtocol = parsedUrl.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${wsProtocol}//${parsedUrl.host}/api/ws/copilot/${sessionId}`;
    } catch (e) {
      console.warn('[CopilotWS] Failed to parse VITE_COPILOT_URL, using default backend port 8000', e);
    }
  }

  const host = window.location.host;
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${host}/api/ws/copilot/${sessionId}`;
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
