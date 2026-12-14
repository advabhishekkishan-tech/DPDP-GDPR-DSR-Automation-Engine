"""Privacy-protective defaults for sanitised evidence extraction."""
from datetime import datetime, timedelta, timezone
from typing import Mapping

from .access_control import AccessDenied
from .data_classification import DataClass, FieldPolicy


def sanitize(record: Mapping[str, object], schema: Mapping[str, FieldPolicy],
             fields: frozenset[str], purpose: str) -> dict[str, object]:
    """Return only allowlisted, purpose-authorised fields.

    Only scalar non-personal values from a reviewed schema pass unchanged.
    Personal values are replaced with a constant, restricted/unknown fields
    are omitted. This is minimisation/redaction, not a claim of anonymisation.
    Not a substitute for a complete GDPR Article 15 disclosure workflow.
    """
    if not fields or not purpose:
        raise AccessDenied("Explicit field scope and purpose required")
    out = {}
    for name in sorted(fields):
        policy = schema.get(name)
        if (policy is None or name not in record or purpose not in policy.purposes
                or policy.category in {DataClass.RESTRICTED, DataClass.UNKNOWN}):
            continue
        value = record[name]
        if policy.category == DataClass.NON_PERSONAL:
            if type(value) in (bool, int, float) or value is None:
                out[name] = value
            # Free text and structured data are excluded, even if labelled non-personal.
        else:
            out[name] = "[REDACTED]"
    return out


def export_expiry(schema: Mapping[str, FieldPolicy], fields: frozenset[str],
                  now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    days = [schema[name].retention_days for name in fields if name in schema]
    if not days or now.tzinfo is None:
        raise AccessDenied("No reviewed retention policy")
    return now + timedelta(days=min(min(days), 1))


def retention_due(created_at: datetime, policy: FieldPolicy,
                  *, legal_hold: bool, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if created_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("Timezone-aware timestamps required")
    return not legal_hold and now >= created_at + timedelta(days=policy.retention_days)


def dpia_screen(*, special_category_at_scale: bool = False,
                systematic_monitoring_at_scale: bool = False,
                automated_significant_decisions: bool = False,
                other_high_risk: bool | None = None) -> str:
    """Conservative screening only; qualified review determines applicability."""
    if any((special_category_at_scale, systematic_monitoring_at_scale,
            automated_significant_decisions, other_high_risk is True)):
        return "DPIA_REVIEW_REQUIRED"
    return "HUMAN_SCREENING_REQUIRED"
