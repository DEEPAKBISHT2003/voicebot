import uuid
from tortoise.models import Model
from tortoise import fields
from services.copilot.src.technical_coding.constants import (
    TechnicalSessionStatus,
    SubmissionStatus,
    EvaluationStatus,
    GenerationBatchStatus,
)


class TechnicalCodingSessionModel(Model):
    """
    Tortoise ORM model representing a Technical Coding Round associated with an Interview Copilot session.
    Enforces a strict 1:1 relationship with CopilotSessionModel.
    """
    id = fields.UUIDField(primary_key=True, default=uuid.uuid4)
    copilot_session = fields.OneToOneField(
        "models.CopilotSessionModel",
        related_name="technical_coding_session",
        db_constraint=False,
        on_delete=fields.CASCADE,
    )
    status = fields.CharField(
        max_length=64,
        default=TechnicalSessionStatus.CREATED.value,
        db_index=True
    )
    configuration = fields.JSONField(default=dict)
    candidate_token_hash = fields.CharField(max_length=128, null=True, unique=True, db_index=True)
    token_expires_at = fields.DatetimeField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    updated_at = fields.DatetimeField(auto_now=True)
    started_at = fields.DatetimeField(null=True)
    completed_at = fields.DatetimeField(null=True)

    class Meta:
        table = "technical_coding_sessions"


class TechnicalCodingQuestionModel(Model):
    """
    Represents an individual coding problem/question within a Technical Coding Session.
    """
    id = fields.UUIDField(primary_key=True, default=uuid.uuid4)
    technical_session = fields.ForeignKeyField(
        "models.TechnicalCodingSessionModel",
        related_name="questions",
        db_constraint=False,
        on_delete=fields.CASCADE,
    )
    question_number = fields.IntField()
    title = fields.CharField(max_length=255)
    description = fields.TextField()
    difficulty = fields.CharField(max_length=32)
    programming_language = fields.CharField(max_length=64, null=True)
    topic = fields.CharField(max_length=128, null=True)
    question_data = fields.JSONField(default=dict)  # starter code templates, sample test cases, hidden test cases
    status = fields.CharField(max_length=32, default="DRAFT")  # DRAFT, PUBLISHED, ARCHIVED
    created_at = fields.DatetimeField(auto_now_add=True)
    published_at = fields.DatetimeField(null=True)

    class Meta:
        table = "technical_coding_questions"
        unique_together = (("technical_session", "question_number"),)


class TechnicalCodingSubmissionModel(Model):
    """
    Immutable code execution submission snapshot.
    Guarantees:
    - Once persisted, candidate_code, programming_language, question_snapshot,
      test_cases_snapshot, execution_contract, submission_number, payload_hash,
      question, and technical_session cannot be modified.
    - Idempotency key scoped to technical_session prevents cross-session collisions and duplicates.
    """
    id = fields.UUIDField(primary_key=True, default=uuid.uuid4)
    technical_session = fields.ForeignKeyField(
        "models.TechnicalCodingSessionModel",
        related_name="submissions",
        db_constraint=False,
        on_delete=fields.CASCADE,
    )
    question = fields.ForeignKeyField(
        "models.TechnicalCodingQuestionModel",
        related_name="submissions",
        db_constraint=False,
        on_delete=fields.CASCADE,
    )
    submission_number = fields.IntField()
    idempotency_key = fields.CharField(max_length=128, null=True, db_index=True)
    payload_hash = fields.CharField(max_length=64, null=True, db_index=True)
    candidate_code = fields.TextField()
    programming_language = fields.CharField(max_length=64)

    # Frozen snapshot of the question and test cases at submission time
    question_snapshot = fields.JSONField(default=dict)
    execution_contract = fields.CharField(max_length=64, default="function")
    test_cases_snapshot = fields.JSONField(default=list)

    # Status lifecycle
    status = fields.CharField(max_length=32, default=SubmissionStatus.SUBMITTED.value, db_index=True)
    execution_status = fields.CharField(max_length=32, null=True)
    grading_status = fields.CharField(max_length=32, null=True)

    # Deterministic scoring metrics (Sole authoritative ground truth for correctness: 0-100)
    deterministic_score = fields.IntField(null=True)
    tests_total = fields.IntField(default=0)
    tests_passed = fields.IntField(default=0)
    visible_tests_passed = fields.IntField(default=0)
    visible_tests_total = fields.IntField(default=0)
    hidden_tests_passed = fields.IntField(default=0)
    hidden_tests_total = fields.IntField(default=0)

    # Partitioned test results
    candidate_test_results = fields.JSONField(default=list)
    full_test_results = fields.JSONField(default=list)

    # Execution metrics and errors
    total_execution_time_ms = fields.IntField(null=True)
    peak_memory_used_kb = fields.IntField(null=True)
    error_details = fields.TextField(null=True)

    # Timestamps
    submitted_at = fields.DatetimeField(null=True)
    graded_at = fields.DatetimeField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "technical_coding_submissions"
        unique_together = (
            ("question", "submission_number"),
            ("technical_session", "idempotency_key"),
        )
        ordering = ["submission_number"]

    async def save(self, *args, **kwargs):
        """
        Enforce strict immutability on persisted submission snapshots.
        Modifications to candidate_code, question_snapshot, test_cases_snapshot,
        submission_number, programming_language, execution_contract, payload_hash,
        question_id, or technical_session_id are strictly rejected.
        """
        if self._saved_in_db:
            orig = await TechnicalCodingSubmissionModel.get_or_none(id=self.id)
            if orig:
                if orig.candidate_code != self.candidate_code:
                    raise ValueError("Immutable field violation: candidate_code cannot be modified after submission creation.")
                if orig.question_snapshot != self.question_snapshot:
                    raise ValueError("Immutable field violation: question_snapshot cannot be modified after submission creation.")
                if orig.test_cases_snapshot != self.test_cases_snapshot:
                    raise ValueError("Immutable field violation: test_cases_snapshot cannot be modified after submission creation.")
                if orig.submission_number != self.submission_number:
                    raise ValueError("Immutable field violation: submission_number cannot be modified after submission creation.")
                if orig.programming_language != self.programming_language:
                    raise ValueError("Immutable field violation: programming_language cannot be modified after submission creation.")
                if orig.execution_contract != self.execution_contract:
                    raise ValueError("Immutable field violation: execution_contract cannot be modified after submission creation.")
                if getattr(orig, "payload_hash", None) != getattr(self, "payload_hash", None):
                    raise ValueError("Immutable field violation: payload_hash cannot be modified after submission creation.")
                if getattr(orig, "question_id", None) != getattr(self, "question_id", None):
                    raise ValueError("Immutable field violation: question_id cannot be modified after submission creation.")
                if getattr(orig, "technical_session_id", None) != getattr(self, "technical_session_id", None):
                    raise ValueError("Immutable field violation: technical_session_id cannot be modified after submission creation.")
        await super().save(*args, **kwargs)


class TechnicalCodingEvaluationModel(Model):
    """
    Detailed multi-dimensional AI code evaluation for an immutable submission snapshot.
    Persists qualitative feedback separately from deterministic grading.
    Deterministic correctness (0-100) is stored SOLELY in TechnicalCodingSubmissionModel.deterministic_score.
    All dimension scores in this model are strictly on a 0-10 integer rubric.
    """
    id = fields.UUIDField(primary_key=True, default=uuid.uuid4)
    submission = fields.OneToOneField(
        "models.TechnicalCodingSubmissionModel",
        related_name="evaluation",
        db_constraint=False,
        on_delete=fields.CASCADE,
    )
    status = fields.CharField(max_length=32, default=EvaluationStatus.PENDING.value, db_index=True)

    # Qualitative rubric dimension scores (0 to 10 scale)
    code_quality_score = fields.IntField(null=True)
    algorithmic_efficiency_score = fields.IntField(null=True)
    edge_case_awareness_score = fields.IntField(null=True)
    problem_solving_score = fields.IntField(null=True)
    overall_qualitative_score = fields.IntField(null=True)

    # Qualitative feedback and analysis
    feedback = fields.TextField(null=True)
    strengths = fields.JSONField(default=list)
    improvement_areas = fields.JSONField(default=list)
    complexity_analysis = fields.JSONField(default=dict)

    # Full structured payload and telemetry
    evaluation_data = fields.JSONField(default=dict)
    token_usage = fields.JSONField(default=dict)
    duration_ms = fields.IntField(null=True)
    error_message = fields.TextField(null=True)

    # Timestamps
    evaluated_at = fields.DatetimeField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "technical_coding_evaluations"


class TechnicalCodingGenerationBatchModel(Model):
    """
    Tracks idempotent, lease-fenced per-topic question generation batches across workers.
    Guarantees multi-worker concurrency safety and partial-failure resumability.
    """
    id = fields.UUIDField(primary_key=True, default=uuid.uuid4)
    technical_session = fields.ForeignKeyField(
        "models.TechnicalCodingSessionModel",
        related_name="generation_batches",
        db_constraint=False,
        on_delete=fields.CASCADE,
    )
    idempotency_key = fields.CharField(max_length=128, db_index=True)
    payload_hash = fields.CharField(max_length=64, db_index=True)
    selected_topics = fields.JSONField(default=list)
    completed_topics = fields.JSONField(default=list)
    question_ids = fields.JSONField(default=list)
    status = fields.CharField(
        max_length=32,
        default=GenerationBatchStatus.PENDING.value,
        db_index=True,
    )
    lease_token = fields.CharField(max_length=64, null=True)
    lease_expires_at = fields.DatetimeField(null=True)
    error_message = fields.TextField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    updated_at = fields.DatetimeField(auto_now=True)
    completed_at = fields.DatetimeField(null=True)

    class Meta:
        table = "technical_coding_generation_batches"
        unique_together = (("technical_session", "idempotency_key"),)
