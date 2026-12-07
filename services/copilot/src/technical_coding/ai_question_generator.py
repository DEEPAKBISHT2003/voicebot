import json
import time
import asyncio
from typing import List, Dict, Any, Optional
from openai import AsyncOpenAI
from loguru import logger

from services.auth.src.prompt_safety import harden_system_prompt, wrap_untrusted_data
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
        return """You are a Principal Software Engineer and Technical Interviewer designing coding interview problems.
Your task is to generate clean, minimal technical coding questions where the candidate is presented with ONLY:
1. Question Title
2. Question Description
3. Input
4. Expected Output

Requirements for each question:
1. title: Concise, clear problem name.
2. description: Detailed, unambiguous problem statement with clear problem context.
3. input: Representative sample input to the problem. Must support strings, arrays, numbers, objects, or any valid JSON structure.
4. expected_output: The exact expected output in return for the given input.

Do NOT generate difficulty, starter code, visible test cases, hidden test cases, constraints, hints, solution approaches, or evaluation guidance.
The candidate will write their own solution from scratch.

Output Format:
You must respond with ONLY valid JSON matching this schema:
{
  "questions": [
    {
      "title": "Reverse Words in a String",
      "description": "Given a string containing multiple words, reverse the order of the words and return the resulting string.",
      "input": ["i am good boy"],
      "expected_output": ["boy good am i"]
    }
  ]
}
Do not include any prose, explanations, or markdown code blocks outside of the JSON."""

    def _build_user_prompt(
        self,
        job_description: Optional[str],
        difficulty: str,
        topics: Optional[List[str]],
        languages: Optional[List[str]],
        number_of_questions: int,
        original_technologies: Optional[List[str]] = None,
        query_languages: Optional[List[str]] = None,
        existing_titles: Optional[List[str]] = None,
        execution_mode: Optional[str] = None,
        response_format_hint: Optional[str] = None,
    ) -> str:
        prompt_parts = [
            f"Generate {number_of_questions} coding question(s) at '{difficulty}' difficulty.",
        ]
        if difficulty == "moderately_difficult":
            prompt_parts.append(
                "Target moderately difficult algorithmic and data-structure problems suitable for senior engineers (6+ years experience), requiring solid edge-case handling and optimal time/space complexity."
            )
        if topics:
            prompt_parts.append(f"Emphasize these algorithmic topics: {', '.join(topics)}.")
        else:
            prompt_parts.append(f"Choose from standard industry topics: {', '.join(STANDARD_CODING_TOPICS[:6])}.")

        if response_format_hint == "text_or_code":
            prompt_parts.append(
                "Topic format: structured architecture/design or conceptual technical problem (Submit-only, evaluated via qualitative review). "
                "Provide a clear scenario, requirements in 'description', representative design scenario/parameters in 'input', and expected design/API deliverables in 'expected_output'."
            )
        elif languages:
            prompt_parts.append(f"Target programming languages: {', '.join(languages)}.")
            if execution_mode == "submit_only":
                prompt_parts.append(
                    "Execution mode: submit_only (no integrated compiler or live test-runner is used). "
                    "Design self-contained coding problems assessable via code review with clear sample input and expected output, without assuming automated sandbox execution."
                )
        if query_languages:
            prompt_parts.append(f"Target query languages: {', '.join(query_languages)}.")
        if original_technologies:
            prompt_parts.append(f"JD technologies and frameworks context: {', '.join(original_technologies)}.")
        if existing_titles:
            prompt_parts.append(
                f"Do NOT repeat or closely duplicate these existing session question titles: {', '.join(existing_titles[:20])}."
            )

        if job_description:
            prompt_parts.append(f"\n--- Job Description Context ---\n{wrap_untrusted_data('job_description', job_description[:1500])}")

        prompt_parts.append("\nReturn strictly valid JSON with the root key 'questions'. Each question must have ONLY 'title', 'description', 'input', and 'expected_output'.")
        return "\n".join(prompt_parts)

    async def generate_questions(
        self,
        session_id: str,
        job_description: Optional[str] = None,
        difficulty: str = "medium",
        topics: Optional[List[str]] = None,
        languages: Optional[List[str]] = None,
        number_of_questions: int = 2,
        original_technologies: Optional[List[str]] = None,
        query_languages: Optional[List[str]] = None,
        existing_titles: Optional[List[str]] = None,
        execution_mode: Optional[str] = None,
        response_format_hint: Optional[str] = None,
    ) -> List[AIGeneratedQuestion]:
        """
        Invokes DeepSeek LLM gateway with structured JSON schema to generate technical questions.
        Uses only JD-derived context (never candidate resume or custom instructions).
        Validates output with Pydantic and QuestionValidator.
        """
        system_prompt = harden_system_prompt(self._build_system_prompt())
        user_prompt = self._build_user_prompt(
            job_description=job_description,
            difficulty=difficulty,
            topics=topics,
            languages=languages,
            number_of_questions=number_of_questions,
            original_technologies=original_technologies,
            query_languages=query_languages,
            existing_titles=existing_titles,
            execution_mode=execution_mode,
            response_format_hint=response_format_hint,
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
            # Set fallback difficulty if not returned by model
            if not q.difficulty:
                q.difficulty = difficulty or "medium"

            # Validate question structure
            q_data_dict = {
                "starter_code": q.starter_code or {},
                "examples": [ex.dict() for ex in q.examples] if q.examples else [],
                "visible_test_cases": [tc.dict() for tc in q.visible_test_cases] if q.visible_test_cases else [],
                "hidden_test_cases": [tc.dict() for tc in q.hidden_test_cases] if q.hidden_test_cases else [],
                "constraints": q.constraints or [],
                "input_format": q.input_format,
                "output_format": q.output_format,
            }
            if q.input is not None:
                q_data_dict["input"] = q.input
            if q.expected_output is not None:
                q_data_dict["expected_output"] = q.expected_output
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

