import hashlib
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from loguru import logger
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from services.auth.src.prompt_safety import harden_system_prompt, wrap_untrusted_data
from services.copilot.src.core.config import Settings
from services.copilot.src.technical_coding.constants import (
    CodingDifficulty,
    DEFAULT_QUESTIONS_PER_TOPIC,
    MAX_QUESTIONS,
)
from services.copilot.src.technical_coding.runtime_registry import (
    ExecutionMode,
    runtime_registry,
)
from services.copilot.src.technical_coding.schemas import (
    CandidateResponseFormat,
    TopicCategory,
    TopicDescriptor,
    TopicExecutionCapability,
    TopicProvenance,
)


class JDCodingAnalysisResult(BaseModel):
    """Structured coding-round configuration derived exclusively from the Job Description."""
    coding_topics: List[str] = Field(default_factory=list)
    programming_languages: List[str] = Field(default_factory=list)
    executable_languages: List[str] = Field(default_factory=list)
    query_languages: List[str] = Field(default_factory=list)
    topic_details: List[TopicDescriptor] = Field(default_factory=list)
    original_technologies: List[str] = Field(default_factory=list)
    non_coding_skills: List[str] = Field(default_factory=list)
    difficulty: str = Field(default=CodingDifficulty.MEDIUM.value)
    jd_experience_years: Optional[float] = None
    questions_per_topic: int = Field(default=DEFAULT_QUESTIONS_PER_TOPIC)
    recommended_number_of_questions: int = Field(default=DEFAULT_QUESTIONS_PER_TOPIC)


class _LLMProgrammingLanguageItem(BaseModel):
    name: str
    context_technologies: List[str] = Field(default_factory=list)


class _LLMQueryOrDataItem(BaseModel):
    name: str
    connected_to_coding_or_querying: bool = False


class _LLMJDExtractionOutput(BaseModel):
    programming_languages: List[_LLMProgrammingLanguageItem] = Field(default_factory=list)
    query_and_data_technologies: List[_LLMQueryOrDataItem] = Field(default_factory=list)
    non_coding_skills: List[str] = Field(default_factory=list)


# Display labels for canonical topics
CANONICAL_DISPLAY_LABELS: Dict[str, str] = {
    "python": "Python",
    "javascript": "JavaScript",
    "java": "Java",
    "csharp": "C#",
    "typescript": "TypeScript",
    "cpp": "C++",
    "go": "Go",
    "rust": "Rust",
    "scala": "Scala",
    "ruby": "Ruby",
    "kotlin": "Kotlin",
    "swift": "Swift",
    "php": "PHP",
    "c": "C",
    "r": "R",
    "sql": "SQL",
}

# Fallback & normalization keyword mappings for programming languages and frameworks.
# React is resolved dynamically to TypeScript or JavaScript based on JD context.
CATEGORY_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "python": (
        "python", "fastapi", "flask", "django", "pandas", "numpy",
        "pytorch", "pydantic", "sqlalchemy", "celery", "tornado", "pyspark",
    ),
    "java": (
        "java", "spring boot", "springboot", "spring framework", "spring",
        "hibernate", "maven", "gradle", "quarkus", "micronaut",
    ),
    "cpp": (
        "c++", "cpp", "stl", "boost", "cmake",
    ),
    "csharp": (
        "c#", "csharp", ".net core", ".net", "dotnet", "asp.net", "aspnet",
        "entity framework", "ef core", "blazor",
    ),
    "typescript": (
        "typescript", "angular", "nestjs",
    ),
    "javascript": (
        "javascript", "node.js", "nodejs", "express.js", "expressjs",
        "express", "next.js", "nextjs", "vue.js", "vuejs", "vue", "ecmascript",
    ),
    "go": (
        "golang", "go", "gin", "fiber",
    ),
    "rust": (
        "rust", "tokio", "actix",
    ),
    "scala": (
        "scala", "akka", "zio",
    ),
    "ruby": (
        "ruby", "rails", "ruby on rails",
    ),
    "kotlin": (
        "kotlin", "ktor",
    ),
    "swift": (
        "swift", "swiftui",
    ),
    "php": (
        "php", "laravel", "symfony",
    ),
}

# Generalized SQL/database/query technologies -> canonical topic "sql"
GENERALIZED_SQL_KEYWORDS: Tuple[str, ...] = (
    "sql", "postgresql", "postgres", "mysql", "sqlite", "sqlite3",
    "mssql", "sql server", "mariadb", "pl/sql", "t-sql", "tsql",
    "oracle sql", "snowflake", "redshift", "bigquery",
    "xquery", "xml querying", "xml query",
    "kafka", "apache kafka",
    "spark sql",
)

# Data technologies grouped under SQL ONLY when explicitly connected to coding, querying, or data processing
CONDITIONAL_DATA_KEYWORDS: Tuple[str, ...] = (
    "apache spark", "spark", "dbt", "apache airflow", "airflow",
    "dagster", "databricks", "delta lake", "apache iceberg", "iceberg",
)

NON_CODING_INFRA_KEYWORDS: Tuple[str, ...] = (
    "aws", "amazon web services", "azure", "gcp", "google cloud",
    "docker", "kubernetes", "k8s", "terraform", "ansible",
    "jenkins", "ci/cd", "github actions", "gitlab ci", "helm",
    "nginx", "prometheus", "grafana", "rabbitmq", "redis",
    "linux", "ec2", "s3", "eks", "aks",
)

# Reverse alias lookup for deterministic normalization of LLM-extracted terms
_FRAMEWORK_TO_LANGUAGE: Dict[str, str] = {}
for _lang, _kws in CATEGORY_KEYWORDS.items():
    for _kw in _kws:
        _FRAMEWORK_TO_LANGUAGE[_kw.lower()] = _lang

_SQL_KEYWORD_SET = {kw.lower() for kw in GENERALIZED_SQL_KEYWORDS}
_CONDITIONAL_DATA_SET = {kw.lower() for kw in CONDITIONAL_DATA_KEYWORDS}
_INFRA_KEYWORD_SET = {kw.lower() for kw in NON_CODING_INFRA_KEYWORDS}

# Matches explicit JD coding/querying/data-processing connection for conditional data technologies
_DATA_CODING_CONTEXT_RE = re.compile(
    r"\b(?:sql|query|queries|querying|code|coding|script|scripting|programming|"
    r"etl|elt|pipeline|pipelines|transform|transformation|transformations|"
    r"data\s+processing|workflow|workflows|orchestrat\w*|streaming|develop|developing|"
    r"build|building|write|writing|implement|implementing|optimiz\w*|job|jobs)\b",
    re.IGNORECASE,
)

# Experience patterns in JD text (ordered from ranges to single bounds)
_EXP_RANGE_RE = re.compile(
    r"\b(\d{1,2}(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d{1,2}(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EXP_SINGLE_RE = re.compile(
    r"(?:minimum|at\s+least|min\.?|over|more\s+than)?\s*\b(\d{1,2}(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:experience|exp)?\b",
    re.IGNORECASE,
)


_GROUNDING_ALIASES: Dict[str, Tuple[str, ...]] = {
    "go": ("go", "golang"),
    "golang": ("golang", "go"),
    "c#": ("c#", "csharp", "c-sharp"),
    "csharp": ("csharp", "c#", "c-sharp"),
    "c-sharp": ("c-sharp", "c#", "csharp"),
    "c++": ("c++", "cpp", "cplusplus"),
    "cpp": ("cpp", "c++", "cplusplus"),
    "cplusplus": ("cplusplus", "c++", "cpp"),
    "javascript": ("javascript", "js", "ecmascript"),
    "js": ("js", "javascript"),
    "typescript": ("typescript", "ts"),
    "ts": ("ts", "typescript"),
    "python": ("python", "python3"),
}


def _find_keyword_match(jd_lower: str, keyword: str) -> Optional[str]:
    """Finds whole-term match for a technology keyword, handling symbols like C#, C++, and .NET."""
    escaped = re.escape(keyword)
    if any(ch in keyword for ch in ("#", "+", ".", "/")):
        pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    else:
        pattern = rf"\b{escaped}\b"
    m = re.search(pattern, jd_lower, re.IGNORECASE)
    return m.group(0) if m else None


def _is_term_grounded_in_jd(jd_lower: str, term: str) -> bool:
    """
    Verifies an LLM-extracted technology term is present in the JD text using
    whole-term and symbol-boundary-aware matching (plus explicit language aliases).
    Never uses raw substring matching that could match short tokens inside unrelated words.
    """
    clean = (term or "").strip().lower()
    if not clean:
        return False
    candidates = _GROUNDING_ALIASES.get(clean, (clean,))
    return any(_find_keyword_match(jd_lower, candidate) is not None for candidate in candidates)


def _is_data_tech_connected_to_coding(jd_text: str, tech_term: str) -> bool:
    """Checks if a conditional data technology appears in a coding/querying/data-processing sentence."""
    escaped = re.escape(tech_term.strip())
    for line in re.split(r"[\n.!?;]+", jd_text):
        if re.search(rf"\b{escaped}\b", line, re.IGNORECASE):
            if _DATA_CODING_CONTEXT_RE.search(line):
                return True
    return False


def _display_label_for_topic(topic_id: str, raw_name: Optional[str] = None) -> str:
    if topic_id in CANONICAL_DISPLAY_LABELS:
        return CANONICAL_DISPLAY_LABELS[topic_id]
    cap = runtime_registry.get_capability(topic_id)
    if cap.display_label and cap.display_label.lower() != topic_id:
        return cap.display_label
    if raw_name and raw_name.strip():
        return raw_name.strip()
    return topic_id.capitalize()


def extract_jd_experience_years(jd: Optional[str]) -> Optional[float]:
    """
    Extracts the required years of experience exclusively from the Job Description.
    For ranges (e.g. '3-5 years', '2-6 years'), uses the upper bound deterministically.
    Returns None when the JD does not specify experience.
    """
    if not jd or not isinstance(jd, str):
        return None

    candidates: List[float] = []

    for m in _EXP_RANGE_RE.finditer(jd):
        try:
            low = float(m.group(1))
            high = float(m.group(2))
            if 0 <= low <= high <= 40:
                candidates.append(high)
        except ValueError:
            continue

    jd_without_ranges = _EXP_RANGE_RE.sub(" ", jd)
    for m in _EXP_SINGLE_RE.finditer(jd_without_ranges):
        try:
            val = float(m.group(1))
            if 0 <= val <= 40:
                candidates.append(val)
        except ValueError:
            continue

    if not candidates:
        return None
    return max(candidates)


def map_experience_to_difficulty(years: Optional[float]) -> str:
    """
    Maps JD experience requirement to CodingDifficulty:
    - 0-2 years -> easy
    - 3-5 years -> medium
    - 6+ years  -> moderately_difficult
    - Missing/unclear -> medium
    """
    if years is None:
        return CodingDifficulty.MEDIUM.value
    if years <= 2.0:
        return CodingDifficulty.EASY.value
    if years <= 5.0:
        return CodingDifficulty.MEDIUM.value
    return CodingDifficulty.MODERATELY_DIFFICULT.value


def _build_analysis_result(
    jd_text: str,
    prog_contexts: Dict[str, List[str]],
    prog_labels: Dict[str, str],
    sql_contexts: List[str],
    original_technologies: List[str],
    non_coding_skills: List[str],
    questions_per_topic: int,
) -> JDCodingAnalysisResult:
    """Builds a single consistent JDCodingAnalysisResult from normalized buckets."""
    coding_topics: List[str] = []
    programming_languages: List[str] = []
    query_languages: List[str] = []
    topic_details: List[TopicDescriptor] = []

    for lang_id, ctx_list in prog_contexts.items():
        if lang_id not in coding_topics:
            coding_topics.append(lang_id)
        if lang_id not in programming_languages:
            programming_languages.append(lang_id)
        cap = runtime_registry.get_capability(lang_id)
        topic_details.append(
            TopicDescriptor(
                id=lang_id,
                label=_display_label_for_topic(lang_id, prog_labels.get(lang_id)),
                category=TopicCategory.PROGRAMMING_LANGUAGE,
                source=TopicProvenance.JD_DERIVED,
                context_technologies=ctx_list,
                response_format=CandidateResponseFormat.CODE,
                editor_language=cap.editor_language or lang_id,
                execution_capability=TopicExecutionCapability(
                    runtime_supported=cap.runtime_supported,
                    execution_mode=cap.execution_mode,
                ),
            )
        )

    if sql_contexts:
        if "sql" not in coding_topics:
            coding_topics.append("sql")
        if "sql" not in query_languages:
            query_languages.append("sql")
        topic_details.append(
            TopicDescriptor(
                id="sql",
                label="SQL",
                category=TopicCategory.QUERY_GENERALIZED,
                source=TopicProvenance.JD_DERIVED,
                context_technologies=sql_contexts,
                response_format=CandidateResponseFormat.QUERY,
                editor_language="sql",
                execution_capability=TopicExecutionCapability(
                    runtime_supported=False,
                    execution_mode=ExecutionMode.SUBMIT_ONLY,
                ),
            )
        )

    executable_languages = [
        lang for lang in programming_languages if runtime_registry.is_runtime_supported(lang)
    ]

    exp_years = extract_jd_experience_years(jd_text)
    difficulty = map_experience_to_difficulty(exp_years)
    topic_count = len(coding_topics)
    recommended_count = (
        min(MAX_QUESTIONS, topic_count * max(1, questions_per_topic))
        if topic_count > 0
        else 0
    )

    return JDCodingAnalysisResult(
        coding_topics=coding_topics,
        programming_languages=programming_languages,
        executable_languages=executable_languages,
        query_languages=query_languages,
        topic_details=topic_details,
        original_technologies=original_technologies,
        non_coding_skills=non_coding_skills,
        difficulty=difficulty,
        jd_experience_years=exp_years,
        questions_per_topic=questions_per_topic,
        recommended_number_of_questions=recommended_count,
    )


def _normalize_llm_extraction(
    jd_text: str,
    extracted: _LLMJDExtractionOutput,
    questions_per_topic: int = DEFAULT_QUESTIONS_PER_TOPIC,
) -> JDCodingAnalysisResult:
    """Applies deterministic grouping, grounding, and provenance rules to LLM extraction output."""
    jd_lower = jd_text.lower()
    prog_contexts: Dict[str, List[str]] = {}
    prog_labels: Dict[str, str] = {}
    sql_contexts: List[str] = []
    original_technologies: List[str] = []
    non_coding_skills: List[str] = []

    seen_orig = set()
    seen_non_coding = set()

    def _add_unique(target: List[str], seen: set, item: str) -> None:
        clean = item.strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            target.append(clean)

    def _add_prog(lang_id: str, raw_label: str, ctx_terms: List[str]) -> None:
        if lang_id not in prog_contexts:
            prog_contexts[lang_id] = []
            prog_labels[lang_id] = raw_label
        for t in ctx_terms:
            clean_t = t.strip()
            if clean_t and clean_t.lower() not in {x.lower() for x in prog_contexts[lang_id]}:
                prog_contexts[lang_id].append(clean_t)
            _add_unique(original_technologies, seen_orig, clean_t)
            if clean_t.lower() == "pyspark":
                if "spark" not in {x.lower() for x in prog_contexts[lang_id]}:
                    prog_contexts[lang_id].append("spark")

    def _add_sql(term: str) -> None:
        clean_t = term.strip()
        if clean_t and clean_t.lower() not in {x.lower() for x in sql_contexts}:
            sql_contexts.append(clean_t)
        _add_unique(original_technologies, seen_orig, clean_t)

    # First pass: determine whether TypeScript is grounded in the JD (for React resolution)
    has_typescript = any(
        _is_term_grounded_in_jd(jd_lower, item.name)
        and runtime_registry.normalize_language_id(item.name) == "typescript"
        for item in extracted.programming_languages
    ) or bool(_find_keyword_match(jd_lower, "typescript"))

    for item in extracted.programming_languages:
        raw_name = (item.name or "").strip()
        if not raw_name or not _is_term_grounded_in_jd(jd_lower, raw_name):
            continue
        low = raw_name.lower()
        grounded_ctx = [
            c.strip() for c in (item.context_technologies or [])
            if c.strip() and _is_term_grounded_in_jd(jd_lower, c)
        ]

        # Guardrail: prevent SQL/data/infra items misclassified as programming languages
        if low in _SQL_KEYWORD_SET or runtime_registry.is_query_language(low):
            _add_sql(raw_name)
            for c in grounded_ctx:
                _add_sql(c)
            continue
        if low in _INFRA_KEYWORD_SET:
            _add_unique(non_coding_skills, seen_non_coding, raw_name)
            continue
        if low in ("react", "reactjs"):
            target = "typescript" if has_typescript else "javascript"
            _add_prog(target, _display_label_for_topic(target), [raw_name, *grounded_ctx])
            continue

        mapped = _FRAMEWORK_TO_LANGUAGE.get(low) or runtime_registry.normalize_language_id(raw_name)
        if runtime_registry.is_query_language(mapped):
            _add_sql(raw_name)
            continue
        if mapped in _INFRA_KEYWORD_SET:
            _add_unique(non_coding_skills, seen_non_coding, raw_name)
            continue

        _add_prog(mapped, raw_name, [raw_name, *grounded_ctx])

    for item in extracted.query_and_data_technologies:
        raw_name = (item.name or "").strip()
        if not raw_name or not _is_term_grounded_in_jd(jd_lower, raw_name):
            continue
        low = raw_name.lower()

        if low == "pyspark":
            _add_prog("python", "Python", [raw_name])
            continue
        if low in _SQL_KEYWORD_SET or runtime_registry.is_query_language(low):
            _add_sql(raw_name)
            continue
        if low in _CONDITIONAL_DATA_SET:
            if item.connected_to_coding_or_querying or _is_data_tech_connected_to_coding(jd_text, raw_name):
                _add_sql(raw_name)
            else:
                _add_unique(non_coding_skills, seen_non_coding, raw_name)
            continue
        if low in _INFRA_KEYWORD_SET:
            _add_unique(non_coding_skills, seen_non_coding, raw_name)
            continue
        if item.connected_to_coding_or_querying:
            _add_sql(raw_name)
        else:
            _add_unique(non_coding_skills, seen_non_coding, raw_name)

    for skill in extracted.non_coding_skills:
        raw_skill = (skill or "").strip()
        if not raw_skill or not _is_term_grounded_in_jd(jd_lower, raw_skill):
            continue
        low = raw_skill.lower()
        # Kafka always maps to SQL as contextual metadata per approved rule
        if low in ("kafka", "apache kafka"):
            _add_sql(raw_skill)
            continue
        if low not in seen_orig:
            _add_unique(non_coding_skills, seen_non_coding, raw_skill)

    return _build_analysis_result(
        jd_text=jd_text,
        prog_contexts=prog_contexts,
        prog_labels=prog_labels,
        sql_contexts=sql_contexts,
        original_technologies=original_technologies,
        non_coding_skills=non_coding_skills,
        questions_per_topic=questions_per_topic,
    )


def analyze_jd_for_coding(
    jd: Optional[str],
    questions_per_topic: int = DEFAULT_QUESTIONS_PER_TOPIC,
) -> JDCodingAnalysisResult:
    """
    Deterministic JD-only analyzer (also used as fallback when LLM extraction is unavailable).
    Derives coding topics, normalized programming/query languages, preserved original JD
    technologies, non-coding skills, difficulty, and recommended question count.
    Never accepts or reads candidate resume data.
    """
    jd_text = jd.strip() if isinstance(jd, str) else ""
    jd_lower = jd_text.lower()

    prog_contexts: Dict[str, List[str]] = {}
    prog_labels: Dict[str, str] = {}
    sql_contexts: List[str] = []
    original_technologies: List[str] = []
    non_coding_skills: List[str] = []

    seen_orig = set()
    seen_non_coding = set()

    def _add_original(term: str) -> None:
        clean = term.strip()
        if clean and clean.lower() not in seen_orig:
            seen_orig.add(clean.lower())
            original_technologies.append(clean)

    def _add_prog(lang_id: str, term: str) -> None:
        if lang_id not in prog_contexts:
            prog_contexts[lang_id] = []
            prog_labels[lang_id] = _display_label_for_topic(lang_id)
        clean = term.strip()
        if clean and clean.lower() not in {x.lower() for x in prog_contexts[lang_id]}:
            prog_contexts[lang_id].append(clean)
        _add_original(clean)
        if clean.lower() == "pyspark" and "spark" not in {x.lower() for x in prog_contexts[lang_id]}:
            prog_contexts[lang_id].append("spark")

    def _add_sql(term: str) -> None:
        clean = term.strip()
        if clean and clean.lower() not in {x.lower() for x in sql_contexts}:
            sql_contexts.append(clean)
        _add_original(clean)

    for category, keywords in CATEGORY_KEYWORDS.items():
        for kw in keywords:
            matched = _find_keyword_match(jd_lower, kw)
            if matched:
                _add_prog(category, matched)

    # React maps to TypeScript when TypeScript is present in the JD, otherwise JavaScript
    react_match = _find_keyword_match(jd_lower, "react") or _find_keyword_match(jd_lower, "reactjs")
    if react_match:
        target_cat = "typescript" if "typescript" in prog_contexts else "javascript"
        _add_prog(target_cat, react_match)

    # Generalized SQL / database / query / Kafka technologies
    for sql_kw in GENERALIZED_SQL_KEYWORDS:
        matched = _find_keyword_match(jd_lower, sql_kw)
        if matched:
            _add_sql(matched)

    # Conditional data technologies (Spark, dbt, Airflow, Dagster, Databricks, etc.)
    for data_kw in CONDITIONAL_DATA_KEYWORDS:
        matched = _find_keyword_match(jd_lower, data_kw)
        if matched:
            # Avoid duplicating "spark" if "spark sql" or "pyspark" was already matched unless standalone
            if data_kw == "spark" and (
                "pyspark" in seen_orig or "spark sql" in seen_orig or "apache spark" in seen_orig
            ):
                continue
            if _is_data_tech_connected_to_coding(jd_text, data_kw):
                _add_sql(matched)
            elif matched.lower() not in seen_non_coding:
                seen_non_coding.add(matched.lower())
                non_coding_skills.append(matched)

    # Non-coding infrastructure/cloud skills
    for infra_kw in NON_CODING_INFRA_KEYWORDS:
        matched = _find_keyword_match(jd_lower, infra_kw)
        if matched and matched.lower() not in seen_non_coding:
            seen_non_coding.add(matched.lower())
            non_coding_skills.append(matched)

    return _build_analysis_result(
        jd_text=jd_text,
        prog_contexts=prog_contexts,
        prog_labels=prog_labels,
        sql_contexts=sql_contexts,
        original_technologies=original_technologies,
        non_coding_skills=non_coding_skills,
        questions_per_topic=questions_per_topic,
    )


def _clean_json_loads(text: str) -> dict:
    clean_text = (text or "").strip()
    if clean_text.startswith("```"):
        lines = clean_text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        clean_text = "\n".join(lines).strip()
    return json.loads(clean_text)


class JDTechnologyExtractor:
    """
    Async LLM-based JD technology extractor with deterministic normalization and safe fallback.
    Extracts only from Job Description text; never accepts candidate resume data.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        client: Optional[AsyncOpenAI] = None,
        timeout: float = 15.0,
        cache_ttl_seconds: float = 30.0,
    ):
        self.api_key = api_key if api_key is not None else Settings.DEEPSEEK_API_KEY
        self.model = model or Settings.DEEPSEEK_MODEL
        self.base_url = (base_url or Settings.DEEPSEEK_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._explicit_client = client
        self._cache_ttl_seconds = cache_ttl_seconds
        self._recent_cache: Dict[str, Tuple[float, JDCodingAnalysisResult]] = {}

    def _has_usable_credentials(self) -> bool:
        if self._explicit_client is not None:
            return True
        return bool(self.api_key and self.api_key != "sk-dummy")

    def _get_client(self) -> AsyncOpenAI:
        if self._explicit_client is not None:
            return self._explicit_client
        return AsyncOpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
        )

    @staticmethod
    def _build_system_prompt() -> str:
        return (
            "You are a technical recruiter and software architect analyzing ONLY a Job Description (JD).\n"
            "Extract technologies explicitly present in the JD into three JSON lists:\n"
            "1. programming_languages: distinct programming languages (e.g. Python, Java, C++, C#, JavaScript, TypeScript, Go, Rust, Scala, Ruby) "
            "with their associated frameworks/libraries from the JD in context_technologies (e.g. FastAPI, Django, Spring Boot, STL, .NET, Node.js, PySpark).\n"
            "2. query_and_data_technologies: SQL dialects, databases, data warehouses, query languages, Kafka, or data tools (e.g. SQL, PostgreSQL, MySQL, SQL Server, Snowflake, BigQuery, Redshift, XQuery, Kafka, Spark SQL, Spark, dbt, Airflow, Dagster, Databricks). "
            "Set connected_to_coding_or_querying=true ONLY if the JD explicitly connects that technology to coding, querying, SQL, or data processing/pipelines.\n"
            "3. non_coding_skills: purely cloud, infrastructure, DevOps, or operational tools (e.g. AWS, Azure, GCP, Docker, Kubernetes, Terraform, CI/CD, Git).\n\n"
            "Rules:\n"
            "- Only include technologies explicitly mentioned in the JD.\n"
            "- Do NOT classify soft skills or generic processes as coding technologies.\n"
            "- Return ONLY valid JSON matching:\n"
            '{"programming_languages": [{"name": "...", "context_technologies": ["..."]}], '
            '"query_and_data_technologies": [{"name": "...", "connected_to_coding_or_querying": true}], '
            '"non_coding_skills": ["..."]}'
        )

    async def extract(
        self,
        jd: Optional[str],
        questions_per_topic: int = DEFAULT_QUESTIONS_PER_TOPIC,
    ) -> JDCodingAnalysisResult:
        jd_text = jd.strip() if isinstance(jd, str) else ""
        if not jd_text or not self._has_usable_credentials():
            return analyze_jd_for_coding(jd_text, questions_per_topic=questions_per_topic)

        # Short-TTL cache avoids duplicate LLM calls across router.py -> repo.create_session()
        # -> create_or_get_technical_session() for the same JD.
        cache_key = None
        if self._cache_ttl_seconds > 0 and self._explicit_client is None:
            jd_hash = hashlib.sha256(jd_text.encode("utf-8")).hexdigest()
            cache_key = f"{self.model}:{questions_per_topic}:{jd_hash}"
            cached = self._recent_cache.get(cache_key)
            if cached is not None:
                ts, cached_result = cached
                if (time.monotonic() - ts) <= self._cache_ttl_seconds:
                    return cached_result.model_copy(deep=True)
                self._recent_cache.pop(cache_key, None)

        try:
            client = self._get_client()
            resp = await client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": harden_system_prompt(self._build_system_prompt())},
                    {"role": "user", "content": wrap_untrusted_data("job_description", jd_text)},
                ],
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            raw_content = resp.choices[0].message.content or ""
            parsed_dict = _clean_json_loads(raw_content)
            parsed = _LLMJDExtractionOutput(**parsed_dict)
            result = _normalize_llm_extraction(
                jd_text=jd_text,
                extracted=parsed,
                questions_per_topic=questions_per_topic,
            )
            if cache_key is not None:
                if len(self._recent_cache) >= 32:
                    self._recent_cache.clear()
                self._recent_cache[cache_key] = (time.monotonic(), result.model_copy(deep=True))
            return result
        except Exception as exc:
            logger.warning(f"[JDAnalyzer] LLM extraction failed, falling back to deterministic analyzer: {exc}")
            return analyze_jd_for_coding(jd_text, questions_per_topic=questions_per_topic)


jd_technology_extractor = JDTechnologyExtractor()


async def analyze_jd_for_coding_async(
    jd: Optional[str],
    questions_per_topic: int = DEFAULT_QUESTIONS_PER_TOPIC,
) -> JDCodingAnalysisResult:
    """Async JD coding analyzer using LLM extraction with deterministic normalization & fallback."""
    return await jd_technology_extractor.extract(jd, questions_per_topic=questions_per_topic)
