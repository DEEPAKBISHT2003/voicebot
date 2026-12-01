import io
import re
import pytest
import pypdf
from typing import Dict, Any

from services.copilot.src.services.pdf_report_generator import generate_report_pdf


@pytest.fixture
def sample_final_report() -> Dict[str, Any]:
    return {
        "session_id": "35ff9ee4-7851-4fc3-afe5-0f7d4af6bf44",
        "evaluated_at": "2026-09-30T14:31:00Z",
        "is_finalized": True,
        "overall_score": 45,
        "qa_accuracy_average": 43,
        "holistic_competency": {
            "score": 51,
            "dimensions": {
                "technical_depth": {
                    "score": 50,
                    "summary": "Broad exposure to AI engineering concepts, but requires deeper systems design depth."
                },
                "practical_experience": {
                    "score": 48,
                    "summary": "1.5 years experience with FastAPI, WebSockets, and RAG pipelines."
                },
                "problem_solving": {
                    "score": 55,
                    "summary": "Demonstrated sound reasoning on test case validation under high background noise."
                },
                "communication_clarity": {
                    "score": 52,
                    "summary": "Concise verbal style with structured articulation."
                }
            }
        },
        "strengths": [
            "1.5 years of production AI engineering experience",
            "Exposure to multi-agent workflows",
            "Practical experience with MCP servers"
        ],
        "development_areas": [
            "Shallow protocol-level MCP understanding",
            "Limited architectural tradeoff discussion"
        ],
        "jd_analysis": {
            "summary": "The candidate matches initial AI prototyping requirements but lacks senior systems rigor.",
            "covered_skills": ["Python", "FastAPI", "RAG Pipelines", "Prompt Engineering"],
            "remaining_skills": ["Kubernetes", "Kafka", "Distributed Cache Design"]
        },
        "resume_validation": {
            "summary": "Key medical AI projects verified during conversational screening.",
            "verified_projects": [
                "M.A.R.Y - AI-Powered Medical Assistant",
                "Prior Authorization NLP Pipeline"
            ],
            "unverified_projects": [
                "Enterprise Legal RAG System"
            ]
        },
        "conversation_summary": "Candidate introduced himself and detailed his experiences with AI copilot platforms and reliability testing. Demonstrated good baseline knowledge of RAG architectures.",
        "observer_notes": [
            "Candidate answered promptly without excessive hesitation.",
            "Suggested follow-up on distributed message queues in the next round."
        ],
        "question_analysis": [
            {
                "pair_id": "Q1_A2",
                "question": "Can you walk me through a specific AI feature or API you built at Appzlogic?",
                "answer": "I implemented different RAG projects, fine-tuning, and function calling with tool selection.",
                "accuracy_score": 85,
                "observations": "Candidate provided concrete implementation details regarding retrieval chunking and tool routing."
            },
            {
                "pair_id": "Q3_A4",
                "question": "How did you validate and test the reliability claims mentioned in your resume?",
                "answer": "We tested the platform using real-world scenarios including extreme background noise.",
                "accuracy_score": 32,
                "observations": "Validation explanation lacked formal statistical metrics and automated regression test harnesses."
            }
        ],
        # Raw transcript included in report dict to verify it is explicitly EXCLUDED from generated PDF
        "transcript": [
            {"turn_id": 1, "speaker": "Ankit", "text": "Raw transcript turn 1 that MUST NEVER appear in PDF output."},
            {"turn_id": 2, "speaker": "Deepak", "text": "Raw transcript turn 2 that MUST NEVER appear in PDF output."}
        ]
    }


def test_generate_pdf_structure(sample_final_report):
    """
    Verifies that the generated PDF contains all required report sections,
    headers, footers, KPI metrics, and is a valid multi-page PDF.
    """
    pdf_bytes = generate_report_pdf(
        final_report=sample_final_report,
        session_id="35ff9ee4-7851-4fc3-afe5-0f7d4af6bf44",
        candidate_name="Deepak Bisht",
        interviewer="Ankit Kumar"
    )

    assert isinstance(pdf_bytes, bytes)
    assert len(pdf_bytes) > 1000
    assert pdf_bytes.startswith(b"%PDF-")

    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 1

    all_text = " ".join(p.extract_text() for p in reader.pages)

    # 1. Cover Header
    assert "CANDIDATE TECHNICAL ASSESSMENT DOSSIER" in all_text
    assert "35ff9ee4-7851-4fc3-afe5-0f7d4af6bf44" in all_text
    assert "Deepak Bisht" in all_text
    assert "Ankit Kumar" in all_text
    assert "Verified & Finalized" in all_text

    # 2. Executive Score Summary
    assert "EXECUTIVE SCORE SUMMARY" in all_text
    assert "OVERALL CANDIDATE SCORE" in all_text
    assert "45%" in all_text
    assert "43%" in all_text
    assert "51%" in all_text

    # 3. Holistic Competency Dimensions
    assert "HOLISTIC COMPETENCY DIMENSIONS" in all_text
    assert "Technical Depth — 50%" in all_text
    assert "Practical Experience — 48%" in all_text
    assert "Problem Solving — 55%" in all_text
    assert "Communication Clarity — 52%" in all_text

    # 4. Strengths
    assert "CANDIDATE STRENGTHS" in all_text
    assert "1.5 years of production AI engineering experience" in all_text
    assert "Exposure to multi-agent workflows" in all_text

    # 5. Development Areas & Gaps
    assert "DEVELOPMENT AREAS & GAPS" in all_text
    assert "Shallow protocol-level MCP understanding" in all_text

    # 6. JD Skill Requirements Matrix
    assert "JD SKILL REQUIREMENTS MATRIX" in all_text
    assert "Discussed / Covered" in all_text
    assert "Remaining / Unassessed" in all_text
    assert "FastAPI" in all_text
    assert "Kubernetes" in all_text

    # 7. Resume Experience Validation
    assert "RESUME EXPERIENCE VALIDATION" in all_text
    assert "Verified Projects" in all_text
    assert "Unverified Projects" in all_text
    assert "M.A.R.Y" in all_text

    # 8. Conversation Summary
    assert "CONVERSATION SUMMARY" in all_text
    assert "Candidate introduced himself and detailed his experiences" in all_text

    # 9. Interview Observer Notes
    assert "INTERVIEW OBSERVER NOTES" in all_text
    assert "Candidate answered promptly without excessive hesitation" in all_text

    # 10. Detailed Question-by-Question Analysis
    assert "DETAILED QUESTION-BY-QUESTION ANALYSIS" in all_text
    assert "Question 1" in all_text
    assert "85%" in all_text
    assert "Candidate provided concrete implementation details" in all_text

    # Running header & footer
    assert "Page 1 of" in all_text
    assert "Generated by Appz Meeting Observer" in all_text
    assert "Confidential Hiring Evaluation" in all_text


def test_generate_pdf_excludes_raw_transcripts(sample_final_report):
    """
    Verifies that raw transcript lines, turn data, and timestamps
    are strictly excluded from the PDF output.
    """
    pdf_bytes = generate_report_pdf(
        final_report=sample_final_report,
        session_id="35ff9ee4-7851-4fc3-afe5-0f7d4af6bf44"
    )

    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    all_text = " ".join(p.extract_text() for p in reader.pages)

    assert "MUST NEVER appear in PDF output" not in all_text
    assert "Complete Interview Transcript" not in all_text
    assert "Live Transcript" not in all_text
    assert "Speaker Timeline" not in all_text


def test_generate_pdf_large_qa_pairs(sample_final_report):
    """
    Acceptance Criteria Scenario 2: 50+ Q&A pairs.
    Verifies that the PDF generates smoothly across multiple pages without
    truncation or styling crashes.
    """
    large_report = dict(sample_final_report)
    large_qas = []
    for i in range(50):
        large_qas.append({
            "pair_id": f"Q{i+1}_A{i+1}",
            "question": f"Technical Interview Question #{i+1}: Can you explain concurrency model #{i+1}?",
            "answer": f"Candidate answer for question #{i+1}: In our implementation we leveraged asynchronous event loops.",
            "accuracy_score": 60 + (i % 35),
            "observations": f"Evaluation observation for technical question #{i+1}."
        })
    large_report["question_analysis"] = large_qas

    pdf_bytes = generate_report_pdf(
        final_report=large_report,
        session_id="large-session-test-id",
        candidate_name="Performance Test Candidate"
    )

    assert isinstance(pdf_bytes, bytes)
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    # 50 Q&A pairs should produce at least 8-15 pages
    assert len(reader.pages) >= 8

    # Verify first and last questions exist in document
    all_text = " ".join(p.extract_text() for p in reader.pages)
    assert "Question 1" in all_text
    assert "Technical Interview Question #50" in all_text
    assert "Page 1 of" in all_text


def test_generate_pdf_empty_sections_graceful_fallback():
    """
    Verifies that sparse or empty reports (e.g. initial incomplete session)
    generate valid PDFs with safe fallback messages rather than crashing.
    """
    sparse_report = {
        "session_id": "sparse-sess-1",
        "evaluated_at": None,
        "is_finalized": False,
        "overall_score": None,
        "qa_accuracy_average": None,
        "holistic_competency": None,
        "strengths": [],
        "development_areas": [],
        "jd_analysis": None,
        "resume_validation": None,
        "conversation_summary": None,
        "observer_notes": [],
        "question_analysis": []
    }

    pdf_bytes = generate_report_pdf(
        final_report=sparse_report,
        session_id="sparse-sess-1"
    )

    assert isinstance(pdf_bytes, bytes)
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) == 1
    all_text = reader.pages[0].extract_text()

    assert "Draft Evaluation" in all_text
    assert "N/A" in all_text
    assert "No specific strengths documented" in all_text
    assert "No development areas highlighted" in all_text
    assert "No confirmed Q&A pairs recorded" in all_text


def test_pdf_api_endpoint_200_and_headers(sample_final_report):
    """
    Verifies that GET /api/reports/{session_id}/pdf returns status 200,
    media_type application/pdf, and Content-Disposition header with filename.
    """
    from starlette.testclient import TestClient
    from services.main import app

    session_id = "test-endpoint-sess-id"

    # Inject into app.state.copilot_sessions in-memory map
    app.state.copilot_sessions[session_id] = {
        "session_id": session_id,
        "candidate_name": "Test Candidate",
        "interviewer": "Test Interviewer",
        "final_report": sample_final_report,
        "is_active": False
    }

    try:
        with TestClient(app) as client:
            res = client.get(f"/api/reports/{session_id}/pdf")
            assert res.status_code == 200
            assert "application/pdf" in res.headers.get("content-type", "")
            expected_header = f'attachment; filename="candidate-report-{session_id}.pdf"'
            assert res.headers.get("content-disposition") == expected_header
            assert len(res.content) > 1000
            assert res.content.startswith(b"%PDF-")

            # Verify alias /api/copilot/{session_id}/pdf works identically
            res_alias = client.get(f"/api/copilot/{session_id}/pdf")
            assert res_alias.status_code == 200
            assert res_alias.content.startswith(b"%PDF-")
    finally:
        app.state.copilot_sessions.pop(session_id, None)


def test_pdf_api_endpoint_404_not_found():
    """
    Verifies that GET /api/reports/{session_id}/pdf returns 404 when session
    does not exist or has not been finalized.
    """
    from starlette.testclient import TestClient
    from services.main import app

    with TestClient(app) as client:
        res = client.get("/api/reports/00000000-0000-0000-0000-000000000000/pdf")
        assert res.status_code == 404
        assert "Final evaluation report not found" in res.json().get("detail", "")


def _build_completed_coding_report() -> Dict[str, Any]:
    return {
        "has_technical_coding": True,
        "session_id": "tc-sess-pdf-1",
        "coding_round_status": "COMPLETED",
        "session_summary": {
            "coding_round_status": "COMPLETED",
            "question_title": "Two Sum Problem",
            "problem_description": "Given an array of integers nums and an integer target, return indices of the two numbers such that they add up to target.",
            "programming_language": "python",
            "submission_attempts_count": 2,
            "latest_submission_status": "GRADED",
        },
        "deterministic_evaluation": {
            "deterministic_score": 100,
            "total_test_cases": 10,
            "passed_test_cases": 10,
            "failed_test_cases": 0,
            "visible_tests_passed": 3,
            "visible_tests_total": 3,
            "hidden_tests_passed": 7,
            "hidden_tests_total": 7,
            "grading_status": "PASSED",
        },
        "qualitative_evaluation": {
            "evaluation_status": "COMPLETED",
            "overall_score": 9,
            "code_quality_score": 9,
            "problem_solving_score": 9,
            "best_practices_score": 8,
            "time_complexity_score": 9,
            "time_complexity_analysis": "O(N) linear scan with hash table",
            "space_complexity_score": 8,
            "space_complexity_analysis": "O(N) auxiliary hash map",
            "strengths": ["Optimal O(N) hash map solution", "Clean variable naming"],
            "areas_for_improvement": ["Document edge-case handling for empty arrays"],
            "feedback": "Strong algorithmic reasoning and clean Python implementation.",
            "error": None,
        },
        "selected_submission": {
            "submission_id": "sub-1",
            "submission_number": 1,
            "submitted_at": "2026-11-23T10:00:00Z",
            "programming_language": "python",
            "source_code": "SECRET_SOURCE_CODE_MARKER_ATTEMPT_1",
            "is_latest": False,
            "selection_reason": "highest_score",
        },
        "latest_submission": {
            "submission_id": "sub-2",
            "submission_number": 2,
            "submitted_at": "2026-11-23T10:05:00Z",
            "programming_language": "python",
            "source_code": "SECRET_SOURCE_CODE_MARKER_ATTEMPT_2",
            "status": "GRADED",
            "execution_status": "SUCCESS",
            "grading_status": "PASSED",
            "deterministic_score": 100,
        },
        "submissions": [
            {
                "submission_id": "sub-1",
                "submission_number": 1,
                "submitted_at": "2026-11-23T10:00:00Z",
                "programming_language": "python",
                "source_code": "SECRET_SOURCE_CODE_MARKER_ATTEMPT_1",
                "status": "GRADED",
                "execution_status": "SUCCESS",
                "grading_status": "PASSED",
                "deterministic_score": 100,
                "total_test_cases": 10,
                "passed_test_cases": 10,
                "failed_test_cases": 0,
                "visible_tests_passed": 3,
                "visible_tests_total": 3,
                "hidden_tests_passed": 7,
                "hidden_tests_total": 7,
                "evaluation_status": "COMPLETED",
                "overall_qualitative_score": 9,
            },
            {
                "submission_id": "sub-2",
                "submission_number": 2,
                "submitted_at": "2026-11-23T10:05:00Z",
                "programming_language": "python",
                "source_code": "SECRET_SOURCE_CODE_MARKER_ATTEMPT_2",
                "status": "GRADED",
                "execution_status": "SUCCESS",
                "grading_status": "PASSED",
                "deterministic_score": 80,
                "total_test_cases": 10,
                "passed_test_cases": 8,
                "failed_test_cases": 2,
                "visible_tests_passed": 3,
                "visible_tests_total": 3,
                "hidden_tests_passed": 5,
                "hidden_tests_total": 7,
                "evaluation_status": "COMPLETED",
                "overall_qualitative_score": 7,
            },
        ],
        "questions": [
            {
                "question_id": "q-1",
                "question_number": 1,
                "title": "Two Sum Problem",
                "description": "Given an array of integers nums and an integer target...",
                "difficulty": "medium",
                "programming_language": "python",
                "status": "PUBLISHED",
            }
        ],
        "sessions": None,
    }


def test_generate_pdf_with_completed_technical_coding(sample_final_report):
    """
    Verifies Technical Coding Assessment renders in PDF with deterministic/qualitative
    scores, rubric breakdown, submission history, selected vs latest distinction,
    and without dumping raw source code or altering verbal scores.
    """
    report = dict(sample_final_report)
    report["technical_coding"] = _build_completed_coding_report()

    pdf_bytes = generate_report_pdf(
        final_report=report,
        session_id="sess-tc-pdf-1",
        candidate_name="Deepak Bisht",
    )

    assert pdf_bytes.startswith(b"%PDF-")
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    all_text = re.sub(r"\s+", " ", " ".join(p.extract_text() for p in reader.pages))

    # Verbal scores untouched
    assert "45%" in all_text
    assert "43%" in all_text
    assert "51%" in all_text

    # Technical Coding section present (Phase 2.3.14 simplified 4-dimension layout)
    assert "TECHNICAL CODING ASSESSMENT" in all_text
    assert "Coding Round Score: 8.8/10" in all_text
    assert "Question Score: 8.8/10" in all_text
    assert "Two Sum Problem" in all_text
    assert "PYTHON" in all_text
    assert "Selected: Attempt #1 (highest_score) | Latest: Attempt #2" in all_text
    assert "Problem Solving" in all_text
    assert "Code Quality" in all_text
    assert "Time Complexity" in all_text
    assert "Space Complexity" in all_text
    assert "#1 (Selected)" in all_text
    assert "#2 (Latest)" in all_text

    # Removed sections must NEVER appear in the coding section
    assert "Best Practices" not in all_text
    assert "Automated Test Grading" not in all_text
    assert "100% (10/10 passed)" not in all_text
    assert "Visible Tests:" not in all_text
    assert "Hidden Tests:" not in all_text
    assert "O(N) linear scan with hash table" not in all_text
    assert "Optimal O(N) hash map solution" not in all_text
    assert "Document edge-case handling for empty arrays" not in all_text
    assert "Strong algorithmic reasoning and clean Python implementation." not in all_text

    # Source code must NEVER be dumped into the PDF
    assert "SECRET_SOURCE_CODE_MARKER_ATTEMPT_1" not in all_text
    assert "SECRET_SOURCE_CODE_MARKER_ATTEMPT_2" not in all_text


def test_generate_pdf_technical_coding_sample_only_pending_and_failed(sample_final_report):
    """
    Verifies sample-only questions explicitly state no automated tests were configured,
    and PENDING / FAILED qualitative evaluations render safe non-zero fallback states.
    """
    # 1. Sample-only + PENDING
    report_pending = dict(sample_final_report)
    tc_pending = _build_completed_coding_report()
    tc_pending["deterministic_evaluation"] = {
        "deterministic_score": None,
        "total_test_cases": 0,
        "passed_test_cases": 0,
        "failed_test_cases": 0,
        "visible_tests_passed": 0,
        "visible_tests_total": 0,
        "hidden_tests_passed": 0,
        "hidden_tests_total": 0,
        "grading_status": None,
    }
    tc_pending["qualitative_evaluation"] = {
        "evaluation_status": "PENDING",
        "overall_score": None,
        "strengths": [],
        "areas_for_improvement": [],
        "feedback": None,
        "error": None,
    }
    report_pending["technical_coding"] = tc_pending

    pdf_pending = generate_report_pdf(report_pending, "sess-pending")
    text_pending = re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf_pending)).pages))
    assert "Coding Round Score: Pending" in text_pending
    assert "Evaluation Status: PENDING" in text_pending
    assert "Question Score: Pending" in text_pending
    assert not re.search(r"(?<!\d)0/10", text_pending)

    # 2. FAILED qualitative evaluation
    report_failed = dict(sample_final_report)
    tc_failed = _build_completed_coding_report()
    tc_failed["qualitative_evaluation"] = {
        "evaluation_status": "FAILED",
        "overall_score": None,
        "strengths": [],
        "areas_for_improvement": [],
        "feedback": None,
        "error": "LLM timeout",
    }
    report_failed["technical_coding"] = tc_failed

    pdf_failed = generate_report_pdf(report_failed, "sess-failed")
    text_failed = re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf_failed)).pages))
    assert "Coding Round Score: Pending" in text_failed
    assert "Coding evaluation is unavailable." in text_failed
    assert "LLM timeout" in text_failed


def test_generate_pdf_multiple_coding_sessions_and_long_history(sample_final_report):
    """
    Verifies multiple coding sessions render separately without overwriting one another
    and long submission histories paginate cleanly across pages.
    """
    sess1 = _build_completed_coding_report()
    sess2 = _build_completed_coding_report()
    sess2["session_id"] = "tc-sess-pdf-2"
    sess2["session_summary"]["question_title"] = "Merge Intervals"
    sess2["submissions"] = [
        {
            **sess2["submissions"][0],
            "submission_id": f"sub-m-{i}",
            "submission_number": i + 1,
        }
        for i in range(25)
    ]

    report = dict(sample_final_report)
    report["technical_coding"] = {
        **sess2,
        "sessions": [sess1, sess2],
    }

    pdf_bytes = generate_report_pdf(report, "sess-multi-coding")
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 2
    all_text = " ".join(p.extract_text() for p in reader.pages)

    assert "Coding Session 1 of 2" in all_text
    assert "Two Sum Problem" in all_text
    assert "Coding Session 2 of 2" in all_text
    assert "Merge Intervals" in all_text
    assert "#25" in all_text


def test_generate_pdf_malformed_technical_coding_does_not_crash(sample_final_report):
    """
    Verifies that malformed technical_coding data never prevents PDF generation.
    """
    report = dict(sample_final_report)
    report["technical_coding"] = {
        "has_technical_coding": True,
        "session_summary": "not-a-dict",  # malformed
    }

    pdf_bytes = generate_report_pdf(report, "sess-malformed-tc")
    assert pdf_bytes.startswith(b"%PDF-")
    all_text = " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages)
    assert "TECHNICAL CODING ASSESSMENT" in all_text
    assert "Technical coding assessment details are currently unavailable." in all_text


def _build_question_report(
    q_num: int = 1,
    q_title: str = "Two Sum Problem",
    lang: str = "python",
    det_score: int | None = 100,
    total_cases: int = 10,
    passed_cases: int = 10,
    eval_status: str = "COMPLETED",
    qual_score: int | None = 9,
    attempts: int = 1,
) -> Dict[str, Any]:
    subs = []
    for i in range(attempts):
        sub_id = f"q{q_num}-sub-{i + 1}"
        subs.append({
            "submission_id": sub_id,
            "question_id": f"q-{q_num}",
            "question_number": q_num,
            "submission_number": i + 1,
            "submitted_at": "2026-11-23T10:00:00Z",
            "programming_language": lang,
            "source_code": f"SECRET_SOURCE_Q{q_num}_ATTEMPT_{i + 1}",
            "status": "GRADED",
            "execution_status": "SUCCESS",
            "grading_status": "PASSED" if total_cases > 0 else None,
            "deterministic_score": det_score,
            "total_test_cases": total_cases,
            "passed_test_cases": passed_cases,
            "failed_test_cases": max(0, total_cases - passed_cases),
            "visible_tests_passed": min(passed_cases, 2) if total_cases > 0 else 0,
            "visible_tests_total": 2 if total_cases > 0 else 0,
            "hidden_tests_passed": max(0, passed_cases - 2) if total_cases > 0 else 0,
            "hidden_tests_total": max(0, total_cases - 2) if total_cases > 0 else 0,
            "evaluation_status": eval_status,
            "overall_qualitative_score": qual_score if eval_status == "COMPLETED" else None,
        })
    latest = subs[-1] if subs else None
    selected = (
        {
            "submission_id": latest["submission_id"],
            "question_id": f"q-{q_num}",
            "question_number": q_num,
            "submission_number": latest["submission_number"],
            "submitted_at": latest["submitted_at"],
            "programming_language": lang,
            "source_code": latest["source_code"],
            "is_latest": True,
            "selection_reason": "latest_submission",
        }
        if latest
        else None
    )
    return {
        "question_id": f"q-{q_num}",
        "question_number": q_num,
        "question_title": q_title,
        "problem_description": f"Problem description for {q_title}.",
        "difficulty": "MEDIUM",
        "language": lang,
        "status": "PUBLISHED",
        "attempts_count": len(subs),
        "latest_submission": latest,
        "selected_submission": selected,
        "submission_history": subs,
        "deterministic_evaluation": {
            "deterministic_score": det_score if total_cases > 0 else None,
            "total_test_cases": total_cases,
            "passed_test_cases": passed_cases if total_cases > 0 else 0,
            "failed_test_cases": max(0, total_cases - passed_cases) if total_cases > 0 else 0,
            "visible_tests_passed": min(passed_cases, 2) if total_cases > 0 else 0,
            "visible_tests_total": 2 if total_cases > 0 else 0,
            "hidden_tests_passed": max(0, passed_cases - 2) if total_cases > 0 else 0,
            "hidden_tests_total": max(0, total_cases - 2) if total_cases > 0 else 0,
            "grading_status": "PASSED" if total_cases > 0 else None,
        },
        "qualitative_evaluation": {
            "evaluation_status": eval_status,
            "overall_score": qual_score if eval_status == "COMPLETED" else None,
            "code_quality_score": qual_score if eval_status == "COMPLETED" else None,
            "problem_solving_score": qual_score if eval_status == "COMPLETED" else None,
            "best_practices_score": qual_score if eval_status == "COMPLETED" else None,
            "time_complexity_score": qual_score if eval_status == "COMPLETED" else None,
            "time_complexity_analysis": f"O(N) for {q_title}" if eval_status == "COMPLETED" else None,
            "space_complexity_score": qual_score if eval_status == "COMPLETED" else None,
            "space_complexity_analysis": f"O(1) for {q_title}" if eval_status == "COMPLETED" else None,
            "strengths": [f"Clean solution for {q_title}"] if eval_status == "COMPLETED" else [],
            "areas_for_improvement": [f"Edge cases for {q_title}"] if eval_status == "COMPLETED" else [],
            "feedback": f"Feedback for {q_title}." if eval_status == "COMPLETED" else None,
            "error": "Eval failed" if eval_status == "FAILED" else None,
        },
    }


def test_generate_pdf_multi_question_reports_isolated(sample_final_report):
    """
    Phase 2.3.14: Verifies two questions render independently with distinct
    4-dimension scores, equal-weight aggregate Coding Round Score, submission
    numbering, and zero removed fields or source code leakage.
    """
    qr1 = _build_question_report(
        q_num=1, q_title="Two Sum", lang="python", det_score=70, total_cases=10, passed_cases=7, eval_status="COMPLETED", qual_score=8.5, attempts=2
    )
    qr2 = _build_question_report(
        q_num=2, q_title="Merge Intervals", lang="javascript", det_score=90, total_cases=10, passed_cases=9, eval_status="COMPLETED", qual_score=7.5, attempts=1
    )

    tc = _build_completed_coding_report()
    tc["coding_round_score"] = 8.0
    tc["question_reports"] = [qr1, qr2]

    report = dict(sample_final_report)
    report["technical_coding"] = tc

    pdf_bytes = generate_report_pdf(report, "sess-multi-q-pdf")
    all_text = re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages))

    assert "2 Questions" in all_text
    assert "Coding Round Score: 8/10" in all_text
    assert "Question 1: Two Sum" in all_text
    assert "Question Score: 8.5/10" in all_text
    assert "Question 2: Merge Intervals" in all_text
    assert "Question Score: 7.5/10" in all_text
    assert "JAVASCRIPT" in all_text
    assert "Best Practices" not in all_text
    assert "Clean solution for Two Sum" not in all_text

    # Source code must NEVER appear
    assert "SECRET_SOURCE_Q1" not in all_text
    assert "SECRET_SOURCE_Q2" not in all_text


def test_generate_pdf_multi_question_sample_only_unanswered_and_states(sample_final_report):
    """
    Verifies sample-only Q1, pending Q2, and unanswered Q3 states render cleanly
    without false 0% or removed deterministic/narrative labels.
    """
    qr1 = _build_question_report(
        q_num=1, q_title="Sample Only Q1", det_score=None, total_cases=0, passed_cases=0, eval_status="COMPLETED", qual_score=8, attempts=1
    )
    qr2 = _build_question_report(
        q_num=2, q_title="Pending Q2", det_score=100, total_cases=5, passed_cases=5, eval_status="PENDING", qual_score=None, attempts=2
    )
    qr3 = _build_question_report(
        q_num=3, q_title="Unanswered Q3", det_score=None, total_cases=0, passed_cases=0, eval_status="NOT_STARTED", qual_score=None, attempts=0
    )

    tc = _build_completed_coding_report()
    tc["coding_round_score"] = 8.0
    tc["question_reports"] = [qr1, qr2, qr3]

    report = dict(sample_final_report)
    report["technical_coding"] = tc

    pdf_bytes = generate_report_pdf(report, "sess-mixed-q-pdf")
    all_text = re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages))

    assert "Question 1: Sample Only Q1" in all_text
    assert "Question Score: 8/10" in all_text
    assert "Question 2: Pending Q2" in all_text
    assert "Question Score: Pending" in all_text
    assert "Question 3: Unanswered Q3" in all_text
    assert "No candidate submissions recorded for this coding question." in all_text
    assert not re.search(r"(?<!\d)0%", all_text)


def test_generate_pdf_multi_session_multi_question_and_legacy_empty_question_reports(sample_final_report):
    """
    Verifies multiple coding sessions each containing multiple questions,
    and legacy payloads with empty [] or None question_reports.
    """
    sess1 = _build_completed_coding_report()
    sess1["session_id"] = "sess-1"
    sess1["question_reports"] = [
        _build_question_report(q_num=1, q_title="S1 Q1", eval_status="RUNNING", qual_score=None),
        _build_question_report(q_num=2, q_title="S1 Q2", eval_status="FAILED", qual_score=None),
    ]

    sess2 = _build_completed_coding_report()
    sess2["session_id"] = "sess-2"
    sess2["question_reports"] = []  # Empty list falls back to legacy top-level fields

    report = dict(sample_final_report)
    report["technical_coding"] = {**sess2, "sessions": [sess1, sess2]}

    pdf_bytes = generate_report_pdf(report, "sess-multi-sq")
    all_text = re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages))

    assert "Coding Session 1 of 2" in all_text
    assert "Question 1: S1 Q1" in all_text
    assert "Question 2: S1 Q2" in all_text
    assert "Eval failed" in all_text
    assert "Coding Session 2 of 2" in all_text
    assert "Two Sum Problem" in all_text


def test_generate_pdf_malformed_question_does_not_drop_valid_questions(sample_final_report):
    """
    Verifies a malformed item in question_reports logs a warning and falls back
    without preventing other valid questions from rendering.
    """
    tc = _build_completed_coding_report()
    tc["question_reports"] = [
        "not-a-dict-malformed-question",
        _build_question_report(q_num=2, q_title="Valid Second Question"),
    ]

    report = dict(sample_final_report)
    report["technical_coding"] = tc

    pdf_bytes = generate_report_pdf(report, "sess-malformed-q")
    assert pdf_bytes.startswith(b"%PDF-")
    all_text = re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages))

    assert "Question assessment details are currently unavailable." in all_text
    assert "Question 2: Valid Second Question" in all_text
    assert "Question Score: 9/10" in all_text

