from typing import Optional
from pydantic import BaseModel, Field, validator
from services.copilot.src.technical_coding.runtime_registry import runtime_registry

MAX_SOURCE_CODE_BYTES = 50 * 1024  # 50 KB
MAX_STDIN_BYTES = 10 * 1024        # 10 KB
MAX_OUTPUT_BYTES = 32 * 1024       # 32 KB


class CandidateCodeExecutionRequest(BaseModel):
    """
    Candidate code run request payload.
    Authenticated via candidate temporary access token.
    """
    token: str = Field(..., min_length=16, max_length=256, description="Candidate access token")
    language: str = Field(..., description="Executable programming language with an integrated runtime")
    source_code: str = Field(..., max_length=MAX_SOURCE_CODE_BYTES, description="Candidate source code (max 50KB)")
    stdin: Optional[str] = Field(default="", max_length=MAX_STDIN_BYTES, description="Optional standard input (max 10KB)")

    @validator("language")
    def validate_language(cls, v: str) -> str:
        clean = runtime_registry.normalize_language_id(v)
        if not runtime_registry.is_runtime_supported(clean):
            allowed = sorted(runtime_registry.get_integrated_runtime_languages())
            raise ValueError(f"Unsupported programming language '{v}'. Allowed: {allowed}")
        return clean

    @validator("source_code")
    def validate_source_code(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Source code cannot be empty")
        return v


class CodeExecutionResult(BaseModel):
    """
    Normalized, sanitized code execution result returned to candidate.
    Never exposes internal sandbox URLs, API keys, or infrastructure details.
    """
    status: str = Field(
        ...,
        description="Normalized status: ACCEPTED | COMPILATION_ERROR | RUNTIME_ERROR | TIME_LIMIT_EXCEEDED | MEMORY_LIMIT_EXCEEDED | OUTPUT_LIMIT_EXCEEDED | INTERNAL_ERROR | SERVICE_UNAVAILABLE"
    )
    stdout: Optional[str] = Field(default=None, description="Standard output from execution (max 32KB)")
    stderr: Optional[str] = Field(default=None, description="Standard error output from execution (max 32KB)")
    compile_output: Optional[str] = Field(default=None, description="Compiler or syntax error output")
    execution_time: Optional[float] = Field(default=None, description="Execution CPU time in seconds")
    memory_used: Optional[int] = Field(default=None, description="Memory used in kilobytes")
    exit_code: Optional[int] = Field(default=None, description="Process exit code")
    message: Optional[str] = Field(default=None, description="Sanitized diagnostic message")

