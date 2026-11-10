import { useState, useEffect, useRef } from 'react';
import { getCopilotWebSocketUrl } from '../../api/copilot';

export type CopilotConnectionStatus = 'disconnected' | 'connecting' | 'connected' | 'error';

export interface CopilotEvaluationDetail {
  rating: number;
  comment: string;
}

export interface CopilotEvaluation {
  technical_accuracy?: CopilotEvaluationDetail;
  confidence?: CopilotEvaluationDetail;
  completeness?: CopilotEvaluationDetail;
  practical_knowledge?: CopilotEvaluationDetail;
  communication?: CopilotEvaluationDetail;
  production_experience?: CopilotEvaluationDetail;
  missing_concepts?: string[];
  knowledge_gaps?: string[];
  question_asker?: string;
  answerer?: string;
  is_complete?: boolean;
  follow_up_required?: boolean;
  follow_up_reason?: string;
}

export interface CopilotTranscriptEntry {
  id?: string;
  turn_id?: number;
  sequence_id?: number;
  speaker: string;
  speaker_name?: string;
  speaker_role?: 'candidate' | 'interviewer' | 'unknown' | string;
  text: string;
  timestamp: string;
  evaluation?: CopilotEvaluation;
  source?: string;
  is_final?: boolean;
}

export const getTranscriptEntryKey = (entry: CopilotTranscriptEntry): string => {
  if (entry.id) return String(entry.id);
  if (entry.turn_id !== undefined && entry.turn_id !== null) return `turn-${entry.turn_id}`;
  if (entry.sequence_id !== undefined && entry.sequence_id !== null) return `seq-${entry.sequence_id}`;
  const speakerStr = (entry.speaker || entry.speaker_name || 'spk').trim().toLowerCase();
  const timeStr = (entry.timestamp || 'ts').trim();
  const textSnippet = (entry.text || '').trim().toLowerCase();
  return `fp-${speakerStr}-${timeStr}-${textSnippet}`;
};

export const reconcileTranscript = (
  existing: CopilotTranscriptEntry[],
  serverTranscript: CopilotTranscriptEntry[]
): CopilotTranscriptEntry[] => {
  if (!serverTranscript || !Array.isArray(serverTranscript)) return existing;
  if (serverTranscript.length === 0) return existing;

  const existingMap = new Map<string, CopilotTranscriptEntry>();
  existing.forEach((entry) => {
    existingMap.set(getTranscriptEntryKey(entry), entry);
  });

  const result: CopilotTranscriptEntry[] = [];
  const seenKeys = new Set<string>();

  for (const serverEntry of serverTranscript) {
    const key = getTranscriptEntryKey(serverEntry);
    seenKeys.add(key);
    const prev = existingMap.get(key);
    if (prev) {
      result.push({ ...prev, ...serverEntry });
    } else {
      result.push(serverEntry);
    }
  }

  for (const clientEntry of existing) {
    const key = getTranscriptEntryKey(clientEntry);
    if (!seenKeys.has(key)) {
      result.push(clientEntry);
      seenKeys.add(key);
    }
  }

  // Identity check to avoid redundant state updates and auto-scroll jitter
  if (
    result.length === existing.length &&
    result.every((item, i) => {
      const ex = existing[i];
      return (
        getTranscriptEntryKey(item) === getTranscriptEntryKey(ex) &&
        item.text === ex.text &&
        item.speaker === ex.speaker
      );
    })
  ) {
    return existing;
  }

  return result;
};

export const appendSingleTurn = (
  existing: CopilotTranscriptEntry[],
  singleTurn: CopilotTranscriptEntry
): CopilotTranscriptEntry[] => {
  const turnKey = getTranscriptEntryKey(singleTurn);
  const existingIdx = existing.findIndex((e) => getTranscriptEntryKey(e) === turnKey);

  if (existingIdx !== -1) {
    const updated = [...existing];
    updated[existingIdx] = { ...updated[existingIdx], ...singleTurn };
    return updated;
  } else {
    return [...existing, singleTurn];
  }
};

export const deduplicateTranscript = reconcileTranscript;


export interface CopilotTimelinePhase {
  topic: string;
  summary: string;
  message_count: number;
}

export interface CopilotIntelligence {
  current_topic: string;
  covered_skills: string[];
  remaining_skills: string[];
  resume_projects_covered: string[];
  resume_projects_remaining: string[];
  conversation_timeline: CopilotTimelinePhase[];
  interview_progress: {
    total_skills: number;
    covered_count: number;
    percentage: number;
  };
}

export interface CopilotAssistance {
  initial_suggestions?: string[];
  dynamic_suggestions?: string[];
  structured_follow_ups?: CopilotStructuredFollowUp[];
  scenario_questions?: string[];
  suggested_follow_up_questions: string[];
  suggested_practical_questions: string[];
  missing_concepts: string[];
  verification_questions: string[];
  recommended_next_topic: string;
  interview_notes: string[];
  current_candidate_understanding: string;
}

export interface CopilotStructuredFollowUp {
  id: string;
  text: string;
  status?: 'provisional' | 'final' | 'superseded';
  origin?: string;
  question_id?: any;
  pair_id?: string;
  version?: number;
  is_asked?: boolean;
  is_dismissed?: boolean;
  timestamp?: string;
}

export interface CopilotQuestionItem {
  id: string;
  type: 'Follow-up' | 'Verification' | 'Scenario';
  text: string;
  isPinned: boolean;
  timestamp: number;
  status?: 'provisional' | 'final' | 'superseded';
  version?: number;
  isAsked?: boolean;
  isDismissed?: boolean;
  originalId?: string;
}

export interface PreviousAnswerEvaluation {
  score: number;
  question: string;
  answer: string;
}

export interface InterviewReadinessState {
  state: string;
  interviewReady: boolean;
  readinessConfirmed: boolean;
  botJoined: boolean;
  captionSocketConnected: boolean;
  transcriptProcessorInitialized: boolean;
  firstCaptionReceived: boolean;
  hasProvenTranscript: boolean;
  captionCount: number;
  uniqueSpeakers: string[];
  uniqueSpeakersDetected: number;
  firstCaptionTimestamp: number | null;
  lastCaptionTime: number | null;
}

export const getFollowUpRelevanceScore = (q: CopilotQuestionItem): number => {
  // Static kickoff suggestions have the lowest relevance priority (-1)
  if (q.id.startsWith('sugg_init_')) return -1;
  // Active provisional questions in-flight for candidate's speech have highest priority (100)
  if (q.status === 'provisional') return 100;
  // Dynamic confirmed follow-ups have standard high priority (10)
  return 10;
};

export const reconcileQuestions = (
  prev: CopilotQuestionItem[],
  assist: CopilotAssistance
): CopilotQuestionItem[] => {
      // 1. Preserve frozen pinned snapshot items exactly as they were captured
      const existingPinnedSnapshots = prev.filter((q) => q.id.startsWith('pinned_'));
      // 2. Extract live follow-up questions (excluding frozen pinned snapshots)
      const existingFollowUps = prev.filter((q) => q.type === 'Follow-up' && !q.id.startsWith('pinned_'));

      let reconciledFollowUps: CopilotQuestionItem[] = [];

      // Check if structured_follow_ups are provided by the backend
      if (Array.isArray(assist.structured_follow_ups) && assist.structured_follow_ups.length > 0) {
        const itemMap = new Map<string, CopilotQuestionItem>();
        existingFollowUps.forEach((q) => itemMap.set(q.id, q));

        assist.structured_follow_ups.forEach((s) => {
          if (s.status === 'superseded') return;
          const prevItem = itemMap.get(s.id);
          if (prevItem) {
            itemMap.set(s.id, {
              ...prevItem,
              text: s.text, // Live card updates itself based on candidate answer context!
              status: s.status || 'final',
              version: s.version ?? prevItem.version ?? 1,
              isAsked: prevItem.isAsked || Boolean(s.is_asked),
              isDismissed: prevItem.isDismissed || Boolean(s.is_dismissed),
              isPinned: prevItem.isPinned,
            });
          } else {
            // Also check by text match in case it was created via legacy list earlier
            const textMatch = existingFollowUps.find(
              (ef) => ef.text.trim().toLowerCase() === s.text.trim().toLowerCase()
            );
            if (textMatch) {
              itemMap.delete(textMatch.id);
              itemMap.set(s.id, {
                ...textMatch,
                id: s.id,
                text: s.text,
                status: s.status || 'final',
                version: s.version ?? textMatch.version ?? 1,
                isAsked: textMatch.isAsked || Boolean(s.is_asked),
                isDismissed: textMatch.isDismissed || Boolean(s.is_dismissed),
                isPinned: textMatch.isPinned,
              });
              // Link any existing frozen snapshot to the new canonical ID
              const snap = existingPinnedSnapshots.find(
                (p) => p.id === `pinned_${textMatch.id}` || p.originalId === textMatch.id
              );
              if (snap) {
                snap.originalId = s.id;
              }
            } else {
              itemMap.set(s.id, {
                id: s.id,
                type: 'Follow-up',
                text: s.text,
                isPinned: false,
                timestamp: Date.now(),
                status: s.status || 'final',
                version: s.version ?? 1,
                isAsked: Boolean(s.is_asked),
                isDismissed: Boolean(s.is_dismissed),
              });
            }
          }
        });

        const orderedList: CopilotQuestionItem[] = [];
        const addedIds = new Set<string>();
        const addedTexts = new Set<string>();

        // Add all live follow-up questions from structured_follow_ups in payload order
        assist.structured_follow_ups.forEach((s) => {
          if (s.status === 'superseded') return;
          const it = itemMap.get(s.id);
          if (it && !addedIds.has(it.id)) {
            orderedList.push(it);
            addedIds.add(it.id);
            addedTexts.add(it.text.trim().toLowerCase());
          }
        });

        // Add any previously existing live follow-ups that were not in incoming payload and not matched by text
        existingFollowUps.forEach((ef) => {
          const efKey = ef.text.trim().toLowerCase();
          if (!addedIds.has(ef.id) && !addedTexts.has(efKey)) {
            orderedList.push(ef);
            addedIds.add(ef.id);
            addedTexts.add(efKey);
          }
        });

        // Relevance ordering in the Follow-up Questions column:
        // 1. Active provisional questions in-flight for candidate speech at the VERY TOP
        // 2. Dynamic confirmed follow-up questions from candidate answers
        // 3. Static kickoff questions (baseline starter questions) at the bottom
        const provisional = orderedList.filter(
          (q) => q.status === 'provisional' && !q.id.startsWith('sugg_init_')
        );
        const dynamicFinal = orderedList.filter(
          (q) => q.status !== 'provisional' && !q.id.startsWith('sugg_init_')
        );
        const kickoff = orderedList.filter((q) => q.id.startsWith('sugg_init_'));

        reconciledFollowUps = [...provisional, ...dynamicFinal, ...kickoff];
      } else {
        // Fallback to legacy string array processing
        const existingFollowUpTexts = new Set(
          existingFollowUps.map((q) => q.text.trim().toLowerCase())
        );
        const newFollowUps: CopilotQuestionItem[] = [];

        const addFollowUps = (list: string[] | undefined) => {
          if (!Array.isArray(list)) return;
          list.forEach((text) => {
            const trimmed = text.trim();
            if (trimmed && !existingFollowUpTexts.has(trimmed.toLowerCase())) {
              existingFollowUpTexts.add(trimmed.toLowerCase());
              newFollowUps.push({
                id: `Follow-up-${Date.now()}-${Math.random().toString(36).substr(2, 5)}`,
                type: 'Follow-up',
                text: trimmed,
                isPinned: false,
                timestamp: Date.now(),
                status: 'final',
                version: 1
              });
            }
          });
        };

        addFollowUps(assist.dynamic_suggestions);
        addFollowUps(assist.suggested_follow_up_questions);
        addFollowUps(assist.initial_suggestions);

        const combinedList = [...existingFollowUps, ...newFollowUps];
        const provisional = combinedList.filter(
          (q) => q.status === 'provisional' && !q.id.startsWith('sugg_init_')
        );
        const dynamicFinal = combinedList.filter(
          (q) => q.status !== 'provisional' && !q.id.startsWith('sugg_init_')
        );
        const kickoff = combinedList.filter((q) => q.id.startsWith('sugg_init_'));
        reconciledFollowUps = [...provisional, ...dynamicFinal, ...kickoff];
      }

      const currentFollowUps = reconciledFollowUps;

      // 2. Verification questions (STATIC - exactly 5, locked once established)
      const existingVerifications = prev.filter((q) => q.type === 'Verification');
      let finalVerifications = existingVerifications;

      if (existingVerifications.length !== 5 && Array.isArray(assist.verification_questions)) {
        const validVerifs = assist.verification_questions
          .map((t) => (typeof t === 'string' ? t.trim() : ''))
          .filter(Boolean);
        if (validVerifs.length === 5) {
          const pinnedMap = new Map(existingVerifications.map((q) => [q.text.toLowerCase(), q.isPinned]));
          finalVerifications = validVerifs.map((text, idx) => ({
            id: existingVerifications[idx]?.id || `Verification-${idx}-${Date.now()}`,
            type: 'Verification' as const,
            text,
            isPinned: pinnedMap.get(text.toLowerCase()) || false,
            timestamp: existingVerifications[idx]?.timestamp || Date.now()
          }));
        }
      }

      // 3. Scenario questions (STATIC - exactly 5, locked once established)
      const existingScenarios = prev.filter((q) => q.type === 'Scenario');
      let finalScenarios = existingScenarios;

      const rawScenarios = assist.scenario_questions || assist.suggested_practical_questions;
      if (existingScenarios.length !== 5 && Array.isArray(rawScenarios)) {
        const validScenarios = rawScenarios
          .map((t) => (typeof t === 'string' ? t.trim() : ''))
          .filter(Boolean);
        if (validScenarios.length === 5) {
          const pinnedMap = new Map(existingScenarios.map((q) => [q.text.toLowerCase(), q.isPinned]));
          finalScenarios = validScenarios.map((text, idx) => ({
            id: existingScenarios[idx]?.id || `Scenario-${idx}-${Date.now()}`,
            type: 'Scenario' as const,
            text,
            isPinned: pinnedMap.get(text.toLowerCase()) || false,
            timestamp: existingScenarios[idx]?.timestamp || Date.now()
          }));
        }
      }

      // Preserve all frozen pinned snapshots + live follow-ups + verifications + scenarios.
      // Also retain any legacy pinned item from prev that did not have pinned_ prefix and was not matched.
      const legacyPinned = prev.filter(
        (q) =>
          q.isPinned &&
          !q.id.startsWith('pinned_') &&
          !currentFollowUps.some(
            (r) => r.id === q.id || r.text.trim().toLowerCase() === q.text.trim().toLowerCase()
          )
      );

      const combined = [
        ...existingPinnedSnapshots,
        ...legacyPinned,
        ...currentFollowUps,
        ...finalVerifications,
        ...finalScenarios,
      ];
      // Quick identity check
      if (
        combined.length === prev.length &&
        combined.every(
          (item, i) =>
            item.id === prev[i].id &&
            item.text === prev[i].text &&
            item.status === prev[i].status &&
            item.isPinned === prev[i].isPinned &&
            item.isAsked === prev[i].isAsked &&
            item.isDismissed === prev[i].isDismissed &&
            item.version === prev[i].version
        )
      ) {
        return prev;
      }

      return combined;
};

export const useCopilotAudio = (sessionId: string | null) => {
  const [status, setStatus] = useState<CopilotConnectionStatus>('disconnected');
  const [error, setError] = useState<string | null>(null);
  
  // Real-time Copilot analytics & recommendations state
  const [transcript, setTranscript] = useState<CopilotTranscriptEntry[]>([]);
  const [intelligence, setIntelligence] = useState<CopilotIntelligence>({
    current_topic: '',
    covered_skills: [],
    remaining_skills: [],
    resume_projects_covered: [],
    resume_projects_remaining: [],
    conversation_timeline: [],
    interview_progress: { total_skills: 0, covered_count: 0, percentage: 0 }
  });
  const [assistance, setAssistance] = useState<CopilotAssistance>({
    initial_suggestions: [],
    dynamic_suggestions: [],
    scenario_questions: [],
    suggested_follow_up_questions: [],
    suggested_practical_questions: [],
    missing_concepts: [],
    verification_questions: [],
    recommended_next_topic: '',
    interview_notes: [],
    current_candidate_understanding: ''
  });

  // Cumulative questions state with pinning support
  const [questions, setQuestions] = useState<CopilotQuestionItem[]>([]);

  // Phase 2W: Single live previous-answer accuracy score (0-100) and evaluation details
  const [previousAnswerAccuracy, setPreviousAnswerAccuracy] = useState<number | null>(null);
  const [previousAnswer, setPreviousAnswer] = useState<PreviousAnswerEvaluation | null>(null);

  // Phase 5: Dedicated backend report readiness, lifecycle state, and error tracking
  const [reportReady, setReportReady] = useState<boolean>(false);
  const [reportStatus, setReportStatus] = useState<string>('idle');
  const [sessionState, setSessionState] = useState<string>('DISCONNECTED');
  const [reportError, setReportError] = useState<string | null>(null);

  // Interview Readiness System: startup activation checklist & live caption status
  const [readiness, setReadiness] = useState<InterviewReadinessState>({
    state: 'BOT_JOINING',
    interviewReady: false,
    readinessConfirmed: false,
    botJoined: false,
    captionSocketConnected: false,
    transcriptProcessorInitialized: false,
    firstCaptionReceived: false,
    hasProvenTranscript: false,
    captionCount: 0,
    uniqueSpeakers: [],
    uniqueSpeakersDetected: 0,
    firstCaptionTimestamp: null,
    lastCaptionTime: null,
  });

  const togglePinQuestion = (id: string) => {
    setQuestions((prev) => {
      // Case 1: Unpinning a frozen card directly from the Pinned Questions zone
      if (id.startsWith('pinned_')) {
        const snapshot = prev.find((q) => q.id === id);
        const originalId = snapshot?.originalId || id.slice('pinned_'.length);
        return prev
          .filter((q) => q.id !== id)
          .map((q) => (q.id === originalId ? { ...q, isPinned: false } : q));
      }

      // Case 2: Toggling pin on a live card in Column 1, Column 2, or Column 3
      const target = prev.find((q) => q.id === id);
      if (!target) return prev;

      const pinnedId = `pinned_${id}`;
      const isAlreadyPinned = prev.some((q) => q.id === pinnedId) || target.isPinned;

      if (isAlreadyPinned) {
        // Unpin: remove frozen snapshot from Pinned zone and set live card isPinned to false
        return prev
          .filter((q) => q.id !== pinnedId && q.id !== `pinned_${target.originalId || id}`)
          .map((q) => (q.id === id ? { ...q, isPinned: false } : q));
      } else {
        // Pin: capture an immutable frozen snapshot in the Pinned zone,
        // while allowing the live card in the column to continue updating.
        const frozenSnapshot: CopilotQuestionItem = {
          id: pinnedId,
          originalId: target.id,
          type: target.type,
          text: target.text, // FROZEN snapshot at this exact moment
          isPinned: true,
          timestamp: Date.now(),
          status: target.status,
          version: target.version,
          isAsked: target.isAsked,
          isDismissed: target.isDismissed,
        };
        return [
          frozenSnapshot,
          ...prev.map((q) => (q.id === id ? { ...q, isPinned: true } : q)),
        ];
      }
    });
  };

  const processIncomingQuestions = (assist: CopilotAssistance) => {
    setQuestions((prev) => reconcileQuestions(prev, assist));
  };

  const socketRef = useRef<WebSocket | null>(null);
  const shouldReconnectRef = useRef<boolean>(false);
  const reconnectTimeoutRef = useRef<any>(null);

  const updateState = (data: any) => {
    if (!data) return;
    if (data.transcript && Array.isArray(data.transcript)) {
      setTranscript((prev) => reconcileTranscript(prev, data.transcript));
    }
    if (data.intelligence) {
      try {
        const parsedIntel = typeof data.intelligence === 'string'
          ? JSON.parse(data.intelligence.replace(/```json/g, '').replace(/```/g, '').trim())
          : data.intelligence;
        setIntelligence(parsedIntel);
      } catch (intelErr) {
        console.warn('[CopilotWS] Error parsing intelligence JSON:', intelErr);
        setIntelligence(data.intelligence);
      }
    }
    if (data.assistance) {
      try {
        const parsedAssist: CopilotAssistance = typeof data.assistance === 'string'
          ? JSON.parse(data.assistance.replace(/```json/g, '').replace(/```/g, '').trim())
          : data.assistance;
        setAssistance(parsedAssist);
        processIncomingQuestions(parsedAssist);
      } catch (assistErr) {
        console.warn('[CopilotWS] Error parsing assistance JSON:', assistErr);
        setAssistance(data.assistance);
      }
    } else if (
      (data.dynamic_suggestions && Array.isArray(data.dynamic_suggestions)) ||
      (data.scenario_questions && Array.isArray(data.scenario_questions)) ||
      (data.verification_questions && Array.isArray(data.verification_questions))
    ) {
      processIncomingQuestions({
        dynamic_suggestions: data.dynamic_suggestions,
        scenario_questions: data.scenario_questions,
        verification_questions: data.verification_questions,
      } as any);
    }

    // Phase 2W: Hydrate latest previous answer accuracy if available from confirmed_qa_pairs
    if (data.confirmed_qa_pairs && Array.isArray(data.confirmed_qa_pairs)) {
      for (let i = data.confirmed_qa_pairs.length - 1; i >= 0; i--) {
        const qa = data.confirmed_qa_pairs[i];
        const score = qa?.accuracy_score;
        if (typeof score === 'number' && score >= 0) {
          setPreviousAnswerAccuracy(score);
          setPreviousAnswer({
            score,
            question: qa.question || '',
            answer: qa.answer || ''
          });
          break;
        }
      }
    } else if (typeof data.previous_answer_accuracy === 'number') {
      setPreviousAnswerAccuracy(data.previous_answer_accuracy);
      setPreviousAnswer({
        score: data.previous_answer_accuracy,
        question: data.question || '',
        answer: data.answer || ''
      });
    }

    if (typeof data.report_ready === 'boolean') {
      setReportReady(data.report_ready);
    }
    if (data.report_status) {
      setReportStatus(data.report_status);
    }
    if (data.session_state) {
      setSessionState(data.session_state);
    }
    if (data.report_error !== undefined) {
      setReportError(data.report_error);
    }

    // Interview Readiness System update
    if (data.readiness || typeof data.interview_ready === 'boolean' || typeof data.readiness_confirmed === 'boolean' || data.readiness_state) {
      const r = data.readiness || {};
      const isConfirmed = Boolean(r.readiness_confirmed ?? data.readiness_confirmed ?? false);
      const isReady = Boolean(r.interview_ready ?? data.interview_ready ?? isConfirmed);
      const bJoined = Boolean(r.bot_joined ?? data.bot_joined ?? false);
      const capConn = Boolean(r.caption_socket_connected ?? data.caption_socket_connected ?? false);
      const procInit = Boolean(r.transcript_processor_initialized ?? data.transcript_processor_initialized ?? false);
      const firstCap = Boolean(r.first_caption_received ?? data.first_caption_received ?? false);
      const hasProven = Boolean(r.has_proven_transcript ?? data.has_proven_transcript ?? false);
      const st = r.state || data.readiness_state || (isReady ? 'INTERVIEW_READY' : firstCap ? 'CAPTIONS_FLOWING' : 'BOT_JOINING');
      const capCount = typeof r.caption_count === 'number' ? r.caption_count : (typeof data.caption_count === 'number' ? data.caption_count : 0);
      const spkList = Array.isArray(r.unique_speakers) ? r.unique_speakers : [];
      const spkCount = typeof r.unique_speakers_detected === 'number' ? r.unique_speakers_detected : (typeof data.unique_speakers_detected === 'number' ? data.unique_speakers_detected : spkList.length);
      const firstCapTs = r.first_caption_timestamp ? Number(r.first_caption_timestamp) * 1000 : (typeof data.first_caption_timestamp === 'number' ? data.first_caption_timestamp * 1000 : null);
      const lastCap = r.last_caption_time ? Number(r.last_caption_time) * 1000 : (firstCap ? Date.now() : null);

      setReadiness((prev) => {
        const mergedSpeakers = Array.from(new Set([...prev.uniqueSpeakers, ...spkList]));
        const mergedCount = Math.max(prev.captionCount, capCount);
        return {
          state: st,
          interviewReady: isReady,
          readinessConfirmed: isConfirmed,
          botJoined: prev.botJoined || bJoined,
          captionSocketConnected: prev.captionSocketConnected || capConn,
          transcriptProcessorInitialized: prev.transcriptProcessorInitialized || procInit,
          firstCaptionReceived: prev.firstCaptionReceived || firstCap,
          hasProvenTranscript: prev.hasProvenTranscript || hasProven,
          captionCount: mergedCount,
          uniqueSpeakers: mergedSpeakers,
          uniqueSpeakersDetected: Math.max(prev.uniqueSpeakersDetected, spkCount, mergedSpeakers.length),
          firstCaptionTimestamp: prev.firstCaptionTimestamp || firstCapTs,
          lastCaptionTime: lastCap || prev.lastCaptionTime,
        };
      });
    }
  };

  const startConnection = async () => {
    if (!sessionId) return;
    shouldReconnectRef.current = true;
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current);
      reconnectTimeoutRef.current = null;
    }
    setStatus('connecting');
    setError(null);

    try {
      const wsUrl = getCopilotWebSocketUrl(sessionId);
      const ws = new WebSocket(wsUrl);
      socketRef.current = ws;

      ws.onopen = () => {
        console.log('[CopilotWS] Connected to copilot session stream');
        setStatus('connected');
        setError(null);
      };

      ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          if (data.type === 'copilot_update') {
            console.log('[CopilotWS] Received structured state update:', data);
            updateState(data);
          } else if (data.type === 'transcript') {
            console.log('[CopilotWS] Received single transcript turn:', data);
            const singleTurn: CopilotTranscriptEntry = {
              id: data.id,
              turn_id: data.turn_id,
              sequence_id: data.sequence_id,
              speaker: data.speaker_name || data.speaker || 'Unknown',
              speaker_name: data.speaker_name || data.speaker,
              speaker_role: data.speaker_role,
              text: data.text || '',
              timestamp: data.timestamp || new Date().toISOString(),
              source: data.source || 'teams_native',
              is_final: data.is_final !== undefined ? data.is_final : true,
            };
            setTranscript((prev) => appendSingleTurn(prev, singleTurn));
            const incomingSpeaker = (singleTurn.speaker || singleTurn.speaker_name || '').trim();
            setReadiness((prev) => {
              const newSpeakers = incomingSpeaker && incomingSpeaker.toLowerCase() !== 'unknown' && !prev.uniqueSpeakers.includes(incomingSpeaker)
                ? [...prev.uniqueSpeakers, incomingSpeaker]
                : prev.uniqueSpeakers;
              const newCount = prev.captionCount + 1;
              return {
                ...prev,
                hasProvenTranscript: true,
                firstCaptionReceived: true,
                captionCount: newCount,
                uniqueSpeakers: newSpeakers,
                uniqueSpeakersDetected: Math.max(prev.uniqueSpeakersDetected, newSpeakers.length),
                firstCaptionTimestamp: prev.firstCaptionTimestamp || Date.now(),
                lastCaptionTime: Date.now(),
              };
            });
          } else if (data.type === 'qa_evaluated') {
            console.log('[CopilotWS] Received qa_evaluated event:', data);
            if (typeof data.accuracy_score === 'number') {
              setPreviousAnswerAccuracy(data.accuracy_score);
              setPreviousAnswer({
                score: data.accuracy_score,
                question: data.question || '',
                answer: data.answer || ''
              });
            }
          }
        } catch (err) {
          console.error('[CopilotWS] Failed to parse message frame:', err);
        }
      };

      ws.onerror = (e) => {
        console.error('[CopilotWS] Connection error:', e);
        setError('Failed to connect to Copilot WebSocket.');
        setStatus('error');
      };

      ws.onclose = () => {
        console.log('[CopilotWS] Connection closed');
        if (shouldReconnectRef.current) {
          setStatus('connecting');
          reconnectTimeoutRef.current = setTimeout(() => {
            if (shouldReconnectRef.current) {
              console.log('[CopilotWS] Attempting WebSocket reconnect...');
              startConnection();
            }
          }, 2000);
        } else {
          setStatus((prev) => (prev === 'error' ? 'error' : 'disconnected'));
        }
      };
    } catch (err: any) {
      console.error('[CopilotWS] Setup error:', err);
      setError(err.message || 'Setup error');
      setStatus('error');
    }
  };

  const stopConnection = () => {
    shouldReconnectRef.current = false;
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current);
      reconnectTimeoutRef.current = null;
    }
    if (socketRef.current) {
      const state = socketRef.current.readyState;
      if (state === WebSocket.OPEN || state === WebSocket.CONNECTING) {
        socketRef.current.close();
      }
      socketRef.current = null;
    }
    setStatus('disconnected');
  };

  // Helper to send manually input/transcribed statements to backend session engine
  const sendMessage = (speaker: string, text: string) => {
    if (socketRef.current && socketRef.current.readyState === WebSocket.OPEN) {
      const payload = JSON.stringify({ speaker, text });
      socketRef.current.send(payload);
      console.log('[CopilotWS] Sent message to session engine:', payload);
    } else {
      console.warn('[CopilotWS] Cannot send message, WebSocket is not open.');
    }
  };

  // Reset all session-scoped state when navigating between different sessions
  useEffect(() => {
    stopConnection();
    setQuestions([]);
    setTranscript([]);
    setIntelligence({
      current_topic: '',
      covered_skills: [],
      remaining_skills: [],
      resume_projects_covered: [],
      resume_projects_remaining: [],
      conversation_timeline: [],
      interview_progress: { total_skills: 0, covered_count: 0, percentage: 0 }
    });
    setAssistance({
      initial_suggestions: [],
      dynamic_suggestions: [],
      scenario_questions: [],
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: ''
    });
    setPreviousAnswer(null);
    setPreviousAnswerAccuracy(null);
    setReportReady(false);
    setReportStatus('idle');
    setSessionState('DISCONNECTED');
    setReportError(null);
    setReadiness({
      state: 'BOT_JOINING',
      interviewReady: false,
      readinessConfirmed: false,
      botJoined: false,
      captionSocketConnected: false,
      transcriptProcessorInitialized: false,
      firstCaptionReceived: false,
      hasProvenTranscript: false,
      captionCount: 0,
      uniqueSpeakers: [],
      uniqueSpeakersDetected: 0,
      firstCaptionTimestamp: null,
      lastCaptionTime: null,
    });
  }, [sessionId]);

  useEffect(() => {
    return () => {
      stopConnection();
    };
  }, []);

  return {
    status,
    error,
    transcript,
    intelligence,
    assistance,
    questions,
    previousAnswer,
    previousAnswerAccuracy,
    togglePinQuestion,
    startConnection,
    stopConnection,
    sendMessage,
    updateState,
    reportReady,
    setReportReady,
    reportStatus,
    setReportStatus,
    sessionState,
    setSessionState,
    reportError,
    setReportError,
    readiness,
    setReadiness,
  };
};
