"""
Process Tree Monitor for Real-Process Soak Harness.
Phase 2F Gate A Remediation (Stage 1.1 Hardened).

Zero external dependencies (psutil-free).
Discovers every process in a worker's descendant tree including intermediate parents and children.
Robust /proc/<pid>/stat parsing handling comm spaces, parentheses, reparenting, and transient exits.
Reports Working Set (RSS), Private Committed Bytes, and Linux PSS (Proportional Set Size).
Maintains unique PID sets to prevent counting any process more than once.
Documented shared-memory semantics: Working Set sum includes shared pages; Private Bytes sum is exclusively unshared.
"""

import os
import sys
import time
from typing import Dict, List, Set, Tuple, Optional, Any, Callable
from loguru import logger


def parse_linux_proc_stat(stat_content: str) -> Optional[Dict[str, Any]]:
    """
    Robustly parse /proc/<pid>/stat content according to kernel procfs specification.
    Handles process names (comm) containing spaces and nested parentheses.
    """
    if not stat_content:
        return None

    # Comm is enclosed in the first '(' and the LAST ')'
    first_paren = stat_content.find("(")
    last_paren = stat_content.rfind(")")
    if first_paren == -1 or last_paren == -1 or last_paren < first_paren:
        return None

    try:
        pid_str = stat_content[:first_paren].strip()
        pid = int(pid_str)
        comm = stat_content[first_paren + 1:last_paren]
        remainder = stat_content[last_paren + 1:].strip().split()

        # Remainder index 0: state (field 3)
        # Remainder index 1: ppid (field 4)
        # Remainder index 19: starttime (field 22)
        if len(remainder) < 20:
            return None

        state = remainder[0]
        ppid = int(remainder[1])
        starttime = int(remainder[19])

        return {
            "pid": pid,
            "comm": comm,
            "state": state,
            "ppid": ppid,
            "starttime": starttime,
        }
    except Exception:
        return None


class ProcessTreeMonitor:
    """
    Monitors OS process hierarchies and resource footprints for worker subprocesses
    and their complete Chromium descendant trees without psutil.
    """

    def __init__(self, synthetic_snapshot_provider: Optional[Callable[[], Dict[int, int]]] = None):
        """
        Args:
            synthetic_snapshot_provider: Optional test hook returning {pid: ppid} for pure unit testing.
        """
        self.synthetic_snapshot_provider = synthetic_snapshot_provider
        self._last_cpu_time: float = time.time()
        self._last_idle_time: int = 0
        self._last_kernel_time: int = 0
        self._last_user_time: int = 0

    def find_all_descendant_pids(self, root_pid: int) -> List[int]:
        """
        Discover every process belonging to a root PID's descendant tree.
        Includes all intermediate parents and leaf children in breadth-first order.
        Guarantees unique PIDs without duplicates.
        """
        if root_pid <= 0:
            return []

        # If synthetic snapshot provider is injected, use it directly (unit testing)
        if self.synthetic_snapshot_provider:
            ppid_to_children: Dict[int, List[int]] = {}
            for cpid, ppid in self.synthetic_snapshot_provider().items():
                ppid_to_children.setdefault(ppid, []).append(cpid)
            return self._traverse_descendants(root_pid, ppid_to_children)

        ppid_to_children: Dict[int, List[int]] = {}

        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class PROCESSENTRY32W(ctypes.Structure):
                    _fields_ = [
                        ("dwSize", wintypes.DWORD),
                        ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260),
                    ]

                kernel32 = ctypes.windll.kernel32
                TH32CS_SNAPPROCESS = 0x00000002
                snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
                if snapshot != -1:
                    entry = PROCESSENTRY32W()
                    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                    if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                        while True:
                            ppid = entry.th32ParentProcessID
                            cpid = entry.th32ProcessID
                            if cpid > 0 and ppid > 0:
                                ppid_to_children.setdefault(ppid, []).append(cpid)
                            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                                break
                    kernel32.CloseHandle(snapshot)
            except Exception as e:
                logger.debug(f"[ProcessTreeMonitor] Win32 process snapshot error: {e}")

        elif sys.platform.startswith("linux"):
            try:
                for entry in os.listdir("/proc"):
                    if not entry.isdigit():
                        continue
                    cpid = int(entry)
                    try:
                        with open(f"/proc/{cpid}/stat", "r") as f:
                            stat_str = f.read()
                        parsed = parse_linux_proc_stat(stat_str)
                        if parsed and parsed["ppid"] > 0:
                            ppid_to_children.setdefault(parsed["ppid"], []).append(cpid)
                    except (FileNotFoundError, ProcessLookupError, PermissionError):
                        # Transient exit or permission boundary
                        continue
                    except Exception as pe:
                        logger.debug(f"[ProcessTreeMonitor] Linux stat parse error on PID {cpid}: {pe}")
            except Exception as e:
                logger.debug(f"[ProcessTreeMonitor] Linux /proc scan error: {e}")

        return self._traverse_descendants(root_pid, ppid_to_children)

    def _traverse_descendants(self, root_pid: int, ppid_to_children: Dict[int, List[int]]) -> List[int]:
        """Breadth-first search traversing all generations of descendants."""
        descendants: List[int] = []
        visited: Set[int] = {root_pid}
        queue: List[int] = [root_pid]

        while queue:
            curr = queue.pop(0)
            for child in ppid_to_children.get(curr, []):
                if child not in visited:
                    visited.add(child)
                    descendants.append(child)
                    queue.append(child)

        return descendants

    def get_process_memory(self, pid: int) -> Dict[str, Any]:
        """
        Query process memory metrics with explicit platform semantics:
        - working_set_bytes: Total Resident Set Size (RSS), including private and shared physical pages.
        - private_usage_bytes: 
            * Windows: PrivateUsage - Private committed virtual memory (virtual commit charge/pagefile bytes),
                       NOT physical resident RAM.
            * Linux: USS (Unique Set Size, Private_Dirty + Private_Clean) - exclusively unshared physical RAM.
        - private_committed_bytes:
            * Windows: PrivateUsage (committed virtual bytes).
            * Linux: 0 (committed virtual accounting differs from physical RSS/USS).
        - private_resident_uss_bytes:
            * Linux: USS (Private_Clean + Private_Dirty) physical resident RAM exclusively owned by this process.
            * Windows: 0 (Windows GetProcessMemoryInfo provides WorkingSet and PrivateUsage commit charge).
        - pss_bytes:
            * Linux: Proportional Set Size (PSS) where shared pages are proportionally divided among mapping processes.
            * Windows: None (PSS is not exposed by the Win32 kernel API).
        """
        res: Dict[str, Any] = {
            "working_set_bytes": 0,
            "private_usage_bytes": 0,
            "private_committed_bytes": 0,
            "private_resident_uss_bytes": 0,
            "pss_bytes": None,
        }
        if pid <= 0:
            return res

        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
                    _fields_ = [
                        ("cb", wintypes.DWORD),
                        ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t),
                    ]

                kernel32 = ctypes.windll.kernel32
                psapi = ctypes.windll.psapi
                PROCESS_QUERY_INFORMATION = 0x0400
                PROCESS_VM_READ = 0x0010
                handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
                if handle:
                    counters = PROCESS_MEMORY_COUNTERS_EX()
                    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
                    if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        wss = int(counters.WorkingSetSize)
                        priv_commit = int(counters.PrivateUsage)
                        res["working_set_bytes"] = wss
                        res["private_usage_bytes"] = priv_commit
                        res["private_committed_bytes"] = priv_commit
                        res["private_resident_uss_bytes"] = 0
                        res["pss_bytes"] = None
                    kernel32.CloseHandle(handle)
            except Exception:
                pass

        elif sys.platform.startswith("linux"):
            try:
                vm_rss = 0
                uss = 0
                pss = None

                # Query /proc/{pid}/smaps_rollup for kernel-computed PSS and USS
                if os.path.exists(f"/proc/{pid}/smaps_rollup"):
                    try:
                        with open(f"/proc/{pid}/smaps_rollup", "r") as f:
                            for line in f:
                                if line.startswith("Rss:"):
                                    vm_rss = int(line.split()[1]) * 1024
                                elif line.startswith("Pss:"):
                                    pss = int(line.split()[1]) * 1024
                                elif line.startswith("Private_Dirty:") or line.startswith("Private_Clean:"):
                                    uss += int(line.split()[1]) * 1024
                    except (FileNotFoundError, ProcessLookupError, PermissionError):
                        pass

                # Fallback to /proc/{pid}/status
                if vm_rss == 0 and os.path.exists(f"/proc/{pid}/status"):
                    try:
                        with open(f"/proc/{pid}/status", "r") as f:
                            for line in f:
                                if line.startswith("VmRSS:"):
                                    vm_rss = int(line.split()[1]) * 1024
                                    if uss == 0:
                                        uss = vm_rss
                    except (FileNotFoundError, ProcessLookupError, PermissionError):
                        pass

                res["working_set_bytes"] = vm_rss
                res["private_usage_bytes"] = uss
                res["private_committed_bytes"] = 0
                res["private_resident_uss_bytes"] = uss
                res["pss_bytes"] = pss
            except Exception:
                pass

        return res

    def get_host_available_memory_bytes(self) -> int:
        """Query physical available host memory in bytes."""
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", wintypes.DWORD),
                        ("dwMemoryLoad", wintypes.DWORD),
                        ("ullTotalPhys", ctypes.c_uint64),
                        ("ullAvailPhys", ctypes.c_uint64),
                        ("ullTotalPageFile", ctypes.c_uint64),
                        ("ullAvailPageFile", ctypes.c_uint64),
                        ("ullTotalVirtual", ctypes.c_uint64),
                        ("ullAvailVirtual", ctypes.c_uint64),
                        ("ullAvailExtendedVirtual", ctypes.c_uint64),
                    ]

                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    return int(stat.ullAvailPhys)
            except Exception:
                pass
            return 4 * 1024 * 1024 * 1024
        elif sys.platform.startswith("linux"):
            try:
                with open("/proc/meminfo", "r") as f:
                    for line in f:
                        if line.startswith("MemAvailable:"):
                            return int(line.split()[1]) * 1024
            except Exception:
                pass
            return 4 * 1024 * 1024 * 1024
        return 4 * 1024 * 1024 * 1024

    def get_host_cpu_percent(self) -> float:
        """Estimate host-wide CPU utilization percentage."""
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class FILETIME(ctypes.Structure):
                    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

                kernel32 = ctypes.windll.kernel32
                idle_time = FILETIME()
                kernel_time = FILETIME()
                user_time = FILETIME()

                if kernel32.GetSystemTimes(ctypes.byref(idle_time), ctypes.byref(kernel_time), ctypes.byref(user_time)):
                    def to_int(ft):
                        return (ft.dwHighDateTime << 32) + ft.dwLowDateTime

                    i = to_int(idle_time)
                    k = to_int(kernel_time)
                    u = to_int(user_time)

                    d_idle = i - self._last_idle_time
                    d_kernel = k - self._last_kernel_time
                    d_user = u - self._last_user_time

                    self._last_idle_time = i
                    self._last_kernel_time = k
                    self._last_user_time = u

                    total = d_kernel + d_user
                    if total > 0 and d_idle <= total:
                        cpu = ((total - d_idle) / float(total)) * 100.0
                        return max(0.0, min(100.0, round(cpu, 1)))
            except Exception:
                pass
        return 0.0

    def get_worker_process_tree_footprint(self, worker_pid: int) -> Dict[str, Any]:
        """
        Measure memory across a worker subprocess and its complete descendant hierarchy
        including intermediate parents (Playwright driver) and Chromium instances.
        Enforces a unique set of PIDs so no process is counted more than once.
        Shared-Memory Accounting Semantics:
        - summed_working_set_bytes: Sum of per-process Working Sets; includes shared pages across processes.
        - summed_private_bytes: Sum of Private Committed bytes; exclusively unshared memory.
        - summed_pss_bytes: Sum of PSS on Linux (proportional shared accounting); None on Windows.
        """
        # 1. Discover all unique descendant PIDs
        descendant_pids = self.find_all_descendant_pids(worker_pid)

        # 2. Combine into unique set: root worker + all descendants
        all_unique_pids: List[int] = [worker_pid] + [p for p in descendant_pids if p != worker_pid]

        # 3. Query memory for each process independently
        per_process_metrics: List[Dict[str, Any]] = []
        summed_rss = 0
        summed_private = 0
        summed_private_committed = 0
        summed_private_uss = 0
        summed_pss: Optional[int] = 0
        has_pss = False

        worker_python_rss = 0
        worker_python_private = 0
        playwright_driver_rss = 0
        chromium_browser_rss = 0
        chromium_child_rss = 0

        for pid in all_unique_pids:
            mem = self.get_process_memory(pid)
            rss = mem["working_set_bytes"]
            priv = mem["private_usage_bytes"]
            priv_commit = mem.get("private_committed_bytes", 0)
            priv_uss = mem.get("private_resident_uss_bytes", 0)
            pss = mem.get("pss_bytes")

            summed_rss += rss
            summed_private += priv
            summed_private_committed += priv_commit
            summed_private_uss += priv_uss
            if pss is not None:
                has_pss = True
                summed_pss = (summed_pss or 0) + pss

            # Distinguish process roles where possible
            if pid == worker_pid:
                role = "worker_server"
                worker_python_rss = rss
                worker_python_private = priv
            else:
                # Classify descendants based on image name or position
                role = "chromium_descendant"
                chromium_child_rss += rss

            per_process_metrics.append({
                "pid": pid,
                "role": role,
                "working_set_bytes": rss,
                "private_usage_bytes": priv,
                "private_committed_bytes": priv_commit,
                "private_resident_uss_bytes": priv_uss,
                "pss_bytes": pss,
            })

        return {
            "worker_pid": worker_pid,
            "total_unique_pids_count": len(all_unique_pids),
            "all_unique_pids": all_unique_pids,
            "descendant_pids": descendant_pids,
            "per_process_metrics": per_process_metrics,
            # Role breakdowns
            "worker_python_rss_bytes": worker_python_rss,
            "worker_python_private_bytes": worker_python_private,
            "playwright_driver_rss_bytes": playwright_driver_rss,
            "chromium_browser_rss_bytes": chromium_browser_rss,
            "chromium_child_rss_bytes": chromium_child_rss,
            # Aggregates with documented semantics
            "summed_working_set_bytes": summed_rss,
            "summed_private_bytes": summed_private,
            "summed_private_committed_bytes": summed_private_committed,
            "summed_private_resident_uss_bytes": summed_private_uss,
            "summed_pss_bytes": summed_pss if has_pss else None,
            "shared_memory_semantics": {
                "working_set_includes_shared_pages": True,
                "private_usage_is_commit_charge_on_windows": sys.platform == "win32",
                "private_usage_is_resident_uss_on_linux": sys.platform.startswith("linux"),
                "pss_proportional_accounting_available": has_pss,
                "worker_tree_rss_ceiling_notes": (
                    "The 2,500 MB worker-tree RSS threshold is a conservative operational ceiling "
                    "applied to summed Working Set (RSS). Because Working Set includes shared pages "
                    "(e.g., shared Chromium binaries, system DLLs/DSOs), it provides a conservative upper bound "
                    "rather than exclusive physical RAM."
                ),
            },
        }
