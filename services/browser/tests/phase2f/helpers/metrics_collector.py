"""
Metrics Collector for Phase 2F Synthetic Test Harness.
Standardized in PHASE_2F_FINAL_EXECUTABILITY_AND_CONSISTENCY_AUDIT.md.

Collects resource consumption, latency distributions, and lifecycle telemetry.
Enforces strict decoupling of provisional thresholds from mandatory test assertions.
"""

import os
import sys
import time
import json
import math
from typing import Dict, List, Any, Optional
from loguru import logger


class MetricsCollector:
    """
    Collects performance, memory, latency, and lifecycle metrics across test executions.
    Distinguishes worker Python RSS from Chromium process-tree RSS and private committed memory.
    """

    def __init__(self, test_id: str = "phase2f"):
        self.test_id = test_id
        self.samples: List[Dict[str, Any]] = []
        self.latencies: List[Dict[str, Any]] = []  # type: "warm"|"cold", duration, timestamp
        self.provisional_alerts: List[Dict[str, Any]] = []
        self.start_time: float = time.time()

        # Classification Taxonomy Reference
        self.threshold_taxonomy = {
            "CONFIGURED": {
                "min_workers": 2,
                "max_workers": 5,
                "max_sessions_per_worker": 2,
                "max_active_sessions": 10,
                "queue_capacity": 5,
                "queue_timeout_seconds": 30.0,
                "supervisor_interval_seconds": 5.0,
                "worker_recycling_threshold": 10,
            },
            "PROVISIONAL": {
                "per_worker_alert_mb": 800.0,
                "per_worker_drain_mb": 1200.0,
                "system_ram_floor_gb": 2.0,
                "max_memory_growth_rate_mb_per_min": 5.0,
                "p95_warm_allocation_latency_sec": 4.0,
                "p95_cold_allocation_latency_sec": 7.5,
            },
        }

    def get_process_memory_breakdown(self, pid: int) -> Dict[str, int]:
        """
        Query process memory with zero external dependencies.
        Returns dict with:
        - working_set_bytes (RSS)
        - private_usage_bytes (Windows PrivateUsage or Linux USS/Private Dirty)
        """
        result = {"working_set_bytes": 0, "private_usage_bytes": 0}
        if pid <= 0:
            return result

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
                        result["working_set_bytes"] = int(counters.WorkingSetSize)
                        result["private_usage_bytes"] = int(counters.PrivateUsage)
                    kernel32.CloseHandle(handle)
            except Exception as e:
                logger.debug(f"[MetricsCollector] Win32 memory query error for PID {pid}: {e}")
        elif sys.platform.startswith("linux"):
            try:
                # Query /proc/{pid}/status and /proc/{pid}/smaps_rollup
                vm_rss = 0
                uss = 0
                if os.path.exists(f"/proc/{pid}/smaps_rollup"):
                    with open(f"/proc/{pid}/smaps_rollup", "r") as f:
                        for line in f:
                            if line.startswith("Rss:"):
                                vm_rss = int(line.split()[1]) * 1024
                            elif line.startswith("Private_Dirty:") or line.startswith("Private_Clean:"):
                                uss += int(line.split()[1]) * 1024
                elif os.path.exists(f"/proc/{pid}/status"):
                    with open(f"/proc/{pid}/status", "r") as f:
                        for line in f:
                            if line.startswith("VmRSS:"):
                                vm_rss = int(line.split()[1]) * 1024
                                uss = vm_rss
                result["working_set_bytes"] = vm_rss
                result["private_usage_bytes"] = uss
            except Exception as e:
                logger.debug(f"[MetricsCollector] Linux memory query error for PID {pid}: {e}")

        return result

    def get_host_available_memory_bytes(self) -> int:
        """Query host available memory without psutil."""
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
            return 4 * 1024 * 1024 * 1024  # Fallback default
        else:
            try:
                with open("/proc/meminfo", "r") as f:
                    for line in f:
                        if line.startswith("MemAvailable:"):
                            return int(line.split()[1]) * 1024
            except Exception:
                pass
            return 4 * 1024 * 1024 * 1024

    def record_latency(self, latency_type: str, duration: float, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Record an allocation latency observation (warm vs cold)."""
        entry = {
            "type": latency_type,
            "duration": duration,
            "timestamp": time.time(),
            "metadata": metadata or {},
        }
        self.latencies.append(entry)

        # Check provisional threshold without failing test
        if latency_type == "warm" and duration > self.threshold_taxonomy["PROVISIONAL"]["p95_warm_allocation_latency_sec"]:
            self.provisional_alerts.append({
                "type": "PROVISIONAL_LATENCY_ALERT",
                "message": f"Warm allocation took {duration:.2f}s > 4.0s provisional threshold",
                "timestamp": time.time(),
            })
        elif latency_type == "cold" and duration > self.threshold_taxonomy["PROVISIONAL"]["p95_cold_allocation_latency_sec"]:
            self.provisional_alerts.append({
                "type": "PROVISIONAL_LATENCY_ALERT",
                "message": f"Cold allocation took {duration:.2f}s > 7.5s provisional threshold",
                "timestamp": time.time(),
            })

    def capture_snapshot(self, browser_manager: Any, proc_controller: Optional[Any] = None) -> Dict[str, Any]:
        """Capture a point-in-time telemetry snapshot of the BrowserManager pool."""
        timestamp = time.time()
        elapsed = timestamp - self.start_time

        pool_status = browser_manager.get_pool_status() if hasattr(browser_manager, "get_pool_status") else {}
        workers_data = pool_status.get("workers", [])

        total_worker_rss = 0
        total_worker_private = 0
        total_chromium_rss = 0
        worker_snapshots = []

        for w in workers_data:
            w_pid = w.get("pid", 0) or 0
            w_mem = self.get_process_memory_breakdown(w_pid)
            # Fallback to reported memory_rss_bytes if OS process query returns 0 (e.g. synthetic/mock worker)
            reported_rss = w.get("memory_rss_bytes", 0) or 0
            if w_mem["working_set_bytes"] == 0 and reported_rss > 0:
                w_mem["working_set_bytes"] = reported_rss
            total_worker_rss += w_mem["working_set_bytes"]
            total_worker_private += w_mem["private_usage_bytes"]

            # Chromium child processes
            chrom_pids = proc_controller.find_child_pids(w_pid) if (proc_controller and w_pid > 0) else []
            chrom_rss = sum(self.get_process_memory_breakdown(c_pid)["working_set_bytes"] for c_pid in chrom_pids)
            total_chromium_rss += chrom_rss

            w_snap = {
                "worker_id": w.get("worker_id"),
                "generation": w.get("generation"),
                "state": w.get("state"),
                "pid": w_pid,
                "active_sessions": w.get("active_sessions", 0),
                "reserved_sessions": w.get("reserved_sessions", 0),
                "python_rss_mb": round(w_mem["working_set_bytes"] / (1024 * 1024), 2),
                "python_private_mb": round(w_mem["private_usage_bytes"] / (1024 * 1024), 2),
                "chromium_rss_mb": round(chrom_rss / (1024 * 1024), 2),
                "chromium_child_pids": chrom_pids,
            }
            worker_snapshots.append(w_snap)

            # Check provisional memory threshold alert
            worker_total_mb = (w_mem["working_set_bytes"] + chrom_rss) / (1024 * 1024)
            if worker_total_mb > self.threshold_taxonomy["PROVISIONAL"]["per_worker_alert_mb"]:
                self.provisional_alerts.append({
                    "type": "PROVISIONAL_MEMORY_ALERT",
                    "worker_id": w.get("worker_id"),
                    "observed_mb": worker_total_mb,
                    "threshold_mb": self.threshold_taxonomy["PROVISIONAL"]["per_worker_alert_mb"],
                    "timestamp": timestamp,
                })

        snapshot = {
            "timestamp": timestamp,
            "elapsed_seconds": round(elapsed, 2),
            "manager_state": getattr(browser_manager, "state", None),
            "active_sessions": pool_status.get("active_sessions", 0),
            "reserved_sessions": pool_status.get("reserved_sessions", 0),
            "queue_depth": pool_status.get("queue_depth", 0),
            "total_workers": pool_status.get("total_workers", 0),
            "total_worker_python_rss_mb": round(total_worker_rss / (1024 * 1024), 2),
            "total_worker_python_private_mb": round(total_worker_private / (1024 * 1024), 2),
            "total_chromium_rss_mb": round(total_chromium_rss / (1024 * 1024), 2),
            "host_available_memory_mb": round(self.get_host_available_memory_bytes() / (1024 * 1024), 2),
            "workers": worker_snapshots,
        }
        self.samples.append(snapshot)
        return snapshot

    def compute_percentiles(self, values: List[float]) -> Dict[str, float]:
        """Compute p50, p95, p99, mean, min, max for a list of floats."""
        if not values:
            return {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "min": 0.0, "max": 0.0}
        s = sorted(values)
        n = len(s)
        mean = sum(s) / n

        def get_p(p: float) -> float:
            idx = int(math.ceil(p * n) - 1)
            idx = max(0, min(n - 1, idx))
            return s[idx]

        return {
            "count": n,
            "mean": round(mean, 3),
            "p50": round(get_p(0.50), 3),
            "p95": round(get_p(0.95), 3),
            "p99": round(get_p(0.99), 3),
            "min": round(s[0], 3),
            "max": round(s[-1], 3),
        }

    def generate_summary(self) -> Dict[str, Any]:
        """Compute overall summary and statistics from captured samples and latencies."""
        warm_latencies = [l["duration"] for l in self.latencies if l["type"] == "warm"]
        cold_latencies = [l["duration"] for l in self.latencies if l["type"] == "cold"]

        worker_rss_series = [s["total_worker_python_rss_mb"] for s in self.samples]
        chrom_rss_series = [s["total_chromium_rss_mb"] for s in self.samples]

        # Calculate memory slope (MB/min) if multiple samples
        mem_slope = 0.0
        if len(self.samples) >= 2:
            dt_min = (self.samples[-1]["timestamp"] - self.samples[0]["timestamp"]) / 60.0
            if dt_min > 0:
                d_mem = (self.samples[-1]["total_worker_python_rss_mb"] + self.samples[-1]["total_chromium_rss_mb"]) - \
                        (self.samples[0]["total_worker_python_rss_mb"] + self.samples[0]["total_chromium_rss_mb"])
                mem_slope = round(d_mem / dt_min, 2)

        return {
            "test_id": self.test_id,
            "duration_seconds": round(time.time() - self.start_time, 2),
            "sample_count": len(self.samples),
            "warm_latency_stats": self.compute_percentiles(warm_latencies),
            "cold_latency_stats": self.compute_percentiles(cold_latencies),
            "memory_growth_slope_mb_per_min": mem_slope,
            "peak_worker_python_rss_mb": max(worker_rss_series) if worker_rss_series else 0.0,
            "peak_chromium_rss_mb": max(chrom_rss_series) if chrom_rss_series else 0.0,
            "provisional_alerts_count": len(self.provisional_alerts),
            "provisional_alerts": self.provisional_alerts,
        }

    def save_json_report(self, filepath: str) -> None:
        """Export raw samples and summary to JSON."""
        os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
        data = {
            "summary": self.generate_summary(),
            "samples": self.samples,
            "latencies": self.latencies,
            "provisional_alerts": self.provisional_alerts,
        }
        with open(filepath, "w") as f:
            json.dump(data, f, indent=2)
        logger.info(f"[MetricsCollector] Saved metrics JSON to {filepath}")
