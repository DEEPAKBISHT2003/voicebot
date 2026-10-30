import json
import time
import uuid
from datetime import datetime, timezone
from typing import Optional, Union
from openai import AsyncOpenAI
from loguru import logger
from services.interview.src.core.config import Settings
from services.copilot.src.services.langfuse_service import langfuse_service

def clean_json_loads(text: str) -> dict:
    """Safely parse JSON responses that may be wrapped in markdown codeblocks."""
    clean_text = text.strip()
    if clean_text.startswith("```"):
        lines = clean_text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean_text = "\n".join(lines).strip()
    return json.loads(clean_text)

class CandidateEvaluationService:
    """Evaluates candidate technical answers against target JDs and resumes using DeepSeek LLM."""
    def __init__(
        self, 
        api_key: str = Settings.DEEPSEEK_API_KEY, 
        model: str = Settings.DEEPSEEK_MODEL,
        base_url: str = Settings.DEEPSEEK_BASE_URL
    ):
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    async def evaluate_response(
        self, 
        candidate_response: str, 
        jd: str = "", 
        resume: str = "", 
        question: str = "",
        session_id: Optional[Union[str, uuid.UUID]] = None,
        stage: str = "candidate_evaluation",
        call_identifier: Optional[str] = None,
    ) -> dict:
        """
        Submits candidate response to LLM for multi-dimension rating and comments.
        Returns a structured evaluation report.
        """
        if not candidate_response or not candidate_response.strip():
            return self._get_empty_evaluation("No response text provided.")

        prompt = f"""
You are an expert technical interviewer. Evaluate the candidate's last spoken response against the target job description, candidate resume, and the question asked (if available).

Context:
- Target Job Description: {jd}
- Candidate Resume: {resume}
- Question Asked: {question}

Candidate Response:
"{candidate_response}"

Evaluate the candidate's response and output a structured JSON object with the following fields:
1. "question_asker": "string (name of the role that asked the question, default is 'Interviewer')"
2. "answerer": "string (name of the role that answered, default is 'Candidate')"
3. "is_complete": boolean (true if the candidate's response fully answers the question, false otherwise)
4. "follow_up_required": boolean (true only if the candidate left a critical technical aspect unanswered, ambiguous, or materially incomplete; false if the response is technically sound or complete)
5. "follow_up_reason": "string (concise note grounded in candidate's actual answer explaining what specific technical detail is missing, or empty if not required)"
6. "technical_accuracy": {{ "rating": integer 1-100, "comment": "string explanation" }}
7. "confidence": {{ "rating": integer 1-100, "comment": "string explanation" }}
8. "completeness": {{ "rating": integer 1-100, "comment": "string explanation" }}
9. "practical_knowledge": {{ "rating": integer 1-100, "comment": "string explanation" }}
10. "communication": {{ "rating": integer 1-100, "comment": "string explanation" }}
11. "production_experience": {{ "rating": integer 1-100, "comment": "string explanation" }}
12. "missing_concepts": [ "list", "of", "missing", "technical", "concepts" ]
13. "knowledge_gaps": [ "list", "of", "apparent", "knowledge", "gaps" ]

You must output ONLY valid JSON matching this schema. Do not output markdown code blocks or additional text.
"""
        call_id = call_identifier or "candidate_evaluation"
        with langfuse_service.observe_generation(
            name="interview_candidate_eval",
            session_id=session_id,
            stage=stage,
            model=self.model,
            call_identifier=call_id,
            metadata={
                "operation": "interview_candidate_eval",
            },
        ) as gen_ctx:
            req_time = datetime.now(timezone.utc)
            t0 = time.monotonic()
            try:
                chat_completion = await self.client.chat.completions.create(
                    messages=[
                        {"role": "user", "content": prompt}
                    ],
                    model=self.model,
                    response_format={"type": "json_object"}
                )
                duration_ms = int((time.monotonic() - t0) * 1000)
                gen_ctx.record_completion(chat_completion, request_time=req_time, duration_ms=duration_ms)
            except Exception as e:
                gen_ctx.record_error(e)
                logger.error(f"Error during candidate response evaluation: {e}")
                return self._get_empty_evaluation(f"Evaluation failed: {e}")

            actual_model = getattr(chat_completion, "model", None) or self.model
            usage = getattr(chat_completion, "usage", None)

            if session_id:
                if usage is not None:
                    try:
                        from services.copilot.src.services.usage_service import usage_service
                        await usage_service.record_llm_usage(
                            session_id=session_id,
                            stage=stage,
                            model=actual_model,
                            usage=usage,
                            duration_ms=duration_ms,
                            call_identifier=call_id,
                        )
                    except Exception as usage_err:
                        logger.warning(
                            f"[CandidateEvaluationService] Failed to record usage telemetry for session {session_id}: {usage_err}"
                        )
                else:
                    logger.warning(
                        f"[CandidateEvaluationService] Provider returned no usage metadata for session {session_id} "
                        f"(model={actual_model}, stage={stage}). Usage record skipped without fabricated tokens."
                    )

            response_text = chat_completion.choices[0].message.content
            try:
                return clean_json_loads(response_text)
            except Exception as json_err:
                logger.error(f"Error parsing candidate response evaluation JSON: {json_err}")
                return self._get_empty_evaluation(f"Evaluation failed: {json_err}")

    def _get_empty_evaluation(self, comment: str) -> dict:
        return {
            "question_asker": "Interviewer",
            "answerer": "Candidate",
            "is_complete": False,
            "follow_up_required": False,
            "follow_up_reason": "",
            "technical_accuracy": {"rating": 0, "comment": comment},
            "confidence": {"rating": 0, "comment": ""},
            "completeness": {"rating": 0, "comment": ""},
            "practical_knowledge": {"rating": 0, "comment": ""},
            "communication": {"rating": 0, "comment": ""},
            "production_experience": {"rating": 0, "comment": ""},
            "missing_concepts": [],
            "knowledge_gaps": []
        }

# Alias for compatibility with audit documentation and naming conventions
CandidateResponseEvaluator = CandidateEvaluationService
