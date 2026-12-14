"""Authenticated, single-workspace, synthetic-only GRC integration.

Only configured staff roles can access this workspace. Shared ISO records are
visible to those staff; extraction requests are owner-scoped except for reviewers.
Evidence references are assertions awaiting human validation, not legal proof.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .access_control import AccessDenied, Grant, Principal
from .audit import AuditLedger
from .cloud_extraction import ExtractionService, ResourceBinding, SyntheticCloudReader
from .cross_border_transfer import TransferReview, scc_module
from .data_classification import DataClass, FieldPolicy, classify_fields
from .iso27001_assessment import AssessmentRegister, ControlAssessment, ControlStatus, RiskRecord
from .models import ActorRole
from .privacy_policy_engine import dpia_screen
from .record_integrity import duplicate, lock_scope, payload_key

STAFF = {ActorRole.PRIVACY_ANALYST, ActorRole.LEGAL_REVIEWER, ActorRole.ADMIN}
REQUESTERS = {ActorRole.PRIVACY_ANALYST, ActorRole.ADMIN}
REVIEWERS = {ActorRole.LEGAL_REVIEWER, ActorRole.ADMIN}
PURPOSE = "synthetic-audit"
SCHEMA = {
    "name": FieldPolicy(DataClass.PERSONAL, frozenset({PURPOSE}), 30, "demo-basis"),
    "account": FieldPolicy(DataClass.HIGH_RISK_PERSONAL, frozenset({PURPOSE}), 7, "demo-basis"),
    "health": FieldPolicy(DataClass.ARTICLE_9, frozenset({PURPOSE}), 1, "demo-basis", "demo-condition"),
    "metric": FieldPolicy(DataClass.NON_PERSONAL, frozenset({PURPOSE}), 30),
    "secret": FieldPolicy(DataClass.RESTRICTED, frozenset({PURPOSE}), 1),
}
ROWS = (
    {"subject_ref": "demo-1", "name": "Synthetic Example", "account": "demo-account",
     "health": "demo-health", "metric": 7, "secret": "demo-secret"},
    {"subject_ref": "demo-2", "name": "Other Synthetic Example", "metric": 12},
)
RESOURCES = {
    "demo-domestic": ResourceBinding("demo-domestic", "AWS", "DE", "DE",
                                    "subject_ref", SCHEMA, SyntheticCloudReader(ROWS)),
    "demo-transfer": ResourceBinding("demo-transfer", "AZURE", "DE", "IN",
                                    "subject_ref", SCHEMA, SyntheticCloudReader(ROWS)),
    "demo-gcp": ResourceBinding("demo-gcp", "GCP", "DE", "DE",
                               "subject_ref", SCHEMA, SyntheticCloudReader(ROWS)),
}
ALLOWED_FIELDS = frozenset(SCHEMA) - {"secret"}


def utcnow():
    return datetime.now(timezone.utc)


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RiskInput(StrictInput):
    asset: str = Field(min_length=2, max_length=150)
    scenario: str = Field(min_length=5, max_length=600)
    likelihood: int = Field(ge=1, le=5, strict=True)
    impact: int = Field(ge=1, le=5, strict=True)
    treatment: str = Field(min_length=3, max_length=600)
    control_ids: list[str] = Field(min_length=1, max_length=93)


class RiskUpdate(RiskInput):
    revision: int = Field(ge=0, strict=True)


class RiskLifecycle(StrictInput):
    revision: int = Field(ge=0, strict=True)
    status: Literal["OPEN", "UNDER_REVIEW", "MITIGATING", "CLOSED", "ARCHIVED"]
    reason: str = Field(min_length=5, max_length=400)


RISK_FIELDS = ("asset", "scenario", "likelihood", "impact", "treatment", "control_ids")


def risk_key(payload):
    return payload_key({key: payload[key] for key in RISK_FIELDS},
                       unordered=("control_ids",), casefold=True)


def risk_rows(conn):
    rows = conn.execute(
        """SELECT r.id, r.actor_id, r.payload_json, r.created_at,
            s.status, s.revision FROM grc_records r
            LEFT JOIN grc_risk_state s ON r.id=s.risk_id
            WHERE r.kind='RISK' ORDER BY r.created_at, r.id""").fetchall()
    result = []
    for row in rows:
        payload = json.loads(row["payload_json"])
        result.append({"id": row["id"], "actor_id": row["actor_id"],
                       "created_at": row["created_at"], "payload": payload,
                       "status": row["status"] or "OPEN", "revision": row["revision"] or 0,
                       "inherent_score": payload["likelihood"] * payload["impact"]})
    return result


class ControlInput(StrictInput):
    control_id: str = Field(min_length=5, max_length=10)
    status: ControlStatus
    rationale: str = Field(min_length=3, max_length=600)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)
    risk_ids: list[str] = Field(default_factory=list, max_length=30)


class DpiaInput(StrictInput):
    special_category_at_scale: bool = False
    systematic_monitoring_at_scale: bool = False
    automated_significant_decisions: bool = False
    other_high_risk: bool | None = None


class GrantInput(StrictInput):
    resource_id: Literal["demo-domestic", "demo-transfer", "demo-gcp"]
    subject_ref: Literal["demo-1", "demo-2"]
    fields: list[Literal["name", "account", "health", "metric"]] = Field(min_length=1, max_length=4)
    reason: str = Field(min_length=5, max_length=400)


class GrantReviewInput(StrictInput):
    approved: bool
    reason: str = Field(min_length=5, max_length=400)
    minutes: int = Field(default=10, ge=1, le=30, strict=True)
    signed_scc_ref: str = Field(default="", max_length=200)
    annex_i_ref: str = Field(default="", max_length=200)
    annex_ii_ref: str = Field(default="", max_length=200)
    tia_ref: str = Field(default="", max_length=200)
    supplementary_measures_ref: str = Field(default="", max_length=200)
    onward_transfer_review_ref: str = Field(default="", max_length=200)


def install_grc_routes(app: FastAPI, db, resolve_principal):
    def require(request: Request, allowed=STAFF) -> Principal:
        principal = resolve_principal(request)
        if principal.role not in allowed:
            raise HTTPException(403, "Configured GRC staff role required")
        return principal

    def records(kind):
        conn = db()
        try:
            rows = conn.execute(
                "SELECT id, actor_id, payload_json, created_at FROM grc_records WHERE kind=? ORDER BY created_at, id",
                (kind,)).fetchall()
            return [{"id": row["id"], "actor_id": row["actor_id"],
                     "created_at": row["created_at"], "payload": json.loads(row["payload_json"])}
                    for row in rows]
        finally:
            conn.close()

    def save(kind, actor, payload, record_id=None):
        record_id = record_id or uuid4().hex
        created = utcnow().isoformat()
        conn = db()
        try:
            if kind == "RISK":
                lock_scope(conn, "grc-risk-workspace")
                for row in risk_rows(conn):
                    if row["status"] != "ARCHIVED" and risk_key(row["payload"]) == risk_key(payload):
                        duplicate(row["id"])
            elif kind in {"CONTROL_PROPOSAL", "DPIA_SCREEN"}:
                lock_scope(conn, f"grc:{kind}:{actor}")
                rows = conn.execute(
                    "SELECT id, payload_json FROM grc_records WHERE kind=? AND actor_id=?",
                    (kind, actor)).fetchall()
                for row in rows:
                    if kind == "CONTROL_PROPOSAL" and conn.execute(
                            "SELECT id FROM grc_records WHERE id=?", ("review-" + row["id"],)).fetchone():
                        continue
                    if payload_key(json.loads(row["payload_json"]),
                                   unordered=("evidence_refs", "risk_ids")) == payload_key(
                                       payload, unordered=("evidence_refs", "risk_ids")):
                        duplicate(row["id"])
            conn.execute("INSERT INTO grc_records (id, kind, actor_id, payload_json, created_at) VALUES (?,?,?,?,?)",
                         (record_id, kind, actor, json.dumps(payload), created))
            conn.commit()
        finally:
            conn.close()
        return {"id": record_id, "actor_id": actor, "created_at": created, "payload": payload}

    def register():
        reg = AssessmentRegister("Single synthetic portfolio ISMS")
        for row in records("RISK"):
            risk = RiskRecord(**row["payload"])
            reg.record_risk(risk)
        # Control proposals and reviews are independent append-only records.
        for row in records("CONTROL_REVIEW"):
            reg.assess(ControlAssessment(**(row["payload"] | {
                "status": ControlStatus(row["payload"]["status"])
            })))
        return reg

    def lookup_grant(grant_id):
        conn = db()
        try:
            row = conn.execute("SELECT * FROM grc_grants WHERE id=?", (grant_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Grant request not found")
            item = dict(row)
            item["scope"] = json.loads(item.pop("scope_json"))
            item["review"] = json.loads(item.pop("review_json"))
            return item
        finally:
            conn.close()

    def update_grant(grant_id, old_status, new_status, reviewer, review, expiry):
        conn = db()
        try:
            cursor = conn.execute(
                "UPDATE grc_grants SET status=?, reviewer_id=?, review_json=?, expires_at=? WHERE id=? AND status=?",
                (new_status, reviewer, json.dumps(review), expiry, grant_id, old_status))
            if cursor.rowcount != 1:
                raise HTTPException(409, "Grant state changed; reload before retrying")
            conn.commit()
        finally:
            conn.close()

    @app.get("/api/grc/status")
    def grc_status(request: Request):
        principal = require(request)
        return {"role": principal.role.value, "actor_id": principal.actor_id,
                "synthetic_only": True,
                "resources": [{"id": key, "provider": value.provider,
                               "origin": value.origin, "destination": value.destination}
                              for key, value in RESOURCES.items()],
                "classifications": {key: value.value for key, value in classify_fields(ROWS[0], SCHEMA).items()},
                "allowed_fields": sorted(ALLOWED_FIELDS)}

    @app.get("/api/grc/iso")
    def iso_register(request: Request):
        require(request)
        reg = register()
        conn = db()
        try:
            risks = risk_rows(conn)
        finally:
            conn.close()
        groups = {}
        for risk in risks:
            key = risk_key(risk["payload"])
            if risk["status"] != "ARCHIVED":
                groups.setdefault(key, []).append(risk["id"])
        for risk in risks:
            related = groups.get(risk_key(risk["payload"]), []) if risk["status"] != "ARCHIVED" else []
            risk["duplicate_of"] = related[0] if related and related[0] != risk["id"] else None
        return {"scope": reg.scope, "controls": reg.statement_of_applicability(),
                "risks": risks, "proposals": records("CONTROL_PROPOSAL"),
                "reviews": records("CONTROL_REVIEW")}

    @app.post("/api/grc/risks")
    def add_risk(payload: RiskInput, request: Request):
        actor = require(request, REQUESTERS)
        risk_id = uuid4().hex
        try:
            risk = RiskRecord(risk_id=risk_id, owner=actor.actor_id, **payload.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return save("RISK", actor.actor_id, risk.__dict__, risk_id)

    def change_risk(risk_id, actor, expected_revision, *, update=None, state=None, reason=""):
        conn = db()
        try:
            lock_scope(conn, "grc-risk-workspace")
            rows = risk_rows(conn)
            row = next((item for item in rows if item["id"] == risk_id), None)
            if row is None:
                raise HTTPException(404, "Risk not found")
            if row["actor_id"] != actor.actor_id and actor.role != ActorRole.ADMIN:
                raise HTTPException(403, "Risk owner or administrator required")
            if expected_revision != row["revision"]:
                raise HTTPException(409, "Risk changed. Refresh the register before editing.")
            old_payload = row["payload"]
            status = state or row["status"]
            updated = old_payload
            if update is not None:
                if row["status"] == "ARCHIVED":
                    raise HTTPException(409, "Restore the archived risk before editing.")
                try:
                    updated = RiskRecord(risk_id=risk_id, owner=old_payload["owner"],
                                         **update).__dict__
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
            if (update is not None or (row["status"] == "ARCHIVED" and status != "ARCHIVED")):
                for other in rows:
                    if other["id"] != risk_id and other["status"] != "ARCHIVED" and risk_key(other["payload"]) == risk_key(updated):
                        duplicate(other["id"])
            if status == row["status"] and risk_key(old_payload) == risk_key(updated):
                return row
            revision = row["revision"] + 1
            conn.execute("UPDATE grc_records SET payload_json=? WHERE id=? AND kind='RISK'",
                         (json.dumps(updated), risk_id))
            conn.execute(
                "INSERT INTO grc_risk_state (risk_id, status, revision) VALUES (?,?,?) "
                "ON CONFLICT(risk_id) DO UPDATE SET status=excluded.status, revision=excluded.revision",
                (risk_id, status, revision))
            history = {"risk_id": risk_id, "revision": revision, "previous": old_payload,
                       "current": updated, "previous_status": row["status"],
                       "status": status, "reason": reason or "Risk assessment edited"}
            conn.execute("INSERT INTO grc_records (id, kind, actor_id, payload_json, created_at) VALUES (?,?,?,?,?)",
                         (uuid4().hex, "RISK_REVISION", actor.actor_id, json.dumps(history), utcnow().isoformat()))
            conn.commit()
            return row | {"payload": updated, "status": status, "revision": revision,
                          "inherent_score": updated["likelihood"] * updated["impact"]}
        finally:
            conn.close()

    @app.post("/api/grc/risks/{risk_id}/edit")
    def edit_risk(risk_id: str, payload: RiskUpdate, request: Request):
        actor = require(request, REQUESTERS)
        return change_risk(risk_id, actor, payload.revision,
                           update=payload.model_dump(exclude={"revision"}))

    @app.post("/api/grc/risks/{risk_id}/status")
    def set_risk_status(risk_id: str, payload: RiskLifecycle, request: Request):
        actor = require(request, REQUESTERS)
        return change_risk(risk_id, actor, payload.revision, state=payload.status, reason=payload.reason)

    @app.get("/api/grc/risks/{risk_id}/history")
    def risk_history(risk_id: str, request: Request):
        require(request)
        return [row for row in records("RISK_REVISION") if row["payload"]["risk_id"] == risk_id]

    @app.post("/api/grc/controls")
    def propose_control(payload: ControlInput, request: Request):
        actor = require(request, REQUESTERS)
        reg = register()
        # Reviewer identity is set only after review; use a placeholder for validation.
        try:
            entry = ControlAssessment(payload.control_id, payload.status, payload.rationale,
                                      actor.actor_id, tuple(payload.evidence_refs), "pending-review",
                                      tuple(payload.risk_ids))
            reg.assess(entry)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return save("CONTROL_PROPOSAL", actor.actor_id, payload.model_dump(mode="json"))

    @app.post("/api/grc/controls/{proposal_id}/review")
    def review_control(proposal_id: str, request: Request):
        actor = require(request, REVIEWERS)
        proposal = next((item for item in records("CONTROL_PROPOSAL") if item["id"] == proposal_id), None)
        if not proposal:
            raise HTTPException(404, "Control proposal not found")
        if proposal["actor_id"] == actor.actor_id:
            raise HTTPException(403, "Independent reviewer required")
        review_id = "review-" + proposal_id
        if any(item["id"] == review_id for item in records("CONTROL_REVIEW")):
            raise HTTPException(409, "Proposal already reviewed")
        data = proposal["payload"] | {"owner": proposal["actor_id"], "reviewer": actor.actor_id}
        try:
            register().assess(ControlAssessment(**(data | {"status": ControlStatus(data["status"])})))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # Unique deterministic record ID prevents duplicate approval.
        return save("CONTROL_REVIEW", actor.actor_id, data, review_id)

    @app.post("/api/grc/dpia")
    def screen_dpia(payload: DpiaInput, request: Request):
        actor = require(request)
        data = payload.model_dump()
        return save("DPIA_SCREEN", actor.actor_id, data | {"outcome": dpia_screen(**data)})

    @app.get("/api/grc/dpia")
    def list_dpia(request: Request):
        actor = require(request)
        return [row for row in records("DPIA_SCREEN") if row["actor_id"] == actor.actor_id
                or actor.role in REVIEWERS]

    @app.post("/api/grc/grants")
    def request_grant(payload: GrantInput, request: Request):
        actor = require(request, REQUESTERS)
        grant_id = uuid4().hex
        conn = db()
        try:
            lock_scope(conn, f"grc-grants:{actor.actor_id}")
            current = conn.execute(
                "SELECT id, scope_json, status, expires_at FROM grc_grants WHERE actor_id=? AND status IN ('PENDING','APPROVED')",
                (actor.actor_id,)).fetchall()
            key = payload_key(payload.model_dump(), unordered=("fields",))
            for row in current:
                if row["status"] == "APPROVED" and datetime.fromisoformat(row["expires_at"]) <= utcnow():
                    continue
                if payload_key(json.loads(row["scope_json"]), unordered=("fields",)) == key:
                    duplicate(row["id"])
            conn.execute(
                "INSERT INTO grc_grants (id, actor_id, scope_json, status, reviewer_id, review_json, expires_at, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (grant_id, actor.actor_id, payload.model_dump_json(), "PENDING", "", "{}", "", utcnow().isoformat()))
            conn.commit()
        finally:
            conn.close()
        return lookup_grant(grant_id)

    @app.get("/api/grc/grants")
    def list_grants(request: Request):
        actor = require(request)
        conn = db()
        try:
            if actor.role in REVIEWERS:
                rows = conn.execute("SELECT id FROM grc_grants ORDER BY created_at DESC LIMIT 100").fetchall()
            else:
                rows = conn.execute("SELECT id FROM grc_grants WHERE actor_id=? ORDER BY created_at DESC LIMIT 100",
                                    (actor.actor_id,)).fetchall()
        finally:
            conn.close()
        return [lookup_grant(row["id"]) for row in rows]

    @app.post("/api/grc/grants/{grant_id}/review")
    def approve_grant(grant_id: str, payload: GrantReviewInput, request: Request):
        actor = require(request, REVIEWERS)
        item = lookup_grant(grant_id)
        if item["actor_id"] == actor.actor_id:
            raise HTTPException(403, "Independent reviewer required")
        if item["status"] != "PENDING":
            raise HTTPException(409, "Only pending requests may be reviewed")
        scope = item["scope"]
        resource = RESOURCES[scope["resource_id"]]
        expiry = utcnow() + timedelta(minutes=payload.minutes)
        evidence = payload.model_dump()
        if payload.approved and resource.origin != resource.destination:
            # Fixed controller-to-processor synthetic scenario; require evidence references.
            keys = ("signed_scc_ref", "annex_i_ref", "annex_ii_ref", "tia_ref",
                    "supplementary_measures_ref", "onward_transfer_review_ref")
            if not all(evidence[key].strip() for key in keys):
                raise HTTPException(422, "SCC/TIA evidence references are required for this demo transfer")
            evidence["module"] = scc_module("CONTROLLER", "PROCESSOR")
        update_grant(grant_id, "PENDING", "APPROVED" if payload.approved else "DENIED",
                     actor.actor_id, evidence, expiry.isoformat())
        return lookup_grant(grant_id)

    @app.post("/api/grc/grants/{grant_id}/revoke")
    def revoke_grant(grant_id: str, request: Request):
        actor = require(request, REVIEWERS)
        item = lookup_grant(grant_id)
        if item["status"] != "APPROVED":
            raise HTTPException(409, "Grant is not approved")
        update_grant(grant_id, "APPROVED", "REVOKED", item["reviewer_id"],
                     item["review"] | {"revoked_by": actor.actor_id, "revoked_at": utcnow().isoformat()},
                     item["expires_at"])
        return lookup_grant(grant_id)

    @app.post("/api/grc/grants/{grant_id}/extract")
    def extract_grant(grant_id: str, request: Request):
        actor = require(request, REQUESTERS)
        item = lookup_grant(grant_id)
        if item["actor_id"] != actor.actor_id:
            raise HTTPException(404, "Grant request not found")
        if item["status"] != "APPROVED":
            raise HTTPException(403, "Approved current grant required")
        scope = item["scope"]
        resource = RESOURCES[scope["resource_id"]]
        fields = frozenset(scope["fields"])
        expiry = datetime.fromisoformat(item["expires_at"])
        grant = Grant(actor.actor_id, resource.resource_id, "SANITIZED_EXTRACT",
                      PURPOSE, scope["subject_ref"], fields, expiry, item["reviewer_id"])
        reviews = {}
        if resource.origin != resource.destination:
            e = item["review"]
            reviews[resource.resource_id] = TransferReview(
                resource.resource_id, resource.origin, resource.destination, PURPOSE, fields,
                "CONTROLLER", "PROCESSOR", e["module"], e["signed_scc_ref"], e["annex_i_ref"],
                e["annex_ii_ref"], e["tia_ref"], e["supplementary_measures_ref"],
                e["onward_transfer_review_ref"], item["reviewer_id"], True, expiry)
        ledger = AuditLedger()
        service = ExtractionService(RESOURCES, [grant], ledger, reviews)
        try:
            output = service.extract(actor, resource_id=resource.resource_id, purpose=PURPOSE,
                                     subject_ref=scope["subject_ref"], fields=fields)
        except AccessDenied as exc:
            raise HTTPException(403, str(exc)) from exc
        # Persist evidence, not the extracted payload. This is not encrypted delivery.
        save("EXTRACTION", actor.actor_id, {"grant_id": grant_id, "events": ledger.events,
                                           "audit_integrity": ledger.verify_integrity()})
        return output

    @app.get("/api/grc/evidence")
    def extraction_evidence(request: Request):
        actor = require(request)
        return [item for item in records("EXTRACTION") if item["actor_id"] == actor.actor_id
                or actor.role in REVIEWERS]
