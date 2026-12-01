import re
from typing import List, Dict, Any, Tuple, Optional
from services.copilot.src.technical_coding.constants import (
    CodingDifficulty,
    ProgrammingLanguage,
)

MAX_TITLE_LENGTH = 255
MAX_DESCRIPTION_LENGTH = 10000
MAX_TEST_CASES = 50
MAX_STARTER_CODE_LENGTH = 5000


class QuestionValidationError(ValueError):
    """Raised when a question fails structural or quality validation."""
    pass


class QuestionValidator:
    """
    Validates technical coding questions before saving or publishing.
    Ensures question description, examples, test cases, and starter code
    meet production criteria without executing code in FastAPI.
    """

    @classmethod
    def validate_question_data(
        cls,
        title: str,
        description: str,
        difficulty: str,
        question_data: Dict[str, Any],
        supported_languages: Optional[List[str]] = None,
        existing_titles: Optional[List[str]] = None,
        current_question_id: Optional[str] = None,
    ) -> Tuple[bool, List[str]]:
        """
        Validates all fields of a technical coding question.
        Returns: (is_valid, list_of_error_messages)
        """
        errors: List[str] = []

        # 1. Title validation
        clean_title = (title or "").strip()
        if not clean_title:
            errors.append("Question title cannot be empty.")
        elif len(clean_title) < 3:
            errors.append("Question title must be at least 3 characters.")
        elif len(clean_title) > MAX_TITLE_LENGTH:
            errors.append(f"Question title cannot exceed {MAX_TITLE_LENGTH} characters.")

        # Duplicate title check within session
        if existing_titles and clean_title:
            clean_title_lower = clean_title.lower()
            if any(clean_title_lower == (t or "").strip().lower() for t in existing_titles):
                errors.append(f"A question with the title '{clean_title}' already exists in this session.")

        # 2. Description validation
        clean_desc = (description or "").strip()
        if not clean_desc:
            errors.append("Question description cannot be empty.")
        elif len(clean_desc) < 20:
            errors.append("Question description must provide sufficient detail (at least 20 characters).")
        elif len(clean_desc) > MAX_DESCRIPTION_LENGTH:
            errors.append(f"Question description cannot exceed {MAX_DESCRIPTION_LENGTH} characters.")

        # 3. Difficulty validation (defaults to 'medium' if omitted)
        clean_diff = (difficulty or "medium").strip().lower()
        allowed_diffs = {d.value for d in CodingDifficulty}
        if clean_diff not in allowed_diffs:
            errors.append(f"Invalid difficulty '{difficulty}'. Allowed: {sorted(allowed_diffs)}")

        # 4. Question Data & Structure
        q_data = question_data or {}
        if not isinstance(q_data, dict):
            errors.append("Question metadata must be a valid object.")
            return False, errors

        # 5. Input and Expected Output validation
        if "input" in q_data and q_data.get("input") is None:
            errors.append("Question input cannot be None.")
        if "expected_output" in q_data and q_data.get("expected_output") is None:
            errors.append("Question expected output cannot be None.")

        # 5. Language support & starter code (optional)
        starter_code = q_data.get("starter_code")
        if starter_code and isinstance(starter_code, dict):
            for lang, code_template in starter_code.items():
                if code_template and len(str(code_template)) > MAX_STARTER_CODE_LENGTH:
                    errors.append(f"Starter code for '{lang}' exceeds maximum length ({MAX_STARTER_CODE_LENGTH} characters).")

        # 6. Examples validation (optional)
        examples = q_data.get("examples") or []
        if examples and isinstance(examples, list):
            for idx, ex in enumerate(examples, 1):
                if not isinstance(ex, dict):
                    errors.append(f"Example {idx} is not a valid object.")
                    continue
                if ex.get("input") is None or str(ex.get("input")).strip() == "":
                    errors.append(f"Example {idx} missing required 'input'.")
                if ex.get("output") is None or str(ex.get("output")).strip() == "":
                    errors.append(f"Example {idx} missing required 'output'.")

        # 7. Test cases validation (optional)
        visible_tests = q_data.get("visible_test_cases") or []
        hidden_tests = q_data.get("hidden_test_cases") or []

        if visible_tests and isinstance(visible_tests, list):
            for idx, vt in enumerate(visible_tests, 1):
                if not isinstance(vt, dict):
                    errors.append(f"Visible test case {idx} is invalid.")
                    continue
                if vt.get("input") is None:
                    errors.append(f"Visible test case {idx} missing 'input'.")
                if vt.get("expected_output") is None:
                    errors.append(f"Visible test case {idx} missing 'expected_output'.")

        if hidden_tests and isinstance(hidden_tests, list):
            for idx, ht in enumerate(hidden_tests, 1):
                if not isinstance(ht, dict):
                    errors.append(f"Hidden test case {idx} is invalid.")
                    continue
                if ht.get("input") is None:
                    errors.append(f"Hidden test case {idx} missing 'input'.")
                if ht.get("expected_output") is None:
                    errors.append(f"Hidden test case {idx} missing 'expected_output'.")

        total_tests = (len(visible_tests) if isinstance(visible_tests, list) else 0) + (len(hidden_tests) if isinstance(hidden_tests, list) else 0)
        if total_tests > MAX_TEST_CASES:
            errors.append(f"Total number of test cases ({total_tests}) exceeds limit of {MAX_TEST_CASES}.")

        return (len(errors) == 0, errors)

    @classmethod
    def assert_valid_for_publishing(
        cls,
        title: str,
        description: str,
        difficulty: str,
        question_data: Dict[str, Any],
        supported_languages: Optional[List[str]] = None,
        existing_titles: Optional[List[str]] = None,
    ) -> None:
        """Raises QuestionValidationError if question is not valid for publishing."""
        is_valid, errors = cls.validate_question_data(
            title=title,
            description=description,
            difficulty=difficulty,
            question_data=question_data,
            supported_languages=supported_languages,
            existing_titles=existing_titles,
        )
        if not is_valid:
            raise QuestionValidationError(f"Question failed validation: {'; '.join(errors)}")

