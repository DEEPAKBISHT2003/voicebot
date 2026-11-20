import uuid
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException

from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    QuestionStatus,
    RoundControlAction,
    CodingDifficulty,
    ProgrammingLanguage,
    STANDARD_CODING_TOPICS,
)
from services.copilot.src.technical_coding.schemas import (
    AIGeneratedTestCase,
    AIGeneratedExample,
    AIGeneratedQuestion,
    AIGeneratedQuestionBatch,
    QuestionGenerationRequest,
    QuestionUpdateRequest,
    QuestionOrderItem,
    QuestionReorderRequest,
    InterviewerQuestionResponse,
    CandidateQuestionResponse,
)
from services.copilot.src.technical_coding.question_validator import (
    QuestionValidator,
    QuestionValidationError,
    MAX_TITLE_LENGTH,
    MAX_DESCRIPTION_LENGTH,
)
from services.copilot.src.technical_coding.ai_question_generator import (
    AITechnicalQuestionGenerator,
    clean_json_loads,
)
from services.copilot.src.technical_coding.ws_manager import TechnicalCodingWSManager
from services.copilot.src.technical_coding.question_service import TechnicalQuestionService


def run_async(coro):
    """
    Synchronous coroutine runner for unit tests with async mocks.
    Avoids spinning up Windows socketpair event loops that encounter loopback sandbox blocks.
    """
    while True:
        try:
            coro.send(None)
        except StopIteration as e:
            return e.value


# ==============================================================================
# 1. QuestionValidator Tests
# ==============================================================================

def sample_valid_question_data():
    return {
        "title": "Two Sum Problem",
        "description": "Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target.",
        "difficulty": "easy",
        "question_data": {
            "starter_code": {
                "python": "def twoSum(nums: list[int], target: int) -> list[int]:\n    pass\n",
                "javascript": "function twoSum(nums, target) {\n    return [];\n}\n",
            },
            "examples": [
                {
                    "input": "nums = [2,7,11,15], target = 9",
                    "output": "[0,1]",
                    "explanation": "Because nums[0] + nums[1] == 9, we return [0, 1].",
                }
            ],
            "visible_test_cases": [
                {"input": "[2,7,11,15]\n9", "expected_output": "[0, 1]"}
            ],
            "hidden_test_cases": [
                {"input": "[3,2,4]\n6", "expected_output": "[1, 2]"},
                {"input": "[3,3]\n6", "expected_output": "[0, 1]"}
            ],
            "constraints": ["2 <= nums.length <= 10^4", "-10^9 <= nums[i] <= 10^9"],
            "input_format": "List of integers and target integer",
            "output_format": "List of two indices",
            "solution_approach": "Use a hash map to store seen values and indices.",
            "time_complexity": "O(n)",
            "space_complexity": "O(n)",
            "evaluation_guidance": "Candidate should avoid O(n^2) nested loops.",
        },
    }


def test_validator_valid_question():
    data = sample_valid_question_data()
    is_valid, errors = QuestionValidator.validate_question_data(
        title=data["title"],
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=data["question_data"],
        supported_languages=["python", "javascript"],
    )
    assert is_valid is True
    assert len(errors) == 0


def test_validator_title_checks():
    data = sample_valid_question_data()

    # Empty title
    is_valid, errors = QuestionValidator.validate_question_data(
        title="",
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=data["question_data"],
    )
    assert is_valid is False
    assert any("title cannot be empty" in e for e in errors)

    # Title too short (< 3 chars)
    is_valid, errors = QuestionValidator.validate_question_data(
        title="AB",
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=data["question_data"],
    )
    assert is_valid is False
    assert any("at least 3 characters" in e for e in errors)

    # Duplicate title
    is_valid, errors = QuestionValidator.validate_question_data(
        title="Two Sum Problem",
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=data["question_data"],
        existing_titles=["two sum problem", "valid anagram"],
    )
    assert is_valid is False
    assert any("already exists" in e for e in errors)


def test_validator_description_checks():
    data = sample_valid_question_data()

    # Too short (< 20 chars)
    is_valid, errors = QuestionValidator.validate_question_data(
        title=data["title"],
        description="Too short desc",
        difficulty=data["difficulty"],
        question_data=data["question_data"],
    )
    assert is_valid is False
    assert any("at least 20 characters" in e for e in errors)


def test_validator_difficulty_checks():
    data = sample_valid_question_data()

    # Invalid difficulty
    is_valid, errors = QuestionValidator.validate_question_data(
        title=data["title"],
        description=data["description"],
        difficulty="expert_level",
        question_data=data["question_data"],
    )
    assert is_valid is False
    assert any("Invalid difficulty" in e for e in errors)


def test_validator_starter_code_checks():
    data = sample_valid_question_data()

    # Missing JavaScript starter code
    bad_data = dict(data["question_data"])
    bad_data["starter_code"] = {"python": "def foo(): pass"}

    is_valid, errors = QuestionValidator.validate_question_data(
        title=data["title"],
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=bad_data,
        supported_languages=["python", "javascript"],
    )
    assert is_valid is False
    assert any("Starter code template missing for required language: 'javascript'" in e for e in errors)


def test_validator_examples_and_test_cases():
    data = sample_valid_question_data()

    # Missing examples
    bad_data = dict(data["question_data"])
    bad_data["examples"] = []
    is_valid, errors = QuestionValidator.validate_question_data(
        title=data["title"],
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=bad_data,
    )
    assert is_valid is False
    assert any("At least one problem example" in e for e in errors)

    # Missing hidden test cases
    bad_data2 = dict(data["question_data"])
    bad_data2["hidden_test_cases"] = []
    is_valid, errors = QuestionValidator.validate_question_data(
        title=data["title"],
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=bad_data2,
    )
    assert is_valid is False
    assert any("At least one hidden test case must be provided" in e for e in errors)


def test_validator_assert_valid_for_publishing():
    data = sample_valid_question_data()

    # Valid doesn't raise
    QuestionValidator.assert_valid_for_publishing(
        title=data["title"],
        description=data["description"],
        difficulty=data["difficulty"],
        question_data=data["question_data"],
    )

    # Invalid raises QuestionValidationError
    with pytest.raises(QuestionValidationError) as exc_info:
        QuestionValidator.assert_valid_for_publishing(
            title="",
            description=data["description"],
            difficulty=data["difficulty"],
            question_data=data["question_data"],
        )
    assert "Question failed validation" in str(exc_info.value)


# ==============================================================================
# 2. AI Question Generator Tests
# ==============================================================================

def test_clean_json_loads_fences():
    # Normal json
    raw = '{"key": "value"}'
    assert clean_json_loads(raw) == {"key": "value"}

    # Markdown fences ```json
    markdown_wrapped = '```json\n{"questions": [{"title": "Test"}]}\n```'
    parsed = clean_json_loads(markdown_wrapped)
    assert parsed == {"questions": [{"title": "Test"}]}

    # Truncated trailing braces repair
    truncated = '{"title": "Test"'
    repaired = clean_json_loads(truncated)
    assert repaired == {"title": "Test"}


def test_ai_generator_build_prompt():
    gen = AITechnicalQuestionGenerator(api_key="mock-key", base_url="http://mock-llm")
    sys_prompt = gen._build_system_prompt()
    assert "Principal Software Engineer" in sys_prompt
    assert "Starter Code" in sys_prompt
    assert "Hidden Test Cases" in sys_prompt

    user_prompt = gen._build_user_prompt(
        job_description=None,
        resume=None,
        difficulty="medium",
        topics=["Arrays", "Hash Maps"],
        languages=["python", "javascript"],
        number_of_questions=2,
        custom_instructions=None,
    )
    assert "Emphasize these algorithmic topics: Arrays, Hash Maps." in user_prompt
    assert "Generate 2 coding question(s) with target difficulty 'medium'." in user_prompt
    assert "Target programming languages: python, javascript." in user_prompt


def test_ai_generator_generate_questions_success():
    client_mock = MagicMock()
    mock_llm_payload = {
        "questions": [
            {
                "title": "Reverse Linked List",
                "description": "Given the head of a singly linked list, reverse the list, and return the reversed list.",
                "difficulty": "easy",
                "topic": "Linked Lists",
                "supported_languages": ["python", "javascript"],
                "input_format": "Head node of singly linked list",
                "output_format": "Head node of reversed linked list",
                "constraints": ["The number of nodes in the list is the range [0, 5000]."],
                "examples": [
                    {
                        "input": "head = [1,2,3,4,5]",
                        "output": "[5,4,3,2,1]",
                        "explanation": "List is reversed in place.",
                    }
                ],
                "starter_code": {
                    "python": "def reverseList(head):\n    pass\n",
                    "javascript": "function reverseList(head) {\n    return null;\n}\n",
                },
                "visible_test_cases": [
                    {"input": "[1,2,3,4,5]", "expected_output": "[5,4,3,2,1]"}
                ],
                "hidden_test_cases": [
                    {"input": "[]", "expected_output": "[]"},
                    {"input": "[1]", "expected_output": "[1]"}
                ],
                "solution_approach": "Iterative three-pointer reversal approach.",
                "time_complexity": "O(n)",
                "space_complexity": "O(1)",
                "evaluation_guidance": "Look for clean pointer handling without creating extra nodes.",
            }
        ]
    }

    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps(mock_llm_payload)
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_response.usage.prompt_tokens = 450
    mock_response.usage.completion_tokens = 600
    mock_response.usage.total_tokens = 1050

    client_mock.chat.completions.create = AsyncMock(return_value=mock_response)

    gen = AITechnicalQuestionGenerator(
        api_key="mock-key",
        base_url="http://mock-llm",
        client=client_mock,
    )

    async def fake_wait_for(coro, timeout=None):
        return await coro

    with patch("services.copilot.src.technical_coding.ai_question_generator.CopilotUsageService.record_llm_usage", new_callable=AsyncMock) as mock_usage, \
         patch("asyncio.wait_for", side_effect=fake_wait_for):
        questions = run_async(gen.generate_questions(
            session_id=str(uuid.uuid4()),
            topics=["Linked Lists"],
            difficulty="easy",
            number_of_questions=1,
        ))

        assert len(questions) == 1
        assert questions[0].title == "Reverse Linked List"
        assert questions[0].difficulty == "easy"
        assert "python" in questions[0].starter_code
        assert "javascript" in questions[0].starter_code
        assert mock_usage.called


def test_ai_generator_recommend_next_question():
    gen = AITechnicalQuestionGenerator()

    # Empty list
    res_empty = run_async(gen.recommend_next_question("sess-1", []))
    assert res_empty["recommended_question_id"] is None
    assert "No questions available" in res_empty["reason"]

    # One published, one approved
    qid1 = str(uuid.uuid4())
    qid2 = str(uuid.uuid4())
    questions = [
        {"id": qid1, "question_number": 1, "title": "Q1", "status": "PUBLISHED", "topic": "Arrays", "difficulty": "easy"},
        {"id": qid2, "question_number": 2, "title": "Q2", "status": "APPROVED", "topic": "Hash Maps", "difficulty": "medium"},
    ]

    res = run_async(gen.recommend_next_question("sess-1", questions, published_question_id=qid1))
    assert res["recommended_question_id"] == qid2
    assert res["recommended_question_number"] == 2
    assert res["title"] == "Q2"
    assert "Recommended 'Q2'" in res["reason"]


# ==============================================================================
# 3. TechnicalCodingWSManager Tests
# ==============================================================================

def test_ws_manager_register_unregister():
    mgr = TechnicalCodingWSManager()
    session_id = str(uuid.uuid4())

    cand_ws = AsyncMock()
    interviewer_ws = AsyncMock()

    # Register
    run_async(mgr.register_candidate(session_id, cand_ws))
    run_async(mgr.register_interviewer(session_id, interviewer_ws))

    assert cand_ws in mgr.candidate_sockets[session_id]
    assert interviewer_ws in mgr.interviewer_sockets[session_id]

    # Unregister
    run_async(mgr.unregister_candidate(session_id, cand_ws))
    run_async(mgr.unregister_interviewer(session_id, interviewer_ws))

    assert session_id not in mgr.candidate_sockets
    assert session_id not in mgr.interviewer_sockets


def test_ws_manager_event_segregation_and_sanitization():
    mgr = TechnicalCodingWSManager()
    session_id = str(uuid.uuid4())

    cand_ws = AsyncMock()
    interviewer_ws = AsyncMock()

    run_async(mgr.register_candidate(session_id, cand_ws))
    run_async(mgr.register_interviewer(session_id, interviewer_ws))

    interviewer_payload = {
        "question_id": "q-1",
        "title": "Two Sum",
        "hidden_test_cases": [{"input": "secret", "expected": "out"}],
        "rubric": "Grade strictly on space complexity",
    }
    candidate_payload = {
        "question_id": "q-1",
        "title": "Two Sum",
        "examples": [{"input": "nums=[2,7]", "output": "[0,1]"}],
    }

    run_async(mgr.broadcast_event(
        session_id=session_id,
        event_type="technical_coding.question_published",
        interviewer_payload=interviewer_payload,
        candidate_payload=candidate_payload,
    ))

    # Check interviewer received full data
    interviewer_ws.send_text.assert_called_once()
    interviewer_call_arg = json.loads(interviewer_ws.send_text.call_args[0][0])
    assert interviewer_call_arg["data"]["hidden_test_cases"] == [{"input": "secret", "expected": "out"}]
    assert interviewer_call_arg["data"]["rubric"] == "Grade strictly on space complexity"

    # Check candidate received ONLY sanitized payload
    cand_ws.send_text.assert_called_once()
    cand_call_arg = json.loads(cand_ws.send_text.call_args[0][0])
    assert "hidden_test_cases" not in cand_call_arg["data"]
    assert "rubric" not in cand_call_arg["data"]
    assert cand_call_arg["data"]["examples"] == [{"input": "nums=[2,7]", "output": "[0,1]"}]


# ==============================================================================
# 4. TechnicalQuestionService Unit & Sanitization Tests
# ==============================================================================

def test_sanitize_question_for_candidate_strips_secrets():
    mock_q = MagicMock()
    mock_q.id = uuid.uuid4()
    mock_q.question_number = 1
    mock_q.title = "Valid Palindrome"
    mock_q.difficulty = "easy"
    mock_q.description = "Determine if a string is a palindrome."
    mock_q.topic = "Strings"
    mock_q.published_at = datetime.now(timezone.utc)
    mock_q.question_data = {
        "starter_code": {"python": "def isPalindrome(s): pass", "javascript": "function isPalindrome(s) {}"},
        "examples": [{"input": "s = 'racecar'", "output": "true", "explanation": "It reads the same forward and back"}],
        "constraints": ["1 <= s.length <= 2 * 10^5"],
        "input_format": "String s",
        "output_format": "Boolean",
        "visible_test_cases": [{"input": "'racecar'", "expected_output": "true"}],
        "hidden_test_cases": [{"input": "'a.'", "expected_output": "true"}],
        "solution_approach": "Two-pointer collision approach.",
        "time_complexity": "O(n)",
        "space_complexity": "O(1)",
        "evaluation_guidance": "Make sure candidate skips non-alphanumeric characters properly.",
    }

    sanitized = TechnicalQuestionService.sanitize_question_for_candidate(mock_q)

    assert sanitized is not None
    assert sanitized["title"] == "Valid Palindrome"
    assert sanitized["difficulty"] == "easy"
    assert sanitized["description"] == "Determine if a string is a palindrome."
    assert "starter_code" in sanitized
    assert "examples" in sanitized
    assert "constraints" in sanitized

    # Crucial security invariants: NEVER leak hidden tests, internal solution, or rubric to candidate!
    assert "hidden_test_cases" not in sanitized
    assert "solution_approach" not in sanitized
    assert "time_complexity" not in sanitized
    assert "space_complexity" not in sanitized
    assert "evaluation_guidance" not in sanitized


def test_sanitize_question_for_candidate_none_returns_none():
    assert TechnicalQuestionService.sanitize_question_for_candidate(None) is None


def test_interviewer_serialization_includes_full_data():
    mock_q = MagicMock()
    mock_q.id = uuid.uuid4()
    mock_q.question_number = 1
    mock_q.title = "Valid Palindrome"
    mock_q.difficulty = "easy"
    mock_q.status = "APPROVED"
    mock_q.description = "Determine if a string is a palindrome."
    mock_q.question_data = {
        "starter_code": {"python": "pass"},
        "examples": [],
        "constraints": [],
        "input_format": "",
        "output_format": "",
        "visible_test_cases": [],
        "hidden_test_cases": [{"input": "secret"}],
        "solution_approach": "Two pointer",
        "expected_time_complexity": "O(n)",
        "expected_space_complexity": "O(1)",
        "evaluation_guidance": "Observe edge case handling",
    }
    mock_q.published_at = None
    mock_q.created_at = datetime.now(timezone.utc)
    mock_q.updated_at = datetime.now(timezone.utc)

    serialized = TechnicalQuestionService.serialize_question_for_interviewer(mock_q)
    assert serialized["title"] == "Valid Palindrome"
    assert serialized["status"] == "APPROVED"
    assert serialized["hidden_test_cases"] == [{"input": "secret"}]
    assert serialized["solution_approach"] == "Two pointer"
    assert serialized["evaluation_guidance"] == "Observe edge case handling"


# ==============================================================================
# 5. Question Service State Transitions & Validation
# ==============================================================================

def test_question_service_approve_transitions_to_approved():
    mock_q = MagicMock()
    mock_q.id = uuid.uuid4()
    mock_q.title = "Two Sum Problem"
    mock_q.description = "Given an array of integers nums and an integer target, return indices of two numbers."
    mock_q.difficulty = "easy"
    mock_q.question_data = sample_valid_question_data()["question_data"]
    mock_q.status = QuestionStatus.GENERATED.value
    mock_q.save = AsyncMock()

    mock_sess = MagicMock()
    mock_sess.copilot_session_id = uuid.uuid4()

    with patch.object(TechnicalQuestionService, "get_question_by_id", new_callable=AsyncMock) as mock_get, \
         patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock) as mock_get_sess:
        mock_get.return_value = mock_q
        mock_get_sess.return_value = mock_sess
        with patch.object(TechnicalQuestionService, "serialize_question_for_interviewer") as mock_ser:
            mock_ser.return_value = {"id": str(mock_q.id), "status": QuestionStatus.APPROVED.value}
            with patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock) as mock_ws:
                res = run_async(TechnicalQuestionService.approve_question(
                    technical_session_id=uuid.uuid4(),
                    question_id=mock_q.id,
                ))
                assert mock_q.status == QuestionStatus.APPROVED.value
                assert mock_q.save.called
                assert mock_ws.called


def test_question_service_delete_published_question_rejected():
    mock_q = MagicMock()
    mock_q.id = uuid.uuid4()
    mock_q.status = QuestionStatus.PUBLISHED.value

    with patch.object(TechnicalQuestionService, "get_question_by_id", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_q
        with pytest.raises(HTTPException) as exc_info:
            run_async(TechnicalQuestionService.delete_question(
                technical_session_id=uuid.uuid4(),
                question_id=mock_q.id,
            ))
        assert exc_info.value.status_code == 400
        assert "Cannot delete an active published question" in exc_info.value.detail


def test_question_service_control_round_pause_resume_end():
    mock_sess = MagicMock()
    mock_sess.id = uuid.uuid4()
    mock_sess.copilot_session_id = uuid.uuid4()
    mock_sess.status = TechnicalSessionStatus.IN_PROGRESS.value
    mock_sess.save = AsyncMock()
    mock_sess.started_at = datetime.now(timezone.utc)
    mock_sess.completed_at = None

    mock_q_query = MagicMock()
    mock_q_query.update = AsyncMock()

    with patch("services.copilot.src.technical_coding.question_service.TechnicalCodingSessionModel.get_or_none", new_callable=AsyncMock) as mock_get_sess, \
         patch("services.copilot.src.technical_coding.question_service.TechnicalCodingQuestionModel.filter", return_value=mock_q_query), \
         patch("services.copilot.src.technical_coding.question_service.technical_ws_manager.broadcast_event", new_callable=AsyncMock) as mock_ws:

        mock_get_sess.return_value = mock_sess

        # 1. PAUSE
        res = run_async(TechnicalQuestionService.control_round(
            technical_session_id=mock_sess.id,
            action=RoundControlAction.PAUSE,
        ))
        assert mock_sess.status == TechnicalSessionStatus.PAUSED.value
        assert res["status"] == TechnicalSessionStatus.PAUSED.value

        # 2. RESUME
        res = run_async(TechnicalQuestionService.control_round(
            technical_session_id=mock_sess.id,
            action=RoundControlAction.RESUME,
        ))
        assert mock_sess.status == TechnicalSessionStatus.IN_PROGRESS.value
        assert res["status"] == TechnicalSessionStatus.IN_PROGRESS.value

        # 3. END
        res = run_async(TechnicalQuestionService.control_round(
            technical_session_id=mock_sess.id,
            action=RoundControlAction.END,
        ))
        assert mock_sess.status == TechnicalSessionStatus.COMPLETED.value
        assert res["status"] == TechnicalSessionStatus.COMPLETED.value
        assert mock_sess.completed_at is not None
