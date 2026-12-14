from rest_framework import serializers

from .models import Session


class SessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Session
        fields = [
            "id",
            "user",
            "provider",
            "state",
            "per_minute_cost",
            "created_at",
            "started_at",
            "ended_at",
            "ended_by",
            "end_reason",
            "billed_minutes",
            "total_billed",
            "talk_seconds",
        ]
        read_only_fields = fields


class SessionCreateSerializer(serializers.Serializer):
    provider_id = serializers.IntegerField(required=False, min_value=1)


class AssignSerializer(serializers.Serializer):
    provider_id = serializers.IntegerField(min_value=1)
