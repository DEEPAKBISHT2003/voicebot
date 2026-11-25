import uuid
from datetime import datetime, timezone
from typing import List, Optional, Dict, Any, Tuple, Union
from loguru import logger
from fastapi import HTTPException
from tortoise.transactions import in_transaction

from services.copilot.src.models.copilot import CopilotSessionModel
from services.copilot.src.technical_coding.models import (
    TechnicalCodingQuestionModel,
    TechnicalCodingSessionModel,
)
from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    QuestionStatus,
    RoundControlAction,
    CodingDifficulty,
)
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
    def sanitize_question_for_candidate(q: Optional[TechnicalCodingQuestionModel]) -> Optional[Dict[str, Any]]:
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
            "published_at": q.published_at.isoformat() if q.published_at else None,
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
            "supported_languages": raw_data.get("supported_languages") or ["python", "javascript"],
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
        }

    @classmethod
    async def generate_questions(
        cls,
        copilot_session_id: uuid.UUID,
        req: Optional[QuestionGenerationRequest] = None,
        active_sessions: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Generates coding questions via DeepSeek AI gateway and persists them with GENERATED status.
        Uses Job Description and Resume context from the parent Copilot session.
        """
        parent = await CopilotSessionModel.get_or_none(session_id=copilot_session_id)
        if not parent:
            raise HTTPException(status_code=404, detail="Parent Copilot session not found")

        tech_session = await TechnicalCodingSessionModel.get_or_none(copilot_session=parent)
        if not tech_session:
            raise HTTPException(status_code=400, detail="Technical coding round is not initialized for this session")

        # Resolve configuration defaults & overrides
        config = tech_session.configuration or {}
        diff = (req.difficulty if req and req.difficulty else config.get("difficulty")) or CodingDifficulty.MEDIUM.value
        topics = (req.topics if req and req.topics else config.get("topics"))
        langs = (req.languages if req and req.languages else config.get("languages")) or ["python", "javascript"]
        num_q = (req.number_of_questions if req and req.number_of_questions else config.get("number_of_questions")) or 2
        custom_inst = req.custom_instructions if req else None

        # Fetch existing questions to determine starting question_number and avoid duplicate titles
        existing_questions = await cls.get_questions_for_session(tech_session.id)
        existing_titles = [q.title for q in existing_questions]
        next_num = (max([q.question_number for q in existing_questions]) + 1) if existing_questions else 1

        generated = await ai_question_generator.generate_questions(
            session_id=str(copilot_session_id),
            job_description=parent.jd,
            resume=parent.resume,
            difficulty=diff,
            topics=topics,
            languages=langs,
            number_of_questions=num_q,
            custom_instructions=custom_inst,
        )

        if not generated:
            raise HTTPException(
                status_code=502,
                detail="AI question generator failed to produce valid questions. Please try again or check provider status."
            )

        saved_questions: List[TechnicalCodingQuestionModel] = []
        for q_obj in generated:
            # Check duplicate title
            if q_obj.title in existing_titles:
                q_obj.title = f"{q_obj.title} (Variation)"

            q_data = {
                "input": q_obj.input,
                "expected_output": q_obj.expected_output,
                "supported_languages": q_obj.supported_languages,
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
                technical_session=tech_session,
                question_number=next_num,
                title=q_obj.title,
                description=q_obj.description,
                difficulty=q_obj.difficulty,
                programming_language=",".join(q_obj.supported_languages),
                topic=q_obj.topic,
                question_data=q_data,
                status=QuestionStatus.GENERATED.value,
            )
            saved_questions.append(created_q)
            existing_titles.append(created_q.title)
            next_num += 1

        serialized = [cls.serialize_question_for_interviewer(q) for q in saved_questions]

        # Broadcast generation event to interviewers
        await technical_ws_manager.broadcast_event(
            session_id=str(copilot_session_id),
            event_type="technical_coding.question_generated",
            interviewer_payload={"questions": serialized, "count": len(serialized)},
            active_copilot_sessions=active_sessions,
        )

        return serialized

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

        serialized_interviewer = cls.serialize_question_for_interviewer(q)
        serialized_candidate = cls.sanitize_question_for_candidate(q) if q.status == QuestionStatus.PUBLISHED.value else None

        # Resolve parent copilot session ID for WebSocket routing
        tech_sess = await TechnicalCodingSessionModel.get_or_none(id=technical_session_id)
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

        serialized_interviewer = cls.serialize_question_for_interviewer(q)
        serialized_candidate = cls.sanitize_question_for_candidate(q)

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
