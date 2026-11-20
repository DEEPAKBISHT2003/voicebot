import React, { useState, useEffect, useCallback } from 'react';
import { useNavigate, useLocation } from 'react-router-dom';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import * as zod from 'zod';
import {
  Video,
  AlertCircle,
  Sparkles,
  ChevronDown,
  ChevronUp,
  ArrowRight,
  Code2,
  Link as LinkIcon,
  Copy,
  Check,
  RefreshCw,
  Trash2,
  Clock,
  Loader2,
} from 'lucide-react';
import { Card } from '../components/Card';
import { Button } from '../components/Button';
import { Input } from '../components/Input';
import { TextArea } from '../components/TextArea';
import { ResumeUpload } from '../components/ResumeUpload';
import { parseResumeFile } from '../api/interview';
import {
  startCopilot,
  joinCopilotMeeting,
  getActiveCopilotSession,
  generateCandidateLink,
  getCandidateLinkStatus,
  revokeCandidateLink,
  type ActiveCopilotSessionResponse,
} from '../api/copilot';
import { useAuth } from '../context/AuthContext';

const schema = zod.object({
  meeting_url: zod
    .string()
    .min(5, 'Microsoft Teams meeting URL is required.')
    .refine(
      (url) => url.startsWith('http://') || url.startsWith('https://'),
      'Please enter a valid URL (starting with https://)'
    ),
  candidate_name: zod
    .string()
    .min(1, 'Candidate name is required.')
    .refine((name) => name.trim().length > 0, 'Candidate name cannot be empty.'),
  interviewer: zod.string().optional(),
  jd: zod.string().min(10, 'Job description must be at least 10 characters.'),
  resume: zod.string().min(10, 'Resume text is required (upload a file or paste text below).'),
  custom_prompt: zod.string().optional(),
  technical_coding_enabled: zod.boolean().optional(),
  coding_languages: zod.array(zod.string()).optional(),
  coding_difficulty: zod.enum(['easy', 'medium', 'hard']).optional(),
  coding_questions_count: zod.number().min(1, 'At least 1 question is required').max(5, 'Maximum 5 questions').optional(),
  coding_topics: zod.string().optional(),
  coding_duration_minutes: zod.number().min(5, 'Minimum 5 minutes').max(180, 'Maximum 180 minutes').optional().nullable(),
});

type FormData = zod.infer<typeof schema>;

export const DEFAULT_COPILOT_PROMPT = `You are an expert technical assistant.

Real-Time Guidance Rules:
1. Evaluate candidate technical accuracy, confidence, and practical depth.
2. Suggest focused, natural follow-up questions when the candidate's answer is partial, ambiguous, or missing critical details. Ask one question at a time in spoken interviewer style.
3. Provide scenario-based architecture and coding questions for deep technical verification.
4. Generate targeted questions to verify candidate resume claims.
5. Suggest the recommended next topic for the interviewer.`;

export const MeetingObserver: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { user } = useAuth();

  const isExplicitNew = location.pathname.endsWith('/new');
  const storageKey = `active_copilot_session_${user?.id || 'default'}`;

  const [isCheckingActive, setIsCheckingActive] = useState<boolean>(true);
  const [activeSession, setActiveSession] = useState<ActiveCopilotSessionResponse | null>(null);
  const [checkError, setCheckError] = useState<string | null>(null);

  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isParsing, setIsParsing] = useState(false);
  const [showAdvancedPrompt, setShowAdvancedPrompt] = useState(false);

  // File upload state
  const [uploadedFile, setUploadedFile] = useState<File | null>(null);

  const {
    register,
    handleSubmit,
    setValue,
    watch,
    formState: { errors },
  } = useForm<FormData>({
    resolver: zodResolver(schema),
    defaultValues: {
      meeting_url: '',
      candidate_name: '',
      interviewer: '',
      jd: '',
      resume: '',
      custom_prompt: DEFAULT_COPILOT_PROMPT,
      technical_coding_enabled: false,
      coding_languages: ['python', 'javascript'],
      coding_difficulty: 'medium',
      coding_questions_count: 2,
      coding_topics: '',
      coding_duration_minutes: 45,
    },
  });

  const technicalCodingEnabled = watch('technical_coding_enabled');

  // Candidate Access Link State (Phase 2)
  const [createdSessionId, setCreatedSessionId] = useState<string | null>(null);
  const [candidateLink, setCandidateLink] = useState<string | null>(null);
  const [linkStatus, setLinkStatus] = useState<string>('NOT_GENERATED');
  const [linkExpiresAt, setLinkExpiresAt] = useState<string | null>(null);
  const [linkDurationMinutes, setLinkDurationMinutes] = useState<number>(120);
  const [isGeneratingLink, setIsGeneratingLink] = useState<boolean>(false);
  const [isRevokingLink, setIsRevokingLink] = useState<boolean>(false);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [linkCopied, setLinkCopied] = useState<boolean>(false);

  useEffect(() => {
    const sid = createdSessionId || activeSession?.session_id;
    if (technicalCodingEnabled && sid && !candidateLink) {
      getCandidateLinkStatus(sid)
        .then((res) => {
          if (res) {
            setLinkStatus(res.status || 'NOT_GENERATED');
            setLinkExpiresAt(res.expires_at || null);
          }
        })
        .catch(() => {
          // ignore background status lookup failure
        });
    }
  }, [technicalCodingEnabled, createdSessionId, activeSession?.session_id, candidateLink]);

  const handleGenerateLink = async () => {
    setIsGeneratingLink(true);
    setLinkError(null);
    try {
      let targetSessionId = createdSessionId || activeSession?.session_id;
      if (!targetSessionId) {
        const currentValues = watch();
        const startPayload: any = {
          jd: currentValues.jd || 'Technical Interview Session',
          resume: currentValues.resume || 'Candidate Resume',
          custom_prompt: currentValues.custom_prompt || DEFAULT_COPILOT_PROMPT,
          candidate_name: currentValues.candidate_name?.trim() || 'Candidate',
          interviewer: currentValues.interviewer?.trim() || undefined,
          technical_coding_enabled: true,
          technical_coding: {
            enabled: true,
            languages: currentValues.coding_languages && currentValues.coding_languages.length > 0 ? currentValues.coding_languages : ['python', 'javascript'],
            difficulty: currentValues.coding_difficulty || 'medium',
            number_of_questions: Number(currentValues.coding_questions_count) || 2,
            topics: currentValues.coding_topics ? currentValues.coding_topics.split(',').map((t) => t.trim()).filter(Boolean) : undefined,
            duration_minutes: currentValues.coding_duration_minutes ? Number(currentValues.coding_duration_minutes) : undefined,
          },
        };
        const initRes = await startCopilot(startPayload);
        targetSessionId = initRes.session_id;
        setCreatedSessionId(initRes.session_id);
      }

      const res = await generateCandidateLink(targetSessionId, linkDurationMinutes);
      const fullUrl = res.candidate_url.startsWith('http')
        ? res.candidate_url
        : `${window.location.origin}${res.candidate_url}`;

      setCandidateLink(fullUrl);
      setLinkStatus('ACTIVE');
      setLinkExpiresAt(res.expires_at);
    } catch (err: any) {
      console.error('Failed to generate candidate link:', err);
      setLinkError(err.response?.data?.detail || err.message || 'Failed to generate candidate link');
    } finally {
      setIsGeneratingLink(false);
    }
  };

  const handleRevokeLink = async () => {
    const targetSessionId = createdSessionId || activeSession?.session_id;
    if (!targetSessionId) return;

    setIsRevokingLink(true);
    setLinkError(null);
    try {
      await revokeCandidateLink(targetSessionId);
      setCandidateLink(null);
      setLinkStatus('REVOKED');
    } catch (err: any) {
      console.error('Failed to revoke candidate link:', err);
      setLinkError(err.response?.data?.detail || err.message || 'Failed to revoke candidate link');
    } finally {
      setIsRevokingLink(false);
    }
  };

  const handleCopyLink = async () => {
    if (!candidateLink) return;
    try {
      await navigator.clipboard.writeText(candidateLink);
      setLinkCopied(true);
      setTimeout(() => setLinkCopied(false), 2000);
    } catch {
      setLinkCopied(true);
      setTimeout(() => setLinkCopied(false), 2000);
    }
  };

  const checkActiveSession = useCallback(async () => {
    setIsCheckingActive(true);
    setCheckError(null);
    try {
      const res = await getActiveCopilotSession();
      if (res.has_active_session && res.session_id) {
        try {
          localStorage.setItem(storageKey, res.session_id);
        } catch {
          // ignore storage quota/security issues
        }
        setActiveSession(res);

        // If user navigated to default /meeting-observer and an active interview exists, restore it directly
        if (!isExplicitNew) {
          navigate(`/copilots/${res.session_id}`, { replace: true });
          return;
        }
      } else {
        try {
          localStorage.removeItem(storageKey);
        } catch {
          // ignore
        }
        setActiveSession(null);
      }
    } catch (err: any) {
      console.error('Failed to check active session:', err);
      setCheckError(
        err.response?.data?.detail ||
        err.message ||
        'Unable to check active session status. Please verify your connection.'
      );
    } finally {
      setIsCheckingActive(false);
    }
  }, [isExplicitNew, navigate, storageKey]);

  useEffect(() => {
    checkActiveSession();
  }, [checkActiveSession]);

  const handleFileUpload = async (file: File) => {
    setUploadedFile(file);
    setErrorMsg(null);
    setIsParsing(true);

    try {
      const extractedText = await parseResumeFile(file);
      if (!extractedText || extractedText.trim().length === 0) {
        setErrorMsg('Zero text detected in this file. Please manually paste or type candidate resume details below.');
      } else {
        setValue('resume', extractedText, { shouldValidate: true });
      }
    } catch (err: any) {
      console.error('Failed to parse resume file:', err);
      setErrorMsg(
        err.response?.data?.detail ||
        err.message ||
        'Failed to automatically parse the file. Please manually paste or type candidate resume details below.'
      );
    } finally {
      setIsParsing(false);
    }
  };

  const onSubmit = async (data: FormData) => {
    // Enforce single active session concurrency policy
    if (activeSession?.has_active_session && activeSession.session_id) {
      setErrorMsg(
        `An active interview is already in progress for ${activeSession.candidate_name || 'a candidate'} (${activeSession.session_id}). Please resume or end the existing session before starting a new one.`
      );
      return;
    }

    setIsSubmitting(true);
    setErrorMsg(null);

    try {
      // 1. Initialize Copilot session
      const startPayload: any = {
        jd: data.jd,
        resume: data.resume || '',
        custom_prompt: data.custom_prompt || DEFAULT_COPILOT_PROMPT,
        interviewer: data.interviewer?.trim() || undefined,
        candidate_name: data.candidate_name.trim(),
        technical_coding_enabled: Boolean(data.technical_coding_enabled),
      };

      if (createdSessionId) {
        startPayload.session_id = createdSessionId;
      }

      if (data.technical_coding_enabled) {
        startPayload.technical_coding = {
          enabled: true,
          languages: data.coding_languages && data.coding_languages.length > 0 ? data.coding_languages : ['python', 'javascript'],
          difficulty: data.coding_difficulty || 'medium',
          number_of_questions: Number(data.coding_questions_count) || 2,
          topics: data.coding_topics ? data.coding_topics.split(',').map((t) => t.trim()).filter(Boolean) : undefined,
          duration_minutes: data.coding_duration_minutes ? Number(data.coding_duration_minutes) : undefined,
        };
      }

      const copilotResponse = await startCopilot(startPayload);

      // Save session hint for client recovery
      try {
        localStorage.setItem(storageKey, copilotResponse.session_id);
      } catch {
        // ignore
      }

      // 2. Trigger the Teams observer bot to join the meeting
      await joinCopilotMeeting(
        copilotResponse.session_id,
        data.meeting_url.trim(),
        'observer',
        'Appz Meeting Observer'
      );

      // 3. Redirect directly to the Copilot dashboard for live monitoring
      navigate(`/copilots/${copilotResponse.session_id}`);
    } catch (err: any) {
      console.error('Failed to start Meeting Observer:', err);
      setErrorMsg(err.response?.data?.detail || err.message || 'Failed to start Meeting Observer session.');
    } finally {
      setIsSubmitting(false);
    }
  };

  // State A: Checking active session
  if (isCheckingActive) {
    return (
      <div className="flex flex-col items-center justify-center py-24 space-y-4">
        <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-primary" />
        <p className="text-sm font-medium text-primary">Checking active session status...</p>
      </div>
    );
  }

  // State B: Active session check error
  if (checkError) {
    return (
      <div className="p-6 rounded-xl border border-red-200 bg-red-50 text-red-900 space-y-4 max-w-xl mx-auto my-12">
        <div className="flex items-start gap-3">
          <AlertCircle className="h-5 w-5 text-red-600 shrink-0 mt-0.5" />
          <div>
            <h3 className="text-sm font-bold text-red-900">Active Session Lookup Failed</h3>
            <p className="text-xs text-red-700 mt-1">{checkError}</p>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <Button variant="primary" size="sm" onClick={() => checkActiveSession()}>
            Retry Connection
          </Button>
        </div>
      </div>
    );
  }

  // State C: Setup form
  return (
    <div className="space-y-6 max-w-4xl">
      <div>
        <h1 className="text-xl font-bold text-primary flex items-center gap-2.5">
          <Video className="h-6 w-6 text-primary shrink-0" />
          Appz Meeting Observer
        </h1>
        <p className="text-sm text-muted-gray mt-1">
          Deploy a silent AI observer bot to your Microsoft Teams meeting to capture real-time captions, analyze candidate responses, and provide live interview guidance.
        </p>
      </div>

      {/* Active Session Warning Banner (when on explicit new session route) */}
      {isExplicitNew && activeSession?.has_active_session && activeSession.session_id && (
        <div className="p-4 rounded-lg bg-amber-50 border border-amber-200 text-amber-900 flex flex-col sm:flex-row sm:items-center justify-between gap-4 shadow-sm">
          <div className="flex items-start gap-3">
            <AlertCircle className="h-5 w-5 text-amber-600 shrink-0 mt-0.5" />
            <div className="text-sm">
              <span className="font-bold">Active Interview In Progress:</span> You already have an ongoing Meeting Observer session
              {activeSession.candidate_name ? ` with candidate "${activeSession.candidate_name}"` : ''}.
              You must resume or end the active session before launching another interview.
            </div>
          </div>
          <Button
            type="button"
            variant="primary"
            size="sm"
            onClick={() => navigate(`/copilots/${activeSession.session_id}`)}
            className="shrink-0 bg-amber-600 hover:bg-amber-700 text-white"
          >
            Resume Active Session
            <ArrowRight className="h-4 w-4 ml-1.5" />
          </Button>
        </div>
      )}

      {errorMsg && (
        <div className="p-4 rounded-lg bg-yellow-50 border border-yellow-200 text-sm text-yellow-800 flex items-start gap-2.5">
          <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" />
          <div>{errorMsg}</div>
        </div>
      )}

      <form onSubmit={handleSubmit(onSubmit)} className="space-y-6">
        <Card className="space-y-6">
          {/* Microsoft Teams Meeting Link */}
          <div className="space-y-1.5">
            <Input
              label="Microsoft Teams Meeting Link"
              id="meeting_url"
              required
              placeholder="https://teams.microsoft.com/l/meetup-join/..."
              error={errors.meeting_url?.message}
              {...register('meeting_url')}
            />
            <p className="text-xs text-muted-gray">
              Paste the full invitation URL for the scheduled Microsoft Teams interview meeting.
            </p>
          </div>

          {/* Candidate Name & Interviewer Name (2-column layout) */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="space-y-1.5">
              <Input
                label="Candidate Name"
                id="candidate_name"
                required
                placeholder="e.g. Alex Johnson"
                error={errors.candidate_name?.message}
                {...register('candidate_name')}
              />
              <p className="text-xs text-muted-gray">
                Candidate's name for report dossiers and targeted verification questions.
              </p>
            </div>

            <div className="space-y-1.5">
              <Input
                label="Interviewer Name (Optional)"
                id="interviewer"
                placeholder="e.g. Sarah Connor"
                error={errors.interviewer?.message}
                {...register('interviewer')}
              />
              <p className="text-xs text-muted-gray">
                Distinguishes interviewers from candidates during dynamic speaker tracking.
              </p>
            </div>
          </div>

          {/* Job Description (JD) */}
          <TextArea
            label="Job Description (JD)"
            id="jd"
            required
            rows={6}
            placeholder="Paste the target job description or role requirements here..."
            error={errors.jd?.message}
            {...register('jd')}
          />

          {/* Resume Upload Box */}
          <ResumeUpload
            required
            uploadedFile={uploadedFile}
            isParsing={isParsing}
            onFileSelect={handleFileUpload}
            disabled={isSubmitting}
          />

          {/* Parsed Resume Content */}
          <TextArea
            label="Candidate Resume Content"
            id="resume"
            required
            rows={6}
            placeholder="Paste raw resume text here, or upload a PDF/TXT file above..."
            error={errors.resume?.message}
            {...register('resume')}
          />

          {/* Technical Coding Round Configuration Section */}
          <div className="border border-indigo-100 rounded-xl bg-indigo-50/30 p-4 space-y-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className="p-2 rounded-lg bg-indigo-100 text-indigo-700">
                  <Code2 className="h-5 w-5" />
                </div>
                <div>
                  <div className="flex items-center gap-2">
                    <label htmlFor="technical_coding_enabled" className="text-sm font-bold text-gray-900 cursor-pointer">
                      Technical Coding Round
                    </label>
                    <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-indigo-100 text-indigo-700 border border-indigo-200">
                      Module
                    </span>
                  </div>
                  <p className="text-xs text-muted-gray mt-0.5">
                    Enable a browser-based live coding round with automated test execution & AI evaluation.
                  </p>
                </div>
              </div>
              <label className="relative inline-flex items-center cursor-pointer">
                <input
                  type="checkbox"
                  id="technical_coding_enabled"
                  data-testid="technical-coding-toggle"
                  className="sr-only peer"
                  {...register('technical_coding_enabled')}
                />
                <div className="w-11 h-6 bg-gray-200 peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-indigo-600"></div>
              </label>
            </div>

            {/* Expanded Configuration Fields (Visible only when enabled) */}
            {technicalCodingEnabled && (
              <div data-testid="technical-coding-fields" className="pt-3 border-t border-indigo-100/80 space-y-4">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {/* Supported Programming Languages */}
                  <div className="space-y-2">
                    <label className="block text-xs font-semibold text-gray-700">
                      Supported Languages
                    </label>
                    <div className="flex items-center gap-4 pt-1">
                      <label className="flex items-center gap-2 text-xs text-gray-800 cursor-pointer">
                        <input
                          type="checkbox"
                          value="python"
                          defaultChecked
                          className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                          {...register('coding_languages')}
                        />
                        <span className="font-medium">Python</span>
                      </label>
                      <label className="flex items-center gap-2 text-xs text-gray-800 cursor-pointer">
                        <input
                          type="checkbox"
                          value="javascript"
                          defaultChecked
                          className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                          {...register('coding_languages')}
                        />
                        <span className="font-medium">JavaScript</span>
                      </label>
                    </div>
                    {errors.coding_languages && (
                      <p className="text-xs text-red-600">{errors.coding_languages.message}</p>
                    )}
                  </div>

                  {/* Difficulty */}
                  <div className="space-y-1.5">
                    <label htmlFor="coding_difficulty" className="block text-xs font-semibold text-gray-700">
                      Problem Difficulty
                    </label>
                    <select
                      id="coding_difficulty"
                      className="w-full text-xs rounded-lg border border-border-gray bg-white px-3 py-2 text-gray-900 shadow-xs focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"
                      {...register('coding_difficulty')}
                    >
                      <option value="easy">Easy</option>
                      <option value="medium">Medium</option>
                      <option value="hard">Hard</option>
                    </select>
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {/* Number of Questions */}
                  <div className="space-y-1.5">
                    <Input
                      label="Number of Questions (1-5)"
                      id="coding_questions_count"
                      type="number"
                      min={1}
                      max={5}
                      placeholder="2"
                      error={errors.coding_questions_count?.message}
                      {...register('coding_questions_count', { valueAsNumber: true })}
                    />
                  </div>

                  {/* Optional Duration */}
                  <div className="space-y-1.5">
                    <Input
                      label="Coding Round Duration (Minutes, Optional)"
                      id="coding_duration_minutes"
                      type="number"
                      min={5}
                      max={180}
                      placeholder="e.g. 45"
                      error={errors.coding_duration_minutes?.message}
                      {...register('coding_duration_minutes', {
                        setValueAs: (v) => (v === '' || v === null || v === undefined || isNaN(v) ? null : Number(v)),
                      })}
                    />
                  </div>
                </div>

                {/* Preferred Topics */}
                <div className="space-y-1.5">
                  <Input
                    label="Preferred Topics (Optional)"
                    id="coding_topics"
                    placeholder="e.g. Data Structures, Algorithms, String Manipulation"
                    error={errors.coding_topics?.message}
                    {...register('coding_topics')}
                  />
                  <p className="text-[11px] text-muted-gray">
                    Comma-separated topics or architectural themes to tailor coding problem generation.
                  </p>
                </div>

                {/* Candidate Access Link Management (Phase 2) */}
                <div
                  data-testid="candidate-link-management-panel"
                  className="pt-4 mt-2 border-t border-indigo-100 space-y-3 bg-white/70 p-3.5 rounded-xl border"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <LinkIcon className="h-4 w-4 text-indigo-600 shrink-0" />
                      <span className="text-xs font-bold text-gray-900">
                        Candidate Temporary Access Link
                      </span>
                    </div>

                    {/* Status Badge */}
                    <div data-testid="candidate-link-status-badge">
                      {linkStatus === 'ACTIVE' && (
                        <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-emerald-100 text-emerald-800 border border-emerald-200">
                          Active
                        </span>
                      )}
                      {linkStatus === 'EXPIRED' && (
                        <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-amber-100 text-amber-800 border border-amber-200">
                          Expired
                        </span>
                      )}
                      {linkStatus === 'REVOKED' && (
                        <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-red-100 text-red-800 border border-red-200">
                          Revoked
                        </span>
                      )}
                      {(linkStatus === 'NOT_GENERATED' || !linkStatus) && (
                        <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-gray-100 text-gray-600 border border-gray-200">
                          Not Generated
                        </span>
                      )}
                    </div>
                  </div>

                  {linkError && (
                    <div className="p-2.5 rounded-lg bg-red-50 border border-red-200 text-xs text-red-700 flex items-start gap-2">
                      <AlertCircle className="h-4 w-4 text-red-600 shrink-0 mt-0.5" />
                      <span>{linkError}</span>
                    </div>
                  )}

                  {candidateLink ? (
                    <div className="space-y-2">
                      <div className="flex items-center gap-2">
                        <input
                          type="text"
                          readOnly
                          value={candidateLink}
                          data-testid="candidate-link-input"
                          className="w-full text-xs font-mono bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5 text-slate-800 select-all"
                        />
                        <button
                          type="button"
                          onClick={handleCopyLink}
                          data-testid="copy-candidate-link-btn"
                          className="shrink-0 inline-flex items-center gap-1 px-3 py-1.5 text-xs font-semibold rounded-lg bg-indigo-600 text-white hover:bg-indigo-700 transition-colors shadow-xs"
                        >
                          {linkCopied ? (
                            <>
                              <Check className="h-3.5 w-3.5" />
                              Copied!
                            </>
                          ) : (
                            <>
                              <Copy className="h-3.5 w-3.5" />
                              Copy Link
                            </>
                          )}
                        </button>
                      </div>

                      <div className="flex items-center justify-between text-[11px] text-muted-gray pt-1">
                        <span className="flex items-center gap-1 text-slate-600 font-medium">
                          <Clock className="h-3.5 w-3.5 text-slate-400" />
                          {linkExpiresAt ? `Expires: ${new Date(linkExpiresAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : `Valid for ${linkDurationMinutes} minutes`}
                        </span>
                        <span className="text-[10px] text-amber-700 font-medium bg-amber-50 px-1.5 py-0.5 rounded border border-amber-200">
                          Token hidden after navigation
                        </span>
                      </div>
                    </div>
                  ) : linkStatus === 'ACTIVE' ? (
                    <p className="text-xs text-slate-600">
                      An active temporary link has been issued for this session. The secret token is hidden for security. Click <span className="font-semibold text-slate-800">Regenerate Link</span> if you need a new shareable link.
                    </p>
                  ) : (
                    <p className="text-xs text-slate-500">
                      Generate a temporary, secure access link allowing the candidate to enter the technical coding round directly without creating an account.
                    </p>
                  )}

                  {/* Actions Bar */}
                  <div className="flex items-center justify-between pt-2">
                    <div className="flex items-center gap-2">
                      <label htmlFor="link-duration-select" className="text-[11px] font-medium text-slate-600">
                        Link Expiry:
                      </label>
                      <select
                        id="link-duration-select"
                        value={linkDurationMinutes}
                        onChange={(e) => setLinkDurationMinutes(Number(e.target.value))}
                        disabled={isGeneratingLink || isRevokingLink}
                        className="text-xs rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-700 shadow-2xs focus:border-indigo-500 focus:outline-hidden"
                      >
                        <option value={60}>1 hour</option>
                        <option value={120}>2 hours (Default)</option>
                        <option value={240}>4 hours</option>
                        <option value={1440}>24 hours</option>
                      </select>
                    </div>

                    <div className="flex items-center gap-2">
                      {linkStatus === 'ACTIVE' && (
                        <button
                          type="button"
                          onClick={handleRevokeLink}
                          disabled={isRevokingLink || isGeneratingLink}
                          data-testid="revoke-candidate-link-btn"
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-xs font-semibold rounded-lg border border-red-200 text-red-600 hover:bg-red-50 transition-colors disabled:opacity-50"
                        >
                          {isRevokingLink ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <Trash2 className="h-3 w-3" />
                          )}
                          Revoke
                        </button>
                      )}

                      <button
                        type="button"
                        onClick={handleGenerateLink}
                        disabled={isGeneratingLink || isRevokingLink}
                        data-testid="generate-candidate-link-btn"
                        className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-semibold rounded-lg bg-indigo-50 text-indigo-700 border border-indigo-200 hover:bg-indigo-100 transition-colors disabled:opacity-50"
                      >
                        {isGeneratingLink ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : linkStatus === 'ACTIVE' ? (
                          <RefreshCw className="h-3.5 w-3.5" />
                        ) : (
                          <LinkIcon className="h-3.5 w-3.5" />
                        )}
                        {linkStatus === 'ACTIVE' ? 'Regenerate Link' : 'Generate Candidate Link'}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            )}
          </div>

          {/* Advanced Observer Directives Collapsible */}
          <div className="border border-border-gray/60 rounded-lg p-4 bg-secondary/30">
            <button
              type="button"
              onClick={() => setShowAdvancedPrompt((prev) => !prev)}
              className="flex items-center justify-between w-full text-left font-semibold text-xs text-primary"
            >
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-primary" />
                <span>Advanced AI Guidance Directives (Optional)</span>
              </div>
              {showAdvancedPrompt ? (
                <ChevronUp className="h-4 w-4 text-muted-gray" />
              ) : (
                <ChevronDown className="h-4 w-4 text-muted-gray" />
              )}
            </button>

            {showAdvancedPrompt && (
              <div className="mt-3 space-y-2">
                <TextArea
                  id="custom_prompt"
                  rows={8}
                  placeholder="Specify custom interview criteria, focus areas, or evaluation rubrics..."
                  error={errors.custom_prompt?.message}
                  {...register('custom_prompt')}
                />
                <p className="text-[11px] text-muted-gray">
                  Customize the AI Observer's guidance criteria, domain-specific deep-dive questions, and focus areas.
                </p>
              </div>
            )}
          </div>
        </Card>

        {/* Action Buttons */}
        <div className="flex items-center justify-end gap-3">
          <Button
            type="button"
            variant="outline"
            onClick={() => navigate('/')}
            disabled={isSubmitting || isParsing}
          >
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            isLoading={isSubmitting}
            disabled={isParsing || Boolean(isExplicitNew && activeSession?.has_active_session)}
          >
            <Video className="h-4 w-4 mr-2" />
            {isSubmitting ? 'Joining Meeting as Observer...' : 'Launch Meeting Observer'}
          </Button>
        </div>
      </form>
    </div>
  );
};
