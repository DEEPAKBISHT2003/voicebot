import uuid
from decimal import Decimal
from tortoise.models import Model
from tortoise import fields
from tortoise.signals import pre_delete


class CopilotSessionModel(Model):
    """Tortoise ORM model representing a copilot session record."""
    session_id = fields.UUIDField(primary_key=True)
    timestamp = fields.DatetimeField(auto_now_add=True)
    user_id = fields.UUIDField(null=True, index=True)
    organizer_email = fields.CharField(max_length=255, null=True, index=True)
    interviewer = fields.CharField(max_length=255, null=True)
    candidate_name = fields.CharField(max_length=255, null=True)
    jd = fields.TextField()
    resume = fields.TextField()
    custom_prompt = fields.TextField(null=True)
    transcript = fields.JSONField(default=list)
    final_report = fields.JSONField(null=True)
    meeting_started_at = fields.DatetimeField(null=True)
    meeting_ended_at = fields.DatetimeField(null=True)
    meeting_duration_seconds = fields.IntField(null=True)
    technical_coding_enabled = fields.BooleanField(default=False)

    class Meta:
        table = "copilot_sessions"


class CopilotLLMUsageRecordModel(Model):
    """
    Immutable event log representing exactly ONE LLM invocation.
    Captures exact token counts, cache hit/miss details, duration, and calculated cost.
    """
    id = fields.UUIDField(primary_key=True)
    session = fields.ForeignKeyField(
        "models.CopilotSessionModel",
        related_name="usage_records",
        db_constraint=False,
        on_delete=fields.CASCADE,
    )
    stage = fields.CharField(max_length=64, db_index=True)
    call_identifier = fields.CharField(max_length=128, null=True)
    model = fields.CharField(max_length=64)
    prompt_tokens = fields.IntField(default=0)
    completion_tokens = fields.IntField(default=0)
    total_tokens = fields.IntField(default=0)
    cache_hit_tokens = fields.IntField(default=0)
    cache_miss_tokens = fields.IntField(default=0)
    cost_usd = fields.DecimalField(max_digits=12, decimal_places=6, default=Decimal("0.000000"))
    duration_ms = fields.IntField(default=0)
    created_at = fields.DatetimeField(auto_now_add=True, db_index=True)

    class Meta:
        table = "copilot_llm_usage_records"


VALID_PARTICIPANT_ROLES = ("OWNER", "CO_INTERVIEWER")
VALID_PARTICIPANT_STATUSES = ("ACTIVE", "REVOKED")


class InterviewParticipantModel(Model):
    """
    Explicit participant membership for collaborative interview access.
    Legacy ownership via copilot_sessions.user_id / organizer_email remains valid;
    this table stores additional CO_INTERVIEWER (or explicit OWNER) memberships.
    """
    id = fields.UUIDField(primary_key=True, default=uuid.uuid4)
    session = fields.ForeignKeyField(
        "models.CopilotSessionModel",
        related_name="participants",
        db_constraint=False,
        on_delete=fields.CASCADE,
        index=True,
    )
    user = fields.ForeignKeyField(
        "models.UserModel",
        related_name="interview_participations",
        db_constraint=False,
        on_delete=fields.CASCADE,
        index=True,
    )
    role = fields.CharField(max_length=32, default="CO_INTERVIEWER")
    status = fields.CharField(max_length=20, default="ACTIVE", index=True)
    invited_by = fields.UUIDField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    updated_at = fields.DatetimeField(auto_now=True)
    revoked_at = fields.DatetimeField(null=True)

    class Meta:
        table = "interview_participants"
        unique_together = (("session", "user"),)
        indexes = (("user_id", "status"), ("session_id", "status"))

    @classmethod
    def validate_role(cls, role: str) -> str:
        normalized = (role or "").strip().upper()
        if normalized not in VALID_PARTICIPANT_ROLES:
            raise ValueError(f"Invalid participant role '{role}'. Must be one of {VALID_PARTICIPANT_ROLES}.")
        return normalized

    @classmethod
    def validate_status(cls, status_val: str) -> str:
        normalized = (status_val or "").strip().upper()
        if normalized not in VALID_PARTICIPANT_STATUSES:
            raise ValueError(f"Invalid participant status '{status_val}'. Must be one of {VALID_PARTICIPANT_STATUSES}.")
        return normalized


@pre_delete(CopilotSessionModel)
async def _cascade_delete_session_participants(sender, instance, using_db) -> None:
    """Explicitly remove participant rows when a CopilotSessionModel is deleted."""
    await InterviewParticipantModel.filter(session_id=instance.session_id).using_db(using_db).delete()
