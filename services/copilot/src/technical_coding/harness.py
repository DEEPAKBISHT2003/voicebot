import re
import ast
import base64
import json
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
    Synthesizes a two-process isolated Python test driver:
    - Trusted parent process holds run_token in memory only, unlinks __file__ if present,
      and spawns an isolated child subprocess with minimal env and isolated temp cwd.
    - Untrusted child process executes candidate_code with zero access to run_token or HMAC state.
    - Trusted parent signs the returned result after the child exits.
    """
    cand_b64 = base64.b64encode((candidate_code or "").encode("utf-8")).decode("ascii")
    fn_literal = json.dumps(function_name or "solution")
    tok_literal = json.dumps(run_token or "")

    child_runner = '''# --- CANDIDATE SOLUTION BEGIN ---
{CANDIDATE_CODE}
# --- CANDIDATE SOLUTION END ---

import os as __tc_os
import sys as __tc_sys
import json as __tc_json
import base64 as __tc_base64
import inspect as __tc_inspect

__TC_CAND_RES_START = "<<<__UNTRUSTED_CANDIDATE_RESULT_START__>>>"
__TC_CAND_RES_END = "<<<__UNTRUSTED_CANDIDATE_RESULT_END__>>>"

def __tc_exec_candidate():
    raw_stdin = __tc_sys.stdin.read()
    trimmed = raw_stdin.strip()
    fn_name = __FN_NAME__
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
        __tc_sys.stderr.write(f"Entrypoint function '{fn_name}' or class 'Solution' not found.\\n")
        __tc_sys.exit(1)

    if not trimmed:
        args = []
    else:
        try:
            parsed = __tc_json.loads(trimmed)
            args = parsed if isinstance(parsed, list) else [parsed]
        except Exception:
            lines = [line.strip() for line in raw_stdin.splitlines() if line.strip()]
            if not lines:
                args = []
            elif len(lines) == 1:
                try:
                    args = [__tc_json.loads(lines[0])]
                except Exception:
                    args = [lines[0]]
            else:
                args = []
                for line in lines:
                    try:
                        args.append(__tc_json.loads(line))
                    except Exception:
                        args.append(line)

    try:
        sig = __tc_inspect.signature(fn)
        param_count = len([
            p for p in sig.parameters.values()
            if p.kind in (__tc_inspect.Parameter.POSITIONAL_ONLY, __tc_inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ])
        has_varargs = any(p.kind == __tc_inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    except Exception:
        param_count = None
        has_varargs = False

    try:
        _real_stdout = __tc_sys.stdout
        __tc_sys.stdout = __tc_sys.stderr
        try:
            if has_varargs or (param_count is not None and len(args) == param_count and len(args) > 0):
                result = fn(*args)
            elif len(args) == 1:
                result = fn(args[0])
            elif args == [] and (param_count == 0 or param_count is None):
                result = fn()
            else:
                result = fn(args)
        finally:
            __tc_sys.stdout = _real_stdout

        serialized = __tc_json.dumps(result, separators=(",", ":"), default=str, ensure_ascii=False)
        b64_res = __tc_base64.b64encode(serialized.encode("utf-8")).decode("ascii")
        __tc_sys.stdout.write(f"\\n{__TC_CAND_RES_START}\\n{b64_res}\\n{__TC_CAND_RES_END}\\n")
        __tc_sys.stdout.flush()
        __tc_os._exit(0)
    except Exception as err:
        __tc_sys.stderr.write(f"Runtime Error: {type(err).__name__}: {err}\\n")
        __tc_sys.exit(1)

if __name__ == "__main__":
    __tc_exec_candidate()
'''.replace("__FN_NAME__", fn_literal)

    child_tpl_b64 = base64.b64encode(child_runner.encode("utf-8")).decode("ascii")

    return f"""# --- TRUSTED PARENT DRIVER (NO SECRETS EXPOSED TO CHILD) ---
import os
import sys
import re
import hmac
import hashlib
import base64
import tempfile
import subprocess

_HARNESS_TOKEN = {tok_literal}
_CAND_B64 = "{cand_b64}"
_TPL_B64 = "{child_tpl_b64}"
_ENVELOPE_START = "{HARNESS_ENVELOPE_START}"
_ENVELOPE_END = "{HARNESS_ENVELOPE_END}"
_CAND_RES_START = "<<<__UNTRUSTED_CANDIDATE_RESULT_START__>>>"
_CAND_RES_END = "<<<__UNTRUSTED_CANDIDATE_RESULT_END__>>>"

def _harden_parent():
    try:
        if "__file__" in globals() and __file__ != "<string>" and os.path.exists(__file__):
            os.unlink(__file__)
    except Exception:
        pass
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 0
        except Exception:
            pass

def _run_trusted_driver():
    _harden_parent()
    raw_stdin = sys.stdin.read()
    cand_code = base64.b64decode(_CAND_B64.encode("ascii")).decode("utf-8")
    tpl_code = base64.b64decode(_TPL_B64.encode("ascii")).decode("utf-8")
    child_script = tpl_code.replace("{{CANDIDATE_CODE}}", cand_code, 1)

    safe_env = {{k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP") if k in os.environ}}
    with tempfile.TemporaryDirectory(prefix="tc_py_") as tmp_dir:
        cand_path = os.path.join(tmp_dir, "candidate.py")
        with open(cand_path, "w", encoding="utf-8") as cf:
            cf.write(child_script)

        proc = subprocess.run(
            [sys.executable, cand_path],
            input=raw_stdin,
            capture_output=True,
            text=True,
            cwd=tmp_dir,
            env=safe_env,
        )

    if proc.stderr:
        sys.stderr.write(proc.stderr)
        sys.stderr.flush()

    if proc.returncode != 0:
        sys.exit(proc.returncode or 1)

    pat = re.compile(re.escape(_CAND_RES_START) + r"\\s*([A-Za-z0-9+/=]+)\\s*" + re.escape(_CAND_RES_END))
    raw_out = proc.stdout or ""
    matches = list(pat.finditer(raw_out))
    if not matches:
        if raw_out:
            sys.stdout.write(raw_out)
            sys.stdout.flush()
        sys.stderr.write("Runtime Error: Candidate process did not produce a valid result.\\n")
        sys.exit(0)

    last_m = matches[-1]
    prefix_logs = (raw_out[:last_m.start()] + raw_out[last_m.end():]).strip()
    if prefix_logs:
        sys.stdout.write(prefix_logs + "\\n")

    b64_payload = last_m.group(1).strip()
    if _HARNESS_TOKEN:
        sig = hashlib.sha256(f"{{_HARNESS_TOKEN}}:{{b64_payload}}".encode("utf-8")).hexdigest()
        sys.stdout.write(f"\\n{{_ENVELOPE_START}}\\nTOKEN: {{_HARNESS_TOKEN}}\\nHMAC: {{sig}}\\nPAYLOAD: {{b64_payload}}\\n{{_ENVELOPE_END}}\\n")
    else:
        sys.stdout.write(f"\\n{{_ENVELOPE_START}}\\n{{b64_payload}}\\n{{_ENVELOPE_END}}\\n")
    sys.stdout.flush()
    os._exit(0)

if __name__ == "__main__":
    _run_trusted_driver()
"""


def build_javascript_function_harness(
    candidate_code: str,
    function_name: str,
    run_token: Optional[str] = None,
) -> str:
    """
    Synthesizes a two-process isolated JavaScript test driver:
    - Trusted parent Node process holds run_token in memory only, unlinks __filename if present,
      and spawns an isolated child Node process with minimal env and isolated temp cwd.
    - Untrusted child process executes candidate_code with zero access to run_token or HMAC state.
    - Trusted parent signs the returned result after the child exits.
    """
    cand_b64 = base64.b64encode((candidate_code or "").encode("utf-8")).decode("ascii")
    fn_literal = json.dumps(function_name or "solution")
    tok_literal = json.dumps(run_token or "")

    child_runner = '''// --- CANDIDATE SOLUTION BEGIN ---
{CANDIDATE_CODE}
// --- CANDIDATE SOLUTION END ---

const __tc_fs = require('fs');
const __TC_CAND_RES_START = "<<<__UNTRUSTED_CANDIDATE_RESULT_START__>>>";
const __TC_CAND_RES_END = "<<<__UNTRUSTED_CANDIDATE_RESULT_END__>>>";

function __tc_execCandidate() {
    let rawStdin = '';
    try { rawStdin = __tc_fs.readFileSync(0, 'utf-8'); } catch (e) { rawStdin = ''; }
    const trimmed = rawStdin.trim();
    const fnName = __FN_NAME__;
    let fn = null;

    if (typeof eval(fnName) === 'function') {
        fn = eval(fnName);
    } else if (typeof globalThis !== 'undefined' && typeof globalThis[fnName] === 'function') {
        fn = globalThis[fnName];
    }
    if (!fn && typeof Solution === 'function') {
        try {
            const inst = new Solution();
            if (typeof inst[fnName] === 'function') {
                fn = inst[fnName].bind(inst);
            } else {
                for (const key of Object.getOwnPropertyNames(Object.getPrototypeOf(inst))) {
                    if (key !== 'constructor' && typeof inst[key] === 'function') {
                        fn = inst[key].bind(inst);
                        break;
                    }
                }
            }
        } catch (e) {}
    }
    if (!fn) {
        const fallbackCandidates = ['solve', 'solution', 'main', 'run', 'compute'];
        for (const name of fallbackCandidates) {
            try {
                if (typeof eval(name) === 'function') {
                    fn = eval(name);
                    break;
                }
            } catch (e) {}
        }
    }
    if (!fn) {
        process.stderr.write(`Entrypoint function '${fnName}' or class 'Solution' not found.\\n`);
        process.exit(1);
    }

    let args = [];
    if (trimmed) {
        try {
            const parsed = JSON.parse(trimmed);
            args = Array.isArray(parsed) ? parsed : [parsed];
        } catch (e) {
            const lines = rawStdin.split(/\\r?\\n/).map(l => l.trim()).filter(Boolean);
            if (lines.length === 1) {
                try { args = [JSON.parse(lines[0])]; } catch (e2) { args = [lines[0]]; }
            } else {
                args = lines.map(line => { try { return JSON.parse(line); } catch (e3) { return line; } });
            }
        }
    }

    try {
        const _origLog = console.log;
        const _origInfo = console.info;
        const _origDebug = console.debug;
        console.log = (...a) => process.stderr.write(a.map(String).join(' ') + '\\n');
        console.info = console.log;
        console.debug = console.log;

        let result;
        try {
            if (args.length === 0) {
                result = fn();
            } else if (fn.length === args.length && args.length > 0) {
                result = fn(...args);
            } else if (args.length === 1) {
                result = fn(args[0]);
            } else {
                result = fn(args);
            }
        } finally {
            console.log = _origLog;
            console.info = _origInfo;
            console.debug = _origDebug;
        }

        const serialized = JSON.stringify(result === undefined ? null : result);
        const b64Res = Buffer.from(serialized, 'utf-8').toString('base64');
        __tc_fs.writeSync(1, `\\n${__TC_CAND_RES_START}\\n${b64Res}\\n${__TC_CAND_RES_END}\\n`);
        process.exit(0);
    } catch (err) {
        process.stderr.write(`Runtime Error: ${err.name || 'Error'}: ${err.message}\\n`);
        process.exit(1);
    }
}

__tc_execCandidate();
'''.replace("__FN_NAME__", fn_literal)

    child_tpl_b64 = base64.b64encode(child_runner.encode("utf-8")).decode("ascii")

    return f"""// --- TRUSTED PARENT DRIVER (NO SECRETS EXPOSED TO CHILD) ---
const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const {{ spawnSync }} = require('child_process');

const _HARNESS_TOKEN = {tok_literal};
const _CAND_B64 = "{cand_b64}";
const _TPL_B64 = "{child_tpl_b64}";
const _ENVELOPE_START = "{HARNESS_ENVELOPE_START}";
const _ENVELOPE_END = "{HARNESS_ENVELOPE_END}";
const _CAND_RES_START = "<<<__UNTRUSTED_CANDIDATE_RESULT_START__>>>";
const _CAND_RES_END = "<<<__UNTRUSTED_CANDIDATE_RESULT_END__>>>";

function _runTrustedDriver() {{
    try {{
        if (typeof __filename === 'string' && __filename !== '[eval]' && fs.existsSync(__filename)) {{
            fs.unlinkSync(__filename);
        }}
    }} catch (e) {{}}

    let rawStdin = '';
    try {{ rawStdin = fs.readFileSync(0, 'utf-8'); }} catch (e) {{ rawStdin = ''; }}

    const candCode = Buffer.from(_CAND_B64, 'base64').toString('utf-8');
    const tplCode = Buffer.from(_TPL_B64, 'base64').toString('utf-8');
    const childScript = tplCode.replace('{{CANDIDATE_CODE}}', () => candCode);

    const safeEnv = {{}};
    for (const k of ['PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP']) {{
        if (process.env[k]) safeEnv[k] = process.env[k];
    }}

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tc_js_'));
    let proc;
    try {{
        const candPath = path.join(tmpDir, 'candidate.js');
        fs.writeFileSync(candPath, childScript, 'utf-8');
        proc = spawnSync(process.execPath, [candPath], {{
            input: rawStdin,
            encoding: 'utf-8',
            cwd: tmpDir,
            env: safeEnv,
        }});
    }} finally {{
        try {{ fs.rmSync(tmpDir, {{ recursive: true, force: true }}); }} catch (e) {{}}
    }}

    if (proc.stderr) {{
        process.stderr.write(proc.stderr);
    }}
    if (proc.status !== 0) {{
        process.exit(proc.status || 1);
    }}

    const re = new RegExp(_CAND_RES_START + '\\\\s*([A-Za-z0-9+/=]+)\\\\s*' + _CAND_RES_END, 'g');
    const rawOut = proc.stdout || '';
    let lastMatch = null;
    let m;
    while ((m = re.exec(rawOut)) !== null) {{
        lastMatch = m;
    }}
    if (!lastMatch) {{
        if (rawOut) {{
            fs.writeSync(1, rawOut);
        }}
        process.stderr.write('Runtime Error: Candidate process did not produce a valid result.\\n');
        process.exit(0);
    }}

    const prefixLogs = (rawOut.slice(0, lastMatch.index) + rawOut.slice(lastMatch.index + lastMatch[0].length)).trim();
    if (prefixLogs) {{
        fs.writeSync(1, prefixLogs + '\\n');
    }}

    const b64Payload = lastMatch[1].trim();
    let envelopeStr;
    if (_HARNESS_TOKEN) {{
        const sig = crypto.createHash('sha256').update(`${{_HARNESS_TOKEN}}:${{b64Payload}}`).digest('hex');
        envelopeStr = `\\n${{_ENVELOPE_START}}\\nTOKEN: ${{_HARNESS_TOKEN}}\\nHMAC: ${{sig}}\\nPAYLOAD: ${{b64Payload}}\\n${{_ENVELOPE_END}}\\n`;
    }} else {{
        envelopeStr = `\\n${{_ENVELOPE_START}}\\n${{b64Payload}}\\n${{_ENVELOPE_END}}\\n`;
    }}
    fs.writeSync(1, envelopeStr);
    process.exit(0);
}}

_runTrustedDriver();
"""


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
    - Embeds cryptographic authentication token in trusted parent driver only.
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

    raise ValueError(f"Unsupported language for function harness: '{language}'")
