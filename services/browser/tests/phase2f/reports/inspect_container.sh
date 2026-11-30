#!/bin/sh
echo "=== OPERATING ENVIRONMENT ==="
uname -a
cat /proc/version
cat /etc/os-release

echo "=== NAMESPACE ISOLATION ==="
readlink /proc/self/ns/pid 2>/dev/null || true
readlink /proc/1/ns/pid 2>/dev/null || true
grep -E "NSpid" /proc/self/status 2>/dev/null || true

echo "=== CAPABILITIES AND PRIVILEGES ==="
grep -E "CapEff|CapBnd|CapPrm" /proc/self/status 2>/dev/null || true

echo "=== MOUNT ISOLATION ==="
cat /proc/mounts | grep -E "/proc/sys|/app" 2>/dev/null || true

echo "=== CGROUP CONTAINMENT ==="
cat /proc/self/cgroup 2>/dev/null || true
cat /sys/fs/cgroup/cgroup.controllers 2>/dev/null || true
cat /sys/fs/cgroup/pids.max 2>/dev/null || true
cat /sys/fs/cgroup/memory.max 2>/dev/null || true

echo "=== LIVE SAFETY GATE EVALUATION ==="
python3 -c "
import sys
sys.path.insert(0, '/app')
from services.browser.tests.phase2f.real_process.safety_gate import evaluate_environment_safety
r = evaluate_environment_safety(stage='2.0.3')
print(r.to_json())
"
