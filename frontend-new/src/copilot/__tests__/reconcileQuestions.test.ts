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

  it('Solution 1: freezes pinned snapshot in pinned zone while live question in follow-up column updates with candidate context', () => {
    // 1. Initial state: question is pinned. Both a frozen snapshot and live item exist.
    const initialQuestions: CopilotQuestionItem[] = [
      {
        id: 'pinned_sugg_sess_Q5_0',
        originalId: 'sugg_sess_Q5_0',
        type: 'Follow-up',
        text: 'You mentioned using JWT tokens — how do you handle refresh tokens?', // FROZEN TEXT
        isPinned: true,
        timestamp: 1730000000,
        status: 'provisional',
        version: 1,
      },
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

    // Verify Frozen Pinned Snapshot:
    const pinnedSnapshot = result.find((q) => q.id === 'pinned_sugg_sess_Q5_0');
    expect(pinnedSnapshot).toBeDefined();
    expect(pinnedSnapshot?.text).toBe(
      'You mentioned using JWT tokens — how do you handle refresh tokens?'
    ); // Must remain 100% frozen!
    expect(pinnedSnapshot?.isPinned).toBe(true);

    // Verify Live Question in Follow-up Column:
    const liveFollowUp = result.find((q) => q.id === 'sugg_sess_Q5_0');
    expect(liveFollowUp).toBeDefined();
    expect(liveFollowUp?.text).toBe(
      'How do you handle JWT secret rotation across multiple API gateways?'
    ); // Live card must update!
    expect(liveFollowUp?.status).toBe('final');
    expect(liveFollowUp?.version).toBe(2);
    expect(liveFollowUp?.isPinned).toBe(true); // Retains pinned indicator in column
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
    const liveFollowUps = result.filter(
      (q) => q.type === 'Follow-up' && !q.id.startsWith('pinned_')
    );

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
});
