from enum import Enum
from typing import List, Optional, Dict, Any, Union
from pydantic import BaseModel, Field, validator, ConfigDict
from services.copilot.src.technical_coding.constants import (
    DEFAULT_LANGUAGES,
    DEFAULT_DIFFICULTY,
    DEFAULT_NUMBER_OF_QUESTIONS,
    DEFAULT_QUESTIONS_PER_TOPIC,
    DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES,
    MIN_QUESTIONS,
    MAX_QUESTIONS,
    DEFAULT_DURATION_MINUTES,
    CodingDifficulty,
    ProgrammingLanguage,
    QueryLanguage,
    TechnicalSessionStatus,
    QuestionStatus,
    RoundControlAction,
    STANDARD_CODING_TOPICS,
    ExecutionContract,
    MIN_RUBRIC_SCORE,
    MAX_RUBRIC_SCORE,
    DEFAULT_RUBRIC_WEIGHTS,
    RubricDimension,
    validate_rubric_weights,
    calculate_weighted_score,
)
from services.copilot.src.technical_coding.runtime_registry import (
    ExecutionMode,
    runtime_registry,
)


class TopicCategory(str, Enum):
    """Conceptual categories for Technical Coding Round topics."""
    PROGRAMMING_LANGUAGE = "programming_language"
    QUERY_GENERALIZED = "query_generalized"
    DATA_CODING_DOMAIN = "data_coding_domain"
    ALGORITHM_DATA_STRUCTURE = "algorithm_data_structure"
    SYSTEM_API_DESIGN = "system_api_design"


class TopicProvenance(str, Enum):
    """Origin of a Technical Coding topic."""
    JD_DERIVED = "jd_derived"
    INTERVIEWER_ADDED = "interviewer_added"


class CandidateResponseFormat(str, Enum):
    """Expected candidate answer format for a topic."""
    CODE = "code"
    QUERY = "query"
    TEXT_OR_CODE = "text_or_code"


class TopicExecutionCapability(BaseModel):
    """Optional runtime execution capability metadata resolved via runtime_registry."""
    runtime_supported: bool = False
    execution_mode: ExecutionMode = ExecutionMode.SUBMIT_ONLY


class TopicDescriptor(BaseModel):
    """
    Structured topic descriptor decoupling topic identity and provenance
    from runtime/compiler availability.
    """
    id: str = Field(..., min_length=1, max_length=64, description="Canonical lowercase topic identifier")
    label: str = Field(..., min_length=1, max_length=100, description="Human-readable display label")
    category: TopicCategory = Field(
        default=TopicCategory.PROGRAMMING_LANGUAGE,
        description="Conceptual topic category",
    )
    source: TopicProvenance = Field(
        default=TopicProvenance.JD_DERIVED,
        description="Provenance: jd_derived or interviewer_added",
    )
    context_technologies: List[str] = Field(
        default_factory=list,
        description="Original JD frameworks/dialects/tools grouped under this topic",
    )
    response_format: CandidateResponseFormat = Field(
        default=CandidateResponseFormat.CODE,
        description="Expected candidate response format",
    )
    editor_language: Optional[str] = Field(
        default=None,
        description="Optional editor syntax mode (None when topic is not tied to a single language)",
    )
    execution_capability: Optional[TopicExecutionCapability] = Field(
        default=None,
        description="Optional execution capability metadata; resolvable independently via runtime_registry",
    )

    @validator("id", pre=True)
    def normalize_id(cls, v: str) -> str:
        clean = runtime_registry.normalize_language_id(v)
        if not clean:
            raise ValueError("Topic id cannot be empty")
        return clean

    @validator("label", pre=True)
    def clean_label(cls, v: str) -> str:
        clean = str(v or "").strip()
        if not clean:
            raise ValueError("Topic label cannot be empty")
        return clean

    @validator("execution_capability", pre=True, always=True)
    def resolve_authoritative_execution_capability(
        cls,
        _v: Any,
        values: Dict[str, Any],
    ) -> TopicExecutionCapability:
        """
        Always resolves execution_capability from runtime_registry on construction/deserialization.
        Persisted or caller-supplied stale capability metadata can never override the registry.
        """
        topic_id = values.get("id")
        category = values.get("category", TopicCategory.PROGRAMMING_LANGUAGE)
        if topic_id and category == TopicCategory.PROGRAMMING_LANGUAGE:
            cap = runtime_registry.get_capability(topic_id)
            return TopicExecutionCapability(
                runtime_supported=cap.runtime_supported,
                execution_mode=cap.execution_mode,
            )
        return TopicExecutionCapability(
            runtime_supported=False,
            execution_mode=ExecutionMode.SUBMIT_ONLY,
        )

    def resolve_execution_capability(self) -> TopicExecutionCapability:
        """Resolves execution capability independently via runtime_registry."""
        if self.category == TopicCategory.PROGRAMMING_LANGUAGE:
            cap = runtime_registry.get_capability(self.id)
            return TopicExecutionCapability(
                runtime_supported=cap.runtime_supported,
                execution_mode=cap.execution_mode,
            )
        return TopicExecutionCapability(
            runtime_supported=False,
            execution_mode=ExecutionMode.SUBMIT_ONLY,
        )


class TechnicalCodingConfig(BaseModel):
    """
    Configuration options for the Technical Coding Round.
    All fields provide production defaults and strict validation.
    """
    enabled: bool = Field(default=False, description="Whether the technical coding round is enabled")
    jd_derived: bool = Field(
        default=False,
        description="Whether configuration was derived automatically from JD"
    )
    query_languages: Optional[List[str]] = Field(
        default=None,
        description="JD-derived query languages (e.g., sql, xquery)"
    )
    languages: List[str] = Field(
        default_factory=lambda: list(DEFAULT_LANGUAGES),
        description="Supported programming languages for this session"
    )
    difficulty: str = Field(
        default=DEFAULT_DIFFICULTY,
        description="Problem difficulty level (easy, medium, hard)"
    )
    number_of_questions: int = Field(
        default=DEFAULT_NUMBER_OF_QUESTIONS,
        ge=MIN_QUESTIONS,
        le=MAX_QUESTIONS,
        description="Number of coding questions to generate"
    )
    topics: Optional[List[str]] = Field(
        default=None,
        description="Optional preferred topics/skills (e.g., Arrays, Dynamic Programming)"
    )
    jd_topics: Optional[List[str]] = Field(
        default=None,
        description="Immutable list of canonical JD-derived topic IDs"
    )
    topic_details: Optional[List[TopicDescriptor]] = Field(
        default=None,
        description="Structured topic descriptors with provenance and context metadata"
    )
    original_technologies: Optional[List[str]] = Field(
        default=None,
        description="Original JD technology terminology preserved as question context"
    )
    non_coding_skills: Optional[List[str]] = Field(
        default=None,
        description="Non-coding/infrastructure JD skills excluded from coding question generation"
    )
    jd_experience_years: Optional[float] = Field(
        default=None,
        description="Experience requirement extracted from JD (never resume)"
    )
    questions_per_topic: int = Field(
        default=DEFAULT_QUESTIONS_PER_TOPIC,
        ge=1,
        le=5,
        description="Default number of questions per identified coding topic"
    )
    duration_minutes: Optional[int] = Field(
        default=None,
        ge=5,
        le=180,
        description="Optional time limit for the coding round in minutes"
    )

    @validator("difficulty")
    def validate_difficulty(cls, v: str) -> str:
        clean = (v or "").lower().strip()
        allowed = {d.value for d in CodingDifficulty}
        if clean not in allowed:
            raise ValueError(f"Invalid difficulty '{v}'. Allowed: {sorted(allowed)}")
        return clean

    @validator("query_languages", pre=True)
    def validate_query_languages(cls, v):
        if v is None:
            return None
        allowed_query = {"sql", "xquery"}
        cleaned: List[str] = []
        for lang in v:
            c = (lang or "").lower().strip()
            if c not in allowed_query:
                raise ValueError(f"Unsupported query language '{lang}'. Supported: {sorted(allowed_query)}")
            if c not in cleaned:
                cleaned.append(c)
        return cleaned

    @validator("languages")
    def validate_languages(cls, v: List[str], values: Dict[str, Any]) -> List[str]:
        q_langs = values.get("query_languages") or []
        is_jd_derived = bool(values.get("jd_derived"))
        if not v:
            if q_langs or is_jd_derived:
                return []
            raise ValueError("At least one programming language must be selected")
        cleaned: List[str] = []
        for lang in v:
            c = runtime_registry.validate_programming_language(lang)
            if c not in cleaned:
                cleaned.append(c)
        return cleaned

    @validator("jd_topics", pre=True)
    def normalize_jd_topics(cls, v):
        if v is None:
            return None
        if isinstance(v, list):
            cleaned: List[str] = []
            for item in v:
                c = runtime_registry.normalize_language_id(str(item))
                if c and c not in cleaned:
                    cleaned.append(c)
            return cleaned
        return v

    @validator("topics", pre=True)
    def normalize_topics(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            parts = [p.strip() for p in v.split(",") if p.strip()]
            return parts if parts else None
        if isinstance(v, list):
            parts = [str(p).strip() for p in v if str(p).strip()]
            return parts if parts else None
        return v


class TechnicalCodingSessionResponse(BaseModel):
    """API representation of a Technical Coding Session."""
    id: str
    copilot_session_id: str
    status: str
    configuration: TechnicalCodingConfig
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None


class CandidateLinkGenerationRequest(BaseModel):
    """Interviewer request to generate or regenerate a candidate link."""
    duration_minutes: Optional[int] = Field(
        default=DEFAULT_CANDIDATE_LINK_EXPIRY_MINUTES,
        ge=15,
        le=4320,
        description="Duration in minutes until candidate link expires (default 75 minutes, max 72 hours)"
    )
    expiry_hours: Optional[int] = Field(
        default=None,
        ge=1,
        le=72,
        description="Alternative duration parameter in hours"
    )


class CandidateLinkResponse(BaseModel):
    """Response returned upon generating/regenerating candidate access link."""
    session_id: str
    candidate_url: str
    candidate_token: str  # Raw token returned ONCE upon generation
    expires_at: str
    status: str
    message: str


class CandidateLinkStatusResponse(BaseModel):
    """Interviewer response inspecting candidate link status without exposing secrets."""
    session_id: str
    has_link: bool
    status: str  # ACTIVE | EXPIRED | REVOKED | NOT_GENERATED
    expires_at: Optional[str] = None
    created_at: Optional[str] = None
    revoked_at: Optional[str] = None
    is_expired: bool = False
    is_revoked: bool = False


class CandidateTokenValidationRequest(BaseModel):
    """Public candidate request to validate temporary access link."""
    token: str = Field(..., min_length=16, max_length=256, description="Candidate access token")


class CandidateQuestionExample(BaseModel):
    """Sanitized public example for a candidate coding problem."""
    input: str
    output: str
    explanation: Optional[str] = None


class CandidateQuestionResponse(BaseModel):
    """Sanitized candidate-facing coding question presentation."""
    id: str
    question_number: int
    title: str
    description: str
    input: Optional[Any] = None
    expected_output: Optional[Any] = None
    difficulty: str
    topic: Optional[str] = None
    examples: Optional[List[CandidateQuestionExample]] = None
    constraints: Optional[List[str]] = None
    expected_input_format: Optional[str] = None
    expected_output_format: Optional[str] = None
    starter_code: Optional[Dict[str, str]] = None
    programming_language: Optional[str] = None
    supported_languages: Optional[List[str]] = None
    published_at: Optional[str] = None
    is_submitted: bool = False
    submitted_at: Optional[str] = None
    submission_status: Optional[str] = None
    response_format: Optional[str] = None
    execution_mode: Optional[str] = None
    runtime_supported: Optional[bool] = None
    editor_language: Optional[str] = None


class CandidateTokenValidationResponse(BaseModel):
    """Sanitized public response confirming token validity and minimum session configuration."""
    valid: bool
    status: str
    session_id: Optional[str] = None
    candidate_name: Optional[str] = None
    languages: Optional[List[str]] = None
    query_languages: Optional[List[str]] = None
    runtime_languages: Optional[List[str]] = None
    topic_details: Optional[List[TopicDescriptor]] = None
    duration_minutes: Optional[int] = None
    started_at: Optional[str] = None
    expires_at: Optional[str] = None
    question: Optional[CandidateQuestionResponse] = None
    detail: Optional[str] = None


class AddTechnicalCodingTopicRequest(BaseModel):
    """Interviewer request to add a custom coding or technical topic to the session."""
    topic: str = Field(..., min_length=1, max_length=80, description="Topic name (e.g., Go, Elixir, DSA, System Design)")
    category: Optional[TopicCategory] = Field(default=None, description="Optional explicit topic category")
    response_format: Optional[CandidateResponseFormat] = Field(default=None, description="Optional candidate response format")


class AddTechnicalCodingTopicResponse(BaseModel):
    """Response after adding a custom topic to a Technical Coding Session."""
    topic: TopicDescriptor
    configuration: TechnicalCodingConfig


# ==============================================================================
# Phase 5: AI Coding Question Generation, Validation & Interviewer Control Schemas
# ==============================================================================

class AIGeneratedTestCase(BaseModel):
    """Test case structure generated by AI or edited by interviewer."""
    input: str = Field(..., description="Standard input string or arguments passed to function")
    expected_output: str = Field(..., description="Expected standard output or return value")
    is_hidden: bool = Field(default=False, description="Whether test case is hidden from candidate")
    explanation: Optional[str] = Field(default=None, description="Optional diagnostic rationale")


class AIGeneratedExample(BaseModel):
    """Problem example with input, output, and optional explanation."""
    input: str
    output: str
    explanation: Optional[str] = None


class AIGeneratedQuestion(BaseModel):
    """Structured question definition generated by AI matching strict JSON schema."""
    title: str = Field(..., min_length=3, max_length=255)
    description: str = Field(..., min_length=10)
    input: Optional[Any] = Field(default=None, description="Sample input data")
    expected_output: Optional[Any] = Field(default=None, description="Expected output data")
    difficulty: Optional[str] = None
    topic: Optional[str] = None
    supported_languages: List[str] = Field(default_factory=list)
    input_format: Optional[str] = None
    output_format: Optional[str] = None
    constraints: List[str] = Field(default_factory=list)
    examples: List[AIGeneratedExample] = Field(default_factory=list)
    starter_code: Dict[str, str] = Field(default_factory=dict)
    visible_test_cases: List[AIGeneratedTestCase] = Field(default_factory=list)
    hidden_test_cases: List[AIGeneratedTestCase] = Field(default_factory=list)
    solution_approach: Optional[str] = None
    expected_time_complexity: Optional[str] = None
    expected_space_complexity: Optional[str] = None
    evaluation_guidance: Optional[str] = None


class AIGeneratedQuestionBatch(BaseModel):
    """Batch of questions synthesized by AI gateway."""
    questions: List[AIGeneratedQuestion] = Field(default_factory=list)


class QuestionGenerationRequest(BaseModel):
    """Interviewer request to generate technical questions."""
    difficulty: Optional[str] = Field(default=None, description="Deprecated: ignored; difficulty is derived from JD")
    topics: Optional[List[str]] = Field(default=None, description="Specific JD-derived topics/skills to generate (2 questions each)")
    number_of_questions: Optional[int] = Field(default=None, ge=1, le=20, description="Deprecated: ignored; 2 questions per selected topic")
    languages: Optional[List[str]] = Field(default=None, description="Deprecated: ignored; derived from JD")
    custom_instructions: Optional[str] = Field(default=None, max_length=1000, description="Deprecated: ignored for JD-only enforcement")
    idempotency_key: Optional[str] = Field(default=None, max_length=128, description="Client-generated idempotency key for batch generation")


class InterviewerQuestionResponse(BaseModel):
    """Comprehensive question details for interviewer review (includes hidden tests and rubric)."""
    id: str
    session_id: str
    question_number: int
    title: str
    description: str
    input: Optional[Any] = None
    expected_output: Optional[Any] = None
    difficulty: str
    topic: Optional[str] = None
    status: str
    supported_languages: List[str]
    input_format: Optional[str] = None
    output_format: Optional[str] = None
    constraints: List[str]
    examples: List[AIGeneratedExample]
    starter_code: Dict[str, str]
    visible_test_cases: List[AIGeneratedTestCase]
    hidden_test_cases: List[AIGeneratedTestCase]
    solution_approach: Optional[str] = None
    expected_time_complexity: Optional[str] = None
    expected_space_complexity: Optional[str] = None
    evaluation_guidance: Optional[str] = None
    created_at: Optional[str] = None
    published_at: Optional[str] = None
    submission_state: str = "NOT_SUBMITTED"
    latest_submission: Optional[Dict[str, Any]] = None


class QuestionUpdateRequest(BaseModel):
    """Interviewer request to edit question details."""
    title: Optional[str] = Field(default=None, min_length=3, max_length=255)
    description: Optional[str] = Field(default=None, min_length=10)
    input: Optional[Any] = None
    expected_output: Optional[Any] = None
    difficulty: Optional[str] = None
    topic: Optional[str] = None
    constraints: Optional[List[str]] = None
    examples: Optional[List[AIGeneratedExample]] = None
    starter_code: Optional[Dict[str, str]] = None
    visible_test_cases: Optional[List[AIGeneratedTestCase]] = None
    hidden_test_cases: Optional[List[AIGeneratedTestCase]] = None
    solution_approach: Optional[str] = None
    expected_time_complexity: Optional[str] = None
    expected_space_complexity: Optional[str] = None
    evaluation_guidance: Optional[str] = None


class QuestionOrderItem(BaseModel):
    """Single question reorder mapping."""
    question_id: str
    new_question_number: int = Field(..., ge=1, le=100)


class QuestionReorderRequest(BaseModel):
    """Interviewer request to reorder questions."""
    orders: List[QuestionOrderItem] = Field(..., min_items=1)


class QuestionRecommendationResponse(BaseModel):
    """Interviewer recommendation for the next question to ask."""
    recommended_question_id: Optional[str] = None
    recommended_question_number: Optional[int] = None
    title: Optional[str] = None
    difficulty: Optional[str] = None
    topic: Optional[str] = None
    reason: str


class CodingRoundControlRequest(BaseModel):
    """Interviewer action to control round progression (pause, resume, end)."""
    action: str = Field(..., description="Action: 'pause', 'resume', or 'end'")


# ==============================================================================
# Phase 6B.3: Candidate Submission & Deterministic Grading Schemas
# ==============================================================================

MAX_SOURCE_CODE_BYTES = 50 * 1024  # 50 KB


class CandidateSubmissionRequest(BaseModel):
    """
    Candidate code submission request payload.
    Authenticated via candidate temporary access token.
    """
    token: str = Field(..., min_length=16, max_length=256, description="Candidate access token")
    question_id: Optional[str] = Field(default=None, description="Optional question ID. If omitted, uses active published question.")
    language: str = Field(..., description="Programming language")
    source_code: str = Field(..., max_length=MAX_SOURCE_CODE_BYTES, description="Candidate source code (max 50KB)")
    idempotency_key: Optional[str] = Field(default=None, max_length=128, description="Optional idempotency key for safe client retries")
    execution_contract: Optional[str] = Field(default="function", description="Execution contract: 'function' or 'stdio'")

    @validator("language")
    def validate_language(cls, v: str) -> str:
        clean = runtime_registry.normalize_language_id(v)
        if not clean:
            raise ValueError("Submission language or topic identifier cannot be empty")
        if runtime_registry.is_disallowed_submission_identifier(v):
            raise ValueError(
                f"'{v}' is not a valid programming language, query language, or conceptual topic target."
            )
        return clean

    @validator("source_code")
    def validate_source_code(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Source code cannot be empty")
        return v

    @validator("execution_contract")
    def validate_execution_contract(cls, v: Optional[str]) -> str:
        if not v:
            return ExecutionContract.FUNCTION.value
        clean = v.lower().strip()
        allowed = {ExecutionContract.FUNCTION.value, ExecutionContract.STDIO.value}
        if clean not in allowed:
            raise ValueError(f"Unsupported execution contract '{v}'. Allowed: {sorted(allowed)}")
        return clean


class CandidateSafeTestResult(BaseModel):
    """
    Candidate-safe result for an individual test case.
    Strictly excludes all hidden test inputs, expected outputs, actual outputs,
    and system tracebacks.
    """
    test_number: int
    is_hidden: bool
    passed: bool
    status: str
    executed: bool
    input: Optional[str] = None
    expected_output: Optional[str] = None
    actual_output: Optional[str] = None
    candidate_stdout: Optional[str] = None
    execution_time_ms: Optional[int] = 0
    error_message: Optional[str] = None


class CandidateSubmissionResponse(BaseModel):
    """
    Sanitized candidate submission response with explicit allowlisting.
    Never exposes internal Piston payloads, hidden test definitions,
    canonical solutions, evaluation rubrics, or interviewer telemetry.
    """
    submission_id: str
    submission_number: int
    status: str
    execution_status: Optional[str] = None
    grading_status: Optional[str] = None
    deterministic_score: Optional[int] = None
    tests_total: int = 0
    tests_passed: int = 0
    visible_tests_passed: int = 0
    visible_tests_total: int = 0
    hidden_tests_passed: int = 0
    hidden_tests_total: int = 0
    test_results: List[CandidateSafeTestResult] = Field(default_factory=list)
    error_message: Optional[str] = None
    submitted_at: Optional[str] = None
    graded_at: Optional[str] = None


# ==============================================================================
# Phase 6B.4: Asynchronous AI Qualitative Evaluation & Rubric Schemas
# ==============================================================================

class QualitativeNumericDimension(BaseModel):
    """
    Numeric evaluation dimension schema.
    Enforces 0-10 numeric score boundaries with two-decimal rounding and no explanatory text.
    """
    score: float = Field(..., ge=MIN_RUBRIC_SCORE, le=MAX_RUBRIC_SCORE, description="Evaluation score on a 0-10 numeric scale")

    @validator("score", pre=True)
    def coerce_and_validate_score(cls, v: Any) -> float:
        if v is None or isinstance(v, bool):
            raise ValueError("Score must be a numeric value between 0 and 10")
        try:
            val = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"Score must be a numeric value between {MIN_RUBRIC_SCORE} and {MAX_RUBRIC_SCORE}, got {v}")
        if val < MIN_RUBRIC_SCORE or val > MAX_RUBRIC_SCORE:
            raise ValueError(f"Score must be between {MIN_RUBRIC_SCORE} and {MAX_RUBRIC_SCORE}, got {val}")
        return round(val, 2)


class CodeQualityDimension(QualitativeNumericDimension):
    """Code Quality dimension: readability, naming, structure, maintainability."""
    pass


class ProblemSolvingDimension(QualitativeNumericDimension):
    """Problem-Solving Approach dimension: algorithm selection, correctness, decomposition, edge cases."""
    pass


class TimeComplexityDimension(QualitativeNumericDimension):
    """Time Complexity dimension: asymptotic runtime efficiency."""
    pass


class SpaceComplexityDimension(QualitativeNumericDimension):
    """Space Complexity dimension: auxiliary memory efficiency."""
    pass


class EvaluationDimensions(BaseModel):
    """Structured container for all 4 qualitative evaluation dimensions."""
    problem_solving: ProblemSolvingDimension
    code_quality: CodeQualityDimension
    time_complexity: TimeComplexityDimension
    space_complexity: SpaceComplexityDimension


class RawAIQualitativeEvaluation(BaseModel):
    """
    Complete schema for structured JSON output from LLM gateway.
    Excludes the final overall qualitative score to ensure it is calculated deterministically in backend.
    """
    dimensions: EvaluationDimensions


class QualitativeEvaluationResponse(BaseModel):
    """
    Interviewer-facing API response for qualitative AI evaluation.
    Contains deterministic backend-weighted overall score alongside dimension breakdowns.
    """
    id: str
    submission_id: str
    status: str
    code_quality_score: Optional[float] = None
    algorithmic_efficiency_score: Optional[float] = None
    edge_case_awareness_score: Optional[float] = None
    problem_solving_score: Optional[float] = None
    space_complexity_score: Optional[float] = None
    overall_qualitative_score: Optional[float] = None
    feedback: Optional[str] = None
    strengths: List[str] = Field(default_factory=list)
    weaknesses: List[str] = Field(default_factory=list)
    improvement_areas: List[str] = Field(default_factory=list)
    complexity_analysis: Dict[str, Any] = Field(default_factory=dict)
    evaluation_data: Dict[str, Any] = Field(default_factory=dict)
    token_usage: Dict[str, Any] = Field(default_factory=dict)
    duration_ms: Optional[int] = None
    error_message: Optional[str] = None
    evaluated_at: Optional[str] = None
    created_at: Optional[str] = None


class EvaluationTriggerRequest(BaseModel):
    """
    Interviewer request payload to trigger or retry qualitative evaluation.
    Rubric dimensions and weights remain strictly fixed in backend configuration.
    """
    model_config = ConfigDict(extra="forbid")

    rubric_weights: Optional[Dict[str, float]] = Field(
        default=None,
        description="Optional rubric weights. Overrides are rejected by trigger API."
    )

    @validator("rubric_weights")
    def validate_weights(cls, v: Optional[Dict[str, float]]) -> Optional[Dict[str, float]]:
        if v is not None:
            return validate_rubric_weights(v)
        return v


class SubmissionEvaluationSummaryItem(BaseModel):
    """Summary of a submission and its qualitative evaluation status."""
    submission_id: str
    submission_number: int
    submission_status: str
    deterministic_score: Optional[int] = None
    evaluation_status: Optional[str] = None
    overall_qualitative_score: Optional[float] = None
    evaluated_at: Optional[str] = None


class SessionEvaluationSummaryResponse(BaseModel):
    """Aggregate evaluation summary across submissions in a session or question."""
    session_id: str
    question_id: Optional[str] = None
    total_submissions: int = 0
    pending_evaluations: int = 0
    running_evaluations: int = 0
    completed_evaluations: int = 0
    failed_evaluations: int = 0
    average_qualitative_score: Optional[float] = None
    submissions: List[SubmissionEvaluationSummaryItem] = Field(default_factory=list)


class TechnicalCodingReportSessionSummary(BaseModel):
    """Summary of technical coding session status and problem description."""
    coding_round_status: str
    question_title: Optional[str] = None
    problem_description: Optional[str] = None
    programming_language: Optional[str] = None
    submission_attempts_count: int = 0
    latest_submission_status: Optional[str] = None


class TechnicalCodingReportDeterministicEvaluation(BaseModel):
    """Deterministic grading metrics and test case pass rates."""
    deterministic_score: Optional[int] = None
    total_test_cases: int = 0
    passed_test_cases: int = 0
    failed_test_cases: int = 0
    visible_tests_passed: int = 0
    visible_tests_total: int = 0
    hidden_tests_passed: int = 0
    hidden_tests_total: int = 0
    grading_status: Optional[str] = None


class TechnicalCodingReportQualitativeEvaluation(BaseModel):
    """AI qualitative evaluation 4-dimension rubric scores."""
    evaluation_status: str
    overall_score: Optional[float] = None
    problem_solving_score: Optional[float] = None
    code_quality_score: Optional[float] = None
    time_complexity_score: Optional[float] = None
    space_complexity_score: Optional[float] = None
    error: Optional[str] = None


class TechnicalCodingReportSubmissionHistoryItem(BaseModel):
    """Snapshot of a submission attempt in the interview report."""
    submission_id: str
    question_id: Optional[str] = None
    question_number: Optional[int] = None
    submission_number: int
    submitted_at: Optional[str] = None
    programming_language: str
    source_code: str
    status: str
    execution_status: Optional[str] = None
    grading_status: Optional[str] = None
    deterministic_score: Optional[int] = None
    total_test_cases: int = 0
    passed_test_cases: int = 0
    failed_test_cases: int = 0
    visible_tests_passed: int = 0
    visible_tests_total: int = 0
    hidden_tests_passed: int = 0
    hidden_tests_total: int = 0
    evaluation_status: Optional[str] = None
    overall_qualitative_score: Optional[float] = None


class TechnicalCodingReportQuestionSummary(BaseModel):
    """Summary of a coding problem included in the report."""
    question_id: str
    question_number: int
    title: str
    description: str
    difficulty: str
    programming_language: Optional[str] = None
    status: str


class TechnicalCodingReportQuestionAssessment(BaseModel):
    """Independent per-question coding assessment (submissions and qualitative evaluation)."""
    question_id: str
    question_number: int
    question_title: str
    problem_description: Optional[str] = None
    difficulty: Optional[str] = None
    language: Optional[str] = None
    status: str
    attempts_count: int = 0
    question_score: Optional[float] = None
    latest_submission: Optional[Dict[str, Any]] = None
    selected_submission: Optional[Dict[str, Any]] = None
    submission_history: List[TechnicalCodingReportSubmissionHistoryItem] = Field(default_factory=list)
    deterministic_evaluation: TechnicalCodingReportDeterministicEvaluation
    qualitative_evaluation: TechnicalCodingReportQualitativeEvaluation


class TechnicalCodingReportResponse(BaseModel):
    """Complete technical coding assessment report section."""
    has_technical_coding: bool = True
    session_id: str
    coding_round_status: str
    coding_round_score: Optional[float] = None
    session_summary: TechnicalCodingReportSessionSummary
    deterministic_evaluation: TechnicalCodingReportDeterministicEvaluation
    qualitative_evaluation: TechnicalCodingReportQualitativeEvaluation
    latest_submission: Optional[Dict[str, Any]] = None
    selected_submission: Optional[Dict[str, Any]] = None
    submissions: List[TechnicalCodingReportSubmissionHistoryItem] = Field(default_factory=list)
    questions: List[TechnicalCodingReportQuestionSummary] = Field(default_factory=list)
    question_reports: List[TechnicalCodingReportQuestionAssessment] = Field(default_factory=list)
    sessions: Optional[List[Dict[str, Any]]] = None



