from django.conf import settings
from rest_framework import serializers

from .models import Recharge, Wallet, WalletTransaction


class WalletSerializer(serializers.ModelSerializer):
    currency = serializers.CharField(default="INR", read_only=True)

    class Meta:
        model = Wallet
        fields = ["balance", "currency"]


class WalletTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = WalletTransaction
        fields = ["id", "type", "amount", "balance_after", "reference", "description", "created_at"]


class RechargeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Recharge
        fields = ["reference", "amount", "status", "created_at", "completed_at"]


class RechargeCreateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)

    def validate_amount(self, value):
        if not (settings.RECHARGE_MIN_AMOUNT <= value <= settings.RECHARGE_MAX_AMOUNT):
            raise serializers.ValidationError(
                f"Amount must be between {settings.RECHARGE_MIN_AMOUNT} and {settings.RECHARGE_MAX_AMOUNT}."
            )
        return value


class RechargeWebhookSerializer(serializers.Serializer):
    reference = serializers.CharField(max_length=64)
    status = serializers.ChoiceField(choices=[Recharge.Status.SUCCESS, Recharge.Status.FAILED])
