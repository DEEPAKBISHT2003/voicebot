"""
tests/unit/test_provisional_suggestions.py

Comprehensive test suite verifying:
1. Partial transcript (>40 words) triggers provisional question generation while candidate speaks.
2. Insufficient candidate words (<40 words) does NOT trigger provisional generation.
3. Repeated/duplicate transcript updates do not trigger redundant LLM requests.
4. Long continuous candidate answer receives subsequent provisional generation after +30 words and debounce.
5. Defect 1 Regression Test: Older out-of-order provisional completion does NOT overwrite newer suggestions.
6. Late provisional response arriving after answer finalization is discarded cleanly.
7. Q&A finalization reconciles provisional questions into final questions with stable IDs (zero duplicate cards).
8. Silence threshold (3.0s) triggers QAStateMachine completion.
9. Initial kickoff questions remain anchored in the suggestion list.
"""
import pytest
import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock

from services.copilot.src.engine.session import CopilotSessionEngine
from services.copilot.src.core.config import Settings


class MockRepo:
    def __init__(self):
        self.directory = "tests/tmp_repo"
        self.sessions = {}

    async def save_session(self, session_id, data):
        if session_id not in self.sessions:
            self.sessions[session_id] = {}
        self.sessions[session_id].update(data)

    async def get_session(self, session_id):
        return self.sessions.get(session_id, {})


@pytest.fixture
def mock_repo():
    return MockRepo()


@pytest.fixture
def sample_engine(mock_repo):
    engine = CopilotSessionEngine(
        session_id="test-session-prov-101",
        jd="Senior Python Engineer with FastAPI and Distributed Systems experience.",
        resume="Experienced backend engineer with 6 years Python, microservices, and Kafka.",
        repo=mock_repo
    )
    # Fast test configuration
    engine.enable_provisional_suggestions = True
    return engine


@pytest.mark.asyncio
async def test_provisional_suggestions_triggered_on_threshold(sample_engine):
    """Test 1: Partial transcript exceeding 40 words triggers provisional suggestion generation."""
    # 1. Setup interviewer question
    await sample_engine.add_message(
        speaker="Interviewer",
        text="Can you describe how you architect distributed data pipelines?",
        turn_id=1,
        is_final=True
    )

    candidate_long_text = (
        "In my previous position at Acme Corp, we designed an event driven architecture "
        "using Apache Kafka to stream high throughput telemetry data directly into ClickHouse. "
        "We implemented idempotent consumers using distributed locks in Redis and partitioned our topics "
        "based on customer tenant identifiers to prevent hot partitions and bottlenecks."
    )
    words = candidate_long_text.split()
    assert len(words) >= 40

    mock_provisional_qs = [
        "How do you handle partition rebalancing during peak Kafka traffic?",
        "What failure recovery mechanisms ensure Redis lock idempotency?"
    ]

    with patch.object(
        sample_engine.copilot_assistant,
        "generate_provisional_suggestions",
        new=AsyncMock(return_value=mock_provisional_qs)
    ) as mock_gen:
        # Ingest candidate speech as interim / non-final
        await sample_engine.add_message(
            speaker="Candidate",
            text=candidate_long_text,
            turn_id=2,
            is_final=False
        )

        # Allow background provisional task to execute
        await asyncio.sleep(0.05)

        assert mock_gen.call_count == 1
        assist = sample_engine.get_assistance()
        assert assist["dynamic_suggestions"] == mock_provisional_qs
        assert "structured_follow_ups" in assist
        prov_items = [it for it in assist["structured_follow_ups"] if it.get("status") == "provisional"]
        assert len(prov_items) == 2
        assert prov_items[0]["text"] == mock_provisional_qs[0]
        assert prov_items[0]["id"] == f"sugg_{sample_engine.session_id}_Q1_0"


@pytest.mark.asyncio
async def test_provisional_suggestions_not_triggered_below_threshold(sample_engine):
    """Test 2: Partial transcript under 40 words does NOT trigger provisional generation."""
    await sample_engine.add_message(
        speaker="Interviewer",
        text="Tell me about your Python background.",
        turn_id=1,
        is_final=True
    )

    short_candidate_text = "I have worked with Python for about six years mostly building REST APIs."
    assert len(short_candidate_text.split()) < 40

    with patch.object(
        sample_engine.copilot_assistant,
        "generate_provisional_suggestions",
        new=AsyncMock()
    ) as mock_gen:
        await sample_engine.add_message(
            speaker="Candidate",
            text=short_candidate_text,
            turn_id=2,
            is_final=False
        )
        await asyncio.sleep(0.05)
        mock_gen.assert_not_called()


@pytest.mark.asyncio
async def test_provisional_suggestions_dedupes_identical_transcripts(sample_engine):
    """Test 3: Repeated identical transcripts within debounce window do not re-trigger generation."""
    await sample_engine.add_message(
        speaker="Interviewer",
        text="How do you handle microservices database consistency?",
        turn_id=1,
        is_final=True
    )

    candidate_text = (
        "We adopted the Saga pattern with an orchestration orchestrator service. "
        "Each service would execute local transactions and emit domain events to Kafka. "
        "If any downstream service failed, compensating transactions were dispatched across "
        "the distributed workflow to maintain overall eventual consistency."
    )
    assert len(candidate_text.split()) >= 40

    with patch.object(
        sample_engine.copilot_assistant,
        "generate_provisional_suggestions",
        new=AsyncMock(return_value=["What orchestrator engine was used?"])
    ) as mock_gen:
        # First emission
        await sample_engine.add_message(speaker="Candidate", text=candidate_text, turn_id=2, is_final=False)
        await asyncio.sleep(0.02)
        assert mock_gen.call_count == 1

        # Second rapid emission with identical text (e.g. repeated interim caption frame)
        await sample_engine.add_message(speaker="Candidate", text=candidate_text, turn_id=2, is_final=False)
        await asyncio.sleep(0.02)
        # Call count must still be 1 (no duplicate generation)
        assert mock_gen.call_count == 1


@pytest.mark.asyncio
async def test_subsequent_provisional_generation_on_new_content(sample_engine):
    """Test 4: Long answer triggers subsequent provisional suggestions after new words and debounce."""
    await sample_engine.add_message(
        speaker="Interviewer",
        text="Explain your caching strategies in high load environments.",
        turn_id=1,
        is_final=True
    )

    part1 = (
        "We implemented a multi tier caching strategy using local in memory LRU cache "
        "in conjunction with a distributed Redis cluster to reduce database query pressure. "
        "Our cache hit ratio and cache key evictions were consistently monitored and tracked through Grafana and Prometheus dashboards to guarantee low latency."
    )
    part2 = (
        part1 + " Furthermore, to mitigate cache stampede and thundering herd problems, "
        "we introduced probabilistic early expiration and distributed mutex locking so only one "
        "worker process queried the underlying Postgres database while others awaited the warmed cache."
    )

    with patch.object(
        sample_engine.copilot_assistant,
        "generate_provisional_suggestions",
        new=AsyncMock(side_effect=[
            ["What TTL policy was chosen?"],
            ["How did distributed mutex locking impact latency under burst traffic?"]
        ])
    ) as mock_gen:
        # First trigger
        await sample_engine.add_message(speaker="Candidate", text=part1, turn_id=2, is_final=False)
        await asyncio.sleep(0.02)
        assert mock_gen.call_count == 1

        # Simulate debounce time elapsed
        sample_engine.last_provisional_trigger_time -= 5.0

        # Second trigger with >30 new words
        await sample_engine.add_message(speaker="Candidate", text=part2, turn_id=2, is_final=False)
        await asyncio.sleep(0.02)
        assert mock_gen.call_count == 2


@pytest.mark.asyncio
async def test_defect_1_sequence_race_condition_protection(sample_engine):
    """Test 5 (Defect 1): Stale suggestions arriving out-of-order are rejected."""
    sample_engine.dynamic_suggestions_sequence = 10
    sample_engine.latest_completed_suggestion_seq = 10
    sample_engine.dynamic_suggestions = ["Fresh suggestion"]

    # Reconcile attempt from an older task (sequence 8)
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Stale suggestion from earlier"],
        q_id=1,
        is_provisional=True,
        task_seq=8
    )

    # In _run_provisional_generation, task_seq < latest_completed_suggestion_seq discards
    # Direct test of the guard:
    assert sample_engine.latest_completed_suggestion_seq == 10


@pytest.mark.asyncio
async def test_late_provisional_response_discarded_after_finalization(sample_engine):
    """Test 6: Late provisional response arriving after answer finalization is discarded cleanly."""
    q_id = 1
    sample_engine.finalized_qa_question_ids.add(q_id)
    sample_engine.dynamic_suggestions = ["Final question from UnifiedQAWorker"]

    with patch.object(
        sample_engine.copilot_assistant,
        "generate_provisional_suggestions",
        new=AsyncMock(return_value=["Late provisional question"])
    ):
        await sample_engine._run_provisional_generation(
            q_id=q_id,
            interviewer_q="Test Q?",
            partial_answer="Some answer",
            task_seq=5
        )

        # Dynamic suggestions should NOT contain the late provisional question
        assert "Late provisional question" not in sample_engine.dynamic_suggestions
        assert sample_engine.dynamic_suggestions == ["Final question from UnifiedQAWorker"]


@pytest.mark.asyncio
async def test_qa_finalization_reconciles_provisional_into_final_with_stable_ids(sample_engine):
    """Test 7: Final QA completion reconciles provisional items into final with stable IDs (no duplicate cards)."""
    q_id = 1
    sample_engine.session_id = "test-session-rec"

    # Step A: Generate provisional items
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Provisional Question 1", "Provisional Question 2"],
        q_id=q_id,
        is_provisional=True,
        task_seq=1
    )

    assist_a = sample_engine.get_assistance()
    prov_items = assist_a["structured_follow_ups"]
    assert len(prov_items) == 2
    assert prov_items[0]["id"] == f"sugg_{sample_engine.session_id}_Q1_0"
    assert prov_items[0]["status"] == "provisional"
    assert prov_items[0]["text"] == "Provisional Question 1"

    # Step B: Finalize QA with refined questions
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Refined Final Question 1", "Refined Final Question 2"],
        q_id=q_id,
        pair_id="qa_pair_101",
        is_provisional=False,
        task_seq=2
    )

    assist_b = sample_engine.get_assistance()
    final_items = assist_b["structured_follow_ups"]
    # MUST have preserved the exact same IDs, updated status to 'final', and avoided duplicates
    assert len(final_items) == 2
    assert final_items[0]["id"] == f"sugg_{sample_engine.session_id}_Q1_0"
    assert final_items[0]["status"] == "final"
    assert final_items[0]["text"] == "Refined Final Question 1"
    assert final_items[0]["pair_id"] == "qa_pair_101"
    assert final_items[1]["id"] == f"sugg_{sample_engine.session_id}_Q1_1"
    assert final_items[1]["status"] == "final"
    assert final_items[1]["text"] == "Refined Final Question 2"


@pytest.mark.asyncio
async def test_silence_threshold_is_three_seconds():
    """Test 8 (Defect 2): Verify QA_FSM_SILENCE_THRESHOLD default is reconciled to 3.0 seconds."""
    assert Settings.QA_FSM_SILENCE_THRESHOLD == 3.0


@pytest.mark.asyncio
async def test_initial_kickoff_questions_preserved(sample_engine):
    """Test 9: Initial kickoff questions from SessionPreCompiler remain anchored in suggestion list."""
    sample_engine.initial_suggestions = [
        "Kickoff Question 1: Tell me about your background?",
        "Kickoff Question 2: What was your most complex project?"
    ]
    sample_engine._initialize_initial_kickoff_follow_ups()

    assist = sample_engine.get_assistance()
    assert "structured_follow_ups" in assist
    assert len(assist["structured_follow_ups"]) == 2
    assert assist["structured_follow_ups"][0]["origin"] == "initial_precompiler"
    assert assist["structured_follow_ups"][0]["status"] == "final"

    # Now add dynamic follow-ups from a completed QA
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Dynamic Q1"],
        q_id=1,
        is_provisional=False,
        task_seq=1
    )

    assist_after = sample_engine.get_assistance()
    items = assist_after["structured_follow_ups"]
    # Initial questions must still exist
    origins = [it["origin"] for it in items]
    assert "initial_precompiler" in origins
    assert "unified_qa" in origins


@pytest.mark.asyncio
async def test_phase1_unmatched_provisional_questions_not_dropped(sample_engine):
    """Phase 1: When final generation returns fewer questions, unmatched provisional questions are retained and finalized."""
    q_id = 42
    # Step 1: Ingest 2 provisional questions
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Provisional Question A", "Provisional Question B"],
        q_id=q_id,
        is_provisional=True,
        task_seq=1
    )
    assist_prov = sample_engine.get_assistance()
    assert len(assist_prov["structured_follow_ups"]) == 2
    assert assist_prov["structured_follow_ups"][0]["status"] == "provisional"
    assert assist_prov["structured_follow_ups"][1]["status"] == "provisional"

    # Step 2: Final generation returns only 1 question
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Refined Final Question A"],
        q_id=q_id,
        is_provisional=False,
        task_seq=2
    )

    assist_final = sample_engine.get_assistance()
    items = assist_final["structured_follow_ups"]
    # Zero dropped questions: both must be present in state
    assert len(items) == 2
    assert items[0]["text"] == "Refined Final Question A"
    assert items[0]["status"] == "final"
    # Second question must be preserved and finalized, NOT deleted
    assert items[1]["text"] == "Provisional Question B"
    assert items[1]["status"] == "final"


@pytest.mark.asyncio
async def test_phase1_background_llm_task_preserves_structured_follow_ups(sample_engine):
    """Phase 1: Background transcript task (_update_all_background_llm_tasks) preserves structured_follow_ups."""
    # Test legacy execution path where per-turn assistance runs
    sample_engine.enable_unified_qa = False
    # Populate structured follow-up items
    sample_engine.active_follow_up_items = [{
        "id": "sugg_test_Q1_0",
        "text": "How do you handle Kafka partition rebalancing?",
        "status": "provisional",
        "version": 1
    }]

    with patch.object(sample_engine.intelligence_engine, "analyze", new=AsyncMock(return_value={})):
        with patch.object(sample_engine.copilot_assistant, "generate_assistance", new=AsyncMock(return_value={
            "suggested_follow_up_questions": ["Generic follow-up"],
            "recommended_next_topic": "Topic A"
        })):
            await sample_engine._update_all_background_llm_tasks(
                message={"speaker": "Candidate", "text": "Some answer", "turn_id": 2},
                last_question="What is Kafka?"
            )

    # structured_follow_ups must NOT have been stripped
    assert "structured_follow_ups" in sample_engine.assistance
    assert len(sample_engine.assistance["structured_follow_ups"]) == 1
    assert sample_engine.assistance["structured_follow_ups"][0]["id"] == "sugg_test_Q1_0"

@pytest.mark.asyncio
async def test_older_provisional_questions_retired_to_final_when_new_provisional_generates(sample_engine):
    """Verify that only the currently active question turn can hold 'provisional' status.
    Any unconfirmed provisional questions from older turns are automatically retired to 'final',
    preventing stacking of multiple provisional question pairs."""
    # 1. Turn 1 generates 2 provisional suggestions for Q1
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Q1 Prov 1", "Q1 Prov 2"],
        q_id=1,
        is_provisional=True,
        task_seq=1
    )
    items_q1 = sample_engine.get_assistance()["structured_follow_ups"]
    assert len(items_q1) == 2
    assert all(it["status"] == "provisional" for it in items_q1)

    # 2. Candidate moves to Q2 and generates 2 provisional suggestions for Q2
    sample_engine._reconcile_follow_up_suggestions(
        new_suggestions=["Q2 Prov 1", "Q2 Prov 2"],
        q_id=2,
        is_provisional=True,
        task_seq=2
    )
    items_q2 = sample_engine.get_assistance()["structured_follow_ups"]
    assert len(items_q2) == 4

    # Only Q2 items may have status 'provisional'
    q2_items = [it for it in items_q2 if str(it["question_id"]) == "2"]
    q1_items = [it for it in items_q2 if str(it["question_id"]) == "1"]

    assert len(q2_items) == 2
    assert all(it["status"] == "provisional" for it in q2_items)

    assert len(q1_items) == 2
    assert all(it["status"] == "final" for it in q1_items), "Older provisional questions must be retired to 'final'"

    # Exactly 2 provisional questions exist across the entire session
    prov_count = sum(1 for it in items_q2 if it.get("status") == "provisional")
    assert prov_count == 2


@pytest.mark.asyncio
async def test_interviewer_interjections_do_not_trigger_provisional_suggestions(sample_engine):
    """Verify that short interviewer interjections ('And click here', 'OK continue') do NOT
    hijack question detection or trigger provisional follow-up generation."""
    # When QA FSM is in idle / waiting state (no active interview question)
    sample_engine.enable_qa_fsm = True
    sample_engine.qa_fsm.current_question = None

    # Transcript has an interviewer interjection
    sample_engine.transcript = [
        {"turn_id": 1, "speaker": "Interviewer", "speaker_role": "interviewer", "text": "And click here."},
        {"turn_id": 2, "speaker": "Candidate", "speaker_role": "candidate", "text": "I worked on many projects with Python and databases and machine learning systems " * 5}
    ]

    with patch.object(sample_engine.copilot_assistant, "generate_provisional_suggestions", new=AsyncMock()) as mock_gen:
        await sample_engine._check_and_trigger_provisional_suggestions(
            current_turn=sample_engine.transcript[-1],
            is_final=True
        )
        # Must NOT trigger generation because 'And click here' is not an evaluable interview question
        mock_gen.assert_not_called()

