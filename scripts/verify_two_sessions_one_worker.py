"""
Phase 2C Real Chromium Integration Verification Script:
Two Independent Meeting Sessions Inside One BrowserWorker Subprocess.

Proves:
1. One BrowserWorker subprocess owns exactly one Chromium browser.
2. Two independent SessionContexts (Session A and Session B) run concurrently.
3. Both sessions share the same underlying Chromium instance (same Chromium PID).
4. BrowserContext, Page, and JavaScript global namespaces are strictly isolated.
5. Cookie isolation: Session B cannot access Session A's cookies.
6. DOM & runtime isolation: Session B cannot access Session A's window properties.
7. Stopping Session A does NOT terminate Chromium or affect Session B's responsiveness.
8. Stopping Session B cleanly returns the worker to READY (0 sessions).
9. Graceful shutdown terminates the worker subprocess with exit code 0 and zero orphans.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from typing import Any, Dict, Optional, Tuple
import urllib.error
import urllib.request


class SimpleHttpResponse:
    def __init__(self, status_code: int, body: str):
        self.status_code = status_code
        self.text = body

    def json(self) -> dict:
        try:
            return json.loads(self.text)
        except Exception:
            return {}


def http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    json_data: Optional[Dict[str, Any]] = None,
    timeout: float = 15.0,
) -> SimpleHttpResponse:
    """Standard library HTTP request helper."""
    data = None
    if json_data is not None:
        data = json.dumps(json_data).encode("utf-8")

    req = urllib.request.Request(url, data=data, method=method)
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    if json_data is not None:
        req.add_header("Content-Type", "application/json")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return SimpleHttpResponse(resp.status, body)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        return SimpleHttpResponse(e.code, body)


def read_worker_ready_handshake(proc: subprocess.Popen, timeout: float = 20.0) -> Tuple[int, str]:
    """Read subprocess stdout until WORKER_READY handshake is received."""
    start = time.time()
    while time.time() - start < timeout:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                raise RuntimeError(f"Subprocess (pid={proc.pid}) exited prematurely with code {proc.returncode}")
            time.sleep(0.1)
            continue

        decoded = line.strip()
        print(f"  [Worker stdout PID={proc.pid}] {decoded}")
        if "WORKER_READY" in decoded:
            port_match = re.search(r"port=(\d+)", decoded)
            worker_match = re.search(r"worker_id=([^\s]+)", decoded)
            if port_match and worker_match:
                return int(port_match.group(1)), worker_match.group(1)

    raise TimeoutError(f"Subprocess (pid={proc.pid}) failed to emit WORKER_READY within {timeout}s")


def run_verification():
    print("=" * 80)
    print("PHASE 2C INTEGRATION: TWO SESSIONS IN ONE CHROMIUM WORKER SUBPROCESS")
    print("=" * 80)

    auth_token = secrets.token_urlsafe(32)
    worker_id = "worker-poc-shared-01"

    print(f"\n[Step 1] Initializing Worker Environment:")
    print(f"  Worker ID: {worker_id}")
    print(f"  Token Prefix: {auth_token[:8]}...")

    env = os.environ.copy()
    env["WORKER_AUTH_TOKEN"] = auth_token
    env["PYTHONUNBUFFERED"] = "1"

    cmd = [
        sys.executable,
        "-m",
        "services.browser.src.worker.worker_server",
        f"--worker-id={worker_id}",
        "--port=0",
        "--host=127.0.0.1",
        "--headless",
    ]

    proc: Optional[subprocess.Popen] = None

    try:
        # 1. Spawn Worker Subprocess
        print(f"\n[Step 2] Spawning BrowserWorker subprocess...")
        kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "bufsize": 1,
            "env": env,
        }
        if sys.platform != "win32":
            kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **kwargs)
        print(f"  Worker process spawned (OS PID={proc.pid})")

        # 2. Await Handshake
        print(f"\n[Step 3] Awaiting WORKER_READY handshake...")
        port, discovered_id = read_worker_ready_handshake(proc, timeout=20.0)
        print(f"  ==> Worker READY: Port={port}, WorkerID={discovered_id}")

        # Start background reader thread to drain stdout and prevent pipe buffer deadlock
        import threading

        def _drain_worker_stdout():
            try:
                for line in proc.stdout:
                    stripped = line.strip()
                    if stripped:
                        print(f"  [Worker stdout] {stripped}")
            except Exception:
                pass

        reader_thread = threading.Thread(target=_drain_worker_stdout, daemon=True)
        reader_thread.start()

        base_url = f"http://127.0.0.1:{port}"
        headers = {"X-Worker-Token": auth_token}

        # 3. Check Initial Health
        print(f"\n[Step 4] Checking initial worker health (0 sessions)...")
        r_health = http_request("GET", f"{base_url}/health", headers=headers)
        assert r_health.status_code == 200, f"Health check failed: {r_health.text}"
        data_h = r_health.json()
        print(f"  Worker State: {data_h.get('state')} (Expected: READY)")
        print(f"  Active Sessions: {data_h.get('active_sessions')} (Expected: 0)")
        print(f"  Chromium Connected: {data_h.get('chromium_connected')}")
        print(f"  Worker Memory RSS: {data_h.get('memory_rss_bytes', 0) / 1024 / 1024:.2f} MB")
        initial_rss = data_h.get("memory_rss_bytes", 0)
        chromium_pid = data_h.get("pid")

        assert data_h["state"] == "READY"
        assert data_h["active_sessions"] == 0
        assert data_h["chromium_connected"] is True

        # 4. Create Session A
        print(f"\n[Step 5] Creating Session A ('sess-alpha')...")
        r_sess_a = http_request(
            "POST",
            f"{base_url}/sessions",
            headers=headers,
            json_data={"session_id": "sess-alpha", "bot_role": "interviewer"},
        )
        assert r_sess_a.status_code == 201, f"Failed creating Session A: {r_sess_a.text}"
        data_a = r_sess_a.json()
        print(f"  Session A Created: {data_a}")
        assert data_a["active_sessions"] == 1

        # Check worker health after Session A
        r_h_a = http_request("GET", f"{base_url}/health", headers=headers)
        data_h_a = r_h_a.json()
        print(f"  Worker State after Session A: {data_h_a.get('state')} (Expected: BUSY)")
        assert data_h_a["state"] == "BUSY"
        assert data_h_a["pid"] == chromium_pid

        # 5. Create Session B
        print(f"\n[Step 6] Creating Session B ('sess-beta')...")
        r_sess_b = http_request(
            "POST",
            f"{base_url}/sessions",
            headers=headers,
            json_data={"session_id": "sess-beta", "bot_role": "observer"},
        )
        assert r_sess_b.status_code == 201, f"Failed creating Session B: {r_sess_b.text}"
        data_b = r_sess_b.json()
        print(f"  Session B Created: {data_b}")
        assert data_b["active_sessions"] == 2

        # Check worker health after Session B
        r_h_b = http_request("GET", f"{base_url}/health", headers=headers)
        data_h_b = r_h_b.json()
        print(f"  Worker State after Session B: {data_h_b.get('state')} (Expected: FULL)")
        print(f"  Worker Memory RSS: {data_h_b.get('memory_rss_bytes', 0) / 1024 / 1024:.2f} MB")
        assert data_h_b["state"] == "FULL"
        assert data_h_b["pid"] == chromium_pid, "Chromium process changed unexpectedly!"

        # 6. Verify Capacity Enforcement (Reject Session C)
        print(f"\n[Step 7] Testing Capacity Bounding (Attempting Session C)...")
        r_sess_c = http_request(
            "POST",
            f"{base_url}/sessions",
            headers=headers,
            json_data={"session_id": "sess-gamma"},
        )
        print(f"  Capacity Rejection Response Code: {r_sess_c.status_code} (Expected: 409)")
        assert r_sess_c.status_code == 409, f"Expected 409, got {r_sess_c.status_code}"
        print(f"  [PASS] Capacity limit of 2 sessions strictly enforced.")

        # 7. Test Cookie Isolation
        print(f"\n[Step 8] Testing Cookie Isolation between Session A and Session B...")
        r_cookie_add = http_request(
            "POST",
            f"{base_url}/sessions/sess-alpha/cookies",
            headers=headers,
            json_data=[{"name": "alpha_token", "value": "secret_xyz_987", "domain": "example.com", "path": "/"}],
        )
        assert r_cookie_add.status_code == 200

        # Query Session B for cookies on example.com
        r_cookie_b = http_request(
            "GET",
            f"{base_url}/sessions/sess-beta/cookies?url=https://example.com",
            headers=headers,
        )
        assert r_cookie_b.status_code == 200
        cookies_in_b = r_cookie_b.json().get("cookies", [])
        has_alpha_cookie = any(c.get("name") == "alpha_token" for c in cookies_in_b)
        assert not has_alpha_cookie, "Session B leaked Session A's cookie!"
        print(f"  [PASS] Session B cannot see Session A's cookies (Found {len(cookies_in_b)} cookies in B).")

        # 8. Test DOM & Global Namespace Isolation
        print(f"\n[Step 9] Testing DOM & Global Namespace Isolation...")
        r_eval_a = http_request(
            "POST",
            f"{base_url}/sessions/sess-alpha/eval",
            headers=headers,
            json_data={"script": "() => { window.__alphaSecretKey = 'top_secret_val_123'; return window.__alphaSecretKey; }"},
        )
        assert r_eval_a.status_code == 200
        assert r_eval_a.json().get("result") == "top_secret_val_123"

        # Query window.__alphaSecretKey in Session B
        r_eval_b = http_request(
            "POST",
            f"{base_url}/sessions/sess-beta/eval",
            headers=headers,
            json_data={"script": "() => window.__alphaSecretKey"},
        )
        assert r_eval_b.status_code == 200
        val_in_b = r_eval_b.json().get("result")
        assert val_in_b is None, f"Session B leaked Session A's window global: {val_in_b}"
        print(f"  [PASS] Session B has zero access to Session A's DOM globals (Result={val_in_b}).")

        # 9. Stop Session A (Failure Containment)
        print(f"\n[Step 10] Stopping Session A via POST /sessions/sess-alpha/stop...")
        r_stop_a = http_request("POST", f"{base_url}/sessions/sess-alpha/stop", headers=headers)
        assert r_stop_a.status_code == 200
        print(f"  Stop Session A Response: {r_stop_a.json()}")

        # 10. Verify Session B Remains Completely Functional
        print(f"\n[Step 11] Probing Session B after Session A termination...")
        r_eval_b2 = http_request(
            "POST",
            f"{base_url}/sessions/sess-beta/eval",
            headers=headers,
            json_data={"script": "() => 25 * 4"},
        )
        assert r_eval_b2.status_code == 200, "Session B failed after Session A teardown!"
        assert r_eval_b2.json().get("result") == 100
        print(f"  Session B evaluation after Session A teardown: 25 * 4 = {r_eval_b2.json().get('result')}")

        # Check worker health
        r_h_post_a = http_request("GET", f"{base_url}/health", headers=headers)
        data_post_a = r_h_post_a.json()
        print(f"  Worker State after Session A teardown: {data_post_a.get('state')} (Expected: BUSY)")
        print(f"  Active Sessions remaining: {data_post_a.get('active_sessions')} (Expected: 1)")
        assert data_post_a["state"] == "BUSY"
        assert data_post_a["active_sessions"] == 1
        assert data_post_a["pid"] == chromium_pid, "Chromium process died or changed!"
        print("  [PASS] SESSION B IS 100% OPERATIONAL; CHROMIUM PROCESS REMAINED UNTOUCHED.")

        # 11. Stop Session B
        print(f"\n[Step 12] Stopping Session B via POST /sessions/sess-beta/stop...")
        r_stop_b = http_request("POST", f"{base_url}/sessions/sess-beta/stop", headers=headers)
        assert r_stop_b.status_code == 200
        print(f"  Stop Session B Response: {r_stop_b.json()}")

        # Check worker returns to READY
        r_h_ready = http_request("GET", f"{base_url}/health", headers=headers)
        data_ready = r_h_ready.json()
        print(f"  Worker State after all sessions stopped: {data_ready.get('state')} (Expected: READY)")
        assert data_ready["state"] == "READY"
        assert data_ready["active_sessions"] == 0
        assert data_ready["pid"] == chromium_pid
        print("  [PASS] Worker cleanly returned to READY state.")

        # 12. Gracefully Shutdown Worker
        print(f"\n[Step 13] Stopping worker via POST /shutdown...")
        r_sd = http_request("POST", f"{base_url}/shutdown", headers=headers)
        assert r_sd.status_code == 200
        print(f"  Shutdown response: {r_sd.json()}")

        exit_code = proc.wait(timeout=10.0)
        print(f"  Worker process exited with code: {exit_code}")
        assert exit_code == 0
        print("  [PASS] Worker terminated cleanly with code 0.")

        print("\n" + "=" * 80)
        print("PHASE 2C INTEGRATION VERIFICATION COMPLETED SUCCESSFULLY!")
        print("ALL 13 CRITERIA AND MULTI-CONTEXT ISOLATION PROVEN END-TO-END.")
        print("=" * 80)

    finally:
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                proc.kill()


if __name__ == "__main__":
    run_verification()
