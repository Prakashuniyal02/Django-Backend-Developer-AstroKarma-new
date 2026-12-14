"""Session lifecycle, billing and edge-case tests.

Time is controlled with freezegun, so "2 minutes of billing" takes no real time.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from freezegun import freeze_time

from apps.accounts.models import User
from apps.consultations.models import Session, SessionBilling
from apps.wallets.models import Wallet, WalletTransaction

pytestmark = pytest.mark.django_db

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs row-level locks (SELECT ... FOR UPDATE); SQLite has none"
)

T0 = "2026-01-01 10:00:00"


def balance(user) -> Decimal:
    return Wallet.objects.get(user=user).balance


def start(client_for, user, session_id):
    return client_for(user).post(f"/api/sessions/{session_id}/start/")


def error_code(resp) -> str:
    return resp.json()["error"]["code"]


# --- 1. Insufficient balance -------------------------------------------------


def test_cannot_start_with_less_than_five_minutes_of_balance(make_user, provider, book_session, client_for):
    poor = make_user("poor", balance=249)  # 5 x 50 = 250 required
    session_id = book_session(poor, provider)

    resp = start(client_for, poor, session_id)

    assert resp.status_code == 400
    assert error_code(resp) == "insufficient_balance"
    assert Session.objects.get(pk=session_id).state == "accepted_by_provider"
    assert balance(poor) == Decimal("249")


def test_can_start_with_exactly_five_minutes_of_balance(make_user, provider, book_session, client_for):
    exact = make_user("exact", balance=250)
    session_id = book_session(exact, provider)

    assert start(client_for, exact, session_id).status_code == 200


# --- 2. Happy path -----------------------------------------------------------


def test_happy_path_bills_two_minutes_and_debits_correctly(
    make_user, provider, client_for, anon_client, post_webhook
):
    user = make_user("happy")
    # Recharge wallet through the mock gateway flow
    ref = client_for(user).post("/api/wallet/recharge/", {"amount": "1000"}, format="json").json()["reference"]
    post_webhook(anon_client, ref, "success")
    assert balance(user) == Decimal("1000")

    with freeze_time(T0) as clock:
        created = client_for(user).post("/api/sessions/", {"provider_id": provider.id}, format="json")
        assert created.status_code == 201
        assert created.json()["state"] == "assigned"
        assert Decimal(created.json()["per_minute_cost"]) == Decimal("50.00")
        sid = created.json()["id"]

        assert client_for(provider).post(f"/api/sessions/{sid}/accept/").json()["state"] == "accepted_by_provider"
        assert start(client_for, user, sid).json()["state"] == "in_progress"

        clock.tick(timedelta(seconds=60))
        r1 = client_for(user).post(f"/api/sessions/{sid}/bill/").json()
        assert (r1["charged_minutes"], Decimal(r1["charged_amount"])) == (1, Decimal("50"))

        clock.tick(timedelta(seconds=60))
        r2 = client_for(user).post(f"/api/sessions/{sid}/bill/").json()
        assert (r2["charged_minutes"], Decimal(r2["charged_amount"])) == (1, Decimal("50"))

        ended = client_for(user).post(f"/api/sessions/{sid}/end/")

    body = ended.json()
    assert ended.status_code == 200
    assert body["state"] == "completed"
    assert (body["ended_by"], body["end_reason"]) == ("user", "user_ended")
    assert body["billed_minutes"] == 2
    assert Decimal(body["total_billed"]) == Decimal("100")
    assert body["talk_seconds"] == 120
    assert balance(user) == Decimal("900")  # 1000 - 2 x 50
    debits = WalletTransaction.objects.filter(wallet__user=user, type="debit")
    assert debits.count() == 2
    assert SessionBilling.objects.filter(session_id=sid).count() == 2


def test_ending_mid_minute_bills_the_started_minute(make_user, provider, book_session, client_for):
    user = make_user("partial", balance=1000)
    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(seconds=90))  # 1.5 minutes -> 2 started minutes
        body = client_for(provider).post(f"/api/sessions/{sid}/end/").json()

    assert (body["ended_by"], body["end_reason"]) == ("provider", "provider_ended")
    assert body["billed_minutes"] == 2
    assert body["talk_seconds"] == 90
    assert balance(user) == Decimal("900")


def test_ending_immediately_bills_the_minimum_one_minute(make_user, provider, book_session, client_for):
    user = make_user("instant", balance=1000)
    sid = book_session(user, provider)
    with freeze_time(T0):
        start(client_for, user, sid)
        client_for(user).post(f"/api/sessions/{sid}/end/")
    assert balance(user) == Decimal("950")


# --- 3. Balance runs out -----------------------------------------------------


def test_session_auto_ends_when_wallet_cannot_cover_next_minute(make_user, provider, book_session, client_for):
    user = make_user("broke", balance=280)  # pays 5 minutes (250), 30 left < 50
    sid = book_session(user, provider)

    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(minutes=10))  # long after the money ran out
        result = client_for(user).post(f"/api/sessions/{sid}/bill/").json()

    assert result["state"] == "completed"
    assert result["ended_by"] == "system"
    assert result["end_reason"] == "insufficient_balance"
    assert result["billed_minutes"] == 5
    assert result["talk_seconds"] == 300  # actual paid talk time, not the 10 minutes on the clock
    assert result["charged_minutes"] == 5
    assert balance(user) == Decimal("30")  # never negative; unpaid remainder stays in the wallet


def test_spec_example_balance_40_cost_50_wallet_untouched(make_user, provider, client_for):
    """Wallet=40, cost=50: the next minute cannot be paid -> ended by system, wallet stays 40."""
    from django.utils import timezone

    from apps.consultations import services

    user = make_user("spec", balance=40)
    session = Session.objects.create(
        user=user, provider=provider, per_minute_cost=Decimal("50"), state="in_progress",
        started_at=timezone.now(),
    )
    result = services.bill_session(session.id, actor=None, now=session.started_at + timedelta(seconds=60))

    session.refresh_from_db()
    assert result.charged_minutes == 0
    assert (session.state, session.ended_by, session.end_reason) == ("completed", "system", "insufficient_balance")
    assert balance(user) == Decimal("40")


def test_billing_stops_exactly_when_balance_hits_zero(make_user, provider, book_session, client_for):
    user = make_user("zero", balance=250)
    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(minutes=5))
        result = client_for(user).post(f"/api/sessions/{sid}/bill/").json()

    assert result["state"] == "completed" and result["ended_by"] == "system"
    assert balance(user) == Decimal("0")


def test_user_ending_after_money_ran_out_is_recorded_as_system_end(make_user, provider, book_session, client_for):
    user = make_user("late", balance=280)
    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(minutes=8))
        body = client_for(user).post(f"/api/sessions/{sid}/end/").json()

    assert (body["ended_by"], body["end_reason"]) == ("system", "insufficient_balance")
    assert body["billed_minutes"] == 5
    assert balance(user) == Decimal("30")


# --- 4. Invalid state transitions -------------------------------------------


def test_cannot_end_a_session_that_has_not_started(make_user, provider, book_session, client_for):
    user = make_user("early", balance=1000)
    sid = book_session(user, provider)

    resp = client_for(user).post(f"/api/sessions/{sid}/end/")

    assert resp.status_code == 400
    assert error_code(resp) == "invalid_state_transition"
    message = resp.json()["error"]["message"]
    assert message == (
        "Cannot end a session that is 'accepted_by_provider'. "
        "Allowed next states from 'accepted_by_provider': cancelled, in_progress."
    )


@pytest.mark.parametrize("action", ["start", "end"])
def test_user_actions_on_an_unassigned_session_are_400(user, client_for, action):
    sid = client_for(user).post("/api/sessions/", {}, format="json").json()["id"]
    resp = client_for(user).post(f"/api/sessions/{sid}/{action}/")
    assert resp.status_code == 400
    assert error_code(resp) == "invalid_state_transition"


def test_provider_cannot_accept_twice(user, provider, book_session, client_for):
    sid = book_session(user, provider)  # already accepted once
    resp = client_for(provider).post(f"/api/sessions/{sid}/accept/")
    assert resp.status_code == 400
    assert error_code(resp) == "invalid_state_transition"


def test_cannot_start_before_provider_accepts(user, provider, client_for):
    sid = client_for(user).post("/api/sessions/", {"provider_id": provider.id}, format="json").json()["id"]
    resp = start(client_for, user, sid)
    assert resp.status_code == 400
    assert error_code(resp) == "invalid_state_transition"


def test_cannot_end_twice_or_restart_a_completed_session(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    with freeze_time(T0):
        start(client_for, user, sid)
        assert client_for(user).post(f"/api/sessions/{sid}/end/").status_code == 200
        assert client_for(user).post(f"/api/sessions/{sid}/end/").status_code == 400
        assert start(client_for, user, sid).status_code == 400
    assert balance(user) == Decimal("950")  # charged once


def test_cannot_cancel_an_in_progress_session(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    with freeze_time(T0):
        start(client_for, user, sid)
        assert client_for(user).post(f"/api/sessions/{sid}/cancel/").status_code == 400


def test_cancel_before_start_is_allowed_and_free(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    resp = client_for(user).post(f"/api/sessions/{sid}/cancel/")
    assert resp.status_code == 200
    assert resp.json()["state"] == "cancelled"
    assert balance(user) == Decimal("1000")


def test_provider_reject_returns_session_to_unassigned_and_it_can_be_reassigned(
    make_user, user, provider, client_for
):
    other = make_user("astro_carol", role=User.Role.PROVIDER, rate=Decimal("80"))
    sid = client_for(user).post("/api/sessions/", {"provider_id": provider.id}, format="json").json()["id"]

    rejected = client_for(provider).post(f"/api/sessions/{sid}/reject/").json()
    assert (rejected["state"], rejected["provider"], rejected["per_minute_cost"]) == ("unassigned", None, None)

    again = client_for(user).post(f"/api/sessions/{sid}/assign/", {"provider_id": other.id}, format="json").json()
    assert (again["state"], Decimal(again["per_minute_cost"])) == ("assigned", Decimal("80"))


# --- Roles & visibility ------------------------------------------------------


def test_only_the_assigned_provider_can_accept(make_user, user, provider, client_for):
    stranger = make_user("astro_x", role=User.Role.PROVIDER, rate=Decimal("10"))
    sid = client_for(user).post("/api/sessions/", {"provider_id": provider.id}, format="json").json()["id"]

    assert client_for(stranger).post(f"/api/sessions/{sid}/accept/").status_code == 404  # cannot even see it
    assert client_for(user).post(f"/api/sessions/{sid}/accept/").status_code == 403  # wrong role


def test_provider_cannot_book_and_user_cannot_accept(user, provider, client_for):
    assert client_for(provider).post("/api/sessions/", {}, format="json").status_code == 403
    sid = client_for(user).post("/api/sessions/", {"provider_id": provider.id}, format="json").json()["id"]
    assert client_for(user).post(f"/api/sessions/{sid}/accept/").status_code == 403


def test_only_the_booking_user_can_start(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    assert client_for(provider).post(f"/api/sessions/{sid}/start/").status_code == 403


def test_sessions_of_other_users_are_invisible(make_user, user, provider, client_for):
    sid = client_for(user).post("/api/sessions/", {"provider_id": provider.id}, format="json").json()["id"]
    outsider = make_user("mallory", balance=1000)
    assert client_for(outsider).get(f"/api/sessions/{sid}/").status_code == 404
    assert client_for(outsider).get("/api/sessions/").json()["count"] == 0
    assert client_for(user).get("/api/sessions/").json()["count"] == 1


def test_assigning_to_a_non_provider_is_404(make_user, user, client_for):
    other_user = make_user("not_a_provider")
    resp = client_for(user).post("/api/sessions/", {"provider_id": other_user.id}, format="json")
    assert resp.status_code == 404


# --- One active session per user --------------------------------------------


def test_user_cannot_have_two_in_progress_sessions(user, provider, book_session, client_for):
    first = book_session(user, provider)
    second = book_session(user, provider)
    with freeze_time(T0):
        assert start(client_for, user, first).status_code == 200
        resp = start(client_for, user, second)

    assert resp.status_code == 400
    assert error_code(resp) == "active_session_exists"
    assert Session.objects.get(pk=second).state == "accepted_by_provider"


def test_db_constraint_enforces_single_active_session(user, provider):
    from django.db import IntegrityError, transaction

    Session.objects.create(user=user, provider=provider, state="in_progress", per_minute_cost=50)
    with pytest.raises(IntegrityError), transaction.atomic():
        Session.objects.create(user=user, provider=provider, state="in_progress", per_minute_cost=50)


# --- Cost is frozen ----------------------------------------------------------


def test_per_minute_cost_does_not_change_after_the_provider_changes_rate(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        User.objects.filter(pk=provider.pk).update(per_minute_rate=Decimal("500"))  # provider raises price
        clock.tick(timedelta(minutes=2))
        client_for(user).post(f"/api/sessions/{sid}/bill/")
        body = client_for(user).post(f"/api/sessions/{sid}/end/").json()

    assert Decimal(body["per_minute_cost"]) == Decimal("50")
    assert Decimal(body["total_billed"]) == Decimal("100")
    assert balance(user) == Decimal("900")


# --- 6. Duplicate billing ----------------------------------------------------


def test_billing_twice_for_the_same_minute_charges_once(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(seconds=60))
        first = client_for(user).post(f"/api/sessions/{sid}/bill/").json()
        second = client_for(user).post(f"/api/sessions/{sid}/bill/").json()
        third = client_for(provider).post(f"/api/sessions/{sid}/bill/").json()

    assert first["charged_minutes"] == 1
    assert second["charged_minutes"] == 0 and third["charged_minutes"] == 0
    assert balance(user) == Decimal("950")
    assert SessionBilling.objects.filter(session_id=sid).count() == 1
    assert WalletTransaction.objects.filter(wallet__user=user, type="debit").count() == 1


def test_billing_before_a_full_minute_has_elapsed_charges_nothing(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(seconds=59))
        result = client_for(user).post(f"/api/sessions/{sid}/bill/").json()
    assert result["charged_minutes"] == 0
    assert balance(user) == Decimal("1000")


def test_billing_catches_up_on_missed_minutes_without_double_charging(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(minutes=3))  # nobody billed for 3 minutes
        a = client_for(user).post(f"/api/sessions/{sid}/bill/").json()
        b = client_for(user).post(f"/api/sessions/{sid}/bill/").json()
    assert (a["charged_minutes"], b["charged_minutes"]) == (3, 0)
    assert balance(user) == Decimal("850")


def test_billing_a_session_that_is_not_in_progress_is_a_noop(user, provider, book_session, client_for):
    sid = book_session(user, provider)
    resp = client_for(user).post(f"/api/sessions/{sid}/bill/")
    assert resp.status_code == 200 and resp.json()["charged_minutes"] == 0
    assert balance(user) == Decimal("1000")


def test_management_command_bills_all_active_sessions(user, provider, book_session, client_for):
    from django.core.management import call_command

    sid = book_session(user, provider)
    with freeze_time(T0) as clock:
        start(client_for, user, sid)
        clock.tick(timedelta(minutes=2))
        call_command("bill_active_sessions")
        call_command("bill_active_sessions")  # idempotent
    assert balance(user) == Decimal("900")


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_concurrent_billing_calls_charge_each_minute_once(make_user, provider):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connection
    from django.utils import timezone

    from apps.consultations import services

    user = make_user("race", balance=1000)
    start_at = timezone.now()
    session = Session.objects.create(
        user=user, provider=provider, state="in_progress", per_minute_cost=Decimal("50"), started_at=start_at
    )
    barrier = threading.Barrier(8)

    def worker(_):
        try:
            barrier.wait()
            return services.bill_session(session.id, None, now=start_at + timedelta(minutes=2)).charged_minutes
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        charged = list(pool.map(worker, range(8)))

    assert sum(charged) == 2
    assert balance(user) == Decimal("900")
    assert SessionBilling.objects.filter(session=session).count() == 2
    assert WalletTransaction.objects.filter(wallet__user=user, type="debit").count() == 2
