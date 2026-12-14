import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.wallets.models import Wallet

pytestmark = pytest.mark.django_db


def test_register_user_creates_wallet_and_returns_a_working_token():
    client = APIClient()
    resp = client.post("/api/auth/register/", {"username": "asha", "password": "S3cure-pass!"}, format="json")
    assert resp.status_code == 201
    assert resp.json()["user"]["role"] == "USER"
    assert Wallet.objects.filter(user__username="asha").exists()

    client.credentials(HTTP_AUTHORIZATION=f"Token {resp.json()['token']}")
    assert client.get("/api/wallet/").status_code == 200


def test_token_login_endpoint():
    APIClient().post("/api/auth/register/", {"username": "ravi", "password": "S3cure-pass!"}, format="json")
    resp = APIClient().post("/api/auth/token/", {"username": "ravi", "password": "S3cure-pass!"}, format="json")
    assert resp.status_code == 200 and "token" in resp.json()


def test_provider_must_have_a_rate():
    resp = APIClient().post(
        "/api/auth/register/", {"username": "p1", "password": "S3cure-pass!", "role": "PROVIDER"}, format="json"
    )
    assert resp.status_code == 400


def test_provider_registration_and_listing():
    client = APIClient()
    resp = client.post(
        "/api/auth/register/",
        {"username": "p2", "password": "S3cure-pass!", "role": "PROVIDER", "per_minute_rate": "75"},
        format="json",
    )
    assert resp.status_code == 201
    user = User.objects.get(username="p2")
    client.credentials(HTTP_AUTHORIZATION=f"Token {resp.json()['token']}")
    providers = client.get("/api/auth/providers/").json()["results"]
    assert [p["id"] for p in providers] == [user.id]


def test_duplicate_username_rejected():
    payload = {"username": "same", "password": "S3cure-pass!"}
    assert APIClient().post("/api/auth/register/", payload, format="json").status_code == 201
    assert APIClient().post("/api/auth/register/", payload, format="json").status_code == 400


def test_unauthenticated_requests_are_rejected():
    assert APIClient().get("/api/sessions/").status_code == 401
