from datetime import datetime, timedelta, timezone

import pytest

from src.access_control import AccessDenied, Grant, Principal, authenticated_role, require_grant
from src.audit import AuditLedger
from src.cloud_extraction import ExtractionService, ResourceBinding, SyntheticCloudReader
from src.cross_border_transfer import TransferReview, require_transfer_review, scc_module
from src.data_classification import DataClass, FieldPolicy, classify_fields
from src.iso27001_assessment import (
    CONTROL_IDS, AssessmentRegister, ControlAssessment, ControlStatus, RiskRecord,
)
from src.models import ActorRole
from src.privacy_policy_engine import dpia_screen, retention_due, sanitize

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
FIELDS = frozenset({"name", "metric"})
PURPOSE = "audit"
SCHEMA = {
    "name": FieldPolicy(DataClass.PERSONAL, frozenset({PURPOSE}), 30, "basis-1"),
    "metric": FieldPolicy(DataClass.NON_PERSONAL, frozenset({PURPOSE}), 30),
    "diagnosis": FieldPolicy(DataClass.ARTICLE_9, frozenset({PURPOSE}), 1, "basis-1", "condition-1"),
    "secret": FieldPolicy(DataClass.RESTRICTED, frozenset({PURPOSE}), 1),
}
ANALYST = Principal("analyst-1", ActorRole.PRIVACY_ANALYST)


def grant(**changes):
    values = dict(actor_id="analyst-1", resource_id="r1", action="SANITIZED_EXTRACT",
                  purpose=PURPOSE, subject_ref="s1", fields=FIELDS,
                  expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                  approved_by="reviewer-1")
    return Grant(**(values | changes))


def require(item, principal=ANALYST, **changes):
    values = dict(resource_id="r1", action="SANITIZED_EXTRACT", purpose=PURPOSE,
                  subject_ref="s1", fields=FIELDS)
    return require_grant(principal, [item], **(values | changes))


def test_default_role_is_requester():
    assert authenticated_role("unknown", {}) == ActorRole.REQUESTER
    assert authenticated_role("analyst-1", {"analyst-1": "PRIVACY_ANALYST"}) == ActorRole.PRIVACY_ANALYST


def test_valid_independent_scoped_grant():
    assert require(grant()).actor_id == "analyst-1"


@pytest.mark.parametrize("changes", [
    {"resource_id": "r2"}, {"purpose": "marketing"}, {"subject_ref": "s2"},
    {"fields": frozenset({"name", "metric", "diagnosis"})}, {"action": "DELETE"},
])
def test_grant_denies_scope_expansion(changes):
    with pytest.raises(AccessDenied):
        require(grant(), **changes)


def test_grant_denies_expired_self_approved_or_requester():
    for item in (grant(expires_at=NOW), grant(approved_by="analyst-1")):
        with pytest.raises(AccessDenied):
            require(item)
    with pytest.raises(AccessDenied):
        require(grant(), Principal("analyst-1", ActorRole.REQUESTER))


def test_field_classification_and_default_unknown():
    result = classify_fields({"name": "Example", "diagnosis": "demo", "unmapped": "private"}, SCHEMA)
    assert result == {"name": DataClass.PERSONAL, "diagnosis": DataClass.ARTICLE_9,
                      "unmapped": DataClass.UNKNOWN}


def test_special_category_requires_additional_condition():
    with pytest.raises(ValueError):
        FieldPolicy(DataClass.ARTICLE_9, frozenset({PURPOSE}), 1, "basis-1")


def test_sanitization_is_allowlisted_and_rejects_unknown_and_restricted():
    data = {"name": "Example", "metric": 3, "diagnosis": "demo",
            "secret": "token", "unmapped": "private"}
    result = sanitize(data, SCHEMA, frozenset(data), PURPOSE)
    assert result == {"name": "[REDACTED]", "metric": 3, "diagnosis": "[REDACTED]"}
    assert sanitize(data, SCHEMA, FIELDS, "marketing") == {}


def test_non_personal_free_text_is_not_disclosed():
    assert sanitize({"metric": "possibly identifying text"}, SCHEMA, FIELDS, PURPOSE) == {}


def test_retention_preserves_legal_hold():
    policy = SCHEMA["name"]
    assert retention_due(NOW, policy, legal_hold=False, now=NOW + timedelta(days=31))
    assert not retention_due(NOW, policy, legal_hold=True, now=NOW + timedelta(days=31))


def test_dpia_requires_human_review():
    assert dpia_screen(special_category_at_scale=True) == "DPIA_REVIEW_REQUIRED"
    assert dpia_screen() == "HUMAN_SCREENING_REQUIRED"


def test_iso_register_has_all_93_controls_without_claiming_compliance():
    register = AssessmentRegister("demo ISMS")
    assert len(CONTROL_IDS) == len(set(CONTROL_IDS)) == 93
    assert all(entry["applicable"] is None for entry in register.statement_of_applicability())


def test_iso_exclusion_requires_evidence_and_independent_review():
    with pytest.raises(ValueError):
        ControlAssessment("A.7.1", ControlStatus.NOT_APPLICABLE, "scope", "owner", (), "reviewer")
    with pytest.raises(ValueError):
        ControlAssessment("A.7.1", ControlStatus.IMPLEMENTED, "scope", "owner", ("e1",), "owner")


def test_iso_residual_risk_requires_evidence():
    args = ("r1", "database", "unauthorised access", 4, 5, "owner", "mitigate", ("A.5.15",))
    risk = RiskRecord(*args)
    assert risk.inherent_score == 20
    assert risk.residual_score is None
    with pytest.raises(ValueError):
        RiskRecord(*args, 1, 2)
    risk = RiskRecord(*args, 1, 2, "review-evidence")
    register = AssessmentRegister("demo ISMS")
    register.record_risk(risk)
    register.assess(ControlAssessment("A.5.15", ControlStatus.PARTIAL,
                    "needs work", "owner", (), "reviewer", ("r1",)))
    assert risk.residual_score == 2


@pytest.mark.parametrize("exporter,importer,module", [
    ("CONTROLLER", "CONTROLLER", 1), ("CONTROLLER", "PROCESSOR", 2),
    ("PROCESSOR", "PROCESSOR", 3), ("PROCESSOR", "CONTROLLER", 4),
])
def test_scc_module_selection(exporter, importer, module):
    assert scc_module(exporter, importer) == module


def review(**changes):
    values = dict(resource_id="r1", origin="DE", destination="IN", purpose=PURPOSE,
                  fields=FIELDS, exporter_role="CONTROLLER", importer_role="PROCESSOR",
                  module=2, signed_scc_ref="signed", annex_i_ref="annex1",
                  annex_ii_ref="annex2", tia_ref="tia", supplementary_measures_ref="measures",
                  onward_transfer_review_ref="onward", reviewer_id="reviewer-1",
                  approved=True, expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    return TransferReview(**(values | changes))


def transfer_scope():
    return dict(resource_id="r1", origin="DE", destination="IN", purpose=PURPOSE,
                fields=FIELDS, actor_id="analyst-1")


@pytest.mark.parametrize("changes", [
    {"module": 1}, {"tia_ref": ""}, {"suspended": True}, {"approved": False},
    {"expires_at": NOW}, {"reviewer_id": "analyst-1"},
    {"specific_subprocessor_authorisation": True},
])
def test_incomplete_scc_review_blocks_transfer(changes):
    with pytest.raises(AccessDenied):
        require_transfer_review(review(**changes), **transfer_scope())


def test_review_requires_exact_scope():
    require_transfer_review(review(), **transfer_scope())
    with pytest.raises(AccessDenied):
        require_transfer_review(review(), **(transfer_scope() | {"destination": "US"}))


def service(destination="DE", grants=None, reviews=None, synthetic_only=True):
    reader = SyntheticCloudReader((
        {"subject_ref": "s1", "name": "Example", "metric": 5, "secret": "never export"},
        {"subject_ref": "s2", "name": "Other", "metric": 9},
    ))
    resource = ResourceBinding("r1", "AWS", "DE", destination, "subject_ref",
                               SCHEMA, reader, synthetic_only)
    audit = AuditLedger()
    return ExtractionService({"r1": resource}, [grant()] if grants is None else grants,
                             audit, reviews), audit


def extract(svc, **changes):
    args = dict(resource_id="r1", purpose=PURPOSE, subject_ref="s1", fields=FIELDS)
    return svc.extract(ANALYST, **(args | changes))


def test_extraction_is_scoped_redacted_and_audited():
    svc, audit = service()
    out = extract(svc)
    assert out["records"] == [{"name": "[REDACTED]", "metric": 5}]
    assert out["synthetic"] is True
    assert out["encrypted_delivery"] is False
    assert audit.verify_integrity()
    assert "Example" not in str(audit.events)
    assert "s1" not in str(audit.events)


def test_extraction_blocks_missing_grant_and_live_resource():
    for svc, _ in (service(grants=[]), service(synthetic_only=False)):
        with pytest.raises(AccessDenied):
            extract(svc)


def test_cross_border_extraction_requires_review():
    svc, _ = service(destination="IN")
    with pytest.raises(AccessDenied):
        extract(svc)
    svc, _ = service(destination="IN", reviews={"r1": review()})
    assert extract(svc)["records"][0]["metric"] == 5


def test_extraction_rejects_lookup_field_and_unbounded_request():
    svc, _ = service()
    with pytest.raises(AccessDenied):
        extract(svc, max_records=101)
    with pytest.raises(AccessDenied):
        extract(svc, fields=frozenset({"subject_ref"}))
