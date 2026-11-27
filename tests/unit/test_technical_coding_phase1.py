import uuid
import pytest
from pydantic import ValidationError
from unittest.mock import MagicMock, AsyncMock, patch

from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    CodingDifficulty,
    ProgrammingLanguage,
    DEFAULT_LANGUAGES,
    DEFAULT_DIFFICULTY,
    DEFAULT_NUMBER_OF_QUESTIONS,
)
from services.copilot.src.technical_coding.schemas import (
    TechnicalCodingConfig,
    TechnicalCodingSessionResponse,
)
from services.copilot.src.router import StartCopilotRequest, get_technical_coding_session
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.models.copilot import CopilotSessionModel
from services.copilot.src.technical_coding.models import TechnicalCodingSessionModel
from services.auth.src.deps import get_current_user
from fastapi import HTTPException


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


def test_01_technical_coding_config_defaults():
    """Verify that TechnicalCodingConfig defaults to disabled with standard languages & difficulty."""
    config = TechnicalCodingConfig()
    assert config.enabled is False
    assert config.languages == ["python", "javascript"]
    assert config.difficulty == "medium"
    assert config.number_of_questions == 2
    assert config.topics is None
    assert config.duration_minutes is None


def test_02_technical_coding_config_validation_success():
    """Verify valid custom technical coding configuration."""
    config = TechnicalCodingConfig(
        enabled=True,
        languages=["Python"],
        difficulty="HARD",
        number_of_questions=3,
        topics="Arrays, Dynamic Programming, Graphs",
        duration_minutes=60,
    )
    assert config.enabled is True
    assert config.languages == ["python"]
    assert config.difficulty == "hard"
    assert config.number_of_questions == 3
    assert config.topics == ["Arrays", "Dynamic Programming", "Graphs"]
    assert config.duration_minutes == 60


def test_03_technical_coding_config_validation_rejections():
    """Verify invalid configurations are rejected with validation errors."""
    # Invalid difficulty
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(difficulty="impossible")

    # Invalid question count (< 1)
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(number_of_questions=0)

    # Invalid question count (> MAX_QUESTIONS=20)
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(number_of_questions=25)

    # Empty languages list
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(languages=[])

    # Unsupported language
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(languages=["ruby"])

    # Duration too short (< 5 min)
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(duration_minutes=2)

    # Duration too long (> 180 min)
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(duration_minutes=300)


def test_04_start_copilot_request_backward_compatibility():
    """Verify existing Copilot interview creation request works without new fields."""
    req = StartCopilotRequest(
        jd="Software Engineer targeting backend services",
        resume="Python and Docker developer resume",
        candidate_name="Ada Lovelace",
    )
    assert req.jd == "Software Engineer targeting backend services"
    assert req.candidate_name == "Ada Lovelace"
    assert req.technical_coding_enabled is None
    assert req.technical_coding is None


def test_05_start_copilot_request_with_technical_coding_enabled():
    """Verify StartCopilotRequest correctly accepts technical coding configuration."""
    req = StartCopilotRequest(
        jd="Senior Python Engineer",
        resume="Experienced backend developer",
        candidate_name="Guido van Rossum",
        technical_coding_enabled=True,
        technical_coding=TechnicalCodingConfig(
            enabled=True,
            difficulty="hard",
            number_of_questions=4,
            topics=["Compilers", "Parsers"],
            duration_minutes=90,
        ),
    )
    assert req.technical_coding_enabled is True
    assert req.technical_coding is not None
    assert req.technical_coding.difficulty == "hard"
    assert req.technical_coding.number_of_questions == 4
    assert req.technical_coding.topics == ["Compilers", "Parsers"]
    assert req.technical_coding.duration_minutes == 90


def test_06_technical_session_service_idempotent_creation():
    """
    Verify that TechnicalSessionService creates a technical session when none exists,
    and returns the existing session on subsequent calls without duplication.
    """
    fake_copilot_id = uuid.uuid4()
    mock_copilot_session = MagicMock()
    mock_copilot_session.session_id = fake_copilot_id

    mock_tech_session_1 = MagicMock()
    mock_tech_session_1.id = uuid.uuid4()
    mock_tech_session_1.copilot_session_id = fake_copilot_id
    mock_tech_session_1.status = TechnicalSessionStatus.CREATED.value
    mock_tech_session_1.configuration = {"enabled": True, "difficulty": "medium"}

    with patch.object(TechnicalCodingSessionModel, "get_or_none", new_callable=AsyncMock) as mock_get_or_none, \
         patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_parent_get, \
         patch.object(TechnicalCodingSessionModel, "create", new_callable=AsyncMock) as mock_create:

        # Case A: First call -> Session does not exist yet
        mock_get_or_none.return_value = None
        mock_parent_get.return_value = mock_copilot_session
        mock_create.return_value = mock_tech_session_1

        result_1 = run_async(TechnicalSessionService.create_or_get_technical_session(
            copilot_session_id=fake_copilot_id,
            config={"enabled": True, "difficulty": "medium"}
        ))

        assert result_1 == mock_tech_session_1
        mock_create.assert_called_once()

        # Case B: Second call -> Session already exists, must return existing without calling create
        mock_get_or_none.return_value = mock_tech_session_1
        mock_create.reset_mock()

        result_2 = run_async(TechnicalSessionService.create_or_get_technical_session(
            copilot_session_id=fake_copilot_id,
            config={"enabled": True, "difficulty": "medium"}
        ))

        assert result_2 == mock_tech_session_1
        mock_create.assert_not_called()


def test_07_repository_create_session_integration():
    """
    Verify that CopilotRepository.create_session:
    - Creates CopilotSessionModel with technical_coding_enabled = False by default.
    - Creates TechnicalCodingSessionModel only when technical_coding_enabled is True.
    """
    from services.copilot.src.services.repository import CopilotRepository

    repo = CopilotRepository(directory="interviews")

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_copilot_get, \
         patch.object(CopilotSessionModel, "create", new_callable=AsyncMock) as mock_copilot_create, \
         patch.object(TechnicalSessionService, "create_or_get_technical_session", new_callable=AsyncMock) as mock_tech_init:

        mock_copilot_get.return_value = None
        mock_copilot_create.return_value = MagicMock()

        # 1. Disabled (default)
        sid_disabled = run_async(repo.create_session(
            jd="JD text here for backend engineer",
            resume="Resume content text",
            custom_prompt="",
            candidate_name="Candidate Disabled",
            technical_coding_enabled=False,
        ))
        assert sid_disabled is not None
        mock_copilot_create.assert_called_with(
            session_id=uuid.UUID(sid_disabled),
            user_id=None,
            organizer_email=None,
            interviewer=None,
            candidate_name="Candidate Disabled",
            jd="JD text here for backend engineer",
            resume="Resume content text",
            custom_prompt="",
            transcript=[],
            technical_coding_enabled=False,
        )
        # TechnicalSessionService should NOT have been invoked
        mock_tech_init.assert_not_called()

        # 2. Enabled
        mock_copilot_create.reset_mock()
        mock_tech_init.reset_mock()

        tech_cfg = TechnicalCodingConfig(enabled=True, difficulty="hard", number_of_questions=3)
        sid_enabled = run_async(repo.create_session(
            jd="JD text here for full stack engineer",
            resume="Resume content text",
            custom_prompt="",
            candidate_name="Candidate Enabled",
            technical_coding=tech_cfg,
            technical_coding_enabled=True,
        ))
        assert sid_enabled is not None
        mock_copilot_create.assert_called_with(
            session_id=uuid.UUID(sid_enabled),
            user_id=None,
            organizer_email=None,
            interviewer=None,
            candidate_name="Candidate Enabled",
            jd="JD text here for full stack engineer",
            resume="Resume content text",
            custom_prompt="",
            transcript=[],
            technical_coding_enabled=True,
        )
        # TechnicalSessionService MUST be called with sid and config
        mock_tech_init.assert_called_once_with(
            copilot_session_id=uuid.UUID(sid_enabled),
            config=tech_cfg,
        )


def test_08_technical_coding_endpoint_unauthenticated_request():
    """Verify that unauthenticated requests to get_current_user are rejected with HTTP 401."""
    with pytest.raises(HTTPException) as exc:
        run_async(get_current_user(credentials=None))
    assert exc.value.status_code == 401
    assert "missing or invalid" in exc.value.detail.lower()


def test_09_technical_coding_endpoint_invalid_session_id_format():
    """Verify that malformed session IDs return HTTP 404."""
    mock_user = MagicMock()
    mock_user.id = uuid.uuid4()
    mock_user.role = "USER"

    with pytest.raises(HTTPException) as exc:
        run_async(get_technical_coding_session(
            session_id="not-a-valid-uuid",
            current_user=mock_user,
        ))
    assert exc.value.status_code == 404
    assert "invalid session id" in exc.value.detail.lower()


def test_10_technical_coding_endpoint_nonexistent_session():
    """Verify that nonexistent parent Copilot session returns HTTP 404."""
    sid = uuid.uuid4()
    mock_user = MagicMock()
    mock_user.id = uuid.uuid4()
    mock_user.role = "USER"

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_parent:
        mock_parent.return_value = None

        with pytest.raises(HTTPException) as exc:
            run_async(get_technical_coding_session(
                session_id=str(sid),
                current_user=mock_user,
            ))
        assert exc.value.status_code == 404
        assert "not found" in exc.value.detail.lower()


def test_11_technical_coding_endpoint_non_owner_forbidden():
    """Verify that an interviewer cannot view another interviewer's technical coding session (HTTP 403)."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = True

    other_user = MagicMock()
    other_user.id = other_user_id
    other_user.email = "other_interviewer@voicebot.com"
    other_user.role = "USER"

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_parent_get:
        mock_parent_get.return_value = mock_parent

        with pytest.raises(HTTPException) as exc:
            run_async(get_technical_coding_session(
                session_id=str(sid),
                current_user=other_user,
            ))
        assert exc.value.status_code == 403
        assert "permission" in exc.value.detail.lower()


def test_12_technical_coding_endpoint_owner_access_success():
    """Verify that the session owner receives HTTP 200 with sanitized session configuration."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()

    owner = MagicMock()
    owner.id = owner_id
    owner.email = "owner@voicebot.com"
    owner.role = "USER"

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.CREATED.value
    mock_tech.configuration = {
        "enabled": True,
        "languages": ["python", "javascript"],
        "difficulty": "medium",
        "number_of_questions": 2,
    }
    mock_tech.created_at = None
    mock_tech.started_at = None
    mock_tech.completed_at = None

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_parent_get, \
         patch.object(TechnicalSessionService, "get_technical_session", new_callable=AsyncMock) as mock_tech_get:
        mock_parent_get.return_value = mock_parent
        mock_tech_get.return_value = mock_tech

        result = run_async(get_technical_coding_session(
            session_id=str(sid),
            current_user=owner,
        ))

        assert result["session_id"] == str(sid)
        assert result["technical_coding_enabled"] is True
        assert result["status"] == TechnicalSessionStatus.CREATED.value
        assert result["session"]["id"] == str(mock_tech.id)
        assert result["session"]["configuration"]["difficulty"] == "medium"


def test_13_technical_coding_endpoint_admin_access_success():
    """Verify that administrators can access technical coding sessions they do not own."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()
    admin_id = uuid.uuid4()

    admin_user = MagicMock()
    admin_user.id = admin_id
    admin_user.email = "admin@voicebot.com"
    admin_user.role = "ADMIN"

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "other_interviewer@voicebot.com"
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.CREATED.value
    mock_tech.configuration = {"enabled": True, "difficulty": "hard"}
    mock_tech.created_at = None
    mock_tech.started_at = None
    mock_tech.completed_at = None

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_parent_get, \
         patch.object(TechnicalSessionService, "get_technical_session", new_callable=AsyncMock) as mock_tech_get:
        mock_parent_get.return_value = mock_parent
        mock_tech_get.return_value = mock_tech

        result = run_async(get_technical_coding_session(
            session_id=str(sid),
            current_user=admin_user,
        ))

        assert result["session_id"] == str(sid)
        assert result["technical_coding_enabled"] is True


def test_14_technical_coding_endpoint_disabled_session():
    """Verify that an existing session with technical coding disabled returns NOT_CONFIGURED."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()

    owner = MagicMock()
    owner.id = owner_id
    owner.email = "owner@voicebot.com"
    owner.role = "USER"

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = False

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_parent_get, \
         patch.object(TechnicalSessionService, "get_technical_session", new_callable=AsyncMock) as mock_tech_get:
        mock_parent_get.return_value = mock_parent
        mock_tech_get.return_value = None

        result = run_async(get_technical_coding_session(
            session_id=str(sid),
            current_user=owner,
        ))

        assert result["session_id"] == str(sid)
        assert result["technical_coding_enabled"] is False
        assert result["status"] == "NOT_CONFIGURED"
        assert result["session"] is None


def test_15_technical_coding_endpoint_does_not_leak_secrets():
    """Verify that response payloads never expose candidate token hashes or credentials."""
    sid = uuid.uuid4()
    owner_id = uuid.uuid4()

    owner = MagicMock()
    owner.id = owner_id
    owner.email = "owner@voicebot.com"
    owner.role = "USER"

    mock_parent = MagicMock()
    mock_parent.session_id = sid
    mock_parent.user_id = owner_id
    mock_parent.organizer_email = "owner@voicebot.com"
    mock_parent.technical_coding_enabled = True

    mock_tech = MagicMock()
    mock_tech.id = uuid.uuid4()
    mock_tech.copilot_session_id = sid
    mock_tech.status = TechnicalSessionStatus.CREATED.value
    mock_tech.configuration = {"enabled": True}
    mock_tech.created_at = None
    mock_tech.started_at = None
    mock_tech.completed_at = None

    with patch.object(CopilotSessionModel, "get_or_none", new_callable=AsyncMock) as mock_parent_get, \
         patch.object(TechnicalSessionService, "get_technical_session", new_callable=AsyncMock) as mock_tech_get:
        mock_parent_get.return_value = mock_parent
        mock_tech_get.return_value = mock_tech

        result = run_async(get_technical_coding_session(
            session_id=str(sid),
            current_user=owner,
        ))

        payload_str = str(result)
        assert "candidate_token_hash" not in payload_str
        assert "password" not in payload_str
        assert "secret" not in payload_str
        assert "token" not in result["session"]


