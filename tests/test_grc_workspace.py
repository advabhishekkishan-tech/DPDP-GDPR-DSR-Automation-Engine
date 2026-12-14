from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app as module


@pytest.fixture
def staff(monkeypatch):
    identities = {"analyst": "PRIVACY_ANALYST", "reviewer": "LEGAL_REVIEWER",
                  "admin": "ADMIN"}
    import json
    monkeypatch.setenv("GRC_ROLE_ASSIGNMENTS", json.dumps({"google:" + k: v for k, v in identities.items()}))
    monkeypatch.setattr(module, "SESSION_SECRET", "test-only-secret-" * 4)
    # This identity injection exists only in tests; production uses OAuth sessions.
    monkeypatch.setattr(module, "current_user", lambda req: (
        {"id": "google:" + req.headers["x-test-identity"]}
        if "x-test-identity" in req.headers else None))
    with TestClient(module.app) as client:
        yield client


def h(role):
    return {"x-test-identity": role}


def test_workspace_requires_staff(staff):
    assert staff.get("/api/grc/status").status_code == 401
    assert staff.get("/api/grc/status", headers=h("unknown")).status_code == 403
    assert staff.get("/api/grc/status", headers=h("analyst")).json()["role"] == "PRIVACY_ANALYST"


def test_existing_approval_cannot_claim_client_role(staff):
    case = staff.post("/api/cases", json={"subject_email": uuid4().hex + "@example.com",
                      "request_type": "ERASURE", "jurisdiction": "GDPR", "assurance_level": 3}).json()
    r = staff.post("/api/cases/" + case["id"] + "/approvals",
                   headers=h("analyst"), json={"action": "LEGAL_REVIEW", "role": "ADMIN",
                                               "approved": True, "reason": "attempt"})
    assert r.status_code == 403


def test_iso_persistence_and_independent_review(staff):
    risk = staff.post("/api/grc/risks", headers=h("analyst"), json={
        "asset": "demo database", "scenario": "unauthorised access", "likelihood": 4,
        "impact": 5, "treatment": "restrict access", "control_ids": ["A.5.15"]})
    assert risk.status_code == 200, risk.text
    proposal = staff.post("/api/grc/controls", headers=h("analyst"), json={
        "control_id": "A.5.15", "status": "PARTIAL", "rationale": "synthetic assessment",
        "risk_ids": [risk.json()["id"]]})
    assert proposal.status_code == 200, proposal.text
    path = "/api/grc/controls/" + proposal.json()["id"] + "/review"
    assert staff.post(path, headers=h("analyst"), json={}).status_code == 403
    assert staff.post(path, headers=h("reviewer"), json={}).status_code == 200
    assert staff.post(path, headers=h("reviewer"), json={}).status_code == 409
    data = staff.get("/api/grc/iso", headers=h("analyst")).json()
    assert len(data["controls"]) == 93
    assert any(x["status"] == "PARTIAL" and x["control_id"] == "A.5.15" for x in data["controls"])
    assert any(x["id"] == risk.json()["id"] for x in data["risks"])


def new_grant(staff, resource="demo-domestic", actor="analyst"):
    r = staff.post("/api/grc/grants", headers=h(actor), json={
        "resource_id": resource, "subject_ref": "demo-1",
        "fields": ["name", "metric"], "reason": "synthetic audit"})
    assert r.status_code == 200, r.text
    return "/api/grc/grants/" + r.json()["id"]


def test_grant_scope_review_and_revocation(staff):
    path = new_grant(staff)
    assert staff.post(path + "/extract", headers=h("analyst")).status_code == 403
    assert staff.post(path + "/review", headers=h("analyst"), json={
        "approved": True, "reason": "self review"}).status_code == 403
    assert staff.post(path + "/review", headers=h("reviewer"), json={
        "approved": True, "reason": "demo review"}).status_code == 200
    assert staff.post(path + "/extract", headers=h("admin")).status_code == 404
    data = staff.post(path + "/extract", headers=h("analyst")).json()
    assert data["records"] == [{"name": "[REDACTED]", "metric": 7}]
    assert data["synthetic"] is True
    assert staff.get("/api/grc/evidence", headers=h("analyst")).json()
    assert staff.post(path + "/revoke", headers=h("reviewer")).status_code == 200
    assert staff.post(path + "/extract", headers=h("analyst")).status_code == 403


def test_admin_cannot_self_approve(staff):
    path = new_grant(staff, actor="admin")
    assert staff.post(path + "/review", headers=h("admin"), json={
        "approved": True, "reason": "self review"}).status_code == 403


def test_cross_border_requires_scc_evidence(staff):
    path = new_grant(staff, resource="demo-transfer")
    body = {"approved": True, "reason": "demo review"}
    assert staff.post(path + "/review", headers=h("reviewer"), json=body).status_code == 422
    body.update({key: "synthetic-ref" for key in (
        "signed_scc_ref", "annex_i_ref", "annex_ii_ref", "tia_ref",
        "supplementary_measures_ref", "onward_transfer_review_ref")})
    assert staff.post(path + "/review", headers=h("reviewer"), json=body).status_code == 200
    assert staff.post(path + "/extract", headers=h("analyst")).status_code == 200


def test_dpia_screen_is_persisted(staff):
    data = staff.post("/api/grc/dpia", headers=h("analyst"),
                      json={"special_category_at_scale": True})
    assert data.status_code == 200
    assert data.json()["payload"]["outcome"] == "DPIA_REVIEW_REQUIRED"
    assert any(item["id"] == data.json()["id"] for item in staff.get("/api/grc/dpia", headers=h("analyst")).json())
