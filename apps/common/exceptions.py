"""Domain errors and the single JSON error envelope used by every endpoint.

Error shape::

    {"error": {"code": "invalid_state_transition", "message": "...", "details": {...}}}
"""

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler


class DomainError(APIException):
    """Base class for business-rule violations. Defaults to HTTP 400."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "domain_error"
    default_detail = "The request could not be processed."


class InvalidStateTransition(DomainError):
    default_code = "invalid_state_transition"


class InsufficientBalance(DomainError):
    default_code = "insufficient_balance"


class ActiveSessionExists(DomainError):
    default_code = "active_session_exists"


class NotAllowed(DomainError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "forbidden"


class NotFound(DomainError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "not_found"


class Conflict(DomainError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None

    detail = response.data
    code = getattr(exc, "default_code", "error")
    if hasattr(exc, "get_codes"):
        codes = exc.get_codes()
        code = codes if isinstance(codes, str) else code

    if isinstance(detail, dict) and set(detail) == {"detail"}:
        body = {"code": code, "message": str(detail["detail"])}
    elif isinstance(detail, (dict, list)):
        body = {"code": "validation_error", "message": "Invalid input.", "details": detail}
    else:
        body = {"code": code, "message": str(detail)}

    response.data = {"error": body}
    return response
