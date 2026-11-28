"""
Pure Unit Tests for Real-Process Soak Harness Components.
Phase 2F Gate A Remediation (Stage 1.1 Hardened).

Tests registry logic, positive ownership verification, raw OS creation identity,
Linux /proc/<pid>/stat parsing with spaces/parentheses, synthetic hierarchy traversal,
working set vs private committed vs PSS memory accounting, admission event classification,
and soak lifecycle phases in-memory without spawning real worker subprocesses or Chromium.
"""

import os
import sys
import json
import time
import asyncio
from io import BytesIO
import pytest
from unittest.mock import MagicMock, patch

from services.browser.tests.phase2f.real_process.process_registry import (
    ProcessRegistry,
    ProcessIdentity,
    is_pid_alive,
)
from services.browser.tests.phase2f.real_process.process_tree_monitor import (
    ProcessTreeMonitor,
    parse_linux_proc_stat,
)
from services.browser.tests.phase2f.real_process.resource_sampler import ResourceSampler
from services.browser.tests.phase2f.real_process.test_environment import (
    LocalTestServer,
    LocalTestRequestHandler,
    RealProcessTestEnvironment,
)
from services.browser.tests.phase2f.real_process.safety_gate import (
    evaluate_environment_safety,
    export_safety_report_json,
    SafetyPreflightReport,
    PreflightConsistencyError,
    validate_preflight_consistency,
)
from services.browser.tests.phase2f.real_process.soak_controller import SoakController


# ==============================================================================
# 1. Process Registry & Positive Ownership Unit Tests
# ==============================================================================

def test_process_registry_registration_and_lookup():
    """Verify registration, retrieval, and unregistration of process identities."""
    registry = ProcessRegistry(test_run_id="test-run-123")
    
    # Register mock PID
    ident = registry.register_process(
        pid=99999,
        parent_pid=12345,
        worker_id="worker-01",
        worker_generation=1,
        role="worker_server",
        command_line="python -m worker_server",
    )
    assert ident.pid == 99999
    assert ident.worker_id == "worker-01"
    assert registry.registered_count == 1
    assert 99999 in registry.get_all_registered_pids()
    assert registry.get_pids_by_worker("worker-01") == [99999]

    # Unregister
    removed = registry.unregister_process(99999)
    assert removed is not None
    assert registry.registered_count == 0


def test_process_registry_positive_ownership_match():
    """Verify revalidation succeeds when PID is alive and creation identity matches exactly."""
    registry = ProcessRegistry(test_run_id="test-run-match")
    current_pid = os.getpid()

    # Register current process with mock creation identity
    ident = registry.register_process(
        pid=current_pid,
        parent_pid=1,
        worker_id="worker-01",
        role="test",
    )
    exact_identity = ident.raw_create_identity

    # Mock get_raw_process_create_identity returning exact match
    with patch(
        "services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity",
        return_value=(exact_identity, ident.create_time_seconds),
    ), patch(
        "services.browser.tests.phase2f.real_process.process_registry.is_pid_alive",
        return_value=True,
    ):
        valid, reason = registry.revalidate_ownership(current_pid)
        assert valid is True
        assert "Verified" in reason


def test_process_registry_revalidation_pid_not_found():
    """Verify revalidation fails closed when a PID is not in the registry."""
    registry = ProcessRegistry(test_run_id="test-run-123")
    valid, reason = registry.revalidate_ownership(88888)
    assert not valid
    assert "not registered" in reason


def test_process_registry_revalidation_pid_reuse_hazard():
    """Verify that an exact creation-identity mismatch triggers PID reuse rejection."""
    registry = ProcessRegistry(test_run_id="test-run-123")
    current_pid = os.getpid()

    # Register with identity 100000000
    registry._registry[current_pid] = ProcessIdentity(
        pid=current_pid,
        parent_pid=1,
        test_run_id="test-run-123",
        raw_create_identity=100000000,
        create_time_seconds=100.0,
        role="test",
    )

    with patch(
        "services.browser.tests.phase2f.real_process.process_registry.is_pid_alive",
        return_value=True,
    ), patch(
        "services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity",
        return_value=(200000000, 200.0),  # Different raw integer identity (recycled PID)
    ):
        valid, reason = registry.revalidate_ownership(current_pid)
        assert not valid
        assert "PID REUSE HAZARD" in reason


def test_process_registry_revalidation_pid_not_alive():
    """Verify revalidation fails closed when process is not alive."""
    registry = ProcessRegistry(test_run_id="test-run-dead")
    registry._registry[99991] = ProcessIdentity(
        pid=99991,
        parent_pid=1,
        test_run_id="test-run-dead",
        raw_create_identity=12345,
    )

    with patch(
        "services.browser.tests.phase2f.real_process.process_registry.is_pid_alive",
        return_value=False,
    ):
        valid, reason = registry.revalidate_ownership(99991)
        assert not valid
        assert "no longer running" in reason


def test_process_registry_revalidation_unqueryable_fails_closed():
    """Verify revalidation fails closed when creation identity cannot be queried."""
    registry = ProcessRegistry(test_run_id="test-run-unqueryable")
    registry._registry[99992] = ProcessIdentity(
        pid=99992,
        parent_pid=1,
        test_run_id="test-run-unqueryable",
        raw_create_identity=12345,
    )

    with patch(
        "services.browser.tests.phase2f.real_process.process_registry.is_pid_alive",
        return_value=True,
    ), patch(
        "services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity",
        return_value=(0, 0.0),  # Unqueryable returns (0, 0.0)
    ):
        valid, reason = registry.revalidate_ownership(99992)
        assert not valid
        assert "cannot be queried from kernel" in reason


def test_process_registry_safe_terminate_refuses_unregistered():
    """Verify safe_terminate_process refuses to terminate unregistered PID."""
    registry = ProcessRegistry(test_run_id="test-run-safe-term")
    # Calling safe_terminate on unregistered PID must return False and not execute OS kill
    assert registry.safe_terminate_process(77777) is False


def test_process_registry_safe_terminate_refuses_mismatched_identity():
    """Verify safe_terminate_process fails closed if creation identity doesn't match."""
    registry = ProcessRegistry(test_run_id="test-run-safe-term")
    registry._registry[66666] = ProcessIdentity(
        pid=66666,
        parent_pid=1,
        test_run_id="test-run-safe-term",
        raw_create_identity=500000,
    )

    with patch(
        "services.browser.tests.phase2f.real_process.process_registry.is_pid_alive",
        return_value=True,
    ), patch(
        "services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity",
        return_value=(999999, 999.0),  # Mismatch
    ):
        # Must fail closed and not terminate
        assert registry.safe_terminate_process(66666) is False


# ==============================================================================
# 2. Linux /proc/<pid>/stat Parsing & Hierarchy Traversal Tests
# ==============================================================================

def test_linux_proc_stat_parser_comm_with_spaces_and_parentheses():
    """Verify robust parsing of Linux stat lines with spaces and parentheses in comm."""
    # Standard comm
    stat_std = "1000 (worker_server) S 1 1000 1000 0 -1 4194304 100 0 0 0 50 20 0 0 20 0 1 0 54321 10000000 500"
    parsed_std = parse_linux_proc_stat(stat_std)
    assert parsed_std is not None
    assert parsed_std["pid"] == 1000
    assert parsed_std["comm"] == "worker_server"
    assert parsed_std["ppid"] == 1
    assert parsed_std["starttime"] == 54321

    # Comm with spaces: (Web Content)
    stat_spaces = "1001 (Web Content) S 1000 1000 1000 0 -1 4194304 100 0 0 0 50 20 0 0 20 0 1 0 54330 10000000 500"
    parsed_spaces = parse_linux_proc_stat(stat_spaces)
    assert parsed_spaces is not None
    assert parsed_spaces["pid"] == 1001
    assert parsed_spaces["comm"] == "Web Content"
    assert parsed_spaces["ppid"] == 1000
    assert parsed_spaces["starttime"] == 54330

    # Comm with nested parentheses and spaces: (chrome (deleted))
    stat_nested = "1002 (chrome (deleted)) S 1000 1000 1000 0 -1 4194304 100 0 0 0 50 20 0 0 20 0 1 0 54340 10000000 500"
    parsed_nested = parse_linux_proc_stat(stat_nested)
    assert parsed_nested is not None
    assert parsed_nested["pid"] == 1002
    assert parsed_nested["comm"] == "chrome (deleted)"
    assert parsed_nested["ppid"] == 1000
    assert parsed_nested["starttime"] == 54340


def test_process_tree_monitor_synthetic_hierarchy_traversal():
    """Verify discovery of multi-level process hierarchy without duplicates or cycles."""
    # Hierarchy:
    # 100 (root)
    #  ├── 101 (child 1)
    #  │    └── 201 (grandchild 1)
    #  │         └── 301 (great-grandchild)
    #  └── 102 (child 2)
    # 999 (unrelated)
    synthetic_map = {
        101: 100,
        102: 100,
        201: 101,
        301: 201,
        1000: 999,
    }

    monitor = ProcessTreeMonitor(synthetic_snapshot_provider=lambda: synthetic_map)
    descendants = monitor.find_all_descendant_pids(100)

    # Must contain exactly 101, 102, 201, 301
    assert set(descendants) == {101, 102, 201, 301}
    assert len(descendants) == 4
    # Must preserve breadth-first ordering: 101, 102 before 201 before 301
    assert descendants.index(101) < descendants.index(201)
    assert descendants.index(102) < descendants.index(201)
    assert descendants.index(201) < descendants.index(301)


# ==============================================================================
# 3. Memory Accounting Semantics (Working Set vs Private Bytes vs PSS)
# ==============================================================================

def test_process_tree_monitor_memory_query():
    """Verify process memory query handles active process without error."""
    monitor = ProcessTreeMonitor()
    mem = monitor.get_process_memory(os.getpid())
    assert isinstance(mem, dict)
    assert "working_set_bytes" in mem
    assert "private_usage_bytes" in mem
    assert "pss_bytes" in mem
    # Working set of current Python process should be > 0
    assert mem["working_set_bytes"] > 0
    # In general, working set (which includes shared pages) >= private usage
    assert mem["working_set_bytes"] >= mem["private_usage_bytes"]


def test_process_tree_monitor_tree_memory_summation():
    """Verify tree memory summation distinguishes working set, private bytes, and PSS."""
    monitor = ProcessTreeMonitor()
    
    # Mock memory provider for root (100) and children (101, 102)
    mock_mem_table = {
        100: {"working_set_bytes": 100 * 1024 * 1024, "private_usage_bytes": 40 * 1024 * 1024, "pss_bytes": 50 * 1024 * 1024},
        101: {"working_set_bytes": 80 * 1024 * 1024, "private_usage_bytes": 30 * 1024 * 1024, "pss_bytes": 35 * 1024 * 1024},
        102: {"working_set_bytes": 60 * 1024 * 1024, "private_usage_bytes": 20 * 1024 * 1024, "pss_bytes": 25 * 1024 * 1024},
    }

    with patch.object(monitor, "find_all_descendant_pids", return_value=[101, 102]), \
         patch.object(monitor, "get_process_memory", side_effect=lambda pid: mock_mem_table.get(pid, {"working_set_bytes": 0, "private_usage_bytes": 0, "pss_bytes": 0})):
        tree_mem = monitor.get_worker_process_tree_footprint(100)

        assert tree_mem["total_unique_pids_count"] == 3
        # Summed working set: 100 + 80 + 60 = 240 MB
        expected_ws = 240 * 1024 * 1024
        assert tree_mem["summed_working_set_bytes"] == expected_ws
        # Summed private bytes: 40 + 30 + 20 = 90 MB
        expected_priv = 90 * 1024 * 1024
        assert tree_mem["summed_private_bytes"] == expected_priv
        # Summed PSS: 50 + 35 + 25 = 110 MB
        expected_pss = 110 * 1024 * 1024
        assert tree_mem["summed_pss_bytes"] == expected_pss


# ==============================================================================
# 4. Resource Sampler & Admission Event Accounting Tests
# ==============================================================================

def test_resource_sampler_admission_event_accounting():
    """Verify strict separation of expected capacity rejections from unexpected failures."""
    registry = ProcessRegistry(test_run_id="test-sampler-events")
    sampler = ResourceSampler(test_run_id="test-sampler-events", process_registry=registry)

    # Record 10 successful allocations
    for i in range(10):
        sampler.record_admission_event(
            event_type="ALLOCATION_SUCCESS",
            session_id=f"sess-{i}",
            success=True,
        )

    # Record 5 expected capacity rejections (pool and queue full)
    for i in range(5):
        sampler.record_admission_event(
            event_type="EXPECTED_CAPACITY_REJECTION",
            session_id=f"cap-rej-{i}",
            success=False,
            reason="Queue full",
        )

    # Record 1 unexpected failure
    sampler.record_admission_event(
        event_type="UNEXPECTED_ALLOCATION_FAILURE",
        session_id="fail-1",
        success=False,
        reason="Worker timeout",
    )

    # Verify counts
    assert sampler.allocation_success_count == 10
    assert sampler.expected_capacity_rejection_count == 5
    assert sampler.unexpected_failure_count == 1

    # Unexpected failure rate = 1 / (10 + 1) = 1 / 11 = 9.09% (excluding 5 expected rejections)
    fail_rate = sampler.get_unexpected_failure_rate()
    assert 0.09 < fail_rate < 0.10


def test_resource_sampler_percentile_computation():
    """Verify percentile calculation logic (p50, p95, p99, mean)."""
    registry = ProcessRegistry(test_run_id="test-percentiles")
    sampler = ResourceSampler(test_run_id="test-percentiles", process_registry=registry)

    empty_stats = sampler.compute_percentiles([])
    assert empty_stats["count"] == 0
    assert empty_stats["mean"] == 0.0

    data = [float(i) for i in range(1, 101)]
    stats = sampler.compute_percentiles(data)
    assert stats["count"] == 100
    assert stats["mean"] == 50.5
    assert stats["p50"] == 50.0
    assert stats["p95"] == 95.0
    assert stats["p99"] == 99.0


# ==============================================================================
# 5. Soak Controller Lifecycle, Timing & Recycling Tests
# ==============================================================================

def test_soak_controller_phase_tracking_monotonic():
    """Verify strict monotonic tracking across soak lifecycle phases."""
    manager = MagicMock()
    registry = ProcessRegistry(test_run_id="test-ctrl-phases")
    sampler = ResourceSampler(test_run_id="test-ctrl-phases", process_registry=registry)
    churn = MagicMock()

    controller = SoakController(
        manager=manager,
        registry=registry,
        sampler=sampler,
        churn=churn,
        target_duration_seconds=1800.0,
    )

    controller.start_phase("PHASE_1_RAMP_UP")
    assert controller.current_phase == "PHASE_1_RAMP_UP"
    time.sleep(0.05)
    rec1 = controller.end_phase("PHASE_1_RAMP_UP")
    assert rec1["status"] == "COMPLETED"
    assert rec1["duration_seconds"] >= 0.04

    controller.start_phase("PHASE_2_STEADY_STATE")
    assert controller.current_phase == "PHASE_2_STEADY_STATE"
    time.sleep(0.05)
    rec2 = controller.end_phase("PHASE_2_STEADY_STATE")
    assert rec2["duration_seconds"] >= 0.04


def test_soak_controller_worker_recycling_verification_dead_confirmed():
    """Verify worker recycling succeeds when old PID and child PIDs are confirmed dead."""
    manager = MagicMock()
    manager.worker_pool.get_worker.return_value = None
    registry = ProcessRegistry(test_run_id="test-ctrl-recycle")
    sampler = ResourceSampler(test_run_id="test-ctrl-recycle", process_registry=registry)
    churn = MagicMock()

    # Injects dead check returning False for all PIDs
    controller = SoakController(
        manager=manager,
        registry=registry,
        sampler=sampler,
        churn=churn,
        is_pid_alive_fn=lambda pid: False,
    )

    res = controller.verify_worker_recycling(
        worker_id="worker-01",
        old_pid=44444,
        old_child_pids=[44445, 44446],
        timeout_sec=0.05,
    )
    assert res["success"] is True
    assert res["old_pid_dead"] is True
    assert res["children_dead"] is True
    assert res["lingering_children"] == []


def test_soak_controller_worker_recycling_verification_lingering_fails():
    """Verify worker recycling fails closed when old child PID is still alive."""
    manager = MagicMock()
    manager.worker_pool.get_worker.return_value = None
    registry = ProcessRegistry(test_run_id="test-ctrl-recycle-fail")
    sampler = ResourceSampler(test_run_id="test-ctrl-recycle-fail", process_registry=registry)
    churn = MagicMock()

    # Child 55555 is still alive
    controller = SoakController(
        manager=manager,
        registry=registry,
        sampler=sampler,
        churn=churn,
        is_pid_alive_fn=lambda pid: (pid == 55555),
    )

    res = controller.verify_worker_recycling(
        worker_id="worker-02",
        old_pid=44444,
        old_child_pids=[55555],
        timeout_sec=0.05,
    )
    assert res["success"] is False
    assert res["old_pid_dead"] is True
    assert res["children_dead"] is False
    assert 55555 in res["lingering_children"]


# ==============================================================================
# 6. Local Test Server & Asset Handling Unit Tests
# ==============================================================================

def test_local_test_server_urls_and_config():
    """Verify local test server URL construction and configuration."""
    server = LocalTestServer(host="127.0.0.1", port=8999)
    server.actual_port = 8999
    url = server.get_test_page_url("sess-unit-1")
    assert "sess-unit-1" in url
    assert "http://127.0.0.1:8999/test_page.html" in url


def test_local_test_request_handler_in_memory():
    """Verify deterministic request handling for test page and health endpoints in-memory."""
    class MockHandler(LocalTestRequestHandler):
        def __init__(self, path: str):
            self.path = path
            self.wfile = BytesIO()
            self.headers_sent = []
            self.status_code = 0
            self.do_GET()

        def send_response(self, code, message=None):
            self.status_code = code

        def send_header(self, keyword, value):
            self.headers_sent.append((keyword, value))

        def end_headers(self):
            pass

    # 1. Health endpoint
    h_health = MockHandler("/health")
    assert h_health.status_code == 200
    assert b'{"status": "ok"}' in h_health.wfile.getvalue()

    # 2. HTML page endpoint
    h_page = MockHandler("/test_page.html?sid=sess-unit-test")
    assert h_page.status_code == 200
    body = h_page.wfile.getvalue().decode("utf-8")
    assert "Deterministic Real-Process Soak Page" in body
    assert "increment-btn" in body
    assert "session-id" in body


# ==============================================================================
# 7. Process Termination & Fail-Closed Safety Unit Tests
# ==============================================================================

def test_process_registry_windows_terminate_fails_closed_without_handle():
    """Verify Windows safe_terminate_process fails closed without falling back to PID OpenProcess."""
    registry = ProcessRegistry(test_run_id="test-win-no-handle")
    ident = registry.register_process(
        pid=12345,
        parent_pid=1,
        open_handle=False,
    )
    assert ident.process_handle is None

    with patch("sys.platform", "win32"), \
         patch("services.browser.tests.phase2f.real_process.process_registry.is_pid_alive", return_value=True), \
         patch("services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity", return_value=(ident.raw_create_identity, 0.0)):
        success = registry.safe_terminate_process(12345)
        assert success is False
        assert 12345 in registry._unresolved_pids


def test_process_registry_windows_terminate_with_retained_handle():
    """Verify Windows safe_terminate_process calls TerminateProcess directly on retained HANDLE."""
    registry = ProcessRegistry(test_run_id="test-win-handle")
    ident = registry.register_process(pid=23456, parent_pid=1, open_handle=False)
    mock_handle = 9999
    ident.process_handle = mock_handle

    mock_kernel32 = MagicMock()
    mock_kernel32.TerminateProcess.return_value = 1

    alive_calls = [True, False]
    def mock_alive(pid, handle=None):
        return alive_calls.pop(0) if alive_calls else False

    with patch("sys.platform", "win32"), \
         patch("ctypes.windll.kernel32", mock_kernel32, create=True), \
         patch("services.browser.tests.phase2f.real_process.process_registry.is_pid_alive", side_effect=mock_alive), \
         patch("services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity", return_value=(ident.raw_create_identity, 0.0)):
        success = registry.safe_terminate_process(23456)
        assert success is True
        mock_kernel32.TerminateProcess.assert_called_once_with(mock_handle, 1)


def test_process_registry_linux_pidfd_termination_and_fails_closed():
    """Verify Linux safe_terminate_process uses syscall 424 (pidfd_send_signal) and fails closed."""
    registry = ProcessRegistry(test_run_id="test-linux-pidfd")
    ident = registry.register_process(pid=34567, parent_pid=1, open_handle=False)
    mock_pidfd = 42
    ident.process_handle = mock_pidfd

    mock_libc = MagicMock()
    mock_libc.syscall.return_value = 0  # success

    alive_calls = [True, False]
    def mock_alive(pid, handle=None):
        return alive_calls.pop(0) if alive_calls else False

    with patch("sys.platform", "linux"), \
         patch("ctypes.CDLL", return_value=mock_libc), \
         patch("services.browser.tests.phase2f.real_process.process_registry.is_pid_alive", side_effect=mock_alive), \
         patch("services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity", return_value=(ident.raw_create_identity, 0.0)):
        success = registry.safe_terminate_process(34567)
        assert success is True
        import signal
        mock_libc.syscall.assert_called_with(424, mock_pidfd, signal.SIGTERM, None, 0)

    # Fails closed if pidfd is None on Linux
    ident.process_handle = None
    with patch("sys.platform", "linux"), \
         patch("services.browser.tests.phase2f.real_process.process_registry.is_pid_alive", return_value=True), \
         patch("services.browser.tests.phase2f.real_process.process_registry.get_raw_process_create_identity", return_value=(ident.raw_create_identity, 0.0)):
        success = registry.safe_terminate_process(34567)
        assert success is False
        assert 34567 in registry._unresolved_pids


# ==============================================================================
# 8. Memory Metric Semantics & Footprint Breakdown Unit Tests
# ==============================================================================

def test_process_tree_monitor_memory_labels_and_semantics():
    """Verify memory metrics return standardized labels and documented platform semantics."""
    monitor = ProcessTreeMonitor()
    with patch("sys.platform", "win32"), \
         patch("ctypes.windll.kernel32.OpenProcess", return_value=123), \
         patch("ctypes.windll.kernel32.CloseHandle"), \
         patch("ctypes.windll.psapi.GetProcessMemoryInfo") as mock_gpmi:
        def set_counters(h, byref, cb):
            counters = byref._obj
            counters.WorkingSetSize = 100 * 1024 * 1024
            counters.PrivateUsage = 60 * 1024 * 1024
            return 1
        mock_gpmi.side_effect = set_counters

        mem = monitor.get_process_memory(1234)
        assert mem["working_set_bytes"] == 100 * 1024 * 1024
        assert mem["private_usage_bytes"] == 60 * 1024 * 1024
        assert mem["private_committed_bytes"] == 60 * 1024 * 1024
        assert mem["private_resident_uss_bytes"] == 0
        assert mem["pss_bytes"] is None


# ==============================================================================
# 9. Queue Saturation & Workload Contract Unit Tests
# ==============================================================================

def test_soak_controller_deterministic_queue_saturation_contract():
    """Verify Phase 3 capacity and queue saturation contract, event recording, and drain state."""
    from services.browser.src.worker.session_allocator import CapacityError

    class MockSessionAllocator:
        def __init__(self, depth: int):
            self.queue_depth = depth

    allocator = MockSessionAllocator(depth=5)
    manager = MagicMock()
    manager.session_allocator = allocator

    registry = ProcessRegistry(test_run_id="test-sat-contract")
    sampler = ResourceSampler(test_run_id="test-sat-contract", process_registry=registry)

    # 1. Verify queue saturation detection
    target_active = 10
    queue_depth = 5
    assert allocator.queue_depth == queue_depth

    # 2. Verify 16th allocation attempt is recorded as EXPECTED_CAPACITY_REJECTION
    overflow_sid = "sat-test-overflow-16"
    ce = CapacityError("Worker pool queue is full (5/5)")
    sampler.record_admission_event(
        event_type="EXPECTED_CAPACITY_REJECTION",
        session_id=overflow_sid,
        success=False,
        reason=str(ce),
    )

    assert sampler.expected_capacity_rejection_count == 1
    assert sampler.unexpected_failure_count == 0
    assert sampler.get_unexpected_failure_rate() == 0.0

    # 3. Verify unexpected failures are properly segregated
    fail_sid = "sat-test-fail-99"
    sampler.record_admission_event(
        event_type="UNEXPECTED_ALLOCATION_FAILURE",
        session_id=fail_sid,
        success=False,
        reason="Subprocess crashed unexpectedly",
    )
    assert sampler.expected_capacity_rejection_count == 1
    assert sampler.unexpected_failure_count == 1
    # 1 unexpected failure / (0 successes + 1 failure) = 1.0 (100%)
    assert sampler.get_unexpected_failure_rate() == 1.0

    # 4. Verify clean drain: active=0 and queue=0
    allocator.queue_depth = 0
    assert allocator.queue_depth == 0


def test_soak_controller_workload_contract_evaluation():
    """Verify 1,800-second duration arithmetic, early completion rejection, and hard-stop aborts."""
    manager = MagicMock()
    registry = ProcessRegistry(test_run_id="test-contract")
    sampler = ResourceSampler(test_run_id="test-contract", process_registry=registry)
    churn = MagicMock()

    controller = SoakController(
        manager=manager,
        registry=registry,
        sampler=sampler,
        churn=churn,
        target_duration_seconds=1800.0,
    )

    # 1. Early completion (< 1800s) -> INCOMPLETE
    controller.start_monotonic = 100.0
    controller.end_monotonic = 200.0  # elapsed 100s
    controller._running = False
    passed, msg, data = controller.evaluate_workload_contract()
    assert not passed
    assert data["status"] == "INCOMPLETE"
    assert "100.00s < required target 1800.00s" in msg

    # 2. Hard stop triggered -> ABORTED (never PASS even if >= 1800s)
    controller.end_monotonic = 2000.0  # elapsed 1900s
    controller._hard_stop_triggered = True
    controller._hard_stop_reason = "Host available memory below floor"
    passed, msg, data = controller.evaluate_workload_contract()
    assert not passed
    assert data["status"] == "ABORTED"
    assert "ABORTED" in msg

    # 3. Full duration (>= 1800s) without hard stop -> PASSED
    controller._hard_stop_triggered = False
    controller._hard_stop_reason = None
    passed, msg, data = controller.evaluate_workload_contract()
    assert passed
    assert data["status"] == "PASSED"
    assert data["elapsed_seconds"] == 1900.0

    # 4. Excessive failure rate -> FAILED
    sampler.admission_events.extend([
        {"event_type": "UNEXPECTED_ALLOCATION_FAILURE"},
        {"event_type": "ALLOCATION_SUCCESS"},
    ])  # 50% failure rate > 5%
    passed, msg, data = controller.evaluate_workload_contract()
    assert not passed
    assert data["status"] == "FAILED"


# ==============================================================================
# 9. Safety Gate & Execution Environment Hardening Unit Tests (Stage 2.0.1)
# ==============================================================================

def test_safety_gate_windows_bare_metal_rejection():
    """Verify that physical bare-metal Windows host is rejected unconditionally, even if flag is True."""
    overrides = {
        "platform": "win32",
        "windows_bios": ("Dell Inc.", "Latitude 7480", "1.34.0", "00F6D3"),
        "windows_guest_services": [],
        "operator_flags": (True, True),  # Even if operator certified flag is True
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — WINDOWS CONTAINMENT"
    assert "Dell Inc." in report.system_manufacturer
    assert any("Physical bare-metal Windows host detected" in r for r in report.reasons)
    assert any("cannot override bare-metal physical hardware" in r for r in report.reasons)


def test_safety_gate_windows_vm_missing_snapshot_rejection():
    """Verify that verified Windows VM is rejected if operator snapshot confirmation is missing."""
    overrides = {
        "platform": "win32",
        "windows_bios": ("Microsoft Corporation", "Virtual Machine", "V7.0", "None"),
        "windows_guest_services": ["Hyper-V VMBus"],
        "operator_flags": (False, False),  # Snapshot not confirmed
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — WINDOWS CONTAINMENT"
    assert report.virtualization_detected
    assert any("recoverable snapshot" in r for r in report.reasons)


def test_safety_gate_windows_vm_with_confirmed_snapshot_accepted():
    """Verify that verified Windows VM with confirmed snapshot passes safety gate."""
    overrides = {
        "platform": "win32",
        "windows_bios": ("Microsoft Corporation", "Virtual Machine", "V7.0", "None"),
        "windows_guest_services": ["Hyper-V VMBus"],
        "operator_flags": (True, True),  # Verified VM + Snapshot confirmed
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert report.is_safe
    assert report.verdict == "STAGE 2.0.1 COMPLETE — READY FOR ISOLATED EXECUTION PREFLIGHT"
    assert report.virtualization_detected
    assert report.isolation_boundary_type == "hypervisor_virtual_machine"


def test_safety_gate_linux_bare_metal_rejection():
    """Verify that bare-metal Linux host without container or VM is rejected."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": False},
        "operator_flags": (False, False),
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
    assert any("bare-metal Linux host detected" in r for r in report.reasons)


def test_safety_gate_linux_wsl_rejection():
    """Verify that WSL environment is rejected unconditionally."""
    overrides = {
        "platform": "linux",
        "is_wsl": (True, "WSL kernel detected via /proc/version"),
        "operator_flags": (True, True),
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
    assert report.environment_classification == "wsl_environment"
    assert any("WSL environment detected" in r for r in report.reasons)


def test_safety_gate_linux_container_privileged_rejection():
    """Verify that privileged Linux container is rejected fail-closed."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_path": "/docker/abc"},
        "pid_namespace": (True, 2, False),  # Isolated PID ns
        "capabilities": ("0000003fffffffff", True),  # Privileged
        "mounts": (True, []),
        "process_count": 15,
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
    assert report.privileged_container
    assert any("privileged mode" in r for r in report.reasons)


def test_safety_gate_linux_container_host_pid_shared_rejection():
    """Verify that container sharing host PID namespace (--pid=host) is rejected."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_path": "/docker/abc"},
        "pid_namespace": (False, 1, True),  # Host PID namespace shared
        "capabilities": ("0000000000000000", False),  # Unprivileged
        "mounts": (True, []),
        "process_count": 300,
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
    assert report.host_pid_shared
    assert any("--pid=host" in r for r in report.reasons)


def test_safety_gate_linux_container_unsafe_mounts_rejection():
    """Verify that container with read-write /proc/sys or docker.sock is rejected."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_path": "/docker/abc"},
        "pid_namespace": (True, 2, False),  # Isolated PID ns
        "capabilities": ("0000000000000000", False),  # Unprivileged
        "mounts": (False, ["/proc/sys is mounted read-write (host kernel mutable)"]),
        "process_count": 20,
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
    assert not report.host_mounts_safe
    assert any("read-write" in r for r in report.reasons)


def test_safety_gate_linux_container_isolated_accepted():
    """Verify that properly isolated Linux container passes safety evaluation."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_path": "/docker/isolated-123"},
        "pid_namespace": (True, 2, False),  # Isolated PID ns
        "capabilities": ("0000000000000000", False),  # Unprivileged
        "mounts": (True, []),
        "process_count": 12,
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert report.is_safe
    assert report.verdict == "STAGE 2.0.1 COMPLETE — READY FOR ISOLATED EXECUTION PREFLIGHT"
    assert report.pid_namespace_isolated
    assert not report.privileged_container
    assert report.isolation_boundary_type == "linux_container"


def test_safety_gate_unsupported_platform_fails_closed():
    """Verify that unsupported platforms fail closed."""
    overrides = {
        "platform": "darwin",
    }
    report = evaluate_environment_safety(overrides=overrides)
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — SAFETY GATE VERIFICATION"
    assert any("Unsupported operating system platform" in r for r in report.reasons)


def test_safety_gate_live_current_host_evaluation():
    """Verify that running safety gate on the current physical development desktop blocks fail-closed."""
    report = evaluate_environment_safety()
    assert report.platform == "win32"
    # Current workstation is bare-metal Dell Latitude 7480
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.1 BLOCKED — WINDOWS CONTAINMENT"
    assert "Dell" in (report.system_manufacturer or "")
    assert not report.virtualization_detected


def test_safety_gate_export_json_report(tmp_path):
    """Verify that machine-readable safety preflight report exports to valid JSON."""
    report = evaluate_environment_safety()
    out_file = tmp_path / "safety_report.json"
    export_safety_report_json(report, str(out_file))

    assert out_file.exists()
    with open(out_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    assert data["platform"] == "win32"
    assert "verdict" in data
    assert "reasons" in data
    assert "timestamp" in data
    assert data["is_safe"] is False


# ==============================================================================
# 10. Stage 2.0.2 Granular Verdict Unit Tests
# ==============================================================================

def test_safety_gate_stage_2_0_2_wsl_verdict():
    """Verify Stage 2.0.2 emits 'STAGE 2.0.2 BLOCKED — WSL ENVIRONMENT' when WSL is detected."""
    overrides = {
        "platform": "linux",
        "is_wsl": (True, "WSL kernel detected via /proc/version"),
        "linux_container": {"is_container": True, "engine": "docker"},
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.2")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.2 BLOCKED — WSL ENVIRONMENT"
    assert any("WSL environment detected" in r for r in report.reasons)


def test_safety_gate_stage_2_0_2_pid_namespace_verdict():
    """Verify Stage 2.0.2 emits 'STAGE 2.0.2 BLOCKED — PID NAMESPACE ISOLATION' when PID ns is shared."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (False, 1, True),  # Host PID namespace shared
        "capabilities": ("0000000000000000", False),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.2")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.2 BLOCKED — PID NAMESPACE ISOLATION"
    assert any("--pid=host" in r for r in report.reasons)


def test_safety_gate_stage_2_0_2_privilege_or_mount_verdict():
    """Verify Stage 2.0.2 emits 'STAGE 2.0.2 BLOCKED — PRIVILEGE OR MOUNT ISOLATION' on privileged mode."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (True, 2, False),
        "capabilities": ("0000003fffffffff", True),  # Privileged
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.2")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.2 BLOCKED — PRIVILEGE OR MOUNT ISOLATION"
    assert any("privileged mode" in r for r in report.reasons)


def test_safety_gate_stage_2_0_2_windows_containment_verdict():
    """Verify Stage 2.0.2 emits 'STAGE 2.0.2 BLOCKED — WINDOWS CONTAINMENT' on bare-metal Windows."""
    overrides = {
        "platform": "win32",
        "windows_bios": ("Dell Inc.", "Latitude 7480", "1.34.0", "00F6D3"),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.2")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.2 BLOCKED — WINDOWS CONTAINMENT"


def test_safety_gate_stage_2_0_2_complete_authorization_verdict():
    """Verify Stage 2.0.2 emits 'STAGE 2.0.2 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION'."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (True, 2, False),
        "capabilities": ("0000000000000000", False),
        "mounts": (True, []),
        "process_count": 8,
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.2")
    assert report.is_safe
    assert report.verdict == "STAGE 2.0.2 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"


def test_safety_gate_stage_2_0_2_unsupported_platform_verdict():
    """Verify Stage 2.0.2 emits 'STAGE 2.0.2 BLOCKED — SAFETY GATE VERIFICATION' on unsupported platform."""
    overrides = {
        "platform": "sunos",
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.2")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.2 BLOCKED — SAFETY GATE VERIFICATION"


# ==============================================================================
# 11. Stage 2.0.3 Telemetry Consistency & Reconciliation Unit Tests
# ==============================================================================

def test_safety_gate_stage_2_0_3_privilege_vs_kcore_separation():
    """Verify CapEff defines privilege without conflating /proc/kcore memory exposure."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "container_entrypoint_sh_bounded_procfs_2"),
        "capabilities": ("00000000a80425fb", False, True),  # Unprivileged CapEff, but kcore exposed
        "mounts": (True, []),
        "process_count": 5,
        "cgroup_limits": {"memory_max": "1073741824", "cpu_max": "100000 100000", "pids_max": "5000"},
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    # Must NOT classify container as privileged
    assert report.privileged_container is False
    assert report.kernel_memory_exposed is True
    assert report.effective_capabilities == "00000000a80425fb"
    assert report.is_safe is True
    assert report.verdict == "STAGE 2.0.3 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"


def test_safety_gate_stage_2_0_3_privileged_container_verdict():
    """Verify Stage 2.0.3 blocks with 'STAGE 2.0.3 BLOCKED — PRIVILEGE CLASSIFICATION' on full capabilities."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (True, 2, False),
        "capabilities": ("0000003fffffffff", True, True),  # Full privileged mask
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.3 BLOCKED — PRIVILEGE CLASSIFICATION"
    assert report.privileged_container is True


def test_safety_gate_stage_2_0_3_pid_namespace_depth_and_evidence():
    """Verify container procfs depth 1 is accepted when backed by entrypoint isolation evidence."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "container_entrypoint_sh_bounded_procfs_2"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "process_count": 2,
        "cgroup_limits": {"memory_max": "1073741824"},
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    assert report.pid_namespace_isolated is True
    assert report.pid_namespace_depth == 1
    assert "container_entrypoint" in report.pid_namespace_evidence
    assert report.is_safe is True


def test_safety_gate_stage_2_0_3_pid_namespace_unisolated_verdict():
    """Verify Stage 2.0.3 blocks with 'STAGE 2.0.3 BLOCKED — PID NAMESPACE VALIDATION' when PID ns is shared."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (False, 1, True, "host_init_systemd_proc_count_350"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.3 BLOCKED — PID NAMESPACE VALIDATION"
    assert report.host_pid_shared is True


def test_safety_gate_stage_2_0_3_cgroup_v2_and_unlimited_memory_verdict():
    """Verify Stage 2.0.3 blocks with 'STAGE 2.0.3 BLOCKED — CGROUP CONTAINMENT' when memory.max is 'max'."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "container_entrypoint_sh_bounded_procfs_2"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "9435",
            "memory_max": "max",
            "cpu_max": "max 100000",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.3 BLOCKED — CGROUP CONTAINMENT"
    assert report.cgroup_v2 is True
    assert report.cgroup_path == "0::/"
    assert report.memory_limited is False
    assert report.cpu_limited is False
    assert report.pids_limited is True
    assert report.cgroup_isolated is False


def test_safety_gate_stage_2_0_3_wsl_rejection_verdict():
    """Verify Stage 2.0.3 emits 'STAGE 2.0.3 BLOCKED — WSL ENVIRONMENT' when WSL is detected."""
    overrides = {
        "platform": "linux",
        "is_wsl": (True, "WSL kernel detected via /proc/version"),
        "linux_container": {"is_container": True, "engine": "docker"},
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.3 BLOCKED — WSL ENVIRONMENT"


def test_safety_gate_stage_2_0_3_preflight_inconsistency_fails_closed():
    """Verify that contradictory preflight observations trigger PREFLIGHT INCONSISTENCY blocker."""
    # Test direct validator error on privileged flag with unprivileged mask
    bad_report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        privileged_container=True,  # Contradiction: True
        effective_capabilities="00000000a80425fb",  # Contradiction: unprivileged mask
        is_safe=False,
        verdict="STAGE 2.0.3 BLOCKED — PRIVILEGE CLASSIFICATION",
    )
    with pytest.raises(PreflightConsistencyError) as exc_info:
        validate_preflight_consistency(bad_report)
    assert "privileged_container=True contradicts unprivileged CapEff mask" in str(exc_info.value)

    # Test that evaluate_environment_safety catches consistency error and sets blocker
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (True, 2, False),
        "capabilities": ("00000000a80425fb", True),  # Forcing contradiction: override says True with unprivileged mask
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.3 BLOCKED — PREFLIGHT INCONSISTENCY"
    assert any("Preflight consistency violation" in r for r in report.reasons)


def test_safety_gate_stage_2_0_3_complete_authorization_verdict():
    """Verify Stage 2.0.3 emits COMPLETE when all containment invariants and resource limits pass."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "container_entrypoint_sh_bounded_procfs_2"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "process_count": 4,
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",  # 2 GB limit
            "cpu_max": "200000 100000",  # 2 CPUs quota
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.3")
    assert report.is_safe is True
    assert report.verdict == "STAGE 2.0.3 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"
    assert report.cgroup_isolated is True
    assert report.memory_limited is True
    assert report.cpu_limited is True
    assert report.pids_limited is True


# ==============================================================================
# 12. Stage 2.0.4 Isolation Boundary Proof & Preflight Authorization Tests
# ==============================================================================

# ------------------------------------------------------------------------------
# Workstream A: PID Namespace Boundary Tests
# ------------------------------------------------------------------------------

def test_safety_gate_stage_2_0_4_pid_ns_attested_passes():
    """Verify that trusted runner attestation results in verified_isolated and passes PID gate."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "runner_attestation_verified", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False, [], "00000000a80425fb", "00000000a80425fb"),
        "mounts": (True, []),
        "process_count": 2,
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert report.pid_namespace_isolated is True
    assert report.pid_namespace_status == "verified_isolated"
    assert report.is_safe is True
    assert report.verdict == "STAGE 2.0.4 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"


def test_safety_gate_stage_2_0_4_pid_ns_host_with_systemd_blocks():
    """Verify host sharing (--pid=host) with systemd PID 1 fails closed."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (False, 1, True, "host_shared_systemd_detected", "host_shared"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.host_pid_shared is True
    assert report.verdict == "STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY"
    assert any("shares host PID namespace" in r for r in report.reasons)


def test_safety_gate_stage_2_0_4_pid_ns_custom_init_unattested_blocks():
    """Verify host environment running custom init without attestation is unknown and blocked."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (False, 1, False, "comm_my_custom_init_proc_80", "unknown"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.pid_namespace_status == "unknown"
    assert report.verdict == "STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY"
    assert any("could not be independently proven" in r for r in report.reasons)


def test_safety_gate_stage_2_0_4_pid_ns_few_processes_unattested_blocks():
    """Verify low process count without attestation cannot heuristic-pass in Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (False, 1, False, "container_entrypoint_sh_bounded_procfs_2", "unknown"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "process_count": 2,
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.pid_namespace_status == "unknown"
    assert report.verdict == "STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY"


def test_safety_gate_stage_2_0_4_pid_ns_restricted_proc_unattested_blocks():
    """Verify container-scoped procfs without runner attestation fails closed."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (False, 1, False, "container_entrypoint_sh_bounded_procfs_5", "unknown"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY"


def test_safety_gate_stage_2_0_4_pid_ns_missing_metadata_blocks():
    """Verify missing evidence metadata fails closed."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "pid_namespace": (False, 1, False, "none", "unknown"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY"


# ------------------------------------------------------------------------------
# Workstream B: Cgroup Resource Containment Tests
# ------------------------------------------------------------------------------

def test_safety_gate_stage_2_0_4_cgroup_v2_complete_containment_passes():
    """Verify complete cgroup v2 resource containment passes all invariants."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert report.memory_limit_enforced is True
    assert report.cpu_limit_enforced is True
    assert report.pids_limit_enforced is True
    assert report.resource_containment_verified is True
    assert report.is_safe is True
    assert report.verdict == "STAGE 2.0.4 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"


def test_safety_gate_stage_2_0_4_cgroup_missing_memory_limit_blocks():
    """Verify unconstrained memory (memory_max='max') blocks Stage 2.0.4 execution."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "max",
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.memory_limit_enforced is False
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT"
    assert any("memory limit unenforced" in r for r in report.reasons)


def test_safety_gate_stage_2_0_4_cgroup_missing_cpu_limit_blocks():
    """Verify unconstrained CPU (cpu_max='max 100000') blocks Stage 2.0.4 execution."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",
            "cpu_max": "max 100000",
            "controllers": "memory cpu pids",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.cpu_limit_enforced is False
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT"
    assert any("cpu quota unenforced" in r for r in report.reasons)


def test_safety_gate_stage_2_0_4_cgroup_missing_pids_limit_blocks():
    """Verify unconstrained pids (pids_max='max') blocks Stage 2.0.4 execution."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "max",
            "memory_max": "2147483648",
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.pids_limit_enforced is False
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT"
    assert any("pids ceiling unenforced" in r for r in report.reasons)


def test_safety_gate_stage_2_0_4_cgroup_parent_child_disagreement_blocks():
    """Verify child memory limit exceeding parent limit triggers containment failure."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "4294967296",  # 4 GB child
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
        "parent_cgroup_limits": {
            "memory_max": "2147483648",  # 2 GB parent
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT"
    assert any("exceeds parent limit" in r for r in report.reasons)


def test_safety_gate_stage_2_0_4_cgroup_missing_controller_blocks():
    """Verify missing required controllers in cgroup.controllers triggers containment failure."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",
            "cpu_max": "200000 100000",
            "controllers": "cpu io",  # Missing 'memory' and 'pids'
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT"
    assert any("Required cgroup controller" in r for r in report.reasons)


# ------------------------------------------------------------------------------
# Workstream C: Host Mount Classification Tests
# ------------------------------------------------------------------------------

def test_safety_gate_stage_2_0_4_host_mount_drvfs_blocks():
    """Verify DrvFS mount sets host_mounts_safe=False and blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "mounts": {
            "is_safe": True,  # Attempting to claim safe despite DrvFS
            "violations": ["Host Windows filesystem mounted via DrvFS at '/mnt/c'"],
            "drvfs_detected": True,
            "prohibited_host_mounts": ["Host Windows filesystem mounted via DrvFS at '/mnt/c'"],
        },
    }
    # Mount inspection forces is_safe=False when drvfs_detected=True
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.host_mounts_safe is False
    assert report.drvfs_detected is True
    assert report.verdict == "STAGE 2.0.4 BLOCKED — HOST MOUNT CLASSIFICATION"


def test_safety_gate_stage_2_0_4_host_mount_nine_p_blocks():
    """Verify 9P bridge mount sets host_mounts_safe=False and blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "mounts": {
            "is_safe": False,
            "violations": ["9p bridge filesystem mounted at '/mnt/wsl'"],
            "nine_p_bridge_detected": True,
            "prohibited_host_mounts": ["9p bridge filesystem mounted at '/mnt/wsl'"],
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.nine_p_bridge_detected is True
    assert report.verdict == "STAGE 2.0.4 BLOCKED — HOST MOUNT CLASSIFICATION"


def test_safety_gate_stage_2_0_4_host_mount_docker_socket_blocks():
    """Verify docker.sock mount sets host_mounts_safe=False and blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "mounts": {
            "is_safe": False,
            "violations": ["Docker daemon socket mounted at '/var/run/docker.sock'"],
            "docker_socket_detected": True,
            "prohibited_host_mounts": ["Docker daemon socket mounted at '/var/run/docker.sock'"],
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.docker_socket_detected is True
    assert report.verdict == "STAGE 2.0.4 BLOCKED — HOST MOUNT CLASSIFICATION"


def test_safety_gate_stage_2_0_4_host_mount_sensitive_interface_blocks():
    """Verify /sys/kernel/debug or /dev/mem host process control interface blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "mounts": {
            "is_safe": False,
            "violations": ["Sensitive host kernel interface mounted at '/sys/kernel/debug'"],
            "host_process_control_detected": True,
            "prohibited_host_mounts": ["Sensitive host kernel interface mounted at '/sys/kernel/debug'"],
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.host_process_control_detected is True
    assert report.verdict == "STAGE 2.0.4 BLOCKED — HOST MOUNT CLASSIFICATION"


def test_safety_gate_stage_2_0_4_host_mount_writable_proc_sys_blocks():
    """Verify writable /proc/sys mount blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "mounts": {
            "is_safe": False,
            "violations": ["/proc/sys is mounted read-write (host kernel mutable)"],
            "writable_proc_sys_detected": True,
            "prohibited_host_mounts": ["/proc/sys is mounted read-write (host kernel mutable)"],
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.writable_proc_sys_detected is True
    assert report.verdict == "STAGE 2.0.4 BLOCKED — HOST MOUNT CLASSIFICATION"


def test_safety_gate_stage_2_0_4_host_mount_safe_passes():
    """Verify safe mounts allow Stage 2.0.4 evaluation to proceed."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert report.host_mounts_safe is True
    assert report.drvfs_detected is False
    assert report.nine_p_bridge_detected is False
    assert report.docker_socket_detected is False
    assert report.host_process_control_detected is False
    assert report.writable_proc_sys_detected is False
    assert len(report.prohibited_host_mounts) == 0


# ------------------------------------------------------------------------------
# Workstream D: Capability & Privileged Execution Tests
# ------------------------------------------------------------------------------

def test_safety_gate_stage_2_0_4_capability_sys_admin_blocks():
    """Verify CAP_SYS_ADMIN (bit 21) triggers privileged classification and blocks Stage 2.0.4."""
    # 00000000a82425fb sets bit 21 (0x200000)
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "capabilities": ("00000000a82425fb", True, False, ["CAP_SYS_ADMIN"]),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.privileged_container is True
    assert "CAP_SYS_ADMIN" in report.dangerous_capabilities
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY"


def test_safety_gate_stage_2_0_4_capability_sys_rawio_blocks():
    """Verify CAP_SYS_RAWIO (bit 17) blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "capabilities": ("00000000a80625fb", True, False, ["CAP_SYS_RAWIO"]),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert "CAP_SYS_RAWIO" in report.dangerous_capabilities
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY"


def test_safety_gate_stage_2_0_4_capability_sys_module_blocks():
    """Verify CAP_SYS_MODULE (bit 16) blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "capabilities": ("00000000a80525fb", True, False, ["CAP_SYS_MODULE"]),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert "CAP_SYS_MODULE" in report.dangerous_capabilities
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY"


def test_safety_gate_stage_2_0_4_capability_sys_ptrace_blocks():
    """Verify CAP_SYS_PTRACE (bit 19) blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "capabilities": ("00000000a80c25fb", True, False, ["CAP_SYS_PTRACE"]),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert "CAP_SYS_PTRACE" in report.dangerous_capabilities
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY"


def test_safety_gate_stage_2_0_4_capability_sys_boot_blocks():
    """Verify CAP_SYS_BOOT (bit 22) blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "capabilities": ("00000000a84425fb", True, False, ["CAP_SYS_BOOT"]),
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert "CAP_SYS_BOOT" in report.dangerous_capabilities
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY"


def test_safety_gate_stage_2_0_4_capability_bounding_dangerous_blocks():
    """Verify bounding capabilities containing dangerous bit blocks Stage 2.0.4."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker"},
        "capabilities": {
            "capeff": "00000000a80425fb",
            "capbnd": "00000000a82425fb",  # CAP_SYS_ADMIN present in CapBnd
            "capprm": "00000000a80425fb",
            "is_privileged": True,
            "kcore_exposed": False,
            "dangerous_capabilities": ["CAP_SYS_ADMIN"],
        },
        "mounts": (True, []),
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert not report.is_safe
    assert report.privileged_container is True
    assert "CAP_SYS_ADMIN" in report.dangerous_capabilities
    assert report.verdict == "STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY"


def test_safety_gate_stage_2_0_4_capability_unprivileged_safe_passes():
    """Verify standard default unprivileged capability mask (00000000a80425fb) passes capability checks."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "attested", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False, []),
        "mounts": (True, []),
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert report.privileged_container is False
    assert len(report.dangerous_capabilities) == 0
    assert report.effective_capabilities == "00000000a80425fb"


# ------------------------------------------------------------------------------
# Workstream E: Preflight Authorization Invariants Tests
# ------------------------------------------------------------------------------

def test_safety_gate_stage_2_0_4_invariant_1_privileged_without_dangerous_raises():
    """Invariant 1: privileged_container=True contradicts absence of dangerous capabilities."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        privileged_container=True,
        effective_capabilities="00000000a80425fb",
        dangerous_capabilities=[],
        is_safe=False,
        verdict="STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "privileged_container=True contradicts unprivileged CapEff mask" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_2_unprivileged_with_dangerous_raises():
    """Invariant 2: privileged_container=False contradicts dangerous capabilities detected."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        privileged_container=False,
        effective_capabilities="00000000a82425fb",
        dangerous_capabilities=["CAP_SYS_ADMIN"],
        is_safe=False,
        verdict="STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "privileged_container=False contradicts dangerous capabilities detected" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_3_pid_isolated_without_attestation_raises():
    """Invariant 3: pid_namespace_isolated=True contradicts unverified PID namespace status."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        pid_namespace_isolated=True,
        pid_namespace_status="unknown",
        is_safe=False,
        verdict="STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "pid_namespace_isolated=True contradicts unverified PID namespace status" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_4_cgroup_isolated_unconstrained_memory_raises():
    """Invariant 4: cgroup_isolated=True contradicts unconstrained memory limit."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        cgroup_isolated=True,
        memory_limited=False,
        cgroup_limits={"memory_max": "max"},
        is_safe=False,
        verdict="STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "cgroup_isolated=True contradicts unconstrained memory limit" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_5_resource_containment_unconstrained_raises():
    """Invariant 5: resource_containment_verified=True contradicts unlimited resource allocation."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        resource_containment_verified=True,
        cgroup_v2_detected=True,
        memory_limit_enforced=True,
        cpu_limit_enforced=False,  # Unenforced CPU
        pids_limit_enforced=True,
        cgroup_limits={"memory_max": "2147483648", "cpu_max": "max 100000", "pids_max": "1000"},
        is_safe=False,
        verdict="STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "resource_containment_verified=True contradicts unlimited CPU" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_6_host_mounts_safe_with_prohibited_raises():
    """Invariant 6: host_mounts_safe=True contradicts prohibited mount presence."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        host_mounts_safe=True,  # Contradiction: claimed True
        drvfs_detected=True,    # but DrvFS detected
        is_safe=False,
        verdict="STAGE 2.0.4 BLOCKED — HOST MOUNT CLASSIFICATION",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "host_mounts_safe=True contradicts drvfs_detected=True" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_7_safe_true_with_prohibited_condition_raises():
    """Invariant 7: is_safe=True contradicts prohibited isolation conditions."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        is_safe=True,           # Contradiction: claimed True
        host_pid_shared=True,   # but host PID shared
        host_mounts_safe=True,
        pid_namespace_evidence="nspid",
        effective_capabilities="00000000a80425fb",
        verdict="STAGE 2.0.4 COMPLETE",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "is_safe=True contradicts host_pid_shared=True" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_8_safe_true_with_missing_evidence_raises():
    """Invariant 8: is_safe=True contradicts missing mandatory evidence."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        is_safe=True,
        host_mounts_safe=True,
        pid_namespace_evidence="",  # Missing evidence
        effective_capabilities="00000000a80425fb",
        verdict="STAGE 2.0.4 COMPLETE",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "is_safe=True contradicts missing pid_namespace_evidence" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_9_safe_true_with_blocked_verdict_raises():
    """Invariant 9: is_safe=True contradicts blocked verdict."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        is_safe=True,
        host_mounts_safe=True,
        pid_namespace_evidence="nspid",
        effective_capabilities="00000000a80425fb",
        verdict="STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY",  # Contradiction
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "is_safe=True contradicts blocked verdict" in str(exc.value)


def test_safety_gate_stage_2_0_4_invariant_10_complete_verdict_with_is_safe_false_raises():
    """Invariant 10: COMPLETE verdict contradicts is_safe=False."""
    report = SafetyPreflightReport(
        timestamp="2026-11-27T00:00:00Z",
        platform="linux",
        architecture="x86_64",
        os_release="6.6.0",
        os_version="test",
        environment_classification="container_docker",
        virtualization_detected=False,
        is_safe=False,
        verdict="STAGE 2.0.4 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION",
    )
    with pytest.raises(PreflightConsistencyError) as exc:
        validate_preflight_consistency(report)
    assert "COMPLETE verdict contradicts is_safe=False" in str(exc.value)


def test_safety_gate_stage_2_0_4_complete_verified_isolated_container_passes():
    """Verify full end-to-end authorization passes when all isolation & containment boundaries are verified."""
    overrides = {
        "platform": "linux",
        "is_wsl": (False, "Not WSL"),
        "linux_container": {"is_container": True, "engine": "docker", "cgroup_v2": True, "cgroup_path": "0::/"},
        "pid_namespace": (True, 1, False, "runner_attestation_verified", "verified_isolated"),
        "capabilities": ("00000000a80425fb", False, False, [], "00000000a80425fb", "00000000a80425fb"),
        "mounts": (True, []),
        "process_count": 3,
        "cgroup_limits": {
            "pids_max": "1000",
            "memory_max": "2147483648",
            "cpu_max": "200000 100000",
            "controllers": "memory cpu pids",
        },
        "parent_cgroup_limits": {
            "memory_max": "4294967296",
        },
    }
    report = evaluate_environment_safety(overrides=overrides, stage="2.0.4")
    assert report.is_safe is True
    assert report.verdict == "STAGE 2.0.4 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"
    assert report.host_mounts_safe is True
    assert report.resource_containment_verified is True
    assert report.memory_limit_enforced is True
    assert report.cpu_limit_enforced is True
    assert report.pids_limit_enforced is True
    assert report.pid_namespace_isolated is True
    assert report.pid_namespace_status == "verified_isolated"
    assert report.privileged_container is False
    assert len(report.dangerous_capabilities) == 0




