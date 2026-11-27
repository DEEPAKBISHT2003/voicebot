from enum import Enum
from typing import Dict, Union, Optional


class TechnicalSessionStatus(str, Enum):
    """Lifecycle states for a Technical Coding Session."""
    CREATED = "CREATED"
    WAITING_FOR_CANDIDATE = "WAITING_FOR_CANDIDATE"
    CANDIDATE_CONNECTED = "CANDIDATE_CONNECTED"
    IN_PROGRESS = "IN_PROGRESS"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"


class CodingDifficulty(str, Enum):
    """Supported problem difficulty levels."""
    EASY = "easy"
    MEDIUM = "medium"
    MODERATELY_DIFFICULT = "moderately_difficult"
    HARD = "hard"


class ProgrammingLanguage(str, Enum):
    """Supported executable programming languages for Technical Coding Round."""
    PYTHON = "python"
    JAVASCRIPT = "javascript"
    JAVA = "java"
    CSHARP = "csharp"
    TYPESCRIPT = "typescript"


class QueryLanguage(str, Enum):
    """Submit-only query-writing languages (never executed via Piston)."""
    SQL = "sql"
    XQUERY = "xquery"


class QuestionStatus(str, Enum):
    """Lifecycle statuses for a coding question."""
    DRAFT = "DRAFT"
    GENERATED = "GENERATED"
    APPROVED = "APPROVED"
    PUBLISHED = "PUBLISHED"
    SUPERSEDED = "SUPERSEDED"
    COMPLETED = "COMPLETED"
    ARCHIVED = "ARCHIVED"


class RoundControlAction(str, Enum):
    """Interviewer actions to control the technical coding round progression."""
    PAUSE = "pause"
    RESUME = "resume"
    END = "end"


class SubmissionStatus(str, Enum):
    """Lifecycle statuses for a candidate submission snapshot."""
    SUBMITTED = "SUBMITTED"
    RUNNING_TESTS = "RUNNING_TESTS"
    GRADED = "GRADED"
    EVALUATION_FAILED = "EVALUATION_FAILED"
    ERROR = "ERROR"


class ExecutionStatus(str, Enum):
    """Status of code execution run in the sandbox."""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    ERROR = "ERROR"


class GenerationBatchStatus(str, Enum):
    """Lifecycle states for an idempotent per-topic question generation batch."""
    PENDING = "PENDING"
    PARTIAL = "PARTIAL"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


STALE_GENERATION_BATCH_SECONDS = 120
LEASE_RENEWAL_INTERVAL_SECONDS = 30


class GradingStatus(str, Enum):
    """Deterministic grading outcome status."""
    PENDING = "PENDING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    PARTIAL = "PARTIAL"
    ERROR = "ERROR"


class EvaluationStatus(str, Enum):
    """Status of qualitative AI evaluation."""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class RubricDimension(str, Enum):
    """The 4 core dimensions for qualitative code evaluation."""
    PROBLEM_SOLVING = "problem_solving"
    CODE_QUALITY = "code_quality"
    TIME_COMPLEXITY = "time_complexity"
    SPACE_COMPLEXITY = "space_complexity"


class ExecutionContract(str, Enum):
    """Supported test runner contracts for problem execution."""
    FUNCTION = "function"
    STDIO = "stdio"


STANDARD_CODING_TOPICS = [
    "Arrays",
    "Strings",
    "Hash Maps",
    "Sorting",
    "Searching",
    "Recursion",
    "Dynamic Programming",
    "Trees",
    "Graphs",
    "Linked Lists",
    "Stack/Queue",
]

# System configuration defaults
DEFAULT_LANGUAGES = [ProgrammingLanguage.PYTHON.value, ProgrammingLanguage.JAVASCRIPT.value]
DEFAULT_DIFFICULTY = CodingDifficulty.MEDIUM.value
DEFAULT_NUMBER_OF_QUESTIONS = 2
DEFAULT_QUESTIONS_PER_TOPIC = 2
DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES = 75
MIN_QUESTIONS = 1
MAX_QUESTIONS = 20
DEFAULT_DURATION_MINUTES = 45
STALE_SUBMISSION_TIMEOUT_SECONDS = 60

# Phase 6B.4 Qualitative AI Evaluation Defaults and Thresholds
MIN_RUBRIC_SCORE = 0
MAX_RUBRIC_SCORE = 10

TECHNICAL_EVALUATION_TIMEOUT_SECONDS = 30.0
STALE_EVALUATION_TIMEOUT_SECONDS = 90.0
MAX_EVALUATION_RETRIES = 3
EVALUATION_RETRY_BACKOFF_SECONDS = 30.0
EVALUATION_SWEEPER_INTERVAL_SECONDS = 60.0

DEFAULT_RUBRIC_WEIGHTS: Dict[str, float] = {
    RubricDimension.PROBLEM_SOLVING.value: 0.35,
    RubricDimension.CODE_QUALITY.value: 0.25,
    RubricDimension.TIME_COMPLEXITY.value: 0.20,
    RubricDimension.SPACE_COMPLEXITY.value: 0.20,
}


def validate_rubric_weights(weights: Dict[str, float]) -> Dict[str, float]:
    """
    Validates that rubric weights:
    1. Contain all required RubricDimension keys.
    2. Have individual weights between 0.0 and 1.0.
    3. Sum to 1.0 (within 1e-4 floating point tolerance).
    """
    if not isinstance(weights, dict):
        raise ValueError("Rubric weights must be a dictionary")

    required_keys = {dim.value for dim in RubricDimension}
    missing_keys = required_keys - set(weights.keys())
    if missing_keys:
        raise ValueError(f"Missing required rubric dimension weights: {sorted(missing_keys)}")

    total = 0.0
    cleaned = {}
    for key, val in weights.items():
        if not isinstance(val, (int, float)):
            raise ValueError(f"Weight for '{key}' must be a numeric value, got {type(val).__name__}")
        if val < 0.0 or val > 1.0:
            raise ValueError(f"Weight for '{key}' must be between 0.0 and 1.0, got {val}")
        cleaned[key] = float(val)
        total += float(val)

    if abs(total - 1.0) > 1e-4:
        raise ValueError(f"Rubric weights must sum to 1.0 (100%), got {total:.4f}")

    return cleaned


def calculate_weighted_score(
    scores: Dict[str, Union[int, float]],
    weights: Optional[Dict[str, float]] = None,
    scale: int = 10,
) -> float:
    """
    Deterministically calculates the overall qualitative score using configured rubric weights.
    Each dimension score must be numeric and within 0-10.
    Under no circumstances is an LLM-supplied overall score trusted or used.
    Result is rounded to two decimal places on the specified scale (default: 10).
    """
    effective_weights = weights if weights is not None else DEFAULT_RUBRIC_WEIGHTS
    validate_rubric_weights(effective_weights)

    weighted_sum = 0.0
    for dim_name, weight in effective_weights.items():
        raw_score = scores.get(dim_name)
        if raw_score is None:
            raise ValueError(f"Missing score for dimension '{dim_name}'")
        if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
            raise ValueError(f"Score for '{dim_name}' must be numeric, got {type(raw_score).__name__}")
        val = float(raw_score)
        if val < float(MIN_RUBRIC_SCORE) or val > float(MAX_RUBRIC_SCORE):
            raise ValueError(
                f"Score for '{dim_name}' must be between {MIN_RUBRIC_SCORE} and {MAX_RUBRIC_SCORE}, got {val}"
            )
        weighted_sum += val * weight

    if scale == 100:
        return round(weighted_sum * 10.0, 2)
    return round(weighted_sum, 2)

