import hashlib
import hmac

from django.conf import settings
from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import NotAllowed

from . import services
from .models import WalletTransaction
from .serializers import (
    RechargeCreateSerializer,
    RechargeSerializer,
    RechargeWebhookSerializer,
    WalletSerializer,
    WalletTransactionSerializer,
)

SIGNATURE_HEADER = "X-Webhook-Signature"


def sign_payload(body: bytes) -> str:
    """HMAC-SHA256 of the raw request body with the shared webhook secret."""
    return hmac.new(settings.WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


class WalletView(APIView):
    def get(self, request):
        wallet = services.ensure_wallet(request.user)
        return Response(WalletSerializer(wallet).data)


class WalletTransactionListView(generics.ListAPIView):
    serializer_class = WalletTransactionSerializer

    def get_queryset(self):
        return WalletTransaction.objects.filter(wallet__user=self.request.user)


class RechargeView(APIView):
    """POST: start a (mock) recharge. Returns a `pending` record with a reference
    that the mock gateway later reports back through the webhook."""

    def post(self, request):
        serializer = RechargeCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        recharge = services.initiate_recharge(request.user, serializer.validated_data["amount"])
        return Response(RechargeSerializer(recharge).data, status=status.HTTP_201_CREATED)


class RechargeWebhookView(APIView):
    """Mock gateway callback. Authenticated by an HMAC signature, not by a token.
    Idempotent: replaying a successful callback never credits the wallet twice."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def post(self, request):
        provided = request.headers.get(SIGNATURE_HEADER, "")
        if not hmac.compare_digest(provided, sign_payload(request.body)):
            raise NotAllowed("Invalid webhook signature.")

        serializer = RechargeWebhookSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        recharge, applied = services.complete_recharge(
            serializer.validated_data["reference"], serializer.validated_data["status"]
        )
        return Response({**RechargeSerializer(recharge).data, "duplicate": not applied})
