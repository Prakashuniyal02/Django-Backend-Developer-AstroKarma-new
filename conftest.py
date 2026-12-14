import json
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.accounts.services import register_user
from apps.wallets import services as wallet_services
from apps.wallets.views import SIGNATURE_HEADER, sign_payload


@pytest.fixture
def make_user(db):
    def _make(username="alice", balance=0, role=User.Role.USER, rate=None):
        if role == User.Role.PROVIDER and rate is None:
            rate = Decimal("50")
        user = register_user(username=username, password="S3cure-pass!", role=role, per_minute_rate=rate)
        if balance:
            fund(user, balance)
        return user

    return _make


def fund(user, amount):
    """Put money in a wallet through the real (idempotent) ledger path."""
    from django.db import transaction

    with transaction.atomic():
        wallet = wallet_services.lock_wallet(user.id)
        wallet_services.credit(wallet, Decimal(amount), reference=f"test-fund:{user.id}:{Decimal(amount)}:{wallet.balance}")


@pytest.fixture
def client_for():
    def _client(user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    return _client


@pytest.fixture
def anon_client():
    return APIClient()


@pytest.fixture
def user(make_user):
    return make_user("alice", balance=1000)


@pytest.fixture
def provider(make_user):
    return make_user("astro_bob", role=User.Role.PROVIDER, rate=Decimal("50"))


@pytest.fixture
def post_webhook():
    """Send a correctly signed mock-gateway callback."""

    def _post(client, reference, status="success", signature=None):
        body = json.dumps({"reference": reference, "status": status}).encode()
        return client.post(
            "/api/wallet/recharge/webhook/",
            data=body,
            content_type="application/json",
            headers={SIGNATURE_HEADER: signature if signature is not None else sign_payload(body)},
        )

    return _post


@pytest.fixture
def book_session(client_for):
    """Create a session for `user` with `provider` and have the provider accept it."""

    def _book(user, provider):
        resp = client_for(user).post("/api/sessions/", {"provider_id": provider.id}, format="json")
        assert resp.status_code == 201, resp.json()
        session_id = resp.json()["id"]
        accepted = client_for(provider).post(f"/api/sessions/{session_id}/accept/")
        assert accepted.status_code == 200, accepted.json()
        return session_id

    return _book
