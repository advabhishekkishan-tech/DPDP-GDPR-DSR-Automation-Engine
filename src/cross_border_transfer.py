"""Conservative GDPR Chapter V review gate (SCC route only).

Decision 2021/914, modules I–IV. A recorded approval is not proof of legality.
Other mechanisms require their own reviewed policies; no default permission.
"""
from dataclasses import dataclass
from datetime import datetime, timezone

from .access_control import AccessDenied


SCC_MODULES = {
    ("CONTROLLER", "CONTROLLER"): 1,
    ("CONTROLLER", "PROCESSOR"): 2,
    ("PROCESSOR", "PROCESSOR"): 3,
    ("PROCESSOR", "CONTROLLER"): 4,
}


def scc_module(exporter_role: str, importer_role: str) -> int:
    try:
        return SCC_MODULES[(exporter_role, importer_role)]
    except KeyError as exc:
        raise ValueError("Unrecognised transfer relationship") from exc


@dataclass(frozen=True)
class TransferReview:
    resource_id: str
    origin: str
    destination: str
    purpose: str
    fields: frozenset[str]
    exporter_role: str
    importer_role: str
    module: int
    signed_scc_ref: str
    annex_i_ref: str
    annex_ii_ref: str
    tia_ref: str
    supplementary_measures_ref: str
    onward_transfer_review_ref: str
    reviewer_id: str
    approved: bool
    expires_at: datetime
    annex_iii_ref: str = ""
    specific_subprocessor_authorisation: bool = False
    suspended: bool = False

    def permits(self, *, resource_id: str, origin: str, destination: str,
                purpose: str, fields: frozenset[str], actor_id: str,
                now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        try:
            correct_module = scc_module(self.exporter_role, self.importer_role)
        except ValueError:
            return False
        evidence = (self.signed_scc_ref, self.annex_i_ref, self.annex_ii_ref,
                    self.tia_ref, self.supplementary_measures_ref,
                    self.onward_transfer_review_ref, self.reviewer_id)
        # Annex III applies to specific authorisation under modules II/III.
        annex_ok = (not self.specific_subprocessor_authorisation
                    or (self.module in (2, 3) and bool(self.annex_iii_ref.strip())))
        return bool(
            self.approved and not self.suspended and self.module == correct_module
            and all(value.strip() for value in evidence) and annex_ok
            and self.reviewer_id != actor_id
            and self.resource_id == resource_id and self.origin == origin
            and self.destination == destination and self.purpose == purpose
            and fields and fields <= self.fields
            and now.tzinfo is not None and self.expires_at.tzinfo is not None
            and now < self.expires_at
        )


def require_transfer_review(review: TransferReview | None, **scope):
    if review is None or not review.permits(**scope):
        raise AccessDenied("International transfer blocked pending qualified review")
