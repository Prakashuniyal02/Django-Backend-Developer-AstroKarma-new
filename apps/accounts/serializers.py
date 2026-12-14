from decimal import Decimal

from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from .models import User


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    role = serializers.ChoiceField(choices=User.Role.choices, default=User.Role.USER)
    per_minute_rate = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, min_value=Decimal("0.01")
    )

    def validate_username(self, value):
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("A user with that username already exists.")
        return value

    def validate_password(self, value):
        validate_password(value)
        return value

    def validate(self, attrs):
        if attrs["role"] == User.Role.PROVIDER and "per_minute_rate" not in attrs:
            raise serializers.ValidationError(
                {"per_minute_rate": "Providers must set a per-minute rate."}
            )
        if attrs["role"] == User.Role.USER and "per_minute_rate" in attrs:
            raise serializers.ValidationError(
                {"per_minute_rate": "Only providers have a per-minute rate."}
            )
        return attrs


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "role", "per_minute_rate"]
