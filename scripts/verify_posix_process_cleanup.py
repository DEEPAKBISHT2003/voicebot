#!/usr/bin/env python3
"""
Verification Script: Real Linux POSIX Process-Group Termination & Isolation
Executed directly on Linux kernel (WSL2 / Docker environment).

Validates:
1. Subprocess starts in its own distinct process group (start_new_session=True / setsid).
2. Multi-tier descendant process trees (simulating Playwright Node + Chromium) terminate completely.
3. SIGTERM is issued first; uncooperative processes escalate to SIGKILL.
4. Stopping Session A does NOT disturb Session B (strict process group isolation).
5. Zero orphaned descendant processes remain.
"""

import os
import sys
import time
import signal
import subprocess

def log(msg: str):
    print(f"[TEST-POSIX] {msg}", flush=True)

def terminate_process_tree(proc: subprocess.Popen) -> dict:
    """Exact logic from services/browser/src/main.py:_terminate_process_tree"""
    result = {"sigterm_sent": False, "sigkill_sent": False, "exit_code": None}
    if proc is None or proc.poll() is not None:
        result["exit_code"] = proc.poll() if proc else None
        return result
    
    pid = proc.pid
    try:
        pgid = os.getpgid(pid)
        log(f"Sending SIGTERM to process group {pgid} (leader PID {pid})...")
        os.killpg(pgid, signal.SIGTERM)
        result["sigterm_sent"] = True
        try:
            proc.wait(timeout=2.0)
            result["exit_code"] = proc.poll()
            log(f"Process {pid} exited gracefully on SIGTERM with code {result['exit_code']}.")
        except subprocess.TimeoutExpired:
            log(f"Process {pid} did not exit after 2.0s. Escalating to SIGKILL...")
            os.killpg(pgid, signal.SIGKILL)
            result["sigkill_sent"] = True
            proc.wait(timeout=3.0)
            result["exit_code"] = proc.poll()
            log(f"Process {pid} killed via SIGKILL with code {result['exit_code']}.")
    except Exception as e:
        log(f"Error terminating process group: {e}")
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            proc.kill()
    return result

def is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def get_descendant_pids(parent_pid: int) -> list:
    """Finds all child processes of parent_pid using /proc."""
    children = []
    try:
        for entry in os.listdir("/proc"):
            if entry.isdigit():
                pid = int(entry)
                try:
                    with open(f"/proc/{pid}/stat", "r") as f:
                        stat = f.read().split()
                        ppid = int(stat[3])
                        if ppid == parent_pid:
                            children.append(pid)
                            children.extend(get_descendant_pids(pid))
                except (FileNotFoundError, IndexError, ProcessLookupError, PermissionError):
                    continue
    except Exception as e:
        log(f"Error reading /proc: {e}")
    return children

def test_1_and_2_process_group_creation_and_descendant_cleanup():
    log("=" * 60)
    log("TEST 1 & 2: Process Group Isolation & Descendant Process Cleanup")
    log("=" * 60)
    
    parent_pgid = os.getpgrp()
    log(f"Parent Test Process PID={os.getpid()}, PGID={parent_pgid}")

    # Script simulating teams_bot.py spawning Playwright child + Chromium grandchild
    child_code = """
import sys, time, subprocess, os
# Spawn simulated Playwright Node driver
grandchild_code = "import sys, time; print('Chromium running', flush=True); time.sleep(30)"
p1 = subprocess.Popen([sys.executable, "-c", grandchild_code])
print(f"CHILD_READY: child_pid={os.getpid()}, grandchild_pid={p1.pid}", flush=True)
p1.wait()
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True
    )

    # Read child readiness
    line = proc.stdout.readline()
    log(f"Received from child: {line.strip()}")
    
    child_pid = proc.pid
    child_pgid = os.getpgid(child_pid)
    log(f"Child PID={child_pid}, Child PGID={child_pgid}")

    # VERIFY 1: Child is in its own process group
    assert child_pgid == child_pid, f"Child PGID {child_pgid} must match its own PID {child_pid}"
    assert child_pgid != parent_pgid, f"Child PGID {child_pgid} must NOT equal parent PGID {parent_pgid}"
    log("VERIFIED: Subprocess started in its own independent process group!")

    # Find grandchildren
    time.sleep(0.5)
    descendants = get_descendant_pids(child_pid)
    log(f"Active descendants before termination: {descendants}")
    assert len(descendants) >= 1, "Descendants (Chromium/Playwright) must be present"

    for dpid in descendants:
        dpgid = os.getpgid(dpid)
        assert dpgid == child_pgid, f"Descendant {dpid} PGID {dpgid} must belong to session PGID {child_pgid}"
    log("VERIFIED: All descendant processes belong to the session process group!")

    # Terminate process tree
    res = terminate_process_tree(proc)
    assert res["sigterm_sent"] is True

    time.sleep(0.5)
    # VERIFY 2: No descendants or child remain alive
    assert not is_pid_alive(child_pid), f"Child PID {child_pid} is still alive!"
    for dpid in descendants:
        assert not is_pid_alive(dpid), f"Descendant PID {dpid} is still alive (ORPHAN LEAK)!"
    log("VERIFIED: Subprocess and all Playwright/Chromium descendants terminated completely! Zero orphans!")


def test_3_sigterm_and_sigkill_escalation():
    log("=" * 60)
    log("TEST 3: SIGTERM Handling & SIGKILL Escalation on Stubborn Process")
    log("=" * 60)

    # Process that ignores SIGTERM
    uncooperative_code = """
import sys, time, signal, os
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print(f"STUBBORN_READY: pid={os.getpid()}", flush=True)
while True:
    time.sleep(1)
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", uncooperative_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True
    )
    line = proc.stdout.readline()
    log(f"Received: {line.strip()}")
    pid = proc.pid
    
    t0 = time.monotonic()
    res = terminate_process_tree(proc)
    elapsed = time.monotonic() - t0

    assert res["sigterm_sent"] is True, "SIGTERM must be attempted first"
    assert res["sigkill_sent"] is True, "SIGKILL must be escalated when SIGTERM times out"
    assert elapsed >= 2.0, "Wait timeout of 2.0s must be observed before SIGKILL"
    assert not is_pid_alive(pid), f"Process {pid} must be terminated by SIGKILL"
    log(f"VERIFIED: SIGTERM escalated to SIGKILL after {elapsed:.2f}s; process terminated cleanly!")


def test_4_multi_session_isolation():
    log("=" * 60)
    log("TEST 4: Multi-Meeting Session Process Group Isolation")
    log("=" * 60)

    # Spawn Meeting Session A
    proc_a = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True
    )
    pgid_a = os.getpgid(proc_a.pid)

    # Spawn Meeting Session B
    proc_b = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True
    )
    pgid_b = os.getpgid(proc_b.pid)

    log(f"Session A: PID={proc_a.pid}, PGID={pgid_a}")
    log(f"Session B: PID={proc_b.pid}, PGID={pgid_b}")

    assert pgid_a != pgid_b, "Session A and Session B must have different process groups"

    # Terminate Session A
    log("Terminating Session A...")
    terminate_process_tree(proc_a)
    time.sleep(0.3)

    assert not is_pid_alive(proc_a.pid), "Session A must be dead"
    assert is_pid_alive(proc_b.pid), "CRITICAL: Session B MUST REMAIN ALIVE!"
    assert proc_b.poll() is None, "Session B must still be actively executing"
    log("VERIFIED: Stopping Session A had ZERO effect on Session B!")

    # Terminate Session B
    log("Terminating Session B...")
    terminate_process_tree(proc_b)
    time.sleep(0.3)
    assert not is_pid_alive(proc_b.pid), "Session B must be dead"
    log("VERIFIED: Session B terminated cleanly on demand!")


if __name__ == "__main__":
    try:
        test_1_and_2_process_group_creation_and_descendant_cleanup()
        test_3_sigterm_and_sigkill_escalation()
        test_4_multi_session_isolation()
        log("=" * 60)
        log("ALL POSIX REAL LINUX PROCESS CLEANUP TESTS PASSED SUCCESSFULLY (100%)")
        log("=" * 60)
    except Exception as e:
        log(f"TEST FAILED WITH EXCEPTION: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
