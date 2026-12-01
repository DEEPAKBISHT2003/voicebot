"""
Unit Tests for Phase 6B.4 + Phase 2.3.14:
Qualitative AI Evaluation Configuration, 4-Dimension Rubric Weights, Score Boundaries, and Schemas.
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
    EvaluationDimensions,
    RawAIQualitativeEvaluation,
    QualitativeEvaluationResponse,
    EvaluationTriggerRequest,
)


class TestQualitativeEvaluationConfig:
    """Verifies centralized constants, timeouts, and default 4-dimension rubric weights."""

    def test_default_rubric_weights_specification(self):
        """Confirm ONLY the 4 core dimensions exist and match the finalized weights."""
        expected_keys = {
            RubricDimension.PROBLEM_SOLVING.value,
            RubricDimension.CODE_QUALITY.value,
            RubricDimension.TIME_COMPLEXITY.value,
            RubricDimension.SPACE_COMPLEXITY.value,
        }
        assert set(DEFAULT_RUBRIC_WEIGHTS.keys()) == expected_keys
        assert "best_practices" not in DEFAULT_RUBRIC_WEIGHTS
        assert DEFAULT_RUBRIC_WEIGHTS["problem_solving"] == 0.35
        assert DEFAULT_RUBRIC_WEIGHTS["code_quality"] == 0.25
        assert DEFAULT_RUBRIC_WEIGHTS["time_complexity"] == 0.20
        assert DEFAULT_RUBRIC_WEIGHTS["space_complexity"] == 0.20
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
    """Verifies strict validation of 4-dimension rubric weights."""

    def test_validate_valid_weights(self):
        custom_weights = {
            "problem_solving": 0.40,
            "code_quality": 0.20,
            "time_complexity": 0.20,
            "space_complexity": 0.20,
        }
        cleaned = validate_rubric_weights(custom_weights)
        assert cleaned == custom_weights
        assert abs(sum(cleaned.values()) - 1.0) < 1e-6

    def test_validate_missing_dimension_raises(self):
        incomplete_weights = {
            "problem_solving": 0.50,
            "code_quality": 0.25,
            "time_complexity": 0.25,
        }
        with pytest.raises(ValueError, match="Missing required rubric dimension"):
            validate_rubric_weights(incomplete_weights)

    def test_validate_non_dict_raises(self):
        with pytest.raises(ValueError, match="Rubric weights must be a dictionary"):
            validate_rubric_weights([0.35, 0.25, 0.20, 0.20])  # type: ignore

    def test_validate_out_of_bounds_weights_raise(self):
        negative_weight = dict(DEFAULT_RUBRIC_WEIGHTS)
        negative_weight["code_quality"] = -0.10
        with pytest.raises(ValueError, match="must be between 0.0 and 1.0"):
            validate_rubric_weights(negative_weight)

        excessive_weight = dict(DEFAULT_RUBRIC_WEIGHTS)
        excessive_weight["code_quality"] = 1.20
        with pytest.raises(ValueError, match="must be between 0.0 and 1.0"):
            validate_rubric_weights(excessive_weight)

    def test_validate_non_numeric_weight_raises(self):
        invalid_type = dict(DEFAULT_RUBRIC_WEIGHTS)
        invalid_type["code_quality"] = "twenty_five_percent"  # type: ignore
        with pytest.raises(ValueError, match="must be a numeric value"):
            validate_rubric_weights(invalid_type)

    def test_validate_invalid_sum_raises(self):
        sum_too_low = {
            "problem_solving": 0.20,
            "code_quality": 0.20,
            "time_complexity": 0.20,
            "space_complexity": 0.20,
        }
        with pytest.raises(ValueError, match="must sum to 1.0"):
            validate_rubric_weights(sum_too_low)

        sum_too_high = {
            "problem_solving": 0.40,
            "code_quality": 0.30,
            "time_complexity": 0.20,
            "space_complexity": 0.25,
        }
        with pytest.raises(ValueError, match="must sum to 1.0"):
            validate_rubric_weights(sum_too_high)


class TestDeterministicWeightedScoreCalculation:
    """Verifies backend mathematical calculation of 4-dimension question score."""

    def test_perfect_score_calculation(self):
        scores = {dim.value: 10 for dim in RubricDimension}
        assert calculate_weighted_score(scores) == 10.0

    def test_zero_score_calculation(self):
        scores = {dim.value: 0 for dim in RubricDimension}
        assert calculate_weighted_score(scores) == 0.0

    def test_mixed_scores_calculation_two_decimal_precision(self):
        """
        problem_solving (35%): 9 -> 3.15
        code_quality (25%): 8 -> 2.00
        time_complexity (20%): 7 -> 1.40
        space_complexity (20%): 6 -> 1.20
        Sum = 7.75
        """
        scores = {
            "problem_solving": 9,
            "code_quality": 8,
            "time_complexity": 7,
            "space_complexity": 6,
        }
        assert calculate_weighted_score(scores) == 7.75

    def test_two_decimal_rounding_consistency(self):
        scores = {
            "problem_solving": 8.33,
            "code_quality": 7.77,
            "time_complexity": 9.11,
            "space_complexity": 6.49,
        }
        # 8.33*0.35 + 7.77*0.25 + 9.11*0.20 + 6.49*0.20 = 2.9155 + 1.9425 + 1.822 + 1.298 = 7.978 -> 7.98
        assert calculate_weighted_score(scores) == 7.98

    def test_out_of_bounds_scores_raise_validation_error(self):
        with pytest.raises(ValueError, match="must be between 0 and 10"):
            calculate_weighted_score({
                "problem_solving": 10,
                "code_quality": 11,
                "time_complexity": 10,
                "space_complexity": 10,
            })

        with pytest.raises(ValueError, match="must be between 0 and 10"):
            calculate_weighted_score({
                "problem_solving": 8,
                "code_quality": -1,
                "time_complexity": 8,
                "space_complexity": 8,
            })

    def test_non_numeric_or_bool_score_raises(self):
        with pytest.raises(ValueError, match="must be numeric"):
            calculate_weighted_score({
                "problem_solving": True,  # type: ignore
                "code_quality": 8,
                "time_complexity": 8,
                "space_complexity": 8,
            })

    def test_custom_rubric_weights_calculation(self):
        custom_weights = {
            "problem_solving": 0.50,
            "code_quality": 0.50,
            "time_complexity": 0.0,
            "space_complexity": 0.0,
        }
        scores = {
            "problem_solving": 6,
            "code_quality": 8,
            "time_complexity": 2,
            "space_complexity": 2,
        }
        assert calculate_weighted_score(scores, weights=custom_weights) == 7.0

    def test_missing_dimension_score_raises(self):
        incomplete_scores = {
            "problem_solving": 8,
            "code_quality": 8,
            "space_complexity": 8,
        }
        with pytest.raises(ValueError, match="Missing score for dimension"):
            calculate_weighted_score(incomplete_scores)

    def test_scale_100_calculation(self):
        scores = {
            "problem_solving": 9,
            "code_quality": 8,
            "time_complexity": 7,
            "space_complexity": 6,
        }
        assert calculate_weighted_score(scores, scale=100) == 77.5


class TestQualitativeDimensionSchemas:
    """Verifies Pydantic schemas for the 4 numeric evaluation dimensions (no explanations)."""

    def test_dimension_valid_without_explanation(self):
        dim = CodeQualityDimension(score=8)
        assert dim.score == 8.0

        ps = ProblemSolvingDimension(score=8.5)
        assert ps.score == 8.5

        tc = TimeComplexityDimension(score=9)
        assert tc.score == 9.0

        sc = SpaceComplexityDimension(score=7)
        assert sc.score == 7.0

    def test_score_boundary_enforcement(self):
        with pytest.raises(ValidationError):
            CodeQualityDimension(score=-1)

        with pytest.raises(ValidationError):
            CodeQualityDimension(score=11)

        with pytest.raises(ValidationError):
            CodeQualityDimension(score=True)  # type: ignore


class TestContainerSchemas:
    """Verifies 4-dimension RawAIQualitativeEvaluation and report/trigger schemas."""

    def test_raw_ai_qualitative_evaluation_schema_parsing(self):
        raw_payload = {
            "dimensions": {
                "problem_solving": {"score": 9},
                "code_quality": {"score": 8},
                "time_complexity": {"score": 9},
                "space_complexity": {"score": 8},
            }
        }
        parsed = RawAIQualitativeEvaluation(**raw_payload)
        assert parsed.dimensions.problem_solving.score == 9.0
        assert parsed.dimensions.code_quality.score == 8.0
        assert parsed.dimensions.time_complexity.score == 9.0
        assert parsed.dimensions.space_complexity.score == 8.0

    def test_qualitative_evaluation_response_serialization(self):
        resp = QualitativeEvaluationResponse(
            id="eval-1234",
            submission_id="sub-5678",
            status="COMPLETED",
            problem_solving_score=9,
            code_quality_score=8,
            algorithmic_efficiency_score=9,
            space_complexity_score=8,
            overall_qualitative_score=8.55,
            duration_ms=2350,
            evaluated_at="2026-11-19T12:00:00Z",
        )
        dumped = resp.model_dump() if hasattr(resp, "model_dump") else resp.dict()
        assert dumped["submission_id"] == "sub-5678"
        assert dumped["status"] == "COMPLETED"
        assert dumped["overall_qualitative_score"] == 8.55

    def test_evaluation_trigger_request_validation(self):
        req_none = EvaluationTriggerRequest()
        assert req_none.rubric_weights is None

        custom_valid = {
            "problem_solving": 0.25,
            "code_quality": 0.25,
            "time_complexity": 0.25,
            "space_complexity": 0.25,
        }
        req_custom = EvaluationTriggerRequest(rubric_weights=custom_valid)
        assert req_custom.rubric_weights is not None
        assert abs(sum(req_custom.rubric_weights.values()) - 1.0) < 1e-6

        with pytest.raises(ValidationError):
            EvaluationTriggerRequest(rubric_weights={"code_quality": 0.99})
