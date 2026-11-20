from typing import List, Optional, Dict, Any, Union
from pydantic import BaseModel, Field, validator, ConfigDict
from services.copilot.src.technical_coding.constants import (
    DEFAULT_LANGUAGES,
    DEFAULT_DIFFICULTY,
    DEFAULT_NUMBER_OF_QUESTIONS,
    MIN_QUESTIONS,
    MAX_QUESTIONS,
    DEFAULT_DURATION_MINUTES,
    CodingDifficulty,
    ProgrammingLanguage,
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


class TechnicalCodingConfig(BaseModel):
    """
    Configuration options for the Technical Coding Round.
    All fields provide production defaults and strict validation.
    """
    enabled: bool = Field(default=False, description="Whether the technical coding round is enabled")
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

    @validator("languages")
    def validate_languages(cls, v: List[str]) -> List[str]:
        if not v:
            raise ValueError("At least one programming language must be selected")
        allowed = {l.value for l in ProgrammingLanguage}
        cleaned: List[str] = []
        for lang in v:
            c = (lang or "").lower().strip()
            if c not in allowed:
                raise ValueError(f"Unsupported language '{lang}'. Supported: {sorted(allowed)}")
            if c not in cleaned:
                cleaned.append(c)
        return cleaned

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
        default=120,
        ge=15,
        le=4320,
        description="Duration in minutes until candidate link expires (default 120 = 2 hours, max 72 hours)"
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
    published_at: Optional[str] = None


class CandidateTokenValidationResponse(BaseModel):
    """Sanitized public response confirming token validity and minimum session configuration."""
    valid: bool
    status: str
    session_id: Optional[str] = None
    candidate_name: Optional[str] = None
    languages: Optional[List[str]] = None
    duration_minutes: Optional[int] = None
    started_at: Optional[str] = None
    expires_at: Optional[str] = None
    question: Optional[CandidateQuestionResponse] = None
    detail: Optional[str] = None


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
    supported_languages: List[str] = Field(default_factory=lambda: ["python", "javascript"])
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
    difficulty: Optional[str] = Field(default=None, description="Override difficulty: easy, medium, hard")
    topics: Optional[List[str]] = Field(default=None, description="Specific topics/skills to emphasize")
    number_of_questions: Optional[int] = Field(default=None, ge=1, le=5, description="Number of questions (1-5)")
    languages: Optional[List[str]] = Field(default=None, description="Target languages (python, javascript)")
    custom_instructions: Optional[str] = Field(default=None, max_length=1000, description="Optional interviewer guidance")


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
    language: str = Field(..., description="Programming language: python or javascript")
    source_code: str = Field(..., max_length=MAX_SOURCE_CODE_BYTES, description="Candidate source code (max 50KB)")
    idempotency_key: Optional[str] = Field(default=None, max_length=128, description="Optional idempotency key for safe client retries")
    execution_contract: Optional[str] = Field(default="function", description="Execution contract: 'function' or 'stdio'")

    @validator("language")
    def validate_language(cls, v: str) -> str:
        clean = (v or "").lower().strip()
        allowed = {ProgrammingLanguage.PYTHON.value, ProgrammingLanguage.JAVASCRIPT.value}
        if clean not in allowed:
            raise ValueError(f"Unsupported programming language '{v}'. Allowed: {sorted(allowed)}")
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

class QualitativeStandardDimension(BaseModel):
    """
    Standard evaluation dimension schema (Code Quality, Problem-Solving, Best Practices).
    Enforces 0-10 integer score boundaries, detailed explanation, evidence, and suggestions.
    """
    score: int = Field(..., ge=MIN_RUBRIC_SCORE, le=MAX_RUBRIC_SCORE, description="Evaluation score on a 0-10 integer scale")
    explanation: str = Field(..., min_length=1, description="Detailed qualitative assessment explaining the score")
    evidence: Optional[str] = Field(default=None, description="Direct code excerpts or observations from candidate submission")
    suggestions: List[str] = Field(default_factory=list, description="Actionable improvement suggestions")

    @validator("score", pre=True)
    def coerce_and_validate_score(cls, v: Any) -> int:
        if v is None:
            raise ValueError("Score cannot be None")
        try:
            val = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"Score must be a numeric value between {MIN_RUBRIC_SCORE} and {MAX_RUBRIC_SCORE}, got {v}")
        if val < MIN_RUBRIC_SCORE or val > MAX_RUBRIC_SCORE:
            raise ValueError(f"Score must be between {MIN_RUBRIC_SCORE} and {MAX_RUBRIC_SCORE}, got {val}")
        return int(round(val))


class ComplexityDimension(BaseModel):
    """
    Asymptotic complexity evaluation dimension (Time Complexity, Space Complexity).
    Includes Big-O asymptotic notations, explanations, and suggestions.
    """
    score: int = Field(..., ge=MIN_RUBRIC_SCORE, le=MAX_RUBRIC_SCORE, description="Evaluation score on a 0-10 integer scale")
    expected: Optional[str] = Field(default=None, description="Expected optimal complexity (e.g., O(N))")
    estimated: Optional[str] = Field(default=None, description="Candidate implementation estimated complexity (e.g., O(N^2))")
    explanation: str = Field(..., min_length=1, description="Detailed explanation of asymptotic analysis")
    suggestions: List[str] = Field(default_factory=list, description="Actionable optimization suggestions")

    @validator("score", pre=True)
    def coerce_and_validate_score(cls, v: Any) -> int:
        if v is None:
            raise ValueError("Score cannot be None")
        try:
            val = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"Score must be a numeric value between {MIN_RUBRIC_SCORE} and {MAX_RUBRIC_SCORE}, got {v}")
        if val < MIN_RUBRIC_SCORE or val > MAX_RUBRIC_SCORE:
            raise ValueError(f"Score must be between {MIN_RUBRIC_SCORE} and {MAX_RUBRIC_SCORE}, got {val}")
        return int(round(val))


class CodeQualityDimension(QualitativeStandardDimension):
    """Code Quality dimension: readability, naming, structure, maintainability."""
    pass


class ProblemSolvingDimension(QualitativeStandardDimension):
    """Problem-Solving Approach dimension: algorithm selection, correctness, decomposition, edge cases."""
    pass


class TimeComplexityDimension(ComplexityDimension):
    """Time Complexity dimension: asymptotic runtime, bottlenecks, unnecessary loops."""
    pass


class SpaceComplexityDimension(ComplexityDimension):
    """Space Complexity dimension: auxiliary memory usage, data structure overhead."""
    pass


class BestPracticesDimension(QualitativeStandardDimension):
    """Best Practices dimension: idiomatic language conventions, error handling, clean abstractions."""
    pass


class EvaluationDimensions(BaseModel):
    """Structured container for all 5 qualitative evaluation dimensions."""
    code_quality: CodeQualityDimension
    problem_solving: ProblemSolvingDimension
    time_complexity: TimeComplexityDimension
    space_complexity: SpaceComplexityDimension
    best_practices: BestPracticesDimension


class OverallQualitativeAssessment(BaseModel):
    """Executive qualitative summary generated by AI evaluation."""
    strengths: List[str] = Field(default_factory=list, description="Candidate key strengths identified in code")
    weaknesses: List[str] = Field(default_factory=list, description="Candidate weaknesses identified in code")
    improvement_areas: List[str] = Field(default_factory=list, description="Targeted areas for engineering improvement")
    interviewer_feedback: Optional[str] = Field(default=None, description="Concise briefing summary tailored for the interviewer")


class RawAIQualitativeEvaluation(BaseModel):
    """
    Complete schema for structured JSON output from LLM gateway.
    Excludes the final overall qualitative score to ensure it is calculated deterministically in backend.
    """
    dimensions: EvaluationDimensions
    overall_assessment: OverallQualitativeAssessment


class QualitativeEvaluationResponse(BaseModel):
    """
    Interviewer-facing API response for qualitative AI evaluation.
    Contains deterministic backend-weighted overall score alongside dimension breakdowns.
    """
    id: str
    submission_id: str
    status: str
    code_quality_score: Optional[int] = None
    algorithmic_efficiency_score: Optional[int] = None
    edge_case_awareness_score: Optional[int] = None
    problem_solving_score: Optional[int] = None
    space_complexity_score: Optional[int] = None
    overall_qualitative_score: Optional[int] = None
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
    overall_qualitative_score: Optional[int] = None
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




