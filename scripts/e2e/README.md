# End-to-end UI walkthrough

`ui_walkthrough.py` drives the admin interface in a real Chromium the way a
person does - clicks, per-key typing, hover, a screenshot after every step -
and records PASS/FAIL for every act. It exits non-zero when any act failed.
The run needs a stack with a **fresh** database: the acts create identities
and users with employee ids `E-UI-0xx` and sign in as the bootstrap admin.

```bash
# 1. a fresh stack (docs/admin-guide.md, section 8.4 shows the isolated variant)
python scripts/gen_env.py          # writes .env with random secrets; refuses to overwrite
docker compose up -d --build
curl -fsS http://localhost:8090/api/health

# 2. the walkthrough
pip install -r scripts/e2e/requirements.txt
playwright install chromium
python scripts/e2e/ui_walkthrough.py
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `IAG_BASE_URL` | `http://localhost:8090` | the stack under test |
| `IAG_ADMIN_PASSWORD` | `IAG_BOOTSTRAP_ADMIN_PASSWORD` from the repo's `.env` | the admin sign-in |
| `IAG_SHOTS_DIR` | `shots/ui-walkthrough` | screenshots and `result.json` |

The continuous-integration job `ui-walkthrough` (`.github/workflows/ci.yml`)
runs on the same triggers as the other jobs (every pull request, every push
to `main`) and keeps the screenshots as an
artifact. It is **not** a required check until it has been green five times
in a row; a flaky browser job must not block a pull request.

Run the suite against a throwaway database, never a production stack: the
acts deactivate, reactivate and delete identities and change passwords.
