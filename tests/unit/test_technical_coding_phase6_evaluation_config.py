"""
Unit Tests for Phase 6B.4 Sub-Phases 6B.4.1 & 6B.4.2:
Qualitative AI Evaluation Configuration, Rubric Weights, Score Boundaries, and Schemas.

Verifies:
1. Default rubric weights and dimension definitions.
2. Rubric weight validation (completeness, range, 100% sum).
3. Deterministic backend weighted score calculation and clamping.
4. Score boundaries (0-10) across all 5 evaluation dimensions.
5. Complexity dimension asymptotic analysis validation.
6. Overall qualitative assessment schema structure.
7. Raw LLM evaluation response schema parsing.
8. QualitativeEvaluationResponse serialization.
9. EvaluationTriggerRequest payload validation.
10. Configuration timeouts and settings defaults.
"""

import pytest
from pydantic import ValidationError

from services.copilot.src.core.config import Settings
from services.copilot.src.technical_coding.constants import (
    MIN_RUBRIC_SCORE,
    MAX_RUBRIC_SCORE,
    TECHNICAL_EVALUATION_TIMEOUT_SECONDS,
    STALE_EVALUATION_TIMEOUT_SECONDS,
    RubricDimension,
    DEFAULT_RUBRIC_WEIGHTS,
    validate_rubric_weights,
    calculate_weighted_score,
)
from services.copilot.src.technical_coding.schemas import (
    CodeQualityDimension,
    ProblemSolvingDimension,
    TimeComplexityDimension,
    SpaceComplexityDimension,
    BestPracticesDimension,
    EvaluationDimensions,
    OverallQualitativeAssessment,
    RawAIQualitativeEvaluation,
    QualitativeEvaluationResponse,
    EvaluationTriggerRequest,
)


class TestQualitativeEvaluationConfig:
    """Verifies centralized constants, timeouts, and default rubric weights."""

    def test_default_rubric_weights_specification(self):
        """Confirm all 5 core dimensions exist and match the approved distribution."""
        expected_keys = {
            RubricDimension.CODE_QUALITY.value,
            RubricDimension.PROBLEM_SOLVING.value,
            RubricDimension.TIME_COMPLEXITY.value,
            RubricDimension.SPACE_COMPLEXITY.value,
            RubricDimension.BEST_PRACTICES.value,
        }
        assert set(DEFAULT_RUBRIC_WEIGHTS.keys()) == expected_keys
        assert DEFAULT_RUBRIC_WEIGHTS["code_quality"] == 0.20
        assert DEFAULT_RUBRIC_WEIGHTS["problem_solving"] == 0.25
        assert DEFAULT_RUBRIC_WEIGHTS["time_complexity"] == 0.20
        assert DEFAULT_RUBRIC_WEIGHTS["space_complexity"] == 0.15
        assert DEFAULT_RUBRIC_WEIGHTS["best_practices"] == 0.20
        assert abs(sum(DEFAULT_RUBRIC_WEIGHTS.values()) - 1.0) < 1e-6

    def test_timeout_constants_and_settings(self):
        """Confirm default timeouts match 30s for evaluation and 90s for stale sweeper."""
        assert TECHNICAL_EVALUATION_TIMEOUT_SECONDS == 30.0
        assert STALE_EVALUATION_TIMEOUT_SECONDS == 90.0
        assert Settings.TECHNICAL_EVALUATION_TIMEOUT_SECONDS == 30.0
        assert Settings.STALE_EVALUATION_TIMEOUT_SECONDS == 90.0
        assert MIN_RUBRIC_SCORE == 0
        assert MAX_RUBRIC_SCORE == 10


class TestRubricWeightValidation:
    """Verifies strict validation of rubric weights."""

    def test_validate_valid_weights(self):
        """Valid weights summing to 1.0 return cleaned float dictionary."""
        custom_weights = {
            "code_quality": 0.30,
            "problem_solving": 0.20,
            "time_complexity": 0.20,
            "space_complexity": 0.10,
            "best_practices": 0.20,
        }
        cleaned = validate_rubric_weights(custom_weights)
        assert cleaned == custom_weights
        assert abs(sum(cleaned.values()) - 1.0) < 1e-6

    def test_validate_missing_dimension_raises(self):
        """Missing any required dimension raises ValueError."""
        incomplete_weights = {
            "code_quality": 0.25,
            "problem_solving": 0.25,
            "time_complexity": 0.25,
            "space_complexity": 0.25,
            # best_practices missing
        }
        with pytest.raises(ValueError, match="Missing required rubric dimension"):
            validate_rubric_weights(incomplete_weights)

    def test_validate_non_dict_raises(self):
        """Non-dictionary argument raises ValueError."""
        with pytest.raises(ValueError, match="Rubric weights must be a dictionary"):
            validate_rubric_weights([0.2, 0.2, 0.2, 0.2, 0.2])  # type: ignore

    def test_validate_out_of_bounds_weights_raise(self):
        """Weight less than 0.0 or greater than 1.0 raises ValueError."""
        negative_weight = dict(DEFAULT_RUBRIC_WEIGHTS)
        negative_weight["code_quality"] = -0.10
        with pytest.raises(ValueError, match="must be between 0.0 and 1.0"):
            validate_rubric_weights(negative_weight)

        excessive_weight = dict(DEFAULT_RUBRIC_WEIGHTS)
        excessive_weight["code_quality"] = 1.20
        with pytest.raises(ValueError, match="must be between 0.0 and 1.0"):
            validate_rubric_weights(excessive_weight)

    def test_validate_non_numeric_weight_raises(self):
        """Non-numeric weight value raises ValueError."""
        invalid_type = dict(DEFAULT_RUBRIC_WEIGHTS)
        invalid_type["code_quality"] = "twenty_percent"  # type: ignore
        with pytest.raises(ValueError, match="must be a numeric value"):
            validate_rubric_weights(invalid_type)

    def test_validate_invalid_sum_raises(self):
        """Weights not summing to 1.0 raise ValueError."""
        sum_too_low = {
            "code_quality": 0.10,
            "problem_solving": 0.20,
            "time_complexity": 0.20,
            "space_complexity": 0.15,
            "best_practices": 0.20,
        }  # sums to 0.85
        with pytest.raises(ValueError, match="must sum to 1.0"):
            validate_rubric_weights(sum_too_low)

        sum_too_high = {
            "code_quality": 0.30,
            "problem_solving": 0.30,
            "time_complexity": 0.20,
            "space_complexity": 0.15,
            "best_practices": 0.20,
        }  # sums to 1.15
        with pytest.raises(ValueError, match="must sum to 1.0"):
            validate_rubric_weights(sum_too_high)


class TestDeterministicWeightedScoreCalculation:
    """Verifies backend mathematical calculation of overall qualitative score."""

    def test_perfect_score_calculation(self):
        """All 10s across dimensions results in overall score of 10."""
        scores = {dim.value: 10 for dim in RubricDimension}
        total = calculate_weighted_score(scores)
        assert total == 10

    def test_zero_score_calculation(self):
        """All 0s across dimensions results in overall score of 0."""
        scores = {dim.value: 0 for dim in RubricDimension}
        total = calculate_weighted_score(scores)
        assert total == 0

    def test_mixed_scores_calculation(self):
        """
        Verify exact weighted calculation:
        code_quality (20%): 8 -> 1.6
        problem_solving (25%): 9 -> 2.25
        time_complexity (20%): 7 -> 1.4
        space_complexity (15%): 6 -> 0.90
        best_practices (20%): 8 -> 1.6
        Sum = 7.75 -> round to 8
        """
        scores = {
            "code_quality": 8,
            "problem_solving": 9,
            "time_complexity": 7,
            "space_complexity": 6,
            "best_practices": 8,
        }
        total = calculate_weighted_score(scores)
        assert total == 8

    def test_score_clamping_for_out_of_bounds_inputs(self):
        """Raw scores exceeding 10 are clamped to 10; scores below 0 clamped to 0."""
        scores = {
            "code_quality": 15,  # clamped to 10
            "problem_solving": 10,
            "time_complexity": 10,
            "space_complexity": 10,
            "best_practices": 10,
        }
        assert calculate_weighted_score(scores) == 10

        scores_neg = {
            "code_quality": -5,  # clamped to 0
            "problem_solving": 0,
            "time_complexity": 0,
            "space_complexity": 0,
            "best_practices": 0,
        }
        assert calculate_weighted_score(scores_neg) == 0

    def test_custom_rubric_weights_calculation(self):
        """Calculation respects custom rubric weights."""
        custom_weights = {
            "code_quality": 0.50,
            "problem_solving": 0.50,
            "time_complexity": 0.0,
            "space_complexity": 0.0,
            "best_practices": 0.0,
        }
        scores = {
            "code_quality": 8,
            "problem_solving": 6,
            "time_complexity": 2,
            "space_complexity": 2,
            "best_practices": 2,
        }
        # 8 * 0.5 + 6 * 0.5 = 7.0
        assert calculate_weighted_score(scores, weights=custom_weights) == 7

    def test_missing_dimension_score_raises(self):
        """Missing score for any dimension raises ValueError."""
        incomplete_scores = {
            "code_quality": 8,
            "problem_solving": 8,
            # time_complexity missing
            "space_complexity": 8,
            "best_practices": 8,
        }
        with pytest.raises(ValueError, match="Missing score for dimension"):
            calculate_weighted_score(incomplete_scores)

    def test_scale_100_calculation(self):
        """Supports optional scaling to 0-100 range."""
        scores = {
            "code_quality": 8,
            "problem_solving": 9,
            "time_complexity": 7,
            "space_complexity": 6,
            "best_practices": 8,
        }  # 7.75 * 10 = 77.5 -> round to 78
        total = calculate_weighted_score(scores, scale=100)
        assert total == 78


class TestQualitativeDimensionSchemas:
    """Verifies Pydantic schemas for the 5 evaluation dimensions."""

    def test_code_quality_dimension_valid(self):
        """Valid code quality payload parses successfully."""
        dim = CodeQualityDimension(
            score=8,
            explanation="Modular helper functions with descriptive naming.",
            evidence="def _parse_input(raw: str) -> List[int]:",
            suggestions=["Add type annotations to kwargs."],
        )
        assert dim.score == 8
        assert "Modular" in dim.explanation
        assert dim.evidence is not None
        assert len(dim.suggestions) == 1

    def test_score_boundary_enforcement(self):
        """Scores < 0 or > 10 fail schema validation."""
        with pytest.raises(ValidationError):
            CodeQualityDimension(score=-1, explanation="Negative score")

        with pytest.raises(ValidationError):
            CodeQualityDimension(score=11, explanation="Excessive score")

    def test_score_float_coercion(self):
        """Float score is safely coerced and rounded to integer."""
        dim1 = ProblemSolvingDimension(score=8.4, explanation="Good approach")
        assert dim1.score == 8

        dim2 = ProblemSolvingDimension(score=8.6, explanation="Great approach")
        assert dim2.score == 9

    def test_time_complexity_dimension_valid(self):
        """Time complexity dimension captures asymptotic Big-O notations."""
        dim = TimeComplexityDimension(
            score=9,
            expected="O(N)",
            estimated="O(N)",
            explanation="Linear single pass over input array with O(1) hash map operations.",
            suggestions=["Could terminate early if target found immediately."],
        )
        assert dim.score == 9
        assert dim.expected == "O(N)"
        assert dim.estimated == "O(N)"
        assert len(dim.suggestions) == 1

    def test_space_complexity_dimension_valid(self):
        """Space complexity dimension captures memory overhead analysis."""
        dim = SpaceComplexityDimension(
            score=7,
            expected="O(1)",
            estimated="O(N)",
            explanation="Candidate allocated extra lookup table instead of two-pointer in-place traversal.",
            suggestions=["Use two pointers to achieve O(1) auxiliary space."],
        )
        assert dim.score == 7
        assert dim.expected == "O(1)"
        assert dim.estimated == "O(N)"

    def test_best_practices_dimension_valid(self):
        """Best practices dimension captures idiom and hygiene analysis."""
        dim = BestPracticesDimension(
            score=9,
            explanation="Clean Pythonic idioms, appropriate exception handling, and no global state.",
            evidence="with open(...) as f:",
            suggestions=[],
        )
        assert dim.score == 9
        assert dim.suggestions == []

    def test_empty_explanation_raises(self):
        """Empty explanation string fails validation."""
        with pytest.raises(ValidationError):
            BestPracticesDimension(score=8, explanation="")


class TestOverallAssessmentAndContainerSchemas:
    """Verifies combined container schemas and response schemas."""

    def test_overall_qualitative_assessment_schema(self):
        """OverallQualitativeAssessment validates lists of strings and feedback."""
        oa = OverallQualitativeAssessment(
            strengths=["Optimal time complexity", "Clean variable names"],
            weaknesses=["Missing boundary check on empty list"],
            improvement_areas=["Add docstrings"],
            interviewer_feedback="Strong candidate with solid algorithmic foundations.",
        )
        assert len(oa.strengths) == 2
        assert len(oa.weaknesses) == 1
        assert "Strong candidate" in (oa.interviewer_feedback or "")

    def test_raw_ai_qualitative_evaluation_schema_parsing(self):
        """RawAIQualitativeEvaluation successfully parses complete raw LLM JSON payload."""
        raw_payload = {
            "dimensions": {
                "code_quality": {
                    "score": 8,
                    "explanation": "Clear readability and structure.",
                    "evidence": "def solution():",
                    "suggestions": ["Refactor loop."],
                },
                "problem_solving": {
                    "score": 9,
                    "explanation": "Optimal algorithmic choice.",
                    "evidence": "seen.add(x)",
                    "suggestions": [],
                },
                "time_complexity": {
                    "score": 9,
                    "expected": "O(N)",
                    "estimated": "O(N)",
                    "explanation": "Linear time.",
                    "suggestions": [],
                },
                "space_complexity": {
                    "score": 8,
                    "expected": "O(N)",
                    "estimated": "O(N)",
                    "explanation": "Linear auxiliary memory.",
                    "suggestions": [],
                },
                "best_practices": {
                    "score": 9,
                    "explanation": "Idiomatic conventions followed.",
                    "evidence": "if not nums: return",
                    "suggestions": [],
                },
            },
            "overall_assessment": {
                "strengths": ["Clean logic", "Optimal complexity"],
                "weaknesses": ["Minor edge case missing"],
                "improvement_areas": ["Docstrings"],
                "interviewer_feedback": "Candidate is recommended for next round.",
            },
        }

        parsed = RawAIQualitativeEvaluation(**raw_payload)
        assert parsed.dimensions.code_quality.score == 8
        assert parsed.dimensions.problem_solving.score == 9
        assert parsed.dimensions.time_complexity.estimated == "O(N)"
        assert parsed.dimensions.space_complexity.score == 8
        assert parsed.dimensions.best_practices.score == 9
        assert len(parsed.overall_assessment.strengths) == 2

    def test_qualitative_evaluation_response_serialization(self):
        """QualitativeEvaluationResponse serializes complete API response model."""
        resp = QualitativeEvaluationResponse(
            id="eval-1234",
            submission_id="sub-5678",
            status="COMPLETED",
            code_quality_score=8,
            algorithmic_efficiency_score=9,
            edge_case_awareness_score=9,
            problem_solving_score=9,
            space_complexity_score=8,
            overall_qualitative_score=9,
            feedback="Great implementation overall.",
            strengths=["Optimal complexity", "Clean naming"],
            weaknesses=[],
            improvement_areas=["Add docstrings"],
            complexity_analysis={"time": "O(N)", "space": "O(N)"},
            evaluation_data={"version": "1.0"},
            duration_ms=2350,
            evaluated_at="2026-11-19T12:00:00Z",
        )
        dumped = resp.model_dump() if hasattr(resp, "model_dump") else resp.dict()
        assert dumped["submission_id"] == "sub-5678"
        assert dumped["status"] == "COMPLETED"
        assert dumped["overall_qualitative_score"] == 9
        assert dumped["duration_ms"] == 2350

    def test_evaluation_trigger_request_validation(self):
        """EvaluationTriggerRequest validates optional custom rubric weights."""
        req_none = EvaluationTriggerRequest()
        assert req_none.rubric_weights is None

        custom_valid = {
            "code_quality": 0.20,
            "problem_solving": 0.20,
            "time_complexity": 0.20,
            "space_complexity": 0.20,
            "best_practices": 0.20,
        }
        req_custom = EvaluationTriggerRequest(rubric_weights=custom_valid)
        assert req_custom.rubric_weights is not None
        assert abs(sum(req_custom.rubric_weights.values()) - 1.0) < 1e-6

        with pytest.raises(ValidationError):
            EvaluationTriggerRequest(rubric_weights={"code_quality": 0.99})

