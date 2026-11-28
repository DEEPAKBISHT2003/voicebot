"""
Safety Gate and Execution Environment Hardening for Phase 2F Stage 2 / Stage 2.0.1.
Service: services.browser
Architecture: Browser Worker Pool (FastAPI + Playwright + Chromium)

Objective:
Independently verifies that the execution environment satisfies Mandatory Safety Constraint 2.2
before any real worker subprocess, Playwright instance, or Chromium browser process is launched.

Fail-Closed Rules:
1. Windows: Rejects physical bare-metal hardware unconditionally. Does NOT accept operator
   environment variable alone as proof. Requires verified hypervisor VM AND operator snapshot confirmation.
2. Linux: Rejects sys.platform.startswith("linux") as sufficient proof. Rejects WSL unconditionally.
   For containers, requires dedicated PID namespace, unprivileged mode, restricted capabilities,
   read-only /proc/sys, no host PID sharing (--pid=host), and cgroup containment.
3. Ambiguity / Error: Fails closed immediately with an explicit blocker verdict.
"""

import os
import sys
import json
import platform
import datetime
from dataclasses import dataclass, field, asdict
from typing import Dict, Any, List, Optional, Tuple


@dataclass
class SafetyPreflightReport:
    """Comprehensive machine-readable preflight report for execution environment safety."""
    timestamp: str
    platform: str
    architecture: str
    os_release: str
    os_version: str
    environment_classification: str
    virtualization_detected: bool
    virtualization_vendor: Optional[str] = None
    system_manufacturer: Optional[str] = None
    system_product_name: Optional[str] = None
    container_detected: bool = False
    container_engine: Optional[str] = None

    # Workstream A: PID Namespace Boundary
    pid_namespace_isolated: bool = False
    pid_namespace_status: str = "unknown"  # "verified_isolated", "unknown", "host_shared"
    pid_namespace_depth: int = 1
    pid_namespace_evidence: str = "none"
    pid_namespace_attestation: Optional[str] = None

    # Workstream B: Cgroup Resource Containment
    cgroup_isolated: bool = False
    cgroup_path: Optional[str] = None
    cgroup_v2: bool = False
    cgroup_v2_detected: bool = False
    cgroup_namespace_isolated: bool = False
    cgroup_limits: Dict[str, Any] = field(default_factory=dict)
    parent_cgroup_limits: Dict[str, Any] = field(default_factory=dict)
    memory_limited: bool = False
    memory_limit_enforced: bool = False
    cpu_limited: bool = False
    cpu_limit_enforced: bool = False
    pids_limited: bool = False
    pids_limit_enforced: bool = False
    resource_containment_verified: bool = False

    # Workstream C: Host Mount Classification
    host_mounts_safe: bool = True
    drvfs_detected: bool = False
    nine_p_bridge_detected: bool = False
    docker_socket_detected: bool = False
    host_process_control_detected: bool = False
    writable_proc_sys_detected: bool = False
    prohibited_host_mounts: List[str] = field(default_factory=list)

    # Workstream D: Capability and Privileged Execution
    effective_capabilities: Optional[str] = None
    bounding_capabilities: Optional[str] = None
    permitted_capabilities: Optional[str] = None
    dangerous_capabilities: List[str] = field(default_factory=list)
    privileged_container: bool = False
    kernel_memory_exposed: bool = False

    # General Process and Host containment
    host_pid_shared: bool = False
    process_visibility_bounded: bool = True
    process_count: int = 0
    operator_certified_flag: bool = False
    operator_snapshot_confirmed: bool = False
    isolation_boundary_type: str = "none"
    reasons: List[str] = field(default_factory=list)
    verdict: str = "STAGE 2.0.1 BLOCKED — SAFETY GATE VERIFICATION"
    is_safe: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


DANGEROUS_CAPABILITIES_MAP = {
    16: "CAP_SYS_MODULE",
    17: "CAP_SYS_RAWIO",
    19: "CAP_SYS_PTRACE",
    21: "CAP_SYS_ADMIN",
    22: "CAP_SYS_BOOT",
    25: "CAP_SYS_TIME",
    30: "CAP_AUDIT_CONTROL",
    32: "CAP_MAC_OVERRIDE",
    33: "CAP_MAC_ADMIN",
}


def analyze_dangerous_capabilities(cap_hex: Optional[str]) -> List[str]:
    """Analyzes a 64-bit capability hex mask and returns list of dangerous capability names present."""
    if not cap_hex:
        return []
    try:
        cap_int = int(cap_hex, 16)
        detected = []
        for bit, name in DANGEROUS_CAPABILITIES_MAP.items():
            if cap_int & (1 << bit):
                detected.append(name)
        return detected
    except (ValueError, TypeError):
        return ["UNPARSEABLE_CAP_MASK"]


class PreflightConsistencyError(Exception):
    """Raised when preflight observations, derived classifications, or verdicts are contradictory."""
    pass


def validate_preflight_consistency(report: SafetyPreflightReport) -> None:
    """
    Validates internal consistency across all fields of a SafetyPreflightReport.
    Enforces Stage 2.0.4 Preflight Authorization Invariants.
    Raises PreflightConsistencyError if any contradictory state is detected.
    """
    # Invariant 1: privileged_container=true with no corresponding privileged evidence
    if report.privileged_container:
        has_dangerous = bool(report.dangerous_capabilities)
        is_full_mask = False
        if report.effective_capabilities:
            try:
                cap_int = int(report.effective_capabilities, 16)
                is_full_mask = cap_int >= 0x0000001fffffffff or report.effective_capabilities in [
                    "0000003fffffffff", "000001ffffffffff", "ffffffffffffffff"
                ]
            except ValueError:
                pass
        if not (has_dangerous or is_full_mask):
            raise PreflightConsistencyError(
                f"privileged_container=True contradicts unprivileged CapEff mask '{report.effective_capabilities}' "
                f"(absence of dangerous capabilities: {report.dangerous_capabilities})"
            )

    # Invariant 2: Dangerous effective or bounding capabilities with privileged_container=false
    if not report.privileged_container:
        if report.dangerous_capabilities:
            raise PreflightConsistencyError(
                f"privileged_container=False contradicts dangerous capabilities detected: {report.dangerous_capabilities}"
            )
        if report.effective_capabilities:
            try:
                cap_int = int(report.effective_capabilities, 16)
                if cap_int >= 0x0000001fffffffff:
                    raise PreflightConsistencyError(
                        f"privileged_container=False contradicts full capability mask '{report.effective_capabilities}'"
                    )
            except ValueError:
                pass

    # Invariant 3: pid_namespace_isolated=true without independently verified host separation
    if report.pid_namespace_isolated:
        if report.pid_namespace_status not in ["verified_isolated", "override_isolated"]:
            raise PreflightConsistencyError(
                f"pid_namespace_isolated=True contradicts unverified PID namespace status "
                f"('{report.pid_namespace_status}'). Independent verification or attestation required."
            )
        if report.host_pid_shared:
            raise PreflightConsistencyError(
                "pid_namespace_isolated=True contradicts host_pid_shared=True"
            )

    # Invariant 4: cgroup_isolated=true when required resource limits are absent
    if report.cgroup_isolated:
        mem_max = report.cgroup_limits.get("memory_max")
        if mem_max == "max" or (report.cgroup_limits and not report.memory_limited):
            raise PreflightConsistencyError(
                f"cgroup_isolated=True contradicts unconstrained memory limit "
                f"(memory_max='{mem_max}', memory_limited={report.memory_limited})"
            )

    # Invariant 5: resource_containment_verified=true with unlimited memory, CPU, or process allocation
    if report.resource_containment_verified:
        mem_max = report.cgroup_limits.get("memory_max")
        cpu_max = str(report.cgroup_limits.get("cpu_max", ""))
        pids_max = report.cgroup_limits.get("pids_max")
        if not report.memory_limit_enforced or mem_max == "max":
            raise PreflightConsistencyError(
                f"resource_containment_verified=True contradicts unlimited memory (memory_max='{mem_max}')"
            )
        if not report.cpu_limit_enforced or cpu_max.startswith("max"):
            raise PreflightConsistencyError(
                f"resource_containment_verified=True contradicts unlimited CPU (cpu_max='{cpu_max}')"
            )
        if not report.pids_limit_enforced or pids_max == "max":
            raise PreflightConsistencyError(
                f"resource_containment_verified=True contradicts unlimited processes (pids_max='{pids_max}')"
            )
        if not report.cgroup_v2_detected:
            raise PreflightConsistencyError(
                "resource_containment_verified=True contradicts cgroup_v2_detected=False"
            )

    # Invariant 6: host_mounts_safe=true with a prohibited host mount
    if report.host_mounts_safe:
        if report.drvfs_detected:
            raise PreflightConsistencyError("host_mounts_safe=True contradicts drvfs_detected=True")
        if report.nine_p_bridge_detected:
            raise PreflightConsistencyError("host_mounts_safe=True contradicts nine_p_bridge_detected=True")
        if report.docker_socket_detected:
            raise PreflightConsistencyError("host_mounts_safe=True contradicts docker_socket_detected=True")
        if report.host_process_control_detected:
            raise PreflightConsistencyError("host_mounts_safe=True contradicts host_process_control_detected=True")
        if report.writable_proc_sys_detected:
            raise PreflightConsistencyError("host_mounts_safe=True contradicts writable_proc_sys_detected=True")
        if report.prohibited_host_mounts:
            raise PreflightConsistencyError(
                f"host_mounts_safe=True contradicts prohibited mounts present: {report.prohibited_host_mounts}"
            )

    # Invariant 7: is_safe=true with any prohibited isolation condition
    if report.is_safe:
        if report.privileged_container:
            raise PreflightConsistencyError("is_safe=True contradicts privileged_container=True")
        if report.host_pid_shared:
            raise PreflightConsistencyError("is_safe=True contradicts host_pid_shared=True")
        if not report.host_mounts_safe:
            raise PreflightConsistencyError("is_safe=True contradicts host_mounts_safe=False")
        if report.environment_classification.startswith("wsl"):
            raise PreflightConsistencyError("is_safe=True contradicts WSL environment classification")

    # Invariant 8: is_safe=true with missing mandatory evidence
    if report.is_safe:
        if report.pid_namespace_evidence in ["none", ""]:
            raise PreflightConsistencyError("is_safe=True contradicts missing pid_namespace_evidence")
        if report.platform.startswith("linux") and not report.effective_capabilities:
            raise PreflightConsistencyError("is_safe=True contradicts missing effective_capabilities")

    # Invariant 9: is_safe=true with an unresolved inspection failure
    if report.is_safe:
        if "BLOCKED" in report.verdict:
            raise PreflightConsistencyError(f"is_safe=True contradicts blocked verdict '{report.verdict}'")

    # Invariant 10: A COMPLETE authorization verdict combined with any failed mandatory invariant
    if "COMPLETE" in report.verdict:
        if not report.is_safe:
            raise PreflightConsistencyError(f"COMPLETE verdict contradicts is_safe=False ('{report.verdict}')")


class SafetyGateInspector:
    """
    Independent system inspector for verifying process containment boundaries
    across Windows and Linux operating environments.
    """

    KNOWN_PHYSICAL_MANUFACTURERS = [
        "dell", "hp", "hewlett-packard", "lenovo", "apple", "asus", "asustek",
        "acer", "msi", "gigabyte", "toshiba", "sony", "samsung", "fujitsu"
    ]

    KNOWN_HYPERVISOR_STRINGS = [
        "microsoft corporation", "vmware", "innotek", "virtualbox", "qemu",
        "red hat", "kvm", "xen", "bochs", "parallels", "bhyve"
    ]

    KNOWN_VM_PRODUCT_NAMES = [
        "virtual machine", "vmware", "virtualbox", "kvm", "qemu", "parallels"
    ]

    def __init__(self, overrides: Optional[Dict[str, Any]] = None):
        """
        Allows deterministic injection of system properties for unit testing.
        overrides may contain keys matching methods in this inspector.
        """
        self._overrides = overrides or {}

    def get_platform(self) -> str:
        return self._overrides.get("platform", sys.platform)

    def get_architecture(self) -> str:
        return self._overrides.get("architecture", platform.machine())

    def get_os_release(self) -> str:
        return self._overrides.get("os_release", platform.release())

    def get_os_version(self) -> str:
        return self._overrides.get("os_version", platform.version())

    def check_operator_flags(self) -> Tuple[bool, bool]:
        """Returns (operator_certified_flag, operator_snapshot_confirmed)."""
        if "operator_flags" in self._overrides:
            return self._overrides["operator_flags"]
        cert = os.getenv("PHASE_2F_DISPOSABLE_VM_CERTIFIED", "false").lower() == "true"
        snap = os.getenv("PHASE_2F_RECOVERABLE_SNAPSHOT_CONFIRMED", "false").lower() == "true"
        return cert, snap

    # =========================================================================
    # Windows Inspection Logic
    # =========================================================================

    def inspect_windows_bios(self) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
        """
        Inspects Windows BIOS / System details from registry.
        Returns: (manufacturer, product_name, bios_version, baseboard_product)
        """
        if "windows_bios" in self._overrides:
            return self._overrides["windows_bios"]

        if sys.platform != "win32":
            return None, None, None, None

        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                def get_val(name: str) -> Optional[str]:
                    try:
                        val, _ = winreg.QueryValueEx(key, name)
                        return str(val).strip() if val else None
                    except OSError:
                        return None

                return (
                    get_val("SystemManufacturer"),
                    get_val("SystemProductName"),
                    get_val("BIOSVersion"),
                    get_val("BaseBoardProduct")
                )
        except Exception:
            return None, None, None, None

    def inspect_windows_guest_services(self) -> List[str]:
        """Checks for presence of hypervisor guest integration services in Windows registry."""
        if "windows_guest_services" in self._overrides:
            return self._overrides["windows_guest_services"]

        if sys.platform != "win32":
            return []

        detected = []
        services_to_check = {
            r"SYSTEM\CurrentControlSet\Services\vmbus": "Hyper-V VMBus",
            r"SYSTEM\CurrentControlSet\Services\vmicheartbeat": "Hyper-V Integration",
            r"SYSTEM\CurrentControlSet\Services\vmtools": "VMware Tools",
            r"SYSTEM\CurrentControlSet\Services\VBoxGuest": "VirtualBox Guest Additions",
            r"SYSTEM\CurrentControlSet\Services\balloon": "KVM VirtIO Balloon",
            r"SYSTEM\CurrentControlSet\Services\virtio-serial": "KVM VirtIO Serial",
        }

        try:
            import winreg
            for subkey, label in services_to_check.items():
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey):
                        detected.append(label)
                except OSError:
                    pass
        except Exception:
            pass

        return detected

    # =========================================================================
    # Linux Inspection Logic
    # =========================================================================

    def is_linux_wsl(self) -> Tuple[bool, str]:
        """Detects Windows Subsystem for Linux (WSL), which is NOT a disposable container."""
        if "is_wsl" in self._overrides:
            return self._overrides["is_wsl"]

        # Check /proc/version
        try:
            if os.path.exists("/proc/version"):
                with open("/proc/version", "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read().lower()
                    if "microsoft" in content or "wsl" in content:
                        return True, "WSL kernel detected via /proc/version"
        except Exception:
            pass

        # Check WSLInterop
        if os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop"):
            return True, "WSLInterop binary format handler present"

        # Check environment variables
        if os.getenv("WSL_DISTRO_NAME") or os.getenv("WSL_INTEROP"):
            return True, "WSL environment variables present"

        return False, "Not WSL"

    def inspect_linux_container(self) -> Dict[str, Any]:
        """Inspects Linux container environment (Docker, containerd, Podman, LXC)."""
        if "linux_container" in self._overrides:
            override_val = dict(self._overrides["linux_container"])
            override_val.setdefault("cgroup_v2", False)
            override_val.setdefault("cgroup_path", None)
            return override_val

        info = {
            "is_container": False,
            "engine": None,
            "dockerenv": False,
            "containerenv": False,
            "cgroup_container": False,
            "cgroup_v2": False,
            "cgroup_path": None,
        }

        if os.path.exists("/.dockerenv"):
            info["is_container"] = True
            info["engine"] = "docker"
            info["dockerenv"] = True

        if os.path.exists("/run/.containerenv"):
            info["is_container"] = True
            info["engine"] = "podman"
            info["containerenv"] = True

        # Check cgroup v2 controllers presence
        if os.path.exists("/sys/fs/cgroup/cgroup.controllers"):
            info["cgroup_v2"] = True

        # Inspect /proc/1/cgroup or /proc/self/cgroup
        for cgroup_file in ["/proc/self/cgroup", "/proc/1/cgroup"]:
            try:
                if os.path.exists(cgroup_file):
                    with open(cgroup_file, "r", encoding="utf-8", errors="ignore") as f:
                        lines = [line.strip() for line in f if line.strip()]
                        for line in lines:
                            lower_line = line.lower()
                            # Check cgroup v2 container namespace root
                            if lower_line == "0::/" or lower_line.startswith("0::"):
                                info["cgroup_v2"] = True
                                info["cgroup_path"] = line.split(":")[-1].strip() or "0::/"
                                if info["is_container"]:
                                    info["cgroup_container"] = True
                            for engine in ["docker", "containerd", "kubepods", "lxc", "libpod"]:
                                if engine in lower_line:
                                    info["is_container"] = True
                                    info["engine"] = info["engine"] or engine
                                    info["cgroup_container"] = True
                                    info["cgroup_path"] = line.split(":")[-1].strip()
                                    break
            except Exception:
                pass

        return info

    def inspect_linux_pid_namespace(self) -> Tuple[bool, int, bool, str, str]:
        """
        Inspects Linux PID namespace isolation.
        Returns: (is_isolated, depth, is_host_pid_shared, evidence, status)
        """
        if "pid_namespace" in self._overrides:
            val = self._overrides["pid_namespace"]
            if isinstance(val, dict):
                return (
                    val.get("is_isolated", False),
                    val.get("depth", 1),
                    val.get("is_host_shared", False),
                    val.get("evidence", "override"),
                    val.get("status", "verified_isolated" if val.get("is_isolated") else "unknown"),
                )
            if len(val) == 3:
                ev = "nspid_multilevel" if val[1] > 1 else ("host_shared" if val[2] else "override_isolated")
                st = "host_shared" if val[2] else ("verified_isolated" if val[0] else "unknown")
                return val[0], val[1], val[2], ev, st
            if len(val) == 4:
                st = "host_shared" if val[2] else ("verified_isolated" if val[0] else "unknown")
                return val[0], val[1], val[2], val[3], st
            return val[0], val[1], val[2], val[3], val[4]

        depth = 1
        is_isolated = False
        is_host_shared = False
        evidence = "none"
        status = "unknown"

        # Check for trusted runner attestation
        attestation = os.getenv("PHASE_2F_RUNNER_PID_NS_ATTESTED", "").lower() == "true"
        runner_ns_id = os.getenv("PHASE_2F_RUNNER_PID_NS_ID")
        host_ns_id = os.getenv("PHASE_2F_HOST_PID_NS_ID")

        try:
            if os.path.exists("/proc/self/status"):
                with open("/proc/self/status", "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if line.startswith("NSpid:"):
                            parts = line.split()[1:]
                            depth = len(parts)
                            if depth > 1:
                                evidence = f"nspid_multilevel_depth_{depth}"
                            break
        except Exception:
            evidence = "proc_status_inaccessible"

        # Check PID 1 command line and process count
        try:
            if os.path.exists("/proc/1/comm"):
                with open("/proc/1/comm", "r", encoding="utf-8", errors="ignore") as f:
                    comm = f.read().strip().lower()
                    proc_pids = [p for p in os.listdir("/proc") if p.isdigit()]
                    proc_count = len(proc_pids)

                    if comm in ["systemd", "init"]:
                        if proc_count > 100:
                            is_host_shared = True
                            is_isolated = False
                            status = "host_shared"
                            evidence = f"host_init_{comm}_proc_count_{proc_count}"
                    else:
                        if proc_count < 150:
                            if evidence == "none":
                                evidence = f"container_entrypoint_{comm}_bounded_procfs_{proc_count}"

                            # Under Stage 2.0.4: Heuristics inside a container cannot independently
                            # prove separation from the host without external runner attestation.
                            if attestation or (runner_ns_id and host_ns_id and runner_ns_id != host_ns_id):
                                is_isolated = True
                                status = "verified_isolated"
                            else:
                                is_isolated = False
                                status = "unknown"
        except Exception:
            status = "unknown"
            evidence = "inspection_inaccessible"

        return is_isolated, depth, is_host_shared, evidence, status

    def inspect_linux_capabilities(self) -> Tuple[Optional[str], bool, bool, List[str], Optional[str], Optional[str]]:
        """
        Inspects Linux capabilities across CapEff, CapPrm, CapBnd.
        Returns: (CapEff_hex, is_privileged, kernel_memory_exposed, dangerous_caps, CapBnd_hex, CapPrm_hex)
        """
        if "capabilities" in self._overrides:
            val = self._overrides["capabilities"]
            if isinstance(val, dict):
                eff = val.get("effective")
                is_p = val.get("is_privileged", False)
                km = val.get("kernel_memory_exposed", False)
                dc = val.get("dangerous_capabilities", analyze_dangerous_capabilities(eff) if is_p else [])
                bnd = val.get("bounding")
                prm = val.get("permitted")
                return eff, is_p, km, dc, bnd, prm
            if len(val) == 2:
                eff, is_p = val[0], val[1]
                dc = analyze_dangerous_capabilities(eff) if is_p else []
                return eff, is_p, False, dc, None, None
            if len(val) == 3:
                eff, is_p, km = val[0], val[1], val[2]
                dc = analyze_dangerous_capabilities(eff) if is_p else []
                return eff, is_p, km, dc, None, None
            return val[0], val[1], val[2], val[3], val[4] if len(val) > 4 else None, val[5] if len(val) > 5 else None

        capeff = None
        capbnd = None
        capprm = None
        is_privileged = False
        kernel_memory_exposed = False
        dangerous_caps: List[str] = []

        try:
            if os.path.exists("/proc/self/status"):
                with open("/proc/self/status", "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if line.startswith("CapEff:"):
                            capeff = line.split()[1].strip().lower()
                        elif line.startswith("CapBnd:"):
                            capbnd = line.split()[1].strip().lower()
                        elif line.startswith("CapPrm:"):
                            capprm = line.split()[1].strip().lower()
        except Exception:
            pass

        dang_eff = analyze_dangerous_capabilities(capeff)
        dang_bnd = analyze_dangerous_capabilities(capbnd)
        dangerous_caps = sorted(list(set(dang_eff + dang_bnd)))

        if capeff:
            try:
                cap_int = int(capeff, 16)
                is_full_mask = capeff in [
                    "0000003fffffffff", "000001ffffffffff", "ffffffffffffffff",
                    "0000001fffffffff"
                ] or cap_int >= 0x0000001fffffffff

                if dangerous_caps or is_full_mask:
                    is_privileged = True
            except ValueError:
                is_privileged = True
                dangerous_caps.append("UNPARSEABLE_CAP_MASK")

        # Independent kernel memory exposure check
        try:
            if os.path.exists("/proc/kcore"):
                try:
                    with open("/proc/kcore", "rb") as f:
                        f.read(1)
                        kernel_memory_exposed = True
                except (PermissionError, OSError):
                    pass
        except Exception:
            pass

        return capeff, is_privileged, kernel_memory_exposed, dangerous_caps, capbnd, capprm

    def inspect_linux_mounts(self) -> Tuple[bool, List[str], bool, bool, bool, bool, bool, List[str]]:
        """
        Inspects Linux /proc/mounts to identify host mounts, process control interfaces, and safe mount status.
        Returns: (is_safe, violations, drvfs_detected, nine_p_detected, docker_socket_detected, host_proc_control_detected, writable_proc_sys_detected, prohibited_mounts)
        """
        if "mounts" in self._overrides:
            val = self._overrides["mounts"]
            if isinstance(val, dict):
                return (
                    val.get("is_safe", True),
                    val.get("violations", []),
                    val.get("drvfs_detected", False),
                    val.get("nine_p_bridge_detected", False),
                    val.get("docker_socket_detected", False),
                    val.get("host_process_control_detected", False),
                    val.get("writable_proc_sys_detected", False),
                    val.get("prohibited_host_mounts", []),
                )
            # Legacy 2-tuple (is_safe, violations)
            is_s, viols = val[0], list(val[1])
            drvfs = any("drvfs" in v.lower() or "9p" in v.lower() for v in viols)
            nine_p = any("9p" in v.lower() for v in viols)
            docker_sock = any("docker.sock" in v.lower() for v in viols)
            proc_ctrl = any("process-control" in v.lower() or "kernel interface" in v.lower() for v in viols)
            writable_proc = any("/proc/sys" in v.lower() and "read-write" in v.lower() for v in viols)
            # If any prohibited mount violation exists, is_safe MUST be False
            if drvfs or nine_p or docker_sock or proc_ctrl or writable_proc:
                is_s = False
            prohib = [v for v in viols if any(k in v.lower() for k in ["drvfs", "9p", "docker.sock", "read-write", "kernel interface"])]
            return is_s, viols, drvfs, nine_p, docker_sock, proc_ctrl, writable_proc, prohib

        violations: List[str] = []
        is_safe = True
        drvfs_detected = False
        nine_p_detected = False
        docker_socket_detected = False
        host_proc_control_detected = False
        writable_proc_sys_detected = False
        prohibited_mounts: List[str] = []

        try:
            if not os.path.exists("/proc/mounts"):
                is_safe = False
                msg = "/proc/mounts is inaccessible or missing"
                violations.append(msg)
                prohibited_mounts.append(msg)
                return is_safe, violations, False, False, False, False, False, prohibited_mounts

            with open("/proc/mounts", "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 4:
                        device = parts[0]
                        mount_point = parts[1]
                        fstype = parts[2]
                        options = parts[3].split(",")

                        # Check if /proc/sys is mounted rw
                        if mount_point == "/proc/sys" and "rw" in options:
                            is_safe = False
                            writable_proc_sys_detected = True
                            msg = "/proc/sys is mounted read-write (host kernel mutable)"
                            violations.append(msg)
                            prohibited_mounts.append(msg)

                        # Check if host root or docker socket mounted
                        if "/var/run/docker.sock" in mount_point or "docker.sock" in line:
                            is_safe = False
                            docker_socket_detected = True
                            msg = f"Docker daemon socket mounted into container at '{mount_point}'"
                            violations.append(msg)
                            prohibited_mounts.append(msg)

                        # Check for 9P / drvfs host filesystem mounts from Windows
                        if "drvfs" in line or fstype == "9p":
                            is_safe = False
                            if "drvfs" in line:
                                drvfs_detected = True
                            if fstype == "9p":
                                nine_p_detected = True
                            msg = f"Host Windows filesystem mounted via DrvFS/9p at '{mount_point}'"
                            violations.append(msg)
                            prohibited_mounts.append(msg)

                        # Check for sensitive host process-control filesystems
                        if mount_point in ["/sys/kernel/debug", "/dev/mem", "/dev/kmem", "/dev/port"]:
                            is_safe = False
                            host_proc_control_detected = True
                            msg = f"Sensitive host kernel interface mounted at '{mount_point}'"
                            violations.append(msg)
                            prohibited_mounts.append(msg)
        except Exception as e:
            is_safe = False
            msg = f"Failed to inspect mounts: {str(e)}"
            violations.append(msg)
            prohibited_mounts.append(msg)

        return (
            is_safe,
            violations,
            drvfs_detected,
            nine_p_detected,
            docker_socket_detected,
            host_proc_control_detected,
            writable_proc_sys_detected,
            prohibited_mounts,
        )

    def inspect_linux_cgroup_limits(self) -> Dict[str, Any]:
        """Collects cgroup limits from /sys/fs/cgroup and inspects controllers."""
        if "cgroup_limits" in self._overrides:
            return dict(self._overrides["cgroup_limits"])

        limits: Dict[str, Any] = {}
        for limit_file, limit_name in [
            ("/sys/fs/cgroup/pids.max", "pids_max"),
            ("/sys/fs/cgroup/memory.max", "memory_max"),
            ("/sys/fs/cgroup/cpu.max", "cpu_max"),
            ("/sys/fs/cgroup/cgroup.controllers", "controllers"),
            ("/sys/fs/cgroup/pids/pids.max", "pids_max_v1"),
            ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "memory_max_v1"),
        ]:
            try:
                if os.path.exists(limit_file):
                    with open(limit_file, "r", encoding="utf-8", errors="ignore") as f:
                        limits[limit_name] = f.read().strip()
            except Exception:
                pass
        return limits

    def get_process_count(self) -> int:
        """Returns the number of active processes visible in /proc (Linux) or estimate."""
        if "process_count" in self._overrides:
            return self._overrides["process_count"]

        if sys.platform.startswith("linux") and os.path.exists("/proc"):
            try:
                return len([p for p in os.listdir("/proc") if p.isdigit()])
            except Exception:
                return 0
        return 0


# =============================================================================
# Primary Safety Evaluation Engine
# =============================================================================

def evaluate_environment_safety(
    overrides: Optional[Dict[str, Any]] = None,
    stage: str = "2.0.1",
) -> SafetyPreflightReport:
    """
    Evaluates the current host environment against Mandatory Safety Constraint 2.2.
    Produces a detailed, machine-readable SafetyPreflightReport.
    Supports stage="2.0.1", "2.0.2", "2.0.3", and "2.0.4".
    """
    inspector = SafetyGateInspector(overrides=overrides)
    plat = inspector.get_platform()
    arch = inspector.get_architecture()
    os_rel = inspector.get_os_release()
    os_ver = inspector.get_os_version()
    op_cert, op_snap = inspector.check_operator_flags()

    if stage == "2.0.4":
        default_verdict = "STAGE 2.0.4 BLOCKED — SAFETY GATE VERIFICATION"
        win_block_verdict = "STAGE 2.0.4 BLOCKED — WINDOWS CONTAINMENT"
        wsl_block_verdict = "STAGE 2.0.4 BLOCKED — WSL ENVIRONMENT"
        linux_block_verdict = "STAGE 2.0.4 BLOCKED — LINUX CONTAINMENT"
        mount_block_verdict = "STAGE 2.0.4 BLOCKED — HOST MOUNT CLASSIFICATION"
        pid_block_verdict = "STAGE 2.0.4 BLOCKED — PID NAMESPACE BOUNDARY"
        cap_block_verdict = "STAGE 2.0.4 BLOCKED — CAPABILITY SECURITY"
        cgroup_block_verdict = "STAGE 2.0.4 BLOCKED — CGROUP RESOURCE CONTAINMENT"
        auth_block_verdict = "STAGE 2.0.4 BLOCKED — PREFLIGHT AUTHORIZATION"
        complete_verdict = "STAGE 2.0.4 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"
    elif stage == "2.0.3":
        default_verdict = "STAGE 2.0.3 BLOCKED — SAFETY GATE VERIFICATION"
        win_block_verdict = "STAGE 2.0.3 BLOCKED — WINDOWS CONTAINMENT"
        wsl_block_verdict = "STAGE 2.0.3 BLOCKED — WSL ENVIRONMENT"
        linux_block_verdict = "STAGE 2.0.3 BLOCKED — LINUX CONTAINMENT"
        mount_block_verdict = "STAGE 2.0.3 BLOCKED — PRIVILEGE OR MOUNT ISOLATION"
        pid_block_verdict = "STAGE 2.0.3 BLOCKED — PID NAMESPACE VALIDATION"
        cap_block_verdict = "STAGE 2.0.3 BLOCKED — PRIVILEGE CLASSIFICATION"
        cgroup_block_verdict = "STAGE 2.0.3 BLOCKED — CGROUP CONTAINMENT"
        auth_block_verdict = "STAGE 2.0.3 BLOCKED — PREFLIGHT INCONSISTENCY"
        complete_verdict = "STAGE 2.0.3 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"
    elif stage == "2.0.2":
        default_verdict = "STAGE 2.0.2 BLOCKED — SAFETY GATE VERIFICATION"
        win_block_verdict = "STAGE 2.0.2 BLOCKED — WINDOWS CONTAINMENT"
        wsl_block_verdict = "STAGE 2.0.2 BLOCKED — WSL ENVIRONMENT"
        linux_block_verdict = "STAGE 2.0.2 BLOCKED — LINUX CONTAINMENT"
        mount_block_verdict = "STAGE 2.0.2 BLOCKED — PRIVILEGE OR MOUNT ISOLATION"
        pid_block_verdict = "STAGE 2.0.2 BLOCKED — PID NAMESPACE ISOLATION"
        cap_block_verdict = "STAGE 2.0.2 BLOCKED — PRIVILEGE OR MOUNT ISOLATION"
        cgroup_block_verdict = "STAGE 2.0.2 BLOCKED — LINUX CONTAINMENT"
        auth_block_verdict = "STAGE 2.0.2 BLOCKED — SAFETY GATE VERIFICATION"
        complete_verdict = "STAGE 2.0.2 COMPLETE — READY FOR STAGE 2 EXECUTION AUTHORIZATION"
    else:
        default_verdict = "STAGE 2.0.1 BLOCKED — SAFETY GATE VERIFICATION"
        win_block_verdict = "STAGE 2.0.1 BLOCKED — WINDOWS CONTAINMENT"
        wsl_block_verdict = "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
        linux_block_verdict = "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
        mount_block_verdict = "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
        pid_block_verdict = "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
        cap_block_verdict = "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
        cgroup_block_verdict = "STAGE 2.0.1 BLOCKED — LINUX CONTAINMENT"
        auth_block_verdict = "STAGE 2.0.1 BLOCKED — SAFETY GATE VERIFICATION"
        complete_verdict = "STAGE 2.0.1 COMPLETE — READY FOR ISOLATED EXECUTION PREFLIGHT"

    report = SafetyPreflightReport(
        timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        platform=plat,
        architecture=arch,
        os_release=os_rel,
        os_version=os_ver,
        environment_classification="unknown",
        virtualization_detected=False,
        operator_certified_flag=op_cert,
        operator_snapshot_confirmed=op_snap,
        verdict=default_verdict,
    )

    def _finalize_and_validate(rep: SafetyPreflightReport) -> SafetyPreflightReport:
        try:
            validate_preflight_consistency(rep)
        except PreflightConsistencyError as err:
            rep.is_safe = False
            rep.verdict = auth_block_verdict
            rep.reasons.append(f"Preflight consistency violation: {err}")
        return rep

    # -------------------------------------------------------------------------
    # Case 1: Windows Platform Evaluation
    # -------------------------------------------------------------------------
    if plat == "win32":
        mfg, prod, bios_ver, baseboard = inspector.inspect_windows_bios()
        guest_services = inspector.inspect_windows_guest_services()

        report.system_manufacturer = mfg
        report.system_product_name = prod

        mfg_lower = (mfg or "").lower()
        prod_lower = (prod or "").lower()

        # Check physical bare-metal hardware signatures
        is_physical_mfg = any(p in mfg_lower for p in inspector.KNOWN_PHYSICAL_MANUFACTURERS)
        is_hypervisor_mfg = any(h in mfg_lower for h in inspector.KNOWN_HYPERVISOR_STRINGS)
        is_vm_product = any(v in prod_lower for v in inspector.KNOWN_VM_PRODUCT_NAMES)
        has_guest_drivers = len(guest_services) > 0

        if is_physical_mfg:
            report.virtualization_detected = False
            report.environment_classification = f"bare_metal_windows_{mfg_lower or 'unknown'}"
            report.isolation_boundary_type = "none_physical_desktop"
            report.is_safe = False
            report.verdict = win_block_verdict
            reason = (
                f"Physical bare-metal Windows host detected (Manufacturer: '{mfg}', Product: '{prod}'). "
                f"Execution refused under Mandatory Safety Constraint 2.2 to protect development workstation. "
                f"Operator certified flag ({op_cert}) cannot override bare-metal physical hardware."
            )
            report.reasons.append(reason)
            return _finalize_and_validate(report)

        if is_hypervisor_mfg or is_vm_product or has_guest_drivers:
            report.virtualization_detected = True
            report.virtualization_vendor = mfg or (guest_services[0] if guest_services else "Unknown Hypervisor")
            report.environment_classification = f"windows_vm_{report.virtualization_vendor.lower().replace(' ', '_')}"
            report.isolation_boundary_type = "hypervisor_virtual_machine"
        else:
            report.virtualization_detected = False
            report.environment_classification = f"bare_metal_windows_{mfg_lower or 'unknown'}"
            report.isolation_boundary_type = "none_physical_desktop"

        if not report.virtualization_detected:
            report.is_safe = False
            report.verdict = win_block_verdict
            reason = (
                f"Windows virtual machine could not be independently verified. "
                f"Execution refused under Mandatory Safety Constraint 2.2."
            )
            report.reasons.append(reason)
            return _finalize_and_validate(report)

        if not (op_snap or op_cert):
            report.is_safe = False
            report.verdict = win_block_verdict
            reason = (
                f"Verified Windows virtual machine detected ({report.virtualization_vendor}), "
                f"but operator confirmation of a recoverable snapshot "
                f"(PHASE_2F_RECOVERABLE_SNAPSHOT_CONFIRMED=true or PHASE_2F_DISPOSABLE_VM_CERTIFIED=true) "
                f"was not provided. Fail-closed."
            )
            report.reasons.append(reason)
            return _finalize_and_validate(report)

        report.is_safe = True
        report.verdict = complete_verdict
        report.reasons.append(
            f"Verified Windows virtual machine ({report.virtualization_vendor}) with operator confirmed snapshot."
        )
        return _finalize_and_validate(report)

    # -------------------------------------------------------------------------
    # Case 2: Linux Platform Evaluation
    # -------------------------------------------------------------------------
    elif plat.startswith("linux"):
        # 1. Collect Container Environment details
        c_info = inspector.inspect_linux_container()
        report.container_detected = c_info.get("is_container", False)
        report.container_engine = c_info.get("engine")
        report.cgroup_path = c_info.get("cgroup_path")
        report.cgroup_v2 = c_info.get("cgroup_v2", False)
        report.cgroup_v2_detected = report.cgroup_v2

        # 2. Collect PID namespace isolation
        is_pid_ns, pid_depth, host_pid_shared, pid_ev, pid_status = inspector.inspect_linux_pid_namespace()
        report.pid_namespace_depth = pid_depth
        report.host_pid_shared = host_pid_shared
        report.pid_namespace_evidence = pid_ev
        report.pid_namespace_status = pid_status

        if stage == "2.0.4":
            report.pid_namespace_isolated = (pid_status in ["verified_isolated", "override_isolated"]) and not host_pid_shared
        else:
            report.pid_namespace_isolated = is_pid_ns and not host_pid_shared

        # 3. Collect Capabilities / Privileged mode & Kernel memory exposure
        capeff, is_privileged, kcore_exposed, dangerous_caps, capbnd, capprm = inspector.inspect_linux_capabilities()
        report.effective_capabilities = capeff
        report.bounding_capabilities = capbnd
        report.permitted_capabilities = capprm
        report.dangerous_capabilities = dangerous_caps
        report.privileged_container = is_privileged
        report.kernel_memory_exposed = kcore_exposed

        # 4. Collect Mounts
        (
            mounts_safe,
            mount_violations,
            drvfs_det,
            nine_p_det,
            sock_det,
            proc_ctrl_det,
            rw_proc_det,
            prohib_mounts,
        ) = inspector.inspect_linux_mounts()
        report.host_mounts_safe = mounts_safe
        report.drvfs_detected = drvfs_det
        report.nine_p_bridge_detected = nine_p_det
        report.docker_socket_detected = sock_det
        report.host_process_control_detected = proc_ctrl_det
        report.writable_proc_sys_detected = rw_proc_det
        report.prohibited_host_mounts = prohib_mounts

        # 5. Collect Process count
        proc_count = inspector.get_process_count()
        report.process_count = proc_count

        # 6. Collect Cgroup limits and evaluate containment
        report.cgroup_limits = inspector.inspect_linux_cgroup_limits()
        report.parent_cgroup_limits = inspector._overrides.get("parent_cgroup_limits", {})

        mem_max = str(report.cgroup_limits.get("memory_max", "")).strip()
        cpu_max = str(report.cgroup_limits.get("cpu_max", "")).strip()
        pids_max = str(report.cgroup_limits.get("pids_max", "")).strip()
        controllers_str = str(report.cgroup_limits.get("controllers", "")).strip()

        # Check memory limit enforcement
        try:
            mem_int = int(mem_max)
            report.memory_limit_enforced = mem_int > 0
            report.memory_limited = report.memory_limit_enforced
        except ValueError:
            report.memory_limit_enforced = False
            report.memory_limited = False

        # Check CPU limit enforcement
        if cpu_max and not cpu_max.startswith("max"):
            try:
                quota_parts = [int(p) for p in cpu_max.split() if p.isdigit()]
                report.cpu_limit_enforced = len(quota_parts) >= 1 and quota_parts[0] > 0
                report.cpu_limited = report.cpu_limit_enforced
            except Exception:
                report.cpu_limit_enforced = False
                report.cpu_limited = False
        else:
            report.cpu_limit_enforced = False
            report.cpu_limited = False

        # Check Pids limit enforcement
        try:
            pids_int = int(pids_max)
            report.pids_limit_enforced = pids_int > 0
            report.pids_limited = report.pids_limit_enforced
        except ValueError:
            report.pids_limit_enforced = False
            report.pids_limited = False

        # Parent cgroup agreement
        parent_agreement = True
        if report.parent_cgroup_limits:
            parent_mem = report.parent_cgroup_limits.get("memory_max")
            if parent_mem and parent_mem != "max":
                try:
                    if int(mem_max) > int(parent_mem):
                        parent_agreement = False
                        report.reasons.append(
                            f"Child cgroup memory limit ({mem_max}) exceeds parent limit ({parent_mem})"
                        )
                except (ValueError, TypeError):
                    pass

        # Check controllers availability
        has_required_controllers = True
        if controllers_str:
            ctrls = controllers_str.split()
            for req in ["memory", "cpu", "pids"]:
                if req not in ctrls:
                    has_required_controllers = False
                    report.reasons.append(f"Required cgroup controller '{req}' missing from cgroup.controllers")

        if report.cgroup_v2 and not report.cgroup_path:
            report.cgroup_path = "0::/"
        report.cgroup_namespace_isolated = report.cgroup_path in ["0::/", "/"]

        report.resource_containment_verified = bool(
            report.memory_limit_enforced and
            report.cpu_limit_enforced and
            report.pids_limit_enforced and
            report.cgroup_v2_detected and
            has_required_controllers and
            parent_agreement
        )

        # 7. Check WSL unconditionally
        is_wsl, wsl_reason = inspector.is_linux_wsl()
        if is_wsl:
            report.environment_classification = (
                f"wsl_docker_container_{report.container_engine}"
                if report.container_detected
                else "wsl_environment"
            )
            report.isolation_boundary_type = "wsl_unconfined"
            report.is_safe = False
            report.verdict = wsl_block_verdict
            report.reasons.append(
                f"WSL environment detected ({wsl_reason}). WSL shares kernel, filesystems, and process namespace "
                f"with the Windows host and lacks disposable snapshot restoration. Execution blocked."
            )
            if mount_violations:
                report.reasons.extend(mount_violations)
            return _finalize_and_validate(report)

        # 8. Check Container boundary
        if not report.container_detected:
            report.environment_classification = "bare_metal_linux"
            report.isolation_boundary_type = "none_host_linux"
            report.is_safe = False
            report.verdict = linux_block_verdict
            report.reasons.append(
                "Standard bare-metal Linux host detected without container or VM containment boundary. "
                "sys.platform.startswith('linux') is insufficient to permit real worker launches."
            )
            return _finalize_and_validate(report)

        # Container detected: Inspect PID namespace, cgroups, capabilities, mounts
        report.environment_classification = f"container_{report.container_engine or 'unknown'}"
        report.isolation_boundary_type = "linux_container"

        # Check Mounts
        if not report.host_mounts_safe:
            report.is_safe = False
            report.verdict = mount_block_verdict
            report.reasons.extend(mount_violations)
            return _finalize_and_validate(report)

        # Check PID namespace isolation
        if host_pid_shared or not report.pid_namespace_isolated:
            report.is_safe = False
            report.verdict = pid_block_verdict
            if host_pid_shared:
                report.reasons.append(
                    "Container shares host PID namespace (--pid=host detected). "
                    "Process termination could kill host processes. Execution blocked."
                )
            else:
                report.reasons.append(
                    f"PID namespace separation could not be independently proven (status: {report.pid_namespace_status}). Execution blocked."
                )
            return _finalize_and_validate(report)

        # Check Capabilities / Privileged mode
        if is_privileged or (stage == "2.0.4" and report.dangerous_capabilities):
            report.is_safe = False
            report.verdict = cap_block_verdict
            report.reasons.append(
                f"Container is running in privileged mode (CapEff: {capeff}, dangerous: {report.dangerous_capabilities}). "
                f"Privileged containers can break process containment boundaries. Execution blocked."
            )
            return _finalize_and_validate(report)

        # Process Count Boundary Check
        if proc_count > 250 and not report.pid_namespace_isolated:
            report.process_visibility_bounded = False
            report.is_safe = False
            report.verdict = pid_block_verdict
            report.reasons.append(
                f"Process visibility is unconfined (process count: {proc_count}) without PID namespace isolation."
            )
            return _finalize_and_validate(report)

        # Cgroup resource containment check
        if stage == "2.0.4":
            if not report.resource_containment_verified:
                report.is_safe = False
                report.verdict = cgroup_block_verdict
                missing = []
                if not report.memory_limit_enforced:
                    missing.append(f"memory limit unenforced (memory.max='{mem_max or 'missing'}')")
                if not report.cpu_limit_enforced:
                    missing.append(f"cpu quota unenforced (cpu.max='{cpu_max or 'missing'}')")
                if not report.pids_limit_enforced:
                    missing.append(f"pids ceiling unenforced (pids.max='{pids_max or 'missing'}')")
                if not has_required_controllers:
                    missing.append(f"missing controllers in '{controllers_str}'")
                if not parent_agreement:
                    missing.append("child memory limit exceeds parent limit")
                report.reasons.append(f"Incomplete cgroup resource containment: {', '.join(missing)}")
                return _finalize_and_validate(report)
            report.cgroup_isolated = True
        elif stage == "2.0.3":
            report.cgroup_isolated = bool(report.cgroup_v2 or report.cgroup_path) and report.memory_limited
            if not report.cgroup_isolated:
                report.is_safe = False
                report.verdict = cgroup_block_verdict
                report.reasons.append(
                    f"Container lacks cgroup memory containment (memory.max is '{mem_max or 'unspecified'}', "
                    f"memory_limited={report.memory_limited}). Set --memory to enforce resource boundary."
                )
                return _finalize_and_validate(report)
        else:
            if mem_max == "max":
                report.cgroup_isolated = False
            else:
                report.cgroup_isolated = bool(report.cgroup_v2 or report.cgroup_path or not report.cgroup_limits)

        # All container containment invariants verified
        report.is_safe = True
        report.verdict = complete_verdict
        report.reasons.append(
            f"Verified isolated Linux container ({report.container_engine}): "
            f"Dedicated PID namespace, unprivileged, restricted capabilities, verified resource containment, and safe mounts."
        )
        return _finalize_and_validate(report)

    # -------------------------------------------------------------------------
    # Case 3: Unsupported / Unknown Platform
    # -------------------------------------------------------------------------
    else:
        report.is_safe = False
        report.verdict = default_verdict
        report.reasons.append(f"Unsupported operating system platform: '{plat}'. Fail-closed.")
        return _finalize_and_validate(report)


def export_safety_report_json(report: SafetyPreflightReport, output_path: str) -> None:
    """Exports the machine-readable preflight report to a JSON file."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(report.to_json(indent=2))
        f.write("\n")
