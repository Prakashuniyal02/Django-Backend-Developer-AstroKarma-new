"""Session lifecycle + per-minute billing.

Billing model (prepaid wallet, minute billed when the minute is completed):

* Minute N is charged once the session has been running for N full minutes.
* After charging, if the wallet cannot pay for the *next* minute, the system
  ends the session at that minute boundary (ended_by=system,
  end_reason=insufficient_balance). The wallet is never touched for a minute
  it cannot fully cover, so it can never go negative.
* When the user/provider ends a session, completed minutes are billed and the
  started-but-unfinished minute is billed too (per-started-minute, min 1).
* Idempotency: `Session.billed_minutes` is the high-water mark, the ledger
  reference `session:<id>:minute:<n>` is unique, and
  UNIQUE(session, minute_number) backs both up at the DB level.

Locking: every mutating operation takes the session row lock first, then the
wallet row lock (always in that order, so no deadlocks).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.common.exceptions import (
    ActiveSessionExists,
    DomainError,
    InsufficientBalance,
    NotAllowed,
    NotFound,
)
from apps.wallets import services as wallet_services
from apps.wallets.models import Wallet

from .models import Session, SessionBilling
from .state_machine import ensure_transition

S = Session.State


@dataclass(frozen=True)
class BillingResult:
    session: Session
    charged_minutes: int
    charged_amount: Decimal


# --- helpers -----------------------------------------------------------------


def _get_locked(session_id: int, actor: User | None = None) -> Session:
    """Lock the session row. Non-participants get a 404 (existence is not leaked)."""
    session = Session.objects.select_for_update(of=("self",)).filter(pk=session_id).first()
    if session is None or (actor is not None and actor.id not in (session.user_id, session.provider_id)):
        raise NotFound("Session not found.")
    return session


def _require_owner(session: Session, actor: User) -> None:
    if actor.id != session.user_id:
        raise NotAllowed("Only the user who booked the session can do this.")


def _require_assigned_provider(session: Session, actor: User) -> None:
    if session.provider_id is None or actor.id != session.provider_id:
        raise NotAllowed("Only the assigned provider can do this.")


def _elapsed_seconds(session: Session, now: datetime) -> int:
    return max(0, int((now - session.started_at).total_seconds()))


def _minute_reference(session_id: int, minute: int) -> str:
    return f"session:{session_id}:minute:{minute}"


def _finish(session: Session, *, ended_by: str, reason: str, ended_at: datetime, talk_seconds: int) -> None:
    session.state = S.COMPLETED
    session.ended_by = ended_by
    session.end_reason = reason
    session.ended_at = ended_at
    session.talk_seconds = talk_seconds
    session.save()


def _charge_up_to(session: Session, wallet: Wallet, target_minutes: int) -> int:
    """Charge minutes (billed_minutes+1 .. target_minutes) while the wallet can
    pay for them. Returns the number of minutes actually charged."""
    cost = session.per_minute_cost
    charged = 0
    while session.billed_minutes < target_minutes and wallet.balance >= cost:
        minute = session.billed_minutes + 1
        wallet_services.debit(
            wallet,
            cost,
            reference=_minute_reference(session.id, minute),
            description=f"Session #{session.id} minute {minute}",
        )
        SessionBilling.objects.get_or_create(session=session, minute_number=minute, defaults={"amount": cost})
        session.billed_minutes = minute
        session.total_billed += cost
        charged += 1
    if charged:
        session.save(update_fields=["billed_minutes", "total_billed"])
    return charged


def _end_by_system(session: Session, now: datetime) -> None:
    """Wallet cannot pay for the next minute: stop at the last fully paid minute."""
    paid_seconds = session.billed_minutes * 60
    ended_at = min(now, session.started_at + timedelta(seconds=paid_seconds))
    _finish(
        session,
        ended_by=Session.EndedBy.SYSTEM,
        reason=Session.EndReason.INSUFFICIENT_BALANCE,
        ended_at=ended_at,
        talk_seconds=paid_seconds,
    )


# --- lifecycle transitions ---------------------------------------------------


@transaction.atomic
def create_session(user: User, provider_id: int | None = None) -> Session:
    session = Session.objects.create(user=user)
    if provider_id is not None:
        return assign_session(session.id, user, provider_id)
    return session


@transaction.atomic
def assign_session(session_id: int, actor: User, provider_id: int) -> Session:
    session = _get_locked(session_id, actor)
    _require_owner(session, actor)
    ensure_transition(session.state, S.ASSIGNED, action="assign")

    provider = User.objects.filter(pk=provider_id, role=User.Role.PROVIDER).first()
    if provider is None:
        raise NotFound("Provider not found.")

    session.provider = provider
    session.per_minute_cost = provider.per_minute_rate  # frozen snapshot
    session.state = S.ASSIGNED
    session.save()
    return session


@transaction.atomic
def accept_session(session_id: int, actor: User) -> Session:
    session = _get_locked(session_id, actor)
    _require_assigned_provider(session, actor)
    ensure_transition(session.state, S.ACCEPTED_BY_PROVIDER, action="accept")
    session.state = S.ACCEPTED_BY_PROVIDER
    session.save(update_fields=["state"])
    return session


@transaction.atomic
def reject_session(session_id: int, actor: User) -> Session:
    """Provider declines: the session goes back to `unassigned` so it can be re-assigned."""
    session = _get_locked(session_id, actor)
    _require_assigned_provider(session, actor)
    ensure_transition(session.state, S.UNASSIGNED, action="reject")
    session.provider = None
    session.per_minute_cost = None
    session.state = S.UNASSIGNED
    session.save(update_fields=["provider", "per_minute_cost", "state"])
    return session


@transaction.atomic
def start_session(session_id: int, actor: User, now: datetime | None = None) -> Session:
    now = now or timezone.now()
    session = _get_locked(session_id, actor)
    _require_owner(session, actor)
    ensure_transition(session.state, S.IN_PROGRESS, action="start")

    # Locking the wallet also serialises concurrent start attempts by the same user.
    wallet = wallet_services.lock_wallet(session.user_id)

    if Session.objects.filter(user_id=session.user_id, state=S.IN_PROGRESS).exists():
        raise ActiveSessionExists("You already have a session in progress.")

    required = session.per_minute_cost * settings.MIN_BALANCE_MINUTES
    if wallet.balance < required:
        raise InsufficientBalance(
            f"Insufficient balance: at least ₹{required} "
            f"({settings.MIN_BALANCE_MINUTES} minutes x ₹{session.per_minute_cost}) is required "
            f"to start; current balance is ₹{wallet.balance}."
        )

    session.state = S.IN_PROGRESS
    session.started_at = now
    try:
        with transaction.atomic():  # savepoint, so the outer transaction survives an IntegrityError
            session.save(update_fields=["state", "started_at"])
    except IntegrityError:
        raise ActiveSessionExists("You already have a session in progress.") from None
    return session


@transaction.atomic
def cancel_session(session_id: int, actor: User) -> Session:
    session = _get_locked(session_id, actor)
    ensure_transition(session.state, S.CANCELLED, action="cancel")
    session.state = S.CANCELLED
    session.ended_by = Session.EndedBy.USER if actor.id == session.user_id else Session.EndedBy.PROVIDER
    session.end_reason = Session.EndReason.CANCELLED
    session.ended_at = timezone.now()
    session.save()
    return session


# --- billing -----------------------------------------------------------------


@transaction.atomic
def bill_session(session_id: int, actor: User | None = None, now: datetime | None = None) -> BillingResult:
    """Charge every completed, not-yet-billed minute. Safe to call repeatedly and
    concurrently; calling it twice for the same minute never charges twice.
    `actor=None` is used by the system/cron trigger."""
    now = now or timezone.now()
    session = _get_locked(session_id, actor)
    if session.state != S.IN_PROGRESS:
        return BillingResult(session, 0, Decimal("0"))

    wallet = wallet_services.lock_wallet(session.user_id)
    completed_minutes = _elapsed_seconds(session, now) // 60
    charged = _charge_up_to(session, wallet, completed_minutes)

    if wallet.balance < session.per_minute_cost:  # cannot pay for the next minute
        _end_by_system(session, now)

    return BillingResult(session, charged, session.per_minute_cost * charged)


@transaction.atomic
def end_session(session_id: int, actor: User, now: datetime | None = None) -> Session:
    now = now or timezone.now()
    session = _get_locked(session_id, actor)
    ensure_transition(session.state, S.COMPLETED, action="end")

    wallet = wallet_services.lock_wallet(session.user_id)
    elapsed = _elapsed_seconds(session, now)
    _charge_up_to(session, wallet, elapsed // 60)

    if wallet.balance < session.per_minute_cost:
        # The wallet could not even cover the minute that is currently running.
        _end_by_system(session, now)
        return session

    # Bill the started-but-unfinished minute (and at least one minute overall).
    if elapsed > session.billed_minutes * 60 or session.billed_minutes == 0:
        _charge_up_to(session, wallet, session.billed_minutes + 1)

    by_user = actor.id == session.user_id
    _finish(
        session,
        ended_by=Session.EndedBy.USER if by_user else Session.EndedBy.PROVIDER,
        reason=Session.EndReason.USER_ENDED if by_user else Session.EndReason.PROVIDER_ENDED,
        ended_at=now,
        talk_seconds=elapsed,
    )
    return session


def bill_all_active_sessions(now: datetime | None = None) -> int:
    """Periodic trigger (cron / management command). Returns the number of sessions processed."""
    ids = list(Session.objects.filter(state=S.IN_PROGRESS).values_list("id", flat=True))
    for session_id in ids:
        try:
            bill_session(session_id, actor=None, now=now)
        except DomainError:
            continue  # session vanished/changed state meanwhile; next tick will sort it out
    return len(ids)
