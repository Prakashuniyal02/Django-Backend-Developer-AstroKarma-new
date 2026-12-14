from django.conf import settings
from django.db import models
from django.db.models import Q


class Session(models.Model):
    class State(models.TextChoices):
        UNASSIGNED = "unassigned"
        ASSIGNED = "assigned"
        ACCEPTED_BY_PROVIDER = "accepted_by_provider"
        IN_PROGRESS = "in_progress"
        COMPLETED = "completed"
        CANCELLED = "cancelled"

    class EndedBy(models.TextChoices):
        USER = "user"
        PROVIDER = "provider"
        SYSTEM = "system"

    class EndReason(models.TextChoices):
        USER_ENDED = "user_ended"
        PROVIDER_ENDED = "provider_ended"
        INSUFFICIENT_BALANCE = "insufficient_balance"
        CANCELLED = "cancelled"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="sessions_as_user")
    provider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="sessions_as_provider",
    )
    state = models.CharField(max_length=32, choices=State.choices, default=State.UNASSIGNED, db_index=True)

    # Snapshot of the provider's rate taken at assignment; never changes afterwards.
    per_minute_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.CharField(max_length=10, choices=EndedBy.choices, blank=True)
    end_reason = models.CharField(max_length=32, choices=EndReason.choices, blank=True)

    # Billing bookkeeping: how many minutes were charged, and how much in total.
    billed_minutes = models.PositiveIntegerField(default=0)
    total_billed = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Persisted actual talk time (== billed_minutes * 60 for system-ended sessions).
    talk_seconds = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-id"]
        constraints = [
            # A user can have at most one in_progress session. Enforced by the DB.
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(state="in_progress"),
                name="one_active_session_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"Session<{self.pk}> {self.state}"


class SessionBilling(models.Model):
    """One row per billed minute. UNIQUE(session, minute_number) makes it
    impossible to charge the same minute twice."""

    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name="billings")
    minute_number = models.PositiveIntegerField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["minute_number"]
        constraints = [
            models.UniqueConstraint(fields=["session", "minute_number"], name="unique_billing_minute_per_session"),
        ]
