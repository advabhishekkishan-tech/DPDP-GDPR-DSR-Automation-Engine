import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import yaml
from authlib.integrations.starlette_client import OAuth
from fastapi import FastAPI, HTTPException, Request
from starlette.middleware.sessions import SessionMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

from database import connect
from migrations import run_migrations

from src.access_control import AccessDenied, Principal, authenticated_role
from src.grc_workspace import install_grc_routes
from src import founder_demo
from src.record_integrity import duplicate, lock_scope, payload_key
from src.audit import AuditLedger
from src.consent import ConsentLedger, ConsentPropagationEngine
from src.connectors import MockSystemConnector
from src.engine import PrivacyOpsEngine
from src.governance import ApprovalRequest, GovernanceEngine
from src.models import (
    ActorRole,
    ConsentRecord,
    ConsentStatus,
    DataRecord,
    DSRRequest,
    ProcessingSystem,
    RequestType,
)
from src.processors import ProcessorNode, ProcessorOrchestrator
from src.rules import RulesEngine

BASE_DIR = Path(__file__).resolve().parent
SESSION_SECRET = os.getenv("SESSION_SECRET", "local-development-only-change-me")
REQUIRE_LOGIN = os.getenv("REQUIRE_LOGIN", "false").lower() == "true"
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()
IS_RENDER = os.getenv("RENDER", "").lower() == "true"
if IS_RENDER and (not os.getenv("SESSION_SECRET") or SESSION_SECRET == "local-development-only-change-me"):
    raise RuntimeError("SESSION_SECRET must be configured with a strong random value in production.")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

app = FastAPI(
    title="PrivacyOps DSR Lab",
    version="1.3.0",
    description="Portfolio PrivacyOps case-management application using demo data and mock enterprise connectors.",
)
@app.on_event("startup")
def initialize_database():
    """Apply pending schema migrations once when the app starts."""
    run_migrations()


app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    same_site="lax",
    https_only=os.getenv("COOKIE_SECURE", "false").lower() == "true",
)

oauth = OAuth()
if os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"):
    oauth.register(
        name="google",
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_id=os.getenv("GOOGLE_CLIENT_ID"),
        client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
        client_kwargs={"scope": "openid email profile"},
    )


class DSRSubmission(BaseModel):
    subject_email: str = Field(min_length=3, max_length=320)
    request_type: RequestType = RequestType.ERASURE
    jurisdiction: str = Field(default="GDPR", min_length=2, max_length=32)
    assurance_level: int = Field(default=3, ge=0, le=5)


class ApprovalSubmission(BaseModel):
    action: str = Field(min_length=1, max_length=64)
    role: ActorRole | None = None  # Legacy claim; never grants authority.
    approved: bool
    reason: str = Field(default="", max_length=1000)



class LegalDecisionSubmission(BaseModel):
    framework: str = Field(pattern="^(DPDP|GDPR|BOTH)$")
    case_id: str | None = Field(default=None, max_length=100)
    request_type: str = Field(min_length=2, max_length=40)
    processing_purpose: str = Field(min_length=3, max_length=500)
    legal_basis_or_authority: str = Field(default="", max_length=500)
    identity_verified: bool = False
    legal_hold_present: bool = False
    exception_or_retention_basis: str = Field(default="", max_length=1000)
    proposed_outcome: str = Field(pattern="^(FULFIL|PARTIAL|RESTRICT|REFUSE|ESCALATE)$")
    reasoning: str = Field(min_length=10, max_length=3000)
    evidence: str = Field(default="", max_length=2000)
    reviewer: str = Field(default="", max_length=200)
    legal_references: str = Field(default="", max_length=1000)


class VendorRiskSubmission(BaseModel):
    vendor_name: str = Field(min_length=2, max_length=200)
    framework: str = Field(pattern="^(DPDP|GDPR|BOTH)$")
    service_description: str = Field(min_length=5, max_length=1000)
    data_sensitivity: int = Field(ge=1, le=5)
    data_volume: int = Field(ge=1, le=5)
    access_privilege: int = Field(ge=1, le=5)
    cross_border: bool = False
    subprocessors: bool = False
    incident_history: int = Field(ge=1, le=5)
    security_maturity: int = Field(ge=1, le=5)
    contract_controls: int = Field(ge=1, le=5)
    retention_controls: int = Field(ge=1, le=5)
    rights_support: int = Field(ge=1, le=5)
    safeguards: list[str] = Field(default_factory=list, max_length=20)
    reviewer_notes: str = Field(default="", max_length=2000)


class ConsentSubmission(BaseModel):
    subject_email: str = Field(min_length=3, max_length=320)
    purpose: str = Field(min_length=1, max_length=200)
    data_categories: list[str] = Field(min_length=1, max_length=50)

    @field_validator("subject_email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not EMAIL_RE.fullmatch(value):
            raise ValueError("Enter a valid demo email address.")
        return value

    @field_validator("data_categories")
    @classmethod
    def validate_categories(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
        if not cleaned or any(len(item) > 100 for item in cleaned):
            raise ValueError("Data categories must be non-empty and concise.")
        return cleaned


def db():
    """Open a connection; schema changes are handled at startup by migrations."""
    return connect()


def get_or_create_session_user(request: Request) -> str:
    user = request.session.get("user")
    if user:
        return user["id"]
    anon_id = request.session.get("anon_id")
    if not anon_id:
        anon_id = f"anon-{uuid4().hex}"
        request.session["anon_id"] = anon_id
        conn = db()
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT OR IGNORE INTO users (id, provider, email, name, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?)",
            (anon_id, "anonymous", None, "Anonymous visitor", now, now),
        )
        conn.commit()
        conn.close()
    return anon_id


def current_user(request: Request):
    return request.session.get("user")


def grc_principal(request: Request) -> Principal:
    user = current_user(request)
    if not user or not str(user.get("id", "")).startswith("google:"):
        raise HTTPException(401, "Authenticated staff account required")
    raw = os.getenv("GRC_ROLE_ASSIGNMENTS", "{}")
    try:
        assignments = json.loads(raw)
        if not isinstance(assignments, dict) or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in assignments.items()):
            raise ValueError("Role assignments must map identity strings to role strings")
        if assignments and (len(SESSION_SECRET) < 32 or SESSION_SECRET == "local-development-only-change-me"):
            raise ValueError("Strong SESSION_SECRET required for privileged roles")
        role = authenticated_role(user["id"], assignments)
    except (ValueError, AccessDenied) as exc:
        raise HTTPException(503, "Invalid staff security configuration") from exc
    return Principal(user["id"], role)


def require_access(request: Request):
    if REQUIRE_LOGIN and not current_user(request):
        raise HTTPException(401, "Sign-in required for this deployment.")
    return get_or_create_session_user(request)


@app.middleware("http")
async def security_and_activity(request: Request, call_next):
    # SessionMiddleware is downstream of FastAPI's decorator middleware.
    # Resolve the session user only after downstream middleware has populated
    # request.scope["session"] so public requests remain session-safe.
    response = await call_next(request)
    if (request.url.path.startswith("/api/")
            and not request.url.path.startswith(("/api/admin/", "/api/founder-demo/"))):
        # When login is required, do not create anonymous accounts or log
        # unauthenticated API probes as ordinary user activity.
        if not REQUIRE_LOGIN or current_user(request):
            owner_id = get_or_create_session_user(request)
            conn = db()
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "UPDATE users SET last_seen_at=? WHERE id=?",
                (now, owner_id),
            )
            conn.execute(
                "INSERT INTO activity_events (user_id, method, path, created_at) VALUES (?, ?, ?, ?)",
                (owner_id, request.method, request.url.path, now),
            )
            conn.commit()
            conn.close()
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


def build_engine(payload: DSRSubmission):
    with open(BASE_DIR / "config" / "rules.yaml", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    records = [
        DataRecord("PostgreSQL", "pg-001", {"email": payload.subject_email, "name": "Demo User", "phone": "+91-9000000000"}),
        DataRecord("Salesforce", "crm-001", {"email": payload.subject_email, "marketing": True}, ["analytics"]),
        DataRecord("Archive", "arc-001", {"email": payload.subject_email, "case_ref": "LIT-42"}, ["litigation"]),
    ]
    request = DSRRequest(
        request_id=f"WEB-{date.today().isoformat()}-{uuid4().hex[:8]}",
        subject_email=payload.subject_email,
        request_type=payload.request_type,
        jurisdiction=payload.jurisdiction,
        created_at=date.today(),
    )
    return PrivacyOpsEngine(
        request,
        RulesEngine(config),
        [
            MockSystemConnector("PostgreSQL", [records[0]]),
            MockSystemConnector("Salesforce", [records[1]]),
            MockSystemConnector("Archive", [records[2]]),
        ],
        AuditLedger(),
    )


def save_case(request, result, owner_id, conn=None):
    own_connection = conn is None
    conn = conn if conn is not None else db()
    conn.execute(
        """INSERT INTO cases
        (id, subject_email, request_type, jurisdiction, assurance_level, status, deadline,
         results_json, response_json, audit_json, created_at, owner_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            request.request_id, request.subject_email, request.request_type.value,
            request.jurisdiction, request.metadata.get("assurance_level", 2),
            result["status"], result["deadline"].isoformat() if result["deadline"] else None,
            json.dumps(result["results"], default=str), json.dumps(result.get("response_package", {}), default=str),
            json.dumps(result["audit"], default=str), request.created_at.isoformat(), owner_id,
        ),
    )
    if own_connection:
        conn.commit()
        conn.close()


def get_case(case_id, owner_id):
    conn = db()
    row = conn.execute("SELECT * FROM cases WHERE id=? AND owner_id=?", (case_id, owner_id)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(404, "Case not found")
    return dict(row)


def ledger_from_case(case):
    ledger = AuditLedger()
    ledger.events = json.loads(case["audit_json"])
    return ledger


def save_audit(case_id, owner_id, ledger):
    conn = db()
    conn.execute("UPDATE cases SET audit_json=? WHERE id=? AND owner_id=?", (json.dumps(ledger.events, default=str), case_id, owner_id))
    conn.commit()
    conn.close()


def consent_from_row(row) -> ConsentRecord:
    return ConsentRecord(
        consent_id=row["id"], subject_email=row["subject_email"], fiduciary="Example Corp",
        purpose=row["purpose"], data_categories=json.loads(row["data_categories"]),
        status=ConsentStatus(row["status"]),
        granted_at=datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc),
        withdrawn_at=(datetime.fromisoformat(row["withdrawn_at"]).replace(tzinfo=timezone.utc) if row["withdrawn_at"] else None),
    )


def consent_systems(consent: ConsentRecord) -> list[ProcessingSystem]:
    return [
        ProcessingSystem("CRM", consent.purpose, consent.data_categories),
        ProcessingSystem("Email Provider", consent.purpose, consent.data_categories, processor="Mail Processor"),
        ProcessingSystem("Analytics", "product-analytics", consent.data_categories, processor="Analytics Provider"),
    ]


@app.get("/")
def home():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/founder-demo")
def founder_home():
    return FileResponse(BASE_DIR / "static" / "founder.html", headers={
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    })


@app.get("/founder-demo.js")
def founder_script():
    return FileResponse(BASE_DIR / "static" / "founder.js", media_type="application/javascript")


@app.get("/api/founder-demo/{scenario}")
def founder_scenario(scenario: str):
    # Fixed scenarios only. No connection to the authenticated working records.
    if scenario == "dsr":
        return founder_demo.dsr(build_engine(DSRSubmission(
            subject_email="fictional@example.com", request_type=RequestType.ERASURE,
            jurisdiction="GDPR", assurance_level=3)))
    if scenario == "consent":
        return founder_demo.consent()
    if scenario == "iso":
        return founder_demo.iso()
    if scenario == "dpia":
        return founder_demo.dpia()
    if scenario == "vendor":
        return founder_demo.vendor(calculate_vendor_risk(VendorRiskSubmission(
            vendor_name="Fictional Cloud Vendor", framework="BOTH",
            service_description="Synthetic hosted analytics",
            data_sensitivity=4, data_volume=4, access_privilege=4, cross_border=True,
            subprocessors=True, incident_history=2, security_maturity=2,
            contract_controls=2, retention_controls=2, rights_support=3,
            safeguards=["Fictional access restriction", "Fictional transfer review"])))
    if scenario in {"access", "transfer"}:
        return founder_demo.extraction(international=scenario == "transfer")
    raise HTTPException(404, "Unknown demonstration scenario")


@app.get("/privacy", response_class=HTMLResponse)
def privacy():
    return HTMLResponse("""<!doctype html><html><head><meta charset="utf-8"><title>Privacy Notice - PrivacyOps DSR Lab</title>
<style>body{font:16px system-ui;max-width:850px;margin:40px auto;padding:0 20px;line-height:1.6;color:#172033}h1{line-height:1.2}code{background:#f1f5f9;padding:2px 5px}</style></head><body>
<h1>Privacy Notice — PrivacyOps DSR Lab</h1>
<p><strong>Controller:</strong> Adv. Abhishek Kishan, for this portfolio demonstration.</p>
<p>This simulator is a public proof-of-concept using synthetic/demo data. Do not enter real personal data or real data-subject requests.</p>
<h2>What may be collected</h2><p>The application may record account/session identifiers, optional Google account name/email when Google sign-in is enabled, timestamps, HTTP method and API path for basic usage analytics. DSR and consent records entered into the simulator are stored as demo application data.</p>
<h2>Founder preview</h2><p>The public founder preview runs fixed synthetic scenarios without requiring an account or recording preview interactions in the application analytics database. Ordinary hosting request logs may still be processed. The separate practitioner workspace uses the sign-in and analytics described above.</p><h2>Why</h2><p>To provide the simulator, prevent cross-user access to case records, maintain auditability, understand feature usage and improve the portfolio demonstration.</p>
<h2>Third parties</h2><p>If Google sign-in is enabled, Google authentication is used for account authentication. The deployment may also use infrastructure providers such as Render to host the application.</p>
<h2>Important</h2><p>This is not a production privacy-management platform. Do not submit real customer, employee, financial, health, identity or other sensitive information.</p>
<h2>Questions</h2><p>For privacy questions concerning this demonstration, contact the project author through the contact details published with the project.</p>
<p><a href="/">Return to simulator</a></p></body></html>""")


@app.get("/health")
def health():
    return {"status": "ok", "application": "PrivacyOps DSR Lab", "version": "1.3.0"}


@app.get("/api/me")
def me(request: Request):
    user = current_user(request)
    owner_id = None if REQUIRE_LOGIN and not user else get_or_create_session_user(request)
    return {
        "authenticated": bool(user),
        "user": user,
        "tracking_id": owner_id if not user and not REQUIRE_LOGIN else None,
        "admin": bool(user and ADMIN_EMAIL and user.get("email", "").lower() == ADMIN_EMAIL),
        "login_available": bool(getattr(oauth, "google", None)),
        "login_required": REQUIRE_LOGIN,
    }


@app.get("/auth/login")
async def auth_login(request: Request):
    if not getattr(oauth, "google", None):
        raise HTTPException(503, "Google sign-in is not configured.")
    redirect_uri = request.url_for("auth_callback")
    return await oauth.google.authorize_redirect(request, redirect_uri)


@app.get("/auth/callback", name="auth_callback")
async def auth_callback(request: Request):
    if not getattr(oauth, "google", None):
        raise HTTPException(503, "Google sign-in is not configured.")
    token = await oauth.google.authorize_access_token(request)
    userinfo = token.get("userinfo") or await oauth.google.userinfo(token=token)
    user_id = f"google:{userinfo['sub']}"
    now = datetime.now(timezone.utc).isoformat()
    user = {"id": user_id, "email": userinfo.get("email", ""), "name": userinfo.get("name", "")}
    anonymous_id = request.session.get("anon_id")
    request.session["user"] = user
    conn = db()
    if anonymous_id:
        conn.execute("UPDATE cases SET owner_id=? WHERE owner_id=?", (user_id, anonymous_id))
        conn.execute("UPDATE consents SET owner_id=? WHERE owner_id=?", (user_id, anonymous_id))
        conn.execute("UPDATE activity_events SET user_id=? WHERE user_id=?", (user_id, anonymous_id))
        conn.execute("DELETE FROM users WHERE id=? AND provider='anonymous'", (anonymous_id,))
        request.session.pop("anon_id", None)
    conn.execute(
        """INSERT INTO users (id, provider, email, name, created_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET email=excluded.email, name=excluded.name, last_seen_at=excluded.last_seen_at""",
        (user_id, "google", user["email"], user["name"], now, now),
    )
    conn.commit()
    conn.close()
    return RedirectResponse("/", status_code=302)


@app.post("/auth/logout")
def auth_logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/admin/activity")
def admin_activity(request: Request):
    user = current_user(request)
    if not user or not ADMIN_EMAIL or user.get("email", "").lower() != ADMIN_EMAIL:
        raise HTTPException(403, "Admin access required.")
    conn = db()
    users = conn.execute(
        "SELECT id, provider, email, name, created_at, last_seen_at FROM users ORDER BY last_seen_at DESC LIMIT 500"
    ).fetchall()
    events = conn.execute(
        "SELECT user_id, method, path, created_at FROM activity_events ORDER BY id DESC LIMIT 500"
    ).fetchall()
    conn.close()
    return {"users": [dict(x) for x in users], "events": [dict(x) for x in events]}



@app.post("/api/legal-decisions")
def create_legal_decision(payload: LegalDecisionSubmission, request: Request):
    owner_id = require_access(request)
    linked_case = None
    if payload.case_id:
        # get_case scopes lookup to this visitor/account, preventing cross-user links.
        linked_case = get_case(payload.case_id, owner_id)
        if payload.request_type != linked_case["request_type"]:
            raise HTTPException(
                422,
                detail=f"Request type must match linked case {linked_case['id']} ({linked_case['request_type']}).",
            )
    if not payload.identity_verified and payload.proposed_outcome in {"FULFIL", "PARTIAL"}:
        raise HTTPException(422, "Identity is not verified. Escalate or resolve verification before recording fulfilment.")
    if payload.legal_hold_present and payload.proposed_outcome == "FULFIL" and not payload.exception_or_retention_basis.strip():
        raise HTTPException(422, "A legal hold is flagged. Record its scope and rationale before proposing full fulfilment.")
    decision_id = "LD-" + uuid4().hex[:10].upper()
    now = datetime.now(timezone.utc).isoformat()
    record = payload.model_dump()
    if linked_case:
        record["linked_case"] = {
            "id": linked_case["id"],
            "request_type": linked_case["request_type"],
            "jurisdiction": linked_case["jurisdiction"],
            "status": linked_case["status"],
            "created_at": linked_case["created_at"],
            "assurance_level": linked_case["assurance_level"],
        }
    record.update({"id": decision_id, "created_at": now, "owner_id": owner_id,
                   "review_status": "DRAFT_FOR_HUMAN_REVIEW",
                   "notice": "Decision aid only. Confirm law applicability, provisions and outcome through human review. Saving this record does not execute the proposed outcome."})
    conn = db()
    try:
        lock_scope(conn, f"legal:{owner_id}")
        submitted = payload.model_dump()
        rows = conn.execute("SELECT id, record_json FROM legal_decisions WHERE owner_id=?", (owner_id,)).fetchall()
        for row in rows:
            existing = json.loads(row["record_json"])
            if payload_key({key: existing.get(key) for key in submitted}) == payload_key(submitted):
                duplicate(row["id"])
        conn.execute("INSERT INTO legal_decisions (id, owner_id, framework, request_type, record_json, created_at, case_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (decision_id, owner_id, payload.framework, payload.request_type, json.dumps(record), now, payload.case_id))
        conn.commit()
    finally:
        conn.close()
    return record


@app.get("/api/legal-decisions")
def list_legal_decisions(request: Request):
    owner_id = require_access(request)
    conn = db()
    rows = conn.execute("SELECT record_json FROM legal_decisions WHERE owner_id=? ORDER BY created_at DESC LIMIT 100", (owner_id,)).fetchall()
    conn.close()
    return [json.loads(row["record_json"]) for row in rows]


def calculate_vendor_risk(payload: VendorRiskSubmission):
    drivers = {
        "Data sensitivity": payload.data_sensitivity,
        "Data volume": payload.data_volume,
        "Privileged access": payload.access_privilege,
        "Incident history": payload.incident_history,
        "Cross-border transfer": 4 if payload.cross_border else 1,
        "Subprocessor chain": 4 if payload.subprocessors else 1,
    }
    control_gaps = {
        "Security maturity gap": 6 - payload.security_maturity,
        "Contract control gap": 6 - payload.contract_controls,
        "Retention/deletion control gap": 6 - payload.retention_controls,
        "Rights-request support gap": 6 - payload.rights_support,
    }
    score = round((sum(drivers.values()) + sum(control_gaps.values())) / 50 * 100)
    residual = max(0, score - min(20, len(payload.safeguards) * 3))
    def band(value):
        return "LOW" if value < 30 else "MODERATE" if value < 55 else "HIGH" if value < 75 else "CRITICAL"
    actions = []
    if payload.security_maturity <= 2: actions.append("Request and validate security assurance evidence, access controls and incident response.")
    if payload.contract_controls <= 2: actions.append("Resolve contract gaps on instructions, confidentiality, security, incidents, subprocessors and audit cooperation.")
    if payload.retention_controls <= 2: actions.append("Define retention, return/deletion and deletion-verification requirements.")
    if payload.rights_support <= 2: actions.append("Test support for rights requests and framework-specific response deadlines.")
    if payload.cross_border: actions.append("Assess destination, transfer mechanism and applicable transfer restrictions.")
    if payload.subprocessors: actions.append("Obtain the subprocessor list, change-notice process and flow-down obligations.")
    if payload.incident_history >= 4: actions.append("Review prior incidents, root cause and remediation evidence before onboarding.")
    if not actions: actions.append("Validate responses against documentary evidence and set a periodic review date.")
    return {"inherent_score": score, "inherent_band": band(score), "residual_score": residual, "residual_band": band(residual),
            "drivers": drivers, "control_gaps": control_gaps, "safeguards_recorded": payload.safeguards,
            "recommended_actions": actions, "review_status": "HUMAN_REVIEW_REQUIRED",
            "methodology": "Illustrative 0–100 screening index, not a statutory score, certification or automatic onboarding decision."}


@app.post("/api/vendor-assessments")
def create_vendor_assessment(payload: VendorRiskSubmission, request: Request):
    owner_id = require_access(request)
    assessment_id = "VR-" + uuid4().hex[:10].upper()
    now = datetime.now(timezone.utc).isoformat()
    record = payload.model_dump()
    record.update(calculate_vendor_risk(payload))
    record.update({"id": assessment_id, "created_at": now, "owner_id": owner_id})
    conn = db()
    try:
        lock_scope(conn, f"vendor:{owner_id}")
        submitted = payload.model_dump()
        rows = conn.execute("SELECT id, score_json FROM vendor_assessments WHERE owner_id=?", (owner_id,)).fetchall()
        for row in rows:
            existing = json.loads(row["score_json"])
            if payload_key({key: existing.get(key) for key in submitted}, unordered=("safeguards",)) == payload_key(submitted, unordered=("safeguards",)):
                duplicate(row["id"])
        conn.execute("INSERT INTO vendor_assessments (id, owner_id, vendor_name, framework, score_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                     (assessment_id, owner_id, payload.vendor_name, payload.framework, json.dumps(record), now))
        conn.commit()
    finally:
        conn.close()
    return record


@app.get("/api/vendor-assessments")
def list_vendor_assessments(request: Request):
    owner_id = require_access(request)
    conn = db()
    rows = conn.execute("SELECT score_json FROM vendor_assessments WHERE owner_id=? ORDER BY created_at DESC LIMIT 100", (owner_id,)).fetchall()
    conn.close()
    return [json.loads(row["score_json"]) for row in rows]


@app.get("/api/cases")
def list_cases(request: Request):
    owner_id = require_access(request)
    conn = db()
    rows = conn.execute(
        "SELECT id, request_type, jurisdiction, status, created_at FROM cases WHERE owner_id=? ORDER BY created_at DESC",
        (owner_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


@app.get("/api/cases/{case_id}")
def case_detail(case_id: str, request: Request):
    owner_id = require_access(request)
    case = get_case(case_id, owner_id)
    case["results"] = json.loads(case["results_json"])
    case["response_package"] = json.loads(case["response_json"])
    case["audit"] = json.loads(case["audit_json"])
    case["audit_integrity"] = ledger_from_case(case).verify_integrity()
    del case["results_json"], case["response_json"], case["audit_json"], case["subject_email"]
    return case


@app.post("/api/cases")
def create_case(payload: DSRSubmission, request: Request):
    owner_id = require_access(request)
    conn = db()
    try:
        lock_scope(conn, f"dsr:{owner_id}")
        existing = conn.execute(
            "SELECT id FROM cases WHERE owner_id=? AND lower(trim(subject_email))=lower(trim(?)) AND request_type=? AND jurisdiction=? LIMIT 1",
            (owner_id, payload.subject_email, payload.request_type.value, payload.jurisdiction),
        ).fetchone()
        if existing:
            raise HTTPException(409, detail=f"Duplicate DSR detected. Existing case: {existing['id']}")
        engine = build_engine(payload)
        engine.request.metadata["assurance_level"] = payload.assurance_level
        result = engine.run(assurance_level=payload.assurance_level)
        save_case(engine.request, result, owner_id, conn=conn)
        conn.commit()
    finally:
        conn.close()
    return case_detail(engine.request.request_id, request)


@app.post("/api/cases/{case_id}/approvals")
def approval(case_id: str, payload: ApprovalSubmission, request: Request):
    owner_id = require_access(request)
    case = get_case(case_id, owner_id)
    ledger = ledger_from_case(case)
    principal = grc_principal(request)
    if payload.role is not None and payload.role != principal.role:
        raise HTTPException(403, "Client role does not match assigned role")
    if principal.role == ActorRole.REQUESTER:
        raise HTTPException(403, "Assigned staff role required")
    governance = GovernanceEngine(ledger)
    approval_id = f"APR-{uuid4().hex[:8]}"
    approval_request = ApprovalRequest(approval_id, case_id, payload.action, ActorRole.PRIVACY_ANALYST, payload.reason)
    governance.request(approval_request)
    ledger.append(case_id, "APPROVAL_ACTOR", {"actor_id": principal.actor_id, "role": principal.role.value})
    decision = governance.decide(approval_request, principal.role, payload.approved, payload.reason)
    if payload.action == "LEGAL_REVIEW" and decision.approved:
        conn = db()
        conn.execute(
            "UPDATE cases SET status=? WHERE id=? AND owner_id=? AND status=?",
            ("APPROVED_FOR_EXECUTION", case_id, owner_id, "ESCALATED"),
        )
        conn.commit()
        conn.close()
        ledger.append(
            case_id,
            "EXECUTION_AUTHORIZED",
            {"approval_id": decision.approval_id, "action": "LEGAL_REVIEW"},
        )
    save_audit(case_id, owner_id, ledger)
    return decision.__dict__


@app.get("/api/consents")
def list_consents(request: Request):
    owner_id = require_access(request)
    conn = db()
    rows = conn.execute(
        "SELECT id, purpose, data_categories, status, created_at, withdrawn_at, propagation_json FROM consents WHERE owner_id=? ORDER BY created_at DESC",
        (owner_id,),
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        item["data_categories"] = json.loads(item["data_categories"])
        item["propagation"] = json.loads(item.pop("propagation_json") or "[]")
        result.append(item)
    return result


@app.post("/api/consents")
def create_consent(payload: ConsentSubmission, request: Request):
    owner_id = require_access(request)
    consent_id = f"CONS-{uuid4().hex[:8]}"
    audit = AuditLedger()
    consent = ConsentRecord(
        consent_id=consent_id, subject_email=payload.subject_email, fiduciary="Example Corp",
        purpose=payload.purpose, data_categories=payload.data_categories, granted_at=datetime.now(timezone.utc),
    )
    ConsentLedger().register(consent, audit)
    conn = db()
    try:
        lock_scope(conn, f"consent:{owner_id}")
        rows = conn.execute(
            "SELECT id, purpose, data_categories FROM consents WHERE owner_id=? AND lower(subject_email)=lower(?) AND status=?",
            (owner_id, payload.subject_email, ConsentStatus.ACTIVE.value)).fetchall()
        key = payload_key({"purpose": payload.purpose, "categories": payload.data_categories},
                          unordered=("categories",))
        for row in rows:
            if payload_key({"purpose": row["purpose"], "categories": json.loads(row["data_categories"])},
                           unordered=("categories",)) == key:
                duplicate(row["id"])
        conn.execute(
            """INSERT INTO consents
            (id, subject_email, purpose, data_categories, status, created_at, withdrawn_at, audit_json, propagation_json, owner_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (consent_id, payload.subject_email, payload.purpose, json.dumps(payload.data_categories),
             ConsentStatus.ACTIVE.value, datetime.now(timezone.utc).isoformat(), None, json.dumps(audit.events), "[]", owner_id),
        )
        conn.commit()
    finally:
        conn.close()
    return {"consent_id": consent_id, "status": "ACTIVE", "audit_integrity": audit.verify_integrity()}


@app.post("/api/consents/{consent_id}/withdraw")
def withdraw_consent(consent_id: str, request: Request):
    owner_id = require_access(request)
    conn = db()
    row = conn.execute("SELECT * FROM consents WHERE id=? AND owner_id=?", (consent_id, owner_id)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(404, "Consent not found")
    if row["status"] == ConsentStatus.WITHDRAWN.value:
        audit = AuditLedger()
        audit.events = json.loads(row["audit_json"])
        return {"consent_id": consent_id, "status": ConsentStatus.WITHDRAWN.value,
                "propagation": json.loads(row["propagation_json"]), "audit_integrity": audit.verify_integrity()}
    consent = consent_from_row(row)
    ledger = ConsentLedger()
    ledger.records[consent.consent_id] = consent
    audit = AuditLedger()
    audit.events = json.loads(row["audit_json"])
    results = ConsentPropagationEngine(ledger, consent_systems(consent), audit).propagate_withdrawal(consent_id)
    conn = db()
    conn.execute(
        "UPDATE consents SET status=?, withdrawn_at=?, audit_json=?, propagation_json=? WHERE id=? AND owner_id=?",
        (ConsentStatus.WITHDRAWN.value, datetime.now(timezone.utc).isoformat(), json.dumps(audit.events, default=str),
         json.dumps([result.__dict__ for result in results], default=str), consent_id, owner_id),
    )
    conn.commit()
    conn.close()
    return {"consent_id": consent_id, "status": ConsentStatus.WITHDRAWN.value,
            "propagation": [result.__dict__ for result in results], "audit_integrity": audit.verify_integrity()}


@app.get("/api/consents/{consent_id}/evidence")
def consent_evidence(consent_id: str, request: Request):
    owner_id = require_access(request)
    conn = db()
    row = conn.execute("SELECT * FROM consents WHERE id=? AND owner_id=?", (consent_id, owner_id)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(404, "Consent not found")
    audit = AuditLedger()
    audit.events = json.loads(row["audit_json"])
    return {"consent_id": consent_id, "status": row["status"], "propagation": json.loads(row["propagation_json"]),
            "audit_integrity": audit.verify_integrity(), "events": audit.events}


@app.post("/api/cases/{case_id}/processors")
def processor_propagation(case_id: str, request: Request):
    owner_id = require_access(request)
    case = get_case(case_id, owner_id)
    ledger = ledger_from_case(case)
    principal = grc_principal(request)
    if principal.role not in {ActorRole.PRIVACY_ANALYST, ActorRole.LEGAL_REVIEWER, ActorRole.ADMIN}:
        raise HTTPException(403, "Assigned staff role required")
    orchestrator = ProcessorOrchestrator(
        [ProcessorNode("Email Provider", "marketing", True, True), ProcessorNode("Analytics Provider", "analytics", True, False)],
        ledger,
    )
    request_type = case["request_type"]
    status = case["status"]
    if request_type == RequestType.ACCESS.value:
        action = "EXPORT"
    elif request_type == RequestType.ERASURE.value:
        action = "ERASE"
    else:
        raise HTTPException(422, "Unsupported DSR processor action.")
    if status not in {"FULFILLED", "PARTIAL", "APPROVED_FOR_EXECUTION"}:
        raise HTTPException(409, f"Processor propagation is not available for case status {status}.")
    results = orchestrator.propagate(case_id, action, max_retries=2)
    save_audit(case_id, owner_id, ledger)
    return [result.__dict__ for result in results]


@app.get("/api/cases/{case_id}/evidence")
def evidence(case_id: str, request: Request):
    owner_id = require_access(request)
    case = get_case(case_id, owner_id)
    ledger = ledger_from_case(case)
    return {"case_id": case_id, "evidence_type": "PrivacyOps case evidence", "status": case["status"],
            "audit_integrity": ledger.verify_integrity(), "events": ledger.events}


@app.get("/grc")
def grc_home():
    return FileResponse(BASE_DIR / "static" / "grc.html")


install_grc_routes(app, db, grc_principal)
