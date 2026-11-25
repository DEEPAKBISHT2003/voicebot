import html
import io
import datetime
from typing import Dict, Any, Optional, List
from loguru import logger
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    KeepTogether,
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle


def _escape(text: Optional[Any]) -> str:
    """Safely escapes text for ReportLab Paragraph XML parsing."""
    if text is None:
        return ""
    s = str(text)
    return html.escape(s, quote=False).replace("\n", "<br/>")


def _format_score(val: Optional[Any]) -> str:
    """Formats numeric or string score with percentage symbol."""
    if val is None or val == "":
        return "N/A"
    if isinstance(val, (int, float)):
        return f"{round(val)}%"
    s = str(val).strip()
    return s if s.endswith("%") else f"{s}%"


def _format_rubric_score(val: Optional[Any]) -> str:
    """Formats a 0-10 score to at most 2 decimal places without fabricating 0 for None."""
    if val is None or val == "" or isinstance(val, bool):
        return "Pending"
    if isinstance(val, (int, float)):
        rounded = round(float(val), 2)
        if rounded.is_integer():
            return f"{int(rounded)}/10"
        return f"{rounded:.2f}".rstrip("0").rstrip(".") + "/10"
    return str(val)


def _is_valid_ten_scale(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and 0 <= float(val) <= 10


def _resolve_pdf_question_score(q_report: Dict[str, Any]) -> Optional[float]:
    qual = q_report.get("qualitative_evaluation") or {}
    if not isinstance(qual, dict):
        return None
    eval_status = str(qual.get("evaluation_status") or "NOT_STARTED").upper()
    if eval_status != "COMPLETED":
        return None
    q_score = q_report.get("question_score")
    if _is_valid_ten_scale(q_score):
        return round(float(q_score), 2)
    ps = qual.get("problem_solving_score")
    cq = qual.get("code_quality_score")
    tc = qual.get("time_complexity_score")
    sc = qual.get("space_complexity_score")
    if all(_is_valid_ten_scale(v) for v in (ps, cq, tc, sc)):
        return round((float(ps) * 0.35 + float(cq) * 0.25 + float(tc) * 0.20 + float(sc) * 0.20), 2)
    overall = qual.get("overall_score")
    if _is_valid_ten_scale(overall):
        return round(float(overall), 2)
    return None


def _resolve_pdf_coding_round_score(
    sess: Dict[str, Any],
    question_reports: List[Any],
) -> Optional[float]:
    explicit = sess.get("coding_round_score")
    if _is_valid_ten_scale(explicit):
        return round(float(explicit), 2)
    scores = [
        s
        for qr in question_reports
        if isinstance(qr, dict)
        for s in [_resolve_pdf_question_score(qr)]
        if s is not None
    ]
    if not scores:
        return None
    return round(sum(scores) / len(scores), 2)


def _format_timestamp(dt_str: Optional[str]) -> str:
    """Formats an ISO timestamp into a human-readable recruiter date."""
    if not dt_str:
        return "N/A"
    try:
        dt = datetime.datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M %p")
    except Exception:
        return str(dt_str)


class NumberedCanvas(canvas.Canvas):
    """
    Two-pass canvas that computes total page count and renders a running
    header and footer on every page of the dossier.
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states: List[Dict[str, Any]] = []
        self.session_id: str = ""

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_page_decorations(num_pages)
            super().showPage()
        super().save()

    def draw_page_decorations(self, page_count: int):
        self.saveState()

        # ---------------- Running Header (Top) ----------------
        self.setFont("Helvetica-Bold", 7.5)
        self.setFillColor(colors.HexColor("#0F172A"))
        self.drawString(40, 760, "CANDIDATE TECHNICAL ASSESSMENT DOSSIER")

        if self.session_id:
            self.setFont("Helvetica", 7.5)
            self.setFillColor(colors.HexColor("#64748B"))
            self.drawCentredString(306, 760, f"Session: {self.session_id}")

        self.setFont("Helvetica", 7.5)
        self.setFillColor(colors.HexColor("#64748B"))
        self.drawRightString(572, 760, f"Page {self._pageNumber} of {page_count}")

        # Top rule line
        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.setLineWidth(0.5)
        self.line(40, 752, 572, 752)

        # ---------------- Running Footer (Bottom) ----------------
        # Bottom rule line
        self.line(40, 36, 572, 36)

        self.setFont("Helvetica", 7.5)
        self.setFillColor(colors.HexColor("#64748B"))
        self.drawString(40, 24, "Generated by Appz Meeting Observer")
        self.drawRightString(572, 24, "Confidential Hiring Evaluation")

        self.restoreState()


def _render_single_question_report(
    story: List[Any],
    q_report: Any,
    q_idx: int,
    is_multi_question: bool,
    style_body: ParagraphStyle,
    style_body_bold: ParagraphStyle,
    style_body_muted: ParagraphStyle,
) -> None:
    """
    Renders a single coding question assessment (overview, deterministic/qualitative cards,
    rubric, strengths/improvements, feedback, and submission history) into the PDF story.
    Isolates per-question failures so one malformed question does not drop others.
    """
    q_id = q_report.get("question_id") if isinstance(q_report, dict) else None
    try:
        if not isinstance(q_report, dict):
            raise TypeError(f"Expected dict for question_report, got {type(q_report).__name__}")

        q_num = q_report.get("question_number") or (q_idx + 1)
        q_title = q_report.get("question_title") or "Technical Coding Problem"
        q_desc = q_report.get("problem_description") or ""
        lang = q_report.get("language") or "—"
        q_status = q_report.get("status") or "UNKNOWN"

        submissions = q_report.get("submission_history")
        if submissions is None:
            submissions = []
        if not isinstance(submissions, list):
            submissions = []

        attempts_count = q_report.get("attempts_count")
        if attempts_count is None:
            attempts_count = len(submissions)

        selected_sub = q_report.get("selected_submission") or {}
        latest_sub = q_report.get("latest_submission") or {}
        if not isinstance(selected_sub, dict):
            selected_sub = {}
        if not isinstance(latest_sub, dict):
            latest_sub = {}

        selected_id = selected_sub.get("submission_id")
        latest_id = latest_sub.get("submission_id")
        selected_num = selected_sub.get("submission_number")
        latest_num = latest_sub.get("submission_number")
        sel_reason = selected_sub.get("selection_reason")

        if selected_num is not None and latest_num is not None:
            differs = (
                (selected_id and latest_id and selected_id != latest_id)
                or (selected_num != latest_num)
            )
            reason_str = f" ({sel_reason})" if sel_reason else ""
            if differs:
                sub_distinction = (
                    f"Selected: Attempt #{selected_num}{reason_str} | Latest: Attempt #{latest_num}"
                )
            else:
                sub_distinction = f"Selected &amp; Latest: Attempt #{selected_num}{reason_str}"
        elif selected_num is not None:
            reason_str = f" ({sel_reason})" if sel_reason else ""
            sub_distinction = f"Selected: Attempt #{selected_num}{reason_str}"
        elif latest_num is not None:
            sub_distinction = f"Latest: Attempt #{latest_num}"
        else:
            sub_distinction = "No submissions recorded"

        if is_multi_question:
            story.append(
                Paragraph(
                    f"<b>Question {_escape(q_num)}: {_escape(q_title)}</b>",
                    style_body_bold,
                )
            )
            story.append(Spacer(1, 3))

        # 1. Question Metadata & Problem Card (532pt)
        overview_rows = [
            [
                Paragraph(f"<b>Question:</b> {_escape(q_title)}", style_body),
                Paragraph(f"<b>Language:</b> {_escape(str(lang).upper())}", style_body),
                Paragraph(f"<b>Status:</b> {_escape(q_status)}", style_body),
            ],
            [
                Paragraph(f"<b>Submission Attempts:</b> {_escape(attempts_count)}", style_body),
                Paragraph(f"<b>Submission Tracking:</b> {sub_distinction}", style_body),
                "",
            ],
        ]
        if q_desc:
            overview_rows.append([
                Paragraph(f"<b>Problem Description:</b><br/>{_escape(q_desc)}", style_body),
                "",
                "",
            ])

        t_overview = Table(overview_rows, colWidths=[282, 120, 130])
        overview_style_cmds = [
            ("SPAN", (1, 1), (2, 1)),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 4.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]
        if q_desc:
            overview_style_cmds.append(("SPAN", (0, 2), (2, 2)))
        t_overview.setStyle(TableStyle(overview_style_cmds))
        story.append(t_overview)
        story.append(Spacer(1, 5))

        # 2. Coding Evaluation Summary Card (532pt) — 4 dimensions only, no narrative/deterministic blocks
        qual = q_report.get("qualitative_evaluation") or {}
        if not isinstance(qual, dict):
            qual = {}
        eval_status = str(qual.get("evaluation_status") or "NOT_STARTED").upper()
        question_score = _resolve_pdf_question_score(q_report)

        if eval_status == "COMPLETED":
            q_score_str = _format_rubric_score(question_score)
            eval_summary_html = (
                f"<b>Evaluation Status:</b> COMPLETED &nbsp;|&nbsp; "
                f"<b>Question Score:</b> {_escape(q_score_str)}"
            )
        elif eval_status in ("PENDING", "RUNNING"):
            eval_summary_html = (
                f"<b>Evaluation Status:</b> {_escape(eval_status)} &nbsp;|&nbsp; "
                "<b>Question Score:</b> Pending"
            )
        elif eval_status == "FAILED":
            err_msg = qual.get("error")
            err_suffix = f" ({_escape(err_msg)})" if err_msg else ""
            eval_summary_html = (
                "<b>Evaluation Status:</b> FAILED<br/>"
                f"<i>Coding evaluation is unavailable.{err_suffix}</i>"
            )
        else:
            eval_summary_html = (
                f"<b>Evaluation Status:</b> {_escape(eval_status)}<br/>"
                "<i>Evaluation has not been started for this question.</i>"
            )

        t_eval_summary = Table(
            [
                [Paragraph("<b>Coding Evaluation</b>", style_body_bold)],
                [Paragraph(eval_summary_html, style_body)],
            ],
            colWidths=[532],
        )
        t_eval_summary.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(t_eval_summary)
        story.append(Spacer(1, 5))

        # 3. Four-Dimension Rubric Breakdown (only when COMPLETED)
        if eval_status == "COMPLETED":
            rubric_rows = [
                [
                    Paragraph("<b>Evaluation Dimension</b>", style_body_bold),
                    Paragraph("<b>Weight</b>", style_body_bold),
                    Paragraph("<b>Score</b>", style_body_bold),
                ],
                [
                    Paragraph("Problem Solving", style_body),
                    Paragraph("35%", style_body_muted),
                    Paragraph(_escape(_format_rubric_score(qual.get("problem_solving_score"))), style_body_bold),
                ],
                [
                    Paragraph("Code Quality", style_body),
                    Paragraph("25%", style_body_muted),
                    Paragraph(_escape(_format_rubric_score(qual.get("code_quality_score"))), style_body_bold),
                ],
                [
                    Paragraph("Time Complexity", style_body),
                    Paragraph("20%", style_body_muted),
                    Paragraph(_escape(_format_rubric_score(qual.get("time_complexity_score"))), style_body_bold),
                ],
                [
                    Paragraph("Space Complexity", style_body),
                    Paragraph("20%", style_body_muted),
                    Paragraph(_escape(_format_rubric_score(qual.get("space_complexity_score"))), style_body_bold),
                ],
            ]
            t_rubric = Table(rubric_rows, colWidths=[312, 110, 110], repeatRows=1)
            t_rubric.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]))
            story.append(t_rubric)
            story.append(Spacer(1, 5))

        # 4. Submission History Table (repeats header across pages, never dumps source code)
        if submissions:
            sub_rows: List[List[Any]] = [
                [
                    Paragraph("<b>Attempt</b>", style_body_bold),
                    Paragraph("<b>Timestamp</b>", style_body_bold),
                    Paragraph("<b>Language</b>", style_body_bold),
                    Paragraph("<b>Execution Status</b>", style_body_bold),
                ]
            ]
            for sub in submissions:
                if not isinstance(sub, dict):
                    continue
                sub_id = sub.get("submission_id")
                sub_num = sub.get("submission_number")
                num_label = f"#{sub_num}" if sub_num is not None else "—"
                tags = []
                if (selected_id and sub_id == selected_id) or (
                    not selected_id and selected_num is not None and sub_num == selected_num
                ):
                    tags.append("Selected")
                if (latest_id and sub_id == latest_id) or (
                    not latest_id and latest_num is not None and sub_num == latest_num
                ):
                    tags.append("Latest")
                if tags:
                    num_label = f"{num_label} ({', '.join(tags)})"

                sub_ts = _format_timestamp(sub.get("submitted_at")) if sub.get("submitted_at") else "—"
                sub_lang = str(sub.get("programming_language") or "—").upper()
                sub_status = str(sub.get("execution_status") or sub.get("status") or "SUBMITTED")

                sub_rows.append([
                    Paragraph(_escape(num_label), style_body),
                    Paragraph(_escape(sub_ts), style_body),
                    Paragraph(_escape(sub_lang), style_body),
                    Paragraph(_escape(sub_status), style_body),
                ])

            t_subs = Table(sub_rows, colWidths=[122, 160, 110, 140], repeatRows=1)
            t_subs.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(t_subs)
        else:
            story.append(
                Paragraph(
                    "<i>No candidate submissions recorded for this coding question.</i>"
                    if is_multi_question
                    else "<i>No candidate submissions recorded for this coding session.</i>",
                    style_body_muted,
                )
            )
    except Exception as q_err:
        logger.warning(
            f"[PDFReport] Error rendering coding question index={q_idx} (question_id={q_id}): {q_err}"
        )
        story.append(
            Paragraph(
                "<i>Question assessment details are currently unavailable.</i>",
                style_body_muted,
            )
        )

    story.append(Spacer(1, 8))


def _render_single_coding_session(
    story: List[Any],
    sess: Dict[str, Any],
    sess_idx: int,
    total_sessions: int,
    style_body: ParagraphStyle,
    style_body_bold: ParagraphStyle,
    style_body_muted: ParagraphStyle,
) -> None:
    """Renders a single technical coding session block into the PDF story."""
    summary = sess.get("session_summary") or {}
    if not isinstance(summary, dict):
        raise TypeError(f"Expected dict for session_summary, got {type(summary).__name__}")

    round_status = summary.get("coding_round_status") or sess.get("coding_round_status") or "UNKNOWN"
    raw_q_reports = sess.get("question_reports")

    if isinstance(raw_q_reports, list) and len(raw_q_reports) > 0:
        question_reports = raw_q_reports
        is_multi_question = len(question_reports) > 1
    else:
        # Legacy fallback from top-level fields
        questions = sess.get("questions") or []
        primary_q = questions[0] if questions and isinstance(questions[0], dict) else {}
        submissions = sess.get("submissions") or []
        attempts_count = summary.get("submission_attempts_count")
        if attempts_count is None:
            attempts_count = len(submissions) if isinstance(submissions, list) else 0
        question_reports = [
            {
                "question_id": primary_q.get("question_id") or "legacy-q1",
                "question_number": primary_q.get("question_number") or 1,
                "question_title": summary.get("question_title") or primary_q.get("title") or "Technical Coding Problem",
                "problem_description": summary.get("problem_description") or primary_q.get("description") or "",
                "language": summary.get("programming_language") or primary_q.get("programming_language") or "—",
                "status": round_status,
                "attempts_count": attempts_count,
                "latest_submission": sess.get("latest_submission"),
                "selected_submission": sess.get("selected_submission"),
                "submission_history": submissions,
                "qualitative_evaluation": sess.get("qualitative_evaluation"),
            }
        ]
        is_multi_question = False

    coding_round_score = _resolve_pdf_coding_round_score(sess, question_reports)
    round_score_str = _format_rubric_score(coding_round_score) if coding_round_score is not None else "Pending"

    header_parts = []
    if total_sessions > 1:
        header_parts.append(f"Coding Session {sess_idx + 1} of {total_sessions}")
    header_parts.append(f"Round Status: {round_status}")
    header_parts.append(f"Coding Round Score: {round_score_str}")
    if is_multi_question:
        header_parts.append(f"{len(question_reports)} Questions")
    story.append(
        Paragraph(
            f"<b>{' &mdash; '.join(_escape(p) for p in header_parts)}</b>",
            style_body_bold,
        )
    )
    story.append(Spacer(1, 4))

    for q_idx, q_report in enumerate(question_reports):
        _render_single_question_report(
            story=story,
            q_report=q_report,
            q_idx=q_idx,
            is_multi_question=is_multi_question,
            style_body=style_body,
            style_body_bold=style_body_bold,
            style_body_muted=style_body_muted,
        )


def _append_technical_coding_section(
    story: List[Any],
    final_report: Dict[str, Any],
    style_sec: ParagraphStyle,
    style_body: ParagraphStyle,
    style_body_bold: ParagraphStyle,
    style_body_muted: ParagraphStyle,
) -> None:
    """
    Appends the Technical Coding Assessment section to the PDF story when
    present in final_report. Never modifies verbal scores and never fails
    PDF generation if technical_coding data is malformed or incomplete.
    """
    tc = final_report.get("technical_coding")
    if not tc or not isinstance(tc, dict) or not tc.get("has_technical_coding"):
        return

    story.append(Paragraph("TECHNICAL CODING ASSESSMENT", style_sec))
    try:
        raw_sessions = tc.get("sessions")
        if isinstance(raw_sessions, list) and len(raw_sessions) > 1:
            sessions_list = [s for s in raw_sessions if isinstance(s, dict)]
            if not sessions_list:
                sessions_list = [tc]
        else:
            sessions_list = [tc]

        for idx, sess in enumerate(sessions_list):
            _render_single_coding_session(
                story=story,
                sess=sess,
                sess_idx=idx,
                total_sessions=len(sessions_list),
                style_body=style_body,
                style_body_bold=style_body_bold,
                style_body_muted=style_body_muted,
            )
    except Exception as e:
        logger.warning(f"[PDFReport] Error rendering technical coding section: {e}")
        story.append(
            Paragraph(
                "<i>Technical coding assessment details are currently unavailable.</i>",
                style_body_muted,
            )
        )
        story.append(Spacer(1, 6))


def generate_report_pdf(
    final_report: Dict[str, Any],
    session_id: str,
    candidate_name: Optional[str] = None,
    interviewer: Optional[str] = None,
) -> bytes:
    """
    Generates a professional, recruiter-ready, ATS-style PDF dossier from the
    finalized evaluation report data. Excludes raw transcripts while preserving
    all evaluation rubrics, scores, and question analyses.
    """
    buf = io.BytesIO()

    # Document Geometry: Letter size with 40pt side margins for printable width = 532pt
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=40,
        rightMargin=40,
        topMargin=52,
        bottomMargin=48,
    )

    styles = getSampleStyleSheet()

    # Custom Typography Hierarchy
    style_title = ParagraphStyle(
        "DossierTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=19,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=2,
    )
    style_sub = ParagraphStyle(
        "DossierSub",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#64748B"),
        spaceAfter=8,
    )
    style_sec = ParagraphStyle(
        "SecHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#0F172A"),
        spaceBefore=8,
        spaceAfter=4,
        keepWithNext=True,
    )
    style_body = ParagraphStyle(
        "BodyDark",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#1E293B"),
    )
    style_body_bold = ParagraphStyle(
        "BodyDarkBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#0F172A"),
    )
    style_body_muted = ParagraphStyle(
        "BodyMuted",
        parent=styles["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor("#64748B"),
    )
    style_bullet = ParagraphStyle(
        "BulletEntry",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=11.5,
        textColor=colors.HexColor("#1E293B"),
        leftIndent=12,
        firstLineIndent=-12,
        spaceAfter=2.5,
    )
    style_kpi_num = ParagraphStyle(
        "KPINumber",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=19,
        leading=23,
        alignment=1,
        textColor=colors.HexColor("#0F172A"),
    )
    style_kpi_lbl = ParagraphStyle(
        "KPILabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7,
        leading=9,
        alignment=1,
        textColor=colors.HexColor("#64748B"),
    )

    story: List[Any] = []

    # =========================================================================
    # 1. COVER HEADER & METADATA BLOCK
    # =========================================================================
    story.append(Paragraph("CANDIDATE TECHNICAL ASSESSMENT DOSSIER", style_title))
    story.append(Paragraph("Authoritative evaluation compiled for hiring team review", style_sub))

    status_str = "Verified &amp; Finalized" if final_report.get("is_finalized", True) else "Draft Evaluation"
    eval_date_str = _format_timestamp(final_report.get("evaluated_at"))

    meta_rows = [
        [
            Paragraph(f"<b>Session ID:</b> {_escape(session_id)}", style_body),
            Paragraph(f"<b>Status:</b> <font color=\"#15803D\"><b>{status_str}</b></font>", style_body),
        ],
        [
            Paragraph(f"<b>Finalized:</b> {_escape(eval_date_str)}", style_body),
            Paragraph(f"<b>Candidate Name:</b> {_escape(candidate_name or 'N/A')}", style_body),
        ],
    ]
    if interviewer:
        meta_rows.append([
            Paragraph(f"<b>Interviewer:</b> {_escape(interviewer)}", style_body),
            Paragraph("", style_body),
        ])

    t_meta = Table(meta_rows, colWidths=[310, 222])
    t_meta.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(t_meta)
    story.append(Spacer(1, 8))

    # =========================================================================
    # 2. EXECUTIVE SCORE SUMMARY (KPI Cards)
    # =========================================================================
    story.append(Paragraph("EXECUTIVE SCORE SUMMARY", style_sec))
    overall_score = _format_score(final_report.get("overall_score"))
    qa_avg_score = _format_score(final_report.get("qa_accuracy_average"))
    holistic_dict = final_report.get("holistic_competency") or {}
    holistic_score = _format_score(holistic_dict.get("score"))

    kpi_table_data = [
        [
            Paragraph("OVERALL CANDIDATE SCORE", style_kpi_lbl),
            Paragraph("Q&amp;A ACCURACY AVERAGE", style_kpi_lbl),
            Paragraph("HOLISTIC COMPETENCY", style_kpi_lbl),
        ],
        [
            Paragraph(_escape(overall_score), style_kpi_num),
            Paragraph(_escape(qa_avg_score), style_kpi_num),
            Paragraph(_escape(holistic_score), style_kpi_num),
        ],
    ]
    col_w = 532.0 / 3.0
    t_kpi = Table(kpi_table_data, colWidths=[col_w, col_w, col_w])
    t_kpi.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("TOPPADDING", (0, 0), (-1, 0), 5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
        ("TOPPADDING", (0, 1), (-1, 1), 2),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
    ]))
    story.append(t_kpi)
    story.append(Spacer(1, 8))

    # =========================================================================
    # 3. HOLISTIC COMPETENCY DIMENSIONS
    # =========================================================================
    story.append(Paragraph("HOLISTIC COMPETENCY DIMENSIONS", style_sec))
    dims = holistic_dict.get("dimensions") or {}
    dim_definitions = [
        ("Technical Depth", "technical_depth", "Architectural understanding, depth of core technologies, and systems design"),
        ("Practical Experience", "practical_experience", "Production deployment, real-world troubleshooting, and concrete implementation"),
        ("Problem Solving", "problem_solving", "Algorithmic reasoning, analytical trade-off analysis, and debugging"),
        ("Communication Clarity", "communication_clarity", "Structured articulation, clarity of explanations, and precision"),
    ]
    dim_rows = []
    for d_name, d_key, default_desc in dim_definitions:
        d_obj = dims.get(d_key, {})
        d_score = _format_score(d_obj.get("score"))
        d_summary = d_obj.get("summary") or default_desc
        dim_rows.append([
            Paragraph(f"<b>{_escape(d_name)} &mdash; {_escape(d_score)}</b>", style_body_bold),
            Paragraph(_escape(d_summary), style_body),
        ])

    t_dims = Table(dim_rows, colWidths=[162, 370])
    t_dims.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FFFFFF")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(t_dims)
    story.append(Spacer(1, 8))

    # =========================================================================
    # 4. CANDIDATE STRENGTHS
    # =========================================================================
    strengths_elements: List[Any] = [Paragraph("CANDIDATE STRENGTHS", style_sec)]
    strengths = final_report.get("strengths", [])
    if strengths and isinstance(strengths, list) and len(strengths) > 0:
        for s in strengths:
            strengths_elements.append(Paragraph(f"&bull; {_escape(s)}", style_bullet))
    else:
        strengths_elements.append(Paragraph("<i>No specific strengths documented in final evaluation.</i>", style_body_muted))
    strengths_elements.append(Spacer(1, 4))
    story.append(KeepTogether(strengths_elements))

    # =========================================================================
    # 5. DEVELOPMENT AREAS & GAPS
    # =========================================================================
    gaps_elements: List[Any] = [Paragraph("DEVELOPMENT AREAS &amp; GAPS", style_sec)]
    dev_areas = final_report.get("development_areas", [])
    if dev_areas and isinstance(dev_areas, list) and len(dev_areas) > 0:
        for d in dev_areas:
            gaps_elements.append(Paragraph(f"&bull; {_escape(d)}", style_bullet))
    else:
        gaps_elements.append(Paragraph("<i>No development areas highlighted in final evaluation.</i>", style_body_muted))
    gaps_elements.append(Spacer(1, 6))
    story.append(KeepTogether(gaps_elements))

    # =========================================================================
    # 5B. TECHNICAL CODING ASSESSMENT (Optional, separate from verbal scoring)
    # =========================================================================
    _append_technical_coding_section(
        story=story,
        final_report=final_report,
        style_sec=style_sec,
        style_body=style_body,
        style_body_bold=style_body_bold,
        style_body_muted=style_body_muted,
    )

    # =========================================================================
    # 6. JD SKILL REQUIREMENTS MATRIX
    # =========================================================================
    jd_elements: List[Any] = [Paragraph("JD SKILL REQUIREMENTS MATRIX", style_sec)]
    jd_analysis = final_report.get("jd_analysis") or {}
    if jd_analysis.get("summary"):
        jd_elements.append(Paragraph(f"<i>{_escape(jd_analysis['summary'])}</i>", style_body_muted))
        jd_elements.append(Spacer(1, 3))

    cov_skills = jd_analysis.get("covered_skills") or []
    rem_skills = jd_analysis.get("remaining_skills") or []
    cov_content = "<br/>".join([f"&bull; {_escape(s)}" for s in cov_skills]) if cov_skills else "<i>No skills covered</i>"
    rem_content = "<br/>".join([f"&bull; {_escape(s)}" for s in rem_skills]) if rem_skills else "<i>All target skills assessed</i>"

    t_jd = Table([
        [Paragraph("<b>Discussed / Covered</b>", style_body_bold), Paragraph("<b>Remaining / Unassessed</b>", style_body_bold)],
        [Paragraph(cov_content, style_body), Paragraph(rem_content, style_body)],
    ], colWidths=[266, 266])
    t_jd.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    jd_elements.append(t_jd)
    jd_elements.append(Spacer(1, 6))
    story.append(KeepTogether(jd_elements))

    # =========================================================================
    # 7. RESUME EXPERIENCE VALIDATION
    # =========================================================================
    res_elements: List[Any] = [Paragraph("RESUME EXPERIENCE VALIDATION", style_sec)]
    resume_val = final_report.get("resume_validation") or {}
    if resume_val.get("summary"):
        res_elements.append(Paragraph(f"<i>{_escape(resume_val['summary'])}</i>", style_body_muted))
        res_elements.append(Spacer(1, 3))

    ver_projs = resume_val.get("verified_projects") or []
    unver_projs = resume_val.get("unverified_projects") or []
    ver_content = "<br/>".join([f"&bull; {_escape(p)}" for p in ver_projs]) if ver_projs else "<i>No projects verified</i>"
    unver_content = "<br/>".join([f"&bull; {_escape(p)}" for p in unver_projs]) if unver_projs else "<i>All documented projects verified</i>"

    t_res = Table([
        [Paragraph("<b>Verified Projects</b>", style_body_bold), Paragraph("<b>Unverified Projects</b>", style_body_bold)],
        [Paragraph(ver_content, style_body), Paragraph(unver_content, style_body)],
    ], colWidths=[266, 266])
    t_res.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    res_elements.append(t_res)
    res_elements.append(Spacer(1, 6))
    story.append(KeepTogether(res_elements))

    # =========================================================================
    # 8. CONVERSATION SUMMARY
    # =========================================================================
    conv_elements: List[Any] = [Paragraph("CONVERSATION SUMMARY", style_sec)]
    conv_summary = final_report.get("conversation_summary", "")
    t_conv = Table([[Paragraph(_escape(conv_summary or "No conversation summary recorded."), style_body)]], colWidths=[532])
    t_conv.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    conv_elements.append(t_conv)
    conv_elements.append(Spacer(1, 6))
    story.append(KeepTogether(conv_elements))

    # =========================================================================
    # 9. INTERVIEW OBSERVER NOTES
    # =========================================================================
    obs_elements: List[Any] = [Paragraph("INTERVIEW OBSERVER NOTES", style_sec)]
    notes = final_report.get("observer_notes", [])
    if notes and isinstance(notes, list) and len(notes) > 0:
        for n in notes:
            obs_elements.append(Paragraph(f"&bull; {_escape(n)}", style_bullet))
    else:
        obs_elements.append(Paragraph("<i>No observer notes logged during this session.</i>", style_body_muted))
    obs_elements.append(Spacer(1, 8))
    story.append(KeepTogether(obs_elements))

    # =========================================================================
    # 10. DETAILED QUESTION-BY-QUESTION ANALYSIS
    # =========================================================================
    qa_list = final_report.get("question_analysis") or final_report.get("confirmed_qa_pairs") or []
    story.append(Paragraph(f"DETAILED QUESTION-BY-QUESTION ANALYSIS ({len(qa_list)} Confirmed Pairs)", style_sec))

    if not qa_list:
        story.append(Paragraph("<i>No confirmed Q&amp;A pairs recorded for this session.</i>", style_body_muted))
    else:
        for idx, qa in enumerate(qa_list):
            q_num = idx + 1
            acc_score = _format_score(qa.get("accuracy_score"))
            q_text = qa.get("question", "")
            a_text = qa.get("answer", "")
            obs_text = qa.get("observations") or qa.get("notes") or ""
            pair_id = qa.get("pair_id") or qa.get("qa_id") or f"Q{q_num}"

            qa_rows = [
                [
                    Paragraph(f"<b>Question {q_num}</b> <font color=\"#64748B\">({_escape(pair_id)})</font>", style_body_bold),
                    Paragraph(f"<b>Accuracy: {_escape(acc_score)}</b>", ParagraphStyle("AccAlign", parent=style_body_bold, alignment=2)),
                ],
                [
                    Paragraph(f"<b>Question:</b><br/>{_escape(q_text)}", style_body),
                    "",
                ],
                [
                    Paragraph(f"<b>Candidate Response:</b><br/>{_escape(a_text)}", style_body),
                    "",
                ],
            ]
            if obs_text:
                qa_rows.append([
                    Paragraph(f"<b>Evaluation:</b><br/>{_escape(obs_text)}", style_body),
                    "",
                ])

            t_qa = Table(qa_rows, colWidths=[382, 150])
            t_qa.setStyle(TableStyle([
                ("SPAN", (0, 1), (1, 1)),
                ("SPAN", (0, 2), (1, 2)),
                *([("SPAN", (0, 3), (1, 3))] if obs_text else []),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]))

            # Keep each Q&A card together on one page if possible
            story.append(KeepTogether([t_qa, Spacer(1, 6)]))

    # Build the document with our NumberedCanvas
    def canvas_factory(*args, **kwargs):
        c = NumberedCanvas(*args, **kwargs)
        c.session_id = session_id
        return c

    doc.build(story, canvasmaker=canvas_factory)
    return buf.getvalue()
