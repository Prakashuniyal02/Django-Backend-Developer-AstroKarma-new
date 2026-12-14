"""Wallet business logic. All balance changes go through `_apply`.

Concurrency model: callers lock the wallet row (`lock_wallet`) inside a
transaction before calling `credit`/`debit`. The ledger `reference` is unique,
so even a buggy caller cannot apply the same event twice.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.common.exceptions import Conflict, DomainError, InsufficientBalance, NotFound

from .models import Recharge, Wallet, WalletTransaction


def ensure_wallet(user) -> Wallet:
    wallet, _ = Wallet.objects.get_or_create(user=user)
    return wallet


def lock_wallet(user_id: int) -> Wallet:
    """SELECT ... FOR UPDATE on the user's wallet. Must run inside a transaction."""
    wallet = Wallet.objects.select_for_update().filter(user_id=user_id).first()
    if wallet is None:
        raise NotFound("Wallet not found.")
    return wallet


def _apply(wallet: Wallet, kind: str, amount: Decimal, reference: str, description: str):
    """Returns (transaction, created). `created=False` means the reference was
    already applied and nothing changed (idempotent replay)."""
    existing = WalletTransaction.objects.filter(reference=reference).first()
    if existing is not None:
        return existing, False

    if amount <= 0:
        raise DomainError("Amount must be positive.")

    if kind == WalletTransaction.Type.DEBIT:
        if wallet.balance < amount:
            raise InsufficientBalance("Insufficient wallet balance.")
        wallet.balance -= amount
    else:
        wallet.balance += amount
    wallet.save(update_fields=["balance", "updated_at"])

    txn = WalletTransaction.objects.create(
        wallet=wallet,
        type=kind,
        amount=amount,
        balance_after=wallet.balance,
        reference=reference,
        description=description,
    )
    return txn, True


def credit(wallet: Wallet, amount: Decimal, *, reference: str, description: str = ""):
    return _apply(wallet, WalletTransaction.Type.CREDIT, amount, reference, description)


def debit(wallet: Wallet, amount: Decimal, *, reference: str, description: str = ""):
    return _apply(wallet, WalletTransaction.Type.DEBIT, amount, reference, description)


# --- Mock recharge flow ------------------------------------------------------


def initiate_recharge(user, amount: Decimal) -> Recharge:
    return Recharge.objects.create(user=user, amount=amount, reference=f"rch_{uuid.uuid4().hex}")


@transaction.atomic
def complete_recharge(reference: str, new_status: str) -> tuple[Recharge, bool]:
    """Apply a (mock) payment-gateway callback. Safe to call any number of times.

    Returns (recharge, applied). `applied` is False for an exact duplicate
    callback, in which case the wallet is NOT credited again.
    """
    recharge = Recharge.objects.select_for_update().filter(reference=reference).first()
    if recharge is None:
        raise NotFound("Unknown recharge reference.")

    if recharge.status != Recharge.Status.PENDING:
        if recharge.status == new_status:
            return recharge, False
        raise Conflict(f"Recharge is already '{recharge.status}'; cannot change it to '{new_status}'.")

    recharge.status = new_status
    recharge.completed_at = timezone.now()
    recharge.save(update_fields=["status", "completed_at"])

    if new_status == Recharge.Status.SUCCESS:
        wallet = lock_wallet(recharge.user_id)
        credit(
            wallet,
            recharge.amount,
            reference=f"recharge:{recharge.reference}",
            description="Wallet recharge",
        )
    return recharge, True
