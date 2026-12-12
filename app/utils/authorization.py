from uuid import UUID

from app.models.user import User
from app.utils.exceptions import AuthorizationError


PERMISSIONS: dict[str, frozenset[str]] = {
    "election.read": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER", "CANDIDATE", "VOTER"}),
    "election.manage": frozenset({"ADMIN", "ELECTION_OFFICER"}),
    "booth.read": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER"}),
    "booth.manage": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER"}),
    "voter.read": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER", "VOTER"}),
    "voter.list": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER"}),
    "voter.register": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER"}),
    "voter.activation.approve": frozenset({"ADMIN", "ELECTION_OFFICER"}),
    "voter.identity.verify": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER"}),
    "voter.status": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER"}),
    "candidate.read": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER", "CANDIDATE", "VOTER"}),
    "candidate.register": frozenset({"ADMIN", "ELECTION_OFFICER"}),
    "results.read": frozenset({"ADMIN", "ELECTION_OFFICER"}),
    "audit.verify": frozenset({"ADMIN", "ELECTION_OFFICER"}),
    "user.manage": frozenset({"ADMIN"}),
    "outbox.read": frozenset({"ADMIN"}),
    "outbox.requeue": frozenset({"ADMIN"}),
    "constituency.read": frozenset({"ADMIN", "ELECTION_OFFICER", "POLLING_OFFICER", "CANDIDATE", "VOTER"}),
    "constituency.manage": frozenset({"ADMIN"}),
}

CONSTITUENCY_SCOPED_PERMISSIONS = frozenset(
    {"booth.read", "booth.manage", "voter.read", "voter.register", "voter.status", "voter.identity.verify"}
)


def authorize_role(user: User, permission: str) -> None:
    allowed_roles = PERMISSIONS.get(permission)
    if allowed_roles is None or user.role.upper() not in allowed_roles:
        raise AuthorizationError("Operation not permitted")


def authorize_action(
    user: User,
    permission: str,
    constituency_id: UUID | None = None,
) -> None:
    authorize_role(user, permission)
    if user.role.upper() != "POLLING_OFFICER" or permission not in CONSTITUENCY_SCOPED_PERMISSIONS:
        return

    assigned_constituency = getattr(user, "constituency_id", None)
    if assigned_constituency is None or constituency_id != assigned_constituency:
        raise AuthorizationError("Operation is outside the user's assigned constituency")
