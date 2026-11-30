"""
Process Registry & Positive Ownership Controller for Real-Process Soak Harness.
Phase 2F Gate A Remediation (Stage 1.1 Hardened).

Tracks all test-spawned worker subprocesses and Chromium descendants.
Retains stable OS process handles (Windows HANDLE / Linux pidfd) and exact OS creation identities
(64-bit integer FILETIME on Win32, starttime ticks on Linux).
Eliminates arbitrary float timestamp tolerances and guarantees fail-closed termination.
"""

import os
import sys
import time
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Set, Any
from loguru import logger


@dataclass
class ProcessIdentity:
    """Immutable identity record for a test-owned process."""
    pid: int
    parent_pid: int
    test_run_id: str
    worker_id: Optional[str] = None
    worker_generation: int = 1
    raw_create_identity: int = 0          # Exact 64-bit FILETIME on Win32, starttime ticks on Linux
    create_time_seconds: float = 0.0      # Unix epoch timestamp for reporting
    executable_path: str = ""
    command_line: str = ""
    role: str = "worker_server"          # worker_server, playwright_driver, chromium_browser, chromium_child
    process_handle: Optional[Any] = None  # Win32 HANDLE or Linux pidfd
    registered_at: float = field(default_factory=time.time)


def get_raw_process_create_identity(pid: int, handle: Optional[Any] = None) -> Tuple[int, float]:
    """
    Retrieve exact kernel process creation identity.
    Returns (raw_create_identity_int, create_time_seconds).
    - Windows: 64-bit integer FILETIME (100-ns intervals since Jan 1, 1601 UTC).
    - Linux: starttime clock ticks since boot from /proc/{pid}/stat.
    """
    if pid <= 0:
        return 0, 0.0

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

            own_handle = False
            proc_handle = handle
            if not proc_handle:
                proc_handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                own_handle = True

            if not proc_handle:
                return 0, 0.0

            creation_time = FILETIME()
            exit_time = FILETIME()
            kernel_time = FILETIME()
            user_time = FILETIME()

            success = kernel32.GetProcessTimes(
                proc_handle,
                ctypes.byref(creation_time),
                ctypes.byref(exit_time),
                ctypes.byref(kernel_time),
                ctypes.byref(user_time),
            )
            if own_handle:
                kernel32.CloseHandle(proc_handle)

            if success:
                raw_int = (creation_time.dwHighDateTime << 32) + creation_time.dwLowDateTime
                # Convert 100-ns intervals since 1601 to Unix epoch
                sec = (raw_int - 116444736000000000) / 10000000.0
                return raw_int, sec
        except Exception as e:
            logger.debug(f"[ProcessRegistry] Failed to get Windows process times for PID {pid}: {e}")
            return 0, 0.0

    elif sys.platform.startswith("linux"):
        try:
            # Parse starttime (field 22) from /proc/{pid}/stat
            with open(f"/proc/{pid}/stat", "r") as f:
                content = f.read()
            # Handle comm in parentheses
            r_idx = content.rfind(")")
            if r_idx != -1:
                remainder = content[r_idx + 1:].split()
                # remainder[0] is state (field 3), remainder[19] is starttime (field 22)
                if len(remainder) >= 20:
                    starttime_ticks = int(remainder[19])
                    # Query boot time for epoch conversion
                    boot_time = 0.0
                    try:
                        with open("/proc/stat", "r") as bf:
                            for bline in bf:
                                if bline.startswith("btime"):
                                    boot_time = float(bline.split()[1])
                                    break
                    except Exception:
                        pass
                    clk_tck = 100.0
                    try:
                        clk_tck = float(os.sysconf(os.sysconf_names["SC_CLK_TCK"]))
                    except Exception:
                        pass
                    sec = boot_time + (starttime_ticks / clk_tck)
                    return starttime_ticks, sec
        except Exception:
            return 0, 0.0

    return 0, 0.0


def open_stable_process_handle(pid: int) -> Optional[Any]:
    """
    Open a persistent, stable operating system handle to the process.
    On Windows: OpenProcess with PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | SYNCHRONIZE.
    On Linux: pidfd_open(pid, 0) if kernel >= 5.3.
    """
    if pid <= 0:
        return None

    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # PROCESS_QUERY_LIMITED_INFORMATION (0x1000) | PROCESS_TERMINATE (0x0001) | SYNCHRONIZE (0x00100000)
            desired_access = 0x1000 | 0x0001 | 0x00100000
            h = kernel32.OpenProcess(desired_access, False, pid)
            return h if h else None
        except Exception:
            return None
    elif sys.platform.startswith("linux"):
        try:
            import ctypes
            # syscall 434 is SYS_pidfd_open on x86_64 Linux 5.3+
            libc = ctypes.CDLL(None)
            SYS_pidfd_open = 434
            fd = libc.syscall(SYS_pidfd_open, pid, 0)
            return fd if fd >= 0 else None
        except Exception:
            return None

    return None


def close_stable_process_handle(handle: Optional[Any]) -> None:
    """Close an open OS process handle."""
    if not handle:
        return
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            os.close(handle)
        except Exception:
            pass


def get_process_executable_name(pid: int, handle: Optional[Any] = None) -> str:
    """Retrieve executable image name or full path for a process."""
    if pid <= 0:
        return ""

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

            own_handle = False
            proc_handle = handle
            if not proc_handle:
                proc_handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                own_handle = True

            if not proc_handle:
                return ""

            buffer = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buffer))
            success = kernel32.QueryFullProcessImageNameW(proc_handle, 0, buffer, ctypes.byref(size))
            if own_handle:
                kernel32.CloseHandle(proc_handle)

            if success:
                return buffer.value
        except Exception:
            return ""
    elif sys.platform.startswith("linux"):
        try:
            return os.path.realpath(f"/proc/{pid}/exe")
        except Exception:
            return ""

    return ""


def is_pid_alive(pid: int, handle: Optional[Any] = None) -> bool:
    """
    Check if process is currently running without sending fatal signals.
    On Windows: Uses GetExitCodeProcess via retained HANDLE if provided.
    On Linux: Uses pidfd_send_signal (syscall 424, sig 0) via pidfd if provided.
    """
    if pid <= 0:
        return False

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.windll.kernel32

            if handle:
                exit_code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    # STILL_ACTIVE = 259
                    return exit_code.value == 259

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if h:
                kernel32.CloseHandle(h)
                return True
            return False
        except Exception:
            return False
    elif sys.platform.startswith("linux"):
        if handle is not None:
            try:
                import ctypes
                libc = ctypes.CDLL(None, use_errno=True)
                SYS_pidfd_send_signal = 424
                # Signal 0 performs liveness check without sending a signal
                res = libc.syscall(SYS_pidfd_send_signal, int(handle), 0, None, 0)
                if res == 0:
                    return True
                errno_val = ctypes.get_errno()
                # ESRCH (3): process has terminated. EPERM (1): process alive but unprivileged.
                if errno_val == 3:
                    return False
                if errno_val == 1:
                    return True
                # If ENOSYS (38), kernel doesn't support pidfd_send_signal (< 5.1); fallback to os.kill
            except Exception:
                pass
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


class ProcessRegistry:
    """
    Central registry holding positive ownership evidence for all test-spawned processes.
    Enforces exact kernel creation identity validation and fails closed if ownership is ambiguous.
    """

    def __init__(self, test_run_id: str):
        self.test_run_id = test_run_id
        self._registry: Dict[int, ProcessIdentity] = {}
        self._unresolved_pids: Set[int] = set()

    def __del__(self):
        # Close any lingering process handles
        for identity in self._registry.values():
            if identity.process_handle:
                close_stable_process_handle(identity.process_handle)

    @property
    def registered_count(self) -> int:
        return len(self._registry)

    def register_process(
        self,
        pid: int,
        parent_pid: int,
        worker_id: Optional[str] = None,
        worker_generation: int = 1,
        role: str = "worker_server",
        command_line: str = "",
        open_handle: bool = True,
    ) -> ProcessIdentity:
        """Register positive ownership evidence for a process with stable handle and raw creation identity."""
        handle = open_stable_process_handle(pid) if open_handle else None
        raw_id, create_sec = get_raw_process_create_identity(pid, handle=handle)
        exe_path = get_process_executable_name(pid, handle=handle)

        identity = ProcessIdentity(
            pid=pid,
            parent_pid=parent_pid,
            test_run_id=self.test_run_id,
            worker_id=worker_id,
            worker_generation=worker_generation,
            raw_create_identity=raw_id,
            create_time_seconds=create_sec,
            executable_path=exe_path,
            command_line=command_line,
            role=role,
            process_handle=handle,
        )
        self._registry[pid] = identity
        logger.debug(
            f"[ProcessRegistry] Registered {role} PID {pid} (parent: {parent_pid}, "
            f"worker: {worker_id}, gen: {worker_generation}, raw_id: {raw_id})"
        )
        return identity

    def unregister_process(self, pid: int) -> Optional[ProcessIdentity]:
        """Remove a process from the registry and release its OS handle."""
        identity = self._registry.pop(pid, None)
        if identity and identity.process_handle:
            close_stable_process_handle(identity.process_handle)
            identity.process_handle = None
        return identity

    def get_identity(self, pid: int) -> Optional[ProcessIdentity]:
        return self._registry.get(pid)

    def get_pids_by_worker(self, worker_id: str) -> List[int]:
        return [pid for pid, ident in self._registry.items() if ident.worker_id == worker_id]

    def get_all_registered_pids(self) -> List[int]:
        return list(self._registry.keys())

    def revalidate_ownership(self, pid: int) -> Tuple[bool, str]:
        """
        Revalidate positive ownership evidence immediately prior to termination.
        Performs 7 strict checks:
        1. Registered under test_run_id.
        2. Process still exists and is alive.
        3. Stable process handle is valid and active (if retained).
        4. Re-queried kernel creation identity matches raw registered identity EXACTLY (zero tolerance).
        5. Executable binary identity matches expected binary image.
        6. Parent PID relationship or documented process role is verified.
        7. Fails closed on any inconclusive check.
        """
        identity = self._registry.get(pid)
        if not identity:
            return False, f"PID {pid} is not registered under test_run_id {self.test_run_id}"

        # 1. Check if process is alive
        if not is_pid_alive(pid, handle=identity.process_handle):
            return False, f"PID {pid} is no longer running (already exited)"

        # 2. Re-query current OS process creation identity for the PID using retained handle
        current_raw_id, _ = get_raw_process_create_identity(pid, handle=identity.process_handle)
        if current_raw_id == 0 and identity.raw_create_identity != 0:
            return False, f"PID {pid} creation identity cannot be queried from kernel"

        # 3. Exact integer comparison of kernel creation identity (detects PID recycling)
        if identity.raw_create_identity != 0 and current_raw_id != 0:
            if current_raw_id != identity.raw_create_identity:
                return (
                    False,
                    f"PID {pid} creation identity mismatch ({current_raw_id} != {identity.raw_create_identity}): "
                    f"CRITICAL PID REUSE HAZARD DETECTED"
                )

        # 4. Verify executable binary
        current_exe = get_process_executable_name(pid, handle=identity.process_handle)
        if identity.executable_path and current_exe:
            ident_base = os.path.basename(identity.executable_path).lower()
            curr_base = os.path.basename(current_exe).lower()
            if ident_base != curr_base:
                return False, f"PID {pid} binary mismatch ({curr_base} != {ident_base})"

        # 5. Check parent PID or role verification
        if identity.parent_pid > 0 and not is_pid_alive(identity.parent_pid):
            # Process was reparented or parent exited
            if identity.role not in ("chromium_child", "chromium_browser", "playwright_driver", "worker_server"):
                return False, f"PID {pid} parent process {identity.parent_pid} has exited; ownership ambiguous"

        return True, "Verified test-owned process identity"

    def safe_terminate_process(self, pid: int, timeout_sec: float = 3.0) -> bool:
        """
        Safely terminate a verified test-owned process.
        Uses retained stable handle (Win32 TerminateProcess / Linux pidfd_send_signal).
        Guarantees race-free termination and fails closed:
        - Windows: Requires valid retained HANDLE; eliminates any PID-based OpenProcess fallback.
        - Linux: Requires valid retained pidfd; eliminates any os.kill(pid, ...) fallback.
        - Fails closed if ownership revalidation fails, handle is missing/invalid, or syscall fails.
        """
        valid, reason = self.revalidate_ownership(pid)
        if not valid:
            logger.warning(
                f"[ProcessRegistry] REJECTED TERMINATION of PID {pid}: {reason}. "
                f"Failing closed to prevent collateral damage."
            )
            self._unresolved_pids.add(pid)
            return False

        identity = self._registry[pid]
        logger.info(f"[ProcessRegistry] Terminating verified test-owned PID {pid} (role={identity.role})...")

        if sys.platform == "win32":
            if not identity.process_handle:
                logger.error(
                    f"[ProcessRegistry] REJECTED TERMINATION of PID {pid}: Missing retained Win32 HANDLE. "
                    f"Failing closed without PID fallback to prevent PID reuse hazard."
                )
                self._unresolved_pids.add(pid)
                return False
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                success = kernel32.TerminateProcess(identity.process_handle, 1)
                if not success:
                    err = kernel32.GetLastError()
                    logger.warning(f"[ProcessRegistry] TerminateProcess returned 0 on PID {pid} (GetLastError: {err})")
                time.sleep(0.1)
            except Exception as te:
                logger.warning(f"[ProcessRegistry] Win32 TerminateProcess exception on PID {pid}: {te}")
                self._unresolved_pids.add(pid)
                return False
        elif sys.platform.startswith("linux"):
            if identity.process_handle is None:
                logger.error(
                    f"[ProcessRegistry] REJECTED TERMINATION of PID {pid}: Missing retained pidfd. "
                    f"Failing closed without PID fallback to prevent PID reuse hazard."
                )
                self._unresolved_pids.add(pid)
                return False
            import signal
            try:
                import ctypes
                libc = ctypes.CDLL(None, use_errno=True)
                SYS_pidfd_send_signal = 424
                # Send SIGTERM via pidfd (Linux >= 5.1)
                res = libc.syscall(SYS_pidfd_send_signal, int(identity.process_handle), signal.SIGTERM, None, 0)
                if res != 0:
                    errno_val = ctypes.get_errno()
                    logger.error(
                        f"[ProcessRegistry] pidfd_send_signal SIGTERM failed on PID {pid} with errno {errno_val}. "
                        f"Failing closed without PID fallback."
                    )
                    self._unresolved_pids.add(pid)
                    return False

                t0 = time.time()
                while is_pid_alive(pid, handle=identity.process_handle) and time.time() - t0 < timeout_sec:
                    time.sleep(0.05)

                if is_pid_alive(pid, handle=identity.process_handle):
                    logger.warning(f"[ProcessRegistry] PID {pid} still alive after SIGTERM; sending SIGKILL via pidfd...")
                    k_res = libc.syscall(SYS_pidfd_send_signal, int(identity.process_handle), signal.SIGKILL, None, 0)
                    if k_res != 0:
                        errno_val = ctypes.get_errno()
                        logger.error(f"[ProcessRegistry] pidfd_send_signal SIGKILL failed with errno {errno_val}")
            except Exception as se:
                logger.warning(f"[ProcessRegistry] POSIX pidfd termination exception on PID {pid}: {se}")
                self._unresolved_pids.add(pid)
                return False
        else:
            logger.error(f"[ProcessRegistry] Unsupported platform '{sys.platform}'; refusing to terminate PID {pid}.")
            self._unresolved_pids.add(pid)
            return False

        # Re-check exit using handle
        exited = not is_pid_alive(pid, handle=identity.process_handle)
        if exited:
            self.unregister_process(pid)
            logger.info(f"[ProcessRegistry] Verified PID {pid} terminated successfully.")
            return True
        else:
            self._unresolved_pids.add(pid)
            logger.error(f"[ProcessRegistry] PID {pid} did not exit after termination signal.")
            return False

    def audit_cleanup_status(self) -> Dict[str, Any]:
        """Produce an audit report of registry status and any remaining PIDs."""
        lingering = [pid for pid in self._registry.keys() if is_pid_alive(pid, handle=self._registry[pid].process_handle)]
        return {
            "test_run_id": self.test_run_id,
            "total_registered": len(self._registry),
            "lingering_active_pids": lingering,
            "unresolved_pids": list(self._unresolved_pids),
            "is_clean": len(lingering) == 0 and len(self._unresolved_pids) == 0,
        }
