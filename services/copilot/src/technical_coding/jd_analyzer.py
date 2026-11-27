import re
from typing import Dict, List, Optional, Tuple
from pydantic import BaseModel, Field

from services.copilot.src.technical_coding.constants import (
    CodingDifficulty,
    DEFAULT_QUESTIONS_PER_TOPIC,
    MAX_QUESTIONS,
)


class JDCodingAnalysisResult(BaseModel):
    """Structured coding-round configuration derived exclusively from the Job Description."""
    coding_topics: List[str] = Field(default_factory=list)
    executable_languages: List[str] = Field(default_factory=list)
    query_languages: List[str] = Field(default_factory=list)
    original_technologies: List[str] = Field(default_factory=list)
    non_coding_skills: List[str] = Field(default_factory=list)
    difficulty: str = Field(default=CodingDifficulty.MEDIUM.value)
    jd_experience_years: Optional[float] = None
    questions_per_topic: int = Field(default=DEFAULT_QUESTIONS_PER_TOPIC)
    recommended_number_of_questions: int = Field(default=DEFAULT_QUESTIONS_PER_TOPIC)


# Extensible alias -> canonical coding category mapping.
# React is resolved dynamically to TypeScript or JavaScript based on JD context.
CATEGORY_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "python": (
        "python", "fastapi", "flask", "django", "pandas", "numpy",
        "pytorch", "pydantic", "sqlalchemy", "celery", "tornado",
    ),
    "sql": (
        "sql", "postgresql", "postgres", "mysql", "sqlite", "sqlite3",
        "mssql", "sql server", "mariadb", "pl/sql", "t-sql", "tsql",
        "oracle sql", "snowflake", "redshift", "bigquery",
    ),
    "java": (
        "java", "spring boot", "springboot", "spring framework", "spring",
        "hibernate", "maven", "gradle", "quarkus", "micronaut",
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
    "xquery": (
        "xquery", "xml querying", "xml query",
    ),
}

QUERY_CATEGORIES = {"sql", "xquery"}
EXECUTABLE_CATEGORIES = {"python", "javascript", "java", "csharp", "typescript"}

NON_CODING_INFRA_KEYWORDS: Tuple[str, ...] = (
    "aws", "amazon web services", "azure", "gcp", "google cloud",
    "docker", "kubernetes", "k8s", "terraform", "ansible",
    "jenkins", "ci/cd", "github actions", "gitlab ci", "helm",
    "nginx", "prometheus", "grafana", "kafka", "rabbitmq", "redis",
    "linux", "ec2", "s3", "eks", "aks",
)

# Matches explicit JD coding/scripting requirement for an infra/cloud tool
_SCRIPTING_ACTION_RE = re.compile(
    r"\b(?:write|implement|script|scripting|coding|automate\s+with)\b",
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


def _find_keyword_match(jd_lower: str, keyword: str) -> Optional[str]:
    """Finds whole-term match for a technology keyword, handling symbols like C# and .NET."""
    escaped = re.escape(keyword)
    if keyword in ("c#", ".net", "pl/sql", "t-sql"):
        pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    else:
        pattern = rf"\b{escaped}\b"
    m = re.search(pattern, jd_lower, re.IGNORECASE)
    return m.group(0) if m else None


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

    # Remove matched ranges before scanning single-number expressions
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


def analyze_jd_for_coding(
    jd: Optional[str],
    questions_per_topic: int = DEFAULT_QUESTIONS_PER_TOPIC,
) -> JDCodingAnalysisResult:
    """
    Analyzes ONLY the Job Description to derive coding topics, normalized languages,
    preserved original JD technologies, excluded non-coding/infra skills,
    experience-based difficulty, and recommended question count.
    Never accepts or reads candidate resume data.
    """
    jd_text = jd.strip() if isinstance(jd, str) else ""
    jd_lower = jd_text.lower()

    coding_topics: List[str] = []
    original_technologies: List[str] = []
    seen_originals_lower = set()

    def _add_original(term: str) -> None:
        clean = term.strip()
        if clean and clean.lower() not in seen_originals_lower:
            seen_originals_lower.add(clean.lower())
            original_technologies.append(clean)

    def _add_topic(cat: str) -> None:
        if cat not in coding_topics:
            coding_topics.append(cat)

    for category, keywords in CATEGORY_KEYWORDS.items():
        for kw in keywords:
            matched = _find_keyword_match(jd_lower, kw)
            if matched:
                _add_topic(category)
                _add_original(matched)

    # React maps to TypeScript when TypeScript is present in the JD, otherwise JavaScript
    react_match = _find_keyword_match(jd_lower, "react") or _find_keyword_match(jd_lower, "reactjs")
    if react_match:
        target_cat = "typescript" if "typescript" in coding_topics else "javascript"
        _add_topic(target_cat)
        _add_original(react_match)

    # Classify non-coding infrastructure/cloud skills
    non_coding_skills: List[str] = []
    seen_non_coding = set()
    for infra_kw in NON_CODING_INFRA_KEYWORDS:
        matched = _find_keyword_match(jd_lower, infra_kw)
        if matched and matched.lower() not in seen_non_coding:
            seen_non_coding.add(matched.lower())
            non_coding_skills.append(matched)

    executable_languages = [c for c in coding_topics if c in EXECUTABLE_CATEGORIES]
    query_languages = [c for c in coding_topics if c in QUERY_CATEGORIES]

    exp_years = extract_jd_experience_years(jd_text)
    difficulty = map_experience_to_difficulty(exp_years)

    topic_count = len(coding_topics)
    recommended_count = min(MAX_QUESTIONS, topic_count * max(1, questions_per_topic)) if topic_count > 0 else 0

    return JDCodingAnalysisResult(
        coding_topics=coding_topics,
        executable_languages=executable_languages,
        query_languages=query_languages,
        original_technologies=original_technologies,
        non_coding_skills=non_coding_skills,
        difficulty=difficulty,
        jd_experience_years=exp_years,
        questions_per_topic=questions_per_topic,
        recommended_number_of_questions=recommended_count,
    )
