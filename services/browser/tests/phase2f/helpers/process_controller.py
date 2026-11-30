"""
Process Controller for Phase 2F Synthetic Test Harness.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.
Hardened: Positive Test-Run Ownership & Individually Verified PID Termination.

Safety Guarantees:
1. Positive Test-Run Ownership: Every target PID must possess verified ProcessMetadata
   matching the active test_run_id.
2. Blanket Kill Prohibition: Commands matching /IM chrome.exe, killall, pkill are strictly forbidden.
3. Safe POSIX Termination: Avoids blind os.killpg(). Uses individually verified PID termination
   unless the process is explicitly verified as a dedicated session/process-group leader (pgid == pid).
4. Safe Windows Termination: Uses targeted taskkill /PID <pid> /F strictly on verified test PIDs.
5. Fail-Closed: Unverified processes are never signaled; raises ProcessOwnershipError.
"""

import os
import sys
import time
import uuid
import signal
import subprocess
from dataclasses import dataclass, field
from typing import Set, List, Optional, Dict, Any
from loguru import logger


class ProcessOwnershipError(PermissionError):
    """Raised when an operation targets a process not positively verified as test-owned."""
    pass


@dataclass
class ProcessMetadata:
    """Positive test-run ownership metadata required for process control."""
    pid: int
    test_run_id: str
    worker_id: Optional[str] = None
    generation: Optional[int] = None
    parent_pid: Optional[int] = None
    created_at: float = field(default_factory=time.time)
    is_child: bool = False
    is_session_leader: bool = False
    expected_cmdline_signature: Optional[str] = None


class ProcessController:
    """
    Manages process identification, child process discovery, and targeted termination.
    Guarantees fail-closed isolation: will NEVER terminate unverified or host processes.
    A command-line signature match alone CANNOT authorize process termination.
    """

    def __init__(self, test_run_id: Optional[str] = None):
        self.test_run_id: str = test_run_id or f"phase2f-{uuid.uuid4().hex[:8]}"
        self._registered_processes: Dict[int, ProcessMetadata] = {}
        self._termination_log: List[Dict[str, Any]] = []

    def register_worker_process(
        self,
        pid: int,
        worker_id: str,
        generation: int = 1,
        parent_pid: Optional[int] = None,
        is_session_leader: bool = False,
    ) -> ProcessMetadata:
        """
        Positively register a worker subprocess spawned by the test harness.
        Stores full test-run identity metadata.
        """
        if pid <= 0:
            raise ValueError(f"Invalid PID {pid}")

        meta = ProcessMetadata(
            pid=pid,
            test_run_id=self.test_run_id,
            worker_id=worker_id,
            generation=generation,
            parent_pid=parent_pid,
            is_child=False,
            is_session_leader=is_session_leader,
            expected_cmdline_signature="worker_server",
        )
        self._registered_processes[pid] = meta
        logger.debug(
            f"[ProcessController] Registered worker PID {pid} (worker_id={worker_id}, "
            f"gen={generation}, test_run_id={self.test_run_id})"
        )
        return meta

    def register_child_process(self, child_pid: int, parent_pid: int) -> ProcessMetadata:
        """
        Positively register a child process (e.g., Chromium instance)
        whose parent PID is already verified as an active worker of this test run.
        """
        if child_pid <= 0:
            raise ValueError(f"Invalid child PID {child_pid}")

        parent_meta = self._registered_processes.get(parent_pid)
        if not parent_meta or parent_meta.test_run_id != self.test_run_id:
            raise ProcessOwnershipError(
                f"[SECURITY] Cannot register child PID {child_pid}: "
                f"Parent PID {parent_pid} is not a verified worker of test run {self.test_run_id}."
            )

        meta = ProcessMetadata(
            pid=child_pid,
            test_run_id=self.test_run_id,
            worker_id=parent_meta.worker_id,
            generation=parent_meta.generation,
            parent_pid=parent_pid,
            is_child=True,
            is_session_leader=False,
            expected_cmdline_signature=None,
        )
        self._registered_processes[child_pid] = meta
        logger.debug(
            f"[ProcessController] Registered child PID {child_pid} under parent {parent_pid} "
            f"(test_run_id={self.test_run_id})"
        )
        return meta

    def unregister_process(self, pid: int) -> None:
        """Unregister a PID after verified exit."""
        self._registered_processes.pop(pid, None)

    def is_process_alive(self, pid: int) -> bool:
        """Check if process with PID is currently active."""
        if pid <= 0:
            return False
        if sys.platform == "win32":
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(0x1000, False, pid)
                if handle:
                    exit_code = ctypes.c_ulong()
                    kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                    kernel32.CloseHandle(handle)
                    STILL_ACTIVE = 259
                    return exit_code.value == STILL_ACTIVE
                return False
            except Exception:
                return False
        else:
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False

    def get_process_cmdline(self, pid: int) -> str:
        """Retrieve the commandline string of a given PID for supplementary verification."""
        if sys.platform == "win32":
            try:
                cmd = f'powershell.exe -NoProfile -Command "(Get-CimInstance Win32_Process -Filter \\"ProcessId = {pid}\\").CommandLine"'
                out = subprocess.check_output(cmd, shell=True, text=True, timeout=5).strip()
                return out
            except Exception:
                return ""
        else:
            try:
                with open(f"/proc/{pid}/cmdline", "r") as f:
                    return f.read().replace("\0", " ").strip()
            except Exception:
                return ""

    def verify_ownership(self, pid: int) -> bool:
        """
        Strict positive ownership verification.
        Command-line match alone CANNOT authorize termination.
        
        Requires:
        1. Explicit existence in self._registered_processes.
        2. Exact match of test_run_id.
        3. For child processes: verified parent PID belonging to this test run.
        4. Supplementary sanity check: command line must not contradict expected role.
        """
        meta = self._registered_processes.get(pid)
        if not meta:
            logger.debug(f"[ProcessController] PID {pid} is NOT in registered processes -> Ownership DENIED.")
            return False

        if meta.test_run_id != self.test_run_id:
            logger.warning(
                f"[ProcessController] PID {pid} test_run_id mismatch: "
                f"{meta.test_run_id} != {self.test_run_id} -> Ownership DENIED."
            )
            return False

        if meta.is_child:
            if not meta.parent_pid or meta.parent_pid not in self._registered_processes:
                logger.warning(f"[ProcessController] Child PID {pid} has invalid parent link -> Ownership DENIED.")
                return False

        # Supplementary sanity check: if an expected signature exists, verify cmdline doesn't contradict
        if meta.expected_cmdline_signature and self.is_process_alive(pid):
            cmdline = self.get_process_cmdline(pid)
            if cmdline and meta.expected_cmdline_signature not in cmdline:
                logger.warning(
                    f"[ProcessController] PID {pid} cmdline missing expected signature "
                    f"'{meta.expected_cmdline_signature}' -> Ownership DENIED."
                )
                return False

        return True

    def find_child_pids(self, parent_pid: int) -> List[int]:
        """
        Discover child processes (e.g. Chromium instances) for a verified parent PID.
        Automatically registers discovered children under this test run.
        """
        children: List[int] = []
        if parent_pid <= 0 or not self.verify_ownership(parent_pid):
            return children

        if sys.platform == "win32":
            try:
                cmd = f'powershell.exe -NoProfile -Command "(Get-CimInstance Win32_Process -Filter \\"ParentProcessId = {parent_pid}\\").ProcessId"'
                out = subprocess.check_output(cmd, shell=True, text=True, timeout=5).strip()
                for line in out.splitlines():
                    p = line.strip()
                    if p.isdigit():
                        c_pid = int(p)
                        children.append(c_pid)
                        self.register_child_process(child_pid=c_pid, parent_pid=parent_pid)
            except Exception as e:
                logger.debug(f"[ProcessController] Error finding children for PID {parent_pid}: {e}")
        else:
            try:
                out = subprocess.check_output(["pgrep", "-P", str(parent_pid)], text=True, timeout=5).strip()
                for line in out.splitlines():
                    p = line.strip()
                    if p.isdigit():
                        c_pid = int(p)
                        children.append(c_pid)
                        self.register_child_process(child_pid=c_pid, parent_pid=parent_pid)
            except Exception:
                pass

        return children

    def terminate_single_process(self, pid: int, timeout: float = 3.0) -> bool:
        """
        Safely terminate an INDIVIDUALLY VERIFIED process PID.
        Avoids blind process-group signaling.
        """
        if pid <= 0:
            return True

        if not self.verify_ownership(pid):
            raise ProcessOwnershipError(
                f"[SECURITY FAIL-CLOSED] PID {pid} is not verified as test-owned under test_run_id={self.test_run_id}. "
                f"Termination aborted. Blanket/unverified termination is prohibited."
            )

        start_time = time.time()
        logger.info(f"[ProcessController] Targeted termination of verified PID {pid} (test_run_id={self.test_run_id})...")

        if sys.platform == "win32":
            try:
                # Terminate single verified PID without blanket killing
                res = subprocess.run(
                    ["taskkill", "/PID", str(pid), "/F"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                logger.debug(f"[ProcessController] taskkill PID {pid}: exit={res.returncode}")
            except Exception as e:
                logger.warning(f"[ProcessController] taskkill error for PID {pid}: {e}")
        else:
            try:
                # POSIX individual PID termination (SIGTERM then SIGKILL)
                os.kill(pid, signal.SIGTERM)
                deadline = time.time() + min(timeout, 1.5)
                while time.time() < deadline:
                    if not self.is_process_alive(pid):
                        break
                    time.sleep(0.05)
                if self.is_process_alive(pid):
                    os.kill(pid, signal.SIGKILL)
            except OSError as e:
                logger.debug(f"[ProcessController] OS kill error for PID {pid}: {e}")

        # Wait for verified exit
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_process_alive(pid):
                self._termination_log.append({
                    "pid": pid,
                    "test_run_id": self.test_run_id,
                    "duration": time.time() - start_time,
                    "success": True,
                })
                self.unregister_process(pid)
                return True
            time.sleep(0.05)

        alive = self.is_process_alive(pid)
        self._termination_log.append({
            "pid": pid,
            "test_run_id": self.test_run_id,
            "duration": time.time() - start_time,
            "success": not alive,
        })
        return not alive

    def terminate_process_tree(self, parent_pid: int, timeout: float = 5.0) -> bool:
        """
        Safely terminate a parent process and all its verified children individually.
        Discovers child PIDs, registers each with verified parent link, and terminates
        each individually from leaves to root.
        """
        if parent_pid <= 0:
            return True

        if not self.verify_ownership(parent_pid):
            raise ProcessOwnershipError(
                f"[SECURITY FAIL-CLOSED] Parent PID {parent_pid} is not verified as test-owned. "
                f"Termination aborted."
            )

        # 1. Discover and register all child PIDs first
        child_pids = self.find_child_pids(parent_pid)

        # 2. Terminate children individually first
        for c_pid in child_pids:
            if self.is_process_alive(c_pid):
                self.terminate_single_process(c_pid, timeout=timeout / 2.0)

        # 3. Terminate parent PID individually
        success = self.terminate_single_process(parent_pid, timeout=timeout / 2.0)
        return success

    def assert_no_blanket_kills(self, command: str) -> None:
        """Audit safety assertion: verifies command does not contain blanket kill patterns."""
        forbidden = ["/IM chrome.exe", "/IM python.exe", "killall chrome", "killall python", "pkill -f chrome"]
        for pattern in forbidden:
            if pattern.lower() in command.lower():
                raise ValueError(f"[SAFETY VIOLATION] Blanket process termination forbidden: '{command}'")
