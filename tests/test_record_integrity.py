from uuid import uuid4

from fastapi.testclient import TestClient

import app as module
from test_grc_workspace import staff, h


def test_risk_duplicate_edit_and_archive(staff):
    data = {"asset": "demo " + uuid4().hex, "scenario": "unauthorised access",
            "likelihood": 4, "impact": 5, "treatment": "restrict access",
            "control_ids": ["A.5.15", "A.5.18"]}
    r = staff.post("/api/grc/risks", headers=h("analyst"), json=data)
    assert r.status_code == 200, r.text
    risk_id = r.json()["id"]
    path = "/api/grc/risks/" + risk_id
    again = staff.post("/api/grc/risks", headers=h("analyst"),
                       json=data | {"control_ids": list(reversed(data["control_ids"]))})
    assert again.status_code == 409
    assert risk_id in again.json()["detail"]
    edit = data | {"revision": 0, "likelihood": 3}
    assert staff.post(path + "/edit", headers=h("reviewer"), json=edit).status_code == 403
    edited = staff.post(path + "/edit", headers=h("analyst"), json=edit)
    assert edited.status_code == 200, edited.text
    assert edited.json()["inherent_score"] == 15
    assert staff.post(path + "/edit", headers=h("analyst"), json=edit).status_code == 409
    archived = staff.post(path + "/status", headers=h("analyst"), json={
        "status": "ARCHIVED", "revision": 1, "reason": "synthetic exercise complete"})
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "ARCHIVED"
    history = staff.get(path + "/history", headers=h("analyst")).json()
    assert len(history) == 2
    rows = staff.get("/api/grc/iso", headers=h("analyst")).json()["risks"]
    assert any(row["id"] == risk_id and row["status"] == "ARCHIVED" for row in rows)


def test_active_consent_duplicate_rejected_and_new_consent_after_withdrawal():
    with TestClient(module.app) as client:
        data = {"subject_email": uuid4().hex + "@example.com", "purpose": "training",
                "data_categories": ["email", "phone"]}
        first = client.post("/api/consents", json=data)
        assert first.status_code == 200, first.text
        assert client.post("/api/consents", json=data | {
            "data_categories": ["phone", "email"]}).status_code == 409
        assert client.post("/api/consents/" + first.json()["consent_id"] + "/withdraw").status_code == 200
        assert client.post("/api/consents", json=data).status_code == 200


def test_duplicate_grant_is_rejected(staff):
    data = {"resource_id": "demo-gcp", "subject_ref": "demo-2",
            "fields": ["name", "metric"], "reason": "test " + uuid4().hex}
    first = staff.post("/api/grc/grants", headers=h("analyst"), json=data)
    assert first.status_code == 200, first.text
    assert staff.post("/api/grc/grants", headers=h("analyst"),
                      json=data | {"fields": ["metric", "name"]}).status_code == 409
