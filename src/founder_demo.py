"""Stateless public preview. Fixed fictional actors and data only.

No database, staff session, cloud credentials, or user-provided data is used.
"""
from datetime import datetime, timedelta, timezone

from .access_control import AccessDenied, Grant, Principal
from .audit import AuditLedger
from .cloud_extraction import ExtractionService, ResourceBinding, SyntheticCloudReader
from .consent import ConsentLedger, ConsentPropagationEngine
from .cross_border_transfer import TransferReview, scc_module
from .data_classification import DataClass, FieldPolicy, classify_fields
from .iso27001_assessment import AssessmentRegister, ControlAssessment, ControlStatus, RiskRecord
from .models import ActorRole, ConsentRecord, ProcessingSystem
from .privacy_policy_engine import dpia_screen


def result(title, summary, columns, rows, metrics, notes, audit=None):
    return dict(synthetic_only=True, headline=title, summary=summary,
                columns=list(columns), rows=rows, metrics=metrics, notes=notes,
                events=audit.events if audit else [],
                audit_integrity=audit.verify_integrity() if audit else None)


def dsr(engine):
    out = engine.run(assurance_level=3)
    return result(
        out["status"], "A fictional customer requests erasure. The rules engine evaluates three mock systems and retention exceptions.",
        ("System", "Action", "Successful", "Verified", "Explanation"),
        [[r[k] for k in ("system", "action", "success", "verified", "detail")] for r in out["results"]],
        [["Outcome", out["status"]], ["Systems evaluated", len(out["results"])],
         ["Illustrative deadline", out["deadline"].isoformat() if out["deadline"] else "Not set"]],
        ["The supplied identity-assurance score is simulated, not verified identity.",
         "Retention rules are illustrative; qualified legal review is required in production."], engine.audit)


def consent():
    audit, ledger = AuditLedger(), ConsentLedger()
    record = ConsentRecord("DEMO-CONSENT", "fictional@example.com", "Example Company",
                           "marketing", ["email", "phone"], granted_at=datetime.now(timezone.utc))
    ledger.register(record, audit)
    systems = [ProcessingSystem("CRM", "marketing", ["email", "phone"]),
               ProcessingSystem("Mail provider", "marketing", ["email"]),
               ProcessingSystem("Analytics", "product-analytics", ["email"])]
    engine = ConsentPropagationEngine(ledger, systems, audit)
    actions = engine.propagate_withdrawal(record.consent_id)
    rows = [[r.system, r.action, r.verified, r.detail] for r in actions]
    rows.append(["Analytics", "OUT_OF_SCOPE", None, "Different processing purpose."])
    status = engine.status(record.consent_id)
    return result(
        "Consent withdrawn", "Withdraw marketing consent across purpose-matched mock systems.",
        ("System", "Action", "Verified", "Explanation"), rows,
        [["Consent", status["status"]], ["Systems affected", len(actions)],
         ["Propagation verified", status["withdrawal_propagated"]]],
        ["Withdrawal alone does not require deletion of every record or ending processing under every other valid basis."], audit)


def iso():
    register = AssessmentRegister("Fictional fintech ISMS")
    risk = RiskRecord("DEMO-RISK-01", "Customer database", "Excessive access",
                      4, 5, "demo-maker", "Restrict access and review permissions",
                      ("A.5.15", "A.5.18", "A.8.2"))
    register.record_risk(risk)
    try:
        ControlAssessment("A.5.15", ControlStatus.IMPLEMENTED, "Example",
                          "demo-maker", ("FICTIONAL-REF",), "demo-maker", (risk.risk_id,))
    except ValueError as error:
        same_actor = str(error)
    else:
        same_actor = "Unexpectedly accepted"
    register.assess(ControlAssessment("A.5.15", ControlStatus.PARTIAL,
                                      "Access restrictions exist; periodic review evidence is incomplete.",
                                      "demo-maker", ("FICTIONAL-REVIEW",), "demo-reviewer", (risk.risk_id,)))
    soa = register.statement_of_applicability()
    return result(
        "Risk mapped to controls", "Link a fictional access risk to Annex A references and exercise independent-review validation.",
        ("Control", "Assessment", "Rationale"),
        [[r["control_id"], r["status"], r["rationale"] or "Not assessed"]
         for r in soa if r["control_id"] in risk.control_ids],
        [["Annex A references", len(soa)], ["Inherent risk", f"{risk.inherent_score}/25"],
         ["Assessed in scenario", sum(r["status"] != "UNASSESSED" for r in soa)]],
        ["Same-actor implementation claim: " + same_actor + ".",
         "Fictional maker and reviewer identities are not real independent human approvals.",
         "Reference register only; not ISO certification or the full licensed standard."])


def dpia():
    rows = [
        ["Large-scale special-category processing", dpia_screen(special_category_at_scale=True)],
        ["Systematic monitoring at scale", dpia_screen(systematic_monitoring_at_scale=True)],
        ["Automated significant decisions", dpia_screen(automated_significant_decisions=True)],
        ["No high-risk indicators supplied", dpia_screen()],
    ]
    return result(
        "High-risk processing flagged", "Compare predefined processing scenarios using the conservative screening rules.",
        ("Scenario", "Screening outcome"), rows,
        [["Scenarios", len(rows)], ["Flagged", sum(r[1] == "DPIA_REVIEW_REQUIRED" for r in rows)]],
        ["Screening is not a completed DPIA or a determination of lawfulness."])


def vendor(out):
    return result(
        "Vendor onboarding review", "Screen a fictional cloud vendor using the existing illustrative scoring model.",
        ("Risk driver or control gap", "Rating (1–5)"),
        [[k, v] for k, v in (out["drivers"] | out["control_gaps"]).items()],
        [["Inherent", f'{out["inherent_score"]}/100 · {out["inherent_band"]}'],
         ["Residual screening", f'{out["residual_score"]}/100 · {out["residual_band"]}'],
         ["Review", out["review_status"]]],
        [out["methodology"], *out["recommended_actions"]])


def extraction(international=False):
    audit = AuditLedger()
    purpose = "synthetic-audit"
    subject = "fictional-1"
    raw = {"subject_ref": subject, "name": "Synthetic Customer",
           "health": "demo-health", "metric": 7, "secret": "fictional-secret"}
    schema = {
        "name": FieldPolicy(DataClass.PERSONAL, frozenset({purpose}), 30, "demo-basis"),
        "health": FieldPolicy(DataClass.ARTICLE_9, frozenset({purpose}), 1, "demo-basis", "demo-condition"),
        "metric": FieldPolicy(DataClass.NON_PERSONAL, frozenset({purpose}), 30),
        "secret": FieldPolicy(DataClass.RESTRICTED, frozenset({purpose}), 1),
    }
    fields = frozenset({"name", "health", "metric"})
    destination = "IN" if international else "DE"
    resource = ResourceBinding("founder-fixture", "AZURE" if international else "AWS",
                               "DE", destination, "subject_ref", schema, SyntheticCloudReader((raw,)))
    resources = {resource.resource_id: resource}
    actor = Principal("demo-analyst", ActorRole.PRIVACY_ANALYST)
    expiry = datetime.now(timezone.utc) + timedelta(minutes=10)
    grant = Grant(actor.actor_id, resource.resource_id, "SANITIZED_EXTRACT",
                  purpose, subject, fields, expiry, "demo-reviewer")
    scope = dict(resource_id=resource.resource_id, purpose=purpose,
                 subject_ref=subject, fields=fields)
    rows = []

    def attempt(label, service, attempted_scope):
        try:
            service.extract(actor, **attempted_scope)
        except AccessDenied as error:
            rows.append([label, "BLOCKED", str(error)])
        else:
            rows.append([label, "UNEXPECTEDLY ALLOWED", "Review the demonstration logic."])

    attempt("No approved grant", ExtractionService(resources, [], audit), scope)
    service = ExtractionService(resources, [grant], audit)
    attempt("Excess field scope", service, scope | {"fields": fields | {"secret"}})
    if international:
        attempt("Transfer without SCC review", service, scope)
        review = TransferReview(resource.resource_id, "DE", "IN", purpose, fields,
                                "CONTROLLER", "PROCESSOR", scc_module("CONTROLLER", "PROCESSOR"),
                                "FICTIONAL-SCC", "FICTIONAL-ANNEX-I", "FICTIONAL-ANNEX-II",
                                "FICTIONAL-TIA", "FICTIONAL-SAFEGUARDS", "FICTIONAL-ONWARD",
                                "demo-reviewer", True, expiry)
        service = ExtractionService(resources, [grant], audit, {resource.resource_id: review})
    output = service.extract(actor, **scope)
    classifications = classify_fields(raw, schema)
    record = output["records"][0]
    for field in ("name", "health", "metric", "secret"):
        rows.append([field, classifications[field].value, record.get(field, "EXCLUDED")])
    notes = ["Fictional approved grants and reviewers exercise the rules, not actual permissions.",
             "Synthetic extraction only; redaction does not establish irreversible anonymisation. No live cloud or encrypted delivery."]
    if international:
        notes.insert(0, "Module II is used for this fictional controller-to-processor scenario. SCC/TIA references are invented, not proof of lawful transfer.")
    return result(
        "Transfer gate and redaction" if international else "Least-privilege access enforced",
        "Compare blocked requests with a scoped synthetic extraction using the existing policy engine.",
        ("Attempt or field", "Outcome or classification", "Reason or released value"), rows,
        [["Route", f"DE → {destination}"], ["Records released", len(output["records"])],
         ["SCC module", "II" if international else "Domestic fixture"]],
        notes, audit)
