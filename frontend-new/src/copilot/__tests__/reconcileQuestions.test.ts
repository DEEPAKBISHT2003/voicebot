import { describe, it, expect } from 'vitest';
import {
  reconcileQuestions,
  type CopilotQuestionItem,
  type CopilotAssistance
} from '../hooks/useCopilotAudio';

describe('useCopilotAudio - reconcileQuestions regression tests', () => {
  it('reconciles legacy suggestion with incoming structured suggestion of different ID by text match', () => {
    // 1. Initial state has a legacy suggestion with a client-generated ID and is pinned
    const initialQuestions: CopilotQuestionItem[] = [
      {
        id: 'Follow-up-1730000000-abcde',
        type: 'Follow-up',
        text: 'How do you handle partition rebalancing during peak Kafka traffic?',
        isPinned: true,
        timestamp: 1730000000,
        status: 'provisional',
        version: 1
      }
    ];

    // 2. Incoming structured follow-up from backend with exact same text but canonical backend ID
    const assist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      structured_follow_ups: [
        {
          id: 'sugg_sess_123_Q1_0',
          text: 'How do you handle partition rebalancing during peak Kafka traffic?',
          status: 'final',
          version: 2,
          is_asked: false,
          is_dismissed: false
        }
      ]
    };

    const result = reconcileQuestions(initialQuestions, assist);
    const followUps = result.filter((q) => q.type === 'Follow-up');

    // Assert that the result contains EXACTLY ONE suggestion with the incoming ID
    expect(followUps).toHaveLength(1);
    expect(followUps[0].id).toBe('sugg_sess_123_Q1_0');
    expect(followUps[0].text).toBe('How do you handle partition rebalancing during peak Kafka traffic?');
    expect(followUps[0].status).toBe('final');
    expect(followUps[0].version).toBe(2);

    // Assert that the existing item's pin state was preserved
    expect(followUps[0].isPinned).toBe(true);
  });

  it('preserves pinned items that are not in the structured_follow_ups payload', () => {
    const initialQuestions: CopilotQuestionItem[] = [
      {
        id: 'pinned_old_q',
        type: 'Follow-up',
        text: 'What was your favorite architectural challenge?',
        isPinned: true,
        timestamp: 1730000000,
        status: 'final',
        version: 1
      }
    ];

    const assist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      structured_follow_ups: [
        {
          id: 'sugg_sess_123_Q2_0',
          text: 'Can you describe your experience with Redis cluster failovers?',
          status: 'final',
          version: 1
        }
      ]
    };

    const result = reconcileQuestions(initialQuestions, assist);
    const followUps = result.filter((q) => q.type === 'Follow-up');

    expect(followUps).toHaveLength(2);
    expect(followUps.find((q) => q.id === 'pinned_old_q')?.isPinned).toBe(true);
    expect(followUps.find((q) => q.id === 'sugg_sess_123_Q2_0')?.text).toContain('Redis cluster');
  });
  it('preserves all follow-up questions beyond 6 without slicing or dropping', () => {
    // 8 incoming structured follow-ups
    const incoming = Array.from({ length: 8 }, (_, i) => ({
      id: `sugg_test_Q${i}_0`,
      text: `Follow-up question number ${i + 1}?`,
      status: 'final' as const,
      version: 1,
      is_asked: false,
      is_dismissed: false,
    }));

    const assist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      structured_follow_ups: incoming,
    };

    const result = reconcileQuestions([], assist);
    const followUps = result.filter((q) => q.type === 'Follow-up');

    // All 8 must be present in state (zero dropped)
    expect(followUps).toHaveLength(8);
    expect(followUps.map((q) => q.id)).toEqual(incoming.map((item) => item.id));
  });

  it('preserves isAsked and isDismissed flags when incoming item has false', () => {
    const initialQuestions: CopilotQuestionItem[] = [
      {
        id: 'sugg_sess_123_Q1_0',
        type: 'Follow-up',
        text: 'Can you explain the raft consensus protocol?',
        isPinned: false,
        timestamp: 1730000000,
        status: 'provisional',
        version: 1,
        isAsked: true,
        isDismissed: false,
      },
      {
        id: 'sugg_sess_123_Q1_1',
        type: 'Follow-up',
        text: 'What are the trade-offs of Paxos vs Raft?',
        isPinned: false,
        timestamp: 1730000000,
        status: 'provisional',
        version: 1,
        isAsked: false,
        isDismissed: true,
      },
    ];

    const assist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      structured_follow_ups: [
        {
          id: 'sugg_sess_123_Q1_0',
          text: 'Can you explain the raft consensus protocol in detail?',
          status: 'final',
          version: 2,
          is_asked: false, // incoming false must not overwrite existing true
          is_dismissed: false,
        },
        {
          id: 'sugg_sess_123_Q1_1',
          text: 'What are the trade-offs of Paxos vs Raft?',
          status: 'final',
          version: 2,
          is_asked: false,
          is_dismissed: false, // incoming false must not overwrite existing true
        },
      ],
    };

    const result = reconcileQuestions(initialQuestions, assist);
    const q0 = result.find((q) => q.id === 'sugg_sess_123_Q1_0');
    const q1 = result.find((q) => q.id === 'sugg_sess_123_Q1_1');

    expect(q0?.isAsked).toBe(true);
    expect(q0?.status).toBe('final');
    expect(q0?.version).toBe(2);

    expect(q1?.isDismissed).toBe(true);
    expect(q1?.status).toBe('final');
    expect(q1?.version).toBe(2);
  });

  it('prioritizes dynamic follow-up suggestions before static kickoff suggestions in unpinned list', () => {
    const assist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      structured_follow_ups: [
        {
          id: 'sugg_init_0',
          text: 'Can you tell me about your background?',
          status: 'final',
          version: 1,
        },
        {
          id: 'sugg_init_1',
          text: 'Walk me through a project on your resume.',
          status: 'final',
          version: 1,
        },
        {
          id: 'sugg_sess_turn_1_0',
          text: 'How did you handle deadlock in that distributed transaction?',
          status: 'provisional',
          version: 1,
        },
        {
          id: 'sugg_sess_turn_1_1',
          text: 'Which isolation level was configured on PostgreSQL?',
          status: 'provisional',
          version: 1,
        },
      ],
    };

    const result = reconcileQuestions([], assist);
    const followUps = result.filter((q) => q.type === 'Follow-up');

    expect(followUps).toHaveLength(4);
    // Dynamic questions must be at the top
    expect(followUps[0].id).toBe('sugg_sess_turn_1_0');
    expect(followUps[1].id).toBe('sugg_sess_turn_1_1');
    // Kickoff questions must follow
    expect(followUps[2].id).toBe('sugg_init_0');
    expect(followUps[3].id).toBe('sugg_init_1');
  });

  it('updates live question with candidate context while strictly preserving its pinned state and single-card identity', () => {
    // 1. Initial state: question is pinned. Exactly ONE card exists.
    const initialQuestions: CopilotQuestionItem[] = [
      {
        id: 'sugg_sess_Q5_0',
        type: 'Follow-up',
        text: 'You mentioned using JWT tokens — how do you handle refresh tokens?',
        isPinned: true,
        timestamp: 1730000000,
        status: 'provisional',
        version: 1,
      },
    ];

    // 2. Candidate answers further: backend delivers an updated context-refined version of sugg_sess_Q5_0
    const assist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      structured_follow_ups: [
        {
          id: 'sugg_sess_Q5_0',
          text: 'How do you handle JWT secret rotation across multiple API gateways?', // NEW TEXT
          status: 'final',
          version: 2,
          is_asked: false,
          is_dismissed: false,
        },
      ],
    };

    const result = reconcileQuestions(initialQuestions, assist);

    // Verify exactly ONE item exists (no clone or duplicate pinned_ snapshot created)
    const followUps = result.filter((q) => q.type === 'Follow-up');
    expect(followUps).toHaveLength(1);

    const liveFollowUp = followUps[0];
    expect(liveFollowUp.id).toBe('sugg_sess_Q5_0');
    expect(liveFollowUp.text).toBe(
      'How do you handle JWT secret rotation across multiple API gateways?'
    );
    expect(liveFollowUp.status).toBe('final');
    expect(liveFollowUp.version).toBe(2);
    expect(liveFollowUp.isPinned).toBe(true);

    // Ensure no pinned_ prefixed snapshot exists in the result
    expect(result.some((q) => q.id.startsWith('pinned_'))).toBe(false);
  });

  it('Solution 1: orders most relevant follow-up questions at the top (active provisional -> dynamic final -> kickoff)', () => {
    const assist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      verification_questions: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      structured_follow_ups: [
        {
          id: 'sugg_init_0',
          text: 'Tell me about your experience with .NET Core.',
          status: 'final',
          version: 1,
        },
        {
          id: 'sugg_init_1',
          text: 'What was your main role in your previous company?',
          status: 'final',
          version: 1,
        },
        {
          id: 'sugg_sess_Q5_0',
          text: 'How did you configure DbContext in DI?',
          status: 'final',
          version: 1,
        },
        {
          id: 'sugg_sess_Q5_1',
          text: 'Can you describe the repository pattern you used?',
          status: 'final',
          version: 1,
        },
        {
          id: 'sugg_sess_Q12_0',
          text: 'You mentioned using Moq — what mocks did you create for Web API?',
          status: 'provisional',
          version: 1,
        },
        {
          id: 'sugg_sess_Q12_1',
          text: 'How did you structure your NUnit tests?',
          status: 'provisional',
          version: 1,
        },
      ],
    };

    const result = reconcileQuestions([], assist);
    const liveFollowUps = result.filter((q) => q.type === 'Follow-up');

    expect(liveFollowUps).toHaveLength(6);

    // Active provisional questions MUST be at the very top
    expect(liveFollowUps[0].id).toBe('sugg_sess_Q12_0');
    expect(liveFollowUps[0].status).toBe('provisional');
    expect(liveFollowUps[1].id).toBe('sugg_sess_Q12_1');
    expect(liveFollowUps[1].status).toBe('provisional');

    // Confirmed dynamic follow-ups follow below
    expect(liveFollowUps[2].id).toBe('sugg_sess_Q5_0');
    expect(liveFollowUps[2].status).toBe('final');
    expect(liveFollowUps[3].id).toBe('sugg_sess_Q5_1');
    expect(liveFollowUps[3].status).toBe('final');

    // Baseline kickoff questions are at the bottom
    expect(liveFollowUps[4].id).toBe('sugg_init_0');
    expect(liveFollowUps[5].id).toBe('sugg_init_1');
  });

  describe('Meeting Observer - Pinned Questions & Duplication Prevention Regression Suite', () => {
    const sampleAssist: CopilotAssistance = {
      suggested_follow_up_questions: [],
      suggested_practical_questions: [],
      missing_concepts: [],
      recommended_next_topic: '',
      interview_notes: [],
      current_candidate_understanding: '',
      verification_questions: [
        'On VITAL, which database deadlock issues did you personally diagnose and fix?',
        'For OTAI, which part of the architecture did you design yourself?',
        'You migrated VB6 to VB.NET and WPF—what was your specific implementation role?',
        'How did you use SSIS to load flat files into SQL Server on VITAL?',
        'What was the scale and throughput of the Azure API Management deployment on CC&C?',
      ],
      scenario_questions: [
        'Scenario 1: How would you design a distributed cache invalidation strategy?',
        'Scenario 2: Candidate encounters high contention on PostgreSQL index—how to triage?',
        'Scenario 3: Zero-downtime deployment with database schema migration.',
        'Scenario 4: Designing resilient message retry with exponential backoff on RabbitMQ.',
        'Scenario 5: Handling cross-service distributed tracing across microservices.',
      ],
      structured_follow_ups: [
        {
          id: 'sugg_follow_0',
          text: 'Can you elaborate on your experience with SQL deadlock graphs?',
          status: 'final',
          version: 1,
        },
      ],
    };

    it('Scenario: Initial state has exactly 5 verification and 5 scenario questions with deterministic IDs', () => {
      const result = reconcileQuestions([], sampleAssist);
      const verifs = result.filter((q) => q.type === 'Verification');
      const scenarios = result.filter((q) => q.type === 'Scenario');
      const followUps = result.filter((q) => q.type === 'Follow-up');

      expect(verifs).toHaveLength(5);
      expect(scenarios).toHaveLength(5);
      expect(followUps).toHaveLength(1);
      expect(result).toHaveLength(11);

      expect(verifs.map((q) => q.id)).toEqual([
        'verification-0',
        'verification-1',
        'verification-2',
        'verification-3',
        'verification-4',
      ]);
      expect(scenarios.map((q) => q.id)).toEqual([
        'scenario-0',
        'scenario-1',
        'scenario-2',
        'scenario-3',
        'scenario-4',
      ]);
    });

    it('Scenario: Pinning a Verification question updates isPinned without creating duplicate cards or altering IDs', () => {
      const initial = reconcileQuestions([], sampleAssist);
      expect(initial).toHaveLength(11);

      // Pin Verification question 0
      const pinnedState = initial.map((q) =>
        q.id === 'verification-0' ? { ...q, isPinned: true } : q
      );

      // Total count remains strictly 11
      expect(pinnedState).toHaveLength(11);
      const pinnedVerif = pinnedState.find((q) => q.id === 'verification-0');
      expect(pinnedVerif?.isPinned).toBe(true);
      expect(pinnedVerif?.text).toBe(
        'On VITAL, which database deadlock issues did you personally diagnose and fix?'
      );

      // Exactly one question in total is pinned
      expect(pinnedState.filter((q) => q.isPinned)).toHaveLength(1);
      // Exactly 5 verification questions exist
      expect(pinnedState.filter((q) => q.type === 'Verification')).toHaveLength(5);
    });

    it('Scenario: Pinning a Scenario-Based question updates isPinned without creating duplicate cards', () => {
      const initial = reconcileQuestions([], sampleAssist);
      const pinnedState = initial.map((q) =>
        q.id === 'scenario-2' ? { ...q, isPinned: true } : q
      );

      expect(pinnedState).toHaveLength(11);
      const pinnedScenario = pinnedState.find((q) => q.id === 'scenario-2');
      expect(pinnedScenario?.isPinned).toBe(true);
      expect(pinnedScenario?.text).toContain('Zero-downtime deployment');
      expect(pinnedState.filter((q) => q.type === 'Scenario')).toHaveLength(5);
    });

    it('Scenario: Repeated incoming WebSocket updates PRESERVE pinned state and DO NOT duplicate questions', () => {
      let state = reconcileQuestions([], sampleAssist);
      // Pin two verification questions and one scenario question
      state = state.map((q) => {
        if (q.id === 'verification-0' || q.id === 'verification-3' || q.id === 'scenario-1') {
          return { ...q, isPinned: true };
        }
        return q;
      });

      expect(state).toHaveLength(11);
      expect(state.filter((q) => q.isPinned)).toHaveLength(3);

      // Simulate 10 rapid consecutive WebSocket frames with identical or evolving assistance
      for (let i = 0; i < 10; i++) {
        state = reconcileQuestions(state, sampleAssist);
        expect(state).toHaveLength(11);
        expect(state.filter((q) => q.type === 'Verification')).toHaveLength(5);
        expect(state.filter((q) => q.type === 'Scenario')).toHaveLength(5);
        expect(state.filter((q) => q.type === 'Follow-up')).toHaveLength(1);

        // Verification-0, verification-3, and scenario-1 must remain pinned
        expect(state.find((q) => q.id === 'verification-0')?.isPinned).toBe(true);
        expect(state.find((q) => q.id === 'verification-3')?.isPinned).toBe(true);
        expect(state.find((q) => q.id === 'scenario-1')?.isPinned).toBe(true);

        // Others must remain unpinned
        expect(state.find((q) => q.id === 'verification-1')?.isPinned).toBe(false);
        expect(state.find((q) => q.id === 'scenario-0')?.isPinned).toBe(false);
      }
    });

    it('Scenario: Rapid toggle / repeated pin clicks are idempotent and never accumulate extra items', () => {
      let state = reconcileQuestions([], sampleAssist);
      expect(state).toHaveLength(11);

      const targetId = 'verification-1';

      // Rapidly toggle 5 times
      for (let click = 1; click <= 5; click++) {
        const target = state.find((q) => q.id === targetId)!;
        const nextPinned = !target.isPinned;
        state = state.map((q) => (q.id === targetId ? { ...q, isPinned: nextPinned } : q));

        // After each toggle, total length is always invariant
        expect(state).toHaveLength(11);
        expect(state.filter((q) => q.type === 'Verification')).toHaveLength(5);
        expect(state.find((q) => q.id === targetId)?.isPinned).toBe(click % 2 === 1);
      }
    });

    it('Scenario: Unpinning a question resets isPinned to false while preserving the card and category', () => {
      let state = reconcileQuestions([], sampleAssist);
      // Pin
      state = state.map((q) => (q.id === 'verification-2' ? { ...q, isPinned: true } : q));
      expect(state.find((q) => q.id === 'verification-2')?.isPinned).toBe(true);

      // Unpin
      state = state.map((q) => (q.id === 'verification-2' ? { ...q, isPinned: false } : q));
      expect(state.find((q) => q.id === 'verification-2')?.isPinned).toBe(false);

      // Card is still present in Verification column
      const card = state.find((q) => q.id === 'verification-2');
      expect(card).toBeDefined();
      expect(card?.type).toBe('Verification');
      expect(card?.text).toContain('VB6 to VB.NET');
      expect(state).toHaveLength(11);
    });

    it('Scenario: Page refresh hydrates pinned status from persistedPinnedIds Set', () => {
      const persisted = new Set<string>(['verification-0', 'verification-4', 'scenario-3']);

      // Initial page load starts from empty array []
      const freshLoadedQuestions = reconcileQuestions([], sampleAssist, persisted);

      expect(freshLoadedQuestions).toHaveLength(11);
      expect(freshLoadedQuestions.find((q) => q.id === 'verification-0')?.isPinned).toBe(true);
      expect(freshLoadedQuestions.find((q) => q.id === 'verification-4')?.isPinned).toBe(true);
      expect(freshLoadedQuestions.find((q) => q.id === 'scenario-3')?.isPinned).toBe(true);

      // Other questions remain unpinned
      expect(freshLoadedQuestions.find((q) => q.id === 'verification-1')?.isPinned).toBe(false);
      expect(freshLoadedQuestions.find((q) => q.id === 'scenario-0')?.isPinned).toBe(false);
    });

    it('Scenario: Two distinct questions with identical text remain distinct and both visible', () => {
      const assistWithDuplicateText: CopilotAssistance = {
        ...sampleAssist,
        structured_follow_ups: [
          {
            id: 'sugg_turn_1',
            text: 'How did you handle database deadlocks?',
            status: 'final',
            version: 1,
          },
          {
            id: 'sugg_turn_2',
            text: 'How did you handle database deadlocks?', // Identical text, distinct ID
            status: 'final',
            version: 1,
          },
        ],
      };

      const result = reconcileQuestions([], assistWithDuplicateText);
      const followUps = result.filter((q) => q.type === 'Follow-up');

      expect(followUps).toHaveLength(2);
      expect(followUps[0].id).toBe('sugg_turn_1');
      expect(followUps[1].id).toBe('sugg_turn_2');
      expect(followUps[0].text).toBe(followUps[1].text);
    });
  });
});
