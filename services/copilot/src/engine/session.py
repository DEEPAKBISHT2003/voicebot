import os
import json
import time
import asyncio
import datetime
from typing import List, Dict, Any, Set, Tuple, Optional
from openai import AsyncOpenAI
from loguru import logger
from services.auth.src.prompt_safety import harden_system_prompt, wrap_untrusted_data
from services.copilot.src.core.config import Settings
from services.copilot.src.services.repository import CopilotRepository
from services.copilot.src.services.evaluation import CandidateEvaluationService
from services.copilot.src.engine.intelligence import ConversationIntelligenceEngine
from services.copilot.src.engine.copilot import AICopilotEngine
from services.copilot.src.services.role_identifier import ConversationalRoleIdentifier
from services.copilot.src.services.deterministic_role_classifier import DeterministicRoleClassifier
from services.copilot.src.services.final_evaluation import FinalEvaluationService
from services.copilot.src.services.final_score import calculate_final_score
from services.copilot.src.services.precompiler import SessionPreCompiler, CompactProfile
from services.copilot.src.services.qa_state_machine import QAStateMachine, QAState, qa_fsm_metrics, get_qa_fsm_metrics
from services.copilot.src.services.unified_qa_worker import UnifiedQAWorker, compute_parity_metrics, unified_qa_production_metrics
from services.copilot.src.services.final_evaluation_comparator import (
    FinalEvaluationComparator,
    optimized_final_eval_production_metrics,
    get_optimized_final_eval_production_metrics
)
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

class CopilotSessionEngine:
    """Manages the transcript state and incremental memory storage for an active Copilot Session."""
    def __init__(
        self, 
        session_id: str, 
        repo: CopilotRepository, 
        initial_transcript: List[Dict[str, Any]] = None,
        jd: str = "",
        resume: str = "",
        custom_prompt: str = "",
        confirmed_qa_pairs: List[Dict[str, Any]] = None
    ):
        self.session_id = session_id
        self.repo = repo
        self.jd = jd
        self.resume = resume
        self.custom_prompt = custom_prompt
        self.detected_speakers: Set[str] = set()
        self.session_speaker_roles: Dict[str, str] = {}
        self.session_speaker_confidences: Dict[str, float] = {}
        self.role_identifier = DeterministicRoleClassifier()
        self._role_identification_in_progress: bool = False
        # Incident INC-2026-0924-02: Turn buffering and deterministic role resolution
        self._unresolved_role_buffer: List[Dict[str, Any]] = []
        self._role_resolution_lock = asyncio.Lock()
        
        # Normalize and map transcript entries for backward-compatibility with interview role keys
        self.transcript: List[Dict[str, Any]] = []
        raw_list = initial_transcript or []
        for idx, msg in enumerate(raw_list):
            speaker = msg.get("speaker")
            if not speaker:
                role = msg.get("role")
                if role == "user":
                    speaker = "Candidate"
                elif role == "assistant":
                    speaker = "Interviewer"
                elif role == "system":
                    speaker = "System"
                else:
                    speaker = "System"
            if speaker in ("Candidate", "Interviewer", "System"):
                self.detected_speakers.add(speaker)
            
            raw_role = msg.get("speaker_role")
            if not raw_role:
                if speaker == "Candidate":
                    raw_role = "candidate"
                elif speaker == "Interviewer":
                    raw_role = "interviewer"
                else:
                    raw_role = "unknown"
            if speaker and speaker != "System":
                self.session_speaker_roles[speaker] = raw_role

            t_id = msg.get("turn_id", idx + 1)
            e_id = msg.get("id") or f"{self.session_id}-turn-{t_id}"
            self.transcript.append({
                "id": e_id,
                "turn_id": t_id,
                "speaker": speaker,
                "speaker_role": raw_role,
                "text": msg.get("text", ""),
                "timestamp": msg.get("timestamp") or datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "evaluation": msg.get("evaluation"),
                "source": msg.get("source", "teams_native")
            })

        self.evaluation_service = CandidateEvaluationService()
        self.intelligence_engine = ConversationIntelligenceEngine()
        self.intelligence: Dict[str, Any] = self.intelligence_engine._get_empty_state()
        self.copilot_assistant = AICopilotEngine()
        self.assistance: Dict[str, Any] = self.copilot_assistant._get_empty_state()
        self.on_update_callback: Any = None
        self.on_qa_evaluated_callback: Any = None

        # Phase 2S: Initial interview question suggestions state
        self.initial_suggestions: List[str] = []
        self.initial_suggestions_generation_count: int = 0
        self._initial_suggestions_generated: bool = False
        self._initial_suggestions_in_progress: bool = False

        # Incremental Provisional Follow-up Suggestions State
        self.enable_provisional_suggestions: bool = getattr(Settings, "ENABLE_PROVISIONAL_SUGGESTIONS", True)
        self.current_provisional_question_id: Any = None
        self.last_provisional_trigger_time: float = 0.0
        self.last_provisional_word_count: int = 0
        self.provisional_generation_count_for_answer: int = 0
        self.active_provisional_task: Optional[asyncio.Task] = None
        self.finalized_qa_question_ids: Set[Any] = set()
        self.active_follow_up_items: List[Dict[str, Any]] = []
        self._provisional_lock = asyncio.Lock()

        # Phase 2T: Dynamic interview question suggestions state
        self.processed_qa_pairs: Set[str] = set()
        self.dynamic_suggestions: List[str] = []
        self.dynamic_suggestions_sequence: int = 0
        self.latest_completed_suggestion_seq: int = 0
        self.dynamic_suggestions_history: List[Dict[str, Any]] = []
        self.background_tasks: Set[asyncio.Task] = set()

        # Phase 2U: 15-Second LLM Q/A Checkpoint State
        self.qa_checkpoint_interval: float = 15.0
        self.qa_checkpoint_running: bool = False
        self.qa_checkpoint_task: Optional[asyncio.Task] = None
        self._qa_checkpoint_lock = asyncio.Lock()
        self.checkpoint_number: int = 0
        self.last_checkpoint_at: Optional[str] = None
        self.last_seen_turn_id: Any = None
        self.last_qa_checkpoint_turn_count: int = 0
        self.last_processed_question_id: Any = None
        self.last_processed_answer_id: Any = None
        self.confirmed_qa_pairs: List[Dict[str, Any]] = list(confirmed_qa_pairs) if confirmed_qa_pairs else []
        self.last_qa_decision: Optional[Dict[str, Any]] = None
        self.client = AsyncOpenAI(
            api_key=Settings.DEEPSEEK_API_KEY,
            base_url=Settings.DEEPSEEK_BASE_URL,
            timeout=Settings.FINAL_EVAL_LEGACY_TIMEOUT
        )
        self.model = Settings.DEEPSEEK_MODEL

        # Phase 3: Event-Driven QA State Machine
        self.enable_qa_fsm: bool = getattr(Settings, "ENABLE_QA_FSM", True)
        self.qa_fsm = QAStateMachine(
            session_id=str(self.session_id),
            silence_threshold=getattr(Settings, "QA_FSM_SILENCE_THRESHOLD", 3.0),
            on_qa_completed=self._handle_fsm_completed_qa
        )

        # Phase 2V: Answer Accuracy Evaluation State
        self.evaluated_qa_ids: Set[str] = set()
        self.active_evaluation_tasks: Dict[str, asyncio.Task] = {}
        self.active_websocket: Any = None

        # Phase 3D: Finalization Lifecycle & Score State
        self._finalization_lock = asyncio.Lock()
        self.final_report: Optional[Dict[str, Any]] = None
        self.is_finalized: bool = False

        # Phase 4A & 4B: UnifiedQAWorker Production & Shadow State
        self.enable_unified_qa: bool = getattr(Settings, "ENABLE_UNIFIED_QA_WORKER", True)
        self.enable_legacy_fallback: bool = getattr(Settings, "ENABLE_LEGACY_FALLBACK", True)
        self.enable_unified_qa_shadow: bool = getattr(Settings, "ENABLE_UNIFIED_QA_WORKER_SHADOW", True)
        self.unified_qa_worker = UnifiedQAWorker(client=self.client, model=self.model)
        self.shadow_qa_comparisons: List[Dict[str, Any]] = []

        # Phase 5A & 5B: Final Evaluation Production & Shadow State
        self.enable_final_eval_shadow: bool = getattr(Settings, "ENABLE_FINAL_EVAL_SHADOW", True)
        self.enable_optimized_final_eval: bool = getattr(Settings, "ENABLE_OPTIMIZED_FINAL_EVAL", True)
        self.enable_legacy_final_eval_fallback: bool = getattr(Settings, "ENABLE_LEGACY_FINAL_EVAL_FALLBACK", True)
        self.final_evaluation_comparator = FinalEvaluationComparator(
            client=AsyncOpenAI(
                api_key=Settings.DEEPSEEK_API_KEY,
                base_url=Settings.DEEPSEEK_BASE_URL,
                timeout=Settings.FINAL_EVAL_OPTIMIZED_TIMEOUT
            ),
            model=self.model
        )
        self.final_eval_shadow_comparisons: List[Dict[str, Any]] = []

        # Restore persisted confirmed_qa_pairs from disk cache if not passed directly
        if not self.confirmed_qa_pairs:
            for target_dir in [os.path.join("interviews", str(self.session_id)), os.path.join(getattr(self.repo, "directory", "copilots"), str(self.session_id))]:
                p = os.path.join(target_dir, "confirmed_qa_pairs.json")
                if os.path.exists(p):
                    try:
                        with open(p, "r", encoding="utf-8") as f:
                            q_data = json.load(f)
                            if isinstance(q_data, dict):
                                self.confirmed_qa_pairs = q_data.get("confirmed_qa_pairs", [])
                            elif isinstance(q_data, list):
                                self.confirmed_qa_pairs = q_data
                        if self.confirmed_qa_pairs:
                            break
                    except Exception:
                        pass

        # Populate evaluated_qa_ids for any already-evaluated confirmed Q+A pairs (reconnect safety)
        for qa in self.confirmed_qa_pairs:
            qa_id = qa.get("qa_id") or qa.get("pair_id")
            if qa_id and "accuracy_score" in qa:
                self.evaluated_qa_ids.add(qa_id)

        # Phase 2X: Static Scenario and Verification Questions State
        self.scenario_questions: List[str] = []
        self.verification_questions: List[str] = []
        self.static_questions_generated: bool = False
        self._static_questions_in_progress: bool = False
        self.static_questions_generation_count: int = 0

        # Restore persisted static questions from disk cache if present
        for target_dir in [os.path.join("interviews", str(self.session_id)), os.path.join(getattr(self.repo, "directory", "copilots"), str(self.session_id))]:
            p = os.path.join(target_dir, "static_questions.json")
            if os.path.exists(p):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        sq_data = json.load(f)
                        sc_q = sq_data.get("scenario_questions", [])
                        ver_q = sq_data.get("verification_questions", [])
                        if len(sc_q) == 5 and len(ver_q) == 5:
                            self.scenario_questions = list(sc_q)
                            self.verification_questions = list(ver_q)
                            self.static_questions_generated = True
                            self.assistance["scenario_questions"] = list(sc_q)
                            self.assistance["suggested_practical_questions"] = list(sc_q)
                            self.assistance["verification_questions"] = list(ver_q)
                            break
                except Exception:
                    pass

        # Phase 1: Pre-compiled Session Profile State
        self.compact_profile: Optional[CompactProfile] = None
        self._precompile_lock = asyncio.Lock()

        # Restore persisted compact_profile from disk cache if present
        for target_dir in [os.path.join("interviews", str(self.session_id)), os.path.join(getattr(self.repo, "directory", "copilots"), str(self.session_id))]:
            p = os.path.join(target_dir, "compact_profile.json")
            if os.path.exists(p):
                try:
                    with open(p, "r", encoding="utf-8") as pf:
                        cp_data = json.load(pf)
                        self.compact_profile = CompactProfile(**cp_data)
                        if len(self.compact_profile.initial_questions) >= 2 and not self.initial_suggestions:
                            self.initial_suggestions = list(self.compact_profile.initial_questions[:2])
                            self._initial_suggestions_generated = True
                            self.assistance["initial_suggestions"] = list(self.initial_suggestions)
                            if not self.assistance.get("suggested_follow_up_questions"):
                                self.assistance["suggested_follow_up_questions"] = list(self.initial_suggestions)
                            self._initialize_initial_kickoff_follow_ups()
                        if len(self.compact_profile.scenario_questions) == 5 and not self.scenario_questions:
                            self.scenario_questions = list(self.compact_profile.scenario_questions)
                            self.assistance["scenario_questions"] = list(self.scenario_questions)
                            self.assistance["suggested_practical_questions"] = list(self.scenario_questions)
                        if len(self.compact_profile.verification_questions) == 5 and not self.verification_questions:
                            self.verification_questions = list(self.compact_profile.verification_questions)
                            self.assistance["verification_questions"] = list(self.verification_questions)
                        if self.scenario_questions and self.verification_questions:
                            self.static_questions_generated = True
                        self.assistance["compact_profile"] = self.compact_profile.to_dict()
                        break
                except Exception as cp_err:
                    logger.debug(f"[SessionEngine] Error reading compact_profile.json: {cp_err}")



    def _are_roles_resolved(self) -> bool:
        """
        Checks if detected human speakers have resolved roles ('candidate' or 'interviewer').
        Returns True if every detected human speaker has a confident role assigned,
        with exactly 1 candidate and at least 1 interviewer when 2 or more human speakers are present.
        """
        human_speakers = [s for s in self.detected_speakers if s and s != "System"]
        if not human_speakers:
            return False
        if not all(self.session_speaker_roles.get(s) in ("candidate", "interviewer") for s in human_speakers):
            return False
        roles = [self.session_speaker_roles.get(s) for s in human_speakers]
        if len(human_speakers) >= 2:
            return roles.count("candidate") == 1 and roles.count("interviewer") >= 1
        return True

    async def _resolve_initial_roles(self) -> bool:
        """
        Attempts synchronous deterministic role resolution before feeding turns to QA FSM.
        Returns True if roles are fully resolved.
        """
        human_speakers = sorted([s for s in self.detected_speakers if s and s != "System"])
        if len(human_speakers) < 2:
            return False

        async with self._role_resolution_lock:
            if self._are_roles_resolved():
                return True

            try:
                res = await self.role_identifier.identify_roles(
                    transcript=self.transcript,
                    participants=human_speakers,
                    jd=self.jd,
                    resume=self.resume,
                    compact_profile=self.compact_profile,
                    session_id=self.session_id
                )
                speakers_info = res.get("speakers", {})
                newly_resolved = False
                for spk, info in speakers_info.items():
                    r = info.get("role")
                    conf = info.get("confidence", 0.0)
                    if r in ("candidate", "interviewer") and conf >= DeterministicRoleClassifier.CONFIDENCE_THRESHOLD:
                        self.session_speaker_confidences[spk] = conf
                        if self.session_speaker_roles.get(spk) != r:
                            self.session_speaker_roles[spk] = r
                            newly_resolved = True

                if newly_resolved:
                    # Backfill speaker_role in transcript turns
                    for t in self.transcript:
                        spk = t.get("speaker")
                        if spk in self.session_speaker_roles:
                            t["speaker_role"] = self.session_speaker_roles[spk]

                return self._are_roles_resolved()
            except Exception as err:
                logger.error(f"[RoleResolution] Error during synchronous initial role resolution: {err}")
            return False

    async def _flush_unresolved_buffer(self) -> None:
        """
        Flushes buffered early turns into the QA FSM with updated roles.
        Guarantees that no early turn is permanently discarded.
        """
        if not self._unresolved_role_buffer:
            return

        buffered = list(self._unresolved_role_buffer)
        self._unresolved_role_buffer.clear()

        for b_turn in buffered:
            spk = b_turn.get("speaker")
            if spk in self.session_speaker_roles:
                b_turn["speaker_role"] = self.session_speaker_roles[spk]
            if self.enable_qa_fsm and self.qa_fsm:
                try:
                    await self.qa_fsm.on_turn(b_turn)
                except Exception as fsm_err:
                    logger.error(f"[QA_FSM] Error replaying buffered turn {b_turn.get('turn_id')}: {fsm_err}")

    def should_identify_roles(self) -> bool:
        """
        Determines whether conversational role identification should be triggered.
        Triggers when there are unresolved human speakers and meaningful conversational
        dialogue (>= 2 distinct human speakers, question + answer exchange, non-greeting).
        """
        if self._role_identification_in_progress:
            return False

        human_speakers = [s for s in self.detected_speakers if s and s != "System"]
        if len(human_speakers) < 2:
            return False

        # Valid non-empty turns
        valid_turns = [t for t in self.transcript if t.get("text", "").strip() and t.get("speaker") != "System"]
        if len(valid_turns) < 2:
            return False

        # If all human speakers already have confident roles, check if in dynamic re-evaluation window (Rule 3)
        unresolved = [s for s in human_speakers if self.session_speaker_roles.get(s, "unknown") == "unknown"]
        in_re_evaluation_window = (len(valid_turns) <= 30)
        if not unresolved and not in_re_evaluation_window:
            return False

        # Check for meaningful conversational exchange (not just "Hello" / "Hi")
        total_words = sum(len(t.get("text", "").split()) for t in valid_turns)
        has_substantive_turn = any(len(t.get("text", "").strip()) >= 15 for t in valid_turns)
        has_question_or_answer = any(
            t.get("text", "").strip().endswith("?") or len(t.get("text", "").split()) >= 6
            for t in valid_turns
        )

        return total_words >= 6 and (has_substantive_turn or has_question_or_answer)

    async def _update_all_background_llm_tasks(self, message: Dict[str, Any], last_question: str, websocket: Any = None):
        """Runs conversational role identification, candidate evaluation, conversation intelligence, and copilot suggestions concurrently in the background."""
        try:
            # 1. Background Conversational Role Identification (if unresolved speakers and meaningful dialogue)
            if self.should_identify_roles():
                self._role_identification_in_progress = True
                try:
                    human_speakers = [s for s in self.detected_speakers if s and s != "System"]
                    role_result = await self.role_identifier.identify_roles(
                        transcript=self.transcript,
                        participants=human_speakers,
                        jd=self.jd,
                        resume=self.resume,
                        compact_profile=self.compact_profile,
                        session_id=self.session_id
                    )
                    speakers_map = role_result.get("speakers", {})
                    newly_resolved = False
                    roles_changed = False
                    for spk, info in speakers_map.items():
                        r = info.get("role", "unknown")
                        conf = info.get("confidence", 0.0)
                        if r in ("candidate", "interviewer") and conf >= DeterministicRoleClassifier.CONFIDENCE_THRESHOLD:
                            self.session_speaker_confidences[spk] = conf
                            old_r = self.session_speaker_roles.get(spk)
                            if old_r != r:
                                self.session_speaker_roles[spk] = r
                                newly_resolved = True
                                if old_r and old_r != "unknown":
                                    roles_changed = True
                        elif spk not in self.session_speaker_roles:
                            self.session_speaker_roles[spk] = "unknown"
                            self.session_speaker_confidences[spk] = 0.0

                    if newly_resolved:
                        # Backfill speaker_role in transcript turns for resolved speakers
                        for t in self.transcript:
                            t_spk = t.get("speaker")
                            if t_spk in self.session_speaker_roles and t.get("speaker_role") != self.session_speaker_roles[t_spk]:
                                t["speaker_role"] = self.session_speaker_roles[t_spk]

                        # Update current message role if it changed
                        curr_spk = message.get("speaker")
                        if curr_spk in self.session_speaker_roles:
                            message["speaker_role"] = self.session_speaker_roles[curr_spk]

                        # Flush any buffered turns with newly resolved roles
                        await self._flush_unresolved_buffer()

                        # If roles changed (e.g. role conflict inversion), reset and replay FSM
                        if roles_changed and self.enable_qa_fsm and self.qa_fsm:
                            logger.info(f"[RoleReassignment] Roles inverted/changed! Resetting and replaying {len(self.transcript)} turns into QA FSM.")
                            self.confirmed_qa_pairs.clear()
                            self.evaluated_qa_ids.clear()
                            self.qa_fsm.close()
                            self.qa_fsm = QAStateMachine(
                                session_id=str(self.session_id),
                                silence_threshold=getattr(Settings, "QA_FSM_SILENCE_THRESHOLD", 5.0),
                                on_qa_completed=self._handle_fsm_completed_qa
                            )

                            for hist_turn in self.transcript:
                                try:
                                    await self.qa_fsm.on_turn(hist_turn)
                                except Exception as fsm_err:
                                    logger.error(f"[QA_FSM] Error replaying turn {hist_turn.get('turn_id')}: {fsm_err}")

                        # Phase 2U: Disconnected legacy Q/A trigger from role resolution.
                        # The 15-second checkpoint handles completed-Q/A detection semantically.

                except Exception as role_err:
                    logger.error(f"Error in background conversational role identification: {role_err}")
                finally:
                    self._role_identification_in_progress = False

            # Check if current message is resolved as candidate
            is_candidate_turn = (message.get("speaker_role") == "candidate" or message.get("speaker") == "Candidate")

            # Retrieve last interviewer question if candidate turn and last_question was not provided
            if is_candidate_turn and not last_question:
                for msg in reversed(self.transcript[:-1]):
                    if msg.get("speaker_role") == "interviewer" or msg.get("speaker") == "Interviewer":
                        last_question = msg.get("text", "")
                        break

            if websocket:
                self.active_websocket = websocket

            # Phase 4B: When UnifiedQAWorker is active, per-turn intelligence & copilot assistance LLMs
            # are completely bypassed because UnifiedQAWorker produces comprehensive intelligence, assistance,
            # and dynamic suggestions upon Q/A completion.
            if self.enable_unified_qa:
                logger.debug(f"[Phase4B] Bypassing per-turn intelligence & assistance LLM calls for session {self.session_id}")
                return

            # Phase 2V: Disconnected candidate evaluation from raw candidate turns.
            # Raw candidate turns, fragments, or silence NO LONGER trigger evaluation.
            # Evaluation runs exclusively on CONFIRMED Q+A pairs from the Phase 2U 15-second checkpoint.
            tasks = []

            # Task 1: Intelligence Analysis
            intel_task = self.intelligence_engine.analyze(
                transcript=self.transcript,
                jd=self.jd,
                resume=self.resume,
                session_id=self.session_id
            )
            tasks.append(intel_task)

            # Task 2: Copilot Assistance
            assist_task = self.copilot_assistant.generate_assistance(
                transcript=self.transcript,
                jd=self.jd,
                resume=self.resume,
                custom_prompt=self.custom_prompt,
                session_id=self.session_id
            )
            tasks.append(assist_task)

            # Execute intelligence and assistance concurrently in parallel
            intelligence, assistance = await asyncio.gather(*tasks, return_exceptions=True)
            
            if isinstance(intelligence, dict):
                self.intelligence = intelligence
                # Attach live speaker metrics
                self.intelligence["total_speakers_count"] = max(len(self.detected_speakers), 1)

            if isinstance(assistance, dict):
                # Phase 2S: Preserve initial suggestions in assistance across turn updates
                if self.initial_suggestions:
                    assistance["initial_suggestions"] = list(self.initial_suggestions)
                # Phase 2T: Preserve dynamic suggestions in assistance across turn updates
                if self.dynamic_suggestions:
                    assistance["dynamic_suggestions"] = list(self.dynamic_suggestions)
                    assistance["suggested_follow_up_questions"] = list(self.dynamic_suggestions)
                else:
                    # Phase 2U Gate: Before Phase 2U has confirmed any completed Q+A pair,
                    # suppress the generic LLM-generated suggested_follow_up_questions produced
                    # by generate_assistance(). They must NOT appear in the frontend prematurely.
                    # Follow-up questions are ONLY authoritative after:
                    #   detect_completed_qa() → qa_ready=True → _trigger_dynamic_suggestions_for_confirmed_qa()
                    # Once confirmed_qa_pairs is populated, dynamic_suggestions will be non-empty
                    # and the block above takes over as the authoritative source.
                    if not self.confirmed_qa_pairs:
                        assistance["suggested_follow_up_questions"] = []
                # Phase 2X: Lock static Scenario and Verification questions against overwrites
                if self.scenario_questions:
                    assistance["scenario_questions"] = list(self.scenario_questions)
                    assistance["suggested_practical_questions"] = list(self.scenario_questions)
                if self.verification_questions:
                    assistance["verification_questions"] = list(self.verification_questions)
                if self.active_follow_up_items:
                    assistance["structured_follow_ups"] = list(self.active_follow_up_items)
                self.assistance = assistance

            # Phase 2U: Disconnected legacy candidate-turn finalization trigger.
            # Candidate-turn completion no longer directly triggers Q/A detection.
            # The 15-second checkpoint evaluates conversation state semantically.

            logger.info(f"Background evaluation & copilot analysis complete for session {self.session_id}")

            # Persist updated state to DB/storage
            await self.repo.save_session(self.session_id, {
                "transcript": self.transcript,
                "intelligence": self.intelligence,
                "assistance": self.assistance
            })

            # Broadcast updated state frame to frontend UI if websocket is provided
            if websocket:
                try:
                    await websocket.send_json({
                        "type": "copilot_update",
                        "session_id": self.session_id,
                        "last_message": message,
                        "transcript": self.transcript,
                        "intelligence": self.intelligence,
                        "assistance": self.assistance
                    })
                except Exception as ws_err:
                    logger.debug(f"Could not push background update frame over WebSocket: {ws_err}")

            # Notify dashboard subscribers via global on_update_callback if registered
            if getattr(self, "on_update_callback", None):
                try:
                    await self.on_update_callback(message)
                except Exception as cb_err:
                    logger.debug(f"Could not invoke on_update_callback: {cb_err}")

        except Exception as e:
            logger.error(f"Error in background LLM task execution for session {self.session_id}: {e}")

    async def on_transcript_update(
        self,
        speaker: str,
        text: str,
        websocket: Any = None,
        source: str = "teams_native",
        allow_merge: bool = False,
        turn_id: Any = None,
        msg_id: Any = None,
        is_final: bool = True,
        speaker_role: str = None
    ) -> Dict[str, Any]:
        """Convenience method for transcript turn updates with explicit speaker role."""
        if speaker_role:
            self.session_speaker_roles[speaker] = speaker_role
        return await self.add_message(
            speaker=speaker,
            text=text,
            websocket=websocket,
            source=source,
            allow_merge=allow_merge,
            turn_id=turn_id,
            msg_id=msg_id,
            is_final=is_final
        )

    async def add_message(
        self,
        speaker: str,
        text: str,
        websocket: Any = None,
        source: str = "teams_native",
        allow_merge: bool = True,
        turn_id: Any = None,
        msg_id: Any = None,
        is_final: bool = True
    ) -> Dict[str, Any]:
        """
        Adds a new message to the session transcript and returns INSTANTLY (<5ms).
        Stitches rapid same-speaker utterances into unified thoughts when allow_merge=True.
        When allow_merge=False (e.g. from NativeLogicalTurnAggregator), each logical turn is recorded distinctly.
        All LLM processing (Role identification, Evaluation, Intelligence, Assistance) runs asynchronously in parallel background task.
        """
        self.detected_speakers.add(speaker)
        clean_text = text.strip()
        if not clean_text:
            return {}

        curr_turn_id = turn_id if turn_id is not None else (len(self.transcript) + 1)
        entry_id = msg_id or f"{self.session_id}-turn-{curr_turn_id}"

        speaker_role = self.session_speaker_roles.get(speaker, "unknown")
        if speaker == "Candidate":
            speaker_role = "candidate"
            self.session_speaker_roles[speaker] = "candidate"
        elif speaker == "Interviewer":
            speaker_role = "interviewer"
            self.session_speaker_roles[speaker] = "interviewer"

        # Same-Speaker Utterance Stitching Engine (Merges rapid consecutive chunks if allow_merge is True)
        if allow_merge and self.transcript:
            last_entry = self.transcript[-1]
            if last_entry.get("speaker") == speaker:
                # Merge into existing message bubble
                last_entry["text"] = (last_entry.get("text", "") + " " + clean_text).strip()
                last_entry["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                last_entry["speaker_role"] = speaker_role
                if "source" not in last_entry:
                    last_entry["source"] = source
                if "id" not in last_entry:
                    last_entry["id"] = entry_id
                if "turn_id" not in last_entry:
                    last_entry["turn_id"] = curr_turn_id
                
                # Retrieve last question if candidate
                last_q = ""
                if speaker_role == "candidate" or speaker == "Candidate":
                    for msg in reversed(self.transcript[:-1]):
                        if msg.get("speaker_role") == "interviewer" or msg.get("speaker") == "Interviewer":
                            last_q = msg.get("text", "")
                            break
                            
                try:
                    await self.repo.save_session(self.session_id, {"transcript": self.transcript})
                except Exception as save_err:
                    logger.debug(f"Immediate transcript save warning: {save_err}")

                # Synchronous Initial Role Resolution with updated transcript
                if not self._are_roles_resolved():
                    await self._resolve_initial_roles()
                    speaker_role = self.session_speaker_roles.get(speaker, "unknown")
                    last_entry["speaker_role"] = speaker_role

                if speaker_role == "candidate" or speaker == "Candidate":
                    asyncio.create_task(self._check_and_trigger_provisional_suggestions(last_entry, is_final, websocket))

                if is_final:
                    bg_task = asyncio.create_task(self._update_all_background_llm_tasks(last_entry, last_q, websocket))
                    self.background_tasks.add(bg_task)
                    bg_task.add_done_callback(self.background_tasks.discard)

                    if self.enable_qa_fsm and self.qa_fsm:
                        if self._are_roles_resolved():
                            await self._flush_unresolved_buffer()
                            try:
                                await self.qa_fsm.on_turn(last_entry)
                            except Exception as fsm_err:
                                logger.error(f"[QA_FSM] Error processing turn: {fsm_err}")
                        else:
                            if last_entry not in self._unresolved_role_buffer:
                                self._unresolved_role_buffer.append(last_entry)
                return last_entry

        # Retrieve the last interviewer question from transcript history
        last_question = ""
        if speaker_role == "candidate" or speaker == "Candidate":
            for msg in reversed(self.transcript):
                if msg.get("speaker_role") == "interviewer" or msg.get("speaker") == "Interviewer":
                    last_question = msg.get("text", "")
                    break

        # Check if updating an existing turn (e.g. from progressive extension or late arrival)
        for msg in self.transcript:
            if (turn_id is not None and msg.get("turn_id") == curr_turn_id) or (msg_id and msg.get("id") == entry_id):
                if not allow_merge or clean_text.startswith(msg.get("text", "")):
                    msg["text"] = clean_text
                elif not msg.get("text", "").endswith(clean_text):
                    msg["text"] = f"{msg.get('text', '')} {clean_text}".strip()
                msg["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                msg["speaker_role"] = speaker_role
                try:
                    await self.repo.save_session(self.session_id, {"transcript": self.transcript})
                except Exception as save_err:
                    logger.debug(f"Immediate transcript save warning: {save_err}")
                # Synchronous Initial Role Resolution with updated transcript
                if not self._are_roles_resolved():
                    await self._resolve_initial_roles()
                    speaker_role = self.session_speaker_roles.get(speaker, "unknown")
                    msg["speaker_role"] = speaker_role

                if speaker_role == "candidate" or speaker == "Candidate":
                    asyncio.create_task(self._check_and_trigger_provisional_suggestions(msg, is_final, websocket))

                if is_final and not msg.get("_llm_evaluated"):
                    msg["_llm_evaluated"] = True
                    bg_task = asyncio.create_task(self._update_all_background_llm_tasks(msg, last_question, websocket))
                    self.background_tasks.add(bg_task)
                    bg_task.add_done_callback(self.background_tasks.discard)

                    if self.enable_qa_fsm and self.qa_fsm:
                        if self._are_roles_resolved():
                            await self._flush_unresolved_buffer()
                            try:
                                await self.qa_fsm.on_turn(msg)
                            except Exception as fsm_err:
                                logger.error(f"[QA_FSM] Error processing turn: {fsm_err}")
                        else:
                            if msg not in self._unresolved_role_buffer:
                                self._unresolved_role_buffer.append(msg)
                return msg

        message = {
            "id": entry_id,
            "turn_id": curr_turn_id,
            "speaker": speaker,
            "speaker_role": speaker_role,
            "text": clean_text,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "source": source
        }

        self.transcript.append(message)

        # Immediate DB persistence of new transcript turn
        try:
            await self.repo.save_session(self.session_id, {"transcript": self.transcript})
        except Exception as save_err:
            logger.debug(f"Immediate transcript save warning: {save_err}")

        # Synchronous Initial Role Resolution with newly appended turn in transcript
        if not self._are_roles_resolved():
            await self._resolve_initial_roles()
            speaker_role = self.session_speaker_roles.get(speaker, "unknown")
            message["speaker_role"] = speaker_role

        if speaker_role == "candidate" or speaker == "Candidate":
            asyncio.create_task(self._check_and_trigger_provisional_suggestions(message, is_final, websocket))

        # Trigger concurrent background processing (non-blocking, <5ms return)
        if is_final:
            message["_llm_evaluated"] = True
            bg_task = asyncio.create_task(self._update_all_background_llm_tasks(message, last_question, websocket))
            self.background_tasks.add(bg_task)
            bg_task.add_done_callback(self.background_tasks.discard)

            if self.enable_qa_fsm and self.qa_fsm:
                if self._are_roles_resolved():
                    await self._flush_unresolved_buffer()
                    try:
                        await self.qa_fsm.on_turn(message)
                    except Exception as fsm_err:
                        logger.error(f"[QA_FSM] Error processing turn: {fsm_err}")
                else:
                    self._unresolved_role_buffer.append(message)

        return message

    def get_transcript(self) -> List[Dict[str, Any]]:
        """Returns the current transcript history list."""
        return self.transcript

    def get_intelligence(self) -> Dict[str, Any]:
        """Returns the current conversation intelligence state."""
        return self.intelligence

    def get_assistance(self) -> Dict[str, Any]:
        """Returns the current conversation copilot suggestions state."""
        if self.initial_suggestions:
            self.assistance["initial_suggestions"] = list(self.initial_suggestions)
        if self.dynamic_suggestions:
            self.assistance["dynamic_suggestions"] = list(self.dynamic_suggestions)
            self.assistance["suggested_follow_up_questions"] = list(self.dynamic_suggestions)
        if self.scenario_questions:
            self.assistance["scenario_questions"] = list(self.scenario_questions)
            self.assistance["suggested_practical_questions"] = list(self.scenario_questions)
        if self.verification_questions:
            self.assistance["verification_questions"] = list(self.verification_questions)
        if self.active_follow_up_items:
            self.assistance["structured_follow_ups"] = list(self.active_follow_up_items)
        return self.assistance

    def get_dynamic_suggestions(self) -> List[str]:
        """Returns the latest dynamic suggestions generated from the latest Q+A pair."""
        return self.dynamic_suggestions

    def get_initial_suggestions(self) -> List[str]:
        """Returns the exactly 2 initial suggestions generated at interview start."""
        return self.initial_suggestions

    def get_scenario_questions(self) -> List[str]:
        """Returns the exactly 5 static scenario questions generated once per session."""
        return self.scenario_questions

    def get_verification_questions(self) -> List[str]:
        """Returns the exactly 5 static verification questions generated once per session."""
        return self.verification_questions

    async def precompile(self) -> CompactProfile:
        """
        Phase 1: Pre-compiles JD and Resume into a CompactProfile.
        Generates initial suggestions, scenario questions, and verification questions in 
        a SINGLE consolidated LLM call, persisting artifacts to disk and repository.
        """
        if self.compact_profile is not None:
            return self.compact_profile

        async with self._precompile_lock:
            if self.compact_profile is not None:
                return self.compact_profile

            # Check if compact_profile is already on disk
            for target_dir in [os.path.join("interviews", str(self.session_id)), os.path.join(getattr(self.repo, "directory", "copilots"), str(self.session_id))]:
                p = os.path.join(target_dir, "compact_profile.json")
                if os.path.exists(p):
                    try:
                        with open(p, "r", encoding="utf-8") as pf:
                            cp_data = json.load(pf)
                            loaded = CompactProfile(**cp_data)
                            if (
                                len(loaded.initial_questions) >= 2
                                and len(loaded.scenario_questions) == 5
                                and len(loaded.verification_questions) == 5
                            ):
                                self.compact_profile = loaded
                                break
                    except Exception:
                        pass

            if self.compact_profile is None:
                target_storage = getattr(self.repo, "directory", Settings.DEFAULT_STORAGE_DIR)
                precompiler = SessionPreCompiler(client=self.client, model=self.model)
                profile = await precompiler.compile_session(
                    session_id=str(self.session_id),
                    jd=self.jd,
                    resume=self.resume,
                    storage_dir=target_storage
                )
                self.compact_profile = profile

            # Populate in-memory structures from compact profile
            if len(self.compact_profile.initial_questions) >= 2:
                self.initial_suggestions = list(self.compact_profile.initial_questions[:2])
                self._initial_suggestions_generated = True
                self.assistance["initial_suggestions"] = list(self.initial_suggestions)
                if not self.assistance.get("suggested_follow_up_questions"):
                    self.assistance["suggested_follow_up_questions"] = list(self.initial_suggestions)
                self._initialize_initial_kickoff_follow_ups()

            if (
                len(self.compact_profile.scenario_questions) == 5
                and len(self.compact_profile.verification_questions) == 5
            ):
                self.scenario_questions = list(self.compact_profile.scenario_questions)
                self.verification_questions = list(self.compact_profile.verification_questions)
                self.static_questions_generated = True
                self.assistance["scenario_questions"] = list(self.scenario_questions)
                self.assistance["suggested_practical_questions"] = list(self.scenario_questions)
                self.assistance["verification_questions"] = list(self.verification_questions)

            self.assistance["compact_profile"] = self.compact_profile.to_dict()

            # Save session update to repository
            try:
                await self.repo.save_session(str(self.session_id), {
                    "compact_profile": self.compact_profile.to_dict(),
                    "initial_suggestions": self.initial_suggestions,
                    "scenario_questions": self.scenario_questions,
                    "verification_questions": self.verification_questions,
                    "assistance": self.assistance
                })
            except Exception as repo_err:
                logger.warning(f"[PreCompiler] Failed saving precompiled profile to repository: {repo_err}")

            return self.compact_profile

    async def generate_initial_suggestions(self) -> List[str]:
        """
        Phase 2S / Phase 1: Generates exactly 2 initial interview question suggestions based on
        JD and Resume when the session enters active/IN_MEETING state.
        
        Guarantees:
        - Runs ONCE per session (generation_count = 1).
        - Consolidated with static questions via SessionPreCompiler (1 LLM call total).
        - Checked against existing cache & persistence before calling LLM.
        - Exactly 2 suggestions returned.
        - Persisted to disk and database.
        - Broadcast to connected dashboard clients.
        - Completely non-blocking and safe against LLM errors.
        """
        # Guard 1: Already generated or populated in memory
        if self._initial_suggestions_generated or len(self.initial_suggestions) >= 2:
            logger.info(f"[Phase2S] Initial suggestions already available in memory for session {self.session_id}: {self.initial_suggestions}")
            return self.initial_suggestions

        # Guard 2: Already in progress (concurrency lock)
        if self._initial_suggestions_in_progress:
            logger.info(f"[Phase2S] Initial suggestions generation already in progress for session {self.session_id}")
            return self.initial_suggestions

        # Guard 3: Completed session or Service Off
        if getattr(self, "service_off", False):
            logger.info(f"[Phase2S] Session {self.session_id} is Service Off; skipping suggestion generation.")
            return self.initial_suggestions

        session_dir = os.path.join("interviews", str(self.session_id))
        if os.path.exists(os.path.join(session_dir, "service_off.flag")):
            logger.info(f"[Phase2S] Service Off flag detected for session {self.session_id}; skipping suggestion generation.")
            return self.initial_suggestions

        # Guard 4: Check if persisted on disk from earlier run
        persisted_file = os.path.join(session_dir, "initial_suggestions.json")
        if os.path.exists(persisted_file):
            try:
                with open(persisted_file, "r", encoding="utf-8") as pf:
                    data = json.load(pf)
                    loaded = data.get("initial_suggestions", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                    if len(loaded) >= 2:
                        self.initial_suggestions = loaded[:2]
                        self._initial_suggestions_generated = True
                        self.assistance["initial_suggestions"] = list(self.initial_suggestions)
                        if not self.assistance.get("suggested_follow_up_questions"):
                            self.assistance["suggested_follow_up_questions"] = list(self.initial_suggestions)
                        logger.info(f"[Phase2S] Loaded {len(self.initial_suggestions)} persisted initial suggestions for {self.session_id}")
                        return self.initial_suggestions
            except Exception as load_err:
                logger.warning(f"[Phase2S] Error loading persisted initial suggestions: {load_err}")

        # Execute consolidated pre-compilation (Phase 1)
        self._initial_suggestions_in_progress = True
        try:
            self.initial_suggestions_generation_count += 1
            logger.info(
                f"[Phase1/Phase2S] Pre-compiling session for initial suggestions {self.session_id} "
                f"(count={self.initial_suggestions_generation_count})..."
            )
            profile = await self.precompile()
            if profile and profile.initial_questions:
                self.initial_suggestions = profile.initial_questions[:2]
                self._initial_suggestions_generated = True
                self._initialize_initial_kickoff_follow_ups()

            logger.info(
                f"[Phase1/Phase2S] Successfully finalized initial suggestions for session {self.session_id}: "
                f"{self.initial_suggestions}"
            )

            # Broadcast updated state to all connected dashboards
            if getattr(self, "on_update_callback", None):
                try:
                    res = self.on_update_callback()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as cb_err:
                    logger.debug(f"[Phase2S] on_update_callback notification: {cb_err}")

            return self.initial_suggestions

        except Exception as gen_err:
            logger.error(f"[Phase2S] Unexpected error generating initial suggestions: {gen_err}")
            return self.initial_suggestions
        finally:
            self._initial_suggestions_in_progress = False

    async def generate_static_scenario_verification_questions(self) -> Dict[str, List[str]]:
        """
        Phase 2X / Phase 1: Generates exactly 5 Scenario questions and exactly 5 Verification questions
        based purely on the Job Description and Candidate Resume.
        
        Guarantees:
        - Generated ONCE per session (static_questions_generation_count = 1).
        - Consolidated with initial suggestions via SessionPreCompiler (1 LLM call total).
        - Checked against in-memory lock, existing cache & persistence before calling LLM.
        - Uses ONLY JD and Resume (no transcript or conversation history).
        - Exactly 5 Scenario + exactly 5 Verification questions locked.
        - Persisted to disk and database.
        - Broadcast to connected dashboard clients.
        - Never regenerated by transcript, candidate answers, accuracy evaluation, or reconnects.
        """
        # Guard 1: Already generated and locked in memory
        if self.static_questions_generated and len(self.scenario_questions) == 5 and len(self.verification_questions) == 5:
            logger.info(f"[Phase2X] Static questions already locked in memory for session {self.session_id}")
            return {
                "scenario_questions": list(self.scenario_questions),
                "verification_questions": list(self.verification_questions)
            }

        # Guard 2: Already in progress (concurrency lock)
        if self._static_questions_in_progress:
            logger.info(f"[Phase2X] Static questions generation already in progress for session {self.session_id}")
            return {
                "scenario_questions": list(self.scenario_questions),
                "verification_questions": list(self.verification_questions)
            }

        # Guard 3: Completed session or Service Off
        if getattr(self, "service_off", False):
            logger.info(f"[Phase2X] Session {self.session_id} is Service Off; skipping static question generation.")
            return {"scenario_questions": [], "verification_questions": []}

        session_dir = os.path.join("interviews", str(self.session_id))
        if os.path.exists(os.path.join(session_dir, "service_off.flag")):
            logger.info(f"[Phase2X] Service Off flag detected for session {self.session_id}; skipping static question generation.")
            return {"scenario_questions": [], "verification_questions": []}

        # Guard 4: Check if persisted on disk from earlier run
        persisted_file = os.path.join(session_dir, "static_questions.json")
        if os.path.exists(persisted_file):
            try:
                with open(persisted_file, "r", encoding="utf-8") as pf:
                    data = json.load(pf)
                    sc_q = data.get("scenario_questions", [])
                    ver_q = data.get("verification_questions", [])
                    if len(sc_q) == 5 and len(ver_q) == 5:
                        self.scenario_questions = list(sc_q)
                        self.verification_questions = list(ver_q)
                        self.static_questions_generated = True
                        self.assistance["scenario_questions"] = list(sc_q)
                        self.assistance["suggested_practical_questions"] = list(sc_q)
                        self.assistance["verification_questions"] = list(ver_q)
                        logger.info(f"[Phase2X] Loaded 5+5 persisted static questions for {self.session_id}")
                        return {
                            "scenario_questions": list(self.scenario_questions),
                            "verification_questions": list(self.verification_questions)
                        }
            except Exception as load_err:
                logger.warning(f"[Phase2X] Error loading persisted static questions: {load_err}")

        # Execute consolidated pre-compilation (Phase 1)
        self._static_questions_in_progress = True
        try:
            self.static_questions_generation_count += 1
            logger.info(
                f"[Phase1/Phase2X] Pre-compiling session for static questions {self.session_id} "
                f"(count={self.static_questions_generation_count})..."
            )
            profile = await self.precompile()
            if profile:
                self.scenario_questions = list(profile.scenario_questions[:5])
                self.verification_questions = list(profile.verification_questions[:5])
                if len(self.scenario_questions) == 5 and len(self.verification_questions) == 5:
                    self.static_questions_generated = True
                    self.assistance["scenario_questions"] = list(self.scenario_questions)
                    self.assistance["suggested_practical_questions"] = list(self.scenario_questions)
                    self.assistance["verification_questions"] = list(self.verification_questions)

            logger.info(
                f"[Phase1/Phase2X] Successfully finalized static questions for session {self.session_id}: "
                f"5 scenario, 5 verification"
            )

            # Broadcast updated state to all connected dashboards
            if getattr(self, "on_update_callback", None):
                try:
                    res = self.on_update_callback()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as cb_err:
                    logger.debug(f"[Phase2X] on_update_callback notification: {cb_err}")

            return {
                "scenario_questions": list(self.scenario_questions),
                "verification_questions": list(self.verification_questions)
            }

        except Exception as gen_err:
            logger.error(f"[Phase2X] Unexpected error generating static questions: {gen_err}")
            return {
                "scenario_questions": list(self.scenario_questions),
                "verification_questions": list(self.verification_questions)
            }
        finally:
            self._static_questions_in_progress = False

    def _find_latest_qa_pair(self) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], str]]:
        """
        Finds the latest finalized candidate turn and the preceding interviewer question turn.
        Enforces that it is strictly an interviewer -> candidate exchange (no intervening candidate turns).
        Returns (interviewer_msg, candidate_msg, pair_id) or None if no valid pair exists.
        """
        candidate_msg = None
        cand_idx = -1
        # Search backward for the latest candidate turn
        for idx in range(len(self.transcript) - 1, -1, -1):
            t = self.transcript[idx]
            role = t.get("speaker_role")
            spk = t.get("speaker")
            if (role == "candidate" or spk == "Candidate") and t.get("text", "").strip():
                candidate_msg = t
                cand_idx = idx
                break

        if not candidate_msg or cand_idx <= 0:
            return None

        # Search backward before candidate turn for preceding interviewer turn
        interviewer_msg = None
        interviewer_idx = -1
        for idx in range(cand_idx - 1, -1, -1):
            t = self.transcript[idx]
            role = t.get("speaker_role")
            spk = t.get("speaker")
            if (role == "interviewer" or spk == "Interviewer") and t.get("text", "").strip():
                interviewer_msg = t
                interviewer_idx = idx
                break

        if not interviewer_msg:
            return None

        # Requirement 8: Ensure there is no intervening candidate turn between interviewer and candidate
        for idx in range(interviewer_idx + 1, cand_idx):
            t = self.transcript[idx]
            role = t.get("speaker_role")
            spk = t.get("speaker")
            if (role == "candidate" or spk == "Candidate") and t.get("text", "").strip():
                # Intervening candidate turn found -> candidate -> candidate, not interviewer -> candidate
                return None

        q_id = interviewer_msg.get("turn_id") if interviewer_msg.get("turn_id") is not None else interviewer_msg.get("id")
        a_id = candidate_msg.get("turn_id") if candidate_msg.get("turn_id") is not None else candidate_msg.get("id")
        pair_id = f"Q{q_id}_A{a_id}"

        return (interviewer_msg, candidate_msg, pair_id)

    async def _check_and_trigger_dynamic_suggestions(self, websocket: Any = None):
        """
        Phase 2T: Identifies any unaddressed logical interviewer-question + candidate-answer
        pair in the finalized transcript and triggers generation of exactly 2 dynamic suggestions.
        """
        # Guard: Completed session or Service Off
        if getattr(self, "service_off", False):
            return
        session_dir = os.path.join("interviews", self.session_id)
        if os.path.exists(os.path.join(session_dir, "service_off.flag")):
            return

        qa_pair = self._find_latest_qa_pair()
        if not qa_pair:
            return

        interviewer_msg, candidate_msg, pair_id = qa_pair

        # Guard: Exactly once per logical Q+A pair
        if pair_id in self.processed_qa_pairs:
            return

        # Mark processed immediately to prevent duplicate runs
        self.processed_qa_pairs.add(pair_id)

        # Increment sequence number to prevent race conditions from older async tasks
        self.dynamic_suggestions_sequence += 1
        task_seq = self.dynamic_suggestions_sequence

        interviewer_q = interviewer_msg.get("text", "").strip()
        candidate_a = candidate_msg.get("text", "").strip()

        logger.info(
            f"[Phase2T] Triggering dynamic suggestions for pair {pair_id} (seq={task_seq}): "
            f"Q='{interviewer_q[:40]}...' A='{candidate_a[:40]}...'"
        )

        async def _run_dynamic_generation():
            try:
                start_time = time.time()
                suggestions = await self.copilot_assistant.generate_dynamic_suggestions(
                    jd=self.jd,
                    resume=self.resume,
                    interviewer_question=interviewer_q,
                    candidate_answer=candidate_a,
                    session_id=self.session_id
                )

                if len(suggestions) > 2:
                    suggestions = suggestions[:2]

                # Race condition guard: ignore if a newer task sequence has already completed
                if task_seq < self.latest_completed_suggestion_seq:
                    logger.info(f"[Phase2T] Discarding stale suggestions for pair {pair_id} (task_seq={task_seq} < latest={self.latest_completed_suggestion_seq})")
                    return

                self.latest_completed_suggestion_seq = task_seq
                self._reconcile_follow_up_suggestions(
                    new_suggestions=suggestions,
                    q_id=interviewer_turn_id,
                    pair_id=pair_id,
                    is_provisional=False,
                    task_seq=task_seq
                )
                if self.initial_suggestions:
                    self.assistance["initial_suggestions"] = list(self.initial_suggestions)

                duration = time.time() - start_time
                record = {
                    "pair_id": pair_id,
                    "sequence": task_seq,
                    "interviewer_turn_id": interviewer_msg.get("turn_id"),
                    "candidate_turn_id": candidate_msg.get("turn_id"),
                    "interviewer_text": interviewer_q,
                    "candidate_text": candidate_a,
                    "suggestions": suggestions,
                    "duration_seconds": round(duration, 2),
                    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
                }
                self.dynamic_suggestions_history.append(record)

                # Persist to disk and repository
                try:
                    os.makedirs(session_dir, exist_ok=True)
                    dyn_file = os.path.join(session_dir, "dynamic_suggestions.json")
                    with open(dyn_file, "w", encoding="utf-8") as f:
                        json.dump({
                            "session_id": self.session_id,
                            "latest_pair_id": pair_id,
                            "latest_suggestions": suggestions,
                            "history": self.dynamic_suggestions_history
                        }, f, indent=2)
                except Exception as disk_err:
                    logger.warning(f"[Phase2T] Error saving dynamic_suggestions.json: {disk_err}")

                try:
                    await self.repo.save_session(self.session_id, {
                        "dynamic_suggestions": suggestions,
                        "assistance": self.assistance
                    })
                except Exception as repo_err:
                    logger.warning(f"[Phase2T] Error updating repo with dynamic suggestions: {repo_err}")

                logger.info(f"[Phase2T] Dynamic suggestions ready for pair {pair_id} in {duration:.2f}s: {suggestions}")

                # Broadcast to connected dashboard clients
                if websocket:
                    try:
                        await websocket.send_json({
                            "type": "copilot_update",
                            "session_id": self.session_id,
                            "transcript": self.transcript,
                            "intelligence": self.intelligence,
                            "assistance": self.assistance,
                            "dynamic_suggestions": suggestions
                        })
                    except Exception as ws_err:
                        logger.debug(f"[Phase2T] WebSocket push error: {ws_err}")

                if getattr(self, "on_update_callback", None):
                    try:
                        res = self.on_update_callback()
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception as cb_err:
                        logger.debug(f"[Phase2T] on_update_callback notification: {cb_err}")

            except Exception as dyn_err:
                logger.error(f"[Phase2T] Error generating dynamic suggestions: {dyn_err}")

        # Launch in background task and track in background_tasks
        dyn_task = asyncio.create_task(_run_dynamic_generation())
        self.background_tasks.add(dyn_task)
        dyn_task.add_done_callback(self.background_tasks.discard)
        return dyn_task

    async def trigger_dynamic_suggestions(self, websocket: Any = None):
        """Public alias to trigger dynamic suggestions checking (legacy)."""
        return await self._check_and_trigger_dynamic_suggestions(websocket=websocket)

    # -------------------------------------------------------------
    # Phase 2U: 15-Second LLM Q/A Checkpoint Engine
    # -------------------------------------------------------------

    async def _handle_fsm_completed_qa(self, confirmed_qa_record: Dict[str, Any], websocket: Any = None) -> None:
        """
        Phase 3: Callback handler invoked when the deterministic QAStateMachine completes a Q/A pair.
        Preserves 100% parity with legacy checkpoint flow for dynamic suggestions and accuracy evaluation.
        """
        pair_id = confirmed_qa_record.get("pair_id")
        if pair_id in self.processed_qa_pairs:
            logger.info(f"[QA_FSM_SKIP] session_id={self.session_id} pair_id={pair_id} reason=already_processed")
            return

        self.processed_qa_pairs.add(pair_id)
        q_id = confirmed_qa_record.get("question_turn_id")
        a_ids = confirmed_qa_record.get("answer_turn_ids", [])
        self.last_processed_question_id = q_id
        if a_ids:
            self.last_processed_answer_id = a_ids[-1]

        self.checkpoint_number += 1
        confirmed_qa_record["checkpoint_number"] = self.checkpoint_number

        # Update in-place if this question was already recorded (e.g. from earlier silence timeout), else append
        existing_idx = next(
            (i for i, qa in enumerate(self.confirmed_qa_pairs) if qa.get("question_turn_id") == q_id),
            None
        )
        if existing_idx is not None:
            prev_qa = self.confirmed_qa_pairs[existing_idx]
            prev_a_ids = prev_qa.get("answer_turn_ids", [])
            new_a_ids = confirmed_qa_record.get("answer_turn_ids", [])
            answer_turn_ids_changed = (prev_a_ids != new_a_ids)

            if answer_turn_ids_changed:
                logger.info(
                    f"[QA_FSM] Answer turn IDs changed for Q{q_id}: prev={prev_a_ids} -> new={new_a_ids}. "
                    f"Invalidating previous score and scheduling re-evaluation."
                )
                qa_fsm_metrics["qa_fsm_answer_mutation_total"] += 1
                qa_fsm_metrics["qa_fsm_re_evaluation_total"] += 1
                confirmed_qa_record["accuracy_score"] = None
                confirmed_qa_record["evaluation"] = None
                confirmed_qa_record["evaluation_status"] = "pending_re_evaluation"

                # Invalidate cache so that re-evaluation triggers
                prev_pair_id = prev_qa.get("pair_id")
                if prev_pair_id in self.evaluated_qa_ids:
                    self.evaluated_qa_ids.discard(prev_pair_id)
                if pair_id in self.evaluated_qa_ids:
                    self.evaluated_qa_ids.discard(pair_id)
            else:
                if prev_qa.get("accuracy_score") is not None and confirmed_qa_record.get("accuracy_score") is None:
                    confirmed_qa_record["accuracy_score"] = prev_qa["accuracy_score"]
                if prev_qa.get("evaluation") is not None and confirmed_qa_record.get("evaluation") is None:
                    confirmed_qa_record["evaluation"] = prev_qa["evaluation"]

            self.confirmed_qa_pairs[existing_idx] = confirmed_qa_record
        else:
            self.confirmed_qa_pairs.append(confirmed_qa_record)

        logger.info(
            f"[QA_FSM_CONFIRMED] session_id={self.session_id} pair_id={pair_id} "
            f"q_id={q_id} a_ids={a_ids} reason={confirmed_qa_record.get('reason')}"
        )

        # Persist confirmed_qa_pairs to disk and DB repository
        try:
            await self.repo.save_session(self.session_id, {
                "confirmed_qa_pairs": self.confirmed_qa_pairs
            })
        except Exception as save_err:
            logger.warning(f"[QA_FSM] Failed saving confirmed_qa_pairs: {save_err}")

        # Phase 4B: Production Execution via UnifiedQAWorker or Legacy Pipeline Fallback
        ws = websocket or getattr(self, "active_websocket", None)
        if self.enable_unified_qa and self.unified_qa_worker:
            qa_prod_task = asyncio.create_task(
                self._execute_unified_qa_production_flow(
                    pair_id=pair_id,
                    q_id=q_id,
                    a_ids=a_ids,
                    confirmed_qa_record=confirmed_qa_record,
                    websocket=ws
                )
            )
            self.background_tasks.add(qa_prod_task)
            qa_prod_task.add_done_callback(self.background_tasks.discard)
        else:
            await self._execute_legacy_post_qa_flow(
                pair_id=pair_id,
                q_id=q_id,
                a_ids=a_ids,
                confirmed_qa_record=confirmed_qa_record,
                websocket=ws
            )
            if self.enable_unified_qa_shadow and self.unified_qa_worker:
                shadow_task = asyncio.create_task(
                    self._run_shadow_unified_qa_worker(
                        pair_id=pair_id,
                        question=confirmed_qa_record["question"],
                        answer=confirmed_qa_record["answer"],
                        confirmed_qa_record=confirmed_qa_record
                    )
                )
                self.background_tasks.add(shadow_task)
                shadow_task.add_done_callback(self.background_tasks.discard)

    def start_qa_checkpoint(self, websocket: Any = None):
        """
        Starts QA completion tracking.
        If ENABLE_QA_FSM is True, operates in event-driven mode (no 15s polling loop).
        If ENABLE_QA_FSM is False, falls back to legacy 15s background polling loop.
        """
        if websocket:
            self.active_websocket = websocket

        # Guard: Service Off or completed session
        if getattr(self, "service_off", False):
            return
        session_dir = os.path.join("interviews", str(self.session_id))
        if os.path.exists(os.path.join(session_dir, "service_off.flag")):
            return

        if self.enable_qa_fsm:
            self.qa_checkpoint_running = True
            logger.info(f"[QA_FSM] Operating in event-driven FSM mode for session {self.session_id} (15s polling suppressed).")
            return

        # Legacy Polling Path
        from services.copilot.src.services.qa_state_machine import qa_fsm_metrics
        qa_fsm_metrics["qa_fsm_fallback_to_legacy_total"] += 1

        if self.qa_checkpoint_running and self.qa_checkpoint_task and not self.qa_checkpoint_task.done():
            return

        self.qa_checkpoint_running = True
        self.qa_checkpoint_task = asyncio.create_task(self._run_qa_checkpoint_loop(websocket))
        self.background_tasks.add(self.qa_checkpoint_task)
        self.qa_checkpoint_task.add_done_callback(self.background_tasks.discard)
        logger.info(f"[QA_CHECKPOINT] Started legacy 15-second checkpoint loop for session {self.session_id}")

    def stop_qa_checkpoint(self, cancel_evaluations: bool = True):
        """
        Stops and cancels QA tracking cleanly.
        """
        self.qa_checkpoint_running = False
        if hasattr(self, "qa_fsm") and self.qa_fsm:
            self.qa_fsm.close()

        if self.qa_checkpoint_task and not self.qa_checkpoint_task.done():
            self.qa_checkpoint_task.cancel()
            logger.info(f"[QA_CHECKPOINT] Cancelled checkpoint task for session {self.session_id}")
        self.qa_checkpoint_task = None

        # Phase 2V: Clean up any active evaluation tasks safely if requested
        if cancel_evaluations:
            for qa_id, task in list(self.active_evaluation_tasks.items()):
                if not task.done():
                    task.cancel()
            self.active_evaluation_tasks.clear()

    async def _run_qa_checkpoint_loop(self, websocket: Any = None):
        """
        Session-scoped background loop that ticks every 15 seconds.
        Evaluates whether meaningful new conversation has arrived, and if so,
        invokes the completed-Q/A detector LLM.
        """
        try:
            while self.qa_checkpoint_running:
                await asyncio.sleep(self.qa_checkpoint_interval)

                if not self.qa_checkpoint_running:
                    break

                # Check for Service Off or completion flags
                if getattr(self, "service_off", False) or os.path.exists(os.path.join("interviews", self.session_id, "service_off.flag")):
                    logger.info(f"[QA_CHECKPOINT] Service off detected for session {self.session_id}. Stopping loop.")
                    self.stop_qa_checkpoint()
                    break

                await self.run_qa_checkpoint_cycle(websocket=websocket)
        except asyncio.CancelledError:
            logger.debug(f"[QA_CHECKPOINT] Checkpoint loop cancelled for session {self.session_id}")
        except Exception as e:
            logger.error(f"[QA_CHECKPOINT] Unexpected error in checkpoint loop: {e}")
        finally:
            self.qa_checkpoint_running = False

    async def run_qa_checkpoint_cycle(self, websocket: Any = None) -> Optional[Dict[str, Any]]:
        """
        Executes a single 15-second checkpoint evaluation.
        Protected by self._qa_checkpoint_lock to prevent concurrent executions.
        """
        if self._qa_checkpoint_lock.locked():
            logger.debug(f"[QA_CHECKPOINT] Checkpoint cycle already in progress for session {self.session_id}, skipping concurrent tick.")
            return None

        async with self._qa_checkpoint_lock:
            self.checkpoint_number += 1
            self.last_checkpoint_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

            # 1. Optimization: Check whether meaningful new conversation has appeared
            current_transcript = list(self.transcript)
            total_turns = len(current_transcript)

            has_new_turns = total_turns > self.last_qa_checkpoint_turn_count
            valid_new_turns = False
            if has_new_turns:
                new_turns_slice = current_transcript[self.last_qa_checkpoint_turn_count:]
                valid_new_turns = any(bool(t.get("text", "").strip()) for t in new_turns_slice)

            logger.info(f"[QA_CHECKPOINT] session_id={self.session_id} new_turns={valid_new_turns}")

            if not valid_new_turns:
                logger.info(f"[QA_CHECKPOINT_SKIP] reason=no_new_conversation")
                return None

            # Update checkpoint turn progress marker
            self.last_qa_checkpoint_turn_count = total_turns
            if current_transcript:
                self.last_seen_turn_id = current_transcript[-1].get("turn_id")

            # 2. Call Q/A Decision LLM
            decision = await self.detect_completed_qa(current_transcript)
            self.last_qa_decision = decision

            if not decision or not decision.get("qa_ready"):
                reason = decision.get("reason", "unknown") if decision else "no_response"
                logger.info(f"[QA_NOT_READY] session_id={self.session_id} reason={reason}")
                return decision

            # 3. Strict Turn Validation
            is_valid, validation_reason, q_turn, a_turns = self._validate_qa_decision(decision, current_transcript)
            if not is_valid:
                logger.warning(f"[QA_VALIDATION_FAILED] session_id={self.session_id} reason={validation_reason}")
                decision["qa_ready"] = False
                decision["validation_error"] = validation_reason
                return decision

            # 4. Deduplication
            q_id = q_turn.get("turn_id") if q_turn.get("turn_id") is not None else q_turn.get("id")
            a_ids = [t.get("turn_id") if t.get("turn_id") is not None else t.get("id") for t in a_turns]
            pair_id = f"Q{q_id}_A{'_'.join(str(x) for x in a_ids)}"

            if pair_id in self.processed_qa_pairs:
                logger.info(f"[QA_CHECKPOINT_SKIP] session_id={self.session_id} pair_id={pair_id} reason=already_processed")
                return decision

            # Mark processed
            self.processed_qa_pairs.add(pair_id)
            self.last_processed_question_id = q_id
            self.last_processed_answer_id = a_ids[-1]

            logger.info(
                f"[QA_CONFIRMED] session_id={self.session_id} question_turn_id={q_id} answer_turn_ids={a_ids}"
            )

            confirmed_qa_record = {
                "pair_id": pair_id,
                "qa_id": pair_id,
                "question_turn_id": q_id,
                "answer_turn_ids": a_ids,
                "question": decision.get("question") or q_turn.get("text", ""),
                "answer": decision.get("answer") or " ".join(t.get("text", "") for t in a_turns),
                "confidence": decision.get("confidence", 1.0),
                "reason": decision.get("reason", ""),
                "checkpoint_number": self.checkpoint_number,
                "confirmed_at": datetime.datetime.now(datetime.timezone.utc).isoformat()
            }
            self.confirmed_qa_pairs.append(confirmed_qa_record)

            # Phase 4B: Production Execution via UnifiedQAWorker or Legacy Pipeline Fallback
            if self.enable_unified_qa and self.unified_qa_worker:
                qa_prod_task = asyncio.create_task(
                    self._execute_unified_qa_production_flow(
                        pair_id=pair_id,
                        q_id=q_id,
                        a_ids=a_ids,
                        confirmed_qa_record=confirmed_qa_record,
                        websocket=websocket
                    )
                )
                self.background_tasks.add(qa_prod_task)
                qa_prod_task.add_done_callback(self.background_tasks.discard)
            else:
                await self._execute_legacy_post_qa_flow(
                    pair_id=pair_id,
                    q_id=q_id,
                    a_ids=a_ids,
                    confirmed_qa_record=confirmed_qa_record,
                    websocket=websocket
                )
                if self.enable_unified_qa_shadow and self.unified_qa_worker:
                    shadow_task = asyncio.create_task(
                        self._run_shadow_unified_qa_worker(
                            pair_id=pair_id,
                            question=confirmed_qa_record["question"],
                            answer=confirmed_qa_record["answer"],
                            confirmed_qa_record=confirmed_qa_record
                        )
                    )
                    self.background_tasks.add(shadow_task)
                    shadow_task.add_done_callback(self.background_tasks.discard)

            return decision

    def _validate_qa_decision(
        self,
        decision: Dict[str, Any],
        transcript: List[Dict[str, Any]]
    ) -> Tuple[bool, str, Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Validates LLM-generated Q/A decision against actual transcript turns.
        Rules:
        1. question_turn_id must exist in current transcript.
        2. Every answer_turn_id must exist in current transcript.
        3. question turn must belong to Interviewer.
        4. All answer turns must belong to Candidate.
        5. Answer turns must occur chronologically after question turn.
        6. Answer turns must not already belong to an existing confirmed Q/A pair.
        Returns (is_valid, reason, question_turn, answer_turns).
        """
        raw_q_id = decision.get("question_turn_id")
        raw_a_ids = decision.get("answer_turn_ids")

        if raw_q_id is None:
            return False, "Missing question_turn_id", None, []

        if not raw_a_ids or not isinstance(raw_a_ids, list):
            return False, "answer_turn_ids must be a non-empty list", None, []

        # Build turn map and index map
        turn_map = {}
        index_map = {}
        for idx, t in enumerate(transcript):
            tid = t.get("turn_id")
            mid = t.get("id")
            if tid is not None:
                turn_map[str(tid)] = t
                index_map[str(tid)] = idx
            if mid:
                turn_map[str(mid)] = t
                index_map[str(mid)] = idx

        q_key = str(raw_q_id)
        if q_key not in turn_map:
            return False, f"question_turn_id '{raw_q_id}' not found in transcript", None, []

        q_turn = turn_map[q_key]
        q_idx = index_map[q_key]

        # Check question speaker role
        q_role = q_turn.get("speaker_role")
        q_spk = q_turn.get("speaker")
        if q_role != "interviewer" and q_spk != "Interviewer":
            return False, f"Question turn '{raw_q_id}' is not from Interviewer (role={q_role}, speaker={q_spk})", None, []

        # Check previous confirmed answer turns to ensure no reuse
        already_confirmed_a_ids = set()
        for prev in self.confirmed_qa_pairs:
            for prev_a in prev.get("answer_turn_ids", []):
                already_confirmed_a_ids.add(str(prev_a))

        # Validate answer turns
        a_turns = []
        for a_id in raw_a_ids:
            a_key = str(a_id)
            if a_key not in turn_map:
                return False, f"answer_turn_id '{a_id}' not found in transcript", None, []

            a_turn = turn_map[a_key]
            a_idx = index_map[a_key]

            # Check chronological ordering: answer turn must come after question turn
            if a_idx <= q_idx:
                return False, f"Answer turn '{a_id}' (index {a_idx}) does not occur after question turn (index {q_idx})", None, []

            # Check candidate role
            a_role = a_turn.get("speaker_role")
            a_spk = a_turn.get("speaker")
            if a_role != "candidate" and a_spk != "Candidate":
                return False, f"Answer turn '{a_id}' is not from Candidate (role={a_role}, speaker={a_spk})", None, []

            # Check answer turn reuse
            if a_key in already_confirmed_a_ids:
                return False, f"Answer turn '{a_id}' already belongs to a confirmed Q/A pair", None, []

            a_turns.append(a_turn)

        return True, "Valid", q_turn, a_turns

    async def detect_completed_qa(
        self,
        transcript: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        """
        Phase 2U: Dedicated completed-Q/A detector using DeepSeek LLM.
        Determines semantically whether an Interviewer Question + Candidate Answer pair is complete.
        """
        active_transcript = transcript if transcript is not None else self.transcript
        if not active_transcript:
            return {
                "qa_ready": False,
                "question_turn_id": None,
                "answer_turn_ids": [],
                "question": "",
                "answer": "",
                "confidence": 0.0,
                "reason": "No transcript available."
            }

        # Format recent transcript turns
        recent_turns = active_transcript[-25:] if len(active_transcript) > 25 else active_transcript
        turns_repr = []
        for t in recent_turns:
            t_id = t.get("turn_id") if t.get("turn_id") is not None else t.get("id")
            spk = t.get("speaker", "Unknown")
            role = t.get("speaker_role", "unknown")
            text = (t.get("text") or "").strip()
            turns_repr.append(f"Turn ID [{t_id}] | Speaker: {spk} | Role: {role} | Text: \"{text}\"")
        turns_text = "\n".join(turns_repr)

        # Build list of previously confirmed pair summaries
        if self.confirmed_qa_pairs:
            prev_summaries = []
            for p in self.confirmed_qa_pairs[-5:]:
                prev_summaries.append(
                    f"- Pair ID: {p.get('pair_id')} (Q turn: {p.get('question_turn_id')}, A turns: {p.get('answer_turn_ids')})"
                )
            previously_processed_summary = "\n".join(prev_summaries)
        else:
            previously_processed_summary = "None"

        # Known participants
        participants_summary = ", ".join(
            f"{spk} ({self.session_speaker_roles.get(spk, 'unknown')})"
            for spk in sorted(self.detected_speakers) if spk and spk != "System"
        ) or "None detected"

        prompt = f"""You are an expert conversational analyst evaluating a live technical interview.
Analyze the following recent interview conversation and determine if a NEW completed Interviewer Question + Candidate Answer pair has occurred.

Target Job Description:
{wrap_untrusted_data("job_description", self.jd.strip() if self.jd else "N/A")}

Candidate Resume:
{wrap_untrusted_data("candidate_resume", self.resume.strip() if self.resume else "N/A")}

Known Participants and Roles:
{wrap_untrusted_data("participants_summary", participants_summary)}

Previously Processed Q/A Pairs (DO NOT re-detect these):
{wrap_untrusted_data("previously_processed_qa_pairs", previously_processed_summary)}

Recent Conversation Turns:
{wrap_untrusted_data("recent_conversation_turns", turns_text)}

CRITICAL RULES:
1. An Interviewer asks technical questions, and a Candidate provides answers.
2. A Candidate answer may span MULTIPLE transcript turns (e.g. if the candidate took a 4-5 second thinking pause, spoke in consecutive fragments, or gave a multi-part answer). If multiple candidate turns belong to the same answer, list ALL of them in "answer_turn_ids".
3. Conversational fillers like "uh", "umm", "let me think", "yeah" do NOT mean the answer is complete. Wait until a substantive answer is provided.
4. A 3-second or 4-5 second pause is NOT proof that an answer is complete. Determine completion from grammar, conversational meaning, and topic resolution.
5. If the candidate is still in the middle of answering (sentence unfinished, thought trailing off, or only gave a filler), qa_ready MUST be false.
6. If the interviewer just asked a question and the candidate has not answered yet, qa_ready MUST be false.
7. Do NOT re-identify any Q/A pair that was already processed.
8. The "question_turn_id" must be the EXACT Turn ID of the interviewer's question from the conversation turns above.
9. Every ID in "answer_turn_ids" must be an EXACT Turn ID of the candidate's answer from the conversation turns above. Never invent or hallucinate Turn IDs.
10. If no completed Q/A pair is ready, set "qa_ready": false.

Return ONLY valid JSON matching this schema:
{{
  "qa_ready": true,
  "question_turn_id": <int or str from conversation>,
  "answer_turn_ids": [<array of ints or strs from conversation>],
  "question": "<the actual interviewer question>",
  "answer": "<the consolidated candidate answer>",
  "confidence": <float between 0.0 and 1.0>,
  "reason": "<explanation why this Q+A is complete>"
}}

Or when no complete Q/A exists:
{{
  "qa_ready": false,
  "question_turn_id": null,
  "answer_turn_ids": [],
  "question": "",
  "answer": "",
  "confidence": 0.0,
  "reason": "<explanation why no complete Q+A was detected>"
}}
"""

        logger.info(f"[QA_DETECTOR] session_id={self.session_id} turn_count={len(recent_turns)}")

        try:
            t0 = time.monotonic()
            chat_completion = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": harden_system_prompt("You are an expert conversational analyst evaluating a live technical interview.")},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.1,
                response_format={"type": "json_object"}
            )
            duration_ms = int((time.monotonic() - t0) * 1000)

            if self.session_id and hasattr(chat_completion, "usage") and chat_completion.usage:
                try:
                    await usage_service.record_llm_usage(
                        session_id=self.session_id,
                        stage="qa_detector",
                        model=self.model,
                        usage=chat_completion.usage,
                        duration_ms=duration_ms,
                        call_identifier=None,
                    )
                except Exception as usage_err:
                    logger.warning(f"[QA_DETECTOR] Failed to record usage telemetry for session {self.session_id}: {usage_err}")

            raw_content = chat_completion.choices[0].message.content or "{}"
            decision = clean_json_loads(raw_content)
            if not isinstance(decision, dict):
                return {
                    "qa_ready": False,
                    "question_turn_id": None,
                    "answer_turn_ids": [],
                    "question": "",
                    "answer": "",
                    "confidence": 0.0,
                    "reason": "LLM returned non-dict JSON"
                }
            return decision
        except Exception as e:
            logger.error(f"[QA_DETECTOR] Error calling Q/A LLM: {e}")
            return {
                "qa_ready": False,
                "question_turn_id": None,
                "answer_turn_ids": [],
                "question": "",
                "answer": "",
                "confidence": 0.0,
                "reason": f"LLM error: {str(e)}"
            }

    def _is_evaluable_question(self, text: str) -> bool:
        """Determines if an interviewer utterance is an actual evaluable interview question rather than an interjection."""
        if not text:
            return False
        if hasattr(self, "qa_fsm") and self.qa_fsm:
            return self.qa_fsm._is_interview_question(text)
        cleaned = text.strip()
        words = cleaned.split()
        if len(words) < 4:
            return False
        t_lower = cleaned.lower()
        if cleaned.endswith("?"):
            return True
        return any(
            t_lower.startswith(qs) for qs in (
                "can you", "could you", "tell me", "what", "how", "why", "explain", "describe", "walk me through", "introduce"
            )
        )

    def _initialize_initial_kickoff_follow_ups(self) -> None:
        """Initializes structured follow-ups from precompiled kickoff questions."""
        if not self.initial_suggestions:
            return
        kickoff_items = []
        for idx, text in enumerate(self.initial_suggestions):
            item_id = f"sugg_init_{self.session_id}_{idx}"
            kickoff_items.append({
                "id": item_id,
                "text": text,
                "status": "final",
                "origin": "initial_precompiler",
                "question_id": None,
                "version": 1,
                "is_asked": False,
                "is_dismissed": False,
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
            })
        if not self.active_follow_up_items:
            self.active_follow_up_items = kickoff_items
        else:
            existing_ids = {item["id"] for item in self.active_follow_up_items}
            for k_item in reversed(kickoff_items):
                if k_item["id"] not in existing_ids:
                    self.active_follow_up_items.insert(0, k_item)
        self.assistance["structured_follow_ups"] = list(self.active_follow_up_items)

    def _reconcile_follow_up_suggestions(
        self,
        new_suggestions: List[str],
        q_id: Any,
        pair_id: Optional[str] = None,
        is_provisional: bool = False,
        task_seq: int = 0
    ) -> List[Dict[str, Any]]:
        """
        Reconciles follow-up suggestions in-place, updating status, maintaining stable IDs,
        bounding unpinned items, and synchronizing with self.dynamic_suggestions and self.assistance.
        """
        status_label = "provisional" if is_provisional else "final"
        origin_label = "provisional_stream" if is_provisional else "unified_qa"

        q_str = str(q_id) if q_id is not None else "unknown"
        updated_items: List[Dict[str, Any]] = []

        existing_for_q = [it for it in self.active_follow_up_items if str(it.get("question_id")) == q_str]
        other_items = [it for it in self.active_follow_up_items if str(it.get("question_id")) != q_str]

        matched_existing_ids = set()

        for idx, text in enumerate(new_suggestions):
            clean_txt = text.strip()
            if not clean_txt:
                continue
            item_id = f"sugg_{self.session_id}_Q{q_str}_{idx}"
            existing_match = next((it for it in existing_for_q if it["id"] == item_id and it["id"] not in matched_existing_ids), None)
            if existing_match:
                existing_match["text"] = clean_txt
                existing_match["status"] = status_label
                existing_match["version"] = existing_match.get("version", 1) + 1
                existing_match["origin"] = origin_label
                if pair_id:
                    existing_match["pair_id"] = pair_id
                existing_match["is_asked"] = existing_match.get("is_asked", False)
                existing_match["is_dismissed"] = existing_match.get("is_dismissed", False)
                existing_match["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                matched_existing_ids.add(existing_match["id"])
                updated_items.append(existing_match)
            else:
                new_item = {
                    "id": item_id,
                    "text": clean_txt,
                    "status": status_label,
                    "origin": origin_label,
                    "question_id": q_id,
                    "pair_id": pair_id,
                    "version": 1,
                    "is_asked": False,
                    "is_dismissed": False,
                    "sequence": task_seq,
                    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
                }
                matched_existing_ids.add(item_id)
                updated_items.append(new_item)

        # Phase 1: Preserve any remaining items for this question (prevents dropping provisional questions)
        for rem_item in existing_for_q:
            if rem_item["id"] not in matched_existing_ids:
                if not is_provisional and rem_item.get("status") == "provisional":
                    rem_item["status"] = "final"
                    rem_item["version"] = rem_item.get("version", 1) + 1
                    rem_item["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                updated_items.append(rem_item)

        kickoff_items = [it for it in other_items if it.get("origin") == "initial_precompiler"]
        other_dynamic = [it for it in other_items if it.get("origin") != "initial_precompiler"]

        # Enforce single active provisional question pair:
        # Any provisional question from a PREVIOUS turn (different question_id) is no longer
        # in-flight. Convert its status to "final" so it does not continue displaying
        # as a live provisional question alongside the new question.
        for it in other_dynamic:
            if it.get("status") == "provisional":
                it["status"] = "final"
                it["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()

        # Limit other_dynamic so total active unpinned follow-ups do not exceed 6
        combined = kickoff_items + updated_items + other_dynamic
        self.active_follow_up_items = combined

        active_texts = [it["text"] for it in self.active_follow_up_items if it.get("status") in ("provisional", "final")]
        self.dynamic_suggestions = active_texts
        self.assistance["dynamic_suggestions"] = list(active_texts)
        self.assistance["suggested_follow_up_questions"] = list(active_texts)
        self.assistance["structured_follow_ups"] = list(self.active_follow_up_items)

        return self.active_follow_up_items

    async def _check_and_trigger_provisional_suggestions(
        self,
        current_turn: Dict[str, Any],
        is_final: bool,
        websocket: Any = None
    ) -> None:
        """
        Incremental candidate speech monitor.
        Evaluates partial candidate transcripts and schedules provisional question generation
        without blocking transcript ingestion.
        """
        if not self.enable_provisional_suggestions:
            return
        if getattr(self, "service_off", False):
            return

        async with self._provisional_lock:
            interviewer_q = ""
            q_id = None
            if self.enable_qa_fsm and self.qa_fsm:
                if self.qa_fsm.current_question:
                    q_turn = self.qa_fsm.current_question
                    interviewer_q = q_turn.get("text", "")
                    q_id = q_turn.get("turn_id")
                else:
                    # When QA FSM is active, only trigger provisional suggestions if an interview question is active.
                    # Do not fall back to non-evaluable interviewer interjections (e.g., "OK continue", "click here").
                    return
            else:
                for msg in reversed(self.transcript):
                    if msg.get("speaker_role") == "interviewer" or msg.get("speaker") == "Interviewer":
                        cand_text = (msg.get("text") or "").strip()
                        if self._is_evaluable_question(cand_text):
                            interviewer_q = cand_text
                            q_id = msg.get("turn_id")
                            break

            if not interviewer_q or q_id is None:
                return

            if q_id in self.finalized_qa_question_ids:
                return

            if self.current_provisional_question_id != q_id:
                self.current_provisional_question_id = q_id
                self.last_provisional_trigger_time = 0.0
                self.last_provisional_word_count = 0
                self.provisional_generation_count_for_answer = 0
                if self.active_provisional_task and not self.active_provisional_task.done():
                    self.active_provisional_task.cancel()
                    self.active_provisional_task = None

            candidate_text = current_turn.get("text", "").strip()
            words = candidate_text.split()
            word_count = len(words)

            min_words = int(getattr(Settings, "PROVISIONAL_MIN_WORDS", 40))
            min_new_words = int(getattr(Settings, "PROVISIONAL_MIN_NEW_WORDS", 30))
            debounce_sec = float(getattr(Settings, "PROVISIONAL_DEBOUNCE_SECONDS", 3.0))
            max_gens = int(getattr(Settings, "PROVISIONAL_MAX_GENERATIONS_PER_ANSWER", 3))

            now = time.time()
            if word_count < min_words:
                return

            if self.provisional_generation_count_for_answer >= max_gens:
                return

            if self.provisional_generation_count_for_answer > 0:
                if (word_count - self.last_provisional_word_count) < min_new_words:
                    return
                if (now - self.last_provisional_trigger_time) < debounce_sec:
                    return

            if self.active_provisional_task and not self.active_provisional_task.done():
                return

            self.last_provisional_trigger_time = now
            self.last_provisional_word_count = word_count
            self.provisional_generation_count_for_answer += 1

            self.dynamic_suggestions_sequence += 1
            task_seq = self.dynamic_suggestions_sequence

            logger.info(
                f"[ProvisionalSuggestions] Triggering generation #{self.provisional_generation_count_for_answer} "
                f"for Q{q_id} (seq={task_seq}, words={word_count}): Q='{interviewer_q[:35]}...' A='{candidate_text[:35]}...'"
            )

            p_task = asyncio.create_task(
                self._run_provisional_generation(
                    q_id=q_id,
                    interviewer_q=interviewer_q,
                    partial_answer=candidate_text,
                    task_seq=task_seq,
                    websocket=websocket
                )
            )
            self.active_provisional_task = p_task
            self.background_tasks.add(p_task)
            p_task.add_done_callback(self.background_tasks.discard)

    async def _run_provisional_generation(
        self,
        q_id: Any,
        interviewer_q: str,
        partial_answer: str,
        task_seq: int,
        websocket: Any = None
    ) -> None:
        """Executes LLM request for provisional suggestions with timeout, validation, and stale guard."""
        try:
            start_t = time.time()
            suggestions = await self.copilot_assistant.generate_provisional_suggestions(
                jd=self.jd,
                resume=self.resume,
                interviewer_question=interviewer_q,
                partial_candidate_answer=partial_answer,
                session_id=str(self.session_id)
            )

            if task_seq < self.latest_completed_suggestion_seq:
                logger.info(f"[ProvisionalSuggestions] Discarding stale provisional task (seq={task_seq} < latest={self.latest_completed_suggestion_seq})")
                return

            if q_id in self.finalized_qa_question_ids:
                logger.info(f"[ProvisionalSuggestions] Discarding provisional suggestions for Q{q_id}: question already finalized.")
                return

            if self.current_provisional_question_id != q_id:
                logger.info(f"[ProvisionalSuggestions] Discarding provisional suggestions for Q{q_id}: current active question is Q{self.current_provisional_question_id}.")
                return

            if not suggestions:
                return

            self.latest_completed_suggestion_seq = task_seq
            self._reconcile_follow_up_suggestions(
                new_suggestions=suggestions,
                q_id=q_id,
                is_provisional=True,
                task_seq=task_seq
            )

            duration = round(time.time() - start_t, 2)
            logger.info(f"[ProvisionalSuggestions] Generated {len(suggestions)} provisional suggestions for Q{q_id} in {duration}s: {suggestions}")

            ws = websocket or getattr(self, "active_websocket", None)
            if ws:
                try:
                    await ws.send_json({
                        "type": "copilot_update",
                        "session_id": self.session_id,
                        "transcript": self.transcript,
                        "intelligence": self.intelligence,
                        "assistance": self.assistance,
                        "dynamic_suggestions": self.dynamic_suggestions
                    })
                except Exception as ws_err:
                    logger.debug(f"[ProvisionalSuggestions] Direct WS error: {ws_err}")

            if getattr(self, "on_update_callback", None):
                try:
                    res = self.on_update_callback()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as cb_err:
                    logger.debug(f"[ProvisionalSuggestions] on_update_callback error: {cb_err}")

        except Exception as err:
            logger.error(f"[ProvisionalSuggestions] Error generating provisional suggestions for Q{q_id}: {err}")

    async def _trigger_dynamic_suggestions_for_confirmed_qa(
        self,
        pair_id: str,
        interviewer_q: str,
        candidate_a: str,
        interviewer_turn_id: Any,
        candidate_turn_id: Any,
        websocket: Any = None
    ):
        """
        Phase 2U: Generates dynamic suggestions for a confirmed Q/A pair
        validated by the 15-second checkpoint LLM.
        """
        # Guard: Completed session or Service Off
        if getattr(self, "service_off", False):
            return
        session_dir = os.path.join("interviews", self.session_id)
        if os.path.exists(os.path.join(session_dir, "service_off.flag")):
            return

        self.dynamic_suggestions_sequence += 1
        task_seq = self.dynamic_suggestions_sequence

        logger.info(
            f"[Phase2U] Triggering dynamic suggestions for confirmed pair {pair_id} (seq={task_seq}): "
            f"Q='{interviewer_q[:40]}...' A='{candidate_a[:40]}...'"
        )

        async def _run_dynamic_generation():
            try:
                start_time = time.time()
                suggestions = await self.copilot_assistant.generate_dynamic_suggestions(
                    jd=self.jd,
                    resume=self.resume,
                    interviewer_question=interviewer_q,
                    candidate_answer=candidate_a,
                    session_id=self.session_id
                )

                if len(suggestions) > 2:
                    suggestions = suggestions[:2]

                # Race condition guard: ignore if a newer task sequence has already completed
                if task_seq < self.latest_completed_suggestion_seq:
                    logger.info(f"[Phase2U] Discarding stale suggestions for pair {pair_id} (task_seq={task_seq} < latest={self.latest_completed_suggestion_seq})")
                    return

                self.latest_completed_suggestion_seq = task_seq
                self._reconcile_follow_up_suggestions(
                    new_suggestions=suggestions,
                    q_id=interviewer_turn_id,
                    pair_id=pair_id,
                    is_provisional=False,
                    task_seq=task_seq
                )
                if self.initial_suggestions:
                    self.assistance["initial_suggestions"] = list(self.initial_suggestions)

                duration = time.time() - start_time
                record = {
                    "pair_id": pair_id,
                    "sequence": task_seq,
                    "interviewer_turn_id": interviewer_turn_id,
                    "candidate_turn_id": candidate_turn_id,
                    "interviewer_text": interviewer_q,
                    "candidate_text": candidate_a,
                    "suggestions": suggestions,
                    "duration_seconds": round(duration, 2),
                    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
                }
                self.dynamic_suggestions_history.append(record)

                # Persist to disk and repository
                try:
                    os.makedirs(session_dir, exist_ok=True)
                    dyn_file = os.path.join(session_dir, "dynamic_suggestions.json")
                    with open(dyn_file, "w", encoding="utf-8") as f:
                        json.dump({
                            "session_id": self.session_id,
                            "latest_pair_id": pair_id,
                            "latest_suggestions": suggestions,
                            "history": self.dynamic_suggestions_history
                        }, f, indent=2)
                except Exception as disk_err:
                    logger.warning(f"[Phase2U] Error saving dynamic_suggestions.json: {disk_err}")

                try:
                    await self.repo.save_session(self.session_id, {
                        "dynamic_suggestions": suggestions,
                        "assistance": self.assistance
                    })
                except Exception as repo_err:
                    logger.warning(f"[Phase2U] Error updating repo with dynamic suggestions: {repo_err}")

                logger.info(f"[Phase2U] Dynamic suggestions ready for pair {pair_id} in {duration:.2f}s: {suggestions}")

                # Broadcast to connected dashboard clients
                if websocket:
                    try:
                        await websocket.send_json({
                            "type": "copilot_update",
                            "session_id": self.session_id,
                            "transcript": self.transcript,
                            "intelligence": self.intelligence,
                            "assistance": self.assistance,
                            "dynamic_suggestions": suggestions
                        })
                    except Exception as ws_err:
                        logger.debug(f"[Phase2U] WebSocket push error: {ws_err}")

                if getattr(self, "on_update_callback", None):
                    try:
                        res = self.on_update_callback()
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception as cb_err:
                        logger.debug(f"[Phase2U] on_update_callback notification: {cb_err}")

            except Exception as dyn_err:
                logger.error(f"[Phase2U] Error generating dynamic suggestions: {dyn_err}")

        # Launch in background task and track in background_tasks
        dyn_task = asyncio.create_task(_run_dynamic_generation())
        self.background_tasks.add(dyn_task)
        dyn_task.add_done_callback(self.background_tasks.discard)
        return dyn_task

    # -------------------------------------------------------------
    # Phase 2V: Confirmed Q+A Answer Accuracy Evaluation Engine
    # -------------------------------------------------------------

    def _verify_evaluation_gate(self) -> bool:
        """
        Rule 5: Role Integrity Evaluation Gate.
        Before evaluating any QA pair, verifies:
        - Exactly 1 candidate identified: candidate_count == 1
        - At least 1 interviewer identified: interviewer_count >= 1
        - Candidate role confidence >= 0.70
        Otherwise blocks evaluation, emits warning, and prevents scoring.
        """
        candidates = [
            spk for spk, role in self.session_speaker_roles.items()
            if role == "candidate"
        ]
        interviewers = [
            spk for spk, role in self.session_speaker_roles.items()
            if role == "interviewer"
        ]

        if len(candidates) != 1:
            logger.warning(
                f"[EvaluationGate] Blocked evaluation for session {self.session_id}: "
                f"Expected exactly 1 candidate, found {len(candidates)}: {candidates}"
            )
            return False

        if len(interviewers) < 1:
            logger.warning(
                f"[EvaluationGate] Blocked evaluation for session {self.session_id}: "
                f"Expected at least 1 interviewer, found {len(interviewers)}: {interviewers}"
            )
            return False

        cand_name = candidates[0]
        cand_conf = self.session_speaker_confidences.get(cand_name, 0.0)
        if cand_conf == 0.0 and self.session_speaker_roles.get(cand_name) == "candidate":
            cand_conf = 0.85

        if cand_conf < 0.70:
            logger.warning(
                f"[EvaluationGate] Blocked evaluation for session {self.session_id}: "
                f"Candidate '{cand_name}' role confidence ({cand_conf:.2f}) < 0.70 threshold."
            )
            return False

        return True

    async def _trigger_accuracy_evaluation_for_confirmed_qa(
        self,
        question: str,
        answer: str,
        confirmed_qa_record: Dict[str, Any],
        websocket: Any = None
    ) -> Optional[asyncio.Task]:
        """
        Phase 2V: Triggers LLM Answer Accuracy Evaluation strictly for confirmed Q+A pairs.
        Evaluates question + answer + resume (zero Job Description).
        Calculates deterministic 4-component weighted accuracy score (0-100%).
        Guarantees:
        - Exactly-once evaluation per confirmed Q+A pair.
        - Non-blocking execution via background asyncio task.
        - Safe error handling (never outputs fake 0% score on LLM failure).
        - Broadcasts 'qa_evaluated' event over WebSocket with {"qa_id": ..., "accuracy_score": ...}.
        """
        qa_id = confirmed_qa_record.get("qa_id") or confirmed_qa_record.get("pair_id")
        if not qa_id:
            logger.warning("[Phase2V] Cannot evaluate Q/A without qa_id/pair_id.")
            return None

        # Guard 1: Service OFF
        if getattr(self, "service_off", False):
            logger.info(f"[Phase2V] Skipping accuracy evaluation for session {self.session_id}: Service Off.")
            return None
        session_dir = os.path.join("interviews", str(self.session_id))
        if os.path.exists(os.path.join(session_dir, "service_off.flag")):
            logger.info(f"[Phase2V] Skipping accuracy evaluation for session {self.session_id}: service_off.flag exists.")
            return None

        # Guard 2: Already successfully evaluated or already has accuracy_score
        if qa_id in self.evaluated_qa_ids or "accuracy_score" in confirmed_qa_record:
            logger.info(f"[Phase2V] Q/A {qa_id} already evaluated. Skipping duplicate evaluation.")
            return None

        # Guard 3: Evaluation currently in-flight for this qa_id
        if qa_id in self.active_evaluation_tasks and not self.active_evaluation_tasks[qa_id].done():
            logger.info(f"[Phase2V] Q/A {qa_id} evaluation already in progress. Skipping.")
            return None

        # Guard 4 (Rule 5): Role Integrity Evaluation Gate
        if not self._verify_evaluation_gate():
            logger.warning(f"[EvaluationGate] Accuracy evaluation blocked for Q/A {qa_id} due to invalid role topology.")
            return None

        if websocket:
            self.active_websocket = websocket

        # Launch background evaluation task
        eval_task = asyncio.create_task(
            self._run_accuracy_evaluation_task(
                qa_id=qa_id,
                question=question,
                answer=answer,
                confirmed_qa_record=confirmed_qa_record,
                websocket=websocket
            )
        )
        self.active_evaluation_tasks[qa_id] = eval_task
        self.background_tasks.add(eval_task)
        eval_task.add_done_callback(lambda t: self._cleanup_evaluation_task(qa_id, t))
        return eval_task

    def _cleanup_evaluation_task(self, qa_id: str, task: asyncio.Task):
        self.active_evaluation_tasks.pop(qa_id, None)
        self.background_tasks.discard(task)

    async def _run_accuracy_evaluation_task(
        self,
        qa_id: str,
        question: str,
        answer: str,
        confirmed_qa_record: Dict[str, Any],
        websocket: Any = None
    ):
        try:
            # Guard against Service OFF during task execution
            if getattr(self, "service_off", False) or os.path.exists(os.path.join("interviews", str(self.session_id), "service_off.flag")):
                logger.info(f"[Phase2V] Service OFF during evaluation of {qa_id}. Aborting.")
                return

            result = await self.evaluation_service.evaluate_accuracy(
                question=question,
                answer=answer,
                resume=self.resume,
                session_id=self.session_id,
                call_identifier=qa_id,
                stage="qa_accuracy"
            )

            # Strict requirement: Only record & broadcast when a valid evaluation was actually produced
            if result and isinstance(result, dict) and "accuracy_score" in result:
                score = result["accuracy_score"]
                confirmed_qa_record["accuracy_score"] = score
                self.evaluated_qa_ids.add(qa_id)

                logger.info(f"[Phase2V] Q/A {qa_id} evaluated successfully: accuracy_score={score}%")

                # Persist confirmed_qa_pairs with accuracy_score to disk/DB
                try:
                    await self.repo.save_session(self.session_id, {
                        "confirmed_qa_pairs": self.confirmed_qa_pairs
                    })
                except Exception as repo_err:
                    logger.warning(f"[Phase2V] Error saving evaluated Q/A pairs to repo: {repo_err}")

                # WebSocket notification: dedicated "qa_evaluated" event
                # 1. Primary routing: Broadcast to all connected dashboard WebSockets
                if getattr(self, "on_qa_evaluated_callback", None):
                    try:
                        try:
                            cb_res = self.on_qa_evaluated_callback(qa_id, score, question, answer)
                        except TypeError:
                            cb_res = self.on_qa_evaluated_callback(qa_id, score)
                        if asyncio.iscoroutine(cb_res):
                            await cb_res
                    except Exception as cb_err:
                        logger.debug(f"[Phase2V] on_qa_evaluated_callback error: {cb_err}")
                elif websocket:
                    # Fallback for direct single-socket invocations (e.g. isolated unit tests)
                    try:
                        await websocket.send_json({
                            "type": "qa_evaluated",
                            "session_id": self.session_id,
                            "qa_id": qa_id,
                            "accuracy_score": score
                        })
                    except Exception as ws_err:
                        logger.debug(f"[Phase2V] Direct websocket send error: {ws_err}")

                # Notify registered on_update_callback
                if getattr(self, "on_update_callback", None):
                    try:
                        cb_res = self.on_update_callback()
                        if asyncio.iscoroutine(cb_res):
                            await cb_res
                    except Exception as cb_err:
                        logger.debug(f"[Phase2V] on_update_callback error: {cb_err}")
            else:
                # Evaluation failed, timed out, or returned invalid score.
                # DO NOT mark as evaluated and DO NOT broadcast fake 0% score!
                logger.warning(f"[Phase2V] Accuracy evaluation failed for Q/A {qa_id}. Q/A remains eligible for safe retry.")

        except asyncio.CancelledError:
            logger.info(f"[Phase2V] Evaluation task for Q/A {qa_id} was cancelled.")
            raise
        except Exception as err:
            logger.error(f"[Phase2V] Unexpected error evaluating Q/A {qa_id}: {err}")

    async def _run_shadow_unified_qa_worker(
        self,
        pair_id: str,
        question: str,
        answer: str,
        confirmed_qa_record: Dict[str, Any]
    ):
        """
        Phase 4A: Parallel execution of UnifiedQAWorker in SHADOW MODE ONLY.
        Runs in background, records parity comparison metrics against the legacy pipeline,
        and persists telemetry locally without surfacing anything to users, APIs, or WebSockets.
        """
        try:
            current_interview_state = {
                "current_topic": self.intelligence.get("current_topic", "") if isinstance(self.intelligence, dict) else "",
                "covered_skills": self.intelligence.get("covered_skills", []) if isinstance(self.intelligence, dict) else [],
                "remaining_skills": self.intelligence.get("remaining_skills", []) if isinstance(self.intelligence, dict) else []
            }

            unified_result = await self.unified_qa_worker.process_completed_qa(
                question=question,
                answer=answer,
                resume=self.resume,
                jd=self.jd,
                current_interview_state=current_interview_state,
                session_id=self.session_id,
                call_identifier=pair_id
            )

            if not unified_result:
                logger.warning(f"[Phase4A Shadow] UnifiedQAWorker returned None for pair {pair_id}")
                return

            # Await legacy evaluation task if actively running
            eval_task = self.active_evaluation_tasks.get(pair_id)
            if eval_task and not eval_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(eval_task), timeout=3.0)
                except Exception:
                    pass
            elif "accuracy_score" not in confirmed_qa_record:
                await asyncio.sleep(0.05)

            legacy_data = {
                "accuracy_score": confirmed_qa_record.get("accuracy_score"),
                "covered_skills": self.intelligence.get("covered_skills", []) if isinstance(self.intelligence, dict) else [],
                "remaining_skills": self.intelligence.get("remaining_skills", []) if isinstance(self.intelligence, dict) else [],
                "dynamic_suggestions": self.dynamic_suggestions,
                "current_topic": self.intelligence.get("current_topic", "") if isinstance(self.intelligence, dict) else "",
                "recommended_next_topic": self.assistance.get("recommended_next_topic", "") if isinstance(self.assistance, dict) else ""
            }

            comparison = compute_parity_metrics(
                legacy_data=legacy_data,
                unified_data=unified_result
            )
            comparison["pair_id"] = pair_id
            comparison["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            self.shadow_qa_comparisons.append(comparison)

            logger.info(
                f"[Phase4A Shadow] Parity comparison recorded for pair {pair_id}: "
                f"accuracy_delta={comparison.get('accuracy_score_delta')}, "
                f"skill_similarity={comparison.get('skill_coverage_similarity')}, "
                f"followup_similarity={comparison.get('follow_up_similarity')}"
            )

            # Persist shadow telemetry locally to disk (zero impact on production data or contracts)
            session_dir = os.path.join("interviews", str(self.session_id))
            try:
                os.makedirs(session_dir, exist_ok=True)
                shadow_file = os.path.join(session_dir, "shadow_qa_comparisons.json")
                with open(shadow_file, "w", encoding="utf-8") as f:
                    json.dump({
                        "session_id": str(self.session_id),
                        "total_comparisons": len(self.shadow_qa_comparisons),
                        "comparisons": self.shadow_qa_comparisons
                    }, f, indent=2)
            except Exception as disk_err:
                logger.debug(f"[Phase4A Shadow] Failed saving shadow comparisons to disk: {disk_err}")

        except Exception as e:
            logger.error(f"[Phase4A Shadow] Unexpected error in shadow worker for pair {pair_id}: {e}")

    async def _execute_legacy_post_qa_flow(
        self,
        pair_id: str,
        q_id: Any,
        a_ids: List[Any],
        confirmed_qa_record: Dict[str, Any],
        websocket: Any = None
    ):
        """
        Phase 4B Fallback: Executes the legacy post-QA pipeline when UnifiedQAWorker fails or is disabled.
        Maintains 100% backward-compatibility.
        """
        logger.info(f"[Phase4B Fallback] Executing legacy post-QA pipeline for pair {pair_id}")
        await self._trigger_dynamic_suggestions_for_confirmed_qa(
            pair_id=pair_id,
            interviewer_q=confirmed_qa_record["question"],
            candidate_a=confirmed_qa_record["answer"],
            interviewer_turn_id=q_id,
            candidate_turn_id=a_ids[-1] if a_ids else None,
            websocket=websocket
        )
        try:
            await self._trigger_accuracy_evaluation_for_confirmed_qa(
                question=confirmed_qa_record["question"],
                answer=confirmed_qa_record["answer"],
                confirmed_qa_record=confirmed_qa_record,
                websocket=websocket
            )
        except Exception as eval_err:
            logger.error(f"[Phase2V] Error triggering legacy accuracy evaluation for confirmed Q/A: {eval_err}")

    async def _execute_unified_qa_production_flow(
        self,
        pair_id: str,
        q_id: Any,
        a_ids: List[Any],
        confirmed_qa_record: Dict[str, Any],
        websocket: Any = None
    ):
        """
        Phase 4B: Primary production execution of UnifiedQAWorker.
        Replaces individual post-QA LLM calls with a single structured inference,
        updating dynamic suggestions, accuracy scores, intelligence, and assistance in-place.
        Automatically falls back to legacy pipeline if execution fails.
        """
        if getattr(self, "service_off", False):
            return

        session_dir = os.path.join("interviews", str(self.session_id))
        if os.path.exists(os.path.join(session_dir, "service_off.flag")):
            return

        # Rule 5 Guard: Role Integrity Evaluation Gate
        if not self._verify_evaluation_gate():
            logger.warning(f"[EvaluationGate] Unified QA evaluation blocked for pair {pair_id} due to invalid role topology.")
            return

        start_time = time.time()
        self.dynamic_suggestions_sequence += 1
        task_seq = self.dynamic_suggestions_sequence
        if q_id is not None:
            self.finalized_qa_question_ids.add(q_id)

        try:
            current_interview_state = {
                "current_topic": self.intelligence.get("current_topic", "") if isinstance(self.intelligence, dict) else "",
                "covered_skills": self.intelligence.get("covered_skills", []) if isinstance(self.intelligence, dict) else [],
                "remaining_skills": self.intelligence.get("remaining_skills", []) if isinstance(self.intelligence, dict) else []
            }

            unified_result = await self.unified_qa_worker.process_completed_qa(
                question=confirmed_qa_record["question"],
                answer=confirmed_qa_record["answer"],
                resume=self.resume,
                jd=self.jd,
                current_interview_state=current_interview_state,
                session_id=self.session_id,
                call_identifier=pair_id
            )

            if not unified_result or not isinstance(unified_result, dict):
                raise ValueError("UnifiedQAWorker returned empty or invalid result")

            # 1. Accuracy Score Integration
            score = unified_result.get("accuracy_score")
            if score is not None:
                confirmed_qa_record["accuracy_score"] = score
                self.evaluated_qa_ids.add(pair_id)
                logger.info(f"[Phase4B] Q/A {pair_id} evaluated via UnifiedQAWorker: accuracy_score={score}%")

                if getattr(self, "on_qa_evaluated_callback", None):
                    try:
                        try:
                            cb_res = self.on_qa_evaluated_callback(
                                pair_id, score, confirmed_qa_record["question"], confirmed_qa_record["answer"]
                            )
                        except TypeError:
                            cb_res = self.on_qa_evaluated_callback(pair_id, score)
                        if asyncio.iscoroutine(cb_res):
                            await cb_res
                    except Exception as cb_err:
                        logger.debug(f"[Phase4B] on_qa_evaluated_callback error: {cb_err}")
                elif websocket:
                    try:
                        await websocket.send_json({
                            "type": "qa_evaluated",
                            "session_id": self.session_id,
                            "qa_id": pair_id,
                            "accuracy_score": score
                        })
                    except Exception as ws_err:
                        logger.debug(f"[Phase4B] Direct websocket send error: {ws_err}")

            # 2. Dynamic Suggestions Integration
            suggestions = unified_result.get("suggestions", [])
            if task_seq < self.latest_completed_suggestion_seq:
                logger.info(f"[Phase4B] Discarding stale unified QA suggestions for pair {pair_id} (task_seq={task_seq} < latest={self.latest_completed_suggestion_seq})")
            else:
                self.latest_completed_suggestion_seq = task_seq
                self._reconcile_follow_up_suggestions(
                    new_suggestions=suggestions,
                    q_id=q_id,
                    pair_id=pair_id,
                    is_provisional=False,
                    task_seq=task_seq
                )

            duration = time.time() - start_time
            record = {
                "pair_id": pair_id,
                "sequence": task_seq,
                "interviewer_turn_id": q_id,
                "candidate_turn_id": a_ids[-1] if a_ids else None,
                "interviewer_text": confirmed_qa_record["question"],
                "candidate_text": confirmed_qa_record["answer"],
                "suggestions": suggestions,
                "duration_seconds": round(duration, 2),
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
            }
            self.dynamic_suggestions_history.append(record)

            try:
                os.makedirs(session_dir, exist_ok=True)
                dyn_file = os.path.join(session_dir, "dynamic_suggestions.json")
                with open(dyn_file, "w", encoding="utf-8") as f:
                    json.dump({
                        "session_id": self.session_id,
                        "latest_pair_id": pair_id,
                        "latest_suggestions": suggestions,
                        "history": self.dynamic_suggestions_history
                    }, f, indent=2)
            except Exception as disk_err:
                logger.warning(f"[Phase4B] Error saving dynamic_suggestions.json: {disk_err}")

            # 3. Intelligence State Integration
            intel = unified_result.get("intelligence", {})
            if isinstance(intel, dict):
                current_topic = intel.get("current_topic", "")
                if current_topic:
                    self.intelligence["current_topic"] = current_topic
                if "covered_skills" in intel:
                    existing_covered = set(self.intelligence.get("covered_skills", []))
                    new_covered = set(intel.get("covered_skills", []))
                    self.intelligence["covered_skills"] = sorted(list(existing_covered.union(new_covered)))
                if "remaining_skills" in intel:
                    self.intelligence["remaining_skills"] = list(intel.get("remaining_skills", []))
                if "resume_projects_covered" in intel:
                    self.intelligence["resume_projects_covered"] = list(intel.get("resume_projects_covered", []))
                if "resume_projects_remaining" in intel:
                    self.intelligence["resume_projects_remaining"] = list(intel.get("resume_projects_remaining", []))

                if current_topic:
                    timeline = self.intelligence.setdefault("conversation_timeline", [])
                    timeline.append({
                        "topic": current_topic,
                        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
                    })

                cov_count = len(self.intelligence.get("covered_skills", []))
                rem_count = len(self.intelligence.get("remaining_skills", []))
                tot = cov_count + rem_count
                pct = round(cov_count / tot * 100) if tot else 0
                self.intelligence["interview_progress"] = {
                    "total_skills": tot,
                    "covered_count": cov_count,
                    "percentage": pct
                }
                self.intelligence["total_speakers_count"] = max(len(self.detected_speakers), 1)

            # 4. Assistance Guidance Integration
            assist = unified_result.get("assistance", {})
            if isinstance(assist, dict):
                if assist.get("recommended_next_topic"):
                    self.assistance["recommended_next_topic"] = assist["recommended_next_topic"]
                if assist.get("interview_notes"):
                    self.assistance["interview_notes"] = assist["interview_notes"]
                if assist.get("current_candidate_understanding"):
                    self.assistance["current_candidate_understanding"] = assist["current_candidate_understanding"]

            if task_seq >= self.latest_completed_suggestion_seq:
                self.assistance["dynamic_suggestions"] = list(suggestions)
                self.assistance["suggested_follow_up_questions"] = list(suggestions)
            if self.active_follow_up_items:
                self.assistance["structured_follow_ups"] = list(self.active_follow_up_items)
            if self.initial_suggestions:
                self.assistance["initial_suggestions"] = list(self.initial_suggestions)
            if self.scenario_questions:
                self.assistance["scenario_questions"] = list(self.scenario_questions)
                self.assistance["suggested_practical_questions"] = list(self.scenario_questions)
            if self.verification_questions:
                self.assistance["verification_questions"] = list(self.verification_questions)

            # 5. Production Repository Persistence
            try:
                await self.repo.save_session(self.session_id, {
                    "confirmed_qa_pairs": self.confirmed_qa_pairs,
                    "dynamic_suggestions": self.dynamic_suggestions,
                    "assistance": self.assistance,
                    "intelligence": self.intelligence
                })
            except Exception as repo_err:
                logger.warning(f"[Phase4B] Error saving session to repository: {repo_err}")

            # 6. WebSocket Notifications ('copilot_update')
            if websocket:
                try:
                    await websocket.send_json({
                        "type": "copilot_update",
                        "session_id": self.session_id,
                        "transcript": self.transcript,
                        "intelligence": self.intelligence,
                        "assistance": self.assistance,
                        "dynamic_suggestions": self.dynamic_suggestions
                    })
                except Exception as ws_err:
                    logger.debug(f"[Phase4B] WebSocket push error: {ws_err}")

            if getattr(self, "on_update_callback", None):
                try:
                    res = self.on_update_callback()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as cb_err:
                    logger.debug(f"[Phase4B] on_update_callback notification: {cb_err}")

            unified_qa_production_metrics["unified_qa_production_success_total"] += 1
            logger.info(f"[Phase4B] UnifiedQAWorker production execution complete for pair {pair_id} in {duration:.2f}s")

        except Exception as e:
            logger.error(f"[Phase4B] Error in UnifiedQAWorker production execution for pair {pair_id}: {e}")
            if self.enable_legacy_fallback:
                logger.warning(f"[Phase4B Fallback] Triggering legacy post-QA fallback for pair {pair_id}")
                unified_qa_production_metrics["unified_qa_production_fallback_total"] += 1
                await self._execute_legacy_post_qa_flow(
                    pair_id=pair_id,
                    q_id=q_id,
                    a_ids=a_ids,
                    confirmed_qa_record=confirmed_qa_record,
                    websocket=websocket
                )

    async def on_in_meeting(self) -> List[str]:
        """Lifecycle hook triggered when session enters active/IN_MEETING state."""
        asyncio.create_task(self.generate_static_scenario_verification_questions())
        return await self.generate_initial_suggestions()

    async def finalize_report(self) -> Dict[str, Any]:
        """
        Phase 3D: Compiles and finalizes post-session evaluation metrics, holistic competency,
        and deterministic 70/30 overall score dossier.

        Guarantees:
        - Concurrency protection: Session-scoped lock prevents duplicate simultaneous executions.
        - Idempotency: Returns existing cached final report if already finalized (zero duplicate LLM calls).
        - No lost answers: Executes final QA checkpoint cycle before shutting down checkpointing.
        - Non-destructive draining: Awaits all pending Phase 2V evaluation tasks without cancelling them.
        - Authoritative synthesis: Uses Phase 3B FinalEvaluationService on full transcript (no transcript[-20:]).
        - Deterministic scoring: Uses Phase 3C calculate_final_score (70% QA average + 30% Holistic).
        - Failure handling: Failure in LLM or persistence does not mark session finalized or fabricate scores.
        """
        async with self._finalization_lock:
            # 1. Idempotency Check: If already finalized in-memory, return cached final_report immediately
            if self.final_report and getattr(self, "is_finalized", False):
                # Dynamically refresh technical coding if evaluation was previously pending
                try:
                    from services.copilot.src.technical_coding.report_service import TechnicalCodingReportService
                    refreshed_report, updated = await TechnicalCodingReportService.refresh_report_technical_coding(
                        self.session_id, self.final_report
                    )
                    if updated:
                        self.final_report = refreshed_report
                        await self.repo.save_session(self.session_id, {
                            "transcript": self.transcript,
                            "final_report": self.final_report,
                            "confirmed_qa_pairs": self.confirmed_qa_pairs,
                            "is_finalized": True
                        })
                except Exception as sync_err:
                    logger.debug(f"[Finalize] Notice refreshing cached technical coding: {sync_err}")
                logger.info(f"[Finalize] Returning cached final_report for session {self.session_id}")
                return self.final_report

            # 2. Stop 15-second background checkpoint timer (do not cancel in-flight evaluations)
            self.stop_qa_checkpoint(cancel_evaluations=False)

            # 3. Final QA Checkpoint Evaluation (catches questions/answers from the latest speech)
            try:
                if self._unresolved_role_buffer:
                    await self._flush_unresolved_buffer()
                if self.enable_qa_fsm and self.qa_fsm:
                    logger.info(f"[Finalize] Finalizing active QA pair via FSM for session {self.session_id}")
                    await self.qa_fsm.finalize_current_qa()
                else:
                    logger.info(f"[Finalize] Running final legacy Q/A checkpoint cycle for session {self.session_id}")
                    await self.run_qa_checkpoint_cycle()
            except Exception as checkpoint_err:
                logger.warning(f"[Finalize] Error during final QA checkpoint cycle: {checkpoint_err}")

            # 4. Wait for all pending evaluation & background tasks to complete (DO NOT CANCEL)
            while True:
                pending_evals = [t for t in self.active_evaluation_tasks.values() if not t.done()]
                pending_bg = [t for t in self.background_tasks if not t.done()]
                all_pending = pending_evals + pending_bg
                if not all_pending:
                    break
                logger.info(f"[Finalize] Awaiting {len(all_pending)} in-flight evaluation and background task(s)...")
                await asyncio.gather(*all_pending, return_exceptions=True)

            # 5. Execute Final Interview Evaluation (Phase 5B Production with Automatic Fallback)
            eval_result: Optional[Dict[str, Any]] = None
            eval_source: str = "optimized"
            legacy_eval_service = FinalEvaluationService()

            # Primary Production Path: Optimized Final Evaluation
            if self.enable_optimized_final_eval and self.final_evaluation_comparator:
                try:
                    logger.info(f"[Phase5B] Executing primary optimized final evaluation for session {self.session_id}")
                    opt_res = await self.final_evaluation_comparator.evaluate_optimized_interview(
                        compact_profile=self.compact_profile,
                        confirmed_qa_pairs=self.confirmed_qa_pairs,
                        intelligence=self.intelligence,
                        assistance=self.assistance,
                        transcript=self.transcript,
                        jd=self.jd,
                        resume=self.resume,
                        custom_prompt=self.custom_prompt,
                        timeout=Settings.FINAL_EVAL_OPTIMIZED_TIMEOUT,
                        session_id=self.session_id,
                        stage="final_evaluation"
                    )
                    if opt_res and isinstance(opt_res, dict) and "report" in opt_res:
                        eval_result = opt_res["report"]
                        meta = opt_res.get("meta", {})
                        optimized_final_eval_production_metrics["optimized_eval_success_total"] += 1
                        optimized_final_eval_production_metrics["optimized_eval_latency_ms"] += meta.get("duration_ms", 0.0)
                        optimized_final_eval_production_metrics["optimized_eval_token_usage"] += meta.get("estimated_tokens", 0)
                        succ = max(optimized_final_eval_production_metrics["optimized_eval_success_total"], 1)
                        optimized_final_eval_production_metrics["optimized_eval_avg_latency_ms"] = round(
                            optimized_final_eval_production_metrics["optimized_eval_latency_ms"] / succ, 2
                        )
                        eval_source = "optimized"
                        logger.info(
                            f"[Phase5B] Primary optimized final evaluation complete for session {self.session_id} "
                            f"in {meta.get('duration_ms', 0):.1f}ms (~{meta.get('estimated_tokens', 0)} tokens)"
                        )

                        # Non-blocking shadow comparison for continuous telemetry if enabled
                        if self.enable_final_eval_shadow:
                            async def _run_shadow_telemetry(opt_report=eval_result, opt_meta=meta):
                                try:
                                    leg_svc = FinalEvaluationService()
                                    leg_start = time.time()
                                    leg_res = await leg_svc.evaluate_final_interview(
                                        transcript=self.transcript,
                                        jd=self.jd,
                                        resume=self.resume,
                                        confirmed_qa_pairs=self.confirmed_qa_pairs,
                                        custom_prompt=self.custom_prompt,
                                        session_id=self.session_id,
                                        stage="final_eval_shadow"
                                    )
                                    leg_lat = round((time.time() - leg_start) * 1000, 2)
                                    leg_ev = leg_svc.format_interview_evidence(self.transcript, self.confirmed_qa_pairs)
                                    leg_tok = (len(self.jd) + len(self.resume) + len(leg_ev) + 2000) // 4
                                    if leg_res:
                                        comp = self.final_evaluation_comparator.compare_evaluations(
                                            legacy_report=leg_res,
                                            optimized_report=opt_report,
                                            legacy_meta={"duration_ms": leg_lat, "estimated_tokens": leg_tok},
                                            optimized_meta=opt_meta
                                        )
                                        comp["session_id"] = str(self.session_id)
                                        self.final_eval_shadow_comparisons.append(comp)
                                        optimized_final_eval_production_metrics["report_similarity_score"] = comp.get("report_similarity_score", 1.0)
                                        optimized_final_eval_production_metrics["score_delta"] = comp.get("score_delta", 0)
                                        session_dir = os.path.join("interviews", str(self.session_id))
                                        os.makedirs(session_dir, exist_ok=True)
                                        with open(os.path.join(session_dir, "final_eval_shadow_comparison.json"), "w", encoding="utf-8") as f:
                                             json.dump(comp, f, indent=2)
                                except Exception as shadow_err:
                                    logger.debug(f"[Phase5B Telemetry] Shadow parity telemetry error: {shadow_err}")

                            shadow_task = asyncio.create_task(_run_shadow_telemetry())
                            self.background_tasks.add(shadow_task)
                            shadow_task.add_done_callback(self.background_tasks.discard)
                    else:
                        raise ValueError("Optimized evaluation returned empty or invalid schema")
                except Exception as opt_err:
                    logger.warning(f"[Phase5B Fallback Trigger] Optimized final evaluation failed for session {self.session_id}: {opt_err}")
                    optimized_final_eval_production_metrics["optimized_eval_failure_total"] += 1
                    eval_result = None

            # Fallback Path: Legacy FinalEvaluationService
            if not eval_result:
                if self.enable_legacy_final_eval_fallback or not self.enable_optimized_final_eval:
                    eval_source = "legacy_fallback" if self.enable_optimized_final_eval else "legacy_direct"
                    if self.enable_optimized_final_eval:
                        optimized_final_eval_production_metrics["optimized_eval_fallback_total"] += 1
                    logger.info(f"[Phase5B Fallback] Executing legacy FinalEvaluationService for session {self.session_id} (source={eval_source})")
                    try:
                        leg_start = time.time()
                        eval_result = await legacy_eval_service.evaluate_final_interview(
                            transcript=self.transcript,
                            jd=self.jd,
                            resume=self.resume,
                            confirmed_qa_pairs=self.confirmed_qa_pairs,
                            custom_prompt=self.custom_prompt,
                            session_id=self.session_id,
                            stage="final_evaluation",
                            timeout=Settings.FINAL_EVAL_LEGACY_TIMEOUT
                        )
                        leg_duration_ms = round((time.time() - leg_start) * 1000, 2)
                        legacy_evidence = legacy_eval_service.format_interview_evidence(self.transcript, self.confirmed_qa_pairs)
                        leg_tokens = (len(self.jd) + len(self.resume) + len(legacy_evidence) + 2000) // 4
                        optimized_final_eval_production_metrics["legacy_eval_latency_ms"] += leg_duration_ms
                        optimized_final_eval_production_metrics["legacy_eval_token_usage"] += leg_tokens

                        # Phase 5A Compatibility: If legacy is primary (rollback or flag=False), run optimized in shadow mode
                        if not self.enable_optimized_final_eval and self.enable_final_eval_shadow and self.final_evaluation_comparator and eval_result:
                            async def _run_legacy_mode_shadow(legacy_eval_report=eval_result):
                                try:
                                    comp = await self.final_evaluation_comparator.run_shadow_comparison(
                                        legacy_report=legacy_eval_report,
                                        legacy_meta={"duration_ms": leg_duration_ms, "estimated_tokens": leg_tokens},
                                        compact_profile=self.compact_profile,
                                        confirmed_qa_pairs=self.confirmed_qa_pairs,
                                        intelligence=self.intelligence,
                                        assistance=self.assistance,
                                        transcript=self.transcript,
                                        jd=self.jd,
                                        resume=self.resume,
                                        custom_prompt=self.custom_prompt,
                                        session_id=str(self.session_id)
                                    )
                                    if comp:
                                        self.final_eval_shadow_comparisons.append(comp)
                                        session_dir = os.path.join("interviews", str(self.session_id))
                                        os.makedirs(session_dir, exist_ok=True)
                                        with open(os.path.join(session_dir, "final_eval_shadow_comparison.json"), "w", encoding="utf-8") as f:
                                            json.dump(comp, f, indent=2)
                                except Exception as shadow_err:
                                    logger.error(f"[Finalize Shadow Error] {shadow_err}")

                            shadow_task = asyncio.create_task(_run_legacy_mode_shadow())
                            self.background_tasks.add(shadow_task)
                            shadow_task.add_done_callback(self.background_tasks.discard)
                    except Exception as legacy_err:
                        logger.error(f"[Phase5B Fallback] Legacy FinalEvaluationService failed for session {self.session_id}: {legacy_err}")
                        eval_result = None

            if not eval_result:
                logger.error(f"[Finalize] Final evaluation synthesis returned None for session {self.session_id}. Session will NOT be marked finalized.")
                return {
                    "error": "Final evaluation synthesis failed. Session remains eligible for retry.",
                    "is_finalized": False,
                    "session_id": str(self.session_id)
                }

            # 6. Call Phase 3C Deterministic Final Score Engine (70% QA + 30% Holistic)
            score_result = calculate_final_score(
                confirmed_qa_pairs=self.confirmed_qa_pairs,
                holistic_competency=eval_result.get("holistic_competency")
            )

            # 7. Assemble Complete Final Report Contract
            evaluated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            final_report_data = {
                "session_id": str(self.session_id),
                "evaluated_at": evaluated_at,
                "is_finalized": True,
                "executive_summary": {
                    "overall_score": score_result.get("overall_score"),
                    "qa_accuracy_average": score_result.get("qa_accuracy_average"),
                    "holistic_competency_score": score_result.get("holistic_competency_score"),
                    "qa_evaluated_count": score_result.get("qa_evaluated_count"),
                    "score_status": score_result.get("score_status")
                },
                "holistic_competency": eval_result.get("holistic_competency", {}),
                "qa_accuracy_average": score_result.get("qa_accuracy_average"),
                "overall_score": score_result.get("overall_score"),
                "confirmed_qa_pairs": eval_result.get("question_analysis") or self.confirmed_qa_pairs,
                "question_analysis": eval_result.get("question_analysis", []),
                "strengths": eval_result.get("strengths", []),
                "development_areas": eval_result.get("development_areas", []),
                "jd_analysis": eval_result.get("jd_analysis", {}),
                "resume_validation": eval_result.get("resume_validation", {}),
                "conversation_summary": eval_result.get("conversation_summary", ""),
                "observer_notes": eval_result.get("observer_notes", []),
                "evidence": {
                    "transcript": self.transcript,
                    "confirmed_qa_pairs": self.confirmed_qa_pairs
                },
                # Backwards-compatibility fields for frontend until Phase 3E
                "transcript": self.transcript,
                "intelligence": self.intelligence,
                "assistance": self.assistance
            }

            # 7b. Conclude active Technical Coding Round & Integrate into Final Report (Phase 2.3.1 / 2.3.13)
            try:
                from services.copilot.src.technical_coding.question_service import TechnicalQuestionService
                await TechnicalQuestionService.finalize_active_round_for_copilot_session(self.session_id)
            except Exception as tc_fin_err:
                logger.warning(f"[Finalize] Could not finalize active technical coding round for session {self.session_id}: {tc_fin_err}")

            try:
                from services.copilot.src.technical_coding.report_service import TechnicalCodingReportService
                tc_report = await TechnicalCodingReportService.aggregate_technical_coding_report(self.session_id)
                final_report_data["technical_coding"] = tc_report
                if tc_report:
                    logger.info(f"[Finalize] Integrated technical coding assessment into final report for session {self.session_id}")
                else:
                    logger.debug(f"[Finalize] No technical coding session found for session {self.session_id}")
            except Exception as tc_err:
                logger.error(f"[Finalize] Failed to aggregate technical coding report for session {self.session_id}: {tc_err}")
                final_report_data["technical_coding"] = None

            # 8. Persist to PostgreSQL and Disk Cache
            try:
                await self.repo.save_session(self.session_id, {
                    "transcript": self.transcript,
                    "final_report": final_report_data,
                    "confirmed_qa_pairs": self.confirmed_qa_pairs,
                    "is_finalized": True
                })
                logger.info(f"[Finalize] Persisted final evaluation report to repo for session {self.session_id}")
            except Exception as repo_err:
                logger.error(f"[Finalize] Failed to persist final report for session {self.session_id}: {repo_err}")
                return {
                    "error": f"Failed to persist final report: {repo_err}",
                    "is_finalized": False,
                    "session_id": str(self.session_id)
                }

            # 9. Cache in Engine Memory
            self.final_report = final_report_data
            self.is_finalized = True

            logger.info(
                f"[Finalize] Successfully finalized session {self.session_id}. "
                f"Overall Score: {score_result.get('overall_score')}% "
                f"(QA Avg: {score_result.get('qa_accuracy_average')}%, Holistic: {score_result.get('holistic_competency_score')}%)"
            )
            return final_report_data



