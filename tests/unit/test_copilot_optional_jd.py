from services.copilot.src.router import StartCopilotRequest
from services.copilot.src.api.router import StartCopilotRequest as LegacyStartCopilotRequest
from services.copilot.src.technical_coding.jd_analyzer import analyze_jd_for_coding


def test_start_copilot_request_accepts_empty_none_and_omitted_jd():
    for cls in (StartCopilotRequest, LegacyStartCopilotRequest):
        req_empty = cls(jd="", resume="Experienced backend engineer with Python and FastAPI.")
        assert req_empty.jd == ""

        req_omitted = cls(resume="Experienced backend engineer with Python and FastAPI.")
        assert req_omitted.jd == ""

        req_none = cls(jd=None, resume="Experienced backend engineer with Python and FastAPI.")
        assert req_none.jd is None


def test_jd_analyzer_handles_empty_or_none_jd_gracefully():
    for jd_val in ("", "   ", None):
        res = analyze_jd_for_coding(jd_val)
        assert res.coding_topics == []
        assert res.programming_languages == []
