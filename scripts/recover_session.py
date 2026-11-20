"""
Immediate Session Recovery Script for Session 801f4ae9-4d86-485f-bb9a-010369a9f5f4
Executes final evaluation synthesis using CopilotSessionEngine with 90s/120s timeouts.
"""
import asyncio
import sys
import uuid
from loguru import logger
from tortoise import Tortoise

from services.copilot.src.core.config import Settings
from services.copilot.src.services.repository import CopilotRepository
from services.copilot.src.engine.session import CopilotSessionEngine


async def recover_session(session_id_str: str = "801f4ae9-4d86-485f-bb9a-010369a9f5f4"):
    logger.info(f"[Recovery] Starting recovery protocol for session: {session_id_str}")

    # 1. Confirm DeepSeek credentials
    if not Settings.DEEPSEEK_API_KEY:
        logger.error("[Recovery] DEEPSEEK_API_KEY is not configured in environment.")
        return False
    logger.info(f"[Recovery] DeepSeek credentials verified. Model: {Settings.DEEPSEEK_MODEL}, Base URL: {Settings.DEEPSEEK_BASE_URL}")

    # 2. Initialize database connection
    await Tortoise.init(
        db_url=Settings.DATABASE_URL,
        modules={
            "models": [
                "services.copilot.src.models.copilot",
                "services.interview.src.models.interview",
                "services.auth.src.models.user"
            ]
        }
    )

    try:
        repo = CopilotRepository()

        # 3. Verify session exists
        try:
            db_sess = await repo.load_session(session_id_str)
        except FileNotFoundError:
            logger.error(f"[Recovery] Session record '{session_id_str}' does not exist in database.")
            return False

        logger.info(f"[Recovery] Session record loaded successfully. Candidate: '{db_sess.get('candidate_name')}', Interviewer: '{db_sess.get('interviewer')}'")

        # 4. Check whether a final report already exists
        existing_report = db_sess.get("final_report")
        if existing_report and isinstance(existing_report, dict) and existing_report.get("is_finalized") is True:
            logger.info("[Recovery] Session already has a finalized report in database. No synthesis required.")
            return True

        # 5. Verify transcript is complete
        transcript = db_sess.get("transcript") or []
        if not transcript or len(transcript) == 0:
            logger.error(f"[Recovery] Session transcript is empty ({len(transcript)} turns). Cannot synthesize evaluation.")
            return False

        confirmed_qa = db_sess.get("confirmed_qa_pairs") or []
        logger.info(f"[Recovery] Transcript verified: {len(transcript)} turns recorded, {len(confirmed_qa)} confirmed Q&A pairs.")

        # 6. Instantiate engine with the updated timeout settings
        engine = CopilotSessionEngine(
            session_id=session_id_str,
            repo=repo,
            initial_transcript=transcript,
            jd=db_sess.get("jd", ""),
            resume=db_sess.get("resume", ""),
            custom_prompt=db_sess.get("custom_prompt", ""),
            confirmed_qa_pairs=confirmed_qa
        )

        logger.info(
            f"[Recovery] Configured Timeouts -> Primary Evaluator: {Settings.FINAL_EVAL_OPTIMIZED_TIMEOUT}s, "
            f"Fallback Evaluator: {Settings.FINAL_EVAL_LEGACY_TIMEOUT}s"
        )

        # 7. Execute report finalization
        logger.info("[Recovery] Executing engine.finalize_report()...")
        res = await engine.finalize_report()

        if res and isinstance(res, dict) and res.get("is_finalized") is True:
            # 8. Save via standard repository mechanism
            await repo.save_session(
                session_id_str,
                {
                    "final_report": res,
                    "status": "Service Disconnected",
                    "service_off": True,
                    "transcript": engine.get_transcript(),
                    "report_ready": True
                }
            )
            overall_score = res.get("executive_summary", {}).get("overall_score")
            logger.info(f"[Recovery] SUCCESS! Final report successfully synthesized and persisted! Overall Score: {overall_score}%")
            return True
        else:
            logger.error(f"[Recovery] Final evaluation synthesis did not produce a finalized report. Result: {res}")
            return False

    finally:
        await Tortoise.close_connections()


if __name__ == "__main__":
    sid = sys.argv[1] if len(sys.argv) > 1 else "801f4ae9-4d86-485f-bb9a-010369a9f5f4"
    success = asyncio.run(recover_session(sid))
    sys.exit(0 if success else 1)

