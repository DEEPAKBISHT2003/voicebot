-- Phase 6B Database Migration Script for PostgreSQL
--
-- PURPOSE:
-- Safely applies production schema additions to `technical_coding_submissions` and `technical_coding_evaluations`
-- with IF NOT EXISTS guards, default values, and non-blocking index creation.
--
-- IDEMPOTENCY SCOPE:
-- Enforces ("technical_session_id", "idempotency_key") uniqueness to prevent cross-session collisions
-- and includes "payload_hash" to detect conflicting payload reuses.
--
-- SCORE SEPARATION:
-- Deterministic correctness (0-100) is stored SOLELY on `technical_coding_submissions.deterministic_score`.
-- `technical_coding_evaluations` stores exclusively qualitative rubric dimensions (0-10 scale).
--
-- EXECUTION:
-- psql -U <db_user> -d <db_name> -f scripts/migrate_phase6_submissions.sql

BEGIN;

-- 1. Ensure submissions table has all required snapshot, tracking, and scoring columns
ALTER TABLE "technical_coding_submissions" 
    ADD COLUMN IF NOT EXISTS "idempotency_key" VARCHAR(128),
    ADD COLUMN IF NOT EXISTS "payload_hash" VARCHAR(64),
    ADD COLUMN IF NOT EXISTS "question_snapshot" JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS "execution_contract" VARCHAR(64) NOT NULL DEFAULT 'function',
    ADD COLUMN IF NOT EXISTS "test_cases_snapshot" JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS "execution_status" VARCHAR(32),
    ADD COLUMN IF NOT EXISTS "grading_status" VARCHAR(32),
    ADD COLUMN IF NOT EXISTS "deterministic_score" INT,
    ADD COLUMN IF NOT EXISTS "tests_total" INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS "tests_passed" INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS "visible_tests_passed" INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS "visible_tests_total" INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS "hidden_tests_passed" INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS "hidden_tests_total" INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS "candidate_test_results" JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS "full_test_results" JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS "total_execution_time_ms" INT,
    ADD COLUMN IF NOT EXISTS "peak_memory_used_kb" INT,
    ADD COLUMN IF NOT EXISTS "error_details" TEXT,
    ADD COLUMN IF NOT EXISTS "graded_at" TIMESTAMPTZ;

-- 2. Ensure evaluations table has all required rubric (0-10), feedback, and telemetry columns
ALTER TABLE "technical_coding_evaluations"
    ADD COLUMN IF NOT EXISTS "status" VARCHAR(32) NOT NULL DEFAULT 'PENDING',
    ADD COLUMN IF NOT EXISTS "code_quality_score" INT,
    ADD COLUMN IF NOT EXISTS "algorithmic_efficiency_score" INT,
    ADD COLUMN IF NOT EXISTS "edge_case_awareness_score" INT,
    ADD COLUMN IF NOT EXISTS "problem_solving_score" INT,
    ADD COLUMN IF NOT EXISTS "overall_qualitative_score" INT,
    ADD COLUMN IF NOT EXISTS "feedback" TEXT,
    ADD COLUMN IF NOT EXISTS "strengths" JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS "improvement_areas" JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS "complexity_analysis" JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS "evaluation_data" JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS "token_usage" JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS "duration_ms" INT,
    ADD COLUMN IF NOT EXISTS "error_message" TEXT,
    ADD COLUMN IF NOT EXISTS "evaluated_at" TIMESTAMPTZ;

-- 3. Create performance, relationship, and session-scoped uniqueness indexes
CREATE UNIQUE INDEX IF NOT EXISTS "idx_tech_subs_session_idempotency" 
    ON "technical_coding_submissions" ("technical_session_id", "idempotency_key") 
    WHERE "idempotency_key" IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS "idx_tech_subs_question_seq" 
    ON "technical_coding_submissions" ("question_id", "submission_number");

CREATE UNIQUE INDEX IF NOT EXISTS "idx_tech_evals_submission_id" 
    ON "technical_coding_evaluations" ("submission_id");

CREATE INDEX IF NOT EXISTS "idx_tech_subs_session_q" 
    ON "technical_coding_submissions" ("technical_session_id", "question_id");

CREATE INDEX IF NOT EXISTS "idx_tech_subs_payload_hash" 
    ON "technical_coding_submissions" ("payload_hash");

CREATE INDEX IF NOT EXISTS "idx_tech_subs_status" 
    ON "technical_coding_submissions" ("status");

CREATE INDEX IF NOT EXISTS "idx_tech_evals_status" 
    ON "technical_coding_evaluations" ("status");

COMMIT;
