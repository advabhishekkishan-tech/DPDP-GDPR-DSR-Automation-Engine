"""Bounded synthetic cloud-extraction foundation. No live credentials or SDK calls.

Provider adapters must be independently reviewed before use with real data.
The registry, schemas, grants and review objects are trusted configuration.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping, Protocol, Sequence

from .access_control import AccessDenied, Grant, Principal, require_grant
from .audit import AuditLedger
from .cross_border_transfer import TransferReview, require_transfer_review
from .data_classification import FieldPolicy
from .privacy_policy_engine import export_expiry, sanitize


class CloudReader(Protocol):
    def read_subject(self, subject_ref: str, limit: int) -> Sequence[Mapping[str, object]]:
        ...


@dataclass(frozen=True)
class SyntheticCloudReader:
    """Offline substitute for a single pre-approved resource."""
    rows: tuple[Mapping[str, object], ...]
    subject_key: str = "subject_ref"

    def read_subject(self, subject_ref: str, limit: int):
        matches = []
        for row in self.rows:
            if row.get(self.subject_key) == subject_ref:
                if len(matches) >= limit:
                    raise AccessDenied("Extraction record limit exceeded")
                matches.append(row)
        return matches


@dataclass(frozen=True)
class ResourceBinding:
    resource_id: str
    provider: str
    origin: str
    destination: str
    subject_key: str
    schema: Mapping[str, FieldPolicy]
    reader: CloudReader
    synthetic_only: bool = True


class ExtractionService:
    def __init__(self, resources: Mapping[str, ResourceBinding],
                 grants: Sequence[Grant], audit: AuditLedger,
                 reviews: Mapping[str, TransferReview] | None = None):
        self.resources = dict(resources)
        self.grants = tuple(grants)
        self.audit = audit
        self.reviews = dict(reviews or {})

    def extract(self, principal: Principal, *, resource_id: str, purpose: str,
                subject_ref: str, fields: frozenset[str],
                max_records: int = 100) -> dict:
        now = datetime.now(timezone.utc)
        if type(max_records) is not int or not 1 <= max_records <= 100:
            raise AccessDenied("Bounded extraction required")
        binding = self.resources.get(resource_id)
        if (binding is None or binding.resource_id != resource_id
                or not binding.synthetic_only
                or not isinstance(binding.reader, SyntheticCloudReader)
                or binding.provider not in {"AWS", "AZURE", "GCP"}
                or not binding.origin or not binding.destination
                or binding.subject_key != binding.reader.subject_key):
            raise AccessDenied("Only registered synthetic resources are enabled")
        require_grant(principal, self.grants, resource_id=resource_id,
                      action="SANITIZED_EXTRACT", purpose=purpose,
                      subject_ref=subject_ref, fields=fields, now=now)
        if binding.subject_key in fields or not fields <= binding.schema.keys():
            raise AccessDenied("Unapproved or identifying lookup field requested")
        if binding.origin != binding.destination:
            require_transfer_review(
                self.reviews.get(resource_id), resource_id=resource_id,
                origin=binding.origin, destination=binding.destination,
                purpose=purpose, fields=fields, actor_id=principal.actor_id, now=now)
        rows = binding.reader.read_subject(subject_ref, max_records)
        if len(rows) > max_records or any(row.get(binding.subject_key) != subject_ref for row in rows):
            raise AccessDenied("Subject matching or extraction limit failed")
        result = [sanitize(row, binding.schema, fields, purpose) for row in rows]
        # No subject identifier or raw values in this audit event.
        self.audit.append(resource_id, "SANITIZED_EXTRACTION",
                          {"provider": binding.provider, "purpose": purpose,
                           "record_count": len(result), "synthetic": True})
        return {"resource_id": resource_id, "records": result,
                "expires_at": export_expiry(binding.schema, fields, now).isoformat(),
                "synthetic": True, "encrypted_delivery": False}
