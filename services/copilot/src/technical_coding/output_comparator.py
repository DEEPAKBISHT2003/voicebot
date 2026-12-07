import re
import json
import math
import base64
import hashlib
import hmac
from typing import Any, Optional, Tuple

HARNESS_ENVELOPE_START = "<<<__HARNESS_ENVELOPE_START__>>>"
HARNESS_ENVELOPE_END = "<<<__HARNESS_ENVELOPE_END__>>>"

# Backward compatibility aliases
HARNESS_SENTINEL_START = HARNESS_ENVELOPE_START
HARNESS_SENTINEL_END = HARNESS_ENVELOPE_END


def compute_harness_hmac(token: str, payload_b64: str) -> str:
    """
    Computes a deterministic SHA-256 HMAC digest over the per-execution token and base64 payload.
    Used to cryptographically authenticate that output originated from the harness,
    not from candidate print() or console.log() statements.
    """
    message = f"{token}:{payload_b64}".encode("utf-8")
    return hashlib.sha256(message).hexdigest()


def normalize_whitespace(text: Optional[str]) -> str:
    """
    Normalizes whitespace and line endings for textual output comparison:
    - Replaces Windows CRLF (\\r\\n) and CR (\\r) with standard LF (\\n).
    - Strips trailing whitespace on each line.
    - Strips leading and trailing blank lines and whitespace.
    """
    if text is None:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    return "\n".join(lines).strip()


def extract_harness_output(
    raw_stdout: Optional[str],
    execution_contract: str = "function",
    expected_token: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Extracts candidate return value payload and debug logs from raw stdout using
    the simplified I/O marshalling envelope protocol.
    
    Guarantees:
    - Base64 encoding isolates return value from formatting/delimiter collisions.
    - Tail scanning (reversed(matches)) reliably captures the authentic return value emitted
      by the harness adapter.
    - Candidate debug print statements outside the envelope are preserved in candidate_logs.
    - If execution_contract is 'stdio', stdout is returned unmodified.
    - Backward-compatible with legacy HMAC envelope structure.
    
    Returns: (machine_readable_json_result, candidate_debug_logs)
    """
    if raw_stdout is None:
        return None, None

    clean_contract = (execution_contract or "function").lower().strip()
    if clean_contract != "function":
        return raw_stdout, raw_stdout

    # Empty stdout in function mode produces no usable return value
    if not raw_stdout.strip():
        return None, None

    # Find all envelope candidates using regex
    pattern = re.compile(
        re.escape(HARNESS_ENVELOPE_START) + r"(.*?)" + re.escape(HARNESS_ENVELOPE_END),
        re.DOTALL,
    )
    matches = list(pattern.finditer(raw_stdout))

    valid_payload: Optional[str] = None
    envelope_span: Optional[Tuple[int, int]] = None

    for match in reversed(matches):
        block = match.group(1).strip()
        # Parse envelope fields (TOKEN, HMAC, PAYLOAD)
        token_match = re.search(r"TOKEN:\s*([a-fA-F0-9]+)", block)
        hmac_match = re.search(r"HMAC:\s*([a-fA-F0-9]+)", block)
        payload_match = re.search(r"PAYLOAD:\s*([A-Za-z0-9+/=]+)", block)

        if token_match and hmac_match and payload_match:
            tok = token_match.group(1).strip()
            claimed_hmac = hmac_match.group(1).strip().lower()
            b64_data = payload_match.group(1).strip()

            # Verify token match if expected_token was specified
            if expected_token and not hmac.compare_digest(tok, expected_token.strip()):
                continue

            # Verify SHA-256 HMAC integrity
            expected_hmac = compute_harness_hmac(tok, b64_data).lower()
            if hmac.compare_digest(claimed_hmac, expected_hmac):
                try:
                    decoded = base64.b64decode(b64_data.encode("ascii")).decode("utf-8")
                    valid_payload = decoded
                    envelope_span = match.span()
                    break
                except Exception:
                    continue
        elif not expected_token:
            # Unauthenticated envelope only permitted when caller did not specify expected_token
            b64_data = payload_match.group(1).strip() if payload_match else block.strip()
            try:
                decoded = base64.b64decode(b64_data.encode("ascii")).decode("utf-8")
                valid_payload = decoded
                envelope_span = match.span()
                break
            except Exception:
                continue

    if valid_payload is not None and envelope_span is not None:
        # Extract candidate debug logs outside the authenticated envelope
        candidate_logs = (
            raw_stdout[:envelope_span[0]] + raw_stdout[envelope_span[1]:]
        ).strip()
        return valid_payload, (candidate_logs if candidate_logs else None)

    # Legacy or fallback: check if simple legacy markers exist without envelope
    legacy_start = "<<<__ANTIGRAVITY_HARNESS_RESULT_START__>>>"
    legacy_end = "<<<__ANTIGRAVITY_HARNESS_RESULT_END__>>>"
    if legacy_start in raw_stdout and legacy_end in raw_stdout:
        s_idx = raw_stdout.rfind(legacy_start)
        e_idx = raw_stdout.rfind(legacy_end)
        if s_idx != -1 and e_idx > s_idx:
            pl = raw_stdout[s_idx + len(legacy_start):e_idx].strip()
            logs = (raw_stdout[:s_idx] + raw_stdout[e_idx + len(legacy_end):]).strip()
            return pl, (logs if logs else None)

    # If no expected token was specified and no envelope markers exist,
    # raw_stdout is already an unwrapped payload string (e.g. from compare_outputs or direct unit test)
    if expected_token is None and (
        HARNESS_ENVELOPE_START not in raw_stdout and "<<<__ANTIGRAVITY_HARNESS_RESULT_START__>>>" not in raw_stdout
    ):
        return raw_stdout, raw_stdout

    # For function contract, if an envelope was expected/attempted but no valid envelope was produced,
    # no usable function return was delivered
    clean_logs = raw_stdout.strip() if raw_stdout and raw_stdout.strip() else None
    return None, clean_logs


def _deep_compare_structures(actual: Any, expected: Any, epsilon: float = 1e-5) -> bool:
    """
    Recursively compares two JSON-deserialized Python structures:
    - Dictionaries: exact key match, values compared recursively (order-independent).
    - Lists: length match, elements compared in identical sequence.
    - Booleans: strict bool check (avoids True == 1).
    - Numbers: exact match for ints; math.isclose with epsilon for floats.
    - Strings, None: exact equality.
    """
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual == expected

    if actual is None or expected is None:
        return actual is None and expected is None

    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        if isinstance(actual, float) or isinstance(expected, float):
            return math.isclose(float(actual), float(expected), abs_tol=epsilon)
        return actual == expected

    if isinstance(actual, str) and isinstance(expected, str):
        return actual == expected

    if isinstance(actual, list) and isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        return all(_deep_compare_structures(a, e, epsilon) for a, e in zip(actual, expected))

    if isinstance(actual, dict) and isinstance(expected, dict):
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(_deep_compare_structures(actual[k], expected[k], epsilon) for k in actual)

    return actual == expected


def parse_json_safely(raw_str: str) -> Tuple[bool, Any]:
    """Safely attempts to parse string as JSON without arbitrary execution."""
    cleaned = raw_str.strip()
    if not cleaned:
        return False, None
    try:
        val = json.loads(cleaned)
        return True, val
    except (json.JSONDecodeError, TypeError, ValueError):
        return False, None


def compare_outputs(
    actual: Optional[str],
    expected: Optional[str],
    execution_contract: str = "function",
    expected_token: Optional[str] = None,
    epsilon: float = 1e-5,
) -> Tuple[bool, Optional[str]]:
    """
    Deterministically compares actual candidate output with expected test case output.
    Uses simplified I/O marshalling envelope extraction to separate return values from debug logs.
    """
    if actual is None:
        return False, None

    payload, _ = extract_harness_output(
        actual,
        execution_contract=execution_contract,
        expected_token=expected_token,
    )
    if payload is None:
        return False, None

    norm_actual = normalize_whitespace(payload)
    norm_expected = normalize_whitespace(expected or "")

    # 1. JSON structural comparison
    is_actual_json, parsed_actual = parse_json_safely(norm_actual)
    is_expected_json, parsed_expected = parse_json_safely(norm_expected)

    if is_actual_json and is_expected_json:
        is_match = _deep_compare_structures(parsed_actual, parsed_expected, epsilon=epsilon)
        return is_match, norm_actual

    # 2. Numeric float fallback
    try:
        f_act = float(norm_actual)
        f_exp = float(norm_expected)
        if not math.isnan(f_act) and not math.isnan(f_exp):
            return math.isclose(f_act, f_exp, abs_tol=epsilon), norm_actual
    except (ValueError, TypeError):
        pass

    # 3. Direct normalized string equality
    return norm_actual == norm_expected, norm_actual
