from pathlib import Path
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

import app as module


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setattr(module, "REQUIRE_LOGIN", True)
    def no_db():
        raise AssertionError("Public demo must not access the working database")
    monkeypatch.setattr(module, "db", no_db)
    yield TestClient(module.app)


@pytest.mark.parametrize("scenario", ["dsr", "consent", "vendor", "iso", "dpia", "access", "transfer"])
def test_public_scenarios(demo, scenario):
    response = demo.get("/api/founder-demo/" + scenario)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["synthetic_only"] is True
    assert data["rows"] and data["metrics"] and data["notes"]
    assert all(len(row) == len(data["columns"]) for row in data["rows"])
    if data["events"]:
        assert data["audit_integrity"] is True


def test_public_preview_is_not_staff_access(demo):
    assert demo.get("/founder-demo").status_code == 200
    assert demo.get("/founder-demo.js").status_code == 200
    assert demo.get("/api/founder-demo/unknown").status_code == 404
    assert demo.post("/api/founder-demo/dsr", json={}).status_code == 405
    assert demo.get("/api/grc/status").status_code == 401
    assert demo.get("/api/cases").status_code == 401


def test_extraction_real_policy_gates(demo):
    for scenario in ("access", "transfer"):
        rows = {r[0]: r[1:] for r in demo.get("/api/founder-demo/" + scenario).json()["rows"]}
        assert rows["No approved grant"][0] == "BLOCKED"
        assert rows["Excess field scope"][0] == "BLOCKED"
        assert rows["name"][1] == "[REDACTED]"
        assert rows["health"][1] == "[REDACTED]"
        assert rows["metric"][1] == 7
        assert rows["secret"][1] == "EXCLUDED"
        if scenario == "transfer":
            assert rows["Transfer without SCC review"][0] == "BLOCKED"


def test_preview_script_parses():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    script = Path(__file__).resolve().parents[1] / "static" / "founder.js"
    subprocess.run([node, "--check", str(script)], check=True, capture_output=True, text=True)
