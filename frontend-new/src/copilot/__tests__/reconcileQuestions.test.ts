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
});
