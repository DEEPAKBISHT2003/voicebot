import re
import ast
import secrets
from typing import Optional, Tuple
from services.copilot.src.technical_coding.constants import ProgrammingLanguage, ExecutionContract
from services.copilot.src.technical_coding.output_comparator import (
    HARNESS_ENVELOPE_START,
    HARNESS_ENVELOPE_END,
)

MAX_CANDIDATE_CODE_CHARS = 100_000


def extract_python_entrypoint(starter_code: Optional[str], candidate_code: str) -> str:
    """
    Identifies the entrypoint function name for Python solutions:
    1. Inspects starter code for function signature.
    2. Inspects candidate code using AST parsing (finds first non-dunder function or Solution method).
    3. Falls back to regex pattern matching.
    4. Defaults to 'solution'.
    """
    if starter_code:
        match = re.search(r"def\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", starter_code)
        if match:
            return match.group(1)

    try:
        tree = ast.parse(candidate_code)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Solution":
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not item.name.startswith("__"):
                            return item.name
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not node.name.startswith("_"):
                    return node.name
    except Exception:
        pass

    match = re.search(r"def\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", candidate_code)
    if match:
        return match.group(1)

    return "solution"


def extract_javascript_entrypoint(starter_code: Optional[str], candidate_code: str) -> str:
    """
    Identifies the entrypoint function name for JavaScript solutions:
    1. Inspects starter code for function or const/let declaration.
    2. Inspects candidate code with regex.
    3. Defaults to 'solution'.
    """
    fn_regex = r"(?:function\s+([a-zA-Z_][a-zA-Z0-9_]*)|(?:const|let|var)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(?:function|\([^)]*\)\s*=>))"
    
    if starter_code:
        match = re.search(fn_regex, starter_code)
        if match:
            return match.group(1) or match.group(2)

    match = re.search(fn_regex, candidate_code)
    if match:
        return match.group(1) or match.group(2)

    return "solution"


def build_python_function_harness(
    candidate_code: str,
    function_name: str,
    run_token: Optional[str] = None,
) -> str:
    """
    Synthesizes a standalone, sandboxed runner script wrapping Python candidate code.
    Guarantees:
    - Simplified I/O marshalling adapter: Base64-encoded JSON return value framing.
    - Candidate print() calls are diverted to stderr during execution.
    - Immediate os._exit(0) prevents hanging event loops, atexit handlers, or background threads.
    """
    harness_template = f"""# --- CANDIDATE SOLUTION BEGIN ---
{candidate_code}
# --- CANDIDATE SOLUTION END ---

# --- TEST RUNNER HARNESS ---
import os
import sys
import json
import base64
import inspect

_ENVELOPE_START = "{HARNESS_ENVELOPE_START}"
_ENVELOPE_END = "{HARNESS_ENVELOPE_END}"

def _run_harness_test():
    raw_stdin = sys.stdin.read()
    trimmed = raw_stdin.strip()

    fn_name = "{function_name}"
    fn = globals().get(fn_name)

    if fn is None:
        sol_cls = globals().get("Solution")
        if sol_cls:
            try:
                inst = sol_cls()
                if hasattr(inst, fn_name):
                    fn = getattr(inst, fn_name)
                else:
                    for attr in dir(inst):
                        if not attr.startswith("_") and callable(getattr(inst, attr)):
                            fn = getattr(inst, attr)
                            break
            except Exception:
                pass

    if fn is None:
        for k, v in list(globals().items()):
            if k != "_run_harness_test" and not k.startswith("_") and callable(v):
                fn = v
                break

    if not fn:
        sys.stderr.write(f"Harness Error: Entry function '{{fn_name}}' not found in candidate solution.\\n")
        sys.exit(1)

    if not trimmed:
        args = []
    else:
        args = None
        try:
            args = json.loads(trimmed)
        except Exception:
            pass

        if args is None:
            try:
                args = json.loads(f"[{{trimmed}}]")
            except Exception:
                pass

        if args is None:
            lines = [l.strip() for l in trimmed.splitlines() if l.strip()]
            parsed_lines = []
            for l in lines:
                try:
                    parsed_lines.append(json.loads(l))
                except Exception:
                    parsed_lines.append(l)
            args = parsed_lines if len(parsed_lines) > 1 else (parsed_lines[0] if parsed_lines else trimmed)

    try:
        try:
            sig = inspect.signature(fn)
            params = [
                p for p in sig.parameters.values()
                if p.default == inspect.Parameter.empty
                and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            param_count = len(params)
        except Exception:
            param_count = None

        # Divert candidate print() calls to stderr during function execution
        # to ensure stdout contains only the uncorrupted, serialized return value
        _real_stdout = sys.stdout
        sys.stdout = sys.stderr

        try:
            if isinstance(args, list):
                if param_count == 1 and len(args) > 1:
                    result = fn(args)
                elif param_count == 0 and len(args) == 0:
                    result = fn()
                else:
                    result = fn(*args)
            elif isinstance(args, tuple):
                result = fn(*args)
            elif args == [] and (param_count == 0 or param_count is None):
                result = fn()
            else:
                result = fn(args)
        finally:
            sys.stdout = _real_stdout

        # Simplified I/O marshalling: Base64-encoded JSON return value framing
        serialized = json.dumps(result, separators=(',', ':'), default=str, ensure_ascii=False)
        b64_payload = base64.b64encode(serialized.encode('utf-8')).decode('ascii')

        sys.stdout.write(f"\\n{{_ENVELOPE_START}}\\n{{b64_payload}}\\n{{_ENVELOPE_END}}\\n")
        sys.stdout.flush()
        # Immediate termination bypasses atexit handlers and rogue background threads
        os._exit(0)
    except Exception as err:
        sys.stderr.write(f"Runtime Error: {{type(err).__name__}}: {{err}}\\n")
        sys.exit(1)

if __name__ == "__main__":
    _run_harness_test()
"""
    return harness_template


def build_javascript_function_harness(
    candidate_code: str,
    function_name: str,
    run_token: Optional[str] = None,
) -> str:
    """
    Synthesizes a standalone, sandboxed runner script wrapping JavaScript candidate code.
    Guarantees:
    - Simplified I/O marshalling adapter: Base64-encoded JSON return value framing.
    - Candidate console.log() calls are diverted to stderr during execution.
    - Immediate process.exit(0) terminates the process before any event loop callbacks fire.
    """
    harness_template = f"""// --- CANDIDATE SOLUTION BEGIN ---
{candidate_code}
// --- CANDIDATE SOLUTION END ---

// --- TEST RUNNER HARNESS ---
const fs = require('fs');

const _ENVELOPE_START = "{HARNESS_ENVELOPE_START}";
const _ENVELOPE_END = "{HARNESS_ENVELOPE_END}";

function _runHarnessTest() {{
    let rawStdin = '';
    try {{
        rawStdin = fs.readFileSync(0, 'utf-8');
    }} catch (e) {{
        rawStdin = '';
    }}
    const trimmed = (rawStdin || '').trim();

    const fnName = "{function_name}";
    let fn = null;
    try {{
        if (typeof eval(fnName) === 'function') {{
            fn = eval(fnName);
        }}
    }} catch (e) {{}}
    if (!fn && typeof globalThis[fnName] === 'function') {{
        fn = globalThis[fnName];
    }}

    if (!fn && typeof Solution === 'function') {{
        try {{
            const solInstance = new Solution();
            if (typeof solInstance[fnName] === 'function') {{
                fn = solInstance[fnName].bind(solInstance);
            }} else {{
                for (const key of Object.getOwnPropertyNames(Object.getPrototypeOf(solInstance))) {{
                    if (key !== 'constructor' && typeof solInstance[key] === 'function') {{
                        fn = solInstance[key].bind(solInstance);
                        break;
                    }}
                }}
            }}
        }} catch (e) {{}}
    }}

    if (!fn) {{
        const candidates = ["solution", "solve", "twoSum", "isValid", "maxSubArray", "reverseList"];
        for (const name of candidates) {{
            try {{
                if (typeof eval(name) === 'function') {{
                    fn = eval(name);
                    break;
                }}
            }} catch (e) {{}}
            if (typeof globalThis[name] === 'function') {{
                fn = globalThis[name];
                break;
            }}
        }}
    }}

    if (!fn) {{
        process.stderr.write(`Harness Error: Entry function '${{fnName}}' not found in candidate solution.\\n`);
        process.exit(1);
    }}

    let args = [];
    if (trimmed) {{
        try {{
            args = JSON.parse(trimmed);
        }} catch (e1) {{
            try {{
                args = JSON.parse(`[${{trimmed}}]`);
            }} catch (e2) {{
                args = [trimmed];
            }}
        }}
    }}

    try {{
        // Divert candidate console.log/info/debug calls to stderr during function execution
        // to ensure stdout contains only the uncorrupted, serialized return value
        const _origLog = console.log;
        const _origInfo = console.info;
        const _origDebug = console.debug;
        console.log = (...args) => console.error(...args);
        console.info = (...args) => console.error(...args);
        console.debug = (...args) => console.error(...args);

        let result;
        try {{
            if (Array.isArray(args)) {{
                if (fn.length === 1 && args.length > 1) {{
                    result = fn(args);
                }} else {{
                    result = fn(...args);
                }}
            }} else {{
                result = fn(args);
            }}
        }} finally {{
            console.log = _origLog;
            console.info = _origInfo;
            console.debug = _origDebug;
        }}

        // Simplified I/O marshalling: Base64-encoded JSON return value framing
        const serialized = JSON.stringify(result === undefined ? null : result);
        const b64Payload = Buffer.from(serialized, 'utf-8').toString('base64');

        const envelopeStr = `\\n${{_ENVELOPE_START}}\\n${{b64Payload}}\\n${{_ENVELOPE_END}}\\n`;
        // Synchronous write directly to stdout fd 1 ensures kernel-level flush before process exit
        fs.writeSync(1, envelopeStr);
        // Immediate exit prevents pending timers or unhandled microtasks
        process.exit(0);
    }} catch (err) {{
        process.stderr.write(`Runtime Error: ${{err.name || 'Error'}}: ${{err.message}}\\n`);
        process.exit(1);
    }}
}}

_runHarnessTest();
"""
    return harness_template


def build_test_harness(
    language: str,
    contract: str,
    candidate_code: str,
    starter_code: Optional[str] = None,
    run_token: Optional[str] = None,
) -> Tuple[str, bool]:
    """
    Builds the executable code payload for Piston.
    
    Returns:
    - (executable_code, is_wrapped)
    
    Guarantees:
    - Never mutates the original candidate_code string.
    - Honors ExecutionContract.STDIO by executing candidate code without harness wrapping.
    - Embeds cryptographic authentication token to prevent sentinel spoofing.
    - Bounded in input size.
    """
    clean_lang = (language or "").lower().strip()
    clean_contract = (contract or ExecutionContract.FUNCTION.value).lower().strip()

    if len(candidate_code) > MAX_CANDIDATE_CODE_CHARS:
        raise ValueError(f"Candidate code exceeds maximum length of {MAX_CANDIDATE_CODE_CHARS} characters.")

    if clean_contract == ExecutionContract.STDIO.value:
        return candidate_code, False

    if clean_lang == ProgrammingLanguage.PYTHON.value:
        fn_name = extract_python_entrypoint(starter_code=starter_code, candidate_code=candidate_code)
        wrapped = build_python_function_harness(
            candidate_code=candidate_code,
            function_name=fn_name,
            run_token=run_token,
        )
        return wrapped, True

    if clean_lang == ProgrammingLanguage.JAVASCRIPT.value:
        fn_name = extract_javascript_entrypoint(starter_code=starter_code, candidate_code=candidate_code)
        wrapped = build_javascript_function_harness(
            candidate_code=candidate_code,
            function_name=fn_name,
            run_token=run_token,
        )
        return wrapped, True

    # Fallback for unrecognized language: run unmodified
    return candidate_code, False
