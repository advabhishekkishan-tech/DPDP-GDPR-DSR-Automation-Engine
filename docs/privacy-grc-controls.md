# Privacy GRC control foundations

## Status and scope

This development increment adds six standalone, offline Python service modules.
It does not change the web API, dashboard, database schema, existing DSR engine,
or deployment settings. It does not establish regulatory compliance or certification.

**Synthetic data only.** No live cloud SDK, service account, network call,
encrypted export transport, automated deletion job, or production access path is
enabled by this increment. Do not send real personal data through the demo.

| Component | Implemented foundation | Remaining work |
| --- | --- | --- |
| Access control | Deny by default, server-assigned role helper, scoped grants, expiry, independent approval | Bind identity and grants to authenticated users, persist role assignments and enforce across the existing application |
| Classification | Explicit field schema, separate Article 9/10 and child labels, legal basis/condition references, unknown default | Data discovery/classifier validation, overlapping legal tags, governance of schema changes |
| Privacy design/default | Field allowlist, purpose gate, redaction, retention and DPIA screening helpers | Secure storage/delivery, scheduled retention enforcement, full DPIA workflow, existing DSR integration |
| ISO 27001 | 93 Annex A reference IDs, assessment register, SoA draft, evidence-backed residual risk | Licensed control text, control-by-control human assessment, ISMS scope/risk acceptance, persistence and evidence review |
| SCC | Four transfer relationship mappings, scoped review and transfer block | Actual signed contracts, legal applicability, complete annex content and alternative lawful mechanisms, reviewed jurisdiction/TIA process |
| Cloud | Bounded subject-specific synthetic reader with grants, classification and transfer gates | AWS/Azure/GCP SDK adapters, provider-side IAM, short-lived credentials, secure export, real deployment validation |

## Important architecture boundaries

Existing UI/approval routes are not modified; in particular, the old simulation
still accepts a client-submitted role and identity assurance score. The new
services are independent and must be wired to trusted server-side identity and
configuration before production use. Creating a Principal or Grant in Python
does not authenticate a person. Administrators do not bypass scoped extraction
grants. The transfer gate is deliberately conservative: a country mismatch
requires a recorded SCC-route review; this is not itself a legal determination
that GDPR Chapter V applies. Evidence references are metadata, not validated
contracts or certifications. An expiration timestamp is metadata, not enforced
deletion. Redaction is not a guarantee of anonymisation or reidentification
resistance. Numeric fields can still be identifying; review field schemas.

The sanitised extraction service is for controlled synthetic audit evidence, not
an Article 15 access response. An access request needs a separate subject-rights
and third-party-rights analysis. Use GDPR Articles 5, 9, 10, 15, 25, 28, 32, 35
and 44–49, Commission Decision (EU) 2021/914, and ISO/IEC 27001:2022 and
27002:2022 as review references. ISO Annex A IDs are identifiers only; the
register is initially unassessed and cannot claim ISO certification.

## Run tests

From the repository root:

    python -m pytest -q tests/test_grc_controls.py

Run the existing full suite before merging:

    python -m pytest -q

## Next implementation gate

Connect authenticated identity and scoped grant issuance to the existing
application, add persistent review records, and test denied access across all
entry points. Only after these gates and a deployment/security review should
real cloud adapters or personal data be considered.


## Integrated workspace (development branch)

Open /grc from the dashboard after signing in. Configure GRC_ROLE_ASSIGNMENTS
as a JSON object mapping stable authenticated Google subject identifiers (with
the application's google: prefix) to PRIVACY_ANALYST, LEGAL_REVIEWER or ADMIN.
Use separate accounts for requester and reviewer. No assignments means no
privileged access. Set a strong random SESSION_SECRET (at least 32 characters),
COOKIE_SECURE=true on HTTPS and REQUIRE_LOGIN=true for hosted use. Do not commit
secrets. The existing demo approval and processor routes now resolve roles from
trusted session identity, not the role sent by the browser. Existing DSR cases
remain owner-scoped and the identity-assurance score remains simulated.

Migration 5 persists risk, control proposals/reviews, DPIA screens, extraction
grant requests and decisions, and evidence. The workspace is intentionally
single-organisation and shared among explicitly configured staff; not multi-tenant.
The control assessment becomes effective only after a separate reviewer approves
the proposal. The extraction route is limited to fixed synthetic resources and
field schemas; it requires a separate approval, expiry and, for the simulated
international route, SCC/TIA evidence references. It stores evidence, not extracted
payloads. The expiry value is metadata, not enforced deletion of client copies.
No real cloud access, cryptographic export transport, automated retention purge,
full DPIA workflow, validated contract evidence or ISMS certification is provided.
The initial offline status table above describes the first commit, before this
integration.
