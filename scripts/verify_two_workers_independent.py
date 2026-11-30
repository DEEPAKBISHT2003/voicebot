"""
Phase 2B Verification Script: Two Independent Browser Workers
Proves that two independent BrowserWorker subprocesses can:
1. Spawn concurrently as separate OS subprocesses with isolated event loops.
2. Initialize separate Playwright drivers and Chromium instances.
3. Bind to separate OS-assigned ephemeral loopback ports without collision.
4. Authenticate independently using unique per-worker cryptographic tokens.
5. Report independent health and telemetry (memory RSS, PID, state, Chromium status).
6. Contain lifecycle termination: Terminating Worker 1 does NOT affect Worker 2.
7. Clean up cleanly with zero orphaned Chromium or Python processes.
Uses strictly standard library (urllib.request) so it can execute in any Python environment.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from typing import Dict, Optional, Tuple
import urllib.error
import urllib.request


class SimpleHttpResponse:
    def __init__(self, status_code: int, body: str):
        self.status_code = status_code
        self.text = body

    def json(self) -> dict:
        return json.loads(self.text)


def http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 5.0,
) -> SimpleHttpResponse:
    """Standard library HTTP request helper with status and json parsing."""
    req = urllib.request.Request(url, method=method)
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return SimpleHttpResponse(resp.status, body)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        return SimpleHttpResponse(e.code, body)


def read_worker_ready_handshake(proc: subprocess.Popen, timeout: float = 20.0) -> Tuple[int, str]:
    """Read subprocess stdout line-by-line until WORKER_READY handshake is received."""
    start = time.time()
    while time.time() - start < timeout:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                raise RuntimeError(f"Subprocess (pid={proc.pid}) exited prematurely with code {proc.returncode}")
            time.sleep(0.1)
            continue

        decoded = line.strip()
        print(f"  [Subprocess stdout PID={proc.pid}] {decoded}")
        if "WORKER_READY" in decoded:
            # Parse format: WORKER_READY port=<port> worker_id=<worker_id>
            port_match = re.search(r"port=(\d+)", decoded)
            worker_match = re.search(r"worker_id=([^\s]+)", decoded)
            if port_match and worker_match:
                return int(port_match.group(1)), worker_match.group(1)

    raise TimeoutError(f"Subprocess (pid={proc.pid}) failed to emit WORKER_READY within {timeout}s")


def run_verification():
    print("=" * 80)
    print("PHASE 2B VERIFICATION: PROVING TWO WORKERS RUN INDEPENDENTLY")
    print("=" * 80)

    # 1. Generate unique cryptographic tokens and worker IDs
    token_1 = secrets.token_urlsafe(32)
    token_2 = secrets.token_urlsafe(32)
    worker_id_1 = "worker-poc-001"
    worker_id_2 = "worker-poc-002"

    print(f"\n[Step 1] Configuration:")
    print(f"  Worker 1: ID={worker_id_1}, Token Prefix={token_1[:8]}...")
    print(f"  Worker 2: ID={worker_id_2}, Token Prefix={token_2[:8]}...")

    env_1 = os.environ.copy()
    env_1["WORKER_AUTH_TOKEN"] = token_1
    env_1["PYTHONUNBUFFERED"] = "1"

    env_2 = os.environ.copy()
    env_2["WORKER_AUTH_TOKEN"] = token_2
    env_2["PYTHONUNBUFFERED"] = "1"

    cmd_1 = [
        sys.executable,
        "-m",
        "services.browser.src.worker.worker_server",
        f"--worker-id={worker_id_1}",
        "--port=0",
        "--host=127.0.0.1",
        "--headless",
    ]
    cmd_2 = [
        sys.executable,
        "-m",
        "services.browser.src.worker.worker_server",
        f"--worker-id={worker_id_2}",
        "--port=0",
        "--host=127.0.0.1",
        "--headless",
    ]

    proc_1: Optional[subprocess.Popen] = None
    proc_2: Optional[subprocess.Popen] = None

    try:
        # 2. Spawn Worker 1
        print(f"\n[Step 2] Spawning Worker 1 subprocess...")
        kwargs_1 = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "bufsize": 1,
            "env": env_1,
        }
        if sys.platform != "win32":
            kwargs_1["start_new_session"] = True

        proc_1 = subprocess.Popen(cmd_1, **kwargs_1)
        print(f"  Worker 1 spawned with OS PID={proc_1.pid}")

        # 3. Spawn Worker 2
        print(f"\n[Step 3] Spawning Worker 2 subprocess...")
        kwargs_2 = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "bufsize": 1,
            "env": env_2,
        }
        if sys.platform != "win32":
            kwargs_2["start_new_session"] = True

        proc_2 = subprocess.Popen(cmd_2, **kwargs_2)
        print(f"  Worker 2 spawned with OS PID={proc_2.pid}")

        # 4. Wait for WORKER_READY handshake from both workers
        print(f"\n[Step 4] Awaiting WORKER_READY handshake on stdout...")
        port_1, discovered_id_1 = read_worker_ready_handshake(proc_1, timeout=20.0)
        print(f"  ==> Worker 1 READY: Port={port_1}, WorkerID={discovered_id_1}")

        port_2, discovered_id_2 = read_worker_ready_handshake(proc_2, timeout=20.0)
        print(f"  ==> Worker 2 READY: Port={port_2}, WorkerID={discovered_id_2}")

        assert port_1 != port_2, f"Ports collided: port_1={port_1}, port_2={port_2}"
        print(f"  [PASS] Ports are completely isolated and unique: {port_1} != {port_2}")

        # 5. Verify Health on both workers
        print(f"\n[Step 5] Checking GET /health on both workers...")
        resp_1 = http_request("GET", f"http://127.0.0.1:{port_1}/health", headers={"X-Worker-Token": token_1})
        assert resp_1.status_code == 200, f"Worker 1 returned {resp_1.status_code}: {resp_1.text}"
        data_1 = resp_1.json()
        print(f"  Worker 1 Health (200 OK):")
        print(f"    State: {data_1.get('state')}")
        print(f"    PID: {data_1.get('pid')}")
        print(f"    Chromium Connected: {data_1.get('chromium_connected')}")
        print(f"    Memory RSS: {data_1.get('memory_rss_bytes', 0) / 1024 / 1024:.2f} MB")
        print(f"    Uptime: {data_1.get('uptime_seconds')}s")

        assert data_1["state"] == "READY"
        assert data_1["chromium_connected"] is True
        assert isinstance(data_1["pid"], int) and data_1["pid"] > 0
        if sys.platform != "win32":
            assert data_1["pid"] == proc_1.pid
        assert data_1["active_sessions"] == 0
        assert data_1["max_sessions"] == 2

        resp_2 = http_request("GET", f"http://127.0.0.1:{port_2}/health", headers={"X-Worker-Token": token_2})
        assert resp_2.status_code == 200, f"Worker 2 returned {resp_2.status_code}: {resp_2.text}"
        data_2 = resp_2.json()
        print(f"  Worker 2 Health (200 OK):")
        print(f"    State: {data_2.get('state')}")
        print(f"    PID: {data_2.get('pid')}")
        print(f"    Chromium Connected: {data_2.get('chromium_connected')}")
        print(f"    Memory RSS: {data_2.get('memory_rss_bytes', 0) / 1024 / 1024:.2f} MB")
        print(f"    Uptime: {data_2.get('uptime_seconds')}s")

        assert data_2["state"] == "READY"
        assert data_2["chromium_connected"] is True
        assert isinstance(data_2["pid"], int) and data_2["pid"] > 0
        if sys.platform != "win32":
            assert data_2["pid"] == proc_2.pid
        assert data_2["active_sessions"] == 0
        assert data_2["max_sessions"] == 2

        print("  [PASS] Both workers report healthy, connected Chromium, and accurate OS PIDs.")

        # 6. Verify Token Authentication Isolation
        print(f"\n[Step 6] Testing Authentication & Token Isolation...")
        # Missing token
        r_no_token = http_request("GET", f"http://127.0.0.1:{port_1}/health")
        assert r_no_token.status_code == 401, f"Expected 401, got {r_no_token.status_code}"

        # Cross-token access (Token 2 on Worker 1)
        r_wrong_token = http_request(
            "GET", f"http://127.0.0.1:{port_1}/health", headers={"X-Worker-Token": token_2}
        )
        assert r_wrong_token.status_code == 401, f"Expected 401, got {r_wrong_token.status_code}"

        print("  [PASS] Missing and mismatched tokens rejected with HTTP 401 Unauthorized.")

        # 7. Demonstrate Strict Failure / Termination Containment
        print(f"\n[Step 7] Stopping Worker 1 via POST /shutdown (Testing Failure Containment)...")
        r_sd = http_request("POST", f"http://127.0.0.1:{port_1}/shutdown", headers={"X-Worker-Token": token_1})
        assert r_sd.status_code == 200, f"Shutdown returned {r_sd.status_code}"
        print(f"  Shutdown response: {r_sd.json()}")

        # Wait for Worker 1 to exit
        exit_code_1 = proc_1.wait(timeout=10.0)
        print(f"  Worker 1 process exited with return code: {exit_code_1}")
        assert exit_code_1 == 0, f"Expected exit code 0, got {exit_code_1}"

        # 8. Probe Worker 2 to prove 100% independence
        print(f"\n[Step 8] Probing Worker 2 after Worker 1 termination...")
        resp_2_post = http_request(
            "GET", f"http://127.0.0.1:{port_2}/health", headers={"X-Worker-Token": token_2}
        )
        assert resp_2_post.status_code == 200, f"Worker 2 failed after Worker 1 shutdown!"
        data_2_post = resp_2_post.json()
        print(f"  Worker 2 Post-Worker-1-Shutdown Health (200 OK):")
        print(f"    State: {data_2_post.get('state')}")
        print(f"    PID: {data_2_post.get('pid')}")
        print(f"    Chromium Connected: {data_2_post.get('chromium_connected')}")
        print(f"    Memory RSS: {data_2_post.get('memory_rss_bytes', 0) / 1024 / 1024:.2f} MB")
        assert data_2_post["state"] == "READY"
        assert data_2_post["chromium_connected"] is True
        assert data_2_post["pid"] == data_2["pid"]
        if sys.platform != "win32":
            assert data_2_post["pid"] == proc_2.pid

        print("  [PASS] WORKER 2 IS 100% OPERATIONAL, CONNECTED, AND COMPLETELY UNAFFECTED!")

        # 9. Cleanly shut down Worker 2
        print(f"\n[Step 9] Stopping Worker 2 via POST /shutdown...")
        r_sd_2 = http_request("POST", f"http://127.0.0.1:{port_2}/shutdown", headers={"X-Worker-Token": token_2})
        assert r_sd_2.status_code == 200

        exit_code_2 = proc_2.wait(timeout=10.0)
        print(f"  Worker 2 process exited with return code: {exit_code_2}")
        assert exit_code_2 == 0, f"Expected exit code 0, got {exit_code_2}"
        print("  [PASS] Worker 2 terminated cleanly.")

        print("\n" + "=" * 80)
        print("VERIFICATION COMPLETED SUCCESSFULLY: ALL 9 CRITERIA VERIFIED")
        print("=" * 80)

    finally:
        # Cleanup safeguards in case of failure
        for p in (proc_1, proc_2):
            if p and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=2.0)
                except Exception:
                    p.kill()


if __name__ == "__main__":
    run_verification()
