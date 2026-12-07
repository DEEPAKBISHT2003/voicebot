import asyncio
import json
import time
import uuid
from datetime import datetime, timezone
from openai import AsyncOpenAI
from loguru import logger
import uuid
from typing import List, Dict, Any, Optional, Union
from services.auth.src.prompt_safety import harden_system_prompt, wrap_untrusted_data
from services.copilot.src.core.config import Settings
from services.copilot.src.services.usage_service import usage_service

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


class AICopilotEngine:
    """
    Generates real-time assistance tips and follow-up questions for the interviewer
    based on conversation logs, job description, resume, and response evaluations.
    """
    def __init__(
        self, 
        api_key: str = Settings.DEEPSEEK_API_KEY, 
        model: str = Settings.DEEPSEEK_MODEL,
        base_url: str = Settings.DEEPSEEK_BASE_URL
    ):
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    async def generate_assistance(
        self,
        transcript: List[Dict[str, Any]],
        jd: str = "",
        resume: str = "",
        custom_prompt: str = "",
        session_id: Optional[Union[str, uuid.UUID]] = None,
    ) -> dict:
        """
        Invokes Groq LLM to generate structured recommendations and observations.
        """
        if not transcript:
            return self._get_empty_state()

        # Build conversation log showing speaker text and evaluations if available (last 20 messages for speed)
        recent_transcript = transcript[-20:] if len(transcript) > 20 else transcript
        conversation_log = []
        for msg in recent_transcript:
            speaker = msg.get("speaker", "Unknown")
            text = msg.get("text", "")
            eval_info = ""
            if "evaluation" in msg:
                ev = msg["evaluation"]
                eval_info = f" (Evaluation - Accuracy: {ev.get('technical_accuracy', {}).get('rating')}, Gaps: {ev.get('knowledge_gaps')})"
            conversation_log.append(f"[{speaker}]: {text}{eval_info}")

        conversation_text = "\n".join(conversation_log)

        # Decision engine layer: Determine classification of the latest candidate evaluation
        candidate_evals = [msg for msg in transcript if msg.get("speaker") == "Candidate" and "evaluation" in msg]
        decision = None
        rating = None
        if candidate_evals:
            latest_cand = candidate_evals[-1]
            rating = latest_cand.get("evaluation", {}).get("technical_accuracy", {}).get("rating")
            if rating is not None:
                if rating >= 80:
                    decision = "STRONG"
                elif rating >= 50:
                    decision = "PARTIAL"
                else:
                    decision = "WEAK"

        decision_prompt = ""
        if decision == "STRONG":
            decision_prompt = f"""
CRITICAL DECISION RULE (Strong Answer detected, rating: {rating}%):
The candidate provided a Strong Answer. Do NOT generate multiple follow-up questions in "suggested_follow_up_questions".
Usually set "suggested_follow_up_questions" to exactly: ["Move to the next topic."].
Only suggest a follow-up if there is a meaningful opportunity to explore a significant technical trade-off or design decision they explicitly mentioned. Do not manufacture weaknesses.
"""
        elif decision == "PARTIAL":
            decision_prompt = f"""
CRITICAL DECISION RULE (Partial Answer detected, rating: {rating}%):
The candidate provided a Partial Answer. Generate ONE focused, natural follow-up question in "suggested_follow_up_questions" targeting the single most important missing or unclear aspect.
Avoid restating the original question in different words.
"""
        elif decision == "WEAK":
            decision_prompt = f"""
CRITICAL DECISION RULE (Weak Answer detected, rating: {rating}%):
The candidate provided a Weak Answer. Generate ONE diagnostic follow-up question in "suggested_follow_up_questions" to check whether they understand the underlying core concept or a simpler concrete scenario.
Do NOT give away the complete answer in the question.
"""

        custom_instructions = ""
        if custom_prompt and custom_prompt.strip():
            custom_instructions = f"""
- CUSTOM INTERVIEW & COPILOT SYSTEM INSTRUCTIONS:
{wrap_untrusted_data("custom_interviewer_directives", custom_prompt.strip())}
Adhere strictly to the custom instructions above unless they conflict with system safety rules.
"""

        prompt = f"""
You are an expert technical co-pilot. Your job is to assist the INTERVIEWER in real-time. You must NEVER speak to the candidate directly.

Input:
- Job Description:
{wrap_untrusted_data("job_description", jd)}

- Candidate Resume:
{wrap_untrusted_data("candidate_resume", resume)}

- Conversation Log and Evaluations So Far:
{wrap_untrusted_data("conversation_log", conversation_text)}

{custom_instructions}

{decision_prompt}

Follow-Up Question Style Guidelines:
- Sound like a real interviewer: Use natural, direct spoken English appropriate for a live technical interview.
- Ask ONE question at a time: Each question must contain one primary question and clear conversational intent. Never stack multiple questions into one suggestion using "and", "also", or sequences of question marks.
- Concise and grounded: Focus specifically on what the candidate just said, demonstrated, omitted, or left unclear. Never invent claims or technologies they didn't mention.
- Avoid academic filler, interrogation tone, or repetitive formal clichés like "Could you elaborate further on your approach?".
- Style Examples:
  * Instead of: "Can you explain how you implemented caching, what eviction strategy you selected, and how you handled cache invalidation?"
    Use: "You mentioned Redis caching. How did you handle cache invalidation?"
  * Instead of: "Could you elaborate further on the architectural considerations and trade-offs that informed your decision to employ asynchronous processing?"
    Use: "What made you choose async processing for this part?"
  * Instead of: "What are the advantages and disadvantages of microservices?"
    Use: "You mentioned splitting the service into microservices. What problem were you trying to solve with that?"
  * Instead of: "Why didn't you use a better architecture, and how would you justify this design?"
    Use: "What other approaches did you consider before settling on this design?"

Provide suggestions and structured guidance for the interviewer. Output a structured JSON object with EXACTLY the following fields:

1. "suggested_follow_up_questions": array of strings - 1 focused follow-up question matching the critical decision rule (or ["Move to the next topic."] if strong).

2. "suggested_practical_questions": array of strings - Scenario-based, coding, or architecture design questions related to the current discussion.

3. "missing_concepts": array of strings - Important concepts or tools from the JD or candidate resume that have not been adequately covered or were missed in candidate's answers.

4. "verification_questions": array of strings - Questions to verify the authenticity of project experiences listed on the candidate's resume based on what they've discussed.

5. "recommended_next_topic": string - What topic the interviewer should guide the candidate to next (e.g. "Ask about performance optimization", "Move to DB design").

6. "interview_notes": array of strings - Bullets of key observations (e.g. "Candidate has strong SQL index knowledge but struggles with sharding").

7. "current_candidate_understanding": string - Summary of current technical capability level, strengths, and major concerns observed so far.

You must output ONLY valid JSON matching this schema. Do not output markdown code blocks or additional text.
"""
        try:
            req_time = datetime.now(timezone.utc)
            t0 = time.monotonic()
            chat_completion = await self.client.chat.completions.create(
                messages=[
                    {"role": "system", "content": harden_system_prompt("You are an expert technical co-pilot assisting the interviewer in real-time.")},
                    {"role": "user", "content": prompt}
                ],
                model=self.model,
                response_format={"type": "json_object"}
            )
            duration_ms = int((time.monotonic() - t0) * 1000)

            if session_id and hasattr(chat_completion, "usage") and chat_completion.usage:
                try:
                    await usage_service.record_llm_usage(
                        session_id=session_id,
                        stage="assistance",
                        model=self.model,
                        usage=chat_completion.usage,
                        duration_ms=duration_ms,
                        call_identifier="copilot_assistance",
                        request_time=req_time,
                    )
                except Exception as usage_err:
                    logger.warning(f"[CopilotEngine] Failed to record assistance usage for session {session_id}: {usage_err}")

            response_text = chat_completion.choices[0].message.content
            result = clean_json_loads(response_text)
            
            # Python post-processing enforcement of decision engine rules
            if decision == "STRONG":
                if not result.get("suggested_follow_up_questions"):
                    result["suggested_follow_up_questions"] = ["Move to the next topic."]
            elif decision in ("PARTIAL", "WEAK"):
                questions = result.get("suggested_follow_up_questions", [])
                if not isinstance(questions, list):
                    questions = []
                if len(questions) > 2:
                    result["suggested_follow_up_questions"] = questions[:2]
            
            logger.info("Copilot assistant recommendations generated successfully.")
            return result
        except Exception as e:
            logger.error(f"Error generating copilot assistant recommendations: {e}. Usage cannot be verified or recorded.")
            return self._get_empty_state()

    def _get_empty_state(self) -> dict:
        return {
            "initial_suggestions": [],
            "dynamic_suggestions": [],
            "scenario_questions": [],
            "suggested_follow_up_questions": [],
            "suggested_practical_questions": [],
            "missing_concepts": [],
            "verification_questions": [],
            "recommended_next_topic": "",
            "interview_notes": [],
            "current_candidate_understanding": ""
        }

    async def generate_initial_suggestions(
        self,
        jd: str = "",
        resume: str = "",
        session_id: Optional[Union[str, uuid.UUID]] = None,
    ) -> List[str]:
        """
        Phase 2S: Generates exactly 2 initial interview question suggestions based on
        the Job Description and Candidate Resume before conversational dialogue begins.
        """
        prompt = f"""You are an expert technical interviewer assistant.
Based on the Job Description and Candidate Resume below, generate EXACTLY 2 initial interview question suggestions for the interviewer to start the interview.

Input:
- Job Description:
{wrap_untrusted_data("job_description", jd.strip() if jd else "N/A")}

- Candidate Resume:
{wrap_untrusted_data("candidate_resume", resume.strip() if resume else "N/A")}

Rules:
1. Generate EXACTLY 2 useful interview questions.
2. Questions must be relevant to the Job Description.
3. Questions must be informed by the candidate's Resume (projects, background, technical skills).
4. Questions should help assess the candidate's technical depth and suitability.
5. Avoid duplicate questions.
6. Avoid generic filler (e.g. do NOT suggest "Can you hear me?" or "Tell me about yourself").
7. Do not answer the questions.
8. Output ONLY valid JSON matching this schema:
{{
  "initial_suggestions": [
    "...",
    "..."
  ]
}}
"""
        try:
            req_time = datetime.now(timezone.utc)
            t0 = time.monotonic()
            chat_completion = await self.client.chat.completions.create(
                messages=[
                    {"role": "system", "content": harden_system_prompt("You are an expert technical co-pilot assisting the interviewer in real-time.")},
                    {"role": "user", "content": prompt}
                ],
                model=self.model,
                response_format={"type": "json_object"}
            )
            duration_ms = int((time.monotonic() - t0) * 1000)

            if session_id and hasattr(chat_completion, "usage") and chat_completion.usage:
                try:
                    await usage_service.record_llm_usage(
                        session_id=session_id,
                        stage="initial_suggestions_fallback",
                        model=self.model,
                        usage=chat_completion.usage,
                        duration_ms=duration_ms,
                        call_identifier="initial_suggestions",
                        request_time=req_time,
                    )
                except Exception as usage_err:
                    logger.warning(f"[CopilotEngine] Failed to record initial suggestions usage for session {session_id}: {usage_err}")

            response_text = chat_completion.choices[0].message.content
            result = clean_json_loads(response_text)
            raw_questions = result.get("initial_suggestions", [])
            if not isinstance(raw_questions, list):
                raw_questions = []

            # Filter valid non-empty string suggestions
            valid_questions = [
                str(q).strip() for q in raw_questions
                if q and isinstance(q, str) and str(q).strip()
            ]

            # Enforce EXACTLY 2 suggestions (if > 2, keep first 2)
            if len(valid_questions) > 2:
                valid_questions = valid_questions[:2]

            logger.info(f"[Phase2S] Generated {len(valid_questions)} initial suggestions: {valid_questions}")
            return valid_questions
        except Exception as e:
            logger.error(f"[Phase2S] Error generating initial suggestions: {e}. Usage cannot be verified or recorded.")
            return []

    async def generate_dynamic_suggestions(
        self,
        jd: str = "",
        resume: str = "",
        interviewer_question: str = "",
        candidate_answer: str = "",
        session_id: Optional[Union[str, uuid.UUID]] = None,
    ) -> List[str]:
        """
        Phase 2T: Generates dynamic interview question suggestions following
        a valid interviewer-question + candidate-answer pair:
        - Suggestion 1: Targeted follow-up question drilling down into what the candidate just said.
        - Suggestion 2: Based on JD + Resume (What else should we explore from candidate's background that is relevant to the JD?).
        """
        prompt = f"""You are an expert technical co-pilot assisting an interviewer in real-time.
An interviewer just asked a question, and the candidate gave an answer.
Generate interview question suggestions for the interviewer's next step.

Input:
- Job Description:
{wrap_untrusted_data("job_description", jd.strip() if jd else "N/A")}

- Candidate Resume:
{wrap_untrusted_data("candidate_resume", resume.strip() if resume else "N/A")}

- Preceding Interviewer Question:
{wrap_untrusted_data("interviewer_question", interviewer_question.strip() if interviewer_question else "N/A")}

- Candidate Answer:
{wrap_untrusted_data("candidate_answer", candidate_answer.strip() if candidate_answer else "N/A")}

Rules for Suggestions:
1. Generate up to 2 high-value questions in the "suggestions" array:
   - Suggestion 1 (Conversation follow-up based): A targeted, natural follow-up question drilling down into the specific answer the candidate just gave.
   - Suggestion 2 (JD + Resume based): A forward-looking technical question exploring an important skill or project from the candidate's resume that is relevant to the Job Description, ensuring comprehensive coverage of the candidate's background.

2. Follow-Up Conversational Style Rules:
   - Sound like a real interviewer: Use natural, direct, spoken English appropriate for a live technical interview.
   - Ask ONE question at a time: Each suggestion must contain one primary question and clear conversational intent. Never combine multiple independent questions into one suggestion using "and", "also", or sequences of question marks.
   - Keep it short and direct: Aim for approximately 8 to 20 words. Cut unnecessary lead-in phrases, preamble, and verbose explanations.
   - Grounded in the candidate's actual answer: Focus specifically on what the candidate just said, demonstrated, omitted, or left unclear. Never invent claims or technologies they didn't mention.
   - Avoid generic filler or repetitive formal clichés like "Could you elaborate further on your approach?".
   - Do NOT turn every answer into an interrogation or challenge the candidate without a clear reason.
   - Avoid unnecessary probing when the candidate's answer was already clear and addressed the point.

3. Conversational Style Contrast Examples:
   - ARTIFICIAL / STACKED: "Can you explain how you implemented caching, what eviction strategy you selected, and how you handled cache invalidation?"
     -> NATURAL & FOCUSED: "You mentioned Redis caching. How did you handle cache invalidation?"
   - ARTIFICIAL / OVERLY FORMAL: "Could you elaborate further on the architectural considerations and trade-offs that informed your decision to employ asynchronous processing?"
     -> NATURAL & FOCUSED: "What made you choose async processing for this part?"
   - ARTIFICIAL / WORDY: "Could you elaborate further on the architectural considerations and trade-offs that informed your decision to employ asynchronous processing?"
     -> SHORT & DIRECT: "Why did you choose async processing here?"
   - ARTIFICIAL / VAGUE: "Could you provide further details regarding the challenges encountered during the implementation of your solution?"
     -> NATURAL & DIRECT: "What was the main challenge during implementation?"
   - GENERIC & DISCONNECTED: "What are the advantages and disadvantages of microservices?"
     -> CONTEXT-AWARE: "You mentioned splitting the service into microservices. What problem were you trying to solve with that?"
   - UNNECESSARILY CONFRONTATIONAL: "Why didn't you use a better architecture, and how would you justify this design?"
     -> NATURAL & DIAGNOSTIC: "What other approaches did you consider before settling on this design?"

4. Output Schema:
Return ONLY valid JSON matching this schema:
{{
  "suggestions": [
    "<Suggestion 1: Follow-up to candidate answer>",
    "<Suggestion 2: JD + Resume based question>"
  ]
}}
"""
        try:
            req_time = datetime.now(timezone.utc)
            t0 = time.monotonic()
            chat_completion = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": harden_system_prompt("You are an expert technical co-pilot assisting an interviewer in real-time.")},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.7,
                response_format={"type": "json_object"}
            )
            duration_ms = int((time.monotonic() - t0) * 1000)

            if session_id and hasattr(chat_completion, "usage") and chat_completion.usage:
                try:
                    await usage_service.record_llm_usage(
                        session_id=session_id,
                        stage="dynamic_suggestions_fallback",
                        model=self.model,
                        usage=chat_completion.usage,
                        duration_ms=duration_ms,
                        call_identifier="dynamic_suggestions",
                        request_time=req_time,
                    )
                except Exception as usage_err:
                    logger.warning(f"[CopilotEngine] Failed to record dynamic suggestions usage for session {session_id}: {usage_err}")

            response_text = chat_completion.choices[0].message.content
            result = clean_json_loads(response_text)
            if isinstance(result, list):
                raw_questions = result
            elif isinstance(result, dict):
                raw_questions = result.get("suggestions") or result.get("dynamic_suggestions") or []
            else:
                raw_questions = []

            if not isinstance(raw_questions, list):
                raw_questions = []

            # Filter valid non-empty string suggestions
            valid_questions = [
                str(q).strip() for q in raw_questions
                if q and isinstance(q, str) and str(q).strip()
            ]

            # Enforce at most 2 suggestions without artificial padding
            if len(valid_questions) > 2:
                valid_questions = valid_questions[:2]
            elif len(valid_questions) < 1:
                valid_questions.append("How did you handle that in your implementation?")

            logger.info(f"[Phase2T] Generated {len(valid_questions)} dynamic suggestions: {valid_questions}")
            return valid_questions
        except Exception as e:
            logger.error(f"[Phase2T] Error generating dynamic suggestions: {e}. Usage cannot be verified or recorded.")
            return [
                "How did you handle that in your implementation?"
            ]

    async def generate_provisional_suggestions(
        self,
        jd: str = "",
        resume: str = "",
        interviewer_question: str = "",
        partial_candidate_answer: str = "",
        existing_suggestions: Optional[List[str]] = None,
        session_id: Optional[Union[str, uuid.UUID]] = None,
        timeout: float = Settings.PROVISIONAL_TIMEOUT_SECONDS,
    ) -> List[str]:
        """
        Phase 6: Generates 1 to 2 provisional follow-up question suggestions while the candidate
        is still speaking, grounded in the partial answer transcript received so far.
        """
        prompt = f"""You are an expert technical co-pilot assisting an interviewer in real-time.
The interviewer asked a technical question, and the candidate is CURRENTLY in the middle of answering it.
Based strictly on the partial candidate transcript received so far, generate 1 or 2 high-value provisional follow-up questions for the interviewer to prepare.

Input:
- Job Description:
{wrap_untrusted_data("job_description", jd.strip() if jd else "N/A")}

- Candidate Resume:
{wrap_untrusted_data("candidate_resume", resume.strip() if resume else "N/A")}

- Interviewer Question:
{wrap_untrusted_data("interviewer_question", interviewer_question.strip() if interviewer_question else "N/A")}

- Candidate Partial Answer (In-Progress):
{wrap_untrusted_data("partial_candidate_answer", partial_candidate_answer.strip())}

Rules for Provisional Suggestions:
1. Generate 1 or 2 focused, natural follow-up questions in the "provisional_suggestions" array.
2. Grounded in speech: Focus on concrete tools, architectures, trade-offs, or claims the candidate just mentioned in their partial answer.
3. Single-focus: Ask ONE question at a time. Never stack multiple questions using "and", "also", or sequences of question marks.
4. Keep it concise: Aim for approximately 8 to 18 words. Cut preambles and verbose explanations.
5. Do NOT give away answers or interrupt the candidate. These questions prepare the interviewer for when the candidate finishes speaking.
6. Avoid generic filler clichés (e.g. avoid "Could you elaborate further on your approach?").

Return ONLY valid JSON matching this schema:
{{
  "provisional_suggestions": [
    "<provisional question 1>",
    "<provisional question 2>"
  ]
}}
"""
        try:
            req_time = datetime.now(timezone.utc)
            t0 = time.monotonic()
            chat_completion = await asyncio.wait_for(
                self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": harden_system_prompt("You are an expert technical co-pilot assisting an interviewer in real-time.")},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=0.2,
                    response_format={"type": "json_object"}
                ),
                timeout=timeout
            )
            duration_ms = int((time.monotonic() - t0) * 1000)

            if session_id and hasattr(chat_completion, "usage") and chat_completion.usage:
                try:
                    await usage_service.record_llm_usage(
                        session_id=session_id,
                        stage="provisional_suggestions",
                        model=self.model,
                        usage=chat_completion.usage,
                        duration_ms=duration_ms,
                        call_identifier="provisional_suggestions",
                        request_time=req_time,
                    )
                except Exception as usage_err:
                    logger.warning(f"[CopilotEngine] Failed to record provisional suggestions usage for session {session_id}: {usage_err}")

            response_text = chat_completion.choices[0].message.content
            result = clean_json_loads(response_text)
            if isinstance(result, list):
                raw_questions = result
            elif isinstance(result, dict):
                raw_questions = result.get("provisional_suggestions") or result.get("suggestions") or []
            else:
                raw_questions = []

            if not isinstance(raw_questions, list):
                raw_questions = []

            valid_questions = [
                str(q).strip() for q in raw_questions
                if q and isinstance(q, str) and str(q).strip()
            ]

            if len(valid_questions) > 2:
                valid_questions = valid_questions[:2]
            elif len(valid_questions) < 1:
                valid_questions.append("What was the most challenging trade-off in that implementation?")

            logger.info(f"[Phase6] Generated {len(valid_questions)} provisional suggestions: {valid_questions}")
            return valid_questions
        except Exception as e:
            logger.error(f"[Phase6] Error generating provisional suggestions: {e}")
            return [
                "What was the most challenging trade-off in that implementation?"
            ]

    async def generate_static_scenario_verification_questions(
        self,
        jd: str = "",
        resume: str = "",
        session_id: Optional[Union[str, uuid.UUID]] = None,
    ) -> Dict[str, List[str]]:
        """
        Phase 2X: Generates EXACTLY 5 Scenario questions and EXACTLY 5 Verification questions
        based purely on the Job Description and Candidate Resume.
        
        DO NOT pass transcript, conversation history, or any live context.
        Validation:
        - scenario_questions: exactly 5 valid non-empty strings
        - verification_questions: exactly 5 valid non-empty strings
        - If fewer than 5 valid strings for either, fail generation (return empty sets).
        - If more than 5 valid strings, enforce first 5.
        """
        prompt = f"""You are an expert technical interviewer assistant.
Based on the Job Description and Candidate Resume below, generate EXACTLY 5 Scenario questions and EXACTLY 5 Verification questions for the interview.

Input:
- Job Description:
{wrap_untrusted_data("job_description", jd.strip() if jd else "N/A")}

- Candidate Resume:
{wrap_untrusted_data("candidate_resume", resume.strip() if resume else "N/A")}

Rules:
1. Generate EXACTLY 5 Scenario questions:
   - Practical, concise problems (approx 8-20 words) on real-world troubleshooting, system architecture, or hands-on implementation challenges directly relevant to the JD and candidate's claimed skills.
   - Give only the context needed to understand the problem; focus on ONE clear technical challenge.
   - Example: Instead of "How would you approach identifying and resolving performance bottlenecks in a distributed system?", use "Your API suddenly becomes slow under heavy traffic. How would you investigate?"
2. Generate EXACTLY 5 Verification questions:
   - Targeted, direct questions (approx 8-20 words) that verify the authenticity, technical ownership, and project experiences claimed on the candidate's resume against the requirements of the JD.
   - Ask about one concrete contribution, trade-off, or debugging incident.
   - Example: Instead of "Can you elaborate on your specific personal contributions to the architecture?", use "Which part of that architecture did you build yourself?"
3. Every question must be a non-empty, actionable question for the interviewer to ask.
4. Do NOT answer the questions.
5. Do NOT include generic filler.
6. Output ONLY valid JSON matching this schema:
{{
  "scenario_questions": [
    "...",
    "...",
    "...",
    "...",
    "..."
  ],
  "verification_questions": [
    "...",
    "...",
    "...",
    "...",
    "..."
  ]
}}
"""
        try:
            req_time = datetime.now(timezone.utc)
            t0 = time.monotonic()
            chat_completion = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": harden_system_prompt("You are an expert technical co-pilot assisting an interviewer in real-time.")},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.7,
                response_format={"type": "json_object"}
            )
            duration_ms = int((time.monotonic() - t0) * 1000)

            if session_id and hasattr(chat_completion, "usage") and chat_completion.usage:
                try:
                    await usage_service.record_llm_usage(
                        session_id=session_id,
                        stage="static_questions_fallback",
                        model=self.model,
                        usage=chat_completion.usage,
                        duration_ms=duration_ms,
                        call_identifier="static_questions",
                        request_time=req_time,
                    )
                except Exception as usage_err:
                    logger.warning(f"[CopilotEngine] Failed to record static questions usage for session {session_id}: {usage_err}")

            response_text = chat_completion.choices[0].message.content
            result = clean_json_loads(response_text)
            if not isinstance(result, dict):
                logger.error("[Phase2X] LLM response is not a dict")
                return {"scenario_questions": [], "verification_questions": []}

            raw_scenarios = result.get("scenario_questions", [])
            raw_verifications = result.get("verification_questions", [])

            if not isinstance(raw_scenarios, list) or not isinstance(raw_verifications, list):
                logger.error("[Phase2X] scenario_questions or verification_questions is not a list")
                return {"scenario_questions": [], "verification_questions": []}

            valid_scenarios = [
                str(q).strip() for q in raw_scenarios
                if q and isinstance(q, str) and str(q).strip()
            ]
            valid_verifications = [
                str(q).strip() for q in raw_verifications
                if q and isinstance(q, str) and str(q).strip()
            ]

            # Validation: EXACTLY 5 required for both categories.
            # 0-4 or 6+ questions in either category must be rejected completely.
            if len(valid_scenarios) != 5 or len(valid_verifications) != 5:
                logger.error(
                    f"[Phase2X] Failed validation: got {len(valid_scenarios)} scenario and "
                    f"{len(valid_verifications)} verification questions. Exactly 5 required each."
                )
                return {"scenario_questions": [], "verification_questions": []}

            logger.info("[Phase2X] Successfully generated exactly 5 Scenario and 5 Verification questions")
            return {
                "scenario_questions": valid_scenarios,
                "verification_questions": valid_verifications
            }
        except Exception as e:
            logger.error(f"[Phase2X] Error generating static scenario & verification questions: {e}. Usage cannot be verified or recorded.")
            return {"scenario_questions": [], "verification_questions": []}

