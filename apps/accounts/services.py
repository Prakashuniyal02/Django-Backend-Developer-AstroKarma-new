from decimal import Decimal

from django.db import transaction

from apps.wallets.services import ensure_wallet

from .models import User


@transaction.atomic
def register_user(
    *,
    username: str,
    password: str,
    role: str = User.Role.USER,
    per_minute_rate: Decimal | None = None,
) -> User:
    """Create a user together with their (empty) wallet in one transaction."""
    user = User.objects.create_user(
        username=username,
        password=password,
        role=role,
        per_minute_rate=per_minute_rate if role == User.Role.PROVIDER else None,
    )
    ensure_wallet(user)
    return user
