"""Fail-closed, scoped grants for the GRC services.

The caller's identity and grants must come from trusted server-side configuration,
not an HTTP body, UI role selector or the cloud object being processed.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from .models import ActorRole


class AccessDenied(PermissionError):
    pass


@dataclass(frozen=True)
class Principal:
    actor_id: str
    role: ActorRole


@dataclass(frozen=True)
class Grant:
    actor_id: str
    resource_id: str
    action: str
    purpose: str
    subject_ref: str
    fields: frozenset[str]
    expires_at: datetime
    approved_by: str


def authenticated_role(actor_id: str, assignments: dict[str, str]) -> ActorRole:
    """Default to the least privileged role; never infer role from the client."""
    try:
        return ActorRole(assignments.get(actor_id, ActorRole.REQUESTER.value))
    except ValueError as exc:
        raise AccessDenied("Invalid server-side role assignment") from exc


def require_grant(principal: Principal, grants: Iterable[Grant], *,
                  resource_id: str, action: str, purpose: str,
                  subject_ref: str, fields: frozenset[str],
                  now: datetime | None = None) -> Grant:
    now = now or datetime.now(timezone.utc)
    if (not principal.actor_id or not resource_id or not purpose
            or not subject_ref or not fields or now.tzinfo is None
            or principal.role not in {ActorRole.PRIVACY_ANALYST, ActorRole.ADMIN}
            or action != "SANITIZED_EXTRACT"):
        raise AccessDenied("Action or scope not authorised")
    for grant in grants:
        if (grant.actor_id == principal.actor_id
                and grant.resource_id == resource_id and grant.action == action
                and grant.purpose == purpose and grant.subject_ref == subject_ref
                and fields <= grant.fields and grant.expires_at.tzinfo is not None
                and now < grant.expires_at and grant.approved_by
                and grant.approved_by != principal.actor_id):
            return grant
    raise AccessDenied("No current independently approved scoped grant")
