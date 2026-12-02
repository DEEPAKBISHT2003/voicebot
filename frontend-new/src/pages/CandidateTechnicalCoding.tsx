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
  RefreshCw,
  AlertCircle,
  Terminal,
  Sliders,
  Pause,
  CheckCircle2,
} from 'lucide-react';
import {
  validateCandidateToken,
  bootstrapCandidateWorkspace,
  executeCandidateCode,
  submitCandidateCode,
  getCandidateTechnicalCodingWebSocketUrl,
  type CandidateValidationResponse,
  type CandidateQuestion,
  type CodeExecutionResult,
  type CandidateSubmissionResponse,
} from '../api/copilot';
import { ConfirmDialog } from '../components/ConfirmDialog';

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

`;

const EXECUTABLE_LANGUAGES = new Set(['python', 'javascript', 'java', 'csharp', 'typescript']);
const QUERY_LANGUAGES = new Set(['sql', 'xquery']);

const LANGUAGE_LABELS: Record<string, string> = {
  python: 'PYTHON',
  javascript: 'JAVASCRIPT',
  java: 'JAVA',
  csharp: 'C#',
  typescript: 'TYPESCRIPT',
  cpp: 'C++',
  go: 'GO',
  rust: 'RUST',
  scala: 'SCALA',
  ruby: 'RUBY',
  kotlin: 'KOTLIN',
  swift: 'SWIFT',
  php: 'PHP',
  elixir: 'ELIXIR',
  r: 'R',
  c: 'C',
  sql: 'SQL',
  xquery: 'XQUERY',
  system_design: 'SYSTEM DESIGN',
  api_design: 'API DESIGN',
  text: 'WRITTEN RESPONSE',
};

const MONACO_LANGUAGE_MAP: Record<string, string> = {
  python: 'python',
  javascript: 'javascript',
  java: 'java',
  csharp: 'csharp',
  typescript: 'typescript',
  cpp: 'cpp',
  go: 'go',
  rust: 'rust',
  scala: 'scala',
  ruby: 'ruby',
  kotlin: 'kotlin',
  swift: 'swift',
  php: 'php',
  elixir: 'elixir',
  r: 'r',
  c: 'c',
  sql: 'sql',
  xquery: 'xml',
};

const DEFAULT_STARTERS: Record<string, string> = {
  python: DEFAULT_PYTHON_STARTER,
  javascript: '// Write your JavaScript solution below\n',
  java: 'public class Main {\n    public static void main(String[] args) {\n        // Write your Java solution below\n    }\n}\n',
  csharp: 'using System;\n\npublic class Program {\n    public static void Main(string[] args) {\n        // Write your C# solution below\n    }\n}\n',
  typescript: '// Write your TypeScript solution below\n',
  cpp: '// Write your C++ solution below\n#include <iostream>\n\nint main() {\n    return 0;\n}\n',
  go: '// Write your Go solution below\npackage main\n\nfunc main() {\n}\n',
  rust: '// Write your Rust solution below\nfn main() {\n}\n',
  scala: '// Write your Scala solution below\nobject Main extends App {\n}\n',
  ruby: '# Write your Ruby solution below\n',
  kotlin: '// Write your Kotlin solution below\nfun main() {\n}\n',
  swift: '// Write your Swift solution below\n',
  php: '<?php\n// Write your PHP solution below\n',
  elixir: '# Write your Elixir solution below\n',
  sql: '-- Write your SQL query below\n',
  xquery: '(: Write your XQuery expression below :)\n',
};

function resolveAvailableLanguages(
  sessionData: CandidateValidationResponse | null,
  question: CandidateQuestion | null | undefined
): string[] {
  const filterValid = (items: string[]) =>
    Array.from(
      new Set(
        items
          .map((l) => String(l || '').trim().toLowerCase())
          .filter(Boolean)
      )
    );

  if (question) {
    if (Array.isArray(question.supported_languages) && question.supported_languages.length > 0) {
      return filterValid(question.supported_languages);
    }
    if (question.programming_language) {
      return filterValid(question.programming_language.split(','));
    }
    if (question.response_format === 'text_or_code' && !question.editor_language) {
      return [question.topic ? question.topic.trim().toLowerCase() : 'text'];
    }
    if (question.topic) {
      const topicNorm = question.topic.trim().toLowerCase();
      const sessAll = new Set([
        ...(sessionData?.languages || []),
        ...(sessionData?.query_languages || []),
      ].map((l) => String(l || '').trim().toLowerCase()));
      if (sessAll.has(topicNorm) || EXECUTABLE_LANGUAGES.has(topicNorm) || QUERY_LANGUAGES.has(topicNorm)) {
        return [topicNorm];
      }
    }
  }

  const sessExec = Array.isArray(sessionData?.languages) ? sessionData!.languages! : [];
  const sessQuery = Array.isArray(sessionData?.query_languages) ? sessionData!.query_languages! : [];
  return filterValid([...sessExec, ...sessQuery]);
}

// Phase 2.2.2: Session storage persistence for pending submission idempotency across page reloads
interface PendingSubmissionData {
  key: string;
  questionId: string;
  language: string;
  sourceCode: string;
}

const PENDING_SUBMISSION_STORAGE_KEY = 'candidate_pending_submission';

const loadPendingSubmissionFromStorage = (): PendingSubmissionData | null => {
  try {
    const raw = sessionStorage.getItem(PENDING_SUBMISSION_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (
      parsed &&
      typeof parsed.key === 'string' &&
      typeof parsed.questionId === 'string' &&
      typeof parsed.language === 'string' &&
      typeof parsed.sourceCode === 'string'
    ) {
      return parsed;
    }
    return null;
  } catch {
    return null;
  }
};

const savePendingSubmissionToStorage = (data: PendingSubmissionData | null) => {
  try {
    if (!data) {
      sessionStorage.removeItem(PENDING_SUBMISSION_STORAGE_KEY);
    } else {
      sessionStorage.setItem(PENDING_SUBMISSION_STORAGE_KEY, JSON.stringify(data));
    }
  } catch {
    // Ignore storage write errors (e.g. quota, private browsing)
  }
};

export const CandidateTechnicalCoding: React.FC = () => {
  const [state, setState] = useState<ValidationState>('LOADING');
  const [sessionData, setSessionData] = useState<CandidateValidationResponse | null>(null);
  const [errorDetail, setErrorDetail] = useState<string | null>(null);
  const [selectedLanguage, setSelectedLanguage] = useState<string | null>(null);
  // Per-question draft dictionary: ensures candidate code is preserved when switching questions
  const [draftsByQuestionId, setDraftsByQuestionId] = useState<
    Record<string, Record<string, string>>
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
  const [activeConsoleTab, setActiveConsoleTab] = useState<'output' | 'stdin' | 'submission'>('output');

  // Submission & Grading State (Phase 2.2 & 2.2.1)
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [showSubmitModal, setShowSubmitModal] = useState<boolean>(false);
  const [showResetModal, setShowResetModal] = useState<boolean>(false);
  const [submissionResult, setSubmissionResult] = useState<CandidateSubmissionResponse | null>(null);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const isSubmittingRef = useRef<boolean>(false);

  // Phase 2.2.1 & 2.2.2: Track pending submission attempt across retries and page reloads
  const pendingSubmissionRef = useRef<PendingSubmissionData | null>(loadPendingSubmissionFromStorage());

  // Phase 2.2.1: Track exact payload of last completed submission to prevent accidental resubmission
  const lastSubmittedPayloadRef = useRef<{
    questionId: string;
    language: string;
    sourceCode: string;
  } | null>(null);
  const prevQuestionIdRef = useRef<string | null>(null);
  const activeQuestionIdRef = useRef<string | null>(null);
  const activeQuestionRef = useRef<CandidateQuestion | null>(null);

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
        const initialDrafts: Record<string, string> = {};
        const qLangs = resolveAvailableLanguages(null, question);
        const langsToInit = qLangs.length > 0 ? qLangs : ['python', 'javascript'];
        for (const lang of langsToInit) {
          const starter = question.starter_code?.[lang] || DEFAULT_STARTERS[lang] || '';
          initialDrafts[lang] = forceReset ? starter : prev[qid]?.[lang] ?? starter;
        }
        return {
          ...prev,
          [qid]: initialDrafts,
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
          activeQuestionRef.current = res.question || null;
          activeQuestionIdRef.current = res.question?.id ? String(res.question.id) : null;
          setSessionData(res);
          setIsRoundPaused(res.status === 'PAUSED');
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
          try { sessionStorage.removeItem('candidate_tech_token'); } catch { }
          setState('EXPIRED');
          setErrorDetail(detail);
        } else if (detail.toLowerCase().includes('revoked')) {
          try { sessionStorage.removeItem('candidate_tech_token'); } catch { }
          setState('REVOKED');
          setErrorDetail(detail);
        } else if (detail.toLowerCase().includes('no longer active') || detail.toLowerCase().includes('ended')) {
          try { sessionStorage.removeItem('candidate_tech_token'); } catch { }
          setState('INELIGIBLE');
          setErrorDetail(detail);
        } else {
          try { sessionStorage.removeItem('candidate_tech_token'); } catch { }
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
              try { sessionStorage.removeItem('candidate_tech_token'); } catch { }
              savePendingSubmissionToStorage(null);
            }
            if (msg.data?.question) {
              activeQuestionRef.current = msg.data.question;
              activeQuestionIdRef.current = msg.data.question.id ? String(msg.data.question.id) : null;
              setSessionData((prev) => (prev ? { ...prev, question: msg.data.question } : null));
              initializeDrafts(msg.data.question);
            }
          } else if (msg.type === 'technical_coding.question_published') {
            const newQ = msg.data?.question ?? msg.data;
            if (newQ && newQ.id) {
              const curPub = activeQuestionRef.current?.published_at;
              const incPub = newQ.published_at;
              if (curPub && incPub) {
                const curTs = Date.parse(curPub);
                const incTs = Date.parse(incPub);
                if (!Number.isNaN(curTs) && !Number.isNaN(incTs) && incTs < curTs) {
                  return;
                }
              }
              activeQuestionRef.current = newQ;
              activeQuestionIdRef.current = String(newQ.id);
              setSessionData((prev) => (prev ? { ...prev, question: newQ } : null));
              initializeDrafts(newQ);
              pendingSubmissionRef.current = null;
              savePendingSubmissionToStorage(null);
            }
          } else if (msg.type === 'technical_coding.question_updated') {
            const updatedQ = msg.data?.question !== undefined ? msg.data.question : msg.data;
            activeQuestionRef.current = updatedQ || null;
            activeQuestionIdRef.current = updatedQ?.id ? String(updatedQ.id) : null;
            setSessionData((prev) => (prev ? { ...prev, question: updatedQ } : null));
            if (updatedQ) {
              initializeDrafts(updatedQ);
            } else {
              pendingSubmissionRef.current = null;
              savePendingSubmissionToStorage(null);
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
            savePendingSubmissionToStorage(null);
            try { sessionStorage.removeItem('candidate_tech_token'); } catch { }
          } else if (
            msg.type === 'technical_evaluation.pending' ||
            msg.type === 'technical_evaluation.running' ||
            msg.type === 'technical_evaluation.completed' ||
            msg.type === 'technical_evaluation.failed'
          ) {
            const evSubId = msg.data?.submission_id ? String(msg.data.submission_id) : '';
            const evGenToken = msg.data?.generation_token ? String(msg.data.generation_token) : null;
            if (
              latestSubmissionIdRef.current &&
              evSubId &&
              latestSubmissionIdRef.current !== evSubId
            ) {
              return;
            }
            if (
              latestEvalGenTokenRef.current &&
              evGenToken &&
              latestEvalGenTokenRef.current !== evGenToken &&
              (msg.type === 'technical_evaluation.completed' || msg.type === 'technical_evaluation.failed')
            ) {
              return;
            }
            if (evGenToken) {
              latestEvalGenTokenRef.current = evGenToken;
            }
            if (msg.type === 'technical_evaluation.pending' || msg.type === 'technical_evaluation.running') {
              setCandidateEvalStatus('RUNNING_EVALUATION');
            } else if (msg.type === 'technical_evaluation.completed') {
              setCandidateEvalStatus('EVALUATED');
            } else if (msg.type === 'technical_evaluation.failed') {
              setCandidateEvalStatus('EVALUATION_FAILED');
            }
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
        activeQuestionRef.current = res.question || null;
        activeQuestionIdRef.current = res.question?.id ? String(res.question.id) : null;
        setSessionData(res);
        setIsRoundPaused(res.status === 'PAUSED');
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
  // Phase 4: Candidates may edit, run, and resubmit while the question remains published.
  const isQuestionLocked = false;
  const [candidateEvalStatus, setCandidateEvalStatus] = useState<
    'NOT_SUBMITTED' | 'SUBMITTED' | 'RUNNING_EVALUATION' | 'EVALUATED' | 'EVALUATION_FAILED'
  >('NOT_SUBMITTED');
  const latestSubmissionIdRef = useRef<string | null>(null);
  const latestEvalGenTokenRef = useRef<string | null>(null);

  useEffect(() => {
    const currentId = question?.id ? String(question.id) : null;
    if (prevQuestionIdRef.current && currentId && prevQuestionIdRef.current !== currentId) {
      setExecutionResult(null);
      setSubmissionResult(null);
      setSubmissionError(null);
      setCandidateEvalStatus(question?.is_submitted ? 'SUBMITTED' : 'NOT_SUBMITTED');
      latestSubmissionIdRef.current = null;
      latestEvalGenTokenRef.current = null;
      lastSubmittedPayloadRef.current = null;
      pendingSubmissionRef.current = null;
      savePendingSubmissionToStorage(null);
    } else if (currentId && question?.is_submitted && candidateEvalStatus === 'NOT_SUBMITTED') {
      setCandidateEvalStatus('SUBMITTED');
    }
    if (currentId) {
      prevQuestionIdRef.current = currentId;
    }
  }, [question?.id, question?.is_submitted, candidateEvalStatus]);
  const availableLanguages = resolveAvailableLanguages(sessionData, question);
  const activeLanguage =
    selectedLanguage && availableLanguages.includes(selectedLanguage)
      ? selectedLanguage
      : availableLanguages[0] || null;
  const responseFormat =
    question?.response_format ||
    (activeLanguage && QUERY_LANGUAGES.has(activeLanguage) ? 'query' : 'code');
  const isTextDesignQuestion = responseFormat === 'text_or_code' && !question?.editor_language;
  const isQueryLanguage =
    responseFormat === 'query' || Boolean(activeLanguage && QUERY_LANGUAGES.has(activeLanguage));
  const runtimeSupported = (() => {
    if (!activeLanguage || isQueryLanguage || isTextDesignQuestion) return false;
    if (typeof question?.runtime_supported === 'boolean') return question.runtime_supported;
    if (question?.execution_mode) return question.execution_mode === 'run_and_submit';
    if (Array.isArray(sessionData?.runtime_languages)) {
      return sessionData.runtime_languages.includes(activeLanguage);
    }
    return EXECUTABLE_LANGUAGES.has(activeLanguage);
  })();
  const canRunCode = Boolean(activeLanguage && runtimeSupported && !isQueryLanguage && !isTextDesignQuestion);
  const monacoLanguage =
    question?.editor_language ||
    (activeLanguage ? (MONACO_LANGUAGE_MAP[activeLanguage] || activeLanguage) : 'plaintext');

  useEffect(() => {
    if (activeLanguage !== selectedLanguage) {
      setSelectedLanguage(activeLanguage);
    }
    if (!canRunCode && activeConsoleTab === 'stdin') {
      setActiveConsoleTab('output');
    }
  }, [activeLanguage, selectedLanguage, canRunCode, activeConsoleTab]);

  const getActiveCode = useCallback((): string => {
    if (!activeLanguage) return '';
    if (draftsByQuestionId[activeQuestionId] && draftsByQuestionId[activeQuestionId][activeLanguage] !== undefined) {
      return draftsByQuestionId[activeQuestionId][activeLanguage];
    }
    return question?.starter_code?.[activeLanguage] || DEFAULT_STARTERS[activeLanguage] || '';
  }, [draftsByQuestionId, activeQuestionId, activeLanguage, question]);

  // Editor code change handler: updates draft only for currently active question & language
  const handleCodeChange = (val?: string) => {
    if (!activeLanguage) return;
    // Phase 2.2.1 & 2.2.2: Modifying code creates a new logical submission; invalidate any pending retry key
    pendingSubmissionRef.current = null;
    savePendingSubmissionToStorage(null);
    setDraftsByQuestionId((prev) => {
      const existing = prev[activeQuestionId] || {};
      return {
        ...prev,
        [activeQuestionId]: {
          ...existing,
          [activeLanguage]: val ?? '',
        },
      };
    });
  };

  // Phase 4 & 5: Candidate code execution handler (executable languages only)
  const handleRunCode = async () => {
    const token = tokenRef.current;
    if (!token || isRunning || isRoundPaused || isQuestionLocked || !activeLanguage || !canRunCode) return;

    const sourceCode = getActiveCode();
    if (!sourceCode || !sourceCode.trim()) {
      return;
    }

    const requestQuestionId = activeQuestionIdRef.current || (question?.id ? String(question.id) : null);
    setIsRunning(true);
    setActiveConsoleTab('output');

    try {
      const res = await executeCandidateCode({
        token,
        language: activeLanguage,
        source_code: sourceCode,
        stdin,
      });
      if (activeQuestionIdRef.current !== requestQuestionId) {
        return;
      }
      setExecutionResult(res);
    } catch (err: any) {
      if (activeQuestionIdRef.current !== requestQuestionId) {
        return;
      }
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

  // Phase 2.2.1: Check whether the current draft has already been submitted and graded
  const isAlreadySubmitted = Boolean(
    submissionResult &&
    lastSubmittedPayloadRef.current &&
    question?.id &&
    lastSubmittedPayloadRef.current.questionId === String(question.id) &&
    lastSubmittedPayloadRef.current.language === selectedLanguage &&
    lastSubmittedPayloadRef.current.sourceCode === getActiveCode()
  );

  // Phase 2.2 & 2.2.1: Candidate code submission handler
  const handleConfirmSubmit = async () => {
    const token = tokenRef.current;
    if (!token || isSubmittingRef.current || isRoundPaused || isQuestionLocked || !question?.id || !activeLanguage) return;

    const sourceCode = getActiveCode();
    if (!sourceCode || !sourceCode.trim()) {
      setSubmissionError('Cannot submit empty solution code.');
      setShowSubmitModal(false);
      setActiveConsoleTab('submission');
      return;
    }

    const currentPayload = {
      questionId: String(question.id),
      language: activeLanguage,
      sourceCode,
    };

    // Phase 2.2.1: Prevent duplicate submission of identical completed code
    if (
      submissionResult &&
      lastSubmittedPayloadRef.current &&
      lastSubmittedPayloadRef.current.questionId === currentPayload.questionId &&
      lastSubmittedPayloadRef.current.language === currentPayload.language &&
      lastSubmittedPayloadRef.current.sourceCode === currentPayload.sourceCode
    ) {
      setShowSubmitModal(false);
      setActiveConsoleTab('submission');
      return;
    }

    isSubmittingRef.current = true;
    setIsSubmitting(true);
    setSubmissionError(null);
    setShowSubmitModal(false);
    setActiveConsoleTab('submission');

    // Phase 2.2.2: Restore from sessionStorage if ref is null (e.g. after reload)
    if (!pendingSubmissionRef.current) {
      pendingSubmissionRef.current = loadPendingSubmissionFromStorage();
    }

    // Phase 2.2.1 & 2.2.2: Reuse existing idempotency key if retrying the same logical submission,
    // otherwise generate a brand-new idempotency key and persist to sessionStorage.
    let idempotencyKey: string;
    if (
      pendingSubmissionRef.current &&
      pendingSubmissionRef.current.questionId === currentPayload.questionId &&
      pendingSubmissionRef.current.language === currentPayload.language &&
      pendingSubmissionRef.current.sourceCode === currentPayload.sourceCode
    ) {
      idempotencyKey = pendingSubmissionRef.current.key;
    } else {
      idempotencyKey = `sub_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
      const pendingData: PendingSubmissionData = {
        key: idempotencyKey,
        ...currentPayload,
      };
      pendingSubmissionRef.current = pendingData;
      savePendingSubmissionToStorage(pendingData);
    }

    try {
      const res = await submitCandidateCode({
        token,
        question_id: currentPayload.questionId,
        language: currentPayload.language,
        source_code: currentPayload.sourceCode,
        idempotency_key: idempotencyKey,
      });
      if (activeQuestionIdRef.current !== currentPayload.questionId) {
        return;
      }
      setSubmissionResult(res);
      setSubmissionError(null);
      latestSubmissionIdRef.current = res.submission_id;
      latestEvalGenTokenRef.current = null;
      setCandidateEvalStatus(res.status === 'ERROR' ? 'EVALUATION_FAILED' : 'SUBMITTED');
      lastSubmittedPayloadRef.current = currentPayload;
      pendingSubmissionRef.current = null; // Clean up pending retry key upon confirmed success
      savePendingSubmissionToStorage(null); // Phase 2.2.2: Clear persisted pending state
    } catch (err: any) {
      if (activeQuestionIdRef.current !== currentPayload.questionId) {
        return;
      }
      // Keep pendingSubmissionRef.current and sessionStorage intact so retries of this submission reuse the same idempotency key
      const detail = err.response?.data?.detail || err.message || 'Code submission failed. Please try again.';
      setSubmissionError(typeof detail === 'string' ? detail : JSON.stringify(detail));
    } finally {
      setIsSubmitting(false);
      isSubmittingRef.current = false;
    }
  };

  // Reset starter code for the active question & language
  const handleResetTemplate = () => {
    if (!activeLanguage || isQuestionLocked) return;
    setShowResetModal(true);
  };

  const handleConfirmResetTemplate = () => {
    if (!activeLanguage) return;
    pendingSubmissionRef.current = null;
    savePendingSubmissionToStorage(null);
    const starter =
      question?.starter_code?.[activeLanguage] || DEFAULT_STARTERS[activeLanguage] || '';

    setDraftsByQuestionId((prev) => ({
      ...prev,
      [activeQuestionId]: {
        ...(prev[activeQuestionId] || {}),
        [activeLanguage]: starter,
      },
    }));
    setShowResetModal(false);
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
                </div>

                <h2 data-testid="problem-title" className="text-base md:text-lg font-bold text-white tracking-tight">
                  {question.title || 'Untitled Problem'}
                </h2>
              </div>

              {/* Scrollable Problem Content */}
              <div className="flex-1 overflow-y-auto p-4 md:p-6 space-y-6 text-slate-300 text-xs leading-relaxed">
                {/* 1. Problem Description (Safe text rendering, no arbitrary HTML) */}
                <div data-testid="problem-description" className="space-y-3 text-slate-200">
                  {(question.description || '').split('\n\n').map((paragraph, idx) => (
                    <p key={idx} className="whitespace-pre-line leading-relaxed">
                      {paragraph}
                    </p>
                  ))}
                </div>

                {/* 2. Input and Expected Output Presentation */}
                {(((question.input !== undefined && question.input !== null) || question.expected_input_format) ||
                  ((question.expected_output !== undefined && question.expected_output !== null) || question.expected_output_format)) && (
                    <div data-testid="problem-io-format" className="space-y-4 pt-2 border-t border-slate-800/80">
                      {/* Input */}
                      {((question.input !== undefined && question.input !== null) || question.expected_input_format) && (
                        <div data-testid="problem-input" className="space-y-1.5">
                          <span className="text-slate-300 font-bold uppercase tracking-wider text-[11px] block">
                            Input:
                          </span>
                          <pre className="bg-slate-950 p-3 rounded-lg border border-slate-800 font-mono text-xs text-indigo-300 overflow-x-auto whitespace-pre-wrap">
                            {typeof (question.input ?? question.expected_input_format) === 'string'
                              ? (question.input ?? question.expected_input_format)
                              : JSON.stringify(question.input, null, 2)}
                          </pre>
                        </div>
                      )}

                      {/* Expected Output */}
                      {((question.expected_output !== undefined && question.expected_output !== null) || question.expected_output_format) && (
                        <div data-testid="problem-expected-output" className="space-y-1.5">
                          <span className="text-slate-300 font-bold uppercase tracking-wider text-[11px] block">
                            Expected Output:
                          </span>
                          <pre className="bg-slate-950 p-3 rounded-lg border border-slate-800 font-mono text-xs text-emerald-300 overflow-x-auto whitespace-pre-wrap">
                            {typeof (question.expected_output ?? question.expected_output_format) === 'string'
                              ? (question.expected_output ?? question.expected_output_format)
                              : JSON.stringify(question.expected_output, null, 2)}
                          </pre>
                        </div>
                      )}
                    </div>
                  )}

                {/* 3. Legacy Examples (if available for backward compatibility) */}
                {question.examples && question.examples.length > 0 && (
                  <div data-testid="problem-examples" className="space-y-3 pt-2 border-t border-slate-800/80">
                    <span className="text-slate-300 font-bold uppercase tracking-wider text-[11px] block">
                      Examples:
                    </span>
                    <div className="space-y-2">
                      {question.examples.map((ex, idx) => (
                        <div key={idx} className="bg-slate-950 p-3 rounded-lg border border-slate-800 space-y-1 font-mono text-xs">
                          <div>
                            <strong className="text-slate-400 font-sans">Input: </strong>
                            <span className="text-indigo-300">
                              {typeof ex.input === 'string' ? ex.input : JSON.stringify(ex.input, null, 2)}
                            </span>
                          </div>
                          <div>
                            <strong className="text-slate-400 font-sans">Output: </strong>
                            <span className="text-emerald-300">
                              {typeof ex.output === 'string' ? ex.output : JSON.stringify(ex.output, null, 2)}
                            </span>
                          </div>
                          {ex.explanation && (
                            <div className="text-slate-400 font-sans text-xs pt-1">
                              <strong>Explanation: </strong>
                              <span>{ex.explanation}</span>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* 4. Legacy Constraints (if available for backward compatibility) */}
                {question.constraints && question.constraints.length > 0 && (
                  <div data-testid="problem-constraints" className="space-y-2 pt-2 border-t border-slate-800/80">
                    <span className="text-slate-300 font-bold uppercase tracking-wider text-[11px] block">
                      Constraints:
                    </span>
                    <ul className="list-disc list-inside space-y-1 text-slate-300 font-mono text-xs bg-slate-950/60 p-3 rounded-lg border border-slate-800/80">
                      {question.constraints.map((c, idx) => (
                        <li key={idx}>{c}</li>
                      ))}
                    </ul>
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
              {availableLanguages.map((lang) => (
                <button
                  key={lang}
                  type="button"
                  data-testid={`lang-select-${lang}`}
                  onClick={() => {
                    pendingSubmissionRef.current = null;
                    savePendingSubmissionToStorage(null);
                    setSelectedLanguage(lang);
                  }}
                  className={`px-3 py-1 text-xs font-mono font-semibold rounded-t transition-colors ${activeLanguage === lang
                    ? 'bg-[#1e1e1e] text-white border-b-2 border-indigo-500'
                    : 'text-slate-400 hover:text-slate-200'
                    }`}
                >
                  {LANGUAGE_LABELS[lang] || lang.toUpperCase()}
                </button>
              ))}
            </div>

            {/* Actions: Reset Template, Run Code (Executable only), Submit */}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleResetTemplate}
                disabled={!activeLanguage || isQuestionLocked}
                title="Reset code to initial starter template"
                className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] text-slate-400 hover:text-slate-200 hover:bg-slate-800 transition-colors disabled:opacity-50"
              >
                <RotateCcw className="h-3 w-3" />
                <span className="hidden sm:inline">Reset</span>
              </button>

              {activeLanguage && !canRunCode && !isQuestionLocked && (
                <span
                  data-testid="submit-only-mode-badge"
                  className="px-2 py-0.5 rounded text-[10px] font-semibold bg-amber-950/70 text-amber-300 border border-amber-700/60"
                >
                  {isTextDesignQuestion
                    ? 'Design / Conceptual (Submit-Only)'
                    : isQueryLanguage
                      ? 'Query (Submit-Only)'
                      : 'Submit-Only (AI Review)'}
                </span>
              )}

              {canRunCode && (
                <button
                  type="button"
                  onClick={handleRunCode}
                  disabled={isRunning || isRoundPaused || isQuestionLocked}
                  title={
                    isQuestionLocked
                      ? 'Question already submitted and locked'
                      : isRoundPaused
                        ? 'Coding round is currently paused'
                        : 'Run code against isolated execution sandbox'
                  }
                  data-testid="run-code-btn"
                  className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs font-semibold shadow-sm transition-all ${isRunning || isRoundPaused || isQuestionLocked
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
              )}

              <button
                type="button"
                onClick={() => setShowSubmitModal(true)}
                disabled={isSubmitting || isRoundPaused || isQuestionLocked || !question || !tokenRef.current || !activeLanguage}
                title={
                  isQuestionLocked
                    ? 'Question already submitted and locked'
                    : isRoundPaused
                      ? 'Coding round is currently paused'
                      : 'Submit final code for evaluation'
                }
                data-testid="submit-code-btn"
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs font-semibold shadow-sm transition-all ${isSubmitting || isRoundPaused || isQuestionLocked || !question || !tokenRef.current || !activeLanguage
                  ? 'bg-slate-700 text-slate-400 cursor-not-allowed opacity-75'
                  : 'bg-emerald-600 hover:bg-emerald-500 text-white cursor-pointer active:scale-95'
                  }`}
              >
                {isSubmitting ? (
                  <>
                    <Loader2 className="h-3 w-3 animate-spin" />
                    <span>Submitting...</span>
                  </>
                ) : (
                  <>
                    <Send className="h-3 w-3" />
                    <span>Submit</span>
                  </>
                )}
              </button>
              <span
                data-testid="candidate-submission-status-pill"
                className={`px-2 py-0.5 rounded text-[10px] font-semibold border ${
                  candidateEvalStatus === 'EVALUATED'
                    ? 'bg-emerald-950/70 text-emerald-300 border-emerald-700/60'
                    : candidateEvalStatus === 'RUNNING_EVALUATION'
                      ? 'bg-amber-950/70 text-amber-300 border-amber-700/60'
                      : candidateEvalStatus === 'EVALUATION_FAILED'
                        ? 'bg-rose-950/70 text-rose-300 border-rose-700/60'
                        : candidateEvalStatus === 'SUBMITTED'
                          ? 'bg-blue-950/70 text-blue-300 border-blue-700/60'
                          : 'bg-slate-800 text-slate-400 border-slate-700'
                }`}
              >
                {candidateEvalStatus === 'EVALUATED'
                  ? 'Evaluated'
                  : candidateEvalStatus === 'RUNNING_EVALUATION'
                    ? 'Running evaluation'
                    : candidateEvalStatus === 'EVALUATION_FAILED'
                      ? 'Evaluation failed'
                      : candidateEvalStatus === 'SUBMITTED'
                        ? 'Submitted'
                        : 'Not submitted'}
              </span>
            </div>
          </div>

          {question && availableLanguages.length === 0 && (
            <div
              data-testid="unsupported-language-banner"
              className="bg-rose-950/80 border-b border-rose-700 text-rose-200 px-4 py-2 text-xs font-semibold flex items-center gap-2 shrink-0"
            >
              <AlertCircle className="h-4 w-4 text-rose-400 shrink-0" />
              <span>No supported programming or query language is configured for this question.</span>
            </div>
          )}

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

          {/* Editor / Structured Design Response Container */}
          {isTextDesignQuestion ? (
            <div data-testid="design-response-container" className="flex-1 w-full min-h-[220px] md:min-h-0 flex flex-col bg-[#1e1e1e] p-4">
              <div className="text-[11px] text-slate-400 mb-2">
                Provide a clear, structured architecture/design explanation (components, APIs, data flow, trade-offs, and scalability).
              </div>
              <textarea
                data-testid="design-response-textarea"
                value={getActiveCode()}
                onChange={(e) => handleCodeChange(e.target.value)}
                disabled={isQuestionLocked || isRoundPaused}
                placeholder="Write your system/API design or technical response here..."
                className="flex-1 w-full bg-[#181818] text-slate-100 border border-[#333333] rounded-lg p-3 text-sm font-mono leading-relaxed focus:outline-none focus:ring-2 focus:ring-indigo-500 resize-none disabled:opacity-70"
              />
            </div>
          ) : (
            <div data-testid="monaco-editor-container" className="flex-1 w-full min-h-[220px] md:min-h-0 relative">
              <Editor
                height="100%"
                language={monacoLanguage}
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
                  tabSize: activeLanguage === 'python' || activeLanguage === 'java' || activeLanguage === 'csharp' ? 4 : 2,
                  cursorBlinking: 'smooth',
                  renderLineHighlight: 'all',
                }}
              />
            </div>
          )}

          {/* Bottom Execution Console Panel (Output & Stdin) */}
          <div data-testid="execution-console-panel" className="h-52 bg-[#181818] border-t border-[#333333] flex flex-col shrink-0">
            {/* Console Tabs & Actions */}
            <div className="h-8 bg-[#252526] px-3 flex items-center justify-between border-b border-[#333333] text-xs shrink-0 select-none">
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  data-testid="tab-console-output"
                  onClick={() => setActiveConsoleTab('output')}
                  className={`flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium rounded-t transition-colors ${activeConsoleTab === 'output'
                    ? 'bg-[#181818] text-white border-b-2 border-indigo-500 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                    }`}
                >
                  <Terminal className="h-3 w-3" />
                  <span>Output</span>
                  {executionResult && (
                    <span
                      data-testid="execution-status-badge"
                      className={`text-[9px] px-1.5 py-0.2 rounded font-bold uppercase ${executionResult.status === 'ACCEPTED'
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

                {canRunCode && (
                  <button
                    type="button"
                    data-testid="tab-console-stdin"
                    onClick={() => setActiveConsoleTab('stdin')}
                    className={`flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium rounded-t transition-colors ${activeConsoleTab === 'stdin'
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
                )}

                <button
                  type="button"
                  data-testid="tab-console-submission"
                  onClick={() => setActiveConsoleTab('submission')}
                  className={`flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium rounded-t transition-colors ${activeConsoleTab === 'submission'
                    ? 'bg-[#181818] text-white border-b-2 border-emerald-500 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                    }`}
                >
                  <Send className="h-3 w-3" />
                  <span>Submission</span>
                  {submissionResult && (
                    <span
                      data-testid="submission-tab-badge"
                      className="text-[9px] px-1.5 py-0.2 rounded font-bold uppercase bg-emerald-950 text-emerald-400 border border-emerald-800"
                    >
                      {submissionResult.deterministic_score !== null && submissionResult.deterministic_score !== undefined
                        ? `${submissionResult.deterministic_score}%`
                        : 'Received'}
                    </span>
                  )}
                  {submissionError && (
                    <span className="w-1.5 h-1.5 rounded-full bg-rose-500" />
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
              ) : activeConsoleTab === 'stdin' ? (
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
              ) : (
                /* Submission Tab */
                <div className="h-full flex flex-col space-y-2">
                  {isSubmitting ? (
                    <div data-testid="submission-loading-state" className="flex items-center gap-2 text-slate-400 h-full justify-center">
                      <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
                      <span>Submitting solution and recording snapshot...</span>
                    </div>
                  ) : submissionError ? (
                    <div data-testid="submission-error-container" className="space-y-2 p-1">
                      <div className="flex items-center gap-2 text-rose-400 font-bold text-xs">
                        <AlertCircle className="h-4 w-4" />
                        <span>Submission Failed</span>
                      </div>
                      <pre data-testid="submission-error-message" className="text-rose-300 bg-rose-950/40 p-3 rounded-lg border border-rose-900/50 whitespace-pre-wrap">
                        {submissionError}
                      </pre>
                      <p className="text-[11px] text-slate-400">
                        You can adjust your solution and click &quot;Submit&quot; again to retry.
                      </p>
                    </div>
                  ) : submissionResult ? (
                    submissionResult.deterministic_score === null || submissionResult.deterministic_score === undefined || submissionResult.tests_total === 0 ? (
                      /* Scenario B: No automated tests configured */
                      <div data-testid="submission-sample-only-container" className="space-y-3 p-1">
                        <div className="flex items-center justify-between border-b border-slate-800 pb-2">
                          <div className="flex items-center gap-2">
                            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                            <span className="font-bold text-white text-xs">
                              Submission #{submissionResult.submission_number} Received
                            </span>
                          </div>
                          <span
                            data-testid="submission-status-badge"
                            className="text-[10px] bg-indigo-950 text-indigo-300 border border-indigo-800 px-2 py-0.5 rounded font-mono font-bold uppercase"
                          >
                            Qualitative Review
                          </span>
                        </div>
                        <div className="bg-slate-950/80 border border-slate-800 rounded-lg p-3 space-y-2 text-xs">
                          <div className="text-emerald-400 font-semibold flex items-center gap-1.5">
                            <span>✓ Code snapshot successfully frozen</span>
                          </div>
                          <p data-testid="submission-manual-notice" className="text-slate-300 leading-relaxed text-[11px]">
                            Automated test cases were not configured for this question. Your solution has been safely recorded and forwarded for qualitative and interviewer evaluation.
                          </p>
                          {submissionResult.submitted_at && (
                            <div className="text-[10px] text-slate-500 font-mono">
                              Submitted at: {new Date(submissionResult.submitted_at).toLocaleTimeString()}
                            </div>
                          )}
                        </div>
                      </div>
                    ) : (
                      /* Scenario A: Automated tests configured */
                      <div data-testid="submission-graded-container" className="space-y-3 p-1">
                        <div className="flex items-center justify-between border-b border-slate-800 pb-2">
                          <div className="flex items-center gap-2">
                            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                            <span className="font-bold text-white text-xs">
                              Submission #{submissionResult.submission_number} Graded
                            </span>
                          </div>
                          <div className="flex items-center gap-2">
                            <span
                              data-testid="submission-score-badge"
                              className="text-[11px] font-bold font-mono text-emerald-400 bg-emerald-950 border border-emerald-800 px-2 py-0.5 rounded"
                            >
                              {submissionResult.deterministic_score}%
                            </span>
                            <span
                              data-testid="submission-status-badge"
                              className={`text-[10px] font-bold px-1.5 py-0.5 rounded uppercase ${submissionResult.grading_status === 'PASSED'
                                ? 'bg-emerald-950 text-emerald-400 border border-emerald-800'
                                : submissionResult.grading_status === 'PARTIAL'
                                  ? 'bg-amber-950 text-amber-400 border border-amber-800'
                                  : 'bg-rose-950 text-rose-400 border border-rose-800'
                                }`}
                            >
                              {submissionResult.grading_status || 'GRADED'}
                            </span>
                          </div>
                        </div>
                        <div className="text-[11px] text-slate-400 font-mono">
                          Tests Passed: {submissionResult.tests_passed} / {submissionResult.tests_total}
                        </div>
                        {submissionResult.test_results && submissionResult.test_results.length > 0 && (
                          <div className="space-y-1.5 max-h-32 overflow-y-auto">
                            {submissionResult.test_results.map((tr) => (
                              <div
                                key={tr.test_number}
                                className="p-2 rounded bg-slate-950 border border-slate-800 text-[11px] flex items-center justify-between font-mono"
                              >
                                <span className="text-slate-300">
                                  {tr.is_hidden ? `Hidden Test #${tr.test_number}` : `Visible Test #${tr.test_number}`}
                                </span>
                                <span className={`font-bold ${tr.passed ? 'text-emerald-400' : 'text-rose-400'}`}>
                                  {tr.status}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}
                        {submissionResult.error_message && (
                          <div
                            data-testid="submission-graded-error-message"
                            className="text-rose-300 bg-rose-950/40 p-2.5 rounded border border-rose-900/50 text-[11px] whitespace-pre-wrap"
                          >
                            {submissionResult.error_message}
                          </div>
                        )}
                      </div>
                    )
                  ) : (
                    <div data-testid="submission-empty-state" className="text-slate-500 h-full flex items-center justify-center italic">
                      Click &quot;Submit&quot; above to submit your solution for final evaluation.
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* Editor Status Footer Bar */}
          <footer className="h-6 bg-[#007acc] text-white px-3 flex items-center justify-between text-[11px] font-mono shrink-0 select-none">
            <div className="flex items-center gap-3">
              <span>{activeLanguage ? (LANGUAGE_LABELS[activeLanguage] || activeLanguage.toUpperCase()) : 'UNCONFIGURED'}</span>
              <span className="hidden sm:inline">UTF-8</span>
              <span className="hidden sm:inline">Spaces: {activeLanguage === 'python' || activeLanguage === 'java' || activeLanguage === 'csharp' ? '4' : '2'}</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="opacity-90">Draft in local memory</span>
            </div>
          </footer>
        </main>
      </div>

      {/* Submit Confirmation Modal */}
      {showSubmitModal && (
        <div
          data-testid="submit-confirm-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4"
        >
          <div className="bg-slate-900 border border-slate-700 rounded-xl p-5 max-w-md w-full shadow-2xl space-y-4">
            <div className="flex items-center gap-3">
              <div className="p-2.5 rounded-lg bg-emerald-950/80 text-emerald-400 border border-emerald-800">
                <Send className="h-5 w-5" />
              </div>
              <div>
                <h3 className="text-sm font-bold text-white">Submit Solution for Evaluation</h3>
                <p className="text-xs text-slate-400">Coding Question: {question?.title || 'Current Question'}</p>
              </div>
            </div>

            {isAlreadySubmitted ? (
              <div
                data-testid="submit-already-submitted-notice"
                className="text-xs text-amber-300 bg-amber-950/40 p-3 rounded-lg border border-amber-800/40"
              >
                This exact solution has already been submitted. To resubmit, edit your code first.
              </div>
            ) : (
              <p className="text-xs text-slate-300 leading-relaxed">
                Are you ready to submit your <span className="font-semibold text-white uppercase">{selectedLanguage}</span> solution?
                Your code will be snapshotted and evaluated.
              </p>
            )}

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-slate-800">
              <button
                type="button"
                data-testid="submit-cancel-btn"
                disabled={isSubmitting}
                onClick={() => setShowSubmitModal(false)}
                className="px-3 py-1.5 rounded text-xs font-medium text-slate-300 hover:text-white hover:bg-slate-800 transition-colors"
              >
                Cancel
              </button>
              {isAlreadySubmitted ? (
                <button
                  type="button"
                  data-testid="submit-confirm-btn"
                  onClick={() => {
                    setShowSubmitModal(false);
                    setActiveConsoleTab('submission');
                  }}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded text-xs font-semibold bg-slate-700 hover:bg-slate-600 text-white shadow-sm transition-all"
                >
                  <span>View Submission</span>
                </button>
              ) : (
                <button
                  type="button"
                  data-testid="submit-confirm-btn"
                  disabled={isSubmitting}
                  onClick={handleConfirmSubmit}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm transition-all"
                >
                  {isSubmitting ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>Submitting...</span>
                    </>
                  ) : (
                    <>
                      <Send className="h-3.5 w-3.5" />
                      <span>Confirm & Submit</span>
                    </>
                  )}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        isOpen={showResetModal}
        testId="reset-code-confirm-dialog"
        title="Reset Code?"
        message="Are you sure you want to reset your code to the initial starter template? Your current unsaved draft for this language will be replaced."
        confirmLabel="Reset Code"
        cancelLabel="Cancel"
        variant="warning"
        theme="dark"
        onConfirm={handleConfirmResetTemplate}
        onCancel={() => setShowResetModal(false)}
      />
    </div>
  );
};
