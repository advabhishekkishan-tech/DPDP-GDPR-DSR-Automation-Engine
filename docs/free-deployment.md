# Free-tier portfolio deployment

Deploy the reviewed feature/privacy-grc-controls branch as a separate service.
Do not replace or delete any existing deployment or database without backing up
records and making an explicit migration decision. Do not use real personal data.

## Provision resources

1. In Neon, create a Free plan PostgreSQL project. Select a region near the web
   service and use a separate database for the synthetic GRC demo.
2. Copy its PostgreSQL connection URI from the dashboard, with TLS enabled
   (sslmode=require or a stronger appropriate TLS setting). Store it only as
   DATABASE_URL in the hosting environment. Do not commit or paste credentials.
3. In Render, create a Free web service (or import render.yaml as a Blueprint
   from the feature branch). Confirm the service is free and the workspace has
   no paid plan or other resources you did not intend to retain. The Blueprint
   does not create a Render database or paid disk.
4. For manual deployment use Python, branch feature/privacy-grc-controls,
   build command pip install -r requirements.txt and start command
   uvicorn app:app --host 0.0.0.0 --port $PORT. Health check: /health.
   Disable automatic deployment until the branch is reviewed.
5. Set COOKIE_SECURE=true, REQUIRE_LOGIN=true and a cryptographically random
   SESSION_SECRET of at least 32 characters (the Blueprint generates one).
   Configure the Google OAuth client ID and secret in the hosting environment.
   In Google Cloud Console register the exact HTTPS callback URL:
   https://YOUR-SERVICE.onrender.com/auth/callback.
   Use your actual service URL and add allowed test users if required.
6. Initially GRC_ROLE_ASSIGNMENTS is {} (no staff privileges).
   Sign in, open /api/me and locate your authenticated user.id with the
   google: prefix. Repeat for the separately authorised reviewer account.
   Set the hosting environment variable GRC_ROLE_ASSIGNMENTS to a JSON object
   mapping the actual IDs to PRIVACY_ANALYST and LEGAL_REVIEWER (or ADMIN when
   necessary). Keep assignments out of Git. No role is assigned by email,
   client input or default. Do not share session cookies or OAuth secrets.

## Verify

- GET /health returns healthy after startup and migration.
- Unauthenticated /api/grc/status is denied; unassigned authenticated user is denied.
- Sign in as separately configured staff; /grc displays the register and controls.
- Submit a synthetic grant, review as the other account, then extract as the
  requester. Verify only scoped redacted output is returned.
- Revoke the grant and verify extraction is denied. Verify cross-border
  synthetic extraction requires the recorded SCC/TIA evidence references.
- Restart the service and confirm the synthetic records persist in PostgreSQL.

Free web services can sleep and their local filesystem is ephemeral. External
PostgreSQL is used to retain demo metadata. Free plan limits and account billing
status are controlled by the providers; check those dashboards before creation.
No deployment has been provisioned by committing this configuration. This is
not a production-ready privacy service. Keep live cloud extraction disabled.
