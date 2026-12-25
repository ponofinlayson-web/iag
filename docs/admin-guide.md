# IAG Administrator Guide — v0.4.0 (Validated Current State)

> **About this document.** This guide documents the _current state_ of IAG as
> actually verified — not as designed. Every screenshot is a real capture from
> the running application (the Identities, Users, Sources and Entitlements
> screens from 2026-12-23, the rest from the 2026-08-28 capture run), and
> every claim marked **[V]** was
> validated live in the session dated 2026-08-26, in the 2026-12-22
> re-validation (the source editing, password and connector passages and
> Appendix B), or in the 2026-12-23 session (identity and user management,
> deactivation and sessions, Appendix C), or in the 2026-12-25 session
> (deleting a source, Appendix E). The validation evidence is summarized in
> [Appendix A](#appendix-a--validation-evidence-2026-08-26),
> [Appendix B](#appendix-b--validation-evidence-2026-12-22),
> [Appendix C](#appendix-c--validation-evidence-2026-12-23) and
> [Appendix E](#appendix-e--validation-evidence-2026-12-25).

---

## Table of Contents

1. [What IAG does](#1-what-iag-does)
2. [Architecture at a glance](#2-architecture-at-a-glance)
3. [Getting started](#3-getting-started)
4. [The admin interface — view by view](#4-the-admin-interface--view-by-view)
   - 4.1 [Dashboard](#41-dashboard)
   - 4.2 [Identities](#42-identities)
   - 4.3 [Sources](#43-sources)
   - 4.4 [Entitlements](#44-entitlements)
   - 4.5 [Campaigns](#45-campaigns) (list, detail, report)
   - 4.6 [Risk](#46-risk)
   - 4.7 [SoD Rules](#47-sod-rules)
   - 4.8 [Remediation](#48-remediation) (incl. SCIM provisioning)
   - 4.9 [API Keys](#49-api-keys)
   - 4.10 [Users](#410-users)
   - 4.11 [Reminders (outbox)](#411-reminders-outbox)
   - 4.12 [Reviews](#412-reviews)
   - 4.13 [Audit](#413-audit)
   - 4.14 [Theming](#414-theming)
5. [Roles and permissions](#5-roles-and-permissions)
6. [Connectors and sync](#6-connectors-and-sync)
7. [SCIM provisioning and enforcement](#7-scim-provisioning-and-enforcement)
8. [Operational runbook](#8-operational-runbook)
9. [Troubleshooting](#9-troubleshooting)
10. [Appendix A — Validation evidence (2026-08-26)](#appendix-a--validation-evidence-2026-08-26)
11. [Appendix B — Validation evidence (2026-12-22)](#appendix-b--validation-evidence-2026-12-22)
12. [Appendix C — Validation evidence (2026-12-23)](#appendix-c--validation-evidence-2026-12-23)
13. [Appendix D — Release check (v0.4.0, 2026-12-24)](#appendix-d--release-check-v040-2026-12-24)
14. [Appendix E — Validation evidence (2026-12-25)](#appendix-e--validation-evidence-2026-12-25)
15. [Where to read more](#15-where-to-read-more)

---

## 1. What IAG does

IAG (Identity & Access Governance) is a self-hosted application that:

- **Ingests identities and access** from CSV uploads or live connectors
  (LDAP/AD, Microsoft Entra ID, SQL) into a stable entitlement
  catalog. Re-syncs refresh; they never duplicate.
- **Runs certification campaigns** scoped by source, department, privilege, or
  orphaned accounts. Reviewers approve or revoke; campaigns auto-complete at
  100% decided.
- **Detects toxic combinations** (segregation of duties) in campaign previews
  and review details.
- **Remediates and enforces** — decision-triggered rules notify owners by
  email, call webhooks, or write access changes back to the source (LDAP
  member removal, Entra group writes, SQL statements).
- **Provisions via SCIM 2.0** into a SCIM target, managed from the admin UI.
- **Scores risk** from unreviewed-access age and privilege weighting.
- **Keeps a tamper-evident audit trail** — append-only, hash-chained, written
  in the same transaction as every state change, with a chain-verification
  endpoint and a pull-only JSONL SIEM feed.
- **Issues API keys** (bearer-token, role-scoped) alongside session login.

## 2. Architecture at a glance

```
Browser -> nginx (LB; no DB creds, no writes)
         -> iag-app-1..3 (stateless FastAPI + SPA)
         -> iag-db (PostgreSQL 16; the single source of truth)
         -> iag-migrate (one-shot Alembic at boot; the only schema authority)
```

| Layer            | Choice                             | Why                                           |
| ---------------- | ---------------------------------- | --------------------------------------------- |
| API              | FastAPI (Python 3.12), Pydantic v2 | contract-first schemas                        |
| ORM / migrations | SQLAlchemy 2.x typed / Alembic     | relational integrity, single schema authority |
| DB               | PostgreSQL 16                      | one writer of truth                           |
| Frontend         | React 18 + TypeScript + Vite       | typed contract mirroring Pydantic             |
| Proxy            | nginx                              | stateless LB across 3 replicas                |
| Tests            | pytest + httpx (SQLite)            | no Docker needed for the suite                |

**The resilience contract [V]:** Postgres is the only durable state; replicas
are stateless (signed, stateless session cookies — any replica validates any
session, no session store); only the migrate container touches schema; if all
replicas are down, nginx returns 502 and nothing writes; the audit chain is
append-only and hash-chained; and fault tolerance is _tested, not assumed_ —
`scripts/smoke.sh` kills a replica mid-service and expects continued service
plus a still-valid chain. This was
re-verified live (see Appendix A).

Optional `connectors` compose profile adds `glauth` (read-only LDAP for sync
proofs) and `openldap` (writable LDAP for enforcement write-back proofs).

## 3. Getting started

**Requirements:** Docker (Engine/Desktop with Compose v2) and Python for the
secret generator. Nothing else — the image builds frontend and backend.

```bash
python scripts/gen_env.py            # writes .env (5 secrets); refuses to overwrite
docker compose up -d --build         # build + start; first boot runs migrations
# log in at http://localhost:8090 — user: admin
# password: IAG_BOOTSTRAP_ADMIN_PASSWORD from .env
```

First boot: the migrate container applies Alembic migrations, then
`app.bootstrap` creates the admin identity (`employee_id E-ADMIN`) and its
system_admin login. Subsequent boots skip bootstrap ("N users exist;
skipping") **[V]**.

**The five secrets.** `gen_env.py` generates all of them; `.env.example`
documents each. Four are what you expect (two database passwords, the
session-signing key, the admin password). The fifth, `IAG_CONNECTOR_KEY`,
is new in this release: it encrypts connector passwords (the LDAP/SQL bind
secret) at rest. Compose requires it — `docker compose config` refuses to
render without it — and the migrate container uses it to seal any secret
stored in plaintext by an earlier version (migration 0011). Back it up with
the database: without it every stored connector secret is unreadable
([Runbook §8.7](#87-lost-connector-key)).

**Upgrading from 0.4.0 or earlier:** add `IAG_CONNECTOR_KEY` to your
existing `.env` by hand (`gen_env.py` will not overwrite it) using the
one-liner in `.env.example`, before `docker compose up`; the first boot's
migrate container seals the secrets already stored.

![Login screen](screenshots/01-login.png)

**Running a second (isolated) stack.** Compose hard-codes the project name,
container names, and port 8090, so a clone cannot simply `up` beside the
original — it would adopt/recreate the live project. Use the tested overlay
(see [Runbook §8.4](#84-running-an-isolated-clone)) to run as project
`iag-test`, containers `iag-test-*`, on port **8091** with its own volumes
and network. The original stack keeps running untouched **[V]**.

## 4. The admin interface — view by view

All screenshots below are live captures from pre-0.4.0 builds with real proof data
loaded (identities, sources, connectors, campaigns, remediation actions,
e-mails, audit history). They come from the 2026-08-28 capture run, except
the Identities, Users, Sources and Entitlements screens, re-captured on
2026-12-23 from the current build (Identities and Users gained local
create/edit). The two runs used different data sets, so the counters they
show belong to the capture stacks, not to a fresh install. Navigation is the
header bar; the theme toggle sits at its right end.

### 4.1 Dashboard

Portfolio counters and your personal workload at a glance.

![Dashboard](screenshots/02-dashboard.png)

The capture shows the 2026-08-26 validated instance: **10 identities · 24
accounts · 11 unlinked · 11 privileged · 8 active campaigns · 31 pending
reviews** **[V]** (the 2026-12-23 instance: Appendix C).

### 4.2 Identities

The people directory: employee IDs, usernames, e-mail, department, manager,
active flag. CSV import upserts by employee ID; CSV export streams. A
manager-cycle guard rejects circular reporting lines. A CSV row whose
username or e-mail clashes, or whose manager would close a cycle, is
reported on its own line and skipped - the rest of the file imports.
`system_admin` and `certification_admin` can write here; every other role
reads.

- **Add identity** creates a person locally. Employee ID is required;
  username is the login name; username and e-mail must be unique. Local
  people carry the provenance flag **Source: manual**; people from a sync
  or a CSV import are listed alongside them (Source column).
- **Edit** changes any field. The manager is picked by typeahead (people
  cannot be their own manager); a typed-but-unpicked name blocks saving
  instead of silently clearing the stored manager. The employee ID can be
  renamed (it must stay unique). Every save is audited with a
  field-by-field before/after diff (`identity_updated`, `changes`), so a
  renamed login name or a new manager can be reconstructed from the trail.
  **[V]**
- **Deactivate, don't delete.** Deactivating keeps the record and the audit
  trail, disables the person's login (if any) in the same step, and ends
  their live session on the next request. Inactive people stay listed
  (Status column) so they can be reactivated; reactivating does _not_
  re-enable the login - do that in Users. You cannot deactivate or delete
  your own identity.
- **Off means off, whichever path.** The same cascade runs from the API
  (`PUT /api/identities/{id}` with `is_active: false`) and from SCIM
  (`active: false` or DELETE). Each disabled login gets its own
  `user_status_changed` row (`via: identity_deactivated`), and sessions
  end for good: re-enabling a login later does not revive a cookie issued
  before the deactivation - the person signs in again. **[V]**
- **API note: `PUT` replaces the whole record.** Any field the body
  omits is cleared (username, e-mail, manager, department, ...) - send
  the full record, as the screen does. One exception: an omitted
  `is_active` leaves the status as it is, so an edit can never reactivate
  someone by accident. Only an explicit `is_active: true` does. **[V]**
- **Who can act on whom.** `certification_admin` manages any person's
  record - including a `system_admin`'s - and can therefore disable that
  login. That is a denial-of-service exposure, not an escalation (Users,
  roles and API keys stay `system_admin`-only). Two `system_admin`
  identities can deactivate each other - and so can a
  `certification_admin`, the last one included - and the last active
  `system_admin` has no self-service recovery. Keep a second
  `system_admin`, and treat `certification_admin` as the privileged role
  it is.
- **Delete is for mistakes only.** A person with a login or linked accounts
  answers 409, and the dialog offers _Deactivate instead_. A person with
  neither is removed and audited (`identity_deleted`).

![Identities](screenshots/03-identities.png)

### 4.3 Sources

Data sources (CSV upload, LDAP, Entra ID, SQL) and their
accounts. Create-source is a modal with owner autocomplete (typeahead over
real identities — the owner field takes an **employee ID**). Connector
configuration, manual **Sync now**, sync history, and account linking
(single or bulk by username/e-mail) all live here.

![Sources](screenshots/04-sources.png)

> **Note:** connector sync creates accounts and the entitlement catalog, and
> deliberately leaves `account.entitlement_id` / `account.identity_id` NULL —
> linking access to identities is a separate, explicit step (bulk-link or
> CSV import). This is by design; the "Unlinked accounts" counter surfaces
> the work remaining. **[V]**

**Editing a source.** Source metadata is editable after creation — name,
description, type, owner, and the active flag — via `PUT /api/sources/{id}`.
Keys absent from the request keep their stored value, so a partial update
cannot silently wipe a field; a blank `description` or `owner_employee_id`
clears it. Retyping a source that still holds connector config or a connector
secret is refused (409) — both are adapter-specific; clear the connector first with
`DELETE /api/sources/{id}/connector`. **[V]**

**Deleting a source.** `DELETE /api/sources/{id}` removes the source and
everything that hangs off it: its accounts, its entitlement catalog and its
sync runs (the database cascades; a CSV source and an LDAP source behave the
same). Inactive SoD rules that pointed into the catalog are removed with it
and named in the audit. Active ones block the delete: the call answers
**409** with a message of the form `Source is referenced by active SoD
rule(s): <rule names>. Deactivate or retarget the rule(s) before deleting
the source` — so the catalog cannot vanish out from under a rule that is
still enforcing. Deactivate or retarget those rules under SoD Rules, then
repeat the delete. The `source_deleted` audit entry records what went:
`accounts_deleted`, `entitlements_deleted`, and `rules_removed` (the names
of the rules removed with the catalog). **[V]** (Appendix E). In the admin
UI, the Sources page's **Delete** action calls this endpoint: its
confirmation states what goes (the accounts, the catalog and the sync
history), and a 409 names the rules and offers the way to SoD Rules.

The owner is returned on both the list and detail responses, because it
drives `source_owner` reviewer resolution: if a source has no owner **with a
login account**, preview reports every one of its accounts as skipped
("source has no owner with a login"), and starting it creates no reviews.
**[V]** for the message and the skip path (read from the campaign preview code);
the 2026-12-22 live run used a source whose owner had a login (`skipped=0`,
Appendix B), so the no-owner case itself was not exercised live.

**Upload semantics.** One account carries exactly one entitlement reference
(REQUIREMENTS 3.3), so a snapshot that repeats an account value necessarily
supersedes the earlier row — the last row wins. The upload response reports
`entitlements_superseded` so that drop is visible instead of silent. **[V]**

### 4.4 Entitlements

The normalized access catalog with privilege levels. Stats header; privilege
changes are audited.

![Entitlements](screenshots/05-entitlements.png)

### 4.5 Campaigns

Certification campaigns: scope by source/department/privilege/orphans,
**Preview** (dry-run reviewer resolution — see exactly which reviews a start
would create and why any are skipped), then **Stage → Start**. Starting
regenerates reviews and enqueues reminder e-mails. Campaigns auto-complete at
100% decided.

![Campaigns](screenshots/06-campaigns.png)

Campaign **detail** shows metrics, the review queue and per-review decisions:

![Campaign detail](screenshots/15-campaign-detail.png)

Campaign **report** (report_viewer and up) renders the decision record with
identities, entitlements, risk bands and reviewer attribution, with a CSV
export:

![Campaign report](screenshots/16-campaign-report.png)

### 4.6 Risk

Unreviewed-access age × privilege-weighted risk per identity, with reports.
Risk windows are configured via `IAG_RISK_UNREVIEWED_DAYS`.

![Risk](screenshots/07-risk.png)

### 4.7 SoD Rules

Segregation-of-duties rules: toxic entitlement combinations. Violations
surface in campaign previews and review details (flagged rows), so reviewers
see the risk before deciding.

> **Note:** evaluation covers the one entitlement reference an account
> carries from a CSV upload (4.3). Accounts created by connector sync carry
> none (see the note in 4.3), so their group memberships are in the
> entitlement catalog but are not evaluated against SoD rules yet; a rule can
> only flag an account whose access came in through a file.

![SoD rules](screenshots/08-sod.png)

### 4.8 Remediation

Decision-triggered rules with four action types — `notify_owner` e-mail,
`webhook`, and `enforce` (directory write-back: LDAP member removal / Entra
group writes / SQL statements). Rules filter by privilege level and
entitlement pattern; approval gating is per-rule (on by default — leave it on
until you trust a rule). The action queue shows each action's lifecycle
(pending_approval → completed/failed) with approve/cancel/retry.

The **SCIM provisioning** card also lives here — see
[§7](#7-scim-provisioning-and-enforcement).

![Remediation](screenshots/09-remediation.png)

Validated behavior **[V]**: a low-privilege notify e-mail fired without
approval; high/very-high actions queued as `pending_approval`; a webhook rule
delivered to a live sink; every state change appended to the audit chain.

### 4.9 API Keys

Bearer-token machine access. Keys are shown once at creation (only a hash is
stored); role-scoped; read-only chokes apply per role; revocation is
immediate and audited. `keys-manage-keys` is blocked (a key cannot manage
keys).

![API keys](screenshots/10-api-keys.png)

### 4.10 Users

In-app user administration (system_admin): create users, assign roles,
activate/deactivate, trigger password resets. Login lockout after
`IAG_MAX_LOGIN_ATTEMPTS` failed attempts for
`IAG_LOCKOUT_DURATION_MINUTES`.

`Add user` has two modes. **Existing identity** picks a person from a sync,
a CSV import or the Identities tab; the picker marks people who already
have a login. **New person** creates someone who is in no feed yet:
employee ID and username (login name) are required, and the identity
(Source: manual) plus the login are created server-side in one
transaction - a duplicate employee ID, username or e-mail answers 409 and
writes nothing. A login is never created for an inactive person. The
initial password is generated, shown once, and must be changed at first
login.

Deactivating a login here ends its sessions for good: when it is
re-enabled, a browser still holding an older cookie is sent to the sign-in
page again rather than picked up where it left off. **[V]**

![Users](screenshots/11-users.png)

### 4.11 Reminders (outbox)

The review-reminder e-mail queue with retry/dead-letter. Reminder cadence and
stuck-row reclaim are env-tunable; delivery is adaptive SMTP (STARTTLS when
offered, AUTH when offered) or log-only dev delivery when no SMTP host is
set.

![Reminders outbox](screenshots/12-reminders-outbox.png)

### 4.12 Reviews

The reviewer's queue: approve/revoke per review (revocation requires a
comment), bulk decisions, and history. Campaigns auto-complete on the last
decision.

![Reviews](screenshots/13-reviews.png)

### 4.13 Audit

The append-only, hash-chained audit log: paginated, filterable, CSV-export,
and a live **chain verification** badge. `record_hash = SHA256(prev_hash +
canonical_json(entry))`; the verify endpoint walks the full chain — it read
**Valid · 177 entries** on the validated instance **[V]**. SIEM consumers
pull the JSONL feed (`/api/audit/feed`) with `Last-Id` pagination and the
advertised chain head.

![Audit](screenshots/14-audit.png)

### 4.14 Theming

Light/dark themes via the header toggle (`button.theme-toggle`); the choice
persists. Both were walked live **[V]**.

![Dark theme](screenshots/17-theme-dark.png)

## 5. Roles and permissions

| Role                | Can do                                                   |
| ------------------- | -------------------------------------------------------- |
| system_admin        | Everything: users, settings, sources, campaigns, audit   |
| certification_admin | Identities, sources, entitlements, campaigns; view audit |
| reviewer            | Assigned reviews, decisions, own profile                 |
| auditor             | Read-only: campaigns, reviews, audit logs, reports       |
| report_viewer       | Read-only dashboards and campaign reports                |

Sessions are stateless signed tokens in an httpOnly cookie —
`base64url(payload).hmac_sha256`, not a JWT and with no server-side session
store, so any replica can verify a session. The payload carries the login's
`session_version`; a cookie whose version no longer matches the login is
refused (401). Deactivating a login, or any later status change, bumps that
version, so an old cookie never comes back to life (§4.10). API keys present
a Bearer principal with the same role chokes.

**Password changes are enforced server-side.** When an administrator creates
or resets a login, `must_change_password` is set. The SPA gates on it, and
the API enforces it too: a must-change session may only call
`/api/auth/me`, `/api/auth/logout`, and `/api/auth/change-password`.
Every other route returns `403 {"detail": "Password change required"}`, so a
temporary password cannot keep working through scripts or a reused session.
The change itself has teeth: re-submitting the current password is refused
(`400`, the flag stays set), and wrong `current_password` attempts count
toward the same lockout as login (`423` while locked). **[V]**

## 6. Connectors and sync

- **CSV upload** — natural-key entitlement upsert; simplest path to a
  populated catalog.
- **LDAP/AD** — DN-first search: the Base DN is searched with a scope
  (subtree by default, one level, or the Base DN's own object only) for an
  object class — `person` by default (Active Directory users),
  `posixAccount` for OpenLDAP-style directories, `*` for every entry under
  a DN that holds only accounts, or several classes comma-separated. No
  filter syntax is needed; a custom LDAP filter remains as an advanced
  override. The account value is the configured attribute (`sAMAccountName`
  by default) falling back to `uid`, `userPrincipalName`, `mail`; entries
  that have none of these (containers, groups) and the bind account itself
  are never imported. Each run records `accounts_fetched` and
  `entries_skipped` (shown in run history), so a search that matched no
  accounts is visible instead of a clean "done". Saving runs the real bind
  and a one-entry search with your filter and scope, so a bad scope, class
  or filter is refused at write time.
- **Entra ID** — group writes for enforcement; no local tenant is required
  for sync-only use.
- **SQL** — admin-supplied query; validation runs `LIMIT 1` for real; secrets
  are stored separately from the URL (`$SECRET` placeholder).
- **CSV / XLSX** — upload-only: no connector config, no schedule (these types
  have no adapter; `POST /api/sources/{id}/sync` answers 400). Upload a new
  file to refresh the snapshot.

**Catalog ids.** Every new entitlement gets the next number of a counter
(`ENT-00001`, `ENT-00002`, …); a number is never reused, even after the
row that carried it is deleted. An upload or a sync pass that creates an
entitlement holds that counter until it commits, so a concurrent one
**waits** for it instead of racing it — under load, two syncs that both
create entitlements run one after the other. If the counter is ever behind
the data (a restore from an older dump, a row inserted by hand), the upload
answers `409` naming the id and writes nothing; a sync pass in the same
state fails in the run history with the constraint's own text (the
allocator's number is the key to look for) and writes nothing either. **[V]**

**Connector lifecycle.** `PUT /api/sources/{id}/connector` merges config
(keys absent from the request keep their stored value; blank clears) and
validates it live before saving. The **secret is the one exception**: it is
write-only, and an absent `secret` or an empty one both keep the stored
secret byte-for-byte (nothing is re-sealed) — but a PUT still _opens_ it,
because the adapter validates the live bind with it; a wrong or rotated key
therefore surfaces as a 400 at save time, not in a worker hours later. Only
`DELETE /api/sources/{id}/connector` clears it —
config, secret, and schedule in one audited step
(`source_connector_cleared`). Blanking every config key through `PUT` also
empties the config, but the secret stays; a source cannot change type until
config **and** secret are both gone, so `DELETE` is the way to detach. It is
not a cancel: a sync run that already claimed the source finishes with the
config it loaded; only the next run is prevented. **[V]**

**Where the secret is stored.** Never in plaintext. Each connector secret
is sealed with `IAG_CONNECTOR_KEY` (Fernet, envelope `enc:v1:` in the
`connector_secret` column) and opened only when a worker binds. The app
refuses to _read_ a value that is not a sealed envelope — it never falls
back to plaintext — so a database that skipped migration 0011 fails loudly
at the first sync with "run `alembic upgrade head`". The API never returns
the secret; the UI shows only whether one is set.

Sync workers run inside app replicas (never a separate writer) on
`IAG_CONNECTOR_POLL_SECONDS`; stuck runs are reclaimed after
`IAG_CONNECTOR_STUCK_MINUTES`. Manual sync is available per source
(**Sync now**).

## 7. SCIM provisioning and enforcement

_(Condensed from the original SCIM guide — see git history for the long form
and `SPECS/feature-6-scim-provisioning-enforcement.md` for design.)_

**Provisioning** — off until enabled + token generated (endpoints answer 503
until then; audits record nothing). Point your IdP at
`/api/scim/v2/Users` with `Authorization: Bearer <token>`. Supported:
create/list(+filters)/PATCH(incl. `active`)/DELETE per RFC 7644. Every
`/api/scim/v2/*` response - the resources and the 400/401/404/409/503 error
envelopes alike - is `application/scim+json` (RFC 7644 §3.1); the request body
may be `application/scim+json` or `application/json`, and a body sent as
anything else (or with no `Content-Type`) is refused with a 400 envelope and
nothing is written. The IdP's
`externalId` is the join key — pick a stable one (UPN/employee number), or
records split. The token shows once; rotation revokes instantly. Turning a
person off through SCIM (`active: false`, or DELETE) also disables their
login(s) - one `user_status_changed` row per login, actor `scim` - exactly
like the Identities tab; turning the person back on does not restore the
login. **[V]**

**Enforcement rules** — action `enforce` with target `remove_entitlement`
(entitlement name must match the directory group name) or `disable_account`.
Approval on by default. CSV/spreadsheet sources have no write-back — their
actions fail loudly and requeue, never silently skip. After an approved
action completes, **Sync now** closes the drift window. Already-clean
directories complete as `already clean` without writing.

## 8. Operational runbook

### 8.1 Health & chain checks

```bash
curl -fsS http://localhost:8090/api/health        # {"status":"ok",...}
# login (cookie jar) then:
curl -fsS -b jar.txt http://localhost:8090/api/audit/verify
#   -> {"valid":true,"entries":N,"head":"<sha256>"}
```

### 8.2 Backend test suite

```bash
cd backend && uv sync
IAG_ENV=test IAG_SECRET_KEY=test-secret-key-0123456789abcdef0123456789abcdef \
  uv run pytest tests/ -q        # 390 tests, SQLite, no Docker needed [V]
```

### 8.3 Fault-tolerance smoke

`bash scripts/smoke.sh` — kills `iag-app-2`, expects service + chain to hold,
restarts and waits for healthy. For an isolated (renamed) stack use
`scripts/smoke.test.sh` with `BASE_URL`/`IAG_APP2_CONTAINER` exported.

### 8.4 Running an isolated clone (validated workflow)

<!-- prettier-ignore -->
```yaml
# compose.test.yaml (in the clone)
name: iag-test
services:
  iag-db:      { container_name: iag-test-db }
  iag-migrate: { container_name: iag-test-migrate }
  iag-app-1:   { container_name: iag-test-app-1, environment: { IAG_APP_BASE_URL: http://localhost:8091 } }
  # ... app-2, app-3, glauth, openldap similarly ...
  iag-nginx:   { container_name: iag-test-nginx, ports: !override ["8091:80"] }
```

```bash
python scripts/gen_env.py
docker compose -f compose.yaml -f compose.test.yaml --profile connectors up -d --build
# stack is now on http://localhost:8091; original on 8090 untouched
```

### 8.5 Live-proof battery

All proofs honor env overrides. The full set (13 scripts) with isolation:

```bash
export IAG_BASE_URL=http://localhost:8091 IAG_BASE=http://localhost:8091
export IAG_DB_CONTAINER=iag-test-db IAG_APP_CONTAINER=iag-test-app-1
export IAG_OPENLDAP_CONTAINER=iag-test-openldap IAG_GLAUTH_CONTAINER=iag-test-glauth
export IAG_APP_DB_PASSWORD=... IAG_BOOTSTRAP_ADMIN_PASSWORD=...   # from .env
export SINK_LOG=$PWD/smtp_sink_log.jsonl                           # for the smtp proof
uv run --no-project --with aiosmtpd python scripts/smtp_sink.py smtp_sink_log.jsonl 1025 &
```

**Ordering rules (validated):** `reminder` first (expects a solo campaign);
`risk → report → siem` in that order (siem needs ≥50 accumulated audit
entries, so run it late); `enforce`/`remediation` late; `smtp` last (its
campaign pollutes outbox counts). `report` and `remediation` are
order-sensitive — on a shared DB they may need solo runs on a fresh volume.
`live_remediation_check` additionally requires SMTP env (`SINK_LOG`) and, on
fresh databases, performs its own entitlement/identity binds (added 2026-08-26).

### 8.6 Reset to factory

```bash
docker compose down -v     # removes containers AND volumes (fresh DB, fresh bootstrap)
```

### 8.7 Lost connector key, key rotation, true downgrade

`IAG_CONNECTOR_KEY` has no escrow: it is the only thing that can open the
stored connector secrets. Three situations, three procedures. All three
require the app to be **stopped** — `docker compose stop iag-app-1 iag-app-2
iag-app-3` keeps the database up — so that no replica can write a secret
under the old key while the maintenance command runs.

**The key is lost.** Nothing decrypts the stored secrets anymore; that is
by design. Generate a new key, put it in `.env`, start the stack, then
**re-enter every connector's bind password** under Sources → connector for
each source. Until you do, that source's syncs fail with "stored connector
secret cannot be read with IAG_CONNECTOR_KEY (wrong or rotated key, or a
damaged row)" — the error names the fix and never prints the value.
Nothing else is affected: the catalog, campaigns and history stay intact;
only the bind credential was lost.

**Rotating the key** (planned, old key still known):

```bash
docker compose stop iag-app-1 iag-app-2 iag-app-3
docker compose run --rm \
  -e IAG_CONNECTOR_KEY_OLD="$OLD_KEY" -e IAG_CONNECTOR_KEY_NEW="$NEW_KEY" \
  iag-migrate /app/.venv/bin/python -m app.core.vault rotate
# -> {"rotated": N, "untouched": []}; exit 1 if any row was left untouched
# put NEW_KEY in .env as IAG_CONNECTOR_KEY, then docker compose up -d
```

`rotate` reads the two keys from the environment only (never from argv,
where `ps` would show them), re-seals every row in one transaction, and
reports a row it cannot open **by id**, leaving it untouched. An empty
`untouched` list is the only "all rotated" there is.

**Downgrading to a version before 0011** (a true downgrade, plaintext
returns): run `decrypt-all` **first**, then the migration — in that order,
so the downgrade never finds a value it did not write:

```bash
docker compose stop iag-app-1 iag-app-2 iag-app-3
docker compose run --rm -e IAG_CONNECTOR_KEY="$KEY" \
  iag-migrate /app/.venv/bin/python -m app.core.vault decrypt-all
docker compose run --rm iag-migrate /app/.venv/bin/alembic downgrade 0010
```

`decrypt-all` writes every sealed row back as plaintext and reports rows it
could not open (`left_sealed`) or that were never sealed (`not_sealed`)
by id. Both commands print ids only, never a secret.

## 9. Troubleshooting

User-facing errors - what sign-in, a source, a connector sync, SCIM or the people pages say, and the fix for each - are collected in `docs/TROUBLESHOOTING.md`, in the repository's `docs/` folder; this section keeps the operator and developer symptoms.

**All replicas crash-loop at boot: `IAG_SMTP_HOST set but missing:
IAG_SMTP_USER, IAG_SMTP_PASSWORD`** — fail-fast settings validation. Setting
_any_ SMTP host requires user+password, even for a local sink that offers no
AUTH. Set both (dummy values are fine for a no-AUTH sink) and recreate.
Consider upstream: warn instead of crash, or document on the knob. **[V]**

**Compose from a clone touched the wrong stack** — the compose file pins
project name `iag`, container names, and port 8090. Without the overlay
(§8.4), `docker compose up` in a clone adopts the _live_ project. Always use
`-f compose.yaml -f compose.test.yaml` in clones.

**`bash scripts/...` behaves oddly / env vars missing on Windows** — the
available `bash` may be WSL, which does not inherit arbitrary Windows env
vars (only `WSLENV`-listed ones) and uses `/mnt/d/...` paths. Export inside
bash: `bash -c "export BASE_URL=...; cd /mnt/d/iag-test && bash scripts/smoke.test.sh"`.

**`.env` sourcing fails under bash (`$'\r': command not found`)** — CRLF
line endings. Normalize: `(Get-Content .env -Raw) -replace "\`r\`n","\`n" | Set-Content -NoNewline .env`.

**Live proof "no reviews created"** — campaign review generation skips
accounts with `identity_id IS NULL` (and source_owner mode needs a source
owner resolvable to a login). Link synced accounts (bulk-link) before
campaigning. **[V]**

**`live_remediation_check` failing on fresh DBs** — historical drift: the
script posted `owner_identity_id` where the API takes `owner_employee_id`
(silently dropped by Pydantic), and predated the sync-leaves-links-NULL
design. Fixed in the validation branch (contract fix + house-style binds).

**`iag-openldap` exited(1)** — the optional writable-LDAP proof container
(from the `connectors` profile). Not part of the default stack; restart with
`--profile connectors up -d` if running enforcement proofs.

**SIEM walker sees fewer entries than expected** — entries accumulate with
every proof; the check requires ≥50. Run it after other proofs (§8.5).

**Blank screenshots via browserbase-local (Stagehand)** — the local
Stagehand screenshot path produced byte-identical blank frames (4 KB) while
the DOM was live. The Playwright browser stack captured correctly; fall back
to it for headless capture. **[V]**

## 10. Appendix A — Validation evidence (2026-08-26)

Environment: isolated clone `D:\iag-test` (branch `validation/test-isolation`,
commit `c398464` + this guide), stack `iag-test` on port 8091, original
production stack untouched throughout.

| Check                          | Result                                                                                                                       |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------- |
| Backend suite (pytest, SQLite) | **290/290 passed**                                                                                                           |
| Stack boot                     | migrate → bootstrap → 3×app healthy → nginx 8091                                                                             |
| Live proofs                    | **13/13 PASS** (11/13 in single-battery order; `report`+`remediation` pass solo on fresh volumes — ordering documented §8.5) |
| Fault-tolerance smoke          | **PASS** — replica killed, nginx served, chain valid, replica rejoined                                                       |
| UI walkthrough (real browser)  | login + all 13 views + campaign detail/report + dark theme — all render with live data                                       |
| Audit chain                    | `{"valid":true,"entries":177,"head":"3310dd78…"}`                                                                            |
| Health                         | `{"status":"ok","service":"iag-api","version":"0.3.0"}`                                                                      |
| Dashboard counters             | 10 identities · 24 accounts · 11 unlinked · 11 privileged · 8 active campaigns · 31 pending reviews                          |
| Campaigns                      | 10 total: 8 active, 1 completed, 1 cancelled                                                                                 |
| API keys / users               | 3 keys (audit-evidence rows retained by design) / 1 user                                                                     |

Fixes contributed during validation (cherry-pickable): env-overridable
container names in six live scripts; `live_remediation_check` contract fix +
binds; `smoke.test.sh`; this guide.

## 11. Appendix B — Validation evidence (2026-12-22)

Environment: local dev stack (compose project `iag`) on port 8090, Windows
host, seeded with a synthetic 30-identity / 3-source / 40-account dataset.

| Check                                    | Result                                                                                                               |
| ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| Backend suite (pytest, SQLite)           | **324/324 passed** (290 prior + 34 regression tests)                                                                 |
| Stack boot                               | `iag-db` healthy → migrate exited → 3× app healthy → nginx 8090                                                      |
| Health                                   | `{"status":"ok","service":"iag-api","version":"0.3.0"}`                                                              |
| Audit chain                              | `{"valid":true,"entries":121}` after a full campaign workflow                                                        |
| Dashboard counters                       | 31 identities · 40 accounts · 0 unlinked · 19 privileged                                                             |
| Source upload (duplicate account values) | 23 accounts, 17 entitlements, `entitlements_superseded: 5` — no 500                                                  |
| Reviewer resolution (`source_owner`)     | preview `in_scope=40, will_create=40, skipped=0`                                                                     |
| Review decisions                         | revoke-without-comment → 400; revoke + bulk approve → 23/40 decided                                                  |
| Authorization matrix                     | API key read 200 · write 403 · keys-manage-keys 403 · revoked 401 · anonymous 401                                    |
| Must-change gate                         | 403 on every non-auth route until the password is changed                                                            |
| Password-change rules                    | same password → 400 with the flag intact; five wrong `current_password` → 423; counters reset on a successful change |
| Connector retype with a leftover secret  | blanking every key empties the config but keeps the secret → retype still 409 until `DELETE …/connector`             |
| Connector lifecycle                      | retype while configured → 409; `DELETE …/connector` → retype 200; cleared source reports `configured: false`         |
| UI walkthrough (real browser)            | all 15 routes render with zero console errors and zero failed API calls                                              |
| RBAC in the UI                           | reviewer sees Dashboard + Reviews only; forbidden routes render a bare 403 with no nav shell                         |

Fixes contributed during validation:

- **CSV snapshot upload returned HTTP 500 on any real directory extract.**
  New `Account` rows were queued without a flush, so a second row for the same
  `account_value` passed the existence check and violated
  `uq_account_per_source` at commit. A real extract repeats accounts constantly.
- **`PUT /api/sources/{id}` was missing** — sources had Create/Read/Delete but
  no Update, so an owner could only be chosen at creation and never corrected.
- **A source's owner was write-only** — neither list nor detail returned it,
  which made `source_owner` reviewer resolution hard to diagnose.
- **`must_change_password` was a UI-only gate.** The API never enforced it, so
  an administrator's temporary password worked indefinitely via direct calls.
- **Retyping a connected source was a dead end.** The 409 said "clear the
  connector config first", but nothing could: `PUT …/connector` merges and
  always stores a non-empty JSON string (even `{}`), which the guard read as
  "configured". `DELETE /api/sources/{id}/connector` now exists, and the guard
  tests parsed emptiness instead of string truthiness.
- **A forced password change could be satisfied with the same password.**
  `change-password` never compared new against current, so the temporary
  password could be made permanent; wrong `current_password` guesses also
  did not count toward lockout. Both fixed.

## 12. Appendix C — Validation evidence (2026-12-23)

Environment: comparison stack (compose project `iag-test`, port 8091) built
from the branch, with migration `0010` (login session version) applied to a
clone of the dev database; the UI walkthrough ran on a throwaway stack from
the same image with a fresh database. Figures are copied from tool output.

| Check                                              | Result                                                                                                                                                                                                                                                                                                                                                                                                                     |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend suite (pytest, SQLite)                     | **363/363 passed** (324 prior + 39 regression tests)                                                                                                                                                                                                                                                                                                                                                                       |
| Migration `0010`                                   | fresh SQLite, an existing SQLite volume and the PostgreSQL clone all migrate; every login starts at version 0                                                                                                                                                                                                                                                                                                              |
| UI walkthrough (Playwright, Chromium, real clicks) | **23/23 checks** — sign-in; header fits a 1280 viewport (no horizontal overflow, Logout visible); add, edit, deactivate, reactivate and delete an identity (manager typeahead, duplicate 409 in the dialog); new person with a login, taken username 409, forced password change; live session revoked, old cookie dead after re-enable; delete dialog focuses Cancel; own identity protected; `certification_admin` scope |
| API calls during the walkthrough                   | the only non-2xx responses are the expected 401 / 403 / 409 of the guard acts                                                                                                                                                                                                                                                                                                                                              |
| Stack boot                                         | migrate exited → 3× app healthy → nginx 8091                                                                                                                                                                                                                                                                                                                                                                               |
| Health                                             | `{"status":"ok","service":"iag-api","version":"0.3.0"}`                                                                                                                                                                                                                                                                                                                                                                    |
| Dashboard counters                                 | 31 identities · 45 accounts · 5 unlinked · 19 privileged · 2 active campaigns · 0 pending reviews                                                                                                                                                                                                                                                                                                                          |
| Audit chain                                        | `{"valid":true,"entries":177}`                                                                                                                                                                                                                                                                                                                                                                                             |
| API keys / users                                   | 3 / 5                                                                                                                                                                                                                                                                                                                                                                                                                      |
| Screenshots                                        | `03-identities.png`, `04-sources.png`, `05-entitlements.png` and `11-users.png` re-captured from this build (`docs-forge capture --only`); the other 13 are unchanged since 2026-08-28. A full capture was taken and reviewed frame by frame: this clone's thinner campaign, review and SoD data made those pages (empty queue, no rules) less illustrative than the 2026-08 frames of the same, unchanged screens         |

Fixes contributed during validation are listed under `[0.4.0]` in
`CHANGELOG.md`: one deactivation cascade that also ends sessions for good
(migration `0010`), the CSV import row report and per-row flush, 409 instead
of 500 on duplicates and races, and a linear-time e-mail shape check
(CodeQL).

### Screenshot proof

Every screenshot in this guide is tied to the files that produced it by a
proof number, computed at documentation build time by
`scripts/docs-forge/proof.py` from the committed screenshot manifest (one
sha1 per image) and the seed fixture at
`scripts/docs-forge/profiles/iag/seed/fixture.json`, which the capture
adds. The forge rewrites the line below on every `export`; it never
accepts a hand-typed number. The build refuses when an image on disk is
not in the manifest, a manifest entry does not match its file, or the
capture reported problems - so an image edited by hand cannot be
published.

<!-- forge:proof start -->proof `2c277a1b12da` - 17 screenshots, fixture `ce445e529abe`.<!-- forge:proof end -->

## 13. Appendix D — Release check (v0.4.0, 2026-12-24)

Environment: the local dev stack (compose project `iag`, port 8090) rebuilt
from the release commit, and the backend suite plus the frontend build run
with the container build script (`iag-build.sh`) on a fresh clone of that
commit. Figures are copied from tool output.

| Check                           | Result                                                                                                           |
| ------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Backend suite (pytest, SQLite)  | `363 passed, 3 warnings in 226.51s (0:03:46)`                                                                    |
| Frontend build                  | `✓ built in 666ms`                                                                                               |
| Build line                      | `BUILD_SUMMARY pytest_exit=0 frontend_exit=0 total_seconds=234 head=d463dd3`                                     |
| Health (three replicas on 8090) | `{"status":"ok","service":"iag-api","version":"0.4.0"}`                                                          |
| Docs publish                    | the page and its screenshots only, through a pull request in the docs repo (`docs/release-checklist.md`, step 4) |

The backend and frontend code at the tag is that of commit `d463dd3`; later
commits on the release branch change documentation only.

## 14. Appendix E — Validation evidence (2026-12-25)

Environment: the source delete was proven twice on 2026-12-25 against the
branch that fixed it (`70f6f08`, merged as #65) — on the comparison stack
(compose project `iag-test`, port 8091, rebuilt from `70f6f08` for the proof
and put back on its `11d3bc3` pin afterwards) and on the local dev stack
rebuilt from main (port 8090), both on PostgreSQL with foreign keys enforced. A CSV source and an LDAP source
(glauth), each with a synced catalog, and SoD rules created on their catalog
rows through the API. Logs: `row36-source-delete-host.log` (8091) and
`row36-source-delete-8090.log` (8090) in the cubicle briefs. Figures are
copied from tool output.

| Check                                              | Result                                                                                                                                                                                                   |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Delete with two active rules on the catalog (CSV)  | **409**, `Source is referenced by active SoD rule(s): __row36_R1_9e05df, __row36_R2_9e05df. Deactivate or retarget the rule(s) before deleting the source.`                                              |
| One rule deactivated through the API, delete again | **409**, naming the one rule still active (`__row36_R2_9e05df`)                                                                                                                                          |
| Both inactive, delete                              | **200** `{"ok": true}`; accounts and catalog rows counted in the database before `(1, 2)` — one account, two catalog rows — and after `(0, 0)`; `rules_left=0`                                           |
| Audit                                              | `source_deleted` with `accounts_deleted: 1`, `entitlements_deleted: 2`, `rules_removed: ["__row36_R1_9e05df", "__row36_R2_9e05df"]`                                                                      |
| LDAP source, active rule on its groups, delete     | **409**, `… __row36_R3_9e05df …`                                                                                                                                                                         |
| Rule deactivated, delete                           | **200**; after `(0, 0)`; audit `accounts_deleted: 2`, `entitlements_deleted: 3`, `rules_removed: ["__row36_R3_9e05df"]`                                                                                  |
| Same proof on both stacks                          | `ROW36_PROOF A=409 B=409 C=200 C_audit=True D=200 D_audit=True` on 8091 and on 8090                                                                                                                      |
| Suite at the fix                                   | `449 passed` (6 regression tests: cascade, 409 guard, audit counts)                                                                                                                                      |
| UI                                                 | the Sources page's **Delete** action drives this endpoint (confirmation states what goes; a 409 names the rules and offers the way to SoD Rules); proven by the UI walkthrough, Act 16, which runs in CI |

The regression tests are `backend/tests/test_source_delete.py`; the live
scripts delete their proof sources through this API since #67.

## 15. Where to read more

- `README.md` — getting running
- `REQUIREMENTS.md` — domain rules, roles, invariants (the contract)
- `ARCHITECTURE.md` — stack, topology, resilience contract
- `SPECS/` — per-feature design specs (connectors, remediation, API keys,
  risk/reports/SIEM, SCIM/enforcement, RBAC/themes)
- `docs/polish-pass-2.md` — UI component and theming decisions
- `CHANGELOG.md` / `HANDOFF.md` — history and continuation notes
