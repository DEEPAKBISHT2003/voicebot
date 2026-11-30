"""
Isolated WebSocket Multi-Client Scalability & BrowserWorker Isolation Benchmark Suite.
Tests production `services.copilot.src.websocket.handler.router` in-process over loopback
without modifying production code, launching real Chromium/Teams, or hitting external APIs.
"""

import asyncio
import json
import os
import socket
import statistics
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import uvicorn
import websockets
from fastapi import FastAPI

# Ensure project root is on sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from services.browser.src.worker.browser_worker import BrowserWorker, get_process_memory_rss
from services.copilot.src.auth.ws_tickets import ws_ticket_manager
from services.copilot.src.engine.session import CopilotSessionEngine
from services.copilot.src.websocket.handler import router as copilot_ws_router


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class InMemoryMockRepo:
    """In-memory CopilotRepository stub preventing DB/disk side effects."""

    def __init__(self, sessions: Optional[Dict[str, Dict[str, Any]]] = None):
        self.sessions = sessions or {}
        self.directory = "interviews"

    async def load_session(self, session_id: str) -> Dict[str, Any]:
        if session_id in self.sessions:
            return dict(self.sessions[session_id])
        raise FileNotFoundError(f"Session {session_id} not found")

    async def save_session(self, session_id: str, data: Dict[str, Any]) -> None:
        self.sessions[session_id] = dict(data)

    async def record_meeting_start(self, session_id: str) -> None:
        return None

    async def finalize_meeting_duration(self, session_id: str) -> None:
        return None


def make_synthetic_transcript(num_turns: int, session_id: str) -> List[Dict[str, Any]]:
    turns = []
    for i in range(1, num_turns + 1):
        is_cand = (i % 2 == 0)
        turns.append({
            "id": f"{session_id}-turn-{i}",
            "turn_id": i,
            "speaker": "Candidate" if is_cand else "Interviewer",
            "speaker_role": "candidate" if is_cand else "interviewer",
            "text": (
                f"Turn {i}: Explaining distributed systems architecture, WebSocket broadcasting, "
                "database indexing, and fault-tolerant service design in production."
            ),
            "timestamp": "2026-11-29T16:45:00+05:30",
            "source": "teams_native",
            "is_final": True,
        })
    return turns


def make_synthetic_session(
    session_id: str,
    repo: InMemoryMockRepo,
    num_turns: int = 10,
) -> Dict[str, Any]:
    transcript = make_synthetic_transcript(num_turns, session_id)
    engine = CopilotSessionEngine(
        session_id=session_id,
        repo=repo,
        initial_transcript=transcript,
        jd="Senior Backend Engineer - Python, FastAPI, Distributed Systems",
        resume="10 years experience in Python, WebSockets, PostgreSQL, Kubernetes.",
    )
    engine.static_questions_generated = True
    engine.assistance["suggested_follow_up_questions"] = [
        "How do you handle WebSocket backpressure under slow consumers?",
        "What happens if a worker subprocess crashes mid-session?",
    ]
    engine.assistance["scenario_questions"] = [f"Scenario question {k}" for k in range(1, 6)]
    engine.assistance["verification_questions"] = [f"Verification question {k}" for k in range(1, 6)]
    engine.intelligence["current_topic"] = "Distributed Systems & Concurrency"
    engine.intelligence["covered_skills"] = ["Python", "FastAPI", "WebSockets"]

    return {
        "engine": engine,
        "status": "Listening to audio stream...",
        "session_state": "IN_MEETING",
        "transcript": engine.get_transcript(),
        "timestamp": "2026-11-29T16:45:00+05:30",
        "user_id": "user-a-uuid",
        "organizer_email": "usera@example.com",
        "jd": engine.jd,
        "resume": engine.resume,
        "custom_prompt": "",
        "is_active": True,
        "service_off": False,
        "bot_joined": True,
        "caption_socket_connected": True,
        "transcript_processor_initialized": True,
        "first_caption_received": True,
        "has_proven_transcript": True,
        "caption_count": num_turns,
        "unique_speakers": {"Interviewer", "Candidate"},
        "unique_speakers_detected": 2,
        "first_caption_timestamp": time.time() - 300,
        "dashboard_websockets": set(),
        "speaker_map": {},
    }


def create_test_app() -> FastAPI:
    app = FastAPI()
    app.state.copilot_repo = InMemoryMockRepo()
    app.state.copilot_sessions = {}
    app.state.server_loop = None

    @app.on_event("startup")
    async def _capture_loop():
        app.state.server_loop = asyncio.get_running_loop()

    app.include_router(copilot_ws_router)
    return app


async def call_on_server_loop(app: FastAPI, coro_fn, *args, **kwargs):
    fut = asyncio.run_coroutine_threadsafe(coro_fn(*args, **kwargs), app.state.server_loop)
    return await asyncio.wrap_future(fut)


async def connect_clients(ws_url: str, count: int) -> tuple[list, list[float], list[dict]]:
    clients = []
    connect_latencies_ms = []
    initial_snapshots = []

    sid = ws_url.rsplit("/", 1)[-1].split("?")[0]
    for idx in range(count):
        ticket, _expires_in = ws_ticket_manager.issue_ticket(
            user_id=str(1000 + idx),
            session_id=sid,
            effective_role="OWNER" if idx == 0 else "CO_INTERVIEWER",
        )
        t0 = time.perf_counter()
        ws = await websockets.connect(f"{ws_url}?ticket={ticket}", max_size=16 * 1024 * 1024)
        t_conn = (time.perf_counter() - t0) * 1000.0
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        data = json.loads(raw)
        clients.append(ws)
        connect_latencies_ms.append(t_conn)
        initial_snapshots.append(data)

    return clients, connect_latencies_ms, initial_snapshots


async def close_clients(clients: list) -> None:
    for ws in clients:
        try:
            await ws.close()
        except Exception:
            pass


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


async def run_phase_a_and_b(app: FastAPI, port: int) -> Dict[str, Any]:
    print("=== Running Phase A (Baseline) & Phase B (Multi-Client WS Concurrency) ===")
    results = {}
    levels = [1, 2, 5, 10, 20, 50]

    for n_clients in levels:
        sid = f"bench-phase-b-{n_clients}"
        sess = make_synthetic_session(sid, app.state.copilot_repo, num_turns=20)
        app.state.copilot_sessions[sid] = sess
        ws_url = f"ws://127.0.0.1:{port}/api/ws/copilot/{sid}"

        rss_before = get_process_memory_rss()
        cpu_before = time.process_time()

        clients, conn_latencies, snapshots = await connect_clients(ws_url, n_clients)
        await asyncio.sleep(0.05)

        assert all(s.get("type") == "copilot_update" and s.get("session_id") == sid for s in snapshots)
        assert len(sess["dashboard_websockets"]) == n_clients

        # Broadcast a synthetic transcript turn
        engine: CopilotSessionEngine = sess["engine"]
        turn_id = len(engine.transcript) + 1
        new_msg = {
            "id": f"{sid}-turn-{turn_id}",
            "turn_id": turn_id,
            "speaker": "Candidate",
            "speaker_role": "candidate",
            "text": "Synthetic broadcast turn for multi-client concurrency validation.",
            "timestamp": "2026-11-29T16:46:00+05:30",
            "source": "teams_native",
            "is_final": True,
        }
        engine.transcript.append(new_msg)
        sess["transcript"] = engine.get_transcript()

        t_bcast0 = time.perf_counter()
        await call_on_server_loop(app, engine.on_update_callback, new_msg, is_final=True)
        bcast_ms = (time.perf_counter() - t_bcast0) * 1000.0

        # Receive copilot_update + transcript frame on all clients
        delivery_latencies_ms = []
        received_transcripts = 0
        for ws in clients:
            got_update = False
            got_transcript = False
            for _ in range(2):
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10.0))
                if msg.get("type") == "copilot_update":
                    got_update = True
                elif msg.get("type") == "transcript":
                    got_transcript = True
                    received_transcripts += 1
            t_done = (time.perf_counter() - t_bcast0) * 1000.0
            delivery_latencies_ms.append(t_done)
            assert got_update and got_transcript

        # Broadcast QA evaluation update
        t_qa0 = time.perf_counter()
        await call_on_server_loop(app, engine.on_qa_evaluated_callback, "qa-1", 88, "What is Raft?", "Consensus algorithm")
        qa_bcast_ms = (time.perf_counter() - t_qa0) * 1000.0
        for ws in clients:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10.0))
            assert msg.get("type") == "qa_evaluated" and msg.get("accuracy_score") == 88

        # Disconnect subset (half, min 1 if >1) and verify remaining + reconnect hydration
        disconnect_count = max(1, n_clients // 2) if n_clients > 1 else 0
        if disconnect_count > 0:
            to_drop = clients[:disconnect_count]
            remaining = clients[disconnect_count:]
            await close_clients(to_drop)
            await asyncio.sleep(0.05)

            # Broadcast another update to remaining clients
            turn_id2 = len(engine.transcript) + 1
            new_msg2 = dict(new_msg, id=f"{sid}-turn-{turn_id2}", turn_id=turn_id2, text="Post-disconnect turn")
            engine.transcript.append(new_msg2)
            await call_on_server_loop(app, engine.on_update_callback, new_msg2, is_final=True)
            for ws in remaining:
                m1 = json.loads(await asyncio.wait_for(ws.recv(), timeout=10.0))
                m2 = json.loads(await asyncio.wait_for(ws.recv(), timeout=10.0))
                assert {m1["type"], m2["type"]} == {"copilot_update", "transcript"}

            # Reconnect dropped clients and verify hydration
            reconn_clients, _, reconn_snaps = await connect_clients(ws_url, disconnect_count)
            assert all(len(s["transcript"]) == turn_id2 for s in reconn_snaps)
            clients = remaining + reconn_clients

        rss_after = get_process_memory_rss()
        cpu_after = time.process_time()

        results[n_clients] = {
            "clients": n_clients,
            "avg_connect_ms": round(statistics.mean(conn_latencies), 3),
            "broadcast_exec_ms": round(bcast_ms, 3),
            "qa_broadcast_exec_ms": round(qa_bcast_ms, 3),
            "avg_delivery_ms": round(statistics.mean(delivery_latencies_ms), 3),
            "p95_delivery_ms": round(percentile(delivery_latencies_ms, 95), 3),
            "p99_delivery_ms": round(percentile(delivery_latencies_ms, 99), 3),
            "rss_delta_mb": round((rss_after - rss_before) / (1024 * 1024), 3),
            "rss_total_mb": round(rss_after / (1024 * 1024), 2),
            "cpu_time_ms": round((cpu_after - cpu_before) * 1000.0, 2),
            "active_engines": len(app.state.copilot_sessions),
            "received_transcript_frames": received_transcripts,
        }

        await close_clients(clients)
        await asyncio.sleep(0.05)
        app.state.copilot_sessions.pop(sid, None)

    return results


async def run_phase_c(app: FastAPI, port: int) -> List[Dict[str, Any]]:
    print("=== Running Phase C (Transcript Payload Scaling) ===")
    rows = []
    turn_counts = [100, 500, 1000, 2000]
    client_counts = [1, 5, 10, 20, 50]

    for n_turns in turn_counts:
        for n_clients in client_counts:
            sid = f"bench-phase-c-{n_turns}-{n_clients}"
            sess = make_synthetic_session(sid, app.state.copilot_repo, num_turns=n_turns)
            app.state.copilot_sessions[sid] = sess
            ws_url = f"ws://127.0.0.1:{port}/api/ws/copilot/{sid}"

            clients, _, _ = await connect_clients(ws_url, n_clients)
            await asyncio.sleep(0.03)

            engine: CopilotSessionEngine = sess["engine"]
            sample_payload = {
                "type": "copilot_update",
                "session_id": sid,
                "last_message": engine.transcript[-1],
                "transcript": engine.get_transcript(),
                "intelligence": engine.get_intelligence(),
                "assistance": engine.get_assistance(),
            }
            t_ser0 = time.perf_counter()
            serialized = json.dumps(sample_payload)
            ser_ms = (time.perf_counter() - t_ser0) * 1000.0
            payload_kb = len(serialized.encode("utf-8")) / 1024.0

            rss_before = get_process_memory_rss()
            cpu_before = time.process_time()

            t_bcast0 = time.perf_counter()
            await call_on_server_loop(app, engine.on_update_callback, engine.transcript[-1], is_final=True)
            bcast_ms = (time.perf_counter() - t_bcast0) * 1000.0

            deliveries = []
            errors = 0
            for ws in clients:
                try:
                    for _ in range(2):
                        await asyncio.wait_for(ws.recv(), timeout=15.0)
                    deliveries.append((time.perf_counter() - t_bcast0) * 1000.0)
                except Exception:
                    errors += 1

            rss_after = get_process_memory_rss()
            cpu_after = time.process_time()

            rows.append({
                "turns": n_turns,
                "clients": n_clients,
                "payload_kb": round(payload_kb, 2),
                "serialization_ms": round(ser_ms, 3),
                "broadcast_ms": round(bcast_ms, 3),
                "avg_delivery_ms": round(statistics.mean(deliveries), 3) if deliveries else 0.0,
                "p95_delivery_ms": round(percentile(deliveries, 95), 3),
                "p99_delivery_ms": round(percentile(deliveries, 99), 3),
                "cpu_ms": round((cpu_after - cpu_before) * 1000.0, 2),
                "rss_mb": round(rss_after / (1024 * 1024), 2),
                "errors": errors,
            })

            await close_clients(clients)
            await asyncio.sleep(0.03)
            app.state.copilot_sessions.pop(sid, None)

    return rows


async def run_phase_d(app: FastAPI, port: int) -> Dict[str, Any]:
    print("=== Running Phase D (BrowserWorker Isolation Validation) ===")
    mock_browser = MagicMock()
    mock_browser.is_connected.return_value = True
    mock_context = AsyncMock()
    mock_page = AsyncMock()
    mock_page.is_closed.return_value = False
    mock_context.new_page.return_value = mock_page
    mock_browser.new_context = AsyncMock(return_value=mock_context)

    mock_pw = MagicMock()
    mock_pw.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_pw.stop = AsyncMock()

    mock_async_pw_cm = AsyncMock()
    mock_async_pw_cm.start = AsyncMock(return_value=mock_pw)

    with patch("services.browser.src.worker.browser_worker.async_playwright", return_value=mock_async_pw_cm):
        worker = BrowserWorker(worker_id="worker-bench-01", max_sessions=2)
        await worker.start()

        await worker.create_session(session_id="sess-a", meeting_url="https://teams.example/a")
        await worker.create_session(session_id="sess-b", meeting_url="https://teams.example/b")

        app.state.copilot_sessions["sess-a"] = make_synthetic_session("sess-a", app.state.copilot_repo, 15)
        app.state.copilot_sessions["sess-b"] = make_synthetic_session("sess-b", app.state.copilot_repo, 15)

        clients_a, _, _ = await connect_clients(f"ws://127.0.0.1:{port}/api/ws/copilot/sess-a", 10)
        clients_b, _, _ = await connect_clients(f"ws://127.0.0.1:{port}/api/ws/copilot/sess-b", 1)

        chromium_launches = mock_pw.chromium.launch.await_count
        session_contexts = len(worker._sessions)
        engines_count = len(app.state.copilot_sessions)
        ws_a = len(app.state.copilot_sessions["sess-a"]["dashboard_websockets"])
        ws_b = len(app.state.copilot_sessions["sess-b"]["dashboard_websockets"])

        # Disconnect 5 clients from sess-a and verify sess-b and BrowserWorker are unaffected
        await close_clients(clients_a[:5])
        await asyncio.sleep(0.05)

        res = {
            "browser_workers": 1,
            "chromium_launch_count": chromium_launches,
            "session_context_count": session_contexts,
            "copilot_engine_count": engines_count,
            "sess_a_ws_before_disconnect": ws_a,
            "sess_a_ws_after_disconnect": len(app.state.copilot_sessions["sess-a"]["dashboard_websockets"]),
            "sess_b_ws": ws_b,
            "sess_b_context_intact": "sess-b" in worker._sessions,
            "worker_state": worker.state,
        }

        await close_clients(clients_a[5:] + clients_b)
        await worker.close()
        app.state.copilot_sessions.pop("sess-a", None)
        app.state.copilot_sessions.pop("sess-b", None)
        return res


async def run_phase_e(app: FastAPI, port: int) -> Dict[str, Any]:
    print("=== Running Phase E (Session Isolation Testing) ===")
    app.state.copilot_sessions["iso-a"] = make_synthetic_session("iso-a", app.state.copilot_repo, 5)
    app.state.copilot_sessions["iso-b"] = make_synthetic_session("iso-b", app.state.copilot_repo, 5)

    clients_a, _, _ = await connect_clients(f"ws://127.0.0.1:{port}/api/ws/copilot/iso-a", 2)
    clients_b, _, _ = await connect_clients(f"ws://127.0.0.1:{port}/api/ws/copilot/iso-b", 1)

    eng_a = app.state.copilot_sessions["iso-a"]["engine"]
    eng_b = app.state.copilot_sessions["iso-b"]["engine"]

    msg_a = {"id": "iso-a-turn-6", "turn_id": 6, "speaker": "Candidate", "text": "SECRET_A_ONLY", "timestamp": "2026-11-29T16:46:00+05:30"}
    eng_a.transcript.append(msg_a)
    await call_on_server_loop(app, eng_a.on_update_callback, msg_a, is_final=True)
    await call_on_server_loop(app, eng_a.on_qa_evaluated_callback, "qa-a", 95, "QA_A", "ANS_A")

    for ws in clients_a:
        for _ in range(3):
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
            assert m["session_id"] == "iso-a"

    # Verify B received nothing from A
    b_leaked = False
    try:
        await asyncio.wait_for(clients_b[0].recv(), timeout=0.2)
        b_leaked = True
    except asyncio.TimeoutError:
        b_leaked = False

    # Disconnect one client from A, broadcast on B, verify B works and A remaining works
    await close_clients([clients_a[1]])
    await asyncio.sleep(0.05)

    msg_b = {"id": "iso-b-turn-6", "turn_id": 6, "speaker": "Candidate", "text": "SECRET_B_ONLY", "timestamp": "2026-11-29T16:46:05+05:30"}
    eng_b.transcript.append(msg_b)
    await call_on_server_loop(app, eng_b.on_update_callback, msg_b, is_final=True)

    b_msgs = [json.loads(await asyncio.wait_for(clients_b[0].recv(), timeout=5.0)) for _ in range(2)]
    assert all(m["session_id"] == "iso-b" for m in b_msgs)

    a_leaked = False
    try:
        await asyncio.wait_for(clients_a[0].recv(), timeout=0.2)
        a_leaked = True
    except asyncio.TimeoutError:
        a_leaked = False

    await close_clients([clients_a[0]] + clients_b)
    app.state.copilot_sessions.pop("iso-a", None)
    app.state.copilot_sessions.pop("iso-b", None)
    return {"b_received_a_leak": b_leaked, "a_received_b_leak": a_leaked, "b_unaffected_after_a_disconnect": True}


async def run_phase_f(app: FastAPI, port: int) -> Dict[str, Any]:
    print("=== Running Phase F (Failure, Slow Client Backpressure, and Recovery) ===")
    sid = "bench-phase-f"
    sess = make_synthetic_session(sid, app.state.copilot_repo, num_turns=50)
    app.state.copilot_sessions[sid] = sess
    ws_url = f"ws://127.0.0.1:{port}/api/ws/copilot/{sid}"
    eng = sess["engine"]

    # 1. Failed socket in dashboard_websockets
    clients, _, _ = await connect_clients(ws_url, 3)
    broken_ws = MagicMock()
    broken_ws.send_json = AsyncMock(side_effect=RuntimeError("Broken pipe"))
    broken_ws.send_text = AsyncMock(side_effect=RuntimeError("Broken pipe"))
    sess["dashboard_websockets"].add(broken_ws)

    msg1 = {"id": f"{sid}-turn-51", "turn_id": 51, "speaker": "Candidate", "text": "Resilience test", "timestamp": "2026-11-29T16:47:00+05:30"}
    eng.transcript.append(msg1)
    await call_on_server_loop(app, eng.on_update_callback, msg1, is_final=True)

    broken_pruned = broken_ws not in sess["dashboard_websockets"]
    for ws in clients:
        m1 = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
        m2 = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
        assert {m1["type"], m2["type"]} == {"copilot_update", "transcript"}

    # 2. Slow socket backpressure test (simulated 150ms slow send_json on 1 socket)
    slow_ws = MagicMock()
    async def slow_send(_payload):
        await asyncio.sleep(0.15)
    slow_ws.send_json = slow_send
    slow_ws.send_text = slow_send
    sess["dashboard_websockets"].add(slow_ws)

    t0 = time.perf_counter()
    await call_on_server_loop(app, eng.on_update_callback, msg1, is_final=True)
    slow_bcast_ms = (time.perf_counter() - t0) * 1000.0
    sess["dashboard_websockets"].discard(slow_ws)
    for ws in clients:
        await ws.recv()
        await ws.recv()

    # 3. Simultaneous disconnect of 2 clients + remaining receives final report update
    await close_clients(clients[:2])
    await asyncio.sleep(0.05)
    remaining_ws = clients[2]
    await call_on_server_loop(app, eng.on_update_callback, msg1, is_final=True)
    await remaining_ws.recv()
    await remaining_ws.recv()

    # 4. Reconnect & hydrate outdated client
    reconn, _, snaps = await connect_clients(ws_url, 1)
    hydrated_turns = len(snaps[0]["transcript"])

    await close_clients([remaining_ws] + reconn)
    app.state.copilot_sessions.pop(sid, None)
    return {
        "failed_socket_pruned": broken_pruned,
        "slow_client_blocked_broadcast_ms": round(slow_bcast_ms, 2),
        "remaining_clients_ok_after_multi_disconnect": True,
        "reconnected_client_hydrated_turns": hydrated_turns,
    }


import threading


async def main() -> None:
    app = create_test_app()
    port = find_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    while not server.started:
        await asyncio.sleep(0.05)

    try:
        report = {
            "phase_a_b": await run_phase_a_and_b(app, port),
            "phase_c": await run_phase_c(app, port),
            "phase_d": await run_phase_d(app, port),
            "phase_e": await run_phase_e(app, port),
            "phase_f": await run_phase_f(app, port),
        }
        out_path = os.path.join(os.path.dirname(__file__), "benchmark_results.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"Benchmark complete! Results written to {out_path}", flush=True)
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


if __name__ == "__main__":
    asyncio.run(main())
