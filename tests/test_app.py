from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import app

@pytest.fixture
def client(monkeypatch):
    import app as module
    # Trusted identity fixture; no client-provided role can establish authority.
    monkeypatch.setattr(module, "current_user", lambda request: {"id": "google:test-reviewer"})
    monkeypatch.setattr(module, "SESSION_SECRET", "test-only-secret-" * 4)
    monkeypatch.setenv("GRC_ROLE_ASSIGNMENTS", '{"google:test-reviewer":"LEGAL_REVIEWER"}')
    # Enter the lifespan context so startup migrations run before requests.
    with TestClient(app) as test_client:
        yield test_client


def email():
    return f"{uuid4().hex[:10]}@example.com"


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_access_dsr_produces_verified_response_package(client):
    subject = email()
    r = client.post(
        "/api/cases",
        json={
            "subject_email": subject,
            "request_type": "ACCESS",
            "jurisdiction": "GDPR",
            "assurance_level": 3,
        },
    )
    assert r.status_code == 200
    case = r.json()
    assert case["status"] == "FULFILLED"
    assert case["audit_integrity"] is True
    assert case["response_package"]["data"]
    assert all(
        item["data"].get("email") == subject
        for item in case["response_package"]["data"]
    )


def test_identity_failure(client):
    r = client.post(
        "/api/cases",
        json={
            "subject_email": email(),
            "request_type": "ERASURE",
            "jurisdiction": "GDPR",
            "assurance_level": 1,
        },
    )
    assert r.status_code == 200
    assert r.json()["status"] == "REJECTED_UNVERIFIED"


def test_legal_review_approval_and_rejection_are_recorded(client):
    subject = email()
    r = client.post(
        "/api/cases",
        json={
            "subject_email": subject,
            "request_type": "ERASURE",
            "jurisdiction": "GDPR",
            "assurance_level": 3,
        },
    )
    assert r.status_code == 200
    case_id = r.json()["id"]

    rejected = client.post(
        f"/api/cases/{case_id}/approvals",
        json={
            "action": "LEGAL_REVIEW",
            "role": "PRIVACY_ANALYST",
            "approved": True,
            "reason": "Attempted approval by analyst",
        },
    )
    assert rejected.status_code == 403

    approved = client.post(
        f"/api/cases/{case_id}/approvals",
        json={
            "action": "LEGAL_REVIEW",
            "role": "LEGAL_REVIEWER",
            "approved": True,
            "reason": "Reviewed retention conflict",
        },
    )
    assert approved.status_code == 200
    assert approved.json()["approved"] is True

    evidence = client.get(f"/api/cases/{case_id}/evidence")
    assert evidence.status_code == 200
    assert evidence.json()["audit_integrity"] is True
    events = [item["event"] for item in evidence.json()["events"]]
    assert "APPROVAL_REQUESTED" in events
    assert "APPROVAL_DECISION" in events


def test_processor_propagation_exposes_ack_and_failure_states(client):
    r = client.post(
        "/api/cases",
        json={
            "subject_email": email(),
            "request_type": "ERASURE",
            "jurisdiction": "GDPR",
            "assurance_level": 3,
        },
    )
    case_id = r.json()["id"]
    if r.json()["status"] == "ESCALATED":
        approved = client.post(
            f"/api/cases/{case_id}/approvals",
            json={
                "action": "LEGAL_REVIEW",
                "role": "LEGAL_REVIEWER",
                "approved": True,
                "reason": "Test approval for controlled processor propagation",
            },
        )
        assert approved.status_code == 200
        assert approved.json()["approved"] is True
    propagated = client.post(f"/api/cases/{case_id}/processors")
    assert propagated.status_code == 200
    results = propagated.json()
    assert len(results) == 2
    assert any(item["verified"] is True for item in results)
    assert any(item["verified"] is False for item in results)

    evidence = client.get(f"/api/cases/{case_id}/evidence").json()
    assert evidence["audit_integrity"] is True
    assert any(
        item["event"] == "PROCESSOR_PROPAGATION_RESULT"
        for item in evidence["events"]
    )


def test_duplicate_dsr_is_rejected(client):
    subject = email()
    payload = {
        "subject_email": subject,
        "request_type": "ERASURE",
        "jurisdiction": "GDPR",
        "assurance_level": 3,
    }
    first = client.post("/api/cases", json=payload)
    assert first.status_code == 200
    second = client.post("/api/cases", json=payload)
    assert second.status_code == 409
    assert "Duplicate DSR detected" in second.json()["detail"]


def test_consent_withdrawal_uses_propagation_engine_and_persists_evidence(client):
    subject = email()
    r = client.post(
        "/api/consents",
        json={
            "subject_email": subject,
            "purpose": "marketing",
            "data_categories": ["email", "phone"],
        },
    )
    assert r.status_code == 200
    assert r.json()["audit_integrity"] is True
    consent_id = r.json()["consent_id"]

    withdrawn = client.post(f"/api/consents/{consent_id}/withdraw")
    assert withdrawn.status_code == 200
    body = withdrawn.json()
    assert body["status"] == "WITHDRAWN"
    assert body["audit_integrity"] is True
    assert {item["system"] for item in body["propagation"]} == {
        "CRM",
        "Email Provider",
    }
    assert all(item["verified"] for item in body["propagation"])

    evidence = client.get(f"/api/consents/{consent_id}/evidence")
    assert evidence.status_code == 200
    assert evidence.json()["audit_integrity"] is True
    assert any(
        item["event"] == "CONSENT_PROPAGATION"
        for item in evidence.json()["events"]
    )

def test_processor_propagation_uses_case_request_action(client):
    r = client.post("/api/cases", json={"subject_email": email(), "request_type": "ERASURE", "jurisdiction": "GDPR", "assurance_level": 3})
    assert r.status_code == 200
    case_id = r.json()["id"]
    if r.json()["status"] == "ESCALATED":
        approved = client.post(
            f"/api/cases/{case_id}/approvals",
            json={
                "action": "LEGAL_REVIEW",
                "role": "LEGAL_REVIEWER",
                "approved": True,
                "reason": "Retention conflict reviewed in test",
            },
        )
        assert approved.status_code == 200
        assert approved.json()["approved"] is True
    results = client.post(f"/api/cases/{case_id}/processors")
    assert results.status_code == 200
    assert {item["action"] for item in results.json()} == {"ERASE"}


def test_access_case_processor_action_is_export(client):
    r = client.post("/api/cases", json={"subject_email": email(), "request_type": "ACCESS", "jurisdiction": "GDPR", "assurance_level": 3})
    assert r.status_code == 200
    results = client.post(f"/api/cases/{r.json()['id']}/processors")
    assert results.status_code == 200
    assert {item["action"] for item in results.json()} == {"EXPORT"}


def test_processor_propagation_blocked_for_rejected_case(client):
    r = client.post("/api/cases", json={"subject_email": email(), "request_type": "ERASURE", "jurisdiction": "GDPR", "assurance_level": 1})
    assert r.status_code == 200
    assert client.post(f"/api/cases/{r.json()['id']}/processors").status_code == 409


def test_audit_tampering_is_detected(client):
    import json
    import app as app_module
    r = client.post("/api/cases", json={"subject_email": email(), "request_type": "ERASURE", "jurisdiction": "GDPR", "assurance_level": 3})
    assert r.status_code == 200
    case_id = r.json()["id"]
    conn = app_module.db()
    row = conn.execute("SELECT audit_json FROM cases WHERE id=?", (case_id,)).fetchone()
    events = json.loads(row["audit_json"])
    events[0]["event"] = "TAMPERED"
    conn.execute("UPDATE cases SET audit_json=? WHERE id=?", (json.dumps(events), case_id))
    conn.commit()
    conn.close()
    assert client.get(f"/api/cases/{case_id}/evidence").json()["audit_integrity"] is False



def test_approved_legal_review_unlocks_escalated_case_for_execution(client):
    subject = email()
    created = client.post("/api/cases", json={"subject_email": subject, "request_type": "ERASURE", "jurisdiction": "GDPR", "assurance_level": 3})
    assert created.status_code == 200
    case_id = created.json()["id"]
    assert created.json()["status"] == "ESCALATED"

    denied = client.post(f"/api/cases/{case_id}/approvals", json={"action": "LEGAL_REVIEW", "role": "PRIVACY_ANALYST", "approved": True, "reason": "Not authorised"})
    assert denied.status_code == 403

    approved = client.post(f"/api/cases/{case_id}/approvals", json={"action": "LEGAL_REVIEW", "role": "LEGAL_REVIEWER", "approved": True, "reason": "Retention conflict reviewed"})
    assert approved.status_code == 200
    assert approved.json()["approved"] is True

    detail = client.get(f"/api/cases/{case_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "APPROVED_FOR_EXECUTION"
    propagated = client.post(f"/api/cases/{case_id}/processors")
    assert propagated.status_code == 200
    assert {item["action"] for item in propagated.json()} == {"ERASE"}



def test_anonymous_users_cannot_access_each_others_cases_or_consents():
    import app as app_module

    with TestClient(app_module.app) as owner_client:
        created_case = owner_client.post(
            "/api/cases",
            json={"subject_email": email(), "request_type": "ACCESS", "jurisdiction": "GDPR", "assurance_level": 3},
        )
        assert created_case.status_code == 200
        case_id = created_case.json()["id"]

        created_consent = owner_client.post(
            "/api/consents",
            json={"subject_email": email(), "purpose": "marketing", "data_categories": ["email"]},
        )
        assert created_consent.status_code == 200
        consent_id = created_consent.json()["consent_id"]

        with TestClient(app_module.app) as other_client:
            assert other_client.get(f"/api/cases/{case_id}").status_code == 404
            assert other_client.get(f"/api/cases/{case_id}/evidence").status_code == 404
            assert other_client.post(f"/api/consents/{consent_id}/withdraw").status_code == 404
            assert other_client.get(f"/api/consents/{consent_id}/evidence").status_code == 404
            assert all(item["id"] != case_id for item in other_client.get("/api/cases").json())
            assert all(item["id"] != consent_id for item in other_client.get("/api/consents").json())


def test_case_record_survives_application_client_restart():
    import app as app_module

    subject = email()
    with TestClient(app_module.app) as first_client:
        created = first_client.post(
            "/api/cases",
            json={"subject_email": subject, "request_type": "ACCESS", "jurisdiction": "GDPR", "assurance_level": 3},
        )
        assert created.status_code == 200
        case_id = created.json()["id"]

    # A new application lifespan represents a restart. The DB record should still exist.
    with TestClient(app_module.app) as restarted_client:
        conn = app_module.db()
        try:
            persisted = conn.execute("SELECT id FROM cases WHERE id=?", (case_id,)).fetchone()
        finally:
            conn.close()
        assert persisted is not None

        # The new anonymous session must not inherit the previous visitor's case.
        assert restarted_client.get(f"/api/cases/{case_id}").status_code == 404

def test_consent_record_survives_application_client_restart():
    import app as app_module

    subject = email()
    with TestClient(app_module.app) as first_client:
        created = first_client.post(
            "/api/consents",
            json={"subject_email": subject, "purpose": "marketing", "data_categories": ["email"]},
        )
        assert created.status_code == 200
        consent_id = created.json()["consent_id"]

    # Reopening the app should not erase a consent row stored in the database.
    with TestClient(app_module.app) as restarted_client:
        conn = app_module.db()
        try:
            persisted = conn.execute("SELECT id FROM consents WHERE id=?", (consent_id,)).fetchone()
        finally:
            conn.close()
        assert persisted is not None
        # The new visitor session must not inherit access to the previous visitor's consent.
        assert restarted_client.post(f"/api/consents/{consent_id}/withdraw").status_code == 404

def test_login_required_blocks_case_and_consent_apis(monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "REQUIRE_LOGIN", True)
    with TestClient(app_module.app) as login_client:
        me = login_client.get("/api/me")
        assert me.status_code == 200
        assert me.json()["login_required"] is True
        assert me.json()["authenticated"] is False
        assert me.json()["tracking_id"] is None
        assert login_client.get("/api/cases").status_code == 401
        assert login_client.get("/api/consents").status_code == 401



def test_legal_decision_record_requires_identity_for_fulfilment(client):
    response = client.post("/api/legal-decisions", json={
        "framework": "GDPR", "request_type": "ERASURE",
        "processing_purpose": "Customer account administration",
        "identity_verified": False, "legal_hold_present": False,
        "proposed_outcome": "FULFIL",
        "reasoning": "Identity has not been sufficiently verified.",
    })
    assert response.status_code == 422


def test_legal_decision_record_blocks_unexplained_legal_hold(client):
    response = client.post("/api/legal-decisions", json={
        "framework": "BOTH", "request_type": "ERASURE",
        "processing_purpose": "Account closure", "identity_verified": True,
        "legal_hold_present": True, "exception_or_retention_basis": "",
        "proposed_outcome": "FULFIL",
        "reasoning": "The proposed action requires review against a potential hold.",
    })
    assert response.status_code == 422


def test_legal_decision_record_persists_with_human_review_flag(client):
    response = client.post("/api/legal-decisions", json={
        "framework": "DPDP", "request_type": "ACCESS",
        "processing_purpose": "Responding to a data principal request",
        "identity_verified": True, "proposed_outcome": "ESCALATE",
        "reasoning": "The applicable scope and available records require a reviewer to confirm.",
        "legal_references": "Confirm relevant Act provisions and commencement status.",
    })
    assert response.status_code == 200
    assert response.json()["review_status"] == "DRAFT_FOR_HUMAN_REVIEW"
    records = client.get("/api/legal-decisions")
    assert records.status_code == 200
    assert any(item["id"] == response.json()["id"] for item in records.json())


def test_vendor_risk_assessment_returns_transparent_risk_and_actions(client):
    response = client.post("/api/vendor-assessments", json={
        "vendor_name": "Demo CRM Vendor", "framework": "BOTH",
        "service_description": "Hosts customer relationship management records",
        "data_sensitivity": 5, "data_volume": 5, "access_privilege": 4,
        "cross_border": True, "subprocessors": True, "incident_history": 4,
        "security_maturity": 1, "contract_controls": 1,
        "retention_controls": 2, "rights_support": 1,
        "safeguards": ["Encryption evidence"], "reviewer_notes": "Evidence still required",
    })
    assert response.status_code == 200
    body = response.json()
    assert 0 <= body["residual_score"] <= body["inherent_score"] <= 100
    assert body["residual_band"] in {"LOW", "MODERATE", "HIGH", "CRITICAL"}
    assert body["review_status"] == "HUMAN_REVIEW_REQUIRED"
    assert any("contract" in item.lower() for item in body["recommended_actions"])
    saved = client.get("/api/vendor-assessments")
    assert saved.status_code == 200
    assert any(item["id"] == body["id"] for item in saved.json())


def test_legal_decision_can_be_linked_to_owned_dsr_case(client):
    created = client.post("/api/cases", json={
        "subject_email": email(), "request_type": "ERASURE",
        "jurisdiction": "GDPR", "assurance_level": 3,
    })
    assert created.status_code == 200
    case = created.json()
    response = client.post("/api/legal-decisions", json={
        "case_id": case["id"], "framework": "GDPR", "request_type": "ERASURE",
        "processing_purpose": "Account administration and legal compliance",
        "identity_verified": True, "legal_hold_present": False,
        "proposed_outcome": "ESCALATE",
        "reasoning": "Retention scope and any applicable exception need a documented legal review.",
        "legal_references": "Verify GDPR Article 17 and any applicable Article 17(3) exception.",
    })
    assert response.status_code == 200
    body = response.json()
    assert body["case_id"] == case["id"]
    assert body["linked_case"]["status"] == case["status"]
    assert "does not execute" in body["notice"]
    listed = client.get("/api/legal-decisions")
    assert any(item["id"] == body["id"] and item["case_id"] == case["id"] for item in listed.json())


def test_legal_decision_link_rejects_mismatched_request_type(client):
    created = client.post("/api/cases", json={
        "subject_email": email(), "request_type": "ERASURE",
        "jurisdiction": "GDPR", "assurance_level": 3,
    })
    response = client.post("/api/legal-decisions", json={
        "case_id": created.json()["id"], "framework": "GDPR", "request_type": "ACCESS",
        "processing_purpose": "Account administration",
        "identity_verified": True, "proposed_outcome": "ESCALATE",
        "reasoning": "The request type must stay consistent with the linked case.",
    })
    assert response.status_code == 422
    assert "must match linked case" in response.json()["detail"]


def test_legal_decision_cannot_link_to_another_anonymous_users_case():
    with TestClient(app) as owner_client:
        created = owner_client.post("/api/cases", json={
            "subject_email": email(), "request_type": "ERASURE",
            "jurisdiction": "GDPR", "assurance_level": 3,
        })
        case_id = created.json()["id"]
        with TestClient(app) as other_client:
            response = other_client.post("/api/legal-decisions", json={
                "case_id": case_id, "framework": "GDPR", "request_type": "ERASURE",
                "processing_purpose": "Account administration",
                "identity_verified": True, "proposed_outcome": "ESCALATE",
                "reasoning": "Attempting to link another visitor's case must be rejected.",
            })
            assert response.status_code == 404
