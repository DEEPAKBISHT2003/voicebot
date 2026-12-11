import React, { useState, useEffect, useCallback } from 'react';
import { useNavigate, useLocation } from 'react-router-dom';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import * as zod from 'zod';
import {
  Video,
  AlertCircle,
  ArrowRight,
  Code2,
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
  jd: zod
    .string()
    .refine(
      (val) => val.trim().length >= 10,
      'Job description must be at least 10 characters.'
    ),
  resume: zod
    .string()
    .refine(
      (val) => val.trim().length >= 10,
      'Resume text must be at least 10 characters (upload a file or paste text below).'
    ),
  custom_prompt: zod.string().optional(),
  technical_coding_enabled: zod.boolean().optional(),
});

type FormData = zod.infer<typeof schema>;

// Set to true to enable Technical Coding Round toggle, false to keep it visible but disabled
const IS_TECHNICAL_CODING_ENABLED = true;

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
  const [isParsingJd, setIsParsingJd] = useState(false);
  const [isParsingResume, setIsParsingResume] = useState(false);
  const [showAdvancedPrompt] = useState(false);

  // File upload state
  const [uploadedJdFile, setUploadedJdFile] = useState<File | null>(null);
  const [uploadedResumeFile, setUploadedResumeFile] = useState<File | null>(null);

  const isParsingAny = isParsingJd || isParsingResume;

  const {
    register,
    handleSubmit,
    setValue,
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
    },
  });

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

  const handleDocumentUpload = async (
    file: File,
    field: 'jd' | 'resume',
    setFile: React.Dispatch<React.SetStateAction<File | null>>,
    setParsing: React.Dispatch<React.SetStateAction<boolean>>,
    emptyErrorMessage: string,
    failErrorMessage: string
  ) => {
    setFile(file);
    setErrorMsg(null);
    setParsing(true);

    try {
      const extractedText = await parseResumeFile(file);
      if (!extractedText || extractedText.trim().length === 0) {
        setErrorMsg(emptyErrorMessage);
      } else {
        setValue(field, extractedText, { shouldValidate: true });
      }
    } catch (err: any) {
      console.error(`Failed to parse ${field} file:`, err);
      setErrorMsg(
        err.response?.data?.detail ||
        err.message ||
        failErrorMessage
      );
    } finally {
      setParsing(false);
    }
  };

  const handleJdFileUpload = (file: File) =>
    handleDocumentUpload(
      file,
      'jd',
      setUploadedJdFile,
      setIsParsingJd,
      'No text detected in this job description file. Please paste or type the job description below, or launch without one.',
      'Failed to automatically parse the job description file. Please paste or type the job description below, or launch without one.'
    );

  const handleResumeFileUpload = (file: File) =>
    handleDocumentUpload(
      file,
      'resume',
      setUploadedResumeFile,
      setIsParsingResume,
      'Zero text detected in this file. Please manually paste or type candidate resume details below.',
      'Failed to automatically parse the file. Please manually paste or type candidate resume details below.'
    );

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
        jd: data.jd?.trim() || '',
        resume: data.resume || '',
        custom_prompt: data.custom_prompt || DEFAULT_COPILOT_PROMPT,
        interviewer: data.interviewer?.trim() || undefined,
        candidate_name: data.candidate_name.trim(),
        technical_coding_enabled: IS_TECHNICAL_CODING_ENABLED
          ? Boolean(data.technical_coding_enabled)
          : false,
      };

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
    <div className="w-full max-w-none space-y-6">
      <div>
        <h1 className="text-xl font-bold text-primary flex items-center gap-2.5">
          <Video className="h-6 w-6 text-primary shrink-0" />
          Appz Observer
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
        {/* Section A: Interview Details */}
        <Card className="space-y-6">
          <div className="border-b border-border-gray pb-3">
            <h2 className="text-base font-bold text-primary">Interview Details</h2>
            <p className="text-xs text-muted-gray mt-0.5">
              Meeting connection details, interviewer name, and job description.
            </p>
          </div>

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

          {/* Interviewer Name (Optional) */}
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

          {/* Job Description (JD) & Optional JD Document Upload */}
          <div className="space-y-4">
            <ResumeUpload
              label="Job Description (Optional)"
              helperText="Optional — upload PDF, DOCX, or TXT to auto-fill Job Description (up to 10MB)"
              parsingText="Parsing job description file..."
              uploadedFile={uploadedJdFile}
              isParsing={isParsingJd}
              onFileSelect={handleJdFileUpload}
              disabled={isSubmitting}
            />

            <TextArea
              label="Job Description Content (JD)"
              id="jd"
              required
              rows={6}
              placeholder="Paste the target job description or role requirements here, or upload a file above..."
              error={errors.jd?.message}
              {...register('jd')}
            />
          </div>
        </Card>

        {/* Section B: Candidate Information */}
        <Card className="space-y-6">
          <div className="border-b border-border-gray pb-3">
            <h2 className="text-base font-bold text-primary">Candidate Information</h2>
            <p className="text-xs text-muted-gray mt-0.5">
              Provide the candidate&apos;s name and resume text manually or by uploading a document.
            </p>
          </div>

          {/* Candidate Name */}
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
              Candidate&apos;s name for report dossiers and targeted verification questions.
            </p>
          </div>

          {/* Resume Upload Box & Parsed Resume Content */}
          <div className="space-y-4">
            <ResumeUpload
              label="Resume (Optional)"
              helperText="Optional — upload PDF, DOCX, or TXT to auto-fill Candidate Resume Content (up to 10MB)"
              parsingText="Parsing resume file..."
              uploadedFile={uploadedResumeFile}
              isParsing={isParsingResume}
              onFileSelect={handleResumeFileUpload}
              disabled={isSubmitting}
            />

            <TextArea
              label="Resume Content"
              id="resume"
              required
              rows={6}
              placeholder="Paste raw resume text here, or upload a PDF, DOCX, or TXT file above..."
              error={errors.resume?.message}
              {...register('resume')}
            />
          </div>

          {/* Technical Coding Round Configuration Section */}
          <div className="border border-indigo-100 rounded-xl bg-indigo-50/30 p-4 space-y-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className="p-2 rounded-lg bg-indigo-100 text-indigo-700">
                  <Code2 className="h-5 w-5" />
                </div>
                <div>
                  <div className="flex items-center gap-2">
                    <label
                      htmlFor="technical_coding_enabled"
                      className={`text-sm font-bold text-gray-900 ${IS_TECHNICAL_CODING_ENABLED ? 'cursor-pointer' : 'cursor-not-allowed opacity-60'
                        }`}
                    >
                      Technical Coding Round
                    </label>
                  </div>
                  <p className="text-xs text-muted-gray mt-0.5">
                    Enable a browser-based live coding round with automated test execution & AI evaluation.
                  </p>
                </div>
              </div>
              <label
                className={`relative inline-flex items-center ${IS_TECHNICAL_CODING_ENABLED ? 'cursor-pointer' : 'cursor-not-allowed opacity-50'
                  }`}
              >
                <input
                  type="checkbox"
                  id="technical_coding_enabled"
                  data-testid="technical-coding-toggle"
                  disabled={!IS_TECHNICAL_CODING_ENABLED}
                  className="sr-only peer"
                  {...register('technical_coding_enabled')}
                />
                <div className="w-11 h-6 bg-gray-200 peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-indigo-600"></div>
              </label>
            </div>
          </div>

          {/* Advanced Observer Directives Collapsible */}
          <div>
            {/* <button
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
            </button> */}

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
            disabled={isSubmitting || isParsingAny}
          >
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            isLoading={isSubmitting}
            disabled={isParsingAny || Boolean(isExplicitNew && activeSession?.has_active_session)}
          >
            <Video className="h-4 w-4 mr-2" />
            {isSubmitting ? 'Joining Meeting as Observer...' : 'Launch Meeting Observer'}
          </Button>
        </div>
      </form>
    </div>
  );
};
