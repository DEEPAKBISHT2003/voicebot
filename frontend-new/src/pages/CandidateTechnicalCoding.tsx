import React, { useState, useEffect, useCallback, useRef } from 'react';
import Editor from '@monaco-editor/react';
import {
  Code2,
  Clock,
  ShieldAlert,
  Loader2,
  Info,
  Play,
  Send,
  RotateCcw,
  FileCode,
  User,
  Lock,
  RefreshCw,
  AlertCircle,
  Terminal,
  Sliders,
  Pause,
} from 'lucide-react';
import {
  validateCandidateToken,
  bootstrapCandidateWorkspace,
  executeCandidateCode,
  getCandidateTechnicalCodingWebSocketUrl,
  type CandidateValidationResponse,
  type CandidateQuestion,
  type CodeExecutionResult,
} from '../api/copilot';

type ValidationState =
  | 'LOADING'
  | 'NO_TOKEN'
  | 'VALID'
  | 'EXPIRED'
  | 'REVOKED'
  | 'INVALID'
  | 'INELIGIBLE'
  | 'RATE_LIMITED';

const DEFAULT_PYTHON_STARTER = `# Write your Python solution below
# Available: Python 3

def solution():
    """
    Implement your solution here.
    """
    pass
`;

const DEFAULT_JS_STARTER = `// Write your JavaScript solution below
// Available: Node.js / ES6+

function solution() {
  // Implement your solution here
}
`;

export const CandidateTechnicalCoding: React.FC = () => {
  const [state, setState] = useState<ValidationState>('LOADING');
  const [sessionData, setSessionData] = useState<CandidateValidationResponse | null>(null);
  const [errorDetail, setErrorDetail] = useState<string | null>(null);
  const [selectedLanguage, setSelectedLanguage] = useState<'python' | 'javascript'>('python');
  // Per-question draft dictionary: ensures candidate code is preserved when switching questions
  const [draftsByQuestionId, setDraftsByQuestionId] = useState<
    Record<string, { python: string; javascript: string }>
  >({});
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [remainingSeconds, setRemainingSeconds] = useState<number | null>(null);
  const [isRoundPaused, setIsRoundPaused] = useState<boolean>(false);
  const [pauseMessage, setPauseMessage] = useState<string>(
    'The coding round has been paused by the interviewer.'
  );

  // Execution & Output Panel State (Phase 4)
  const [stdin, setStdin] = useState<string>('');
  const [isRunning, setIsRunning] = useState<boolean>(false);
  const [executionResult, setExecutionResult] = useState<CodeExecutionResult | null>(null);
  const [activeConsoleTab, setActiveConsoleTab] = useState<'output' | 'stdin'>('output');

  // Store active candidate token strictly in component memory (ref)
  const tokenRef = useRef<string | null>(null);

  // Timer interval for server-provided started_at timestamp
  useEffect(() => {
    if (!sessionData?.started_at || !sessionData?.duration_minutes) {
      setRemainingSeconds(null);
      return;
    }

    const startTime = new Date(sessionData.started_at).getTime();
    if (isNaN(startTime)) {
      setRemainingSeconds(null);
      return;
    }

    const durationMs = sessionData.duration_minutes * 60 * 1000;
    const endTime = startTime + durationMs;

    const updateCountdown = () => {
      const now = Date.now();
      const diff = Math.max(0, Math.floor((endTime - now) / 1000));
      setRemainingSeconds(diff);
    };

    updateCountdown();
    const interval = setInterval(updateCountdown, 1000);
    return () => clearInterval(interval);
  }, [sessionData?.started_at, sessionData?.duration_minutes]);

  // Format remaining seconds into MM:SS or HH:MM:SS
  const formatRemainingTime = (totalSec: number | null): string => {
    if (totalSec === null) return '';
    if (totalSec <= 0) return 'Time Expired';
    const hrs = Math.floor(totalSec / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    if (hrs > 0) {
      return `${hrs.toString().padStart(2, '0')}:${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
    }
    return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
  };

  // Populate starter drafts once session question is loaded (keyed by question ID)
  const initializeDrafts = useCallback(
    (question: CandidateQuestion | null | undefined, forceReset: boolean = false) => {
      if (!question) return;
      const qid = String(question.id);
      setDraftsByQuestionId((prev) => {
        if (!forceReset && prev[qid]) {
          return prev;
        }
        const pyStarter = question.starter_code?.python || DEFAULT_PYTHON_STARTER;
        const jsStarter = question.starter_code?.javascript || DEFAULT_JS_STARTER;
        return {
          ...prev,
          [qid]: {
            python: forceReset ? pyStarter : prev[qid]?.python || pyStarter,
            javascript: forceReset ? jsStarter : prev[qid]?.javascript || jsStarter,
          },
        };
      });
    },
    []
  );

  // Extract token and bootstrap session
  useEffect(() => {
    let token: string | null = null;

    // 1. Primary secure mechanism: Extract token from URL fragment (#token=...)
    const hash = window.location.hash;
    if (hash && hash.length > 1) {
      const cleanHash = hash.startsWith('#') ? hash.slice(1) : hash;
      const params = new URLSearchParams(cleanHash);
      token = params.get('token');
      if (!token && cleanHash.length >= 16 && !cleanHash.includes('=')) {
        token = cleanHash;
      }
    }

    // 2. Fallback: Search parameters (?token=...)
    if (!token) {
      const searchParams = new URLSearchParams(window.location.search);
      token = searchParams.get('token');
    }

    // 3. Fallback: Tab SessionStorage (persists across page reloads in the same browser tab)
    if (!token) {
      try {
        token = sessionStorage.getItem('candidate_tech_token');
      } catch {
        // Ignore storage access errors
      }
    }

    if (!token || token.trim().length === 0) {
      setState('NO_TOKEN');
      return;
    }

    // Browser Token Cleanup (Review 3):
    // Immediately remove token fragment from address bar and history to prevent leakage
    try {
      if (window.location.hash) {
        window.history.replaceState(null, '', window.location.pathname + window.location.search);
      }
      if (window.location.search && window.location.search.includes('token')) {
        const cleanUrl = new URL(window.location.href);
        cleanUrl.searchParams.delete('token');
        window.history.replaceState(null, '', cleanUrl.pathname + (cleanUrl.search || ''));
      }
    } catch {
      // Ignore URL replacement errors in test/unsupported environments
    }

    const cleanToken = token.trim();
    tokenRef.current = cleanToken;
    try {
      sessionStorage.setItem('candidate_tech_token', cleanToken);
    } catch {
      // Ignore storage write errors
    }

    const verifyToken = async (rawToken: string) => {
      setState('LOADING');
      setErrorDetail(null);

      try {
        const res = await validateCandidateToken(rawToken);
        if (res && res.valid) {
          setSessionData(res);
          setState('VALID');
          initializeDrafts(res.question);
          try {
            sessionStorage.setItem('candidate_tech_token', rawToken);
          } catch {
            // Ignore storage write errors
          }
        } else {
          try {
            sessionStorage.removeItem('candidate_tech_token');
          } catch {
            // Ignore storage write errors
          }
          const status = res?.status;
          if (status === 'EXPIRED') {
            setState('EXPIRED');
          } else if (status === 'REVOKED') {
            setState('REVOKED');
          } else if (status === 'INELIGIBLE') {
            setState('INELIGIBLE');
          } else {
            setState('INVALID');
          }
          setErrorDetail(res?.detail || 'Invalid access token');
        }
      } catch (err: any) {
        const status = err.response?.status;
        const detail = err.response?.data?.detail || err.message || '';

        if (status === 429) {
          setState('RATE_LIMITED');
          setErrorDetail(detail || 'Too many attempts. Please try again later.');
        } else if (detail.toLowerCase().includes('expired')) {
          try { sessionStorage.removeItem('candidate_tech_token'); } catch {}
          setState('EXPIRED');
          setErrorDetail(detail);
        } else if (detail.toLowerCase().includes('revoked')) {
          try { sessionStorage.removeItem('candidate_tech_token'); } catch {}
          setState('REVOKED');
          setErrorDetail(detail);
        } else if (detail.toLowerCase().includes('no longer active') || detail.toLowerCase().includes('ended')) {
          try { sessionStorage.removeItem('candidate_tech_token'); } catch {}
          setState('INELIGIBLE');
          setErrorDetail(detail);
        } else {
          try { sessionStorage.removeItem('candidate_tech_token'); } catch {}
          setState('INVALID');
          setErrorDetail(detail || 'Invalid or unrecognizable access token');
        }
      }
    };

    verifyToken(cleanToken);
  }, [initializeDrafts]);

  // Phase 5: Real-time candidate WebSocket connection for live synchronization
  useEffect(() => {
    const token = tokenRef.current;
    if (state !== 'VALID' || !token) return;

    let ws: WebSocket | null = null;
    let pingInterval: any = null;
    let isDisposed = false;

    try {
      const wsUrl = getCandidateTechnicalCodingWebSocketUrl(token);
      ws = new WebSocket(wsUrl);

      ws.onopen = () => {
        // Send initial first-message authentication payload
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'authenticate', token }));
        }

        // Send heartbeat ping every 25 seconds
        pingInterval = setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send('ping');
          }
        }, 25000);
      };

      ws.onmessage = (event) => {
        if (isDisposed) return;
        try {
          if (event.data === 'pong') return;
          const msg = JSON.parse(event.data);

          if (msg.type === 'technical_coding.session_state') {
            if (msg.data?.status === 'PAUSED') {
              setIsRoundPaused(true);
            } else if (msg.data?.status === 'COMPLETED') {
              setState('INELIGIBLE');
              try { sessionStorage.removeItem('candidate_tech_token'); } catch {}
            }
            if (msg.data?.question) {
              setSessionData((prev) => (prev ? { ...prev, question: msg.data.question } : null));
              initializeDrafts(msg.data.question);
            }
          } else if (msg.type === 'technical_coding.question_published') {
            const newQ = msg.data?.question ?? msg.data;
            if (newQ && newQ.id) {
              setSessionData((prev) => (prev ? { ...prev, question: newQ } : null));
              initializeDrafts(newQ);
            }
          } else if (msg.type === 'technical_coding.question_updated') {
            const updatedQ = msg.data?.question !== undefined ? msg.data.question : msg.data;
            setSessionData((prev) => (prev ? { ...prev, question: updatedQ } : null));
            if (updatedQ) {
              initializeDrafts(updatedQ);
            }
          } else if (msg.type === 'technical_coding.round_paused') {
            setIsRoundPaused(true);
            if (msg.data?.message) {
              setPauseMessage(msg.data.message);
            }
          } else if (msg.type === 'technical_coding.round_resumed') {
            setIsRoundPaused(false);
          } else if (msg.type === 'technical_coding.round_ended') {
            setState('INELIGIBLE');
            try { sessionStorage.removeItem('candidate_tech_token'); } catch {}
          }
        } catch (e) {
          console.warn('[CandidateWS] Failed to parse message:', e);
        }
      };

      ws.onerror = (e) => {
        console.debug('[CandidateWS] Notice: WebSocket connection', e);
      };

      ws.onclose = () => {
        if (pingInterval) clearInterval(pingInterval);
      };
    } catch (err) {
      console.warn('[CandidateWS] Failed to connect WebSocket:', err);
    }

    return () => {
      isDisposed = true;
      if (pingInterval) clearInterval(pingInterval);
      if (ws) {
        ws.close();
      }
    };
  }, [state, initializeDrafts]);

  // Handler for refreshing published question without reloading entire page
  const handleRefreshQuestion = async () => {
    const token = tokenRef.current;
    if (!token) return;

    setIsRefreshing(true);
    try {
      const res = await bootstrapCandidateWorkspace(token);
      if (res && res.valid) {
        setSessionData(res);
        if (res.question) {
          initializeDrafts(res.question);
        }
      }
    } catch {
      // Ignore transient errors on manual refresh
    } finally {
      setIsRefreshing(false);
    }
  };

  const question = sessionData?.question;
  const activeQuestionId = question?.id ? String(question.id) : '__default__';

  const getActiveCode = useCallback((): string => {
    if (draftsByQuestionId[activeQuestionId] && draftsByQuestionId[activeQuestionId][selectedLanguage] !== undefined) {
      return draftsByQuestionId[activeQuestionId][selectedLanguage];
    }
    return selectedLanguage === 'python'
      ? question?.starter_code?.python || DEFAULT_PYTHON_STARTER
      : question?.starter_code?.javascript || DEFAULT_JS_STARTER;
  }, [draftsByQuestionId, activeQuestionId, selectedLanguage, question]);

  // Editor code change handler: updates draft only for currently active question & language
  const handleCodeChange = (val?: string) => {
    setDraftsByQuestionId((prev) => {
      const existing = prev[activeQuestionId] || {
        python: question?.starter_code?.python || DEFAULT_PYTHON_STARTER,
        javascript: question?.starter_code?.javascript || DEFAULT_JS_STARTER,
      };
      return {
        ...prev,
        [activeQuestionId]: {
          ...existing,
          [selectedLanguage]: val ?? '',
        },
      };
    });
  };

  // Phase 4 & 5: Candidate code execution handler
  const handleRunCode = async () => {
    const token = tokenRef.current;
    if (!token || isRunning || isRoundPaused) return;

    const sourceCode = getActiveCode();
    if (!sourceCode || !sourceCode.trim()) {
      return;
    }

    setIsRunning(true);
    setActiveConsoleTab('output');

    try {
      const res = await executeCandidateCode({
        token,
        language: selectedLanguage,
        source_code: sourceCode,
        stdin,
      });
      setExecutionResult(res);
    } catch (err: any) {
      const status = err.response?.status;
      const detail = err.response?.data?.detail || err.message || 'Execution request failed';
      setExecutionResult({
        status: status === 429 ? 'RATE_LIMITED' : 'INTERNAL_ERROR',
        message: detail,
      });
    } finally {
      setIsRunning(false);
    }
  };

  // Reset starter code for the active question & language
  const handleResetTemplate = () => {
    if (
      window.confirm(
        'Are you sure you want to reset your code to the initial starter template? Current unsaved draft for this language will be replaced.'
      )
    ) {
      const starter =
        selectedLanguage === 'python'
          ? question?.starter_code?.python || DEFAULT_PYTHON_STARTER
          : question?.starter_code?.javascript || DEFAULT_JS_STARTER;

      setDraftsByQuestionId((prev) => ({
        ...prev,
        [activeQuestionId]: {
          ...(prev[activeQuestionId] || { python: '', javascript: '' }),
          [selectedLanguage]: starter,
        },
      }));
    }
  };

  // -------------------------------------------------------------
  // NON-VALID OR ERROR STATES (Centred Card Presentation)
  // -------------------------------------------------------------
  if (state !== 'VALID') {
    return (
      <div className="min-h-screen bg-slate-50 flex flex-col justify-center items-center p-4 selection:bg-indigo-500 selection:text-white">
        {/* Top Branding Header */}
        <div className="mb-6 flex items-center gap-2.5">
          <div className="p-2.5 rounded-xl bg-indigo-600 text-white shadow-md shadow-indigo-200">
            <Code2 className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-slate-900 tracking-tight">Appz AI Interviewer</h1>
            <p className="text-xs text-slate-500 font-medium">Technical Coding Assessment Portal</p>
          </div>
        </div>

        {/* Main Container Card */}
        <div className="w-full max-w-lg bg-white rounded-2xl shadow-xl shadow-slate-200/60 border border-slate-100 p-6 md:p-8 transition-all">
          {/* State: LOADING */}
          {state === 'LOADING' && (
            <div data-testid="candidate-state-loading" className="flex flex-col items-center text-center py-10 space-y-4">
              <Loader2 className="h-10 w-10 text-indigo-600 animate-spin" />
              <div className="space-y-1">
                <h2 className="text-base font-semibold text-slate-800">Verifying Access Link</h2>
                <p className="text-xs text-slate-500">
                  Please hold on while we securely validate your temporary assessment token...
                </p>
              </div>
            </div>
          )}

          {/* State: NO TOKEN */}
          {state === 'NO_TOKEN' && (
            <div data-testid="candidate-state-no-token" className="flex flex-col items-center text-center py-6 space-y-4">
              <div className="p-3.5 rounded-full bg-amber-50 text-amber-600 border border-amber-200">
                <AlertCircle className="h-8 w-8" />
              </div>
              <div className="space-y-1.5">
                <h2 className="text-lg font-bold text-slate-800">No Access Token Provided</h2>
                <p className="text-xs text-slate-600 leading-relaxed max-w-sm">
                  This portal requires a secure temporary access link. Please click the full invitation link provided by your interviewer.
                </p>
              </div>
              <div className="p-3.5 bg-slate-50 rounded-xl border border-slate-200 text-left text-xs text-slate-500 space-y-1 w-full">
                <span className="font-semibold text-slate-700 flex items-center gap-1.5">
                  <Info className="h-3.5 w-3.5 text-slate-400" /> Note for candidates:
                </span>
                <p>
                  Your access link looks like:{' '}
                  <code className="bg-slate-200/60 px-1 py-0.5 rounded text-[11px] text-slate-700 font-mono">
                    /candidate/technical-coding#token=...
                  </code>
                </p>
              </div>
            </div>
          )}

          {/* State: EXPIRED */}
          {state === 'EXPIRED' && (
            <div data-testid="candidate-state-expired" className="flex flex-col items-center text-center py-6 space-y-4">
              <div className="p-3.5 rounded-full bg-amber-50 text-amber-600 border border-amber-200">
                <Clock className="h-8 w-8" />
              </div>
              <div className="space-y-1.5">
                <h2 className="text-lg font-bold text-slate-800">Candidate Link Expired</h2>
                <p className="text-xs text-slate-600 leading-relaxed max-w-sm">
                  This temporary assessment link has passed its expiration time.
                </p>
              </div>
              <div className="p-4 bg-amber-50/50 rounded-xl border border-amber-100 text-xs text-amber-800 text-left w-full space-y-1">
                <p className="font-semibold">What should I do?</p>
                <p>Please contact your interviewer in the Microsoft Teams meeting to regenerate an active access link.</p>
              </div>
            </div>
          )}

          {/* State: REVOKED */}
          {state === 'REVOKED' && (
            <div data-testid="candidate-state-revoked" className="flex flex-col items-center text-center py-6 space-y-4">
              <div className="p-3.5 rounded-full bg-red-50 text-red-600 border border-red-200">
                <ShieldAlert className="h-8 w-8" />
              </div>
              <div className="space-y-1.5">
                <h2 className="text-lg font-bold text-slate-800">Candidate Link Revoked</h2>
                <p className="text-xs text-slate-600 leading-relaxed max-w-sm">
                  This access link was deactivated or replaced by the interviewer.
                </p>
              </div>
              <div className="p-4 bg-slate-50 rounded-xl border border-slate-200 text-xs text-slate-600 text-left w-full space-y-1">
                <p className="font-semibold text-slate-700">Need access?</p>
                <p>Request an updated link directly from your interviewer.</p>
              </div>
            </div>
          )}

          {/* State: INELIGIBLE */}
          {state === 'INELIGIBLE' && (
            <div data-testid="candidate-state-ineligible" className="flex flex-col items-center text-center py-6 space-y-4">
              <div className="p-3.5 rounded-full bg-slate-100 text-slate-600 border border-slate-300">
                <Clock className="h-8 w-8" />
              </div>
              <div className="space-y-1.5">
                <h2 className="text-lg font-bold text-slate-800">Session Concluded</h2>
                <p className="text-xs text-slate-600 leading-relaxed max-w-sm">
                  This technical coding round has already been completed or is no longer active.
                </p>
              </div>
              <div className="p-4 bg-slate-50 rounded-xl border border-slate-200 text-xs text-slate-600 text-left w-full space-y-1">
                <p className="font-semibold text-slate-700">Interview Status</p>
                <p>The coding evaluation for this interview has concluded. Please contact your interviewer if you require further assistance.</p>
              </div>
            </div>
          )}

          {/* State: INVALID */}
          {state === 'INVALID' && (
            <div data-testid="candidate-state-invalid" className="flex flex-col items-center text-center py-6 space-y-4">
              <div className="p-3.5 rounded-full bg-red-50 text-red-600 border border-red-200">
                <AlertCircle className="h-8 w-8" />
              </div>
              <div className="space-y-1.5">
                <h2 className="text-lg font-bold text-slate-800">Invalid Access Token</h2>
                <p className="text-xs text-slate-600 leading-relaxed max-w-sm">
                  The provided link could not be recognized or verified against an active interview session.
                </p>
              </div>
              {errorDetail && (
                <p className="text-xs text-red-600 font-mono bg-red-50 px-3 py-1.5 rounded-lg border border-red-100">
                  {errorDetail}
                </p>
              )}
            </div>
          )}

          {/* State: RATE LIMITED */}
          {state === 'RATE_LIMITED' && (
            <div data-testid="candidate-state-rate-limited" className="flex flex-col items-center text-center py-6 space-y-4">
              <div className="p-3.5 rounded-full bg-red-50 text-red-600 border border-red-200">
                <ShieldAlert className="h-8 w-8" />
              </div>
              <div className="space-y-1.5">
                <h2 className="text-lg font-bold text-slate-800">Too Many Verification Attempts</h2>
                <p className="text-xs text-slate-600 leading-relaxed max-w-sm">
                  For security reasons, access verification has been temporarily throttled. Please wait a few moments before retrying.
                </p>
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }

  // -------------------------------------------------------------
  // VALID STATE: CANDIDATE CODING WORKSPACE
  // -------------------------------------------------------------
  return (
    <div
      data-testid="candidate-state-valid"
      className="h-screen w-screen flex flex-col bg-slate-900 text-slate-100 overflow-hidden font-sans selection:bg-indigo-500 selection:text-white"
    >
      {/* 1. TOP HEADER */}
      <header className="h-14 bg-slate-950 border-b border-slate-800 px-4 flex items-center justify-between shrink-0 z-10">
        {/* Branding & Round Info */}
        <div className="flex items-center gap-3">
          <div className="p-2 rounded-lg bg-indigo-600 text-white shadow-sm shadow-indigo-500/20">
            <Code2 className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-bold text-white tracking-tight">Appz AI Interviewer</h1>
              <span className="hidden sm:inline-block text-[11px] font-semibold uppercase px-2 py-0.5 rounded bg-indigo-950/80 text-indigo-300 border border-indigo-800/60">
                Technical Coding Round Ready
              </span>
            </div>
            <p className="text-[11px] text-slate-400 flex items-center gap-1.5">
              <User className="h-3 w-3 text-slate-500" />
              <span data-testid="candidate-name-display" className="font-semibold text-slate-300">
                {sessionData?.candidate_name || 'Candidate'}
              </span>
            </p>
          </div>
        </div>

        {/* Center / Status & Timer */}
        <div className="flex items-center gap-2 sm:gap-4 text-xs">
          {/* Status pill */}
          <div className="hidden md:flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-950/60 text-emerald-400 border border-emerald-800/50 text-[11px] font-medium">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
            <span>Round Active</span>
          </div>

          {/* Session Timing display */}
          <div
            data-testid="session-timer"
            className="flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-slate-800 text-slate-200 border border-slate-700 font-mono text-[11px]"
          >
            <Clock className="h-3.5 w-3.5 text-indigo-400" />
            {remainingSeconds !== null ? (
              <span className={remainingSeconds <= 300 ? 'text-rose-400 font-bold' : ''}>
                {formatRemainingTime(remainingSeconds)}
              </span>
            ) : (
              <span>
                Allocated Time: {sessionData?.duration_minutes ? `${sessionData.duration_minutes} minutes` : '45 minutes'}
              </span>
            )}
          </div>

          {/* Memory Draft Warning */}
          <div
            data-testid="draft-memory-indicator"
            className="hidden lg:flex items-center gap-1 text-[11px] text-amber-300/90 bg-amber-950/40 px-2.5 py-1 rounded border border-amber-800/40"
            title="Code is stored in browser memory only and will reset upon page reload."
          >
            <Info className="h-3 w-3 text-amber-400 shrink-0" />
            <span>Draft in browser memory (do not refresh)</span>
          </div>
        </div>

        {/* Right / Quick Language Indicator */}
        <div className="flex items-center gap-2">
          <div className="hidden sm:flex items-center gap-1 text-[11px] text-slate-400">
            <span>Mode:</span>
            <span className="px-1.5 py-0.5 rounded bg-slate-800 text-indigo-300 font-mono font-semibold uppercase">
              {selectedLanguage}
            </span>
          </div>
        </div>
      </header>

      {/* 2. SPLIT WORKSPACE BODY (Desktop: Left ~40%, Right ~60%; Mobile: Stacked) */}
      <div className="flex-1 flex flex-col md:flex-row overflow-hidden">
        {/* LEFT PANEL: PROBLEM PRESENTATION */}
        <aside className="w-full md:w-5/12 lg:w-2/5 h-1/2 md:h-full flex flex-col bg-slate-900 border-r border-slate-800 overflow-hidden">
          {question ? (
            <div className="flex-1 flex flex-col overflow-hidden">
              {/* Problem Sub-Header */}
              <div className="p-4 border-b border-slate-800 bg-slate-950/40 shrink-0 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-mono text-slate-400 font-semibold">
                    Question #{question.question_number || 1}
                  </span>
                  <div className="flex items-center gap-2">
                    {/* Difficulty Badge */}
                    <span
                      data-testid="problem-difficulty"
                      className={`text-[10px] font-bold uppercase px-2 py-0.5 rounded border ${
                        (question.difficulty || 'medium').toLowerCase() === 'easy'
                          ? 'bg-emerald-950/80 text-emerald-400 border-emerald-800/60'
                          : (question.difficulty || 'medium').toLowerCase() === 'hard'
                          ? 'bg-rose-950/80 text-rose-400 border-rose-800/60'
                          : 'bg-amber-950/80 text-amber-400 border-amber-800/60'
                      }`}
                    >
                      {question.difficulty || 'medium'}
                    </span>

                    {/* Topic Badge */}
                    {question.topic && (
                      <span className="text-[10px] font-medium px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">
                        {question.topic}
                      </span>
                    )}
                  </div>
                </div>

                <h2 data-testid="problem-title" className="text-base md:text-lg font-bold text-white tracking-tight">
                  {question.title || 'Untitled Problem'}
                </h2>
              </div>

              {/* Scrollable Problem Content */}
              <div className="flex-1 overflow-y-auto p-4 md:p-6 space-y-6 text-slate-300 text-xs leading-relaxed">
                {/* Problem Description (Safe text rendering, no arbitrary HTML) */}
                <div data-testid="problem-description" className="space-y-3 text-slate-200">
                  {(question.description || '').split('\n\n').map((paragraph, idx) => (
                    <p key={idx} className="whitespace-pre-line leading-relaxed">
                      {paragraph}
                    </p>
                  ))}
                </div>

                {/* Input/Output Examples */}
                {Array.isArray(question.examples) && question.examples.length > 0 && (
                  <div data-testid="problem-examples" className="space-y-3">
                    <h3 className="text-xs font-bold text-slate-200 uppercase tracking-wider">Examples</h3>
                    <div className="space-y-3">
                      {question.examples.map((ex, idx) => (
                        <div
                          key={idx}
                          className="bg-slate-950/60 border border-slate-800 rounded-lg p-3 space-y-2 text-xs"
                        >
                          <div className="font-semibold text-slate-400 text-[11px]">Example {idx + 1}:</div>
                          <div>
                            <span className="text-slate-400 block text-[11px] mb-1">Input:</span>
                            <pre className="bg-slate-900 p-2 rounded border border-slate-800 font-mono text-[11px] text-indigo-300 overflow-x-auto whitespace-pre-wrap">
                              {ex.input}
                            </pre>
                          </div>
                          <div>
                            <span className="text-slate-400 block text-[11px] mb-1">Output:</span>
                            <pre className="bg-slate-900 p-2 rounded border border-slate-800 font-mono text-[11px] text-emerald-300 overflow-x-auto whitespace-pre-wrap">
                              {ex.output}
                            </pre>
                          </div>
                          {ex.explanation && (
                            <div className="text-slate-400 pt-1 border-t border-slate-800/80">
                              <span className="font-semibold text-slate-300">Explanation: </span>
                              <span>{ex.explanation}</span>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Constraints */}
                {Array.isArray(question.constraints) && question.constraints.length > 0 && (
                  <div data-testid="problem-constraints" className="space-y-2">
                    <h3 className="text-xs font-bold text-slate-200 uppercase tracking-wider">Constraints</h3>
                    <ul className="list-disc pl-5 space-y-1 text-slate-400 font-mono text-[11px]">
                      {question.constraints.map((c, idx) => (
                        <li key={idx} className="text-slate-300">
                          <code className="bg-slate-950 px-1 py-0.5 rounded text-indigo-300">{c}</code>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Expected Formats (if available) */}
                {(question.expected_input_format || question.expected_output_format) && (
                  <div className="space-y-2 pt-2 border-t border-slate-800">
                    <h3 className="text-xs font-bold text-slate-200 uppercase tracking-wider">Expected Format</h3>
                    {question.expected_input_format && (
                      <div className="text-[11px]">
                        <span className="text-slate-400 font-medium">Input Format: </span>
                        <span className="text-slate-300">{question.expected_input_format}</span>
                      </div>
                    )}
                    {question.expected_output_format && (
                      <div className="text-[11px]">
                        <span className="text-slate-400 font-medium">Output Format: </span>
                        <span className="text-slate-300">{question.expected_output_format}</span>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          ) : (
            /* Problem Waiting State (interviewer has not published question yet) */
            <div
              data-testid="problem-waiting-state"
              className="flex-1 flex flex-col items-center justify-center text-center p-6 space-y-4"
            >
              <div className="p-4 rounded-2xl bg-indigo-950/60 text-indigo-400 border border-indigo-800/60">
                <FileCode className="h-8 w-8" />
              </div>
              <div className="space-y-1.5 max-w-sm">
                <h2 className="text-sm font-bold text-white">Waiting for Published Question</h2>
                <p className="text-xs text-slate-400 leading-relaxed">
                  Your interviewer has not published the coding problem yet. Once published, the problem statement, examples, and constraints will appear here automatically.
                </p>
              </div>
              <button
                type="button"
                onClick={handleRefreshQuestion}
                disabled={isRefreshing}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 shadow-sm transition-colors"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${isRefreshing ? 'animate-spin' : ''}`} />
                <span>{isRefreshing ? 'Checking...' : 'Check for Published Question'}</span>
              </button>
            </div>
          )}
        </aside>

        {/* RIGHT PANEL: MONACO EDITOR & CONTROLS */}
        <main className="w-full md:w-7/12 lg:w-3/5 h-1/2 md:h-full flex flex-col bg-[#1e1e1e] overflow-hidden">
          {/* Editor Header Bar: Language Switcher, Reset & Run/Submit Controls */}
          <div className="h-10 bg-[#252526] px-3 flex items-center justify-between border-b border-[#333333] shrink-0 text-xs">
            {/* Language Selector */}
            <div className="flex items-center gap-1">
              <button
                type="button"
                data-testid="lang-select-python"
                onClick={() => setSelectedLanguage('python')}
                className={`px-3 py-1 text-xs font-mono font-semibold rounded-t transition-colors ${
                  selectedLanguage === 'python'
                    ? 'bg-[#1e1e1e] text-white border-b-2 border-indigo-500'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                PYTHON
              </button>
              <button
                type="button"
                data-testid="lang-select-javascript"
                onClick={() => setSelectedLanguage('javascript')}
                className={`px-3 py-1 text-xs font-mono font-semibold rounded-t transition-colors ${
                  selectedLanguage === 'javascript'
                    ? 'bg-[#1e1e1e] text-white border-b-2 border-indigo-500'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                JAVASCRIPT
              </button>
            </div>

            {/* Actions: Reset Template, Run Code (Disabled), Submit (Disabled) */}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleResetTemplate}
                title="Reset code to initial starter template"
                className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] text-slate-400 hover:text-slate-200 hover:bg-slate-800 transition-colors"
              >
                <RotateCcw className="h-3 w-3" />
                <span className="hidden sm:inline">Reset</span>
              </button>

              <button
                type="button"
                onClick={handleRunCode}
                disabled={isRunning || isRoundPaused}
                title={isRoundPaused ? 'Coding round is currently paused' : 'Run code against isolated execution sandbox'}
                data-testid="run-code-btn"
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs font-semibold shadow-sm transition-all ${
                  isRunning || isRoundPaused
                    ? 'bg-slate-700 text-slate-400 cursor-not-allowed opacity-75'
                    : 'bg-indigo-600 hover:bg-indigo-500 text-white cursor-pointer active:scale-95'
                }`}
              >
                {isRunning ? (
                  <>
                    <Loader2 className="h-3 w-3 animate-spin" />
                    <span>Running...</span>
                  </>
                ) : (
                  <>
                    <Play className="h-3 w-3 fill-current" />
                    <span>Run Code</span>
                  </>
                )}
              </button>

              <button
                type="button"
                disabled
                title="Available in a later phase."
                data-testid="submit-code-btn"
                className="inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs font-semibold bg-emerald-950 text-emerald-400 border border-emerald-800/60 opacity-60 cursor-not-allowed select-none"
              >
                <Send className="h-3 w-3" />
                <span>Submit</span>
                <Lock className="h-2.5 w-2.5 text-emerald-600" />
              </button>
            </div>
          </div>

          {/* Round Paused Banner (Phase 5) */}
          {isRoundPaused && (
            <div
              data-testid="round-paused-banner"
              className="bg-amber-950/70 border-b border-amber-600/50 text-amber-200 px-4 py-2 text-xs font-bold flex items-center justify-between animate-pulse shrink-0"
            >
              <div className="flex items-center gap-2">
                <Pause className="h-4 w-4 text-amber-400" />
                <span>{pauseMessage}</span>
              </div>
              <span className="text-[10px] bg-amber-900/60 text-amber-300 px-2 py-0.5 rounded border border-amber-600/50 uppercase tracking-wider font-extrabold">
                Code Execution Paused
              </span>
            </div>
          )}

          {/* Monaco Editor Container */}
          <div data-testid="monaco-editor-container" className="flex-1 w-full min-h-[220px] md:min-h-0 relative">
            <Editor
              height="100%"
              language={selectedLanguage}
              value={getActiveCode()}
              theme="vs-dark"
              onChange={handleCodeChange}
              loading={
                <div className="flex items-center justify-center h-full text-slate-500 text-xs">
                  <Loader2 className="h-5 w-5 animate-spin mr-2 text-indigo-400" />
                  Loading Monaco Editor...
                </div>
              }
              options={{
                minimap: { enabled: false },
                fontSize: 14,
                lineNumbers: 'on',
                automaticLayout: true,
                scrollBeyondLastLine: false,
                wordWrap: 'on',
                tabSize: selectedLanguage === 'python' ? 4 : 2,
                cursorBlinking: 'smooth',
                renderLineHighlight: 'all',
              }}
            />
          </div>

          {/* Bottom Execution Console Panel (Output & Stdin) */}
          <div data-testid="execution-console-panel" className="h-52 bg-[#181818] border-t border-[#333333] flex flex-col shrink-0">
            {/* Console Tabs & Actions */}
            <div className="h-8 bg-[#252526] px-3 flex items-center justify-between border-b border-[#333333] text-xs shrink-0 select-none">
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  data-testid="tab-console-output"
                  onClick={() => setActiveConsoleTab('output')}
                  className={`flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium rounded-t transition-colors ${
                    activeConsoleTab === 'output'
                      ? 'bg-[#181818] text-white border-b-2 border-indigo-500 font-semibold'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  <Terminal className="h-3 w-3" />
                  <span>Output</span>
                  {executionResult && (
                    <span
                      data-testid="execution-status-badge"
                      className={`text-[9px] px-1.5 py-0.2 rounded font-bold uppercase ${
                        executionResult.status === 'ACCEPTED'
                          ? 'bg-emerald-950 text-emerald-400 border border-emerald-800'
                          : executionResult.status === 'SERVICE_UNAVAILABLE'
                          ? 'bg-slate-800 text-slate-300 border border-slate-700'
                          : 'bg-rose-950 text-rose-400 border border-rose-800'
                      }`}
                    >
                      {executionResult.status}
                    </span>
                  )}
                </button>

                <button
                  type="button"
                  data-testid="tab-console-stdin"
                  onClick={() => setActiveConsoleTab('stdin')}
                  className={`flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium rounded-t transition-colors ${
                    activeConsoleTab === 'stdin'
                      ? 'bg-[#181818] text-white border-b-2 border-indigo-500 font-semibold'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  <Sliders className="h-3 w-3" />
                  <span>Input (stdin)</span>
                  {stdin.trim().length > 0 && (
                    <span className="w-1.5 h-1.5 rounded-full bg-indigo-400" />
                  )}
                </button>
              </div>

              {/* Execution Metrics (Time / Memory) */}
              {executionResult && (
                <div className="hidden sm:flex items-center gap-3 text-[10px] text-slate-400 font-mono">
                  {executionResult.execution_time !== null && executionResult.execution_time !== undefined && (
                    <span data-testid="metric-execution-time">Time: {executionResult.execution_time}s</span>
                  )}
                  {executionResult.memory_used !== null && executionResult.memory_used !== undefined && (
                    <span data-testid="metric-memory-used">Memory: {executionResult.memory_used} KB</span>
                  )}
                </div>
              )}
            </div>

            {/* Console Content */}
            <div className="flex-1 overflow-y-auto p-3 text-xs font-mono">
              {activeConsoleTab === 'output' ? (
                isRunning ? (
                  <div data-testid="console-loading-state" className="flex items-center gap-2 text-slate-400 h-full justify-center">
                    <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
                    <span>Executing code in isolated sandbox...</span>
                  </div>
                ) : executionResult ? (
                  <div data-testid="console-result-container" className="space-y-2">
                    {executionResult.message && (
                      <div data-testid="console-message" className="text-amber-400 text-[11px] bg-amber-950/30 p-2 rounded border border-amber-800/40">
                        {executionResult.message}
                      </div>
                    )}
                    {executionResult.compile_output && (
                      <div className="space-y-1">
                        <span className="text-rose-400 font-bold text-[11px]">Compilation / Syntax Error:</span>
                        <pre data-testid="console-compile-output" className="text-rose-300 bg-rose-950/40 p-2 rounded border border-rose-900/40 whitespace-pre-wrap overflow-x-auto">
                          {executionResult.compile_output}
                        </pre>
                      </div>
                    )}
                    {executionResult.stderr && (
                      <div className="space-y-1">
                        <span className="text-rose-400 font-bold text-[11px]">Standard Error (stderr):</span>
                        <pre data-testid="console-stderr" className="text-rose-300 bg-rose-950/40 p-2 rounded border border-rose-900/40 whitespace-pre-wrap overflow-x-auto">
                          {executionResult.stderr}
                        </pre>
                      </div>
                    )}
                    {executionResult.stdout ? (
                      <div className="space-y-1">
                        <span className="text-slate-400 text-[11px]">Standard Output (stdout):</span>
                        <pre data-testid="console-stdout" className="text-emerald-300 bg-slate-950/80 p-2.5 rounded border border-slate-800 whitespace-pre-wrap overflow-x-auto">
                          {executionResult.stdout}
                        </pre>
                      </div>
                    ) : (
                      !executionResult.stderr && !executionResult.compile_output && !executionResult.message && (
                        <div className="text-slate-500 italic py-2">(Program executed successfully with no stdout output)</div>
                      )
                    )}
                  </div>
                ) : (
                  <div data-testid="console-empty-state" className="text-slate-500 h-full flex items-center justify-center italic">
                    Click "Run Code" above to execute your solution in the isolated sandbox.
                  </div>
                )
              ) : (
                /* Stdin Tab */
                <div className="h-full flex flex-col space-y-1.5">
                  <label className="text-[10px] text-slate-400 font-medium">Standard input passed to program via stdin:</label>
                  <textarea
                    data-testid="stdin-textarea"
                    value={stdin}
                    onChange={(e) => setStdin(e.target.value)}
                    placeholder="Enter custom input values (e.g. 5&#10;1 2 3 4 5)..."
                    className="flex-1 w-full bg-slate-950 text-slate-200 border border-slate-800 rounded p-2 text-xs font-mono resize-none focus:outline-none focus:border-indigo-500"
                  />
                </div>
              )}
            </div>
          </div>

          {/* Editor Status Footer Bar */}
          <footer className="h-6 bg-[#007acc] text-white px-3 flex items-center justify-between text-[11px] font-mono shrink-0 select-none">
            <div className="flex items-center gap-3">
              <span>{selectedLanguage === 'python' ? 'Python 3' : 'JavaScript (ES6+)'}</span>
              <span className="hidden sm:inline">UTF-8</span>
              <span className="hidden sm:inline">Spaces: {selectedLanguage === 'python' ? '4' : '2'}</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="opacity-90">Draft in local memory</span>
            </div>
          </footer>
        </main>
      </div>
    </div>
  );
};
