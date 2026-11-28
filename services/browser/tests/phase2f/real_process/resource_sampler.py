"""
Resource Sampler & Telemetry Engine for Real-Process Soak Harness.
Phase 2F Gate A Remediation (Stage 1.1 Hardened).

Captures comprehensive OS-level resource consumption, process hierarchy telemetry,
and latency statistics at configurable 15-second intervals.
Maintains strict separation between:
- Summed Working Set (RSS, includes shared pages)
- Summed Private Committed Memory (exclusively unshared)
- Linux PSS (Proportional Set Size)
- Expected capacity rejections vs unexpected allocation failures.
Zero external dependencies (psutil-free).
"""

import os
import time
import math
import json
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any
from loguru import logger

from .process_tree_monitor import ProcessTreeMonitor
from .process_registry import ProcessRegistry


class ResourceSampler:
    """
    Non-blocking periodic telemetry sampler for real worker subprocesses and Chromium process trees.
    """

    def __init__(
        self,
        test_run_id: str,
        process_registry: ProcessRegistry,
        sampling_interval_seconds: float = 15.0,
    ):
        self.test_run_id = test_run_id
        self.registry = process_registry
        self.sampling_interval_seconds = sampling_interval_seconds
        self.monitor = ProcessTreeMonitor()

        self.start_monotonic: float = time.monotonic()
        self.start_utc: str = datetime.now(timezone.utc).isoformat()
        self.samples: List[Dict[str, Any]] = []
        self.latencies: List[Dict[str, Any]] = []
        self.alerts: List[Dict[str, Any]] = []
        self.admission_events: List[Dict[str, Any]] = []

    def record_latency(self, latency_type: str, duration: float, session_id: str = "") -> None:
        """Record allocation latency observation."""
        self.latencies.append({
            "type": latency_type,
            "duration": round(duration, 4),
            "timestamp": time.time(),
            "session_id": session_id,
        })

    def record_admission_event(
        self,
        event_type: str,
        session_id: str,
        success: bool,
        reason: str = "",
        status_code: Optional[int] = None,
    ) -> None:
        """
        Record session admission outcome.
        Distinguishes EXPECTED_CAPACITY_REJECTION from UNEXPECTED_ALLOCATION_FAILURE.
        """
        self.admission_events.append({
            "event_type": event_type,  # "ALLOCATION_SUCCESS", "EXPECTED_CAPACITY_REJECTION", "UNEXPECTED_ALLOCATION_FAILURE"
            "session_id": session_id,
            "success": success,
            "reason": reason,
            "status_code": status_code,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "monotonic_time": round(time.monotonic() - self.start_monotonic, 2),
        })

    @property
    def unexpected_failure_count(self) -> int:
        return sum(1 for e in self.admission_events if e["event_type"] == "UNEXPECTED_ALLOCATION_FAILURE")

    @property
    def expected_capacity_rejection_count(self) -> int:
        return sum(1 for e in self.admission_events if e["event_type"] == "EXPECTED_CAPACITY_REJECTION")

    @property
    def allocation_success_count(self) -> int:
        return sum(1 for e in self.admission_events if e["event_type"] == "ALLOCATION_SUCCESS")

    @property
    def worker_crash_count(self) -> int:
        return sum(1 for a in self.alerts if a.get("type") == "WORKER_CRASH")

    def get_unexpected_failure_rate(self) -> float:
        """
        Unexpected allocation failure rate excluding expected capacity rejections.
        Formula: unexpected_failures / (allocation_successes + unexpected_failures)
        """
        valid_attempts = self.allocation_success_count + self.unexpected_failure_count
        if valid_attempts == 0:
            return 0.0
        return self.unexpected_failure_count / valid_attempts

    def capture_snapshot(self, browser_manager: Any) -> Dict[str, Any]:
        """
        Capture a single point-in-time snapshot of the entire real process topology.
        Guarantees actual OS process data, including intermediate parents and children.
        """
        now_mono = time.monotonic()
        elapsed = round(now_mono - self.start_monotonic, 2)
        now_utc = datetime.now(timezone.utc).isoformat()

        pool_status = browser_manager.get_pool_status() if hasattr(browser_manager, "get_pool_status") else {}
        workers_data = pool_status.get("workers", [])

        worker_snapshots = []
        total_tree_rss_all_workers = 0
        total_tree_private_all_workers = 0
        total_tree_pss_all_workers = 0
        has_pss_overall = False
        all_tracked_pids: Set[int] = set()

        for w in workers_data:
            w_pid = w.get("pid")
            w_id = w.get("worker_id", "unknown")
            w_gen = w.get("generation", 1)

            if w_pid and w_pid > 0:
                all_tracked_pids.add(w_pid)
                footprint = self.monitor.get_worker_process_tree_footprint(w_pid)

                w_rss = footprint["summed_working_set_bytes"]
                w_priv = footprint["summed_private_bytes"]
                w_pss = footprint["summed_pss_bytes"]
                w_descendants = footprint["descendant_pids"]

                total_tree_rss_all_workers += w_rss
                total_tree_private_all_workers += w_priv
                if w_pss is not None:
                    has_pss_overall = True
                    total_tree_pss_all_workers += w_pss

                for dpid in w_descendants:
                    all_tracked_pids.add(dpid)
                    if not self.registry.get_identity(dpid):
                        self.registry.register_process(
                            pid=dpid,
                            parent_pid=w_pid,
                            worker_id=w_id,
                            worker_generation=w_gen,
                            role="chromium_descendant",
                        )

                w_tree_mb = round(w_rss / (1024 * 1024), 2)
                w_priv_mb = round(w_priv / (1024 * 1024), 2)
                w_pss_mb = round(w_pss / (1024 * 1024), 2) if w_pss is not None else None

                # Check provisional memory alert (800 MB per worker)
                if w_tree_mb > 800.0:
                    self.alerts.append({
                        "type": "PROVISIONAL_MEMORY_ALERT",
                        "worker_id": w_id,
                        "pid": w_pid,
                        "tree_rss_mb": w_tree_mb,
                        "tree_private_mb": w_priv_mb,
                        "threshold_mb": 800.0,
                        "timestamp_utc": now_utc,
                        "elapsed_seconds": elapsed,
                    })

                worker_snapshots.append({
                    "worker_id": w_id,
                    "generation": w_gen,
                    "state": w.get("state"),
                    "pid": w_pid,
                    "active_sessions": w.get("active_sessions", 0),
                    "reserved_sessions": w.get("reserved_sessions", 0),
                    "worker_python_rss_mb": round(footprint["worker_python_rss_bytes"] / (1024 * 1024), 2),
                    "worker_python_private_mb": round(footprint["worker_python_private_bytes"] / (1024 * 1024), 2),
                    "chromium_descendant_pids": w_descendants,
                    "total_tree_rss_mb": w_tree_mb,
                    "total_tree_private_mb": w_priv_mb,
                    "total_tree_pss_mb": w_pss_mb,
                    "per_process_metrics": footprint["per_process_metrics"],
                })
            else:
                worker_snapshots.append({
                    "worker_id": w_id,
                    "generation": w_gen,
                    "state": w.get("state"),
                    "pid": None,
                    "active_sessions": w.get("active_sessions", 0),
                    "reserved_sessions": w.get("reserved_sessions", 0),
                    "worker_python_rss_mb": 0.0,
                    "worker_python_private_mb": 0.0,
                    "chromium_descendant_pids": [],
                    "total_tree_rss_mb": 0.0,
                    "total_tree_private_mb": 0.0,
                    "total_tree_pss_mb": None,
                    "per_process_metrics": [],
                })

        host_avail = self.monitor.get_host_available_memory_bytes()
        host_cpu = self.monitor.get_host_cpu_percent()

        snapshot = {
            "timestamp_utc": now_utc,
            "monotonic_elapsed_seconds": elapsed,
            "test_run_id": self.test_run_id,
            "manager_state": getattr(browser_manager, "state", "UNKNOWN"),
            "active_sessions": pool_status.get("active_sessions", 0),
            "reserved_sessions": pool_status.get("reserved_sessions", 0),
            "queue_depth": pool_status.get("queue_depth", 0),
            "total_workers": pool_status.get("total_workers", 0),
            "active_workers": pool_status.get("active_workers", 0),
            # Summed memory metrics across all workers
            "summed_process_tree_rss_mb": round(total_tree_rss_all_workers / (1024 * 1024), 2),
            "summed_process_tree_private_mb": round(total_tree_private_all_workers / (1024 * 1024), 2),
            "summed_process_tree_pss_mb": round(total_tree_pss_all_workers / (1024 * 1024), 2) if has_pss_overall else None,
            "total_test_owned_processes_count": len(all_tracked_pids),
            "host_available_memory_mb": round(host_avail / (1024 * 1024), 2),
            "host_cpu_percent": host_cpu,
            "memory_semantics": {
                "rss_includes_shared_memory": True,
                "private_memory_is_strictly_unshared": True,
                "pss_available": has_pss_overall,
            },
            "workers": worker_snapshots,
        }

        self.samples.append(snapshot)
        return snapshot

    def compute_percentiles(self, values: List[float]) -> Dict[str, float]:
        """Compute summary percentiles for a list of values."""
        if not values:
            return {"count": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "min": 0.0, "max": 0.0}
        s = sorted(values)
        n = len(s)
        mean = sum(s) / n

        def p(pct: float) -> float:
            idx = int(math.ceil(pct * n) - 1)
            idx = max(0, min(n - 1, idx))
            return s[idx]

        return {
            "count": n,
            "mean": round(mean, 3),
            "p50": round(p(0.50), 3),
            "p95": round(p(0.95), 3),
            "p99": round(p(0.99), 3),
            "min": round(s[0], 3),
            "max": round(s[-1], 3),
        }

    def generate_summary(self) -> Dict[str, Any]:
        """Compute aggregate soak test telemetry summary."""
        now_mono = time.monotonic()
        total_elapsed = round(now_mono - self.start_monotonic, 2)

        warm_lats = [l["duration"] for l in self.latencies if l["type"] == "warm"]
        cold_lats = [l["duration"] for l in self.latencies if l["type"] == "cold"]

        tree_rss_series = [s["summed_process_tree_rss_mb"] for s in self.samples]
        tree_priv_series = [s["summed_process_tree_private_mb"] for s in self.samples]
        host_ram_series = [s["host_available_memory_mb"] for s in self.samples]

        # Calculate memory slope (MB/min) across samples
        mem_slope = 0.0
        if len(self.samples) >= 2:
            dt_min = (self.samples[-1]["monotonic_elapsed_seconds"] - self.samples[0]["monotonic_elapsed_seconds"]) / 60.0
            if dt_min > 0:
                d_mem = self.samples[-1]["summed_process_tree_private_mb"] - self.samples[0]["summed_process_tree_private_mb"]
                mem_slope = round(d_mem / dt_min, 2)

        first_sample_ts = self.samples[0]["timestamp_utc"] if self.samples else None
        last_sample_ts = self.samples[-1]["timestamp_utc"] if self.samples else None
        telemetry_span = (
            round(self.samples[-1]["monotonic_elapsed_seconds"] - self.samples[0]["monotonic_elapsed_seconds"], 2)
            if len(self.samples) >= 2 else 0.0
        )

        total_admissions = len(self.admission_events)
        unexpected_failures = self.unexpected_failure_count
        expected_rejections = self.expected_capacity_rejection_count
        successes = self.allocation_success_count

        unexpected_failure_rate = round((unexpected_failures / total_admissions * 100.0), 2) if total_admissions > 0 else 0.0

        return {
            "test_run_id": self.test_run_id,
            "start_time_utc": self.start_utc,
            "end_time_utc": datetime.now(timezone.utc).isoformat(),
            "first_sample_timestamp_utc": first_sample_ts,
            "last_sample_timestamp_utc": last_sample_ts,
            "telemetry_span_seconds": telemetry_span,
            "total_elapsed_duration_seconds": total_elapsed,
            "total_sample_count": len(self.samples),
            "warm_allocation_latency": self.compute_percentiles(warm_lats),
            "cold_allocation_latency": self.compute_percentiles(cold_lats),
            "peak_process_tree_rss_mb": max(tree_rss_series) if tree_rss_series else 0.0,
            "peak_process_tree_private_mb": max(tree_priv_series) if tree_priv_series else 0.0,
            "min_host_available_memory_mb": min(host_ram_series) if host_ram_series else 0.0,
            "private_memory_growth_slope_mb_per_min": mem_slope,
            "admission_statistics": {
                "total_admissions_attempted": total_admissions,
                "successful_allocations": successes,
                "expected_capacity_rejections": expected_rejections,
                "unexpected_failures": unexpected_failures,
                "unexpected_failure_rate_percent": unexpected_failure_rate,
            },
            "provisional_alerts_count": len(self.alerts),
            "provisional_alerts": self.alerts,
        }

    def save_json_report(self, filepath: str) -> None:
        """Export raw telemetry samples and summary to JSON."""
        os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
        data = {
            "summary": self.generate_summary(),
            "samples": self.samples,
            "latencies": self.latencies,
            "admission_events": self.admission_events,
            "alerts": self.alerts,
        }
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        logger.info(f"[ResourceSampler] Saved real-process soak telemetry JSON to {filepath}")
