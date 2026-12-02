import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Dict, Any, Tuple, Union
from loguru import logger
from fastapi import HTTPException
from tortoise.transactions import in_transaction
from tortoise.exceptions import ConfigurationError, IntegrityError

from services.copilot.src.models.copilot import CopilotSessionModel
from services.copilot.src.technical_coding.models import (
    TechnicalCodingQuestionModel,
    TechnicalCodingSessionModel,
    TechnicalCodingGenerationBatchModel,
)
from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    QuestionStatus,
    RoundControlAction,
    CodingDifficulty,
    ProgrammingLanguage,
    GenerationBatchStatus,
    DEFAULT_QUESTIONS_PER_TOPIC,
    DEFAULT_LANGUAGES,
    MAX_QUESTIONS,
    STALE_GENERATION_BATCH_SECONDS,
    LEASE_RENEWAL_INTERVAL_SECONDS,
)
from services.copilot.src.technical_coding.runtime_registry import runtime_registry
from services.copilot.src.technical_coding.session_service import TechnicalSessionService
from services.copilot.src.technical_coding.schemas import (
    QuestionGenerationRequest,
    QuestionUpdateRequest,
    QuestionOrderItem,
    AIGeneratedQuestion,
)
from services.copilot.src.technical_coding.question_validator import (
    QuestionValidator,
    QuestionValidationError,
)
from services.copilot.src.technical_coding.ai_question_generator import ai_question_generator
from services.copilot.src.technical_coding.ws_manager import technical_ws_manager


class _LeaseLostError(Exception):
    """Internal signal raised when a worker's batch lease expired or was replaced."""


class TechnicalQuestionService:
    """
    Manages technical coding questions, AI generation, interviewer reviews,
    publishing workflows, and real-time candidate synchronization.
    """

    @staticmethod
    async def get_questions_for_session(technical_session_id: uuid.UUID) -> List[TechnicalCodingQuestionModel]:
        return await TechnicalCodingQuestionModel.filter(
            technical_session_id=technical_session_id
        ).order_by("question_number")

    @staticmethod
    async def get_question_by_id(
        question_id: uuid.UUID,
        technical_session_id: Optional[uuid.UUID] = None,
    ) -> Optional[TechnicalCodingQuestionModel]:
        query = TechnicalCodingQuestionModel.filter(id=question_id)
        if technical_session_id:
            query = query.filter(technical_session_id=technical_session_id)
        return await query.first()

    @staticmethod
    async def get_published_question_for_session(technical_session_id: uuid.UUID) -> Optional[TechnicalCodingQuestionModel]:
        """
        Retrieves the currently published question for a technical coding session.
        Draft, generated, completed, or archived questions are never returned.
        """
        return await TechnicalCodingQuestionModel.filter(
            technical_session_id=technical_session_id,
            status=QuestionStatus.PUBLISHED.value,
        ).order_by("-published_at", "question_number").first()

    @staticmethod
    def resolve_allowed_languages_for_question(
        q: TechnicalCodingQuestionModel,
        session_config: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        """
        Determines the canonical allowed language(s) for a question.
        When a question is assigned to a specific language topic (e.g. 'java', 'python', 'cpp', 'go', 'sql'),
        that single language is strictly enforced regardless of integrated runtime availability.
        """
        sess_allowed = set()
        if session_config and isinstance(session_config, dict):
            sess_allowed = {
                runtime_registry.normalize_language_id(str(l))
                for l in [
                    *(session_config.get("languages") or []),
                    *(session_config.get("query_languages") or []),
                ]
                if str(l).strip()
            }

        def _is_valid_language_id(val: str) -> bool:
            if not val:
                return False
            return runtime_registry.is_known_language_id(val) or val in sess_allowed

        topic_clean = runtime_registry.normalize_language_id(getattr(q, "topic", None))
        raw_data = getattr(q, "question_data", None) or {}
        if not isinstance(raw_data, dict):
            raw_data = {}

        if raw_data.get("response_format") == "text_or_code" and not raw_data.get("editor_language"):
            raw_supported = raw_data.get("supported_languages")
            if isinstance(raw_supported, list) and raw_supported:
                return [str(raw_supported[0]).strip().lower()]
            if topic_clean:
                return [topic_clean]
            return ["text"]

        if _is_valid_language_id(topic_clean):
            return [topic_clean]

        candidates: List[str] = []
        raw_supported = raw_data.get("supported_languages")
        if isinstance(raw_supported, list):
            candidates.extend(
                runtime_registry.normalize_language_id(str(l))
                for l in raw_supported
                if str(l).strip()
            )
        elif getattr(q, "programming_language", None):
            candidates.extend(
                runtime_registry.normalize_language_id(p)
                for p in str(q.programming_language).split(",")
                if p.strip()
            )

        cleaned = list(dict.fromkeys(c for c in candidates if _is_valid_language_id(c)))
        if sess_allowed:
            intersected = [c for c in cleaned if c in sess_allowed]
            if intersected:
                return intersected
            return list(dict.fromkeys(
                runtime_registry.normalize_language_id(str(l))
                for l in (session_config.get("languages") or session_config.get("query_languages") or [])
                if str(l).strip()
            ))

        return cleaned

    @staticmethod
    def sanitize_question_for_candidate(
        q: Optional[TechnicalCodingQuestionModel],
        session_config: Optional[Dict[str, Any]] = None,
        accepted_submission: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Transforms a TechnicalCodingQuestionModel into a sanitized candidate-safe dictionary.
        Strictly strips hidden test cases, internal scoring, solutions, and internal metadata.
        """
        if not q:
            return None

        raw_data = q.question_data or {}
        if not isinstance(raw_data, dict):
            raw_data = {}

        # Extract input and expected output
        cand_input = raw_data.get("input")
        cand_expected_output = raw_data.get("expected_output")

        # Safely extract visible examples (backward compatibility)
        raw_examples = raw_data.get("examples") or raw_data.get("sample_test_cases") or []
        sanitized_examples = []
        if isinstance(raw_examples, list):
            for ex in raw_examples:
                if isinstance(ex, dict):
                    sanitized_examples.append({
                        "input": str(ex.get("input", "")),
                        "output": str(ex.get("output", "")),
                        "explanation": str(ex.get("explanation", "")) if ex.get("explanation") else None,
                    })

        # Safely extract constraints (backward compatibility)
        raw_constraints = raw_data.get("constraints") or []
        sanitized_constraints = [str(c) for c in raw_constraints] if isinstance(raw_constraints, list) else []

        # Safely extract starter code templates (backward compatibility)
        starter_code = raw_data.get("starter_code")
        if isinstance(starter_code, dict):
            clean_starter = {str(k): str(v) for k, v in starter_code.items()}
        else:
            clean_starter = {}

        allowed_langs = TechnicalQuestionService.resolve_allowed_languages_for_question(q, session_config=session_config)
        primary_lang = allowed_langs[0] if len(allowed_langs) == 1 else (str(q.programming_language) if q.programming_language else None)

        topic_clean = runtime_registry.normalize_language_id(getattr(q, "topic", None))
        topic_detail = None
        if session_config and isinstance(session_config, dict):
            for td in (session_config.get("topic_details") or []):
                if isinstance(td, dict) and runtime_registry.normalize_language_id(td.get("id")) == topic_clean:
                    topic_detail = td
                    break

        resp_format = raw_data.get("response_format") or (topic_detail or {}).get("response_format")
        if not resp_format:
            if primary_lang and runtime_registry.is_query_language(primary_lang):
                resp_format = "query"
            else:
                resp_format = "code"

        ed_lang = raw_data.get("editor_language")
        if ed_lang is None and topic_detail is not None:
            ed_lang = topic_detail.get("editor_language")
        if ed_lang is None and resp_format != "text_or_code" and primary_lang:
            ed_lang = runtime_registry.get_capability(primary_lang).editor_language or primary_lang

        rt_supported = raw_data.get("runtime_supported")
        if rt_supported is None:
            rt_supported = bool(primary_lang and runtime_registry.is_runtime_supported(primary_lang) and resp_format == "code")

        exec_mode = raw_data.get("execution_mode") or ("run_and_submit" if rt_supported else "submit_only")

        return {
            "id": str(q.id),
            "question_number": int(q.question_number),
            "title": str(q.title),
            "description": str(q.description),
            "input": cand_input,
            "expected_output": cand_expected_output,
            "difficulty": str(q.difficulty),
            "topic": str(q.topic) if q.topic else None,
            "examples": sanitized_examples if sanitized_examples else None,
            "constraints": sanitized_constraints if sanitized_constraints else None,
            "expected_input_format": str(raw_data["expected_input_format"]) if raw_data.get("expected_input_format") else None,
            "expected_output_format": str(raw_data["expected_output_format"]) if raw_data.get("expected_output_format") else None,
            "starter_code": clean_starter if clean_starter else None,
            "programming_language": primary_lang,
            "supported_languages": allowed_langs,
            "response_format": str(resp_format) if resp_format else None,
            "execution_mode": str(exec_mode) if exec_mode else None,
            "runtime_supported": bool(rt_supported),
            "editor_language": str(ed_lang) if ed_lang else None,
            "published_at": q.published_at.isoformat() if q.published_at else None,
            "is_submitted": bool(accepted_submission),
            "submitted_at": (
                accepted_submission.submitted_at.isoformat()
                if accepted_submission and getattr(accepted_submission, "submitted_at", None)
                else None
            ),
            "submission_status": (
                str(accepted_submission.status)
                if accepted_submission and getattr(accepted_submission, "status", None)
                else None
            ),
        }

    @staticmethod
    def serialize_question_for_interviewer(q: TechnicalCodingQuestionModel) -> Dict[str, Any]:
        """
        Serializes a question model into complete interviewer details, including
        visible and hidden test cases, starter code, canonical approach, and evaluation guidance.
        """
        raw_data = q.question_data or {}
        if not isinstance(raw_data, dict):
            raw_data = {}

        return {
            "id": str(q.id),
            "session_id": str(q.technical_session_id),
            "question_number": int(q.question_number),
            "title": str(q.title),
            "description": str(q.description),
            "input": raw_data.get("input"),
            "expected_output": raw_data.get("expected_output"),
            "difficulty": str(q.difficulty),
            "topic": str(q.topic) if q.topic else None,
            "status": str(q.status),
            "supported_languages": TechnicalQuestionService.resolve_allowed_languages_for_question(q),
            "input_format": raw_data.get("input_format") or raw_data.get("expected_input_format"),
            "output_format": raw_data.get("output_format") or raw_data.get("expected_output_format"),
            "constraints": raw_data.get("constraints") or [],
            "examples": raw_data.get("examples") or [],
            "starter_code": raw_data.get("starter_code") or {},
            "visible_test_cases": raw_data.get("visible_test_cases") or [],
            "hidden_test_cases": raw_data.get("hidden_test_cases") or [],
            "solution_approach": raw_data.get("solution_approach"),
            "expected_time_complexity": raw_data.get("expected_time_complexity"),
            "expected_space_complexity": raw_data.get("expected_space_complexity"),
            "evaluation_guidance": raw_data.get("evaluation_guidance"),
            "created_at": q.created_at.isoformat() if q.created_at else None,
            "published_at": q.published_at.isoformat() if q.published_at else None,
            "submission_state": "NOT_SUBMITTED",
            "latest_submission": None,
        }

    @classmethod
    async def serialize_questions_with_submission_state(
        cls,
        technical_session_id: uuid.UUID,
        questions: List[TechnicalCodingQuestionModel],
    ) -> List[Dict[str, Any]]:
        """
        Batch-hydrates interviewer question dicts with the latest current submission
        and evaluation state in at most 2 queries (avoiding N+1 lookups).
        """
        serialized = [cls.serialize_question_for_interviewer(q) for q in questions]
        if not questions:
            return serialized

        from tortoise.exceptions import ConfigurationError
        from services.copilot.src.technical_coding.models import (
            TechnicalCodingSubmissionModel,
            TechnicalCodingEvaluationModel,
        )
        from services.copilot.src.technical_coding.constants import (
            EvaluationStatus,
            SubmissionStatus,
        )

        q_ids = [q.id for q in questions]
        try:
            subs = await TechnicalCodingSubmissionModel.filter(
                technical_session_id=technical_session_id,
                question_id__in=q_ids,
            ).order_by("-submitted_at", "-created_at")
        except (ConfigurationError, RuntimeError):
            return serialized

        latest_sub_by_q: Dict[str, TechnicalCodingSubmissionModel] = {}
        for sub in subs:
            qid_str = str(getattr(sub, "question_id", None) or getattr(sub, "_question_id", ""))
            if qid_str and qid_str not in latest_sub_by_q:
                latest_sub_by_q[qid_str] = sub

        eval_by_sub_id: Dict[str, TechnicalCodingEvaluationModel] = {}
        if latest_sub_by_q:
            sub_ids = [s.id for s in latest_sub_by_q.values()]
            try:
                evals = await TechnicalCodingEvaluationModel.filter(submission_id__in=sub_ids)
                for ev in evals:
                    sid_str = str(getattr(ev, "submission_id", None) or getattr(ev, "_submission_id", ""))
                    if sid_str:
                        eval_by_sub_id[sid_str] = ev
            except (ConfigurationError, RuntimeError):
                pass

        for item in serialized:
            sub = latest_sub_by_q.get(item["id"])
            if not sub:
                continue
            ev = eval_by_sub_id.get(str(sub.id))
            ev_status = ev.status if ev else None
            ev_data = (ev.evaluation_data or {}) if ev else {}

            if ev_status == EvaluationStatus.COMPLETED.value:
                state = "EVALUATED"
            elif ev_status == EvaluationStatus.FAILED.value or sub.status == SubmissionStatus.ERROR.value:
                state = "EVALUATION_FAILED"
            elif ev_status in (EvaluationStatus.PENDING.value, EvaluationStatus.RUNNING.value):
                state = "RUNNING_EVALUATION"
            else:
                state = "SUBMITTED"

            item["submission_state"] = state
            item["latest_submission"] = {
                "submission_id": str(sub.id),
                "status": sub.status,
                "execution_status": sub.execution_status,
                "grading_status": sub.grading_status,
                "programming_language": sub.programming_language,
                "deterministic_score": sub.deterministic_score,
                "tests_passed": sub.tests_passed,
                "tests_total": sub.tests_total,
                "submitted_at": sub.submitted_at.isoformat() if sub.submitted_at else None,
                "graded_at": sub.graded_at.isoformat() if sub.graded_at else None,
                "evaluation_status": ev_status,
                "overall_qualitative_score": ev.overall_qualitative_score if ev else None,
                "evaluation_feedback": ev.feedback if ev else None,
                "evaluation_error": ev.error_message if ev else None,
                "evaluated_at": ev.evaluated_at.isoformat() if (ev and ev.evaluated_at) else None,
                "generation_token": ev_data.get("generation_token"),
            }

        return serialized

    @staticmethod
    def _compute_topics_payload_hash(selected_topics: List[str]) -> str:
        canonical = sorted(set(selected_topics))
        raw = json.dumps({"topics": canonical}, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _deduplicate_title(title: str, existing_titles_lower: set) -> str:
        clean = (title or "").strip()
        if clean.lower() not in existing_titles_lower:
            existing_titles_lower.add(clean.lower())
            return clean
        suffix_idx = 1
        while True:
            candidate = f"{clean} (Variation)" if suffix_idx == 1 else f"{clean} (Variation {suffix_idx})"
            if candidate.lower() not in existing_titles_lower:
                existing_titles_lower.add(candidate.lower())
                return candidate
            suffix_idx += 1

    @classmethod
    async def _claim_or_resume_batch(
        cls,
        tech_session_id: uuid.UUID,
        idem_key: str,
        payload_hash: str,
        selected_topics: List[str],
    ) -> Tuple[TechnicalCodingGenerationBatchModel, Optional[str], bool]:
        async def _inner(conn=None, allow_create: bool = True):
            now = datetime.now(timezone.utc)
            q = TechnicalCodingGenerationBatchModel.filter(
                technical_session_id=tech_session_id,
                idempotency_key=idem_key,
            )
            if conn is not None:
                q = q.select_for_update().using_db(conn)
            batch = await q.first()

            if batch is not None:
                if batch.payload_hash != payload_hash:
                    raise HTTPException(
                        status_code=409,
                        detail="Idempotency key already used with different selected topics.",
                    )
                if batch.status == GenerationBatchStatus.COMPLETED.value:
                    return batch, None, True
                if (
                    batch.status == GenerationBatchStatus.PENDING.value
                    and batch.lease_expires_at is not None
                    and batch.lease_expires_at > now
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Question generation batch is already in progress.",
                    )
                lease_token = str(uuid.uuid4())
                batch.status = GenerationBatchStatus.PENDING.value
                batch.lease_token = lease_token
                batch.lease_expires_at = now + timedelta(seconds=STALE_GENERATION_BATCH_SECONDS)
                batch.error_message = None
                await batch.save(**({"using_db": conn} if conn is not None else {}))
                return batch, lease_token, False

            if not allow_create:
                raise HTTPException(
                    status_code=409,
                    detail="Question generation batch creation conflicted; please retry.",
                )

            lease_token = str(uuid.uuid4())
            batch = await TechnicalCodingGenerationBatchModel.create(
                technical_session_id=tech_session_id,
                idempotency_key=idem_key,
                payload_hash=payload_hash,
                selected_topics=selected_topics,
                completed_topics=[],
                question_ids=[],
                status=GenerationBatchStatus.PENDING.value,
                lease_token=lease_token,
                lease_expires_at=now + timedelta(seconds=STALE_GENERATION_BATCH_SECONDS),
                **({"using_db": conn} if conn is not None else {}),
            )
            return batch, lease_token, False

        async def _run_txn(allow_create: bool = True):
            try:
                async with in_transaction() as conn:
                    return await _inner(conn=conn, allow_create=allow_create)
            except (ConfigurationError, RuntimeError, AttributeError):
                return await _inner(conn=None, allow_create=allow_create)

        try:
            return await _run_txn(allow_create=True)
        except IntegrityError:
            # Transaction has exited and rolled back; perform fallback lookup in a fresh transaction
            return await _run_txn(allow_create=False)

    @staticmethod
    async def _lease_heartbeat(
        batch_id: uuid.UUID,
        lease_token: str,
        stop_event: asyncio.Event,
    ) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=LEASE_RENEWAL_INTERVAL_SECONDS)
                break
            except asyncio.TimeoutError:
                pass

            now = datetime.now(timezone.utc)
            try:
                updated = await TechnicalCodingGenerationBatchModel.filter(
                    id=batch_id,
                    lease_token=lease_token,
                    status=GenerationBatchStatus.PENDING.value,
                    lease_expires_at__gt=now,
                ).update(
                    lease_expires_at=now + timedelta(seconds=STALE_GENERATION_BATCH_SECONDS)
                )
                if not updated:
                    break
            except Exception as exc:
                logger.debug(f"[TechnicalCoding] Lease heartbeat notice for batch {batch_id}: {exc}")
                break

    @classmethod
    async def _persist_topic_questions(
        cls,
        tech_session_id: uuid.UUID,
        batch_id: uuid.UUID,
        lease_token: str,
        topic: str,
        difficulty: str,
        generated: List[AIGeneratedQuestion],
        session_config: Optional[Dict[str, Any]] = None,
        topic_detail: Optional[Dict[str, Any]] = None,
    ) -> List[TechnicalCodingQuestionModel]:
        async def _inner(conn=None) -> List[TechnicalCodingQuestionModel]:
            now = datetime.now(timezone.utc)
            sess_q = TechnicalCodingSessionModel.filter(id=tech_session_id)
            if conn is not None:
                sess_q = sess_q.select_for_update().using_db(conn)
            await sess_q.first()

            batch_q = TechnicalCodingGenerationBatchModel.filter(id=batch_id)
            if conn is not None:
                batch_q = batch_q.select_for_update().using_db(conn)
            batch = await batch_q.first()

            if (
                not batch
                or batch.lease_token != lease_token
                or batch.status != GenerationBatchStatus.PENDING.value
                or not batch.lease_expires_at
                or batch.lease_expires_at <= now
            ):
                raise _LeaseLostError("Batch lease expired or replaced before persistence.")

            eq = TechnicalCodingQuestionModel.filter(technical_session_id=tech_session_id).order_by("question_number")
            if conn is not None:
                eq = eq.using_db(conn)
            existing_questions = await eq

            existing_titles_lower = {q.title.strip().lower() for q in existing_questions}
            next_num = (max((q.question_number for q in existing_questions), default=0)) + 1

            topic_norm = runtime_registry.normalize_language_id(topic)
            sess_langs = {
                runtime_registry.normalize_language_id(str(l))
                for l in ((session_config or {}).get("languages") or [])
                if str(l).strip()
            }
            td_category = (topic_detail or {}).get("category")
            td_resp_fmt = (topic_detail or {}).get("response_format")
            td_editor_lang = (topic_detail or {}).get("editor_language")

            is_non_code_domain = (
                td_category in ("system_api_design", "data_coding_domain")
                or td_resp_fmt == "text_or_code"
            )
            is_algo_domain = td_category == "algorithm_data_structure"
            is_lang_or_query = bool(topic_norm) and (
                runtime_registry.is_known_language_id(topic_norm)
                or topic_norm in sess_langs
                or td_category == "programming_language"
            )

            saved_for_topic: List[TechnicalCodingQuestionModel] = []
            for q_obj in generated:
                unique_title = cls._deduplicate_title(q_obj.title, existing_titles_lower)
                if is_non_code_domain:
                    assigned_langs = [td_editor_lang] if td_editor_lang else [topic_norm or "text"]
                    resp_fmt = td_resp_fmt or "text_or_code"
                    ed_lang = td_editor_lang
                    rt_supported = False
                    exec_mode = "submit_only"
                elif is_algo_domain:
                    target_lang = td_editor_lang or (sorted(sess_langs)[0] if sess_langs else "python")
                    assigned_langs = [target_lang]
                    resp_fmt = td_resp_fmt or "code"
                    ed_lang = target_lang
                    rt_supported = runtime_registry.is_runtime_supported(target_lang)
                    exec_mode = runtime_registry.get_execution_mode(target_lang).value
                elif is_lang_or_query:
                    assigned_langs = [topic_norm]
                    resp_fmt = "query" if runtime_registry.is_query_language(topic_norm) else "code"
                    ed_lang = td_editor_lang or runtime_registry.get_capability(topic_norm).editor_language or topic_norm
                    rt_supported = runtime_registry.is_runtime_supported(topic_norm)
                    exec_mode = runtime_registry.get_execution_mode(topic_norm).value
                else:
                    assigned_langs = [
                        runtime_registry.normalize_language_id(l)
                        for l in (q_obj.supported_languages or [])
                        if str(l).strip()
                    ]
                    first_lang = assigned_langs[0] if assigned_langs else None
                    resp_fmt = "query" if (first_lang and runtime_registry.is_query_language(first_lang)) else "code"
                    ed_lang = first_lang
                    rt_supported = bool(first_lang and runtime_registry.is_runtime_supported(first_lang))
                    exec_mode = "run_and_submit" if rt_supported else "submit_only"

                q_data = {
                    "input": q_obj.input,
                    "expected_output": q_obj.expected_output,
                    "supported_languages": assigned_langs,
                    "response_format": resp_fmt,
                    "editor_language": ed_lang,
                    "runtime_supported": rt_supported,
                    "execution_mode": exec_mode,
                    "input_format": q_obj.input_format,
                    "output_format": q_obj.output_format,
                    "constraints": q_obj.constraints,
                    "examples": [ex.dict() for ex in q_obj.examples] if q_obj.examples else [],
                    "starter_code": q_obj.starter_code or {},
                    "visible_test_cases": [vt.dict() for vt in q_obj.visible_test_cases] if q_obj.visible_test_cases else [],
                    "hidden_test_cases": [ht.dict() for ht in q_obj.hidden_test_cases] if q_obj.hidden_test_cases else [],
                    "solution_approach": q_obj.solution_approach,
                    "expected_time_complexity": q_obj.expected_time_complexity,
                    "expected_space_complexity": q_obj.expected_space_complexity,
                    "evaluation_guidance": q_obj.evaluation_guidance,
                }
                created_q = await TechnicalCodingQuestionModel.create(
                    technical_session_id=tech_session_id,
                    question_number=next_num,
                    title=unique_title,
                    description=q_obj.description,
                    difficulty=difficulty,
                    programming_language=",".join(assigned_langs),
                    topic=topic,
                    question_data=q_data,
                    status=QuestionStatus.GENERATED.value,
                    **({"using_db": conn} if conn is not None else {}),
                )
                saved_for_topic.append(created_q)
                next_num += 1

            completed = list(batch.completed_topics or [])
            if topic not in completed:
                completed.append(topic)
            q_ids = list(batch.question_ids or [])
            q_ids.extend(str(q.id) for q in saved_for_topic)
            batch.completed_topics = completed
            batch.question_ids = q_ids
            batch.lease_expires_at = now + timedelta(seconds=STALE_GENERATION_BATCH_SECONDS)
            await batch.save(**({"using_db": conn} if conn is not None else {}))
            return saved_for_topic

        try:
            async with in_transaction() as conn:
                return await _inner(conn=conn)
        except (ConfigurationError, RuntimeError, AttributeError):
            return await _inner(conn=None)

    @classmethod
    async def _finalize_or_fail_batch(
        cls,
        batch_id: uuid.UUID,
        lease_token: str,
        new_status: str,
        error_message: Optional[str] = None,
    ) -> TechnicalCodingGenerationBatchModel:
        async def _inner(conn=None) -> TechnicalCodingGenerationBatchModel:
            now = datetime.now(timezone.utc)
            batch_q = TechnicalCodingGenerationBatchModel.filter(id=batch_id)
            if conn is not None:
                batch_q = batch_q.select_for_update().using_db(conn)
            batch = await batch_q.first()

            if (
                not batch
                or batch.lease_token != lease_token
                or batch.status != GenerationBatchStatus.PENDING.value
                or not batch.lease_expires_at
                or batch.lease_expires_at <= now
            ):
                raise _LeaseLostError("Batch lease expired or replaced before status transition.")

            batch.status = new_status
            batch.error_message = error_message
            if new_status == GenerationBatchStatus.COMPLETED.value:
                batch.completed_at = now
            await batch.save(**({"using_db": conn} if conn is not None else {}))
            return batch

        try:
            async with in_transaction() as conn:
                return await _inner(conn=conn)
        except (ConfigurationError, RuntimeError, AttributeError):
            return await _inner(conn=None)

    @classmethod
    async def _load_batch_questions(
        cls,
        tech_session_id: uuid.UUID,
        question_ids: List[str],
    ) -> List[Dict[str, Any]]:
        if not question_ids:
            return []
        all_qs = await cls.get_questions_for_session(tech_session_id)
        wanted = set(str(qid) for qid in question_ids)
        matched = [q for q in all_qs if str(q.id) in wanted]
        if matched:
            return [cls.serialize_question_for_interviewer(q) for q in matched]
        return []

    @classmethod
    async def generate_questions(
        cls,
        copilot_session_id: uuid.UUID,
        req: Optional[QuestionGenerationRequest] = None,
        active_sessions: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Generates coding questions per selected JD-derived topic (2 questions per distinct topic)
        using an idempotent, lease-fenced short-transaction batch lifecycle.
        Uses only Job Description context from the parent Copilot session (never candidate resume
        or custom instructions).
        """
        raw_key = idempotency_key or (req.idempotency_key if req else None)
        if not raw_key or not str(raw_key).strip():
            raise HTTPException(
                status_code=400,
                detail="X-Idempotency-Key header or idempotency_key is required for question generation.",
            )
        idem_key = str(raw_key).strip()[:128]

        parent = await CopilotSessionModel.get_or_none(session_id=copilot_session_id)
        if not parent:
            raise HTTPException(status_code=404, detail="Parent Copilot session not found")

        tech_session = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
        if not tech_session:
            raise HTTPException(status_code=400, detail="Technical coding round is not initialized for this session")

        await TechnicalSessionService.refresh_jd_derived_config_if_needed(tech_session, parent.jd)

        config = tech_session.configuration or {}
        jd_topics = list(dict.fromkeys(
            runtime_registry.normalize_language_id(str(t))
            for t in (config.get("topics") or [])
            if str(t).strip()
        ))
        diff = config.get("difficulty") or CodingDifficulty.MEDIUM.value
        query_langs = [
            runtime_registry.normalize_language_id(str(l))
            for l in (config.get("query_languages") or [])
            if str(l).strip()
        ]
        exec_langs = [
            runtime_registry.normalize_language_id(str(l))
            for l in (config.get("languages") or [])
            if str(l).strip()
        ]
        orig_techs = config.get("original_technologies") or []
        topic_details_map = {
            runtime_registry.normalize_language_id(td.get("id")): td
            for td in (config.get("topic_details") or [])
            if isinstance(td, dict) and td.get("id")
        }

        if req and req.topics is not None:
            raw_topics = [
                runtime_registry.normalize_language_id(str(t))
                for t in req.topics
                if str(t).strip()
            ]
            selected_topics = list(dict.fromkeys(raw_topics))
            if not selected_topics:
                raise HTTPException(status_code=400, detail="At least one JD-derived topic must be selected.")
            invalid_topics = [t for t in selected_topics if t not in jd_topics]
            if invalid_topics:
                raise HTTPException(
                    status_code=400,
                    detail=f"Selected topic(s) are not derived from the Job Description: {', '.join(invalid_topics)}",
                )
        else:
            selected_topics = list(jd_topics) if jd_topics else list(exec_langs)
            if not selected_topics:
                raise HTTPException(
                    status_code=400,
                    detail="No coding or query topics were derived from the Job Description.",
                )

        requested_count = len(selected_topics) * DEFAULT_QUESTIONS_PER_TOPIC
        if requested_count > MAX_QUESTIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Selected topics require {requested_count} questions, exceeding the per-batch limit of {MAX_QUESTIONS}.",
            )

        payload_hash = cls._compute_topics_payload_hash(selected_topics)
        batch, lease_token, already_completed = await cls._claim_or_resume_batch(
            tech_session_id=tech_session.id,
            idem_key=idem_key,
            payload_hash=payload_hash,
            selected_topics=selected_topics,
        )

        if already_completed:
            return await cls._load_batch_questions(tech_session.id, list(batch.question_ids or []))

        stop_event = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            cls._lease_heartbeat(batch.id, lease_token, stop_event)
        )

        try:
            existing_qs = await cls.get_questions_for_session(tech_session.id)
            existing_titles = [q.title for q in existing_qs]
            completed_set = set(batch.completed_topics or [])
            remaining_topics = [t for t in selected_topics if t not in completed_set]

            for topic in remaining_topics:
                topic_detail = topic_details_map.get(topic) or {}
                td_category = topic_detail.get("category")
                td_resp_fmt = topic_detail.get("response_format")
                td_editor_lang = topic_detail.get("editor_language")

                if topic in query_langs or runtime_registry.is_query_language(topic):
                    topic_exec_langs: List[str] = []
                    topic_query_langs: List[str] = [topic]
                    topic_exec_mode = "submit_only"
                    topic_resp_hint = "query"
                elif td_category in ("system_api_design", "data_coding_domain") or td_resp_fmt == "text_or_code":
                    topic_exec_langs = []
                    topic_query_langs = []
                    topic_exec_mode = "submit_only"
                    topic_resp_hint = "text_or_code"
                elif td_category == "algorithm_data_structure":
                    target_lang = td_editor_lang or (exec_langs[0] if exec_langs else "python")
                    topic_exec_langs = [target_lang]
                    topic_query_langs = []
                    topic_exec_mode = runtime_registry.get_execution_mode(target_lang).value
                    topic_resp_hint = td_resp_fmt or "code"
                else:
                    topic_exec_langs = [topic] if topic in exec_langs else list(exec_langs)
                    topic_query_langs = []
                    topic_exec_mode = runtime_registry.get_execution_mode(topic).value
                    topic_resp_hint = td_resp_fmt or "code"

                topic_context_techs = list(topic_detail.get("context_technologies") or []) or orig_techs

                try:
                    generated = await ai_question_generator.generate_questions(
                        session_id=str(copilot_session_id),
                        job_description=parent.jd,
                        difficulty=diff,
                        topics=[topic],
                        languages=topic_exec_langs,
                        query_languages=topic_query_langs,
                        number_of_questions=DEFAULT_QUESTIONS_PER_TOPIC,
                        original_technologies=topic_context_techs,
                        existing_titles=existing_titles,
                        execution_mode=topic_exec_mode,
                        response_format_hint=topic_resp_hint,
                    )
                except Exception as gen_exc:
                    has_partial = bool(batch.completed_topics)
                    fail_status = (
                        GenerationBatchStatus.PARTIAL.value
                        if has_partial
                        else GenerationBatchStatus.FAILED.value
                    )
                    try:
                        await cls._finalize_or_fail_batch(
                            batch.id,
                            lease_token,
                            fail_status,
                            error_message=str(gen_exc)[:500],
                        )
                    except _LeaseLostError:
                        raise HTTPException(
                            status_code=409,
                            detail="Generation lease expired or was replaced by another worker.",
                        )
                    if isinstance(gen_exc, HTTPException):
                        raise gen_exc
                    raise HTTPException(
                        status_code=502,
                        detail=f"AI question generation failed for topic '{topic}': {gen_exc}",
                    )

                if not generated:
                    has_partial = bool(batch.completed_topics)
                    fail_status = (
                        GenerationBatchStatus.PARTIAL.value
                        if has_partial
                        else GenerationBatchStatus.FAILED.value
                    )
                    try:
                        await cls._finalize_or_fail_batch(
                            batch.id,
                            lease_token,
                            fail_status,
                            error_message=f"Empty generation result for topic '{topic}'",
                        )
                    except _LeaseLostError:
                        raise HTTPException(
                            status_code=409,
                            detail="Generation lease expired or was replaced by another worker.",
                        )
                    raise HTTPException(
                        status_code=502,
                        detail="AI question generator failed to produce valid questions. Please try again or check provider status.",
                    )

                persisted = await cls._persist_topic_questions(
                    tech_session_id=tech_session.id,
                    batch_id=batch.id,
                    lease_token=lease_token,
                    topic=topic,
                    difficulty=diff,
                    generated=generated,
                    session_config=config,
                    topic_detail=topic_detail,
                )
                existing_titles.extend(q.title for q in persisted)
                if topic not in (batch.completed_topics or []):
                    batch.completed_topics = list(batch.completed_topics or []) + [topic]
                batch.question_ids = list(batch.question_ids or []) + [str(q.id) for q in persisted]

            final_batch = await cls._finalize_or_fail_batch(
                batch.id,
                lease_token,
                GenerationBatchStatus.COMPLETED.value,
            )
            serialized = await cls._load_batch_questions(
                tech_session.id,
                list(final_batch.question_ids or batch.question_ids or []),
            )

            await technical_ws_manager.broadcast_event(
                session_id=str(copilot_session_id),
                event_type="technical_coding.question_generated",
                interviewer_payload={"questions": serialized, "count": len(serialized)},
                active_copilot_sessions=active_sessions,
            )

            return serialized

        except _LeaseLostError:
            latest_batch = await TechnicalCodingGenerationBatchModel.filter(id=batch.id).first()
            if latest_batch and latest_batch.status == GenerationBatchStatus.COMPLETED.value:
                return await cls._load_batch_questions(
                    tech_session.id,
                    list(latest_batch.question_ids or []),
                )
            raise HTTPException(
                status_code=409,
                detail="Generation lease expired or was replaced by another worker.",
            )
        finally:
            stop_event.set()
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass

    @classmethod
    async def update_question(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        update_data: QuestionUpdateRequest,
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Updates an existing technical coding question with interviewer modifications.
        Validates completeness before saving.
        """
        q = await cls.get_question_by_id(question_id, technical_session_id)
        if not q:
            raise HTTPException(status_code=404, detail="Question not found")

        q_data = dict(q.question_data or {})

        new_title = update_data.title if update_data.title is not None else q.title
        new_desc = update_data.description if update_data.description is not None else q.description
        new_diff = update_data.difficulty if update_data.difficulty is not None else q.difficulty
        new_topic = update_data.topic if update_data.topic is not None else q.topic

        if update_data.input is not None:
            q_data["input"] = update_data.input
        if update_data.expected_output is not None:
            q_data["expected_output"] = update_data.expected_output
        if update_data.constraints is not None:
            q_data["constraints"] = update_data.constraints
        if update_data.examples is not None:
            q_data["examples"] = [ex.dict() for ex in update_data.examples]
        if update_data.starter_code is not None:
            q_data["starter_code"] = update_data.starter_code
        if update_data.visible_test_cases is not None:
            q_data["visible_test_cases"] = [vt.dict() for vt in update_data.visible_test_cases]
        if update_data.hidden_test_cases is not None:
            q_data["hidden_test_cases"] = [ht.dict() for ht in update_data.hidden_test_cases]
        if update_data.solution_approach is not None:
            q_data["solution_approach"] = update_data.solution_approach
        if update_data.expected_time_complexity is not None:
            q_data["expected_time_complexity"] = update_data.expected_time_complexity
        if update_data.expected_space_complexity is not None:
            q_data["expected_space_complexity"] = update_data.expected_space_complexity
        if update_data.evaluation_guidance is not None:
            q_data["evaluation_guidance"] = update_data.evaluation_guidance

        # Check duplicate titles excluding this question
        all_q = await cls.get_questions_for_session(technical_session_id)
        other_titles = [other.title for other in all_q if other.id != q.id]

        is_valid, errors = QuestionValidator.validate_question_data(
            title=new_title,
            description=new_desc,
            difficulty=new_diff,
            question_data=q_data,
            existing_titles=other_titles,
        )
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Question validation failed: {'; '.join(errors)}")

        q.title = new_title
        q.description = new_desc
        q.difficulty = new_diff
        q.topic = new_topic
        q.question_data = q_data
        await q.save()

        # Resolve parent copilot session ID for WebSocket routing
        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        serialized_interviewer = cls.serialize_question_for_interviewer(q)
        serialized_candidate = None
        if q.status == QuestionStatus.PUBLISHED.value:
            from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
            accepted_sub = await TechnicalSubmissionService.get_accepted_submission_for_question(
                technical_session_id=technical_session_id,
                question_id=q.id,
            )
            serialized_candidate = cls.sanitize_question_for_candidate(
                q,
                session_config=tech_sess.configuration if tech_sess else None,
                accepted_submission=accepted_sub,
            )

        if tech_sess:
            copilot_sid = str(tech_sess.copilot_session_id)
            await technical_ws_manager.broadcast_event(
                session_id=copilot_sid,
                event_type="technical_coding.question_updated",
                interviewer_payload={"question": serialized_interviewer},
                candidate_payload={"question": serialized_candidate} if serialized_candidate else None,
                active_copilot_sessions=active_sessions,
            )

        return serialized_interviewer

    @classmethod
    async def approve_question(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Approves a question, marking it ready for publishing."""
        q = await cls.get_question_by_id(question_id, technical_session_id)
        if not q:
            raise HTTPException(status_code=404, detail="Question not found")

        if q.status == QuestionStatus.PUBLISHED.value:
            raise HTTPException(status_code=400, detail="Question is already published")
        if q.status in (QuestionStatus.COMPLETED.value, QuestionStatus.ARCHIVED.value):
            raise HTTPException(status_code=400, detail="Cannot approve completed or archived question")

        # Ensure question passes full validation before approval
        QuestionValidator.assert_valid_for_publishing(
            title=q.title,
            description=q.description,
            difficulty=q.difficulty,
            question_data=q.question_data,
        )

        q.status = QuestionStatus.APPROVED.value
        await q.save()

        serialized = cls.serialize_question_for_interviewer(q)
        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        if tech_sess:
            await technical_ws_manager.broadcast_event(
                session_id=str(tech_sess.copilot_session_id),
                event_type="technical_coding.question_updated",
                interviewer_payload={"question": serialized},
                active_copilot_sessions=active_sessions,
            )

        return serialized

    @classmethod
    async def publish_question(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Publishes a question to the candidate workspace.
        - Validates question completeness.
        - Moves previous PUBLISHED question to COMPLETED.
        - Transitions session status to IN_PROGRESS if created/waiting.
        - Broadcasts real-time events to both interviewers and candidates.
        """
        q = await cls.get_question_by_id(question_id, technical_session_id)
        if not q:
            raise HTTPException(status_code=404, detail="Question not found")

        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        if not tech_sess:
            raise HTTPException(status_code=404, detail="Technical coding session not found")

        if tech_sess.status in (TechnicalSessionStatus.COMPLETED.value, TechnicalSessionStatus.EXPIRED.value):
            raise HTTPException(status_code=400, detail="Cannot publish questions in a completed or expired session")

        # Enforce lifecycle state: only approved, superseded, or currently published questions can be published/reopened
        allowed_publish_statuses = {
            QuestionStatus.APPROVED.value,
            QuestionStatus.SUPERSEDED.value,
            QuestionStatus.PUBLISHED.value,
        }
        if q.status not in allowed_publish_statuses:
            raise HTTPException(
                status_code=400,
                detail=f"Only approved or superseded questions can be published. Current question status is '{q.status}'",
            )

        # Validate question quality
        QuestionValidator.assert_valid_for_publishing(
            title=q.title,
            description=q.description,
            difficulty=q.difficulty,
            question_data=q.question_data,
        )

        now = datetime.now(timezone.utc)

        # Transition any currently published questions to SUPERSEDED (not COMPLETED,
        # ensuring we do not falsely indicate candidate completion).
        await TechnicalCodingQuestionModel.filter(
            technical_session_id=technical_session_id,
            status=QuestionStatus.PUBLISHED.value,
        ).exclude(id=q.id).update(status=QuestionStatus.SUPERSEDED.value)

        # Mark question as PUBLISHED
        q.status = QuestionStatus.PUBLISHED.value
        q.published_at = now
        await q.save()

        # Update session status and started_at if needed
        if tech_sess.status in (TechnicalSessionStatus.CREATED.value, TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value):
            tech_sess.status = TechnicalSessionStatus.IN_PROGRESS.value
            if not tech_sess.started_at:
                tech_sess.started_at = now
            await tech_sess.save()

        from services.copilot.src.technical_coding.submission_service import TechnicalSubmissionService
        accepted_sub = await TechnicalSubmissionService.get_accepted_submission_for_question(
            technical_session_id=technical_session_id,
            question_id=q.id,
        )
        serialized_interviewer = cls.serialize_question_for_interviewer(q)
        serialized_candidate = cls.sanitize_question_for_candidate(
            q,
            session_config=tech_sess.configuration if tech_sess else None,
            accepted_submission=accepted_sub,
        )

        copilot_sid = str(tech_sess.copilot_session_id)

        # Broadcast question_published and question_changed
        await technical_ws_manager.broadcast_event(
            session_id=copilot_sid,
            event_type="technical_coding.question_published",
            interviewer_payload={"question": serialized_interviewer},
            candidate_payload={"question": serialized_candidate},
            active_copilot_sessions=active_sessions,
        )

        return serialized_interviewer

    @classmethod
    async def unpublish_question(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Reverts a published question to APPROVED state."""
        q = await cls.get_question_by_id(question_id, technical_session_id)
        if not q:
            raise HTTPException(status_code=404, detail="Question not found")

        if q.status != QuestionStatus.PUBLISHED.value:
            raise HTTPException(status_code=400, detail="Question is not currently published")

        q.status = QuestionStatus.APPROVED.value
        await q.save()

        serialized_interviewer = cls.serialize_question_for_interviewer(q)
        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        if tech_sess:
            copilot_sid = str(tech_sess.copilot_session_id)
            await technical_ws_manager.broadcast_event(
                session_id=copilot_sid,
                event_type="technical_coding.question_updated",
                interviewer_payload={"question": serialized_interviewer},
                candidate_payload={"question": None},
                active_copilot_sessions=active_sessions,
            )

        return serialized_interviewer

    @classmethod
    async def reorder_questions(
        cls,
        technical_session_id: uuid.UUID,
        orders: List[QuestionOrderItem],
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Reorders questions in the session according to interviewer specified sequence.
        Uses two-phase offset updates to prevent unique constraint conflicts.
        """
        questions = await cls.get_questions_for_session(technical_session_id)
        q_map = {str(q.id): q for q in questions}

        # Validate that all IDs exist
        for item in orders:
            if item.question_id not in q_map:
                raise HTTPException(status_code=400, detail=f"Invalid question ID: {item.question_id}")

        # Phase 1: Shift existing numbers to high temporary offset
        async with in_transaction():
            for q in questions:
                q.question_number = q.question_number + 1000
                await q.save()

            # Phase 2: Apply final numbers
            for item in orders:
                target_q = q_map[item.question_id]
                target_q.question_number = item.new_question_number
                await target_q.save()

        updated_questions = await cls.get_questions_for_session(technical_session_id)
        serialized = [cls.serialize_question_for_interviewer(q) for q in updated_questions]

        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        if tech_sess:
            await technical_ws_manager.broadcast_event(
                session_id=str(tech_sess.copilot_session_id),
                event_type="technical_coding.questions_reordered",
                interviewer_payload={"questions": serialized},
                active_copilot_sessions=active_sessions,
            )

        return serialized

    @classmethod
    async def delete_question(
        cls,
        technical_session_id: uuid.UUID,
        question_id: uuid.UUID,
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Deletes a draft or unapproved question. Published questions cannot be deleted without unpublishing."""
        q = await cls.get_question_by_id(question_id, technical_session_id)
        if not q:
            raise HTTPException(status_code=404, detail="Question not found")

        if q.status == QuestionStatus.PUBLISHED.value:
            raise HTTPException(status_code=400, detail="Cannot delete an active published question. Unpublish it first.")

        await q.delete()

        # Compact remaining numbers
        remaining = await cls.get_questions_for_session(technical_session_id)
        for idx, item in enumerate(remaining, 1):
            if item.question_number != idx:
                item.question_number = idx
                await item.save()

        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        if tech_sess:
            serialized = [cls.serialize_question_for_interviewer(rem) for rem in remaining]
            await technical_ws_manager.broadcast_event(
                session_id=str(tech_sess.copilot_session_id),
                event_type="technical_coding.question_deleted",
                interviewer_payload={"deleted_id": str(question_id), "questions": serialized},
                active_copilot_sessions=active_sessions,
            )

        return True

    @classmethod
    async def recommend_next_question(
        cls,
        technical_session_id: uuid.UUID,
    ) -> Dict[str, Any]:
        """Advisory recommendation for the next question to publish."""
        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        if not tech_sess:
            raise HTTPException(status_code=404, detail="Technical coding session not found")

        questions = await cls.get_questions_for_session(technical_session_id)
        published_q = await cls.get_published_question_for_session(technical_session_id)

        config = tech_sess.configuration or {}
        target_diff = config.get("difficulty", "medium")

        raw_q_list = [cls.serialize_question_for_interviewer(q) for q in questions]
        return await ai_question_generator.recommend_next_question(
            session_id=str(tech_sess.copilot_session_id),
            questions=raw_q_list,
            published_question_id=str(published_q.id) if published_q else None,
            target_difficulty=target_diff,
        )

    @classmethod
    async def control_round(
        cls,
        technical_session_id: uuid.UUID,
        action: str,
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Controls coding round lifecycle (pause, resume, end)."""
        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
        if not tech_sess:
            raise HTTPException(status_code=404, detail="Technical coding session not found")

        clean_action = (action or "").lower().strip()
        now = datetime.now(timezone.utc)
        copilot_sid = str(tech_sess.copilot_session_id)

        if clean_action == RoundControlAction.PAUSE.value:
            if tech_sess.status != TechnicalSessionStatus.IN_PROGRESS.value:
                raise HTTPException(status_code=400, detail=f"Cannot pause session in status '{tech_sess.status}'")
            tech_sess.status = TechnicalSessionStatus.PAUSED.value
            await tech_sess.save()

            await technical_ws_manager.broadcast_event(
                session_id=copilot_sid,
                event_type="technical_coding.round_paused",
                interviewer_payload={"status": tech_sess.status, "message": "Technical coding round paused by interviewer."},
                candidate_payload={"status": tech_sess.status, "message": "The coding round has been paused by the interviewer."},
                active_copilot_sessions=active_sessions,
            )

        elif clean_action == RoundControlAction.RESUME.value:
            if tech_sess.status != TechnicalSessionStatus.PAUSED.value:
                raise HTTPException(status_code=400, detail=f"Cannot resume session in status '{tech_sess.status}'")
            tech_sess.status = TechnicalSessionStatus.IN_PROGRESS.value
            await tech_sess.save()

            await technical_ws_manager.broadcast_event(
                session_id=copilot_sid,
                event_type="technical_coding.round_resumed",
                interviewer_payload={"status": tech_sess.status, "message": "Technical coding round resumed."},
                candidate_payload={"status": tech_sess.status, "message": "The coding round has resumed."},
                active_copilot_sessions=active_sessions,
            )

        elif clean_action == RoundControlAction.END.value:
            tech_sess.status = TechnicalSessionStatus.COMPLETED.value
            tech_sess.completed_at = now
            await tech_sess.save()

            # Mark any active published question as COMPLETED
            await TechnicalCodingQuestionModel.filter(
                technical_session_id=technical_session_id,
                status=QuestionStatus.PUBLISHED.value,
            ).update(status=QuestionStatus.COMPLETED.value)

            await technical_ws_manager.broadcast_event(
                session_id=copilot_sid,
                event_type="technical_coding.round_ended",
                interviewer_payload={"status": tech_sess.status, "message": "Technical coding round concluded."},
                candidate_payload={"status": tech_sess.status, "message": "The technical coding round has concluded."},
                active_copilot_sessions=active_sessions,
            )

        else:
            raise HTTPException(status_code=400, detail=f"Unsupported round control action '{action}'")

        return {
            "session_id": str(technical_session_id),
            "status": tech_sess.status,
            "action": clean_action,
            "started_at": tech_sess.started_at.isoformat() if tech_sess.started_at else None,
            "completed_at": tech_sess.completed_at.isoformat() if tech_sess.completed_at else None,
        }

    @classmethod
    async def finalize_active_round_for_copilot_session(
        cls,
        copilot_session_id: Union[str, uuid.UUID],
    ) -> bool:
        """
        Idempotently concludes any active technical coding session associated with
        copilot_session_id when the parent Copilot interview is finalized.
        - Transitions active coding sessions (CREATED/WAITING_FOR_CANDIDATE/CANDIDATE_CONNECTED/IN_PROGRESS/PAUSED)
          to COMPLETED and sets completed_at.
        - Transitions only currently PUBLISHED questions to COMPLETED, preserving SUPERSEDED history.
        - Leaves already-terminal coding sessions (COMPLETED/EXPIRED/FAILED) untouched.
        Returns True if any active coding session was transitioned, False otherwise.
        """
        try:
            sid = uuid.UUID(str(copilot_session_id))
        except (ValueError, AttributeError):
            return False

        tech_sessions = await TechnicalCodingSessionModel.filter(copilot_session_id=sid)
        if not tech_sessions:
            return False

        active_states = {
            TechnicalSessionStatus.CREATED.value,
            TechnicalSessionStatus.WAITING_FOR_CANDIDATE.value,
            TechnicalSessionStatus.CANDIDATE_CONNECTED.value,
            TechnicalSessionStatus.IN_PROGRESS.value,
            TechnicalSessionStatus.PAUSED.value,
        }

        now = datetime.now(timezone.utc)
        transitioned = False

        for tech_sess in tech_sessions:
            if tech_sess.status not in active_states:
                continue

            tech_sess.status = TechnicalSessionStatus.COMPLETED.value
            if not tech_sess.completed_at:
                tech_sess.completed_at = now
            await tech_sess.save()

            # Transition only currently PUBLISHED questions; preserve SUPERSEDED questions
            await TechnicalCodingQuestionModel.filter(
                technical_session_id=tech_sess.id,
                status=QuestionStatus.PUBLISHED.value,
            ).update(status=QuestionStatus.COMPLETED.value)

            transitioned = True

        return transitioned
