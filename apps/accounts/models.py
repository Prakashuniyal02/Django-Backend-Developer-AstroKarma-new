from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q


class User(AbstractUser):
    class Role(models.TextChoices):
        USER = "USER", "User"
        PROVIDER = "PROVIDER", "Provider"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.USER)
    # Only meaningful for providers: the price they charge per minute (INR).
    per_minute_rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(role="USER") | Q(per_minute_rate__gt=0),
                name="provider_requires_positive_rate",
            ),
        ]

    @property
    def is_provider(self) -> bool:
        return self.role == self.Role.PROVIDER
