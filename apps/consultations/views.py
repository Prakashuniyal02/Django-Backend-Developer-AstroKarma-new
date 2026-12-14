from django.db.models import Q
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.models import User
from apps.common.exceptions import NotAllowed

from . import services
from .models import Session
from .serializers import AssignSerializer, SessionCreateSerializer, SessionSerializer


def _require_role(user: User, role: str) -> None:
    if user.role != role:
        raise NotAllowed(f"This action requires the {role} role.")


class SessionViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Views are intentionally thin: role checks here, everything else in services."""

    serializer_class = SessionSerializer

    def get_queryset(self):
        user = self.request.user
        return Session.objects.filter(Q(user=user) | Q(provider=user))

    def _ok(self, session: Session, status_code=status.HTTP_200_OK, **extra):
        return Response({**SessionSerializer(session).data, **extra}, status=status_code)

    def create(self, request):
        _require_role(request.user, User.Role.USER)
        serializer = SessionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        session = services.create_session(request.user, serializer.validated_data.get("provider_id"))
        return self._ok(session, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        _require_role(request.user, User.Role.USER)
        serializer = AssignSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self._ok(services.assign_session(pk, request.user, serializer.validated_data["provider_id"]))

    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        _require_role(request.user, User.Role.PROVIDER)
        return self._ok(services.accept_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        _require_role(request.user, User.Role.PROVIDER)
        return self._ok(services.reject_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        _require_role(request.user, User.Role.USER)
        return self._ok(services.start_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def end(self, request, pk=None):
        return self._ok(services.end_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._ok(services.cancel_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def bill(self, request, pk=None):
        result = services.bill_session(pk, request.user)
        return self._ok(
            result.session,
            charged_minutes=result.charged_minutes,
            charged_amount=result.charged_amount,
        )
