import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  Code,
  Sparkles,
  CheckCircle,
  Eye,
  Send,
  Pause,
  Play,
  StopCircle,
  Trash2,
  Edit3,
  AlertCircle,
  X,
  FileCode,
  ShieldCheck,
  Check,
  RefreshCw,
  Lightbulb,
  RotateCcw,
  Loader2,
  Link as LinkIcon,
  Copy,
  Clock,
} from 'lucide-react';
import {
  getTechnicalCodingSession,
  getCandidateLinkStatus,
  generateCandidateLink,
  revokeCandidateLink,
  getTechnicalQuestions,
  generateTechnicalQuestions,
  approveTechnicalQuestion,
  publishTechnicalQuestion,
  unpublishTechnicalQuestion,
  deleteTechnicalQuestion,
  updateTechnicalQuestion,
  recommendNextTechnicalQuestion,
  controlTechnicalCodingRound,
  addTechnicalCodingTopic,
  getInterviewerTechnicalCodingWebSocketUrl,
  type TechnicalCodingConfig,
  type TopicDescriptor,
  type InterviewerQuestion,
  type QuestionSubmissionState,
  type InterviewerLatestSubmission,
  type QuestionUpdatePayload,
  type QuestionRecommendation,
} from '../../api/copilot';
import { ConfirmDialog } from '../../components/ConfirmDialog';

interface TechnicalCodingInterviewerPanelProps {
  sessionId: string;
}

export const TechnicalCodingInterviewerPanel: React.FC<TechnicalCodingInterviewerPanelProps> = ({
  sessionId,
}) => {
  const [questions, setQuestions] = useState<InterviewerQuestion[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  // Round Control & JD Session Configuration State
  const [roundStatus, setRoundStatus] = useState<string>('CREATED');
  const [techConfig, setTechConfig] = useState<TechnicalCodingConfig | null>(null);
  const [selectedTopics, setSelectedTopics] = useState<string[]>([]);
  const [isControllingRound, setIsControllingRound] = useState<boolean>(false);
  const [newTopicName, setNewTopicName] = useState<string>('');
  const [newTopicCategory, setNewTopicCategory] = useState<string>('');
  const [isAddingTopic, setIsAddingTopic] = useState<boolean>(false);
  const [addTopicError, setAddTopicError] = useState<string | null>(null);

  // Candidate Temporary Access Link State
  const [candidateLink, setCandidateLink] = useState<string | null>(null);
  const [linkStatus, setLinkStatus] = useState<string>('NOT_GENERATED');
  const [linkExpiresAt, setLinkExpiresAt] = useState<string | null>(null);
  const [isGeneratingLink, setIsGeneratingLink] = useState<boolean>(false);
  const [isRevokingLink, setIsRevokingLink] = useState<boolean>(false);
  const [linkCopied, setLinkCopied] = useState<boolean>(false);
  const [linkError, setLinkError] = useState<string | null>(null);

  // Advisory Recommendation State
  const [_recommendation, setRecommendation] = useState<QuestionRecommendation | null>(null);

  // AI Generator Loading State & Retry Idempotency Key + Topic Snapshot
  const [isGenerating, setIsGenerating] = useState<boolean>(false);
  const isGeneratingRef = useRef<boolean>(false);
  const generationIdempotencyKeyRef = useRef<string | null>(null);
  const pendingGenerationSnapshotRef = useRef<string[] | null>(null);

  // Question Inspector / Editor Modal
  const [selectedQuestion, setSelectedQuestion] = useState<InterviewerQuestion | null>(null);
  const [isEditing, setIsEditing] = useState<boolean>(false);
  const [editForm, setEditForm] = useState<QuestionUpdatePayload>({});
  const [isSavingEdit, setIsSavingEdit] = useState<boolean>(false);

  // In-app confirmation dialog state (End Round, Publish, Delete)
  const [confirmAction, setConfirmAction] = useState<
    | { type: 'END_ROUND' }
    | { type: 'PUBLISH_QUESTION'; questionId: string; title: string }
    | { type: 'DELETE_QUESTION'; questionId: string; title: string }
    | null
  >(null);
  const [isConfirming, setIsConfirming] = useState<boolean>(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);

  // Active published question tracker
  const publishedQuestion = questions.find((q) => q.status === 'PUBLISHED');

  // Real-time Interviewer WebSocket & stale-event reconciliation refs
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectAttemptRef = useRef<number>(0);
  const hasConnectedOnceRef = useRef<boolean>(false);
  const latestEventMetaRef = useRef<
    Record<string, { submittedAtMs: number; generationToken?: string | null; submissionId?: string }>
  >({});

  const flashSuccess = (msg: string) => {
    setSuccessMessage(msg);
    setTimeout(() => setSuccessMessage(null), 3500);
  };

  const loadQuestions = useCallback(async () => {
    if (!sessionId) return;
    try {
      setError(null);
      const data = await getTechnicalQuestions(sessionId);
      setQuestions((prevQuestions) => {
        const prevById = new Map(prevQuestions.map((pq) => [pq.id, pq]));
        return data.map((apiQ) => {
          const meta = latestEventMetaRef.current[apiQ.id];
          const apiSubmittedMs = apiQ.latest_submission?.submitted_at
            ? Date.parse(apiQ.latest_submission.submitted_at)
            : 0;

          // If a newer WS event arrived while this fetch was in-flight, keep the newer live state
          if (meta && meta.submittedAtMs > 0 && apiSubmittedMs < meta.submittedAtMs) {
            const existing = prevById.get(apiQ.id);
            if (existing) {
              return {
                ...apiQ,
                submission_state: existing.submission_state,
                latest_submission: existing.latest_submission,
              };
            }
          }

          if (apiQ.latest_submission) {
            latestEventMetaRef.current[apiQ.id] = {
              submittedAtMs: apiSubmittedMs || meta?.submittedAtMs || 0,
              generationToken: apiQ.latest_submission.generation_token ?? meta?.generationToken ?? null,
              submissionId: apiQ.latest_submission.submission_id,
            };
          }
          return apiQ;
        });
      });
    } catch (err: any) {
      console.error('Failed to load technical questions:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to load questions');
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  const loadRecommendation = useCallback(async () => {
    if (!sessionId) return;
    try {
      const rec = await recommendNextTechnicalQuestion(sessionId);
      setRecommendation(rec);
    } catch (err: any) {
      console.warn('Failed to load question recommendation:', err);
    }
  }, [sessionId]);

  const loadSessionAndLink = useCallback(async () => {
    if (!sessionId) return;
    try {
      const [sessRes, linkRes] = await Promise.all([
        getTechnicalCodingSession(sessionId).catch(() => null),
        getCandidateLinkStatus(sessionId).catch(() => null),
      ]);
      if (sessRes?.session) {
        setRoundStatus(sessRes.session.status || sessRes.status || 'CREATED');
        setTechConfig(sessRes.session.configuration || null);
      } else if (sessRes?.status && sessRes.status !== 'NOT_CONFIGURED') {
        setRoundStatus(sessRes.status);
      }
      if (linkRes) {
        setLinkStatus(linkRes.status || 'NOT_GENERATED');
        setLinkExpiresAt(linkRes.expires_at || null);
      }
    } catch (err) {
      console.warn('Failed to load technical coding session metadata:', err);
    }
  }, [sessionId]);

  useEffect(() => {
    setSelectedTopics([]);
    setCandidateLink(null);
    pendingGenerationSnapshotRef.current = null;
    generationIdempotencyKeyRef.current = null;
    latestEventMetaRef.current = {};
    hasConnectedOnceRef.current = false;
    loadSessionAndLink();
    loadQuestions();
    loadRecommendation();
  }, [sessionId, loadSessionAndLink, loadQuestions, loadRecommendation]);

  const applyTechnicalCodingWsMessage = useCallback((rawMsg: any) => {
    if (!rawMsg || typeof rawMsg !== 'object') return;
    const eventType = rawMsg.type;
    const payload = rawMsg.data;
    if (!eventType || !payload || typeof payload !== 'object') return;

    if (eventType === 'candidate_submission') {
      const qId = String(payload.question_id || '');
      const subId = String(payload.submission_id || '');
      if (!qId || !subId) return;

      const incomingSubmittedMs = payload.submitted_at ? Date.parse(String(payload.submitted_at)) : 0;
      const prevMeta = latestEventMetaRef.current[qId];
      if (
        prevMeta &&
        prevMeta.submittedAtMs > 0 &&
        incomingSubmittedMs > 0 &&
        incomingSubmittedMs < prevMeta.submittedAtMs
      ) {
        return; // Reject stale out-of-order submission event
      }

      const isInitialOrOverwrite = payload.status === 'SUBMITTED' || Boolean(payload.is_overwrite);
      latestEventMetaRef.current[qId] = {
        submittedAtMs: incomingSubmittedMs || prevMeta?.submittedAtMs || Date.now(),
        generationToken: isInitialOrOverwrite ? null : prevMeta?.generationToken ?? null,
        submissionId: subId,
      };

      setQuestions((prev) =>
        prev.map((q) => {
          if (q.id !== qId) return q;
          const prevSub = q.latest_submission;
          const sameSubmission = prevSub?.submission_id === subId && !isInitialOrOverwrite;

          let nextState: QuestionSubmissionState = 'SUBMITTED';
          if (payload.status === 'ERROR') {
            nextState = 'EVALUATION_FAILED';
          } else if (
            sameSubmission &&
            (q.submission_state === 'RUNNING_EVALUATION' ||
              q.submission_state === 'EVALUATED' ||
              q.submission_state === 'EVALUATION_FAILED')
          ) {
            nextState = q.submission_state;
          }

          const nextLatest: InterviewerLatestSubmission = {
            submission_id: subId,
            status: String(payload.status || 'SUBMITTED'),
            execution_status: payload.execution_status ?? null,
            grading_status: payload.grading_status ?? null,
            programming_language: payload.programming_language ?? prevSub?.programming_language ?? null,
            deterministic_score: payload.deterministic_score ?? null,
            tests_passed: typeof payload.tests_passed === 'number' ? payload.tests_passed : 0,
            tests_total: typeof payload.tests_total === 'number' ? payload.tests_total : 0,
            submitted_at: payload.submitted_at ?? prevSub?.submitted_at ?? null,
            graded_at: payload.graded_at ?? (isInitialOrOverwrite ? null : prevSub?.graded_at ?? null),
            evaluation_status: isInitialOrOverwrite ? null : prevSub?.evaluation_status ?? null,
            overall_qualitative_score: isInitialOrOverwrite ? null : prevSub?.overall_qualitative_score ?? null,
            evaluation_feedback: isInitialOrOverwrite ? null : prevSub?.evaluation_feedback ?? null,
            evaluation_error: isInitialOrOverwrite ? null : prevSub?.evaluation_error ?? null,
            evaluated_at: isInitialOrOverwrite ? null : prevSub?.evaluated_at ?? null,
            generation_token: isInitialOrOverwrite ? null : prevSub?.generation_token ?? null,
          };

          return {
            ...q,
            submission_state: nextState,
            latest_submission: nextLatest,
          };
        })
      );
      return;
    }

    if (
      eventType === 'technical_evaluation.pending' ||
      eventType === 'technical_evaluation.running' ||
      eventType === 'technical_evaluation.completed' ||
      eventType === 'technical_evaluation.failed'
    ) {
      const subId = String(payload.submission_id || '');
      const payloadQId = payload.question_id ? String(payload.question_id) : '';
      const incomingGenToken = payload.generation_token ? String(payload.generation_token) : null;

      setQuestions((prev) =>
        prev.map((q) => {
          const matchesQuestion =
            (payloadQId && q.id === payloadQId) ||
            (!payloadQId && subId && q.latest_submission?.submission_id === subId);
          if (!matchesQuestion) return q;

          const meta = latestEventMetaRef.current[q.id];
          if (meta?.submissionId && subId && meta.submissionId !== subId) {
            return q; // Stale submission ID
          }
          if (meta?.generationToken && incomingGenToken && meta.generationToken !== incomingGenToken) {
            // Only accept a new generation token from pending/running (newly reset evaluation), never from stale completed/failed
            if (eventType === 'technical_evaluation.completed' || eventType === 'technical_evaluation.failed') {
              return q;
            }
          }

          latestEventMetaRef.current[q.id] = {
            submittedAtMs: meta?.submittedAtMs || Date.now(),
            generationToken: incomingGenToken ?? meta?.generationToken ?? null,
            submissionId: subId || meta?.submissionId,
          };

          const prevSub: InterviewerLatestSubmission = q.latest_submission || {
            submission_id: subId,
            status: 'GRADED',
          };

          let nextState: QuestionSubmissionState = q.submission_state || 'RUNNING_EVALUATION';
          let nextEvalStatus = prevSub.evaluation_status ?? null;
          let nextQualScore = prevSub.overall_qualitative_score ?? null;
          let nextEvalErr = prevSub.evaluation_error ?? null;
          let nextEvaluatedAt = prevSub.evaluated_at ?? null;

          if (eventType === 'technical_evaluation.pending') {
            nextState = 'RUNNING_EVALUATION';
            nextEvalStatus = 'PENDING';
            nextQualScore = null;
            nextEvalErr = null;
            nextEvaluatedAt = null;
          } else if (eventType === 'technical_evaluation.running') {
            nextState = 'RUNNING_EVALUATION';
            nextEvalStatus = 'RUNNING';
            nextEvalErr = null;
          } else if (eventType === 'technical_evaluation.completed') {
            nextState = 'EVALUATED';
            nextEvalStatus = 'COMPLETED';
            nextQualScore =
              typeof payload.overall_qualitative_score === 'number'
                ? payload.overall_qualitative_score
                : prevSub.overall_qualitative_score ?? null;
            nextEvalErr = null;
            nextEvaluatedAt = payload.evaluated_at ?? new Date().toISOString();
          } else if (eventType === 'technical_evaluation.failed') {
            nextState = 'EVALUATION_FAILED';
            nextEvalStatus = 'FAILED';
            nextEvalErr = payload.error_message ?? 'Evaluation failed';
            nextEvaluatedAt = payload.evaluated_at ?? new Date().toISOString();
          }

          return {
            ...q,
            submission_state: nextState,
            latest_submission: {
              ...prevSub,
              submission_id: subId || prevSub.submission_id,
              evaluation_status: nextEvalStatus,
              overall_qualitative_score: nextQualScore,
              evaluation_error: nextEvalErr,
              evaluated_at: nextEvaluatedAt,
              generation_token: incomingGenToken ?? prevSub.generation_token ?? null,
            },
          };
        })
      );
    }
  }, []);

  useEffect(() => {
    if (!sessionId || typeof WebSocket === 'undefined') return;
    let isUnmounted = false;

    const connectWs = () => {
      if (isUnmounted) return;
      if (
        wsRef.current &&
        (wsRef.current.readyState === WebSocket.OPEN || wsRef.current.readyState === WebSocket.CONNECTING)
      ) {
        return;
      }

      try {
        const wsUrl = getInterviewerTechnicalCodingWebSocketUrl(sessionId);
        const ws = new WebSocket(wsUrl);
        wsRef.current = ws;

        ws.onopen = () => {
          if (isUnmounted) {
            ws.close();
            return;
          }
          reconnectAttemptRef.current = 0;
          const token =
            typeof localStorage !== 'undefined' ? localStorage.getItem('voicebot_token') || '' : '';
          ws.send(JSON.stringify({ type: 'authenticate', token }));
        };

        ws.onmessage = (event) => {
          if (isUnmounted || typeof event.data !== 'string' || event.data === 'pong') return;
          try {
            const parsed = JSON.parse(event.data);
            if (parsed?.type === 'technical_coding.connection_established') {
              if (hasConnectedOnceRef.current) {
                loadQuestions();
              }
              hasConnectedOnceRef.current = true;
              return;
            }
            applyTechnicalCodingWsMessage(parsed);
          } catch {
            // Ignore malformed WebSocket frames safely
          }
        };

        ws.onclose = (event) => {
          if (wsRef.current === ws) {
            wsRef.current = null;
          }
          if (isUnmounted) return;
          // Do not reconnect on explicit auth/ownership/not-found rejection
          if (event.code === 4001 || event.code === 4003 || event.code === 4004) return;

          const delayMs = Math.min(1000 * Math.pow(2, reconnectAttemptRef.current), 15000);
          reconnectAttemptRef.current += 1;
          reconnectTimerRef.current = setTimeout(() => {
            connectWs();
          }, delayMs);
        };

        ws.onerror = () => {
          // Let onclose handle reconnect backoff
        };
      } catch (err) {
        console.warn('[InterviewerWS] Failed to establish WebSocket connection:', err);
      }
    };

    connectWs();

    return () => {
      isUnmounted = true;
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [sessionId, loadQuestions, applyTechnicalCodingWsMessage]);

  // Candidate Temporary Link Handlers (75-minute default)
  const handleGenerateCandidateLink = async () => {
    setIsGeneratingLink(true);
    setLinkError(null);
    try {
      const res = await generateCandidateLink(sessionId, 75);
      const fullUrl = res.candidate_url.startsWith('http')
        ? res.candidate_url
        : `${window.location.origin}${res.candidate_url}`;
      setCandidateLink(fullUrl);
      setLinkStatus(res.status || 'ACTIVE');
      setLinkExpiresAt(res.expires_at);
      await loadSessionAndLink();
    } catch (err: any) {
      setLinkError(err?.response?.data?.detail || err?.message || 'Failed to generate candidate link');
    } finally {
      setIsGeneratingLink(false);
    }
  };

  const handleRevokeCandidateLink = async () => {
    setIsRevokingLink(true);
    setLinkError(null);
    try {
      await revokeCandidateLink(sessionId);
      setCandidateLink(null);
      setLinkStatus('REVOKED');
    } catch (err: any) {
      setLinkError(err?.response?.data?.detail || err?.message || 'Failed to revoke candidate link');
    } finally {
      setIsRevokingLink(false);
    }
  };

  const handleCopyCandidateLink = async () => {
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

  const handleToggleTopic = (topic: string) => {
    if (isGenerating) return;
    pendingGenerationSnapshotRef.current = null;
    generationIdempotencyKeyRef.current = null;
    setSelectedTopics((prev) =>
      prev.includes(topic) ? prev.filter((t) => t !== topic) : [...prev, topic]
    );
  };

  const handleAddTopic = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const trimmed = newTopicName.trim();
    if (!trimmed || isAddingTopic || isGenerating) return;

    setIsAddingTopic(true);
    setAddTopicError(null);
    try {
      const payload: { topic: string; category?: string } = { topic: trimmed };
      if (newTopicCategory) {
        payload.category = newTopicCategory;
      }
      const res = await addTechnicalCodingTopic(sessionId, payload);
      setTechConfig(res.configuration);
      setNewTopicName('');
      setNewTopicCategory('');
      pendingGenerationSnapshotRef.current = null;
      generationIdempotencyKeyRef.current = null;
      setSelectedTopics((prev) => (prev.includes(res.topic.id) ? prev : [...prev, res.topic.id]));
      flashSuccess(`Added custom topic "${res.topic.label}".`);
    } catch (err: any) {
      setAddTopicError(err?.response?.data?.detail || err?.message || 'Failed to add topic');
    } finally {
      setIsAddingTopic(false);
    }
  };

  // Round Control Handlers
  const executeRoundControl = async (action: 'PAUSE' | 'RESUME' | 'END'): Promise<boolean> => {
    setIsControllingRound(true);
    try {
      const res = await controlTechnicalCodingRound(sessionId, action);
      setRoundStatus(res.status);
      flashSuccess(`Coding round ${action.toLowerCase()}d successfully.`);
      await loadQuestions();
      return true;
    } catch (err: any) {
      console.error(`Failed to ${action} coding round:`, err);
      const msg = err?.response?.data?.detail || err?.message || `Failed to ${action} round`;
      setError(msg);
      setConfirmError(msg);
      return false;
    } finally {
      setIsControllingRound(false);
    }
  };

  const handleRoundControl = async (action: 'PAUSE' | 'RESUME' | 'END') => {
    if (action === 'END') {
      setConfirmError(null);
      setConfirmAction({ type: 'END_ROUND' });
      return;
    }
    await executeRoundControl(action);
  };

  // Selected-Topic AI Question Generation Handler (immutable topic snapshot + idempotency retry key)
  const handleGenerateQuestions = async () => {
    if (isGeneratingRef.current || isGenerating) return;
    const activeSnapshot = pendingGenerationSnapshotRef.current ?? [...selectedTopics];
    if (activeSnapshot.length === 0) return;

    isGeneratingRef.current = true;
    setIsGenerating(true);
    setError(null);

    if (!pendingGenerationSnapshotRef.current || !generationIdempotencyKeyRef.current) {
      pendingGenerationSnapshotRef.current = activeSnapshot;
      generationIdempotencyKeyRef.current =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `gen-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    }

    try {
      const newQuestions = await generateTechnicalQuestions(
        sessionId,
        { topics: pendingGenerationSnapshotRef.current },
        generationIdempotencyKeyRef.current
      );
      pendingGenerationSnapshotRef.current = null;
      generationIdempotencyKeyRef.current = null;
      await loadQuestions();
      flashSuccess(`Generated ${newQuestions.length} technical coding question(s) via AI.`);
      await loadRecommendation();
    } catch (err: any) {
      console.error('AI question generation failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'AI Question Generation failed');
    } finally {
      isGeneratingRef.current = false;
      setIsGenerating(false);
    }
  };

  // Approve Question
  const handleApprove = async (questionId: string) => {
    try {
      setError(null);
      const updated = await approveTechnicalQuestion(sessionId, questionId);
      setQuestions((prev) => prev.map((q) => (q.id === questionId ? updated : q)));
      flashSuccess(`Question "${updated.title}" approved.`);
      await loadRecommendation();
    } catch (err: any) {
      console.error('Approve failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to approve question');
    }
  };

  // Publish Question
  const handlePublish = (questionId: string) => {
    const qToPublish = questions.find((q) => q.id === questionId);
    if (!qToPublish) return;
    setConfirmError(null);
    setConfirmAction({ type: 'PUBLISH_QUESTION', questionId, title: qToPublish.title });
  };

  const executePublish = async (questionId: string): Promise<boolean> => {
    try {
      setError(null);
      const updated = await publishTechnicalQuestion(sessionId, questionId);
      flashSuccess(`Published "${updated.title}" to candidate workspace.`);
      await loadQuestions();
      await loadRecommendation();
      return true;
    } catch (err: any) {
      console.error('Publish failed:', err);
      const msg = err?.response?.data?.detail || err?.message || 'Failed to publish question';
      setError(msg);
      setConfirmError(msg);
      return false;
    }
  };

  // Unpublish Question
  const handleUnpublish = async (questionId: string) => {
    try {
      setError(null);
      const updated = await unpublishTechnicalQuestion(sessionId, questionId);
      flashSuccess(`Unpublished question "${updated.title}".`);
      await loadQuestions();
      await loadRecommendation();
    } catch (err: any) {
      console.error('Unpublish failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to unpublish question');
    }
  };

  // Delete Draft Question
  const handleDelete = (questionId: string) => {
    const qToDelete = questions.find((q) => q.id === questionId);
    setConfirmError(null);
    setConfirmAction({
      type: 'DELETE_QUESTION',
      questionId,
      title: qToDelete?.title || 'this question',
    });
  };

  const executeDelete = async (questionId: string): Promise<boolean> => {
    try {
      setError(null);
      await deleteTechnicalQuestion(sessionId, questionId);
      setQuestions((prev) => prev.filter((q) => q.id !== questionId));
      flashSuccess('Question deleted.');
      if (selectedQuestion?.id === questionId) {
        setSelectedQuestion(null);
      }
      await loadRecommendation();
      return true;
    } catch (err: any) {
      console.error('Delete failed:', err);
      const msg = err?.response?.data?.detail || err?.message || 'Failed to delete question';
      setError(msg);
      setConfirmError(msg);
      return false;
    }
  };

  const handleConfirmDialogAction = async () => {
    if (!confirmAction || isConfirming) return;
    setIsConfirming(true);
    setConfirmError(null);
    try {
      let ok = false;
      if (confirmAction.type === 'END_ROUND') {
        ok = await executeRoundControl('END');
      } else if (confirmAction.type === 'PUBLISH_QUESTION') {
        ok = await executePublish(confirmAction.questionId);
      } else if (confirmAction.type === 'DELETE_QUESTION') {
        ok = await executeDelete(confirmAction.questionId);
      }
      if (ok) {
        setConfirmAction(null);
      }
    } finally {
      setIsConfirming(false);
    }
  };

  // Open Edit Modal
  const openInspector = (q: InterviewerQuestion, editMode: boolean = false) => {
    setSelectedQuestion(q);
    setIsEditing(editMode);
    setEditForm({
      title: q.title,
      description: q.description,
      difficulty: q.difficulty,
      topic: q.topic || '',
      constraints: q.constraints || [],
      input_format: q.input_format || '',
      output_format: q.output_format || '',
      starter_code: q.starter_code || {},
      examples: q.examples || [],
      visible_test_cases: q.visible_test_cases || [],
      hidden_test_cases: q.hidden_test_cases || [],
      solution_approach: q.solution_approach || '',
      expected_time_complexity: q.expected_time_complexity || '',
      expected_space_complexity: q.expected_space_complexity || '',
      evaluation_guidance: q.evaluation_guidance || '',
    });
  };

  const handleSaveEdit = async () => {
    if (!selectedQuestion) return;
    setIsSavingEdit(true);
    try {
      const updated = await updateTechnicalQuestion(sessionId, selectedQuestion.id, editForm);
      setQuestions((prev) => prev.map((q) => (q.id === updated.id ? updated : q)));
      setSelectedQuestion(updated);
      setIsEditing(false);
      flashSuccess(`Question "${updated.title}" updated.`);
    } catch (err: any) {
      console.error('Save edit failed:', err);
      setError(err?.response?.data?.detail || err?.message || 'Failed to save question edits');
    } finally {
      setIsSavingEdit(false);
    }
  };

  return (
    <div className="bg-secondary rounded-xl border border-border-gray shadow-sm overflow-hidden" data-testid="technical-coding-interviewer-panel">
      {/* Top Banner / Controls */}
      <div className="p-4 bg-white border-b border-border-gray flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-lg bg-indigo-50 border border-indigo-100 text-indigo-600">
            <Code className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-bold text-primary">Technical Coding Round Management</h3>
              <span
                className={`px-2 py-0.5 text-[10px] font-black uppercase tracking-wider rounded-full border ${roundStatus === 'IN_PROGRESS'
                  ? 'bg-emerald-50 text-emerald-700 border-emerald-200 animate-pulse'
                  : roundStatus === 'PAUSED'
                    ? 'bg-amber-50 text-amber-700 border-amber-200'
                    : 'bg-gray-100 text-gray-700 border-gray-200'
                  }`}
              >
                {roundStatus}
              </span>
            </div>
            <p className="text-xs text-muted-gray">
              {publishedQuestion ? (
                <span>
                  Currently published:{' '}
                  <strong className="text-emerald-700">Q{publishedQuestion.question_number}: {publishedQuestion.title}</strong>
                </span>
              ) : (
                'No question is currently published to candidate.'
              )}
            </p>
          </div>
        </div>

        {/* Action Buttons: Pause/Resume/End and Generate Questions */}
        <div className="flex items-center gap-2 flex-wrap">
          {roundStatus === 'IN_PROGRESS' ? (
            <button
              onClick={() => handleRoundControl('PAUSE')}
              disabled={isControllingRound}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold border border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100 transition-colors shadow-2xs"
            >
              <Pause className="h-3.5 w-3.5" />
              Pause Round
            </button>
          ) : roundStatus === 'PAUSED' ? (
            <button
              onClick={() => handleRoundControl('RESUME')}
              disabled={isControllingRound}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold border border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100 transition-colors shadow-2xs"
            >
              <Play className="h-3.5 w-3.5" />
              Resume Round
            </button>
          ) : null}

          {roundStatus !== 'COMPLETED' && (
            <button
              onClick={() => handleRoundControl('END')}
              disabled={isControllingRound}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold border border-red-300 bg-red-50 text-red-700 hover:bg-red-100 transition-colors shadow-2xs"
            >
              <StopCircle className="h-3.5 w-3.5" />
              End Round
            </button>
          )}

          <button
            onClick={handleGenerateQuestions}
            disabled={isGenerating || selectedTopics.length === 0}
            data-testid="generate-questions-btn"
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white transition-colors shadow-sm disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {isGenerating ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Generating...
              </>
            ) : (
              <>
                <Sparkles className="h-3.5 w-3.5" />
                Generate Questions
              </>
            )}
          </button>
        </div>
      </div>

      {/* Candidate Temporary Access Link & JD Topic Selection Bar */}
      <div className="px-4 py-3 bg-slate-50/70 border-b border-border-gray space-y-3">
        {/* Candidate Temporary Link */}
        <div
          data-testid="interviewer-candidate-link-panel"
          className="bg-white border border-indigo-100 rounded-xl p-3 space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <LinkIcon className="h-4 w-4 text-indigo-600 shrink-0" />
              <span className="text-xs font-bold text-gray-900">Candidate Temporary Access Link</span>
              <span
                data-testid="interviewer-link-status-badge"
                className={`px-2 py-0.5 text-[10px] font-bold rounded-full border ${linkStatus === 'ACTIVE'
                  ? 'bg-emerald-100 text-emerald-800 border-emerald-200'
                  : linkStatus === 'EXPIRED'
                    ? 'bg-amber-100 text-amber-800 border-amber-200'
                    : linkStatus === 'REVOKED'
                      ? 'bg-red-100 text-red-800 border-red-200'
                      : 'bg-gray-100 text-gray-600 border-gray-200'
                  }`}
              >
                {linkStatus}
              </span>
              {linkExpiresAt && (
                <span className="text-[11px] text-slate-600 inline-flex items-center gap-1">
                  <Clock className="h-3 w-3 text-slate-400" />
                  Expires: {new Date(linkExpiresAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                </span>
              )}
            </div>

            <div className="flex items-center gap-2">
              {linkStatus === 'ACTIVE' && (
                <button
                  type="button"
                  onClick={handleRevokeCandidateLink}
                  disabled={isRevokingLink || isGeneratingLink}
                  data-testid="interviewer-revoke-link-btn"
                  className="inline-flex items-center gap-1 px-2.5 py-1 text-xs font-semibold rounded-lg border border-red-200 text-red-600 hover:bg-red-50 disabled:opacity-50"
                >
                  <Trash2 className="h-3 w-3" />
                  Revoke
                </button>
              )}
              <button
                type="button"
                onClick={handleGenerateCandidateLink}
                disabled={isGeneratingLink || isRevokingLink}
                data-testid="interviewer-generate-link-btn"
                className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-semibold rounded-lg bg-indigo-50 text-indigo-700 border border-indigo-200 hover:bg-indigo-100 disabled:opacity-50"
              >
                {isGeneratingLink ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <LinkIcon className="h-3.5 w-3.5" />
                )}
                {linkStatus === 'ACTIVE' ? 'Regenerate Link' : 'Generate Link (75m)'}
              </button>
            </div>
          </div>

          {linkError && (
            <p className="text-xs text-red-600">{linkError}</p>
          )}

          {candidateLink ? (
            <div className="flex items-center gap-2">
              <input
                type="text"
                readOnly
                value={candidateLink}
                data-testid="interviewer-candidate-link-input"
                className="w-full text-xs font-mono bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5 text-slate-800 select-all"
              />
              <button
                type="button"
                onClick={handleCopyCandidateLink}
                data-testid="interviewer-copy-link-btn"
                className="shrink-0 inline-flex items-center gap-1 px-3 py-1.5 text-xs font-semibold rounded-lg bg-indigo-600 text-white hover:bg-indigo-700"
              >
                {linkCopied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                {linkCopied ? 'Copied!' : 'Copy Link'}
              </button>
            </div>
          ) : linkStatus === 'ACTIVE' ? (
            <p className="text-[11px] text-slate-600">
              An active link exists, but its raw URL is hidden after navigation for security. Click <strong>Regenerate Link</strong> to create a new copyable URL (this invalidates the previous link).
            </p>
          ) : null
            /* <p className="text-[11px] text-slate-500">
              Generate a temporary 75-minute link for the candidate to join the coding workspace.
            </p> */
          }
        </div>

        {/* JD-Derived & Custom Topic Selection */}
        <div
          data-testid="jd-topic-selection-panel"
          className="bg-white border border-indigo-100 rounded-xl p-3 space-y-2.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="text-xs font-bold text-gray-900">Coding Topics</span>
              {techConfig?.difficulty && (
                <span className="px-2 py-0.5 text-[10px] font-bold uppercase rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200">
                  Difficulty: {techConfig.difficulty.replace('_', ' ')}
                </span>
              )}
            </div>
            {/* <span className="text-[11px] text-slate-600">
              Each selected topic generates <strong>2 questions</strong> ({selectedTopics.length * 2} selected)
            </span> */}
          </div>

          {(() => {
            const topicDescriptors: TopicDescriptor[] =
              techConfig?.topic_details && techConfig.topic_details.length > 0
                ? techConfig.topic_details
                : (techConfig?.topics || []).map((t) => {
                  const isQ = (techConfig?.query_languages || []).includes(t);
                  return {
                    id: t,
                    label: t,
                    category: isQ ? 'query_generalized' : 'programming_language',
                    source: 'jd_derived',
                    response_format: isQ ? 'query' : 'code',
                  };
                });

            return topicDescriptors.length > 0 ? (
              <div className="flex flex-wrap gap-2">
                {topicDescriptors.map((td) => {
                  const isQuery = td.category === 'query_generalized' || (techConfig?.query_languages || []).includes(td.id);
                  const isDesignOrDomain =
                    td.category === 'system_api_design' || td.category === 'data_coding_domain';
                  const isCustom = td.source === 'interviewer_added';
                  const isSubmitOnly =
                    td.execution_capability?.execution_mode === 'submit_only' || isQuery || isDesignOrDomain;
                  const checked = selectedTopics.includes(td.id);
                  return (
                    <label
                      key={td.id}
                      className={`inline-flex items-center gap-2 px-2.5 py-1.5 rounded-lg border text-xs cursor-pointer transition-colors ${checked
                        ? 'bg-indigo-50 border-indigo-300 text-indigo-900 font-semibold'
                        : 'bg-white border-slate-200 text-slate-700 hover:bg-slate-50'
                        } ${isGenerating ? 'opacity-60 cursor-not-allowed' : ''}`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={isGenerating}
                        onChange={() => handleToggleTopic(td.id)}
                        data-testid={`topic-checkbox-${td.id}`}
                        className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                      />
                      <span>{td.label || td.id}</span>
                      <span
                        data-testid={`topic-source-${td.id}`}
                        className={`px-1.5 py-0.5 text-[9px] font-bold uppercase rounded ${isCustom
                          ? 'bg-purple-100 text-purple-800'
                          : 'bg-slate-100 text-slate-600'
                          }`}
                      >
                        {isCustom ? 'Custom' : 'JD'}
                      </span>
                      <span
                        className={`px-1.5 py-0.5 text-[10px] font-bold rounded ${isQuery
                          ? 'bg-amber-100 text-amber-800'
                          : isDesignOrDomain
                            ? 'bg-sky-100 text-sky-800'
                            : isSubmitOnly
                              ? 'bg-slate-100 text-slate-700'
                              : 'bg-emerald-100 text-emerald-800'
                          }`}
                      >
                        {isQuery
                          ? 'Query'
                          : isDesignOrDomain
                            ? 'Design'

                            : 'Coding'}
                      </span>
                    </label>
                  );
                })}
              </div>
            ) : (
              <p className="text-xs text-slate-500">
                No JD-derived coding topics loaded yet. Add a custom topic below to begin.
              </p>
            );
          })()}

          {/* Add Custom Topic Form */}
          <form onSubmit={handleAddTopic} className="pt-2 border-t border-slate-100 flex flex-wrap items-center gap-2">
            <input
              type="text"
              value={newTopicName}
              onChange={(e) => {
                setNewTopicName(e.target.value);
                if (addTopicError) setAddTopicError(null);
              }}
              placeholder="Add topic (e.g. Go, Elixir, DSA, System Design)..."
              disabled={isAddingTopic || isGenerating || roundStatus === 'COMPLETED' || roundStatus === 'EXPIRED' || roundStatus === 'FAILED'}
              data-testid="add-topic-input"
              className="flex-1 min-w-[180px] px-2.5 py-1.5 text-xs border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:bg-slate-50"
            />
            <select
              value={newTopicCategory}
              onChange={(e) => setNewTopicCategory(e.target.value)}
              disabled={isAddingTopic || isGenerating || roundStatus === 'COMPLETED' || roundStatus === 'EXPIRED' || roundStatus === 'FAILED'}
              data-testid="add-topic-category-select"
              className="px-2 py-1.5 text-xs border border-slate-200 rounded-lg bg-white text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:bg-slate-50"
            >
              <option value="">Auto-detect</option>
              <option value="programming_language">Language</option>
              <option value="algorithm_data_structure">DSA / Algorithms</option>
              <option value="system_api_design">System / API Design</option>
              <option value="data_coding_domain">Technical Domain</option>
            </select>
            <button
              type="submit"
              disabled={!newTopicName.trim() || isAddingTopic || isGenerating || roundStatus === 'COMPLETED' || roundStatus === 'EXPIRED' || roundStatus === 'FAILED'}
              data-testid="add-topic-btn"
              className="inline-flex items-center gap-1 px-3 py-1.5 text-xs font-semibold rounded-lg bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isAddingTopic ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <span>+ Add Topic</span>}
            </button>
          </form>
          {addTopicError && (
            <p data-testid="add-topic-error" className="text-[11px] text-red-600 font-medium">
              {addTopicError}
            </p>
          )}
        </div>
      </div>

      {/* Notifications */}
      {error && (
        <div className="m-4 p-3 rounded-lg bg-red-50 border border-red-200 text-xs text-red-700 flex items-start gap-2">
          <AlertCircle className="h-4 w-4 text-red-600 shrink-0 mt-0.5" />
          <span>{error}</span>
          <button onClick={() => setError(null)} className="ml-auto text-red-500 hover:text-red-700">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {successMessage && (
        <div className="m-4 p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-700 flex items-center gap-2">
          <Check className="h-4 w-4 text-emerald-600 shrink-0" />
          <span>{successMessage}</span>
        </div>
      )}

      {/* AI Next Question Recommendation Advisory Box (commented out)
      {recommendation && recommendation.recommended_question_id && (
        <div className="mx-4 mt-4 p-3.5 bg-indigo-50/70 border border-indigo-200 rounded-xl flex flex-col md:flex-row items-start md:items-center justify-between gap-3">
          <div className="flex items-start gap-2.5">
            <div className="p-1.5 bg-indigo-600 text-white rounded-lg shrink-0 mt-0.5">
              <Lightbulb className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="text-[10px] font-black uppercase text-indigo-700 tracking-wider">AI Advisory Suggestion</span>
                <span className="text-xs font-bold text-gray-900">
                  Q{recommendation.recommended_question_number}: {recommendation.title}
                </span>
                <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-800 border border-indigo-200">
                  {recommendation.difficulty}
                </span>
              </div>
              <p className="text-xs text-indigo-900/80 mt-0.5 leading-relaxed">{recommendation.reason}</p>
            </div>
          </div>

          <div className="shrink-0 flex items-center gap-2 self-end md:self-center">
            <button
              onClick={() => handlePublish(recommendation.recommended_question_id!)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-bold rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white transition-colors shadow-2xs"
            >
              <Send className="h-3 w-3" />
              Publish Now
            </button>
          </div>
        </div>
      )}
      */}

      {/* Question Table / List */}
      <div className="p-4">
        {loading ? (
          <div className="text-center py-8 text-xs text-muted-gray flex items-center justify-center gap-2">
            <RefreshCw className="h-4 w-4 animate-spin text-indigo-600" />
            Loading coding questions...
          </div>
        ) : questions.length === 0 ? (
          <div className="text-center py-10 border-2 border-dashed border-gray-200 rounded-xl bg-white/50 space-y-3">
            <Code className="h-8 w-8 text-gray-300 mx-auto" />
            <h4 className="text-sm font-bold text-gray-700">No Coding Questions Configured</h4>
            <p className="text-xs text-gray-500 max-w-md mx-auto">
              Click <strong className="text-indigo-600">Generate Questions</strong> to have AI synthesize tailored coding problems, starter templates, and test cases based on the job description.
            </p>
            <button
              onClick={handleGenerateQuestions}
              disabled={isGenerating}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white shadow-xs disabled:opacity-75 disabled:cursor-not-allowed"
            >
              {isGenerating ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Generating...
                </>
              ) : (
                <>
                  <Sparkles className="h-3.5 w-3.5" />
                  Generate Questions via AI
                </>
              )}
            </button>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="flex items-center justify-between text-xs text-muted-gray font-semibold px-2">
              <span>{questions.length} Question(s) Prepared</span>
              {/* <span className="text-[11px] text-gray-400">Drag or use arrows to change sequence</span> */}
            </div>

            <div className="divide-y divide-gray-100 bg-white rounded-xl border border-border-gray shadow-xs overflow-hidden">
              {questions.map((q) => {
                const isPub = q.status === 'PUBLISHED';
                const isApproved = q.status === 'APPROVED';
                const isSuperseded = q.status === 'SUPERSEDED';

                return (
                  <div
                    key={q.id}
                    className={`p-4 transition-colors flex flex-col md:flex-row items-start md:items-center justify-between gap-4 ${isPub ? 'bg-emerald-50/50' : isSuperseded ? 'bg-amber-50/20' : 'hover:bg-slate-50/70'
                      }`}
                  >
                    {/* Left: Sequence + Title + Status */}
                    <div className="flex items-start gap-3 flex-1 min-w-0">
                      <div className="min-w-0 space-y-1">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-xs font-black text-gray-700 font-mono">#{q.question_number}</span>
                          <span className="text-sm font-bold text-gray-900 truncate">{q.title}</span>

                          {/* Status Badge */}
                          <span
                            className={`px-2 py-0.5 text-[9px] font-extrabold uppercase rounded-full border ${isPub
                              ? 'bg-emerald-100 text-emerald-800 border-emerald-300'
                              : isApproved
                                ? 'bg-indigo-100 text-indigo-800 border-indigo-200'
                                : isSuperseded
                                  ? 'bg-amber-100 text-amber-800 border-amber-300'
                                  : q.status === 'COMPLETED'
                                    ? 'bg-teal-100 text-teal-800 border-teal-300'
                                    : q.status === 'GENERATED'
                                      ? 'bg-sky-100 text-sky-800 border-sky-200'
                                      : 'bg-gray-100 text-gray-700 border-gray-200'
                              }`}
                          >
                            {q.status}
                          </span>

                          <span className="px-2 py-0.5 text-[9px] font-semibold rounded-full bg-slate-100 text-slate-700 border border-slate-200 capitalize">
                            {q.difficulty}
                          </span>

                          {q.topic && (
                            <span className="px-2 py-0.5 text-[9px] font-semibold rounded-full bg-purple-50 text-purple-700 border border-purple-200">
                              {q.topic}
                            </span>
                          )}

                          {(() => {
                            const subState: QuestionSubmissionState = q.submission_state || 'NOT_SUBMITTED';
                            const isSubmitted = subState !== 'NOT_SUBMITTED';
                            const cfg = isSubmitted
                              ? {
                                  label: 'Submitted by candidate',
                                  cls: 'bg-emerald-50 text-emerald-700 border-emerald-200',
                                }
                              : {
                                  label: 'Not submitted',
                                  cls: 'bg-slate-100 text-slate-600 border-slate-200',
                                };
                            return (
                              <span
                                data-testid={`question-submission-status-${q.id}`}
                                className={`px-2 py-0.5 text-[9px] font-bold rounded-full border ${cfg.cls}`}
                              >
                                {cfg.label}
                              </span>
                            );
                          })()}
                        </div>

                        <p className="text-xs text-gray-500 line-clamp-1">{q.description}</p>
                        {q.latest_submission?.submitted_at && (
                          <p
                            data-testid={`question-submission-meta-${q.id}`}
                            className="text-[11px] text-slate-500 mt-1"
                          >
                            Latest answer:{' '}
                            <span className="font-semibold uppercase">
                              {q.latest_submission.programming_language || 'code'}
                            </span>
                            {' • '}
                            {new Date(q.latest_submission.submitted_at).toLocaleTimeString()}
                            {typeof q.latest_submission.tests_total === 'number' &&
                              q.latest_submission.tests_total > 0 && (
                                <>
                                  {' • '}
                                  {q.latest_submission.tests_passed ?? 0}/{q.latest_submission.tests_total} tests
                                </>
                              )}
                          </p>
                        )}
                      </div>
                    </div>

                    {/* Right: Actions */}
                    <div className="flex items-center gap-1.5 shrink-0 self-end md:self-center">
                      <button
                        onClick={() => openInspector(q, false)}
                        title="View Full Details"
                        className="p-2 text-xs font-semibold rounded-lg text-slate-700 hover:bg-slate-100 border border-slate-200 transition-colors flex items-center gap-1"
                      >
                        <Eye className="h-3.5 w-3.5 text-slate-500" />
                        <span>Inspect</span>
                      </button>

                      <button
                        onClick={() => openInspector(q, true)}
                        title="Edit Question"
                        className="p-2 text-xs font-semibold rounded-lg text-slate-700 hover:bg-slate-100 border border-slate-200 transition-colors"
                      >
                        <Edit3 className="h-3.5 w-3.5 text-slate-500" />
                      </button>

                      {/* Approval / Publish Workflows */}
                      {q.status === 'GENERATED' || q.status === 'DRAFT' ? (
                        <button
                          onClick={() => handleApprove(q.id)}
                          className="px-2.5 py-1.5 text-xs font-bold rounded-lg bg-indigo-50 hover:bg-indigo-100 text-indigo-700 border border-indigo-200 transition-colors flex items-center gap-1"
                        >
                          <CheckCircle className="h-3.5 w-3.5 text-indigo-600" />
                          <span>Approve</span>
                        </button>
                      ) : null}

                      {isApproved ? (
                        <button
                          onClick={() => handlePublish(q.id)}
                          className="px-3 py-1.5 text-xs font-bold rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white transition-colors flex items-center gap-1 shadow-2xs"
                        >
                          {(q.submission_state || 'NOT_SUBMITTED') !== 'NOT_SUBMITTED' ? (
                            <>
                              <RotateCcw className="h-3.5 w-3.5" />
                              <span>Republish</span>
                            </>
                          ) : (
                            <>
                              <Send className="h-3.5 w-3.5" />
                              <span>Publish</span>
                            </>
                          )}
                        </button>
                      ) : isSuperseded ? (
                        <button
                          onClick={() => handlePublish(q.id)}
                          className="px-3 py-1.5 text-xs font-bold rounded-lg bg-amber-600 hover:bg-amber-700 text-white transition-colors flex items-center gap-1 shadow-2xs"
                          title={(q.submission_state || 'NOT_SUBMITTED') !== 'NOT_SUBMITTED' ? 'Republish question to candidate' : 'Reopen previous question'}
                        >
                          <RotateCcw className="h-3 w-3" />
                          <span>{(q.submission_state || 'NOT_SUBMITTED') !== 'NOT_SUBMITTED' ? 'Republish' : 'Reopen'}</span>
                        </button>
                      ) : isPub ? (
                        <>
                          {(q.submission_state || 'NOT_SUBMITTED') !== 'NOT_SUBMITTED' && (
                            <button
                              onClick={() => handlePublish(q.id)}
                              className="px-3 py-1.5 text-xs font-bold rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white transition-colors flex items-center gap-1 shadow-2xs"
                              title="Republish question to candidate"
                            >
                              <RotateCcw className="h-3.5 w-3.5" />
                              <span>Republish</span>
                            </button>
                          )}
                          <button
                            onClick={() => handleUnpublish(q.id)}
                            className="px-2.5 py-1.5 text-xs font-bold rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-800 border border-amber-300 transition-colors flex items-center gap-1"
                          >
                            <Pause className="h-3.5 w-3.5" />
                            <span>Unpublish</span>
                          </button>
                        </>
                      ) : null}

                      {/* Delete (only allowed if not published) */}
                      {!isPub && (
                        <button
                          onClick={() => handleDelete(q.id)}
                          title="Delete draft question"
                          className="p-2 text-gray-400 hover:text-red-600 hover:bg-red-50 rounded-lg transition-colors"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* Question Inspector / Editor Modal */}
      {selectedQuestion && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 animate-fade-in backdrop-blur-xs">
          <div className="bg-white rounded-2xl max-w-3xl w-full max-h-[90vh] flex flex-col shadow-2xl border border-gray-100">
            {/* Modal Header */}
            <div className="p-4 border-b border-gray-200 flex items-center justify-between bg-slate-50 rounded-t-2xl">
              <div className="flex items-center gap-2">
                <FileCode className="h-5 w-5 text-indigo-600" />
                <h3 className="text-sm font-bold text-gray-900">
                  {isEditing ? 'Edit Question' : `Inspect Question #${selectedQuestion.question_number}`}
                </h3>
              </div>
              <div className="flex items-center gap-2">
                {!isEditing && (
                  <button
                    onClick={() => setIsEditing(true)}
                    className="px-2.5 py-1 text-xs font-semibold rounded-lg bg-white border border-gray-300 hover:bg-gray-50 text-gray-700 flex items-center gap-1"
                  >
                    <Edit3 className="h-3.5 w-3.5" />
                    Edit
                  </button>
                )}
                <button
                  onClick={() => {
                    setSelectedQuestion(null);
                    setIsEditing(false);
                  }}
                  className="text-gray-400 hover:text-gray-600"
                >
                  <X className="h-5 w-5" />
                </button>
              </div>
            </div>

            {/* Modal Body */}
            <div className="p-6 overflow-y-auto space-y-4 text-xs text-gray-800 flex-1">
              {isEditing ? (
                <div className="space-y-4">
                  <div className="space-y-1">
                    <label className="font-bold text-gray-700">Title</label>
                    <input
                      type="text"
                      value={editForm.title || ''}
                      onChange={(e) => setEditForm({ ...editForm, title: e.target.value })}
                      className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                    />
                  </div>

                  <div className="space-y-1">
                    <label className="font-bold text-gray-700">Description</label>
                    <textarea
                      rows={4}
                      value={editForm.description || ''}
                      onChange={(e) => setEditForm({ ...editForm, description: e.target.value })}
                      className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1">
                      <label className="font-bold text-gray-700">Difficulty</label>
                      <select
                        value={editForm.difficulty || 'medium'}
                        onChange={(e) => setEditForm({ ...editForm, difficulty: e.target.value })}
                        className="w-full p-2 border border-gray-300 rounded-lg text-xs bg-white"
                      >
                        <option value="easy">Easy</option>
                        <option value="medium">Medium</option>
                        <option value="hard">Hard</option>
                      </select>
                    </div>

                    <div className="space-y-1">
                      <label className="font-bold text-gray-700">Topic</label>
                      <input
                        type="text"
                        value={editForm.topic || ''}
                        onChange={(e) => setEditForm({ ...editForm, topic: e.target.value })}
                        className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                      />
                    </div>
                  </div>

                  <div className="space-y-1">
                    <label className="font-bold text-gray-700">Interviewer Evaluation Guidance / Rubric</label>
                    <textarea
                      rows={3}
                      value={editForm.evaluation_guidance || ''}
                      onChange={(e) => setEditForm({ ...editForm, evaluation_guidance: e.target.value })}
                      className="w-full p-2 border border-gray-300 rounded-lg text-xs"
                    />
                  </div>
                </div>
              ) : (
                <div className="space-y-5">
                  <div>
                    <h4 className="text-base font-bold text-gray-900">{selectedQuestion.title}</h4>
                    <div className="flex items-center gap-2 mt-1">
                      <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-slate-100 text-slate-700 uppercase">
                        {selectedQuestion.difficulty}
                      </span>
                      {selectedQuestion.topic && (
                        <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-purple-50 text-purple-700">
                          {selectedQuestion.topic}
                        </span>
                      )}
                      <span className="px-2 py-0.5 text-[10px] font-bold rounded-full bg-indigo-50 text-indigo-700">
                        Status: {selectedQuestion.status}
                      </span>
                    </div>
                  </div>

                  <div>
                    <h5 className="font-bold text-gray-700 mb-1">Description</h5>
                    <p className="text-xs text-gray-700 leading-relaxed whitespace-pre-wrap bg-slate-50 p-3 rounded-lg border border-slate-200">
                      {selectedQuestion.description}
                    </p>
                  </div>

                  {selectedQuestion.constraints && selectedQuestion.constraints.length > 0 && (
                    <div>
                      <h5 className="font-bold text-gray-700 mb-1">Constraints</h5>
                      <ul className="list-disc list-inside space-y-0.5 text-xs text-gray-600 bg-slate-50 p-3 rounded-lg border border-slate-200">
                        {selectedQuestion.constraints.map((c, i) => (
                          <li key={i}>{c}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* Examples */}
                  {selectedQuestion.examples && selectedQuestion.examples.length > 0 && (
                    <div>
                      <h5 className="font-bold text-gray-700 mb-1">Examples (Visible to Candidate)</h5>
                      <div className="space-y-2">
                        {selectedQuestion.examples.map((ex, i) => (
                          <div key={i} className="p-2.5 rounded-lg bg-slate-50 border border-slate-200 font-mono text-[11px] space-y-1">
                            <div><strong className="text-gray-500 font-sans">Input:</strong> {ex.input}</div>
                            <div><strong className="text-gray-500 font-sans">Output:</strong> {ex.output}</div>
                            {ex.explanation && (
                              <div className="text-gray-600 font-sans text-xs pt-1"><strong className="text-gray-500">Explanation:</strong> {ex.explanation}</div>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Hidden Test Cases Indicator */}
                  {selectedQuestion.hidden_test_cases && selectedQuestion.hidden_test_cases.length > 0 && (
                    <div className="p-3 bg-amber-50 rounded-lg border border-amber-200 space-y-1">
                      <div className="flex items-center gap-1.5 font-bold text-amber-900">
                        <ShieldCheck className="h-4 w-4 text-amber-700" />
                        <span>Hidden Evaluation Test Cases ({selectedQuestion.hidden_test_cases.length})</span>
                      </div>
                      <p className="text-[11px] text-amber-800">
                        These test cases are strictly hidden from candidate inspection and used solely for scoring & verification.
                      </p>
                      <div className="space-y-1 pt-1 font-mono text-[10px]">
                        {selectedQuestion.hidden_test_cases.map((htc, i) => (
                          <div key={i} className="p-1.5 bg-white/70 rounded border border-amber-200">
                            Input: {htc.input} | Expected: {htc.expected_output}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Interviewer Evaluation Guidance */}
                  {selectedQuestion.evaluation_guidance && (
                    <div className="p-3 bg-indigo-50 rounded-lg border border-indigo-200 space-y-1">
                      <h5 className="font-bold text-indigo-950 flex items-center gap-1.5">
                        <Lightbulb className="h-4 w-4 text-indigo-700" />
                        Interviewer Evaluation Rubric (Private)
                      </h5>
                      <p className="text-xs text-indigo-900 leading-relaxed">
                        {selectedQuestion.evaluation_guidance}
                      </p>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Modal Footer */}
            <div className="p-4 border-t border-gray-200 flex items-center justify-between bg-slate-50 rounded-b-2xl">
              {isEditing ? (
                <div className="flex items-center gap-2 ml-auto">
                  <button
                    onClick={() => setIsEditing(false)}
                    disabled={isSavingEdit}
                    className="px-3 py-1.5 rounded-lg border border-gray-200 text-gray-700 font-semibold"
                  >
                    Cancel
                  </button>
                  <button
                    onClick={handleSaveEdit}
                    disabled={isSavingEdit}
                    className="px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-bold inline-flex items-center gap-1.5"
                  >
                    {isSavingEdit ? 'Saving...' : 'Save Changes'}
                  </button>
                </div>
              ) : (
                <div className="flex items-center justify-between w-full">
                  <div className="text-xs text-gray-500">
                    Created: {selectedQuestion.created_at ? new Date(selectedQuestion.created_at).toLocaleString() : 'N/A'}
                  </div>
                  <div className="flex items-center gap-2">
                    {selectedQuestion.status === 'APPROVED' ? (
                      <button
                        onClick={() => {
                          handlePublish(selectedQuestion.id);
                          setSelectedQuestion(null);
                        }}
                        className="px-3 py-1.5 text-xs font-bold rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white flex items-center gap-1"
                      >
                        <Send className="h-3.5 w-3.5" />
                        Publish to Candidate
                      </button>
                    ) : selectedQuestion.status === 'GENERATED' ? (
                      <button
                        onClick={() => {
                          handleApprove(selectedQuestion.id);
                          setSelectedQuestion(null);
                        }}
                        className="px-3 py-1.5 text-xs font-bold rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white flex items-center gap-1"
                      >
                        <CheckCircle className="h-3.5 w-3.5" />
                        Approve Question
                      </button>
                    ) : null}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        isOpen={Boolean(confirmAction)}
        testId="interviewer-confirm-dialog"
        title={
          confirmAction?.type === 'END_ROUND'
            ? 'End Technical Coding Round?'
            : confirmAction?.type === 'PUBLISH_QUESTION'
              ? 'Publish Question?'
              : 'Delete Question?'
        }
        message={
          confirmAction?.type === 'END_ROUND' ? (
            'Ending this round will prevent the candidate from accessing or submitting further coding questions. Existing submissions and evaluations will be preserved.'
          ) : confirmAction?.type === 'PUBLISH_QUESTION' ? (
            <>
              Publishing <strong>{confirmAction.title}</strong> will make it available in the candidate workspace and replace the currently published problem.
            </>
          ) : (
            'Are you sure you want to delete this question?'
          )
        }
        confirmLabel={
          confirmAction?.type === 'END_ROUND'
            ? 'End Round'
            : confirmAction?.type === 'PUBLISH_QUESTION'
              ? 'Publish Question'
              : 'Delete'
        }
        cancelLabel="Cancel"
        variant={confirmAction?.type === 'PUBLISH_QUESTION' ? 'primary' : 'danger'}
        theme="light"
        isLoading={isConfirming}
        error={confirmError}
        onConfirm={handleConfirmDialogAction}
        onCancel={() => {
          if (!isConfirming) {
            setConfirmAction(null);
            setConfirmError(null);
          }
        }}
      />
    </div>
  );
};
