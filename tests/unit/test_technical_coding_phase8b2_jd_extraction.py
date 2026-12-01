import inspect
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.copilot.src.technical_coding.jd_analyzer import (
    JDTechnologyExtractor,
    analyze_jd_for_coding,
    analyze_jd_for_coding_async,
)
from services.copilot.src.technical_coding.runtime_registry import ExecutionMode, runtime_registry
from services.copilot.src.technical_coding.schemas import TopicCategory, TopicProvenance
from services.copilot.src.technical_coding.session_service import TechnicalSessionService


def _mock_openai_client(payload: dict) -> MagicMock:
    client = MagicMock()
    resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))]
    )
    client.chat.completions.create = AsyncMock(return_value=resp)
    return client


@pytest.mark.asyncio
async def test_01_llm_extraction_unfamiliar_and_arbitrary_languages():
    """Unfamiliar and arbitrary programming languages (C++, Go, Rust, Scala, Elixir) remain separate topics."""
    jd = (
        "Systems Engineer with 4 years experience in C++ (STL), Go, Rust, Scala, and Elixir. "
        "Must deploy with Docker and AWS."
    )
    mock_client = _mock_openai_client(
        {
            "programming_languages": [
                {"name": "C++", "context_technologies": ["STL"]},
                {"name": "Go", "context_technologies": []},
                {"name": "Rust", "context_technologies": []},
                {"name": "Scala", "context_technologies": []},
                {"name": "Elixir", "context_technologies": []},
            ],
            "query_and_data_technologies": [],
            "non_coding_skills": ["Docker", "AWS"],
        }
    )
    extractor = JDTechnologyExtractor(client=mock_client)
    res = await extractor.extract(jd)

    assert res.coding_topics == ["cpp", "go", "rust", "scala", "elixir"]
    assert res.programming_languages == ["cpp", "go", "rust", "scala", "elixir"]
    assert res.executable_languages == []
    assert res.query_languages == []
    assert "aws" in [s.lower() for s in res.non_coding_skills]
    assert "docker" in [s.lower() for s in res.non_coding_skills]
    for td in res.topic_details:
        assert td.source == TopicProvenance.JD_DERIVED
        assert td.category == TopicCategory.PROGRAMMING_LANGUAGE
        assert td.execution_capability.execution_mode == ExecutionMode.SUBMIT_ONLY


@pytest.mark.asyncio
async def test_02_framework_and_sql_kafka_xquery_pyspark_normalization():
    """Frameworks normalize to parent languages; SQL/XQuery/Kafka/Spark SQL group under sql; PySpark -> python."""
    jd = (
        "Data & Backend Engineer (5 years): Python, FastAPI, Django, PySpark, Java, Spring Boot, "
        "C#, .NET, JavaScript, Node.js, TypeScript, Angular, SQL, PostgreSQL, MySQL, SQL Server, "
        "Snowflake, BigQuery, Redshift, XQuery, Kafka, and Spark SQL."
    )
    mock_client = _mock_openai_client(
        {
            "programming_languages": [
                {"name": "Python", "context_technologies": ["FastAPI", "Django", "PySpark"]},
                {"name": "Java", "context_technologies": ["Spring Boot"]},
                {"name": "C#", "context_technologies": [".NET"]},
                {"name": "JavaScript", "context_technologies": ["Node.js"]},
                {"name": "TypeScript", "context_technologies": ["Angular"]},
            ],
            "query_and_data_technologies": [
                {"name": "SQL", "connected_to_coding_or_querying": True},
                {"name": "PostgreSQL", "connected_to_coding_or_querying": True},
                {"name": "MySQL", "connected_to_coding_or_querying": True},
                {"name": "SQL Server", "connected_to_coding_or_querying": True},
                {"name": "Snowflake", "connected_to_coding_or_querying": True},
                {"name": "BigQuery", "connected_to_coding_or_querying": True},
                {"name": "Redshift", "connected_to_coding_or_querying": True},
                {"name": "XQuery", "connected_to_coding_or_querying": True},
                {"name": "Kafka", "connected_to_coding_or_querying": True},
                {"name": "Spark SQL", "connected_to_coding_or_querying": True},
            ],
            "non_coding_skills": [],
        }
    )
    extractor = JDTechnologyExtractor(client=mock_client)
    res = await extractor.extract(jd)

    assert res.programming_languages == ["python", "java", "csharp", "javascript", "typescript"]
    assert res.query_languages == ["sql"]
    assert res.coding_topics == ["python", "java", "csharp", "javascript", "typescript", "sql"]

    by_id = {td.id: td for td in res.topic_details}
    py_ctx = {t.lower() for t in by_id["python"].context_technologies}
    assert {"fastapi", "django", "pyspark", "spark"}.issubset(py_ctx)

    sql_ctx = {t.lower() for t in by_id["sql"].context_technologies}
    assert {
        "sql", "postgresql", "mysql", "sql server", "snowflake",
        "bigquery", "redshift", "xquery", "kafka", "spark sql",
    }.issubset(sql_ctx)
    assert by_id["sql"].category == TopicCategory.QUERY_GENERALIZED


def test_03_conditional_data_technologies_connected_vs_unconnected():
    """Spark, dbt, Airflow, Dagster, Databricks map to sql only when connected to coding/querying/data processing."""
    connected_jd = (
        "Data Engineer: Write SQL queries and build ETL data processing pipelines using "
        "dbt, Apache Airflow, Dagster, Databricks, and Apache Spark."
    )
    res_connected = analyze_jd_for_coding(connected_jd)
    assert res_connected.query_languages == ["sql"]
    assert "sql" in res_connected.coding_topics
    sql_ctx = {t.lower() for t in res_connected.topic_details[0].context_technologies}
    assert {"dbt", "apache airflow", "dagster", "databricks", "apache spark"}.issubset(sql_ctx)

    unconnected_jd = (
        "Technical Program Manager (5 years): Collaborate with teams using Databricks, Airflow, "
        "Dagster, dbt, and AWS for stakeholder reporting."
    )
    res_unconnected = analyze_jd_for_coding(unconnected_jd)
    assert "sql" not in res_unconnected.coding_topics
    assert res_unconnected.query_languages == []
    non_coding_low = {s.lower() for s in res_unconnected.non_coding_skills}
    assert {"databricks", "airflow", "dagster", "dbt", "aws"}.issubset(non_coding_low)


def test_04_infra_only_technologies_excluded_from_coding_topics():
    """Purely infrastructure/cloud technologies never become coding topics."""
    jd = "Cloud Engineer with AWS, Azure, GCP, Docker, Kubernetes, Terraform, CI/CD, and Linux."
    res = analyze_jd_for_coding(jd)
    assert res.coding_topics == []
    assert res.programming_languages == []
    assert res.query_languages == []
    assert {"aws", "azure", "gcp", "docker", "kubernetes", "terraform", "ci/cd", "linux"}.issubset(
        {s.lower() for s in res.non_coding_skills}
    )


@pytest.mark.asyncio
async def test_05_llm_failure_invalid_json_and_hallucination_guard():
    """Invalid/failing LLM falls back deterministically; hallucinated terms not in JD are discarded."""
    jd = "Backend Engineer (3 years): C++, Go, Rust, Scala, and PostgreSQL."

    # 1. Invalid JSON fallback
    bad_client = MagicMock()
    bad_client.chat.completions.create = AsyncMock(
        return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))])
    )
    res_fallback = await JDTechnologyExtractor(client=bad_client).extract(jd)
    assert res_fallback.programming_languages == ["cpp", "go", "rust", "scala"]
    assert res_fallback.query_languages == ["sql"]

    # 2. Exception fallback
    err_client = MagicMock()
    err_client.chat.completions.create = AsyncMock(side_effect=RuntimeError("LLM timeout"))
    res_err = await JDTechnologyExtractor(client=err_client).extract(jd)
    assert res_err.programming_languages == ["cpp", "go", "rust", "scala"]

    # 3. Anti-hallucination guard: "Haskell" is not in JD
    hallucinating_client = _mock_openai_client(
        {
            "programming_languages": [
                {"name": "Go", "context_technologies": []},
                {"name": "Haskell", "context_technologies": []},
            ],
            "query_and_data_technologies": [],
            "non_coding_skills": [],
        }
    )
    res_grounded = await JDTechnologyExtractor(client=hallucinating_client).extract(jd)
    assert res_grounded.programming_languages == ["go"]
    assert "haskell" not in res_grounded.coding_topics


@pytest.mark.asyncio
async def test_06_resume_exclusion_and_canonical_config_consistency():
    """Resume never affects extraction; build_jd_derived_config_async derives all config fields consistently."""
    assert "resume" not in inspect.signature(JDTechnologyExtractor.extract).parameters
    assert "resume" not in inspect.signature(analyze_jd_for_coding_async).parameters

    jd = "Senior Engineer (6 years): Python, PySpark, Go, PostgreSQL, Kafka, and Docker."
    mock_client = _mock_openai_client(
        {
            "programming_languages": [
                {"name": "Python", "context_technologies": ["PySpark"]},
                {"name": "Go", "context_technologies": []},
            ],
            "query_and_data_technologies": [
                {"name": "PostgreSQL", "connected_to_coding_or_querying": True},
                {"name": "Kafka", "connected_to_coding_or_querying": True},
            ],
            "non_coding_skills": ["Docker"],
        }
    )

    with patch(
        "services.copilot.src.technical_coding.jd_analyzer.jd_technology_extractor",
        JDTechnologyExtractor(client=mock_client),
    ):
        cfg = await TechnicalSessionService.build_jd_derived_config_async(jd)

    assert cfg.jd_derived is True
    assert cfg.topics == ["python", "go", "sql"]
    assert cfg.jd_topics == ["python", "go", "sql"]
    assert cfg.languages == ["python", "go"]  # Go included despite no Piston runtime
    assert cfg.query_languages == ["sql"]
    assert "sql" not in cfg.languages
    assert [td.id for td in cfg.topic_details] == ["python", "go", "sql"]
    assert runtime_registry.is_runtime_supported("go") is False
    assert "docker" in [s.lower() for s in cfg.non_coding_skills]
    assert cfg.number_of_questions == 6
    assert cfg.difficulty == "moderately_difficult"


@pytest.mark.asyncio
async def test_07_legacy_session_refresh_compatibility():
    """Legacy non-jd_derived session upgrades cleanly; already jd_derived session is preserved."""
    sid = uuid.uuid4()
    legacy_session = MagicMock()
    legacy_session.copilot_session_id = sid
    legacy_session.configuration = {"enabled": True, "jd_derived": False, "custom_key": "keep-me"}
    legacy_session.save = AsyncMock()

    await TechnicalSessionService.refresh_jd_derived_config_if_needed(
        legacy_session,
        parent_jd="Backend Engineer (4 years): Go and PostgreSQL.",
    )
    assert legacy_session.configuration["jd_derived"] is True
    assert legacy_session.configuration["custom_key"] == "keep-me"
    assert legacy_session.configuration["languages"] == ["go"]
    assert legacy_session.configuration["query_languages"] == ["sql"]
    assert legacy_session.configuration["jd_topics"] == ["go", "sql"]
    assert len(legacy_session.configuration["topic_details"]) == 2
    legacy_session.save.assert_awaited_once()


@pytest.mark.asyncio
async def test_08_grounding_rejects_short_word_substrings_and_supports_aliases():
    """Go and R never match unrelated words; Golang/CSharp/CPP/JS/TS aliases ground cleanly."""
    # 1. Go must not match 'good' or 'algorithms'; R must not match 'for', 'engineer', 'react'
    jd_unrelated = "Looking for a good backend engineer to build algorithms and REST APIs in Python."
    hallucinated_client = _mock_openai_client(
        {
            "programming_languages": [
                {"name": "Python", "context_technologies": []},
                {"name": "Go", "context_technologies": []},
                {"name": "R", "context_technologies": []},
            ],
            "query_and_data_technologies": [],
            "non_coding_skills": [],
        }
    )
    res_unrelated = await JDTechnologyExtractor(client=hallucinated_client).extract(jd_unrelated)
    assert res_unrelated.programming_languages == ["python"]
    assert "go" not in res_unrelated.coding_topics
    assert "r" not in res_unrelated.coding_topics

    # 2. Aliases Golang, CSharp, CPP, JS, TS ground Go, C#, C++, JavaScript, TypeScript
    jd_aliases = "Seeking engineer skilled in Golang, CSharp, CPP, JS, TS, and statistical modeling in R."
    alias_client = _mock_openai_client(
        {
            "programming_languages": [
                {"name": "Go", "context_technologies": []},
                {"name": "C#", "context_technologies": []},
                {"name": "C++", "context_technologies": []},
                {"name": "JavaScript", "context_technologies": []},
                {"name": "TypeScript", "context_technologies": []},
                {"name": "R", "context_technologies": []},
            ],
            "query_and_data_technologies": [],
            "non_coding_skills": [],
        }
    )
    res_aliases = await JDTechnologyExtractor(client=alias_client).extract(jd_aliases)
    assert res_aliases.programming_languages == ["go", "csharp", "cpp", "javascript", "typescript", "r"]


@pytest.mark.asyncio
async def test_09_router_start_copilot_uses_async_jd_builder():
    """start_copilot awaits build_jd_derived_config_async and passes config to repo.create_session."""
    from services.copilot.src.router import StartCopilotRequest, start_copilot
    from services.copilot.src.technical_coding.schemas import TechnicalCodingConfig

    req = StartCopilotRequest(
        jd="Backend Engineer (4 years): Go, Python, and PostgreSQL.",
        resume="Java only",
        technical_coding_enabled=True,
    )
    expected_cfg = TechnicalCodingConfig(
        enabled=True,
        jd_derived=True,
        languages=["go", "python"],
        query_languages=["sql"],
        topics=["go", "python", "sql"],
        jd_topics=["go", "python", "sql"],
    )

    mock_repo = MagicMock()
    expected_sid = str(uuid.uuid4())
    mock_repo.create_session = AsyncMock(return_value=expected_sid)

    mock_engine = MagicMock()
    mock_engine.precompile = AsyncMock()
    mock_engine.get_transcript = MagicMock(return_value=[])
    mock_user = MagicMock(id=uuid.uuid4(), email="interviewer@example.com")

    with (
        patch(
            "services.copilot.src.router.TechnicalSessionService.build_jd_derived_config_async",
            new_callable=AsyncMock,
            return_value=expected_cfg,
        ) as mock_async_builder,
        patch(
            "services.copilot.src.router.TechnicalSessionService.build_jd_derived_config",
            side_effect=AssertionError("Synchronous build_jd_derived_config must not be called by router"),
        ),
        patch("services.copilot.src.router.CopilotSessionEngine", return_value=mock_engine),
        patch("services.copilot.src.router.asyncio.create_task", side_effect=lambda coro: coro.close()),
    ):
        resp = await start_copilot(
            req=req,
            active_sessions={},
            repo=mock_repo,
            current_user=mock_user,
        )

    mock_async_builder.assert_awaited_once_with(req.jd)
    mock_repo.create_session.assert_awaited_once()
    call_kwargs = mock_repo.create_session.call_args.kwargs
    assert call_kwargs["technical_coding"] == expected_cfg
    assert call_kwargs["technical_coding_enabled"] is True
    assert resp["session_id"] == expected_sid


@pytest.mark.asyncio
async def test_10_extractor_short_ttl_cache_avoids_duplicate_llm_calls():
    """Repeated extraction for the same JD within TTL reuses cached result without duplicate LLM calls."""
    jd = "Systems Engineer (4 years): Rust and PostgreSQL."
    mock_client = _mock_openai_client(
        {
            "programming_languages": [{"name": "Rust", "context_technologies": []}],
            "query_and_data_technologies": [{"name": "PostgreSQL", "connected_to_coding_or_querying": True}],
            "non_coding_skills": [],
        }
    )
    extractor = JDTechnologyExtractor(api_key="test-key-123", cache_ttl_seconds=30.0)
    with patch.object(extractor, "_get_client", return_value=mock_client):
        res1 = await extractor.extract(jd)
        res2 = await extractor.extract(jd)

    assert mock_client.chat.completions.create.await_count == 1
    assert res1.programming_languages == ["rust"]
    assert res2.programming_languages == ["rust"]
    assert res1 is not res2

