from enum import Enum
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from services.copilot.src.technical_coding.constants import (
    ProgrammingLanguage,
    QueryLanguage,
)


class ExecutionMode(str, Enum):
    """Execution capability mode for a language or coding topic."""
    RUN_AND_SUBMIT = "run_and_submit"
    SUBMIT_ONLY = "submit_only"


class RuntimeCapability(BaseModel):
    """Execution capability metadata for a canonical language or topic."""
    language_id: str
    display_label: str
    runtime_supported: bool = False
    execution_mode: ExecutionMode = ExecutionMode.SUBMIT_ONLY
    editor_language: Optional[str] = None
    piston_language: Optional[str] = None
    entrypoint_filename: Optional[str] = None


# Canonical alias normalization table (language identity independent of runtime support)
LANGUAGE_ALIASES: Dict[str, str] = {
    "py": "python",
    "python3": "python",
    "js": "javascript",
    "node": "javascript",
    "node.js": "javascript",
    "nodejs": "javascript",
    "ts": "typescript",
    "c#": "csharp",
    "c-sharp": "csharp",
    "c++": "cpp",
    "cplusplus": "cpp",
    "golang": "go",
}

# Authoritative integrated compiler/runtime capabilities (Piston-backed)
INTEGRATED_RUNTIMES: Dict[str, RuntimeCapability] = {
    ProgrammingLanguage.PYTHON.value: RuntimeCapability(
        language_id=ProgrammingLanguage.PYTHON.value,
        display_label="Python",
        runtime_supported=True,
        execution_mode=ExecutionMode.RUN_AND_SUBMIT,
        editor_language="python",
        piston_language="python",
        entrypoint_filename="solution.py",
    ),
    ProgrammingLanguage.JAVASCRIPT.value: RuntimeCapability(
        language_id=ProgrammingLanguage.JAVASCRIPT.value,
        display_label="JavaScript",
        runtime_supported=True,
        execution_mode=ExecutionMode.RUN_AND_SUBMIT,
        editor_language="javascript",
        piston_language="javascript",
        entrypoint_filename="solution.js",
    ),
    ProgrammingLanguage.JAVA.value: RuntimeCapability(
        language_id=ProgrammingLanguage.JAVA.value,
        display_label="Java",
        runtime_supported=True,
        execution_mode=ExecutionMode.RUN_AND_SUBMIT,
        editor_language="java",
        piston_language="java-compiled",
        entrypoint_filename="Main.java",
    ),
    ProgrammingLanguage.CSHARP.value: RuntimeCapability(
        language_id=ProgrammingLanguage.CSHARP.value,
        display_label="C#",
        runtime_supported=True,
        execution_mode=ExecutionMode.RUN_AND_SUBMIT,
        editor_language="csharp",
        piston_language="csharp",
        entrypoint_filename="Program.cs",
    ),
    ProgrammingLanguage.TYPESCRIPT.value: RuntimeCapability(
        language_id=ProgrammingLanguage.TYPESCRIPT.value,
        display_label="TypeScript",
        runtime_supported=True,
        execution_mode=ExecutionMode.RUN_AND_SUBMIT,
        editor_language="typescript",
        piston_language="typescript",
        entrypoint_filename="solution.ts",
    ),
}

# Known Submit-only programming languages (no integrated Piston runtime)
SUBMIT_ONLY_PROGRAMMING_LANGUAGES: Dict[str, RuntimeCapability] = {
    "cpp": RuntimeCapability(
        language_id="cpp",
        display_label="C++",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="cpp",
    ),
    "go": RuntimeCapability(
        language_id="go",
        display_label="Go",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="go",
    ),
    "rust": RuntimeCapability(
        language_id="rust",
        display_label="Rust",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="rust",
    ),
    "scala": RuntimeCapability(
        language_id="scala",
        display_label="Scala",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="scala",
    ),
    "c": RuntimeCapability(
        language_id="c",
        display_label="C",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="c",
    ),
    "ruby": RuntimeCapability(
        language_id="ruby",
        display_label="Ruby",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="ruby",
    ),
    "kotlin": RuntimeCapability(
        language_id="kotlin",
        display_label="Kotlin",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="kotlin",
    ),
    "swift": RuntimeCapability(
        language_id="swift",
        display_label="Swift",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="swift",
    ),
    "php": RuntimeCapability(
        language_id="php",
        display_label="PHP",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="php",
    ),
    "r": RuntimeCapability(
        language_id="r",
        display_label="R",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="r",
    ),
}

# Submit-only query languages (LLM-evaluated, never executed via Piston)
QUERY_LANGUAGE_CAPABILITIES: Dict[str, RuntimeCapability] = {
    QueryLanguage.SQL.value: RuntimeCapability(
        language_id=QueryLanguage.SQL.value,
        display_label="SQL",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="sql",
    ),
    QueryLanguage.XQUERY.value: RuntimeCapability(
        language_id=QueryLanguage.XQUERY.value,
        display_label="XQuery",
        runtime_supported=False,
        execution_mode=ExecutionMode.SUBMIT_ONLY,
        editor_language="xml",
    ),
}


# Broad non-language coding domains (disallowed in TechnicalCodingConfig.languages,
# but valid as conceptual topic submission targets when authorized by the published question).
CONCEPTUAL_DOMAIN_IDENTIFIERS = frozenset({
    "dsa", "system design", "system_design", "api design", "api_design",
})

# Known non-language identifiers (infrastructure, cloud, databases, frameworks, and broad domains)
# that must never be accepted into TechnicalCodingConfig.languages.
NON_LANGUAGE_IDENTIFIERS = frozenset({
    # Infrastructure / Cloud / DevOps / Messaging
    "aws", "amazon web services", "azure", "gcp", "google cloud",
    "docker", "kubernetes", "k8s", "terraform", "ansible",
    "jenkins", "ci/cd", "github actions", "gitlab ci", "helm",
    "nginx", "prometheus", "grafana", "kafka", "rabbitmq", "redis",
    "linux", "ec2", "s3", "eks", "aks", "git",
    # Databases / Warehouses / Data platforms
    "postgresql", "postgres", "mysql", "sqlite", "sqlite3",
    "mssql", "sql server", "mariadb", "pl/sql", "t-sql", "tsql",
    "oracle sql", "snowflake", "redshift", "bigquery",
    "dbt", "airflow", "apache airflow", "dagster", "databricks",
    "delta lake", "iceberg", "apache iceberg", "spark", "apache spark",
    "pyspark", "spark sql",
    # Frameworks / Libraries (belong in context_technologies, not languages)
    "fastapi", "flask", "django", "pandas", "numpy", "pytorch",
    "pydantic", "sqlalchemy", "celery", "tornado",
    "spring", "spring boot", "springboot", "spring framework",
    "hibernate", "maven", "gradle", "quarkus", "micronaut",
    ".net", ".net core", "dotnet", "asp.net", "aspnet",
    "entity framework", "ef core", "blazor",
    "angular", "nestjs", "express", "express.js", "expressjs",
    "next.js", "nextjs", "vue", "vue.js", "vuejs", "react", "reactjs",
}) | CONCEPTUAL_DOMAIN_IDENTIFIERS

# Identifiers that are never valid as candidate submission languages/topics
DISALLOWED_SUBMISSION_IDENTIFIERS = NON_LANGUAGE_IDENTIFIERS - CONCEPTUAL_DOMAIN_IDENTIFIERS


class RuntimeCapabilityRegistry:
    """
    Authoritative, runtime-independent capability registry for coding languages and topics.
    Decouples language/topic identity from whether an integrated execution sandbox exists.
    """

    def normalize_language_id(self, language: Optional[str]) -> str:
        """Normalizes a language name or common alias to its canonical lowercase slug."""
        clean = (language or "").strip().lower()
        if not clean:
            return ""
        return LANGUAGE_ALIASES.get(clean, clean)

    def get_integrated_runtime_languages(self) -> List[str]:
        """Returns canonical IDs of languages with integrated compiler/runtime execution support."""
        return list(INTEGRATED_RUNTIMES.keys())

    def is_runtime_supported(self, language: Optional[str]) -> bool:
        """Returns True iff the given language has an integrated execution runtime."""
        norm = self.normalize_language_id(language)
        return norm in INTEGRATED_RUNTIMES

    def get_execution_mode(self, language_or_topic: Optional[str]) -> ExecutionMode:
        """Returns RUN_AND_SUBMIT for integrated runtimes, otherwise SUBMIT_ONLY."""
        if self.is_runtime_supported(language_or_topic):
            return ExecutionMode.RUN_AND_SUBMIT
        return ExecutionMode.SUBMIT_ONLY

    def is_query_language(self, language: Optional[str]) -> bool:
        """Returns True if the canonical ID is a Submit-only query language (sql/xquery)."""
        norm = self.normalize_language_id(language)
        return norm in QUERY_LANGUAGE_CAPABILITIES

    def is_known_language_id(self, language: Optional[str]) -> bool:
        """Returns True if the canonical ID is a known programming or query language."""
        norm = self.normalize_language_id(language)
        return (
            norm in INTEGRATED_RUNTIMES
            or norm in SUBMIT_ONLY_PROGRAMMING_LANGUAGES
            or norm in QUERY_LANGUAGE_CAPABILITIES
        )

    def is_non_language_identifier(self, identifier: Optional[str]) -> bool:
        """Returns True if the identifier is a known non-language tech (infra, DB, framework, domain)."""
        raw_clean = (identifier or "").strip().lower()
        norm = self.normalize_language_id(identifier)
        return raw_clean in NON_LANGUAGE_IDENTIFIERS or norm in NON_LANGUAGE_IDENTIFIERS

    def is_disallowed_submission_identifier(self, identifier: Optional[str]) -> bool:
        """Returns True if the identifier is an infra/DB/framework token disallowed as a submission target."""
        raw_clean = (identifier or "").strip().lower()
        norm = self.normalize_language_id(identifier)
        return raw_clean in DISALLOWED_SUBMISSION_IDENTIFIERS or norm in DISALLOWED_SUBMISSION_IDENTIFIERS

    def validate_programming_language(self, language: Optional[str]) -> str:
        """
        Normalizes and validates a programming language entry for TechnicalCodingConfig.languages.
        Rejects empty values, query languages (sql/xquery), and known non-language identifiers,
        while allowing arbitrary programming languages regardless of runtime availability.
        """
        norm = self.normalize_language_id(language)
        if not norm:
            raise ValueError("Programming language entry cannot be empty")
        if self.is_query_language(norm):
            raise ValueError(
                f"Query language '{language}' belongs in 'query_languages', not 'languages'."
            )
        if self.is_non_language_identifier(language):
            raise ValueError(
                f"'{language}' is not a programming language and cannot be added to 'languages'."
            )
        return norm

    def get_capability(self, language_or_topic: Optional[str]) -> RuntimeCapability:
        """
        Resolves runtime capability metadata for any language or topic.
        Unknown programming languages safely resolve to Submit-only without failing.
        """
        norm = self.normalize_language_id(language_or_topic)
        if norm in INTEGRATED_RUNTIMES:
            return INTEGRATED_RUNTIMES[norm]
        if norm in SUBMIT_ONLY_PROGRAMMING_LANGUAGES:
            return SUBMIT_ONLY_PROGRAMMING_LANGUAGES[norm]
        if norm in QUERY_LANGUAGE_CAPABILITIES:
            return QUERY_LANGUAGE_CAPABILITIES[norm]

        display = (language_or_topic or "").strip() or norm.upper()
        return RuntimeCapability(
            language_id=norm,
            display_label=display,
            runtime_supported=False,
            execution_mode=ExecutionMode.SUBMIT_ONLY,
            editor_language=norm or None,
        )


runtime_registry = RuntimeCapabilityRegistry()
