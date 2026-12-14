import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction

from apps.common.exceptions import InsufficientBalance
from apps.wallets import services
from apps.wallets.models import Recharge, Wallet, WalletTransaction

pytestmark = pytest.mark.django_db

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs row-level locks (SELECT ... FOR UPDATE); SQLite has none"
)


def test_new_user_has_zero_wallet(make_user, client_for):
    user = make_user("zero")
    resp = client_for(user).get("/api/wallet/")
    assert resp.status_code == 200
    assert Decimal(resp.json()["balance"]) == 0


def test_wallet_requires_authentication(anon_client):
    assert anon_client.get("/api/wallet/").status_code == 401


def test_recharge_starts_pending_and_does_not_credit_yet(make_user, client_for):
    user = make_user("r1")
    resp = client_for(user).post("/api/wallet/recharge/", {"amount": "500"}, format="json")
    assert resp.status_code == 201
    assert resp.json()["status"] == "pending"
    assert Decimal(client_for(user).get("/api/wallet/").json()["balance"]) == 0


@pytest.mark.parametrize("amount", ["0", "-5", "abc", "100001"])
def test_recharge_rejects_invalid_amounts(make_user, client_for, amount):
    resp = client_for(make_user("r2")).post("/api/wallet/recharge/", {"amount": amount}, format="json")
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "validation_error"


def test_successful_callback_credits_wallet(make_user, client_for, anon_client, post_webhook):
    user = make_user("r3")
    ref = client_for(user).post("/api/wallet/recharge/", {"amount": "500"}, format="json").json()["reference"]

    resp = post_webhook(anon_client, ref, "success")

    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    assert Decimal(client_for(user).get("/api/wallet/").json()["balance"]) == Decimal("500")
    ledger = WalletTransaction.objects.get(wallet__user=user)
    assert (ledger.type, ledger.amount, ledger.balance_after) == ("credit", Decimal("500"), Decimal("500"))


def test_duplicate_success_callback_credits_only_once(make_user, client_for, anon_client, post_webhook):
    """Required scenario 5: the same successful callback processed twice."""
    user = make_user("dup")
    ref = client_for(user).post("/api/wallet/recharge/", {"amount": "500"}, format="json").json()["reference"]

    first = post_webhook(anon_client, ref, "success")
    second = post_webhook(anon_client, ref, "success")

    assert first.status_code == second.status_code == 200
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    assert Wallet.objects.get(user=user).balance == Decimal("500")  # NOT 1000
    assert WalletTransaction.objects.filter(wallet__user=user).count() == 1


def test_failed_callback_does_not_credit(make_user, client_for, anon_client, post_webhook):
    user = make_user("fail")
    ref = client_for(user).post("/api/wallet/recharge/", {"amount": "500"}, format="json").json()["reference"]

    assert post_webhook(anon_client, ref, "failed").status_code == 200

    assert Recharge.objects.get(reference=ref).status == "failed"
    assert Wallet.objects.get(user=user).balance == 0


def test_conflicting_callback_after_final_state_is_rejected(make_user, client_for, anon_client, post_webhook):
    user = make_user("conflict")
    ref = client_for(user).post("/api/wallet/recharge/", {"amount": "500"}, format="json").json()["reference"]
    post_webhook(anon_client, ref, "success")

    resp = post_webhook(anon_client, ref, "failed")

    assert resp.status_code == 409
    assert Wallet.objects.get(user=user).balance == Decimal("500")


def test_callback_with_bad_signature_is_rejected(make_user, client_for, anon_client, post_webhook):
    user = make_user("sig")
    ref = client_for(user).post("/api/wallet/recharge/", {"amount": "500"}, format="json").json()["reference"]

    resp = post_webhook(anon_client, ref, "success", signature="deadbeef")

    assert resp.status_code == 403
    assert Wallet.objects.get(user=user).balance == 0


def test_callback_for_unknown_reference_is_404(anon_client, post_webhook):
    assert post_webhook(anon_client, "rch_unknown").status_code == 404


def test_debit_cannot_make_balance_negative(make_user):
    user = make_user("neg", balance=40)
    with transaction.atomic():
        wallet = services.lock_wallet(user.id)
        with pytest.raises(InsufficientBalance):
            services.debit(wallet, Decimal("50"), reference="x:1")
    assert Wallet.objects.get(user=user).balance == Decimal("40")


def test_database_constraint_rejects_negative_balance(make_user):
    user = make_user("db")
    with pytest.raises(IntegrityError), transaction.atomic():
        Wallet.objects.filter(user=user).update(balance=Decimal("-1"))


def test_ledger_reference_makes_credit_idempotent(make_user):
    user = make_user("idem")
    with transaction.atomic():
        wallet = services.lock_wallet(user.id)
        _, created_1 = services.credit(wallet, Decimal("10"), reference="evt:1")
        _, created_2 = services.credit(wallet, Decimal("10"), reference="evt:1")
    assert (created_1, created_2) == (True, False)
    assert Wallet.objects.get(user=user).balance == Decimal("10")


@requires_postgres
@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_callbacks_credit_once(make_user):
    user = make_user("race")
    recharge = services.initiate_recharge(user, Decimal("300"))
    barrier = threading.Barrier(6)

    def worker():
        try:
            barrier.wait()
            return services.complete_recharge(recharge.reference, "success")[1]
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        applied = list(pool.map(lambda _: worker(), range(6)))

    assert applied.count(True) == 1
    assert Wallet.objects.get(user=user).balance == Decimal("300")
    assert WalletTransaction.objects.filter(wallet__user=user).count() == 1
