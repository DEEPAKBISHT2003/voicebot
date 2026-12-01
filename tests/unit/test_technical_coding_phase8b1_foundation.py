import pytest
from pydantic import ValidationError

from services.copilot.src.technical_coding.constants import ProgrammingLanguage
from services.copilot.src.technical_coding.execution_schemas import CandidateCodeExecutionRequest
from services.copilot.src.technical_coding.runtime_registry import (
    ExecutionMode,
    runtime_registry,
)
from services.copilot.src.technical_coding.schemas import (
    CandidateResponseFormat,
    TechnicalCodingConfig,
    TechnicalCodingSessionResponse,
    TopicCategory,
    TopicDescriptor,
    TopicProvenance,
)


def test_01_integrated_runtime_languages():
    """Existing five integrated Piston runtimes resolve to RUN_AND_SUBMIT."""
    expected = {
        ProgrammingLanguage.PYTHON.value,
        ProgrammingLanguage.JAVASCRIPT.value,
        ProgrammingLanguage.JAVA.value,
        ProgrammingLanguage.CSHARP.value,
        ProgrammingLanguage.TYPESCRIPT.value,
    }
    assert set(runtime_registry.get_integrated_runtime_languages()) == expected

    for lang in expected:
        assert runtime_registry.is_runtime_supported(lang) is True
        assert runtime_registry.get_execution_mode(lang) == ExecutionMode.RUN_AND_SUBMIT
        cap = runtime_registry.get_capability(lang)
        assert cap.runtime_supported is True
        assert cap.execution_mode == ExecutionMode.RUN_AND_SUBMIT
        assert cap.piston_language is not None
        assert cap.entrypoint_filename is not None


@pytest.mark.parametrize(
    "raw_lang,expected_id,expected_label",
    [
        ("cpp", "cpp", "C++"),
        ("C++", "cpp", "C++"),
        ("go", "go", "Go"),
        ("Golang", "go", "Go"),
        ("rust", "rust", "Rust"),
        ("scala", "scala", "Scala"),
    ],
)
def test_02_submit_only_programming_languages(raw_lang, expected_id, expected_label):
    """C++, Go, Rust, and Scala are valid programming languages with Submit-only capability."""
    assert runtime_registry.normalize_language_id(raw_lang) == expected_id
    assert runtime_registry.is_runtime_supported(raw_lang) is False
    assert runtime_registry.get_execution_mode(raw_lang) == ExecutionMode.SUBMIT_ONLY

    cap = runtime_registry.get_capability(raw_lang)
    assert cap.language_id == expected_id
    assert cap.display_label == expected_label
    assert cap.runtime_supported is False
    assert cap.execution_mode == ExecutionMode.SUBMIT_ONLY
    assert cap.editor_language == expected_id


def test_03_sql_generalized_query_topic():
    """SQL resolves as generalized query topic with Submit-only capability."""
    assert runtime_registry.is_query_language("sql") is True
    assert runtime_registry.is_runtime_supported("sql") is False
    assert runtime_registry.get_execution_mode("sql") == ExecutionMode.SUBMIT_ONLY

    topic = TopicDescriptor(
        id="sql",
        label="SQL",
        category=TopicCategory.QUERY_GENERALIZED,
        source=TopicProvenance.JD_DERIVED,
        context_technologies=["postgresql", "snowflake", "kafka"],
        response_format=CandidateResponseFormat.QUERY,
        editor_language="sql",
    )
    cap = topic.resolve_execution_capability()
    assert cap.runtime_supported is False
    assert cap.execution_mode == ExecutionMode.SUBMIT_ONLY
    assert topic.context_technologies == ["postgresql", "snowflake", "kafka"]


def test_04_topic_descriptors_with_and_without_editor_language():
    """Topic descriptors support broad domains without requiring an editor language or compiler."""
    dsa_topic = TopicDescriptor(
        id="dsa",
        label="Data Structures & Algorithms",
        category=TopicCategory.ALGORITHM_DATA_STRUCTURE,
        source=TopicProvenance.INTERVIEWER_ADDED,
        response_format=CandidateResponseFormat.CODE,
        editor_language="python",
    )
    assert dsa_topic.editor_language == "python"
    assert dsa_topic.resolve_execution_capability().execution_mode == ExecutionMode.SUBMIT_ONLY

    sys_design_topic = TopicDescriptor(
        id="system_design",
        label="System Design",
        category=TopicCategory.SYSTEM_API_DESIGN,
        source=TopicProvenance.INTERVIEWER_ADDED,
        response_format=CandidateResponseFormat.TEXT_OR_CODE,
        editor_language=None,
    )
    assert sys_design_topic.editor_language is None
    assert sys_design_topic.execution_capability.runtime_supported is False
    assert sys_design_topic.execution_capability.execution_mode == ExecutionMode.SUBMIT_ONLY
    assert sys_design_topic.resolve_execution_capability().runtime_supported is False


def test_05_provenance_jd_derived_vs_interviewer_added():
    """Provenance distinguishes jd_derived from interviewer_added while keeping jd_topics intact."""
    cfg = TechnicalCodingConfig(
        enabled=True,
        jd_derived=True,
        languages=["python", "go"],
        query_languages=["sql"],
        topics=["python", "sql", "go", "system_design"],
        jd_topics=["python", "sql"],
        topic_details=[
            TopicDescriptor(
                id="python",
                label="Python",
                category=TopicCategory.PROGRAMMING_LANGUAGE,
                source=TopicProvenance.JD_DERIVED,
                context_technologies=["fastapi", "pyspark"],
                editor_language="python",
            ),
            TopicDescriptor(
                id="sql",
                label="SQL",
                category=TopicCategory.QUERY_GENERALIZED,
                source=TopicProvenance.JD_DERIVED,
                context_technologies=["postgresql", "spark sql", "kafka"],
                response_format=CandidateResponseFormat.QUERY,
                editor_language="sql",
            ),
            TopicDescriptor(
                id="go",
                label="Go",
                category=TopicCategory.PROGRAMMING_LANGUAGE,
                source=TopicProvenance.INTERVIEWER_ADDED,
                editor_language="go",
            ),
            TopicDescriptor(
                id="system_design",
                label="System Design",
                category=TopicCategory.SYSTEM_API_DESIGN,
                source=TopicProvenance.INTERVIEWER_ADDED,
                response_format=CandidateResponseFormat.TEXT_OR_CODE,
            ),
        ],
    )
    assert cfg.jd_topics == ["python", "sql"]
    assert [t.source for t in cfg.topic_details] == [
        TopicProvenance.JD_DERIVED,
        TopicProvenance.JD_DERIVED,
        TopicProvenance.INTERVIEWER_ADDED,
        TopicProvenance.INTERVIEWER_ADDED,
    ]


def test_06_legacy_configuration_compatibility():
    """Legacy persisted session configurations without topic_details or jd_topics remain readable."""
    legacy_payload = {
        "id": "fd7ed2e2-7cec-4a65-b2a5-6fc24139bf92",
        "copilot_session_id": "8ba875ac-5c04-4583-82f5-a03b27509494",
        "status": "COMPLETED",
        "configuration": {
            "enabled": True,
            "jd_derived": True,
            "topics": ["python", "sql", "java"],
            "languages": ["python", "java"],
            "query_languages": ["sql"],
            "original_technologies": ["python", "fastapi", "sql", "postgresql", "java"],
            "difficulty": "medium",
            "number_of_questions": 6,
            "questions_per_topic": 2,
        },
    }
    resp = TechnicalCodingSessionResponse(**legacy_payload)
    assert resp.configuration.topics == ["python", "sql", "java"]
    assert resp.configuration.languages == ["python", "java"]
    assert resp.configuration.query_languages == ["sql"]
    assert resp.configuration.topic_details is None
    assert resp.configuration.jd_topics is None


def test_07_all_programming_languages_representable_in_config():
    """All programming languages (including non-runtime and future ones) are representable in languages."""
    cfg = TechnicalCodingConfig(
        enabled=True,
        languages=["Python", "C++", "Golang", "Rust", "Scala", "Ruby", "Elixir", "C++"],
    )
    assert cfg.languages == ["python", "cpp", "go", "rust", "scala", "ruby", "elixir"]


@pytest.mark.parametrize("query_lang", ["sql", "SQL", "xquery", "XQuery"])
def test_07a_config_languages_rejects_query_languages(query_lang):
    """Query languages SQL and XQuery must be rejected from TechnicalCodingConfig.languages."""
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(enabled=True, languages=[query_lang])


@pytest.mark.parametrize(
    "non_lang",
    [
        "aws",
        "Docker",
        "kubernetes",
        "PostgreSQL",
        "FastAPI",
        "Spring Boot",
        "Snowflake",
        "Kafka",
        "System Design",
    ],
)
def test_07b_config_languages_rejects_non_language_identifiers(non_lang):
    """Known infrastructure, database, framework, and domain identifiers are rejected from languages."""
    with pytest.raises(ValidationError):
        TechnicalCodingConfig(enabled=True, languages=[non_lang])


def test_07c_config_languages_alias_normalization():
    """Alias normalization maps common variants cleanly in TechnicalCodingConfig.languages."""
    cfg = TechnicalCodingConfig(
        enabled=True,
        languages=["C++", "Golang", "C#", "Node.js", "py"],
    )
    assert cfg.languages == ["cpp", "go", "csharp", "javascript", "python"]


def test_07d_stale_execution_capability_metadata_never_overrides_registry():
    """Persisted or supplied stale execution_capability cannot override runtime_registry."""
    stale_go = TopicDescriptor(
        id="go",
        label="Go",
        category=TopicCategory.PROGRAMMING_LANGUAGE,
        execution_capability={"runtime_supported": True, "execution_mode": "run_and_submit"},
    )
    assert stale_go.execution_capability.runtime_supported is False
    assert stale_go.execution_capability.execution_mode == ExecutionMode.SUBMIT_ONLY
    assert stale_go.resolve_execution_capability().execution_mode == ExecutionMode.SUBMIT_ONLY

    stale_python = TopicDescriptor(
        id="python",
        label="Python",
        category=TopicCategory.PROGRAMMING_LANGUAGE,
        execution_capability={"runtime_supported": False, "execution_mode": "submit_only"},
    )
    assert stale_python.execution_capability.runtime_supported is True
    assert stale_python.execution_capability.execution_mode == ExecutionMode.RUN_AND_SUBMIT

    stale_sql = TopicDescriptor(
        id="sql",
        label="SQL",
        category=TopicCategory.QUERY_GENERALIZED,
        execution_capability={"runtime_supported": True, "execution_mode": "run_and_submit"},
    )
    assert stale_sql.execution_capability.runtime_supported is False
    assert stale_sql.execution_capability.execution_mode == ExecutionMode.SUBMIT_ONLY


def test_07e_registry_changes_affect_resolved_capabilities(monkeypatch):
    """Adding a runtime to the registry dynamically updates resolved TopicDescriptor capabilities."""
    from services.copilot.src.technical_coding.runtime_registry import (
        INTEGRATED_RUNTIMES,
        RuntimeCapability,
    )

    go_before = TopicDescriptor(id="go", label="Go", category=TopicCategory.PROGRAMMING_LANGUAGE)
    assert go_before.execution_capability.runtime_supported is False
    assert go_before.execution_capability.execution_mode == ExecutionMode.SUBMIT_ONLY

    monkeypatch.setitem(
        INTEGRATED_RUNTIMES,
        "go",
        RuntimeCapability(
            language_id="go",
            display_label="Go",
            runtime_supported=True,
            execution_mode=ExecutionMode.RUN_AND_SUBMIT,
            editor_language="go",
            piston_language="go",
            entrypoint_filename="main.go",
        ),
    )

    go_after = TopicDescriptor(id="go", label="Go", category=TopicCategory.PROGRAMMING_LANGUAGE)
    assert go_after.execution_capability.runtime_supported is True
    assert go_after.execution_capability.execution_mode == ExecutionMode.RUN_AND_SUBMIT
    assert go_before.resolve_execution_capability().runtime_supported is True
    assert go_before.resolve_execution_capability().execution_mode == ExecutionMode.RUN_AND_SUBMIT


@pytest.mark.parametrize(
    "lang",
    ["cpp", "go", "rust", "scala", "sql", "xquery", "ruby"],
)
def test_08_execution_request_rejects_non_runtime_languages(lang):
    """CandidateCodeExecutionRequest rejects languages without integrated runtime support."""
    with pytest.raises(ValidationError):
        CandidateCodeExecutionRequest(
            token="valid-candidate-token-123456",
            language=lang,
            source_code="print('hello')",
        )


@pytest.mark.parametrize(
    "raw_lang,expected",
    [
        ("python", "python"),
        ("javascript", "javascript"),
        ("java", "java"),
        ("csharp", "csharp"),
        ("c#", "csharp"),
        ("typescript", "typescript"),
    ],
)
def test_09_execution_request_accepts_integrated_runtime_languages(raw_lang, expected):
    """CandidateCodeExecutionRequest accepts integrated runtime languages and normalizes aliases."""
    req = CandidateCodeExecutionRequest(
        token="valid-candidate-token-123456",
        language=raw_lang,
        source_code="x = 1",
    )
    assert req.language == expected
