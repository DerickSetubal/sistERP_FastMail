# P0 Security Review

Date: 2026-12-02  
Scope: Fast Mail ERP configuration, seed credentials, distributor access, CSRF, API authentication, RBAC, backup audit, and WSGI startup.

## Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟠 HIGH | `fastmail/blueprints/consulta.py` | 47-92, 132-139 | Distributor scope was missing from delivery listings, detail pages, and digitalization downloads. Scope checks now cover these paths and reports/operational queries. | 9/10 |
| 2 | 🟠 HIGH | `fastmail/seed.py` | 182-217 | Known seed credentials could remain valid in an existing database. Startup now requires a strong admin password to rotate a legacy admin and disables legacy non-admin seed accounts. | 9/10 |

## Verification

- `python -m pytest -q`: 26 passed, 14 subtests passed. The suite reports 20 SQLAlchemy legacy API warnings.
- `python -m compileall -q config.py app.py wsgi.py fastmail scripts tests`: passed.
- Production WSGI smoke test with strong temporary test values: app imported with `DEBUG=False`; `/console` returned `404`.
- `waitress-serve --help`: passed.
- No real `.env` file exists in the workspace; `git ls-files .env .env.*` returned no tracked environment files.

## Release note

The repository does not contain the deployment secret store or a real `.env` to rotate. Generate and install fresh deployment secrets before the pilot using `python scripts\\rotate_secrets.py`, then restart the service and coordinate the API-key change with scanner integrations. Do not copy deployment secrets into source control or logs.
