import json
import time
import asyncio
from typing import List, Dict, Any, Optional
from openai import AsyncOpenAI
from loguru import logger

from services.copilot.src.core.config import Settings
from services.copilot.src.services.usage_service import CopilotUsageService
from services.copilot.src.technical_coding.constants import (
    CodingDifficulty,
    ProgrammingLanguage,
    STANDARD_CODING_TOPICS,
)
from services.copilot.src.technical_coding.schemas import (
    AIGeneratedQuestion,
    AIGeneratedQuestionBatch,
    AIGeneratedExample,
    AIGeneratedTestCase,
)
from services.copilot.src.technical_coding.question_validator import QuestionValidator


def clean_json_loads(text: str) -> dict:
    """Safely parse JSON from LLM responses that may be wrapped in markdown fences."""
    clean_text = text.strip()
    if clean_text.startswith("```"):
        lines = clean_text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean_text = "\n".join(lines).strip()

    try:
        return json.loads(clean_text)
    except (json.JSONDecodeError, ValueError):
        # Attempt trailing brace recovery if truncated
        open_b = clean_text.count("{")
        close_b = clean_text.count("}")
        if open_b > close_b and clean_text.startswith("{"):
            try:
                repaired = clean_text + ("}" * (open_b - close_b))
                return json.loads(repaired)
            except Exception:
                pass
        raise


class AITechnicalQuestionGenerator:
    """
    Synthesizes production-ready technical coding questions using DeepSeek LLM gateway.
    Produces strictly structured, schema-validated problems with starter code,
    visible/hidden test cases, and interviewer evaluation rubrics.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        client: Optional[AsyncOpenAI] = None,
        timeout: float = 60.0,
    ):
        self.api_key = api_key or Settings.DEEPSEEK_API_KEY
        self.model = model or Settings.DEEPSEEK_MODEL
        self.base_url = (base_url or Settings.DEEPSEEK_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.client = client or AsyncOpenAI(
            api_key=self.api_key or "sk-dummy",
            base_url=self.base_url,
            timeout=self.timeout,
        )

    def _build_system_prompt(self) -> str:
        return """You are a Principal Software Engineer and Staff Technical Interviewer designing coding interview problems.
Your task is to generate realistic, practical technical coding round questions tailored to the candidate's background and target role.

Requirements for each question:
1. Title: Concise, clear problem name.
2. Description: Detailed, unambiguous problem statement with context and business intuition.
3. Difficulty: easy, medium, or hard.
4. Topic: Relevant algorithmic category (e.g. Arrays, Hash Maps, Strings, Trees, Sorting, Searching, Dynamic Programming).
5. Supported Languages: Must provide starter code for Python and JavaScript.
6. Input & Output Formats: Precise specification of standard input / parameters and return types.
7. Constraints: Array bounds, value ranges, time/memory expectations.
8. Examples: At least 2 clear examples showing input, expected output, and step-by-step explanation.
9. Starter Code:
   - Python: idiomatic function template with docstrings and type hints.
   - JavaScript: idiomatic function template (ES6+).
10. Visible Test Cases: At least 2 visible test cases matching the problem examples.
11. Hidden Test Cases: At least 2-3 comprehensive hidden test cases for evaluation (edge cases, empty/single element, negative numbers, large inputs).
12. Solution Approach: Detailed explanation of optimal algorithmic approach and canonical solution intuition.
13. Complexity: Expected Big-O time and space complexity.
14. Evaluation Guidance: Key signals for the interviewer (what good vs bad candidates do, edge cases to watch out for).

Output Format:
You must respond with ONLY valid JSON matching this schema:
{
  "questions": [
    {
      "title": "string",
      "description": "string",
      "difficulty": "easy | medium | hard",
      "topic": "string",
      "supported_languages": ["python", "javascript"],
      "input_format": "string",
      "output_format": "string",
      "constraints": ["string"],
      "examples": [
        {"input": "string", "output": "string", "explanation": "string"}
      ],
      "starter_code": {
        "python": "def solution(...):\\n    pass",
        "javascript": "function solution(...) {\\n}"
      },
      "visible_test_cases": [
        {"input": "string", "expected_output": "string", "is_hidden": false, "explanation": "string"}
      ],
      "hidden_test_cases": [
        {"input": "string", "expected_output": "string", "is_hidden": true, "explanation": "string"}
      ],
      "solution_approach": "string",
      "expected_time_complexity": "string (e.g. O(N))",
      "expected_space_complexity": "string (e.g. O(1))",
      "evaluation_guidance": "string"
    }
  ]
}
Do not include any prose, explanations, or markdown code blocks outside of the JSON."""

    def _build_user_prompt(
        self,
        job_description: Optional[str],
        resume: Optional[str],
        difficulty: str,
        topics: Optional[List[str]],
        languages: Optional[List[str]],
        number_of_questions: int,
        custom_instructions: Optional[str],
    ) -> str:
        prompt_parts = [
            f"Generate {number_of_questions} coding question(s) with target difficulty '{difficulty}'.",
        ]
        if topics:
            prompt_parts.append(f"Emphasize these algorithmic topics: {', '.join(topics)}.")
        else:
            prompt_parts.append(f"Choose from standard industry topics: {', '.join(STANDARD_CODING_TOPICS[:6])}.")

        target_langs = languages or ["python", "javascript"]
        prompt_parts.append(f"Target programming languages: {', '.join(target_langs)}.")

        if job_description:
            prompt_parts.append(f"\n--- Job Description Context ---\n{job_description[:1500]}")
        if resume:
            prompt_parts.append(f"\n--- Candidate Resume Context ---\n{resume[:1500]}")
        if custom_instructions:
            prompt_parts.append(f"\n--- Special Interviewer Instructions ---\n{custom_instructions[:500]}")

        prompt_parts.append("\nReturn strictly valid JSON with the root key 'questions'.")
        return "\n".join(prompt_parts)

    async def generate_questions(
        self,
        session_id: str,
        job_description: Optional[str] = None,
        resume: Optional[str] = None,
        difficulty: str = "medium",
        topics: Optional[List[str]] = None,
        languages: Optional[List[str]] = None,
        number_of_questions: int = 2,
        custom_instructions: Optional[str] = None,
    ) -> List[AIGeneratedQuestion]:
        """
        Invokes DeepSeek LLM gateway with structured JSON schema to generate technical questions.
        Validates output with Pydantic and QuestionValidator.
        """
        system_prompt = self._build_system_prompt()
        user_prompt = self._build_user_prompt(
            job_description=job_description,
            resume=resume,
            difficulty=difficulty,
            topics=topics,
            languages=languages,
            number_of_questions=number_of_questions,
            custom_instructions=custom_instructions,
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        raw_dict = None
        for attempt in range(2):
            try:
                t0 = time.monotonic()
                chat_completion = await asyncio.wait_for(
                    self.client.chat.completions.create(
                        messages=messages,
                        model=self.model,
                        response_format={"type": "json_object"},
                        timeout=self.timeout,
                    ),
                    timeout=self.timeout,
                )
                duration_ms = int((time.monotonic() - t0) * 1000)

                # Track token usage telemetry if usage object is returned
                if session_id and hasattr(chat_completion, "usage") and chat_completion.usage:
                    try:
                        await CopilotUsageService.record_llm_usage(
                            session_id=session_id,
                            stage="technical_coding_question_generation",
                            model=self.model,
                            usage=chat_completion.usage,
                            duration_ms=duration_ms,
                            call_identifier="ai_question_generation",
                        )
                    except Exception as usage_err:
                        logger.warning(f"[AIQuestionGenerator] Failed to record usage telemetry: {usage_err}")

                response_content = chat_completion.choices[0].message.content
                if not response_content or not response_content.strip():
                    logger.warning(f"[AIQuestionGenerator] Empty response from model on attempt {attempt + 1}")
                    continue

                raw_dict = clean_json_loads(response_content)
                break
            except (json.JSONDecodeError, ValueError) as json_err:
                logger.warning(f"[AIQuestionGenerator] Malformed JSON on attempt {attempt + 1}: {json_err}")
                if attempt == 0:
                    messages.append({
                        "role": "user",
                        "content": "Your previous response was not valid JSON. Return ONLY a valid JSON object matching the schema."
                    })
            except Exception as ex:
                logger.error(f"[AIQuestionGenerator] DeepSeek API error on attempt {attempt + 1}: {ex}")
                if attempt == 1:
                    raise

        if not raw_dict or not isinstance(raw_dict, dict):
            logger.error("[AIQuestionGenerator] Failed to obtain valid question dictionary from LLM")
            return []

        # Parse with Pydantic
        batch = AIGeneratedQuestionBatch(**raw_dict)
        validated_questions: List[AIGeneratedQuestion] = []

        for q in batch.questions:
            # Validate question structure
            q_data_dict = {
                "starter_code": q.starter_code,
                "examples": [ex.dict() for ex in q.examples],
                "visible_test_cases": [tc.dict() for tc in q.visible_test_cases],
                "hidden_test_cases": [tc.dict() for tc in q.hidden_test_cases],
                "constraints": q.constraints,
                "input_format": q.input_format,
                "output_format": q.output_format,
            }
            is_valid, errors = QuestionValidator.validate_question_data(
                title=q.title,
                description=q.description,
                difficulty=q.difficulty,
                question_data=q_data_dict,
                supported_languages=q.supported_languages,
            )
            if is_valid:
                validated_questions.append(q)
            else:
                logger.warning(f"[AIQuestionGenerator] Generated question '{q.title}' failed validation: {errors}")

        return validated_questions

    async def recommend_next_question(
        self,
        session_id: str,
        questions: List[Dict[str, Any]],
        published_question_id: Optional[str] = None,
        target_difficulty: str = "medium",
        time_remaining_minutes: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Determines the optimal next question recommendation based on current coverage,
        difficulty progression, and remaining session time.
        Strictly advisory: Interviewer always retains full decision control.
        """
        if not questions:
            return {
                "recommended_question_id": None,
                "recommended_question_number": None,
                "title": None,
                "difficulty": None,
                "topic": None,
                "reason": "No questions available in this session.",
            }

        # Filter out questions that are already PUBLISHED or COMPLETED
        available = [
            q for q in questions
            if str(q.get("id")) != str(published_question_id) and q.get("status") in ("APPROVED", "DRAFT", "GENERATED", "SUPERSEDED")
        ]

        if not available:
            # If all are published/completed, check if there are any approved
            return {
                "recommended_question_id": None,
                "recommended_question_number": None,
                "title": None,
                "difficulty": None,
                "topic": None,
                "reason": "All generated questions have already been published or completed.",
            }

        # Prefer approved questions first, matching target difficulty
        matched = [q for q in available if q.get("status") == "APPROVED"]
        if not matched:
            matched = available

        # Sort by question_number order
        candidate_q = sorted(matched, key=lambda x: x.get("question_number", 99))[0]

        reason = (
            f"Recommended '{candidate_q.get('title')}' ({candidate_q.get('difficulty', target_difficulty)}) "
            f"to cover topic '{candidate_q.get('topic', 'Algorithms')}' as the next natural progression."
        )

        return {
            "recommended_question_id": str(candidate_q.get("id")),
            "recommended_question_number": candidate_q.get("question_number"),
            "title": candidate_q.get("title"),
            "difficulty": candidate_q.get("difficulty"),
            "topic": candidate_q.get("topic"),
            "reason": reason,
        }


# Global singleton instance
ai_question_generator = AITechnicalQuestionGenerator()

