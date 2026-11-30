# Phase 2F Real-Process Soak Test Harness

**Location:** `services/browser/tests/phase2f/real_process/`  
**Purpose:** Production-faithful real-process load, stress, and 1,800-second soak testing for the Browser Worker Pool architecture.  
**Phase:** Phase 2F Gate A Remediation (Stage 1.1 Hardened).  
**Status:** Certified Ready for Stage 2 Authorization Review.  

---

## 1. Overview

This harness replaces synthetic in-process mocks with genuine operating-system process validation:
1. **Real Subprocesses:** Spawns real Python worker subprocesses running `python -m services.browser.src.worker.worker_server`.
2. **Real Loopback HTTP IPC:** Communicates with worker endpoints over kernel-allocated ephemeral TCP ports using `httpx.AsyncClient` and `X-Worker-Token`.
3. **Real Chromium & Playwright:** Workers initialize a real Playwright driver and launch real Chromium headless browser engines.
4. **Real Context & Page Isolation:** Sessions create independent `BrowserContext` and `Page` instances, navigating to a local deterministic loopback HTML test page.
5. **Exact Process Tree Footprint:** Profiles exact OS resident set size (Working Set), private committed bytes (`PrivateUsage`), Linux PSS, Chromium descendant processes, host available memory, and CPU utilization without `psutil`.
6. **Kernel-Grade Process Safety:** Enforces positive process ownership validation with 64-bit integer creation identities (`FILETIME` / starttime ticks) and persistent OS process handles (`HANDLE` / `pidfd`) to eliminate PID-reuse hazards.

---

## 2. Component Structure

| File | Purpose |
| :--- | :--- |
| [`process_registry.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/process_registry.py) | Tracks positive ownership metadata (`test_run_id`, PID, parent PID, `raw_create_identity`, persistent OS handle, role). Enforces strict 7-step fail-closed pre-kill revalidation. |
| [`process_tree_monitor.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/process_tree_monitor.py) | Discovers Chromium descendant processes via OS process snapshots. Formally decouples Working Set (shared) from Private Committed Bytes (strictly unshared) and Linux PSS. Robust procfs parsing handling spaces and parentheses in process names. |
| [`test_environment.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/test_environment.py) | Embeds an in-process loopback HTTP server serving deterministic HTML/DOM test assets. Manages isolated `BrowserManager` configuration. |
| [`resource_sampler.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/resource_sampler.py) | Samples telemetry at 15-second intervals. Tracks admission events (`ALLOCATION_SUCCESS`, `EXPECTED_CAPACITY_REJECTION`, `UNEXPECTED_ALLOCATION_FAILURE`), computes percentiles, and exports JSON / Markdown reports. |
| [`session_churn.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/session_churn.py) | Orchestrates controlled session creation, page navigation, DOM interaction, cookie isolation verification, and clean release. |
| [`soak_controller.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/soak_controller.py) | Controls the 7-phase workload lifecycle, executes deterministic queue saturation validation ($10\text{ active} + 5\text{ queued} \rightarrow 16\text{th rejected}$), enforces worker recycling verification, and triggers hard-stop safety boundaries. |
| [`test_real_process_soak.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/test_real_process_soak.py) | Primary pytest soak test module. Guarded by safety flag `PHASE_2F_ENABLE_REAL_PROCESS_SOAK=true`. |
| [`test_harness_components.py`](file:///C:/Users/Dell/Desktop/voicebot/services/browser/tests/phase2f/real_process/test_harness_components.py) | 19 pure in-memory unit tests validating registry, ownership, monitor, server, sampler, and controller logic. |

---

## 3. Safety Guard & Execution Rules

To prevent accidental invocation during standard CI or unit test runs:
- `test_real_process_30min_soak` is skipped by default unless `PHASE_2F_ENABLE_REAL_PROCESS_SOAK=true` is explicitly set.
- Stage 1 and 1.1 are restricted to design, implementation, and pure unit validation.
- The 1,800-second soak execution is strictly held pending explicit Stage 2 authorization.
- Zero modifications to production source under `services/browser/src/`.
- `ENABLE_BROWSER_WORKER_POOL=false` remains intact as global default.

---

## 4. Test Execution (Pure Unit Validation)

To execute the pure unit tests validating harness components:
```bash
.venv\Scripts\pytest -v services/browser/tests/phase2f/real_process/test_harness_components.py
```
Expected result: **19 passed in < 1.0s.**
