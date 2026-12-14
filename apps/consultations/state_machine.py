"""The session lifecycle as data, so it is easy to read, test and diagram.

    unassigned -> assigned -> accepted_by_provider -> in_progress -> completed

    * assigned -> unassigned            provider rejects
    * unassigned/assigned/accepted -> cancelled   only before the session starts
"""

from apps.common.exceptions import InvalidStateTransition

from .models import Session

S = Session.State

TRANSITIONS: dict[str, set[str]] = {
    S.UNASSIGNED: {S.ASSIGNED, S.CANCELLED},
    S.ASSIGNED: {S.ACCEPTED_BY_PROVIDER, S.UNASSIGNED, S.CANCELLED},  # UNASSIGNED = provider rejected
    S.ACCEPTED_BY_PROVIDER: {S.IN_PROGRESS, S.CANCELLED},
    S.IN_PROGRESS: {S.COMPLETED},
    S.COMPLETED: set(),
    S.CANCELLED: set(),
}


def ensure_transition(current: str, target: str, *, action: str) -> None:
    if target not in TRANSITIONS[current]:
        allowed = sorted(str(state.value) for state in TRANSITIONS[current])
        raise InvalidStateTransition(
            f"Cannot {action} a session that is '{current}'. "
            f"Allowed next states from '{current}': {', '.join(allowed) if allowed else 'none (terminal session)'}."
        )
