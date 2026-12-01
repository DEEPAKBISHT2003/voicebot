import json
import time
from typing import Dict, Set, Any, Optional
from fastapi import WebSocket
from loguru import logger


class TechnicalCodingWSManager:
    """
    Manages real-time WebSocket communication for the Technical Coding Round.
    Enforces strict information segregation:
    - Interviewer connections receive full diagnostic details, rubrics, and status updates.
    - Candidate connections receive strictly sanitized question payloads with no hidden tests.
    """

    def __init__(self):
        # Maps session_id (str) -> Set of active WebSocket connections
        self.candidate_sockets: Dict[str, Set[WebSocket]] = {}
        self.interviewer_sockets: Dict[str, Set[WebSocket]] = {}

    async def register_candidate(self, session_id: str, websocket: WebSocket) -> None:
        if session_id not in self.candidate_sockets:
            self.candidate_sockets[session_id] = set()
        self.candidate_sockets[session_id].add(websocket)
        logger.info(f"[TechCodingWS] Candidate connected for session {session_id[:8]} (total: {len(self.candidate_sockets[session_id])})")

    async def unregister_candidate(self, session_id: str, websocket: WebSocket) -> None:
        if session_id in self.candidate_sockets:
            self.candidate_sockets[session_id].discard(websocket)
            if not self.candidate_sockets[session_id]:
                del self.candidate_sockets[session_id]
            logger.info(f"[TechCodingWS] Candidate disconnected for session {session_id[:8]}")

    async def register_interviewer(self, session_id: str, websocket: WebSocket) -> None:
        if session_id not in self.interviewer_sockets:
            self.interviewer_sockets[session_id] = set()
        self.interviewer_sockets[session_id].add(websocket)
        logger.info(f"[TechCodingWS] Interviewer connected for session {session_id[:8]} (total: {len(self.interviewer_sockets[session_id])})")

    async def unregister_interviewer(self, session_id: str, websocket: WebSocket) -> None:
        if session_id in self.interviewer_sockets:
            self.interviewer_sockets[session_id].discard(websocket)
            if not self.interviewer_sockets[session_id]:
                del self.interviewer_sockets[session_id]
            logger.info(f"[TechCodingWS] Interviewer disconnected for session {session_id[:8]}")

    async def broadcast_event(
        self,
        session_id: str,
        event_type: str,
        interviewer_payload: Dict[str, Any],
        candidate_payload: Optional[Dict[str, Any]] = None,
        active_copilot_sessions: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Broadcasts an event across all active connections for a session.
        Sends full diagnostic payload to interviewers and sanitized payload to candidates.
        Also broadcasts to existing dashboard_websockets in active_copilot_sessions if present.
        """
        now = time.time()
        interviewer_msg = json.dumps({
            "type": event_type,
            "session_id": session_id,
            "data": interviewer_payload,
            "timestamp": now,
        })

        # 1. Dispatch to dedicated interviewer sockets
        interviewer_dead = set()
        for ws in list(self.interviewer_sockets.get(session_id, set())):
            try:
                await ws.send_text(interviewer_msg)
            except Exception:
                interviewer_dead.add(ws)

        if interviewer_dead and session_id in self.interviewer_sockets:
            self.interviewer_sockets[session_id].difference_update(interviewer_dead)

        # 2. Dispatch to existing Copilot dashboard sockets if active_copilot_sessions provided
        if active_copilot_sessions and session_id in active_copilot_sessions:
            dash_dead = set()
            for ws in list(active_copilot_sessions[session_id].get("dashboard_websockets", set())):
                try:
                    await ws.send_text(interviewer_msg)
                except Exception:
                    dash_dead.add(ws)
            if dash_dead:
                active_copilot_sessions[session_id].get("dashboard_websockets", set()).difference_update(dash_dead)

        # 3. Dispatch sanitized payload to candidate sockets
        if candidate_payload is not None:
            cand_msg = json.dumps({
                "type": event_type,
                "session_id": session_id,
                "data": candidate_payload,
                "timestamp": now,
            })
            cand_dead = set()
            for ws in list(self.candidate_sockets.get(session_id, set())):
                try:
                    await ws.send_text(cand_msg)
                except Exception:
                    cand_dead.add(ws)

            if cand_dead and session_id in self.candidate_sockets:
                self.candidate_sockets[session_id].difference_update(cand_dead)


# Global singleton manager
technical_ws_manager = TechnicalCodingWSManager()
