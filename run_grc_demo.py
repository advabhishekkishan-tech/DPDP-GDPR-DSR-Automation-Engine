"""Offline demonstration of the six new GRC components; synthetic data only."""
from datetime import datetime, timedelta, timezone
import json

from src.access_control import Grant, Principal
from src.audit import AuditLedger
from src.cloud_extraction import ExtractionService, ResourceBinding, SyntheticCloudReader
from src.data_classification import DataClass, FieldPolicy, classify_fields
from src.iso27001_assessment import AssessmentRegister
from src.models import ActorRole
from src.privacy_policy_engine import dpia_screen


def main():
    purpose = "audit"
    scope = frozenset({"name", "metric"})
    row = {"subject_ref": "demo-1", "name": "Synthetic User", "metric": 7}
    schema = {
        "name": FieldPolicy(DataClass.PERSONAL, frozenset({purpose}), 30, "demo-basis"),
        "metric": FieldPolicy(DataClass.NON_PERSONAL, frozenset({purpose}), 30),
    }
    principal = Principal("demo-analyst", ActorRole.PRIVACY_ANALYST)
    grant = Grant(principal.actor_id, "demo-bucket", "SANITIZED_EXTRACT",
                  purpose, "demo-1", scope,
                  datetime.now(timezone.utc) + timedelta(minutes=10), "demo-reviewer")
    reader = SyntheticCloudReader((row,))
    resource = ResourceBinding("demo-bucket", "AWS", "DE", "DE", "subject_ref", schema, reader)
    ledger = AuditLedger()
    result = ExtractionService({"demo-bucket": resource}, [grant], ledger).extract(
        principal, resource_id="demo-bucket", purpose=purpose,
        subject_ref="demo-1", fields=scope)
    register = AssessmentRegister("synthetic portfolio scope")
    print(json.dumps({
        "classification": {k: v.value for k, v in classify_fields(row, schema).items()},
        "extraction": result,
        "audit_integrity": ledger.verify_integrity(),
        "iso_control_count": len(register.statement_of_applicability()),
        "iso_assessed_count": 0,
        "dpia_screen": dpia_screen(),
        "transfer": "Domestic synthetic resource; international path requires recorded SCC review",
    }, indent=2))


if __name__ == "__main__":
    main()
