import api from './axios';
import type {
  StartSessionRequest,
  StartSessionResponse,
  InterviewSession,
  SessionStatusResponse,
  PaginatedInterviewsResponse,
  ListInterviewsParams,
} from '../types';

export const startInterview = async (data: StartSessionRequest): Promise<StartSessionResponse> => {
  const res = await api.post<StartSessionResponse>('/interviews/start', data);
  return res.data;
};

export const stopInterview = async (sessionId: string): Promise<{ status: string }> => {
  const res = await api.post<{ status: string }>(`/interviews/${sessionId}/stop`);
  return res.data;
};

export const getInterviewStatus = async (sessionId: string): Promise<SessionStatusResponse> => {
  const res = await api.get<SessionStatusResponse>(`/interviews/${sessionId}/status`);
  return res.data;
};

export const getInterview = async (sessionId: string): Promise<InterviewSession> => {
  const res = await api.get<InterviewSession>(`/interviews/${sessionId}`);
  return res.data;
};

export const listInterviews = async (
  params?: ListInterviewsParams
): Promise<PaginatedInterviewsResponse> => {
  const queryParams: Record<string, string | number> = {
    page: params?.page ?? 1,
    limit: params?.limit ?? 20,
  };

  if (params?.search && params.search.trim().length > 0) {
    queryParams.search = params.search.trim();
  }
  if (params?.preset && params.preset !== 'all_time') {
    queryParams.preset = params.preset;
  }
  if (params?.start_date) {
    queryParams.start_date = params.start_date;
  }
  if (params?.end_date) {
    queryParams.end_date = params.end_date;
  }
  if (params?.user_id && params.user_id !== 'all') {
    queryParams.user_id = params.user_id;
  }
  if (params?.timezone) {
    queryParams.timezone = params.timezone;
  }

  const res = await api.get<PaginatedInterviewsResponse>('/interviews', {
    params: queryParams,
  });
  return res.data;
};

export const listAllInterviews = async (): Promise<InterviewSession[]> => {
  const res = await api.get<InterviewSession[]>('/interviews');
  return res.data;
};


const getBaseApiUrl = (): string => {
  let url = import.meta.env.VITE_API_URL || '/api';
  if (url.endsWith('/')) {
    url = url.slice(0, -1);
  }
  if (!url.endsWith('/api')) {
    url = `${url}/api`;
  }
  return url;
};

export const getRecordingUrl = (sessionId: string): string => {
  return `${getBaseApiUrl()}/interviews/${sessionId}/recording`;
};

export const getResumeUrl = (sessionId: string): string => {
  return `${getBaseApiUrl()}/interviews/${sessionId}/resume`;
};

export const downloadAuthenticatedMedia = async (
  sessionId: string,
  type: 'recording' | 'resume',
  fallbackFilename: string,
  openInNewTab: boolean = false
): Promise<void> => {
  const res = await api.get(`/interviews/${sessionId}/${type}`, {
    responseType: 'blob',
  });
  const blobUrl = URL.createObjectURL(res.data);
  if (openInNewTab) {
    window.open(blobUrl, '_blank', 'noopener,noreferrer');
  } else {
    const a = document.createElement('a');
    a.href = blobUrl;
    a.download = fallbackFilename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }
  setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
};

export const fetchAuthenticatedAudioBlobUrl = async (sessionId: string): Promise<string> => {
  const res = await api.get(`/interviews/${sessionId}/recording`, {
    responseType: 'blob',
  });
  return URL.createObjectURL(res.data);
};

export const parseResumeFile = async (file: File): Promise<string> => {
  const formData = new FormData();
  formData.append('file', file);

  const res = await api.post<{ text: string }>('/interviews/parse-resume', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  });
  return res.data.text;
};

export const uploadInterviewAudio = async (sessionId: string, file: File): Promise<{ status: string }> => {
  const formData = new FormData();
  formData.append('file', file);

  const res = await api.post<{ status: string }>(`/interviews/${sessionId}/upload-audio`, formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  });
  return res.data;
};

export const updateSessionPrompt = async (sessionId: string, custom_prompt: string): Promise<{ status: string; custom_prompt: string }> => {
  const res = await api.patch<{ status: string; custom_prompt: string }>(`/interviews/${sessionId}/prompt`, {
    custom_prompt,
  });
  return res.data;
};
