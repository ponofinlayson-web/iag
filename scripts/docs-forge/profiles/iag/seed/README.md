# Seed fixture for the admin-guide screenshots

`fixture.json` is the data the 17 guide screenshots show; `apply.py` loads it
into a FRESH stack through the public API as the bootstrap admin - never by SQL -
and verifies every object afterwards by reading it back.

```bash
# 1. a fresh stack (docs/admin-guide.md section 8.4 - the isolated variant)
docker compose -f compose.yaml -f compose.test.yaml down -v
docker compose -f compose.yaml -f compose.test.yaml up -d --build
curl -fsS http://localhost:8091/api/health

# 2. the fixture (reads IAG_BOOTSTRAP_ADMIN_PASSWORD from the environment, or from
#    the repo's .env - the value verbatim, so no inline comment in that line; refuses
#    a stack that already carries an E-DOC-* identity)
python scripts/docs-forge/profiles/iag/seed/apply.py --base-url http://localhost:8091

# 3. the capture and the export
python scripts/docs-forge/forge.py capture scripts/docs-forge/profiles/iag.json
python scripts/docs-forge/forge.py export  scripts/docs-forge/profiles/iag.json
```

What it creates (all names fictional, nothing secret - the stack is disposable):
24 identities `E-DOC-001..024` in six departments with a manager chain; one CSV
source with 31 accounts and 14 entitlements (4 accounts unlinked on purpose, three
people hold a second account); a second, connector-less LDAP source; five logins
(`certification_admin`, two `reviewer`s - one disabled, `auditor`, `report_viewer`),
each having changed its password once so the screenshot shows a usable login; two
segregation-of-duties rules with one violation each; one remediation rule; a
privileged-access campaign with 12 reviews (6 approved, 5 revoked, 1 pending), whose
revocations created 5 remediation actions and 12 reminder rows; one API key; one
risk run over 25 identities.

The walkthrough in `scripts/e2e/` does NOT use this fixture: it creates its own data
through the UI (`E-UI-0xx`), because it tests the flows. Only the capture does.

Exit codes of `apply.py`: 0 applied and verified, 1 first failed call or any
read-back mismatch (the reason is printed), 2 usage error. It prints one PASS/FAIL
line per check and a final JSON line `{"applied": ..., "calls": ..., "failures": [...]}`.
