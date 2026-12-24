# Changelog

All notable changes to IAG are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning is
[SemVer](https://semver.org/).

## [Unreleased]

### Security

- **Connector secrets are encrypted at rest** (`IAG_CONNECTOR_KEY`, Fernet,
  envelope `enc:v1:`). This reverses the 2026-08-20 decision recorded in
  migration 0004 ("plaintext by USER DECISION, D2 deferred"): the column
  has held plaintext since the first release (0.1.0, "Live connectors").
  Migration **0011** seals every stored value with the key the migrate
  container runs under, is idempotent (already-sealed rows are left
  byte-for-byte alone), leaves an envelope it does not recognise (`enc:v9`)
  untouched and reports its id, and refuses to run without a valid key.
  The app **never falls back to plaintext at read time**: a non-`enc:` value
  is refused with the fix in the message (`alembic upgrade head`), never
  any part of the value, so a deployment that skipped the migrate container
  fails loudly, not quietly. `IAG_CONNECTOR_KEY` is required in every
  environment — development included; the app refuses to start without it,
  and `docker compose config` refuses to render. `gen_env.py` generates one
  (for a fresh stack; an existing `.env` gets the key by hand — see the
  guide §3); `.env.example` and the admin guide (§3, §6, §8.7 lost-key
  runbook) document it. Maintenance commands, keys from the environment
  only: `python -m app.core.vault rotate | decrypt-all | generate-key`.
  Proof: `backend/scripts/_check_0011.py` (0010 volume with plaintext →
  sealed, re-run idempotent, refuses without a key). Tests: `test_vault.py`,
  and the raw-column assertions in `test_syncs_api.py` (the stored value is
  `enc:v1:` and opens back; a PUT with an empty `secret` keeps the sealed
  bytes unchanged — the secret is write-only and has no absent-vs-blank
  distinction; only `DELETE /connector` clears it).
- **A credential change ends every session of that login.** A password
  change (self-service) signs out the caller and every other device; an
  admin reset signs out the target. Mechanism: the existing
  `session_version` bump (`core/deactivation.py`) that deactivation already
  used — no second writer, no server-side store. A *failed* change does not
  bump (it counts toward lockout as before). The UI already promised it
  (Layout.tsx: "Changing your password signs you out"); tests in
  `test_session_revocation.py`. Existing tests that changed a password and
  kept using the same cookie now sign in again on the new password.

### Fixed

- Nav links no longer wrap mid-label (`white-space: nowrap`, 13px): the
  13-link `system_admin` nav renders every link on one line at 1440 and
  1280. **Known limit, measured:** the full header (brand + 13 links + user
  box) is wider than 1280 on every font tried, and on Windows (Segoe UI)
  about 10px wider than 1440 as well; a one-line header needs roughly a
  1450px viewport. Measured with the built stylesheet in headless Chromium:
  Linux fonts (system-ui) fit at 1440 with ~20px to spare and overflow 1280
  by ~160px; Segoe UI overflows 1440 by ~10px and 1280 by ~170px. Shrinking
  link padding to 8px is not enough, so the fix needs a layout decision
  (overflow menu or shorter labels), not a CSS nudge — open (#14).

## [0.4.0] - 2026-12-24

First tag since v0.3.0 (2026-08-24). It covers everything recorded under the
untagged 0.3.1 entry below and the December 2026 hardening: identity
management from the Identities and Users tabs, source update and connector
clear, a server-side auth gate, LDAP DN-first search, and the fixes the
verification pass found (CSV import, sessions, audit, a ReDoS in the e-mail
check). The quoted build, health and test lines of the tag are in the admin
guide's release appendix and in `HANDOFF.md`.

### Changed (release and pipeline)

- **CI** (#26): every job carries `timeout-minutes` (20 backend, 15
  frontend) and the test step runs without `-x`, so a red run prints the
  whole failure list and a green run prints the full count.
- **docs-forge `publish` owns only what it produces.** It copies the page
  and the screenshots into the docs repo, formats the page as that repo's
  CI does (prettier; the content is verified letter-for-letter before it
  is written) and commits on a `docs/publish-<date>-<sha>` branch for a
  pull request. The old mirror replaced the whole repo - it would have
  deleted `.github/` and `LICENSE` (found in the 2026-12-24 review; last
  run 2026-08-28, before those existed) - and pushed to the default branch
  with a token in the URL. The host-side `publish_docs.py` helper is
  retired; its checks live in `forge.py` now.
- **Release checklist** added: `docs/release-checklist.md`; the old
  `scripts/release.ps1` tagger is removed - it bumped two of the version
  surfaces and pushed `HEAD` straight to the default branch, which the
  protected `main` rejects.
- **Version surfaces** at 0.4.0: `pyproject.toml` and `uv.lock`,
  `package.json` and its lock, `main.py` (FastAPI title, `/api/health`),
  `README.md`, `SECURITY.md`, the admin guide's title and release appendix.

### Docs

- **CSV-on-URL is not a feature.** No such connector exists (connectors:
  ldap, entra, sql); csv/xlsx are upload-only. An earlier guide revision
  listed it; #24 corrected the guide, README and docs export, and the
  roadmap records it as deliberately dropped (2026-12-24).

### Fixed

- **The hand-entered e-mail shape check backtracked quadratically** (CodeQL
  `py/redos`, high, flagged on the pull request). Both quantified runs of the
  pattern could consume the same `.`, so a failing value such as `a@` followed
  by `!.` repeated 16,000 times and a space cost 1.6 s of CPU in one request
  on the dev machine - quadrupling with every doubling - on an unbounded
  field. The pattern is now unambiguous (sub-millisecond, same decisions on
  ordinary values) and anchored with `\Z`, so a trailing newline no longer
  passes. Every identity field is capped to its column (e-mail 254): an
  over-long value answers 422 at the door instead of a database error at flush
  on PostgreSQL. The SPA mirrors the caps with `maxLength`, and FastAPI's
  validation errors render as text (they showed as `[object Object]`).
- **CSV import: the update branch did not flush, so later rows' duplicate
  and cycle checks read stale state** (`autoflush` is off). A two-row file
  could plant an A <-> B manager loop, and a renamed username let the next
  row's duplicate through to the constraint (whole import 409). Found by
  the verification pass; every row is flushed as it is written.
- **`PUT /api/identities/{id}` re-validated a stored e-mail**, so a person
  provisioned by CSV/SCIM with e.g. `root@localhost` could not be edited or
  deactivated from the Identities tab. Only a changed e-mail is checked.
- **Re-enabling a login now bumps the session version too** (defence in
  depth for logins deactivated before migration `0010`), and
  `PUT /api/identities/{id}` answers 409 instead of 500 on a rename race.
- **Users: the password-reveal dialog now shows the clipboard error where
  it happens** (it was hidden behind the dialog and popped up later).
- **`PUT /api/identities/{id}` silently reactivated a deactivated person.**
  `is_active` defaulted to `true`, so a replace-all body that omitted it -
  the natural "change the department" call - flipped the person back to
  active. `is_active` is now optional with "absent keeps the current
  status"; only an explicit `true` reactivates.
- **A re-enabled login revived old sessions.** Session cookies are stateless,
  so a cookie issued before a deactivation became valid again the moment the
  login was re-enabled (found by the browser-level test). Logins now carry a
  `session_version` (migration `0010`) that deactivation bumps and the cookie
  embeds; a stale cookie is refused for good and the person signs in again.
- **The deactivation cascade was PUT-only.** SCIM `active: false` / DELETE
  and PATCH left the login active (access was still refused, but the Users
  tab showed a live login and no audit row existed). Every path now runs one
  shared cascade (`app/core/deactivation.py`).
- **CSV import: a duplicate username/e-mail was an IntegrityError 500 and a
  manager cycle could be planted.** Each offending row is now reported on
  its own line (`errors[]`) and skipped; the rest of the file imports.
- **`PUT /api/identities/{id}` accepted a blank or padded employee ID** (the
  canonical join key), and a rename onto a taken key was checked against the
  raw value. The ID is stripped, blank is 400, and the clash check uses the
  cleaned value.
- **A duplicate that slips past the pre-checks** (two requests in flight)
  now answers 409 from the UNIQUE constraint instead of a 500 - on
  `POST /api/identities`, `POST /api/users` and the CSV import.
- **Identities and Users screens:** the manager guard never fired (a stale
  closure reset the typed text on select); errors raised inside the Users
  tab's dialogs rendered behind them (now inside the dialog, cleared on
  Cancel); the Status select offered *Inactive* for your own identity; the
  delete dialog focused *Delete* (now *Cancel*); the Edit form joined the
  manager client-side, which could not resolve a manager past the first
  page (responses now carry `manager_employee_id`).
- **CSV snapshot upload returned HTTP 500 on any realistic directory extract.**
  New `Account` rows were queued without a flush, so a second CSV row for the
  same `account_value` still passed the existence check and the queued INSERT
  violated `uq_account_per_source` at commit. Every existing test used one
  entitlement per account, so the suite never exercised it.
- **`must_change_password` was enforced only by the SPA.** The API never
  checked it, so an administrator-set temporary password kept working
  indefinitely for any caller that skipped the UI (curl, scripts, a reused
  session). A must-change session may now reach only `/api/auth/me`,
  `/api/auth/logout`, and `/api/auth/change-password`; everything else is 403.
- **Retyping a connected source was a dead end.** `PUT /api/sources/{id}`
  refused a `source_type` change while connector config was present (409,
  "clear the connector config first") but nothing could clear it: the guard
  tested string truthiness, and `PUT …/connector` always stores a non-empty
  JSON string — even `{}`. The guard now tests parsed emptiness, and
  `DELETE /api/sources/{id}/connector` actually clears it (see Added).
- **`entitlements_superseded` over-counted.** An account that existed with no
  entitlement reference and received its first one on re-upload was reported as
  superseded. Only a replacement of an existing reference counts.
- **`PUT /api/sources/{id}` could not distinguish `null` from "absent".** With
  `str | None = None` fields, `{"description": null}` and an omitted key were
  the same request. Absent-vs-null is now decided on `model_fields_set` for
  `description` and `owner_employee_id`: absent keeps the stored value, `null`
  or blank clears it.
- **`change-password` accepted the current password as the new one.** A
  must-change user could re-submit the temporary password and clear the flag
  without changing anything, defeating the gate. Now 400 ("New password must
  differ from the current password").
- **`change-password` failures did not count toward lockout.** With the gate
  in place this was the one thing a hijacked must-change session could do,
  and a wrong `current_password` returned 400 without touching the login
  counter — an unlimited password oracle. Failures now increment the same
  counter; the endpoint answers 423 while locked, like login.
- **`put_connector` and `trigger_sync` still read the raw config blob.** A
  malformed blob 500'd the next connector PUT, a stored `"{}"` let
  `trigger_sync` enqueue a run the UI showed as not configured, and an
  explicit JSON `null` survived the merge filter as a configured key. All
  three now use the parsed-emptiness rule; `null` clears like a blank.
- **The owner audit mixed identifiers.** `changes.owner_employee_id` recorded
  the identity PK on `from` and the employee id on `to`. Both sides are
  employee ids now.
- **Deactivating a person did not deactivate their login.** `Identity.is_active`
  was a list filter and a risk signal only: login checked `users.is_active`
  alone, so a deactivated person could still sign in and keep a live session.
  Deactivating a person now deactivates their login(s) in the same
  transaction (one `user_status_changed` audit row each,
  `via: identity_deactivated`); login and the session check refuse an
  inactive identity whichever path deactivated them (Identities tab, SCIM,
  API); self-deactivation is 400. Reactivating the person does not restore
  the login.
- **A deactivated person vanished from the Identities tab.**
  `GET /api/identities` filtered active-only with no way to ask otherwise, so
  the only screen that could reactivate someone could not show them. New
  `include_inactive` query parameter (default unchanged: active only).
- **Identity create/edit: duplicates, blanks, and deletes.** A duplicate
  username or e-mail surfaced as an IntegrityError 500 and a blanked field
  stored `""` in a UNIQUE column; both are now 409 / NULL.
  `DELETE /api/identities/{id}` had no referential guard for a person with a
  login or linked accounts (cascade or 500 depending on the database) and now
  answers 409.
- **A login could be created for an inactive person** (`POST /api/users` with
  `identity_id`); now 409.

### Added

- **`identity_updated` records what changed:** a `changes` object with
  before/after per field (the manager by employee ID), so a renamed login
  name or a new manager can be reconstructed from the audit trail.
- **`manager_employee_id` on every identity response** (resolved
  server-side), so a client round-trips a `PUT` without joining the manager.
- **E-mail shape validation** for hand-entered identities (`POST`/`PUT
  /api/identities`, `POST /api/users` with `identity`): 400 for anything not
  shaped like `local@domain.tld`. Imports (CSV, SCIM) are not policed.
- **Local identity management** (REQUIREMENTS 4, "Identities: create, edit,
  delete"): the Identities tab has `Add identity`, `Edit` (manager by
  typeahead, pre-selected on edit), `Deactivate` / `Reactivate`, and `Delete`
  behind a confirmation that offers *Deactivate instead* on 409. Created
  people carry the provenance flag `source = manual`; sync- and CSV-born
  people are listed alongside them (Source column). `system_admin` and
  `certification_admin` may write; others read. The buttons mirror the
  API's self-guards.
- **`POST /api/users` creates person and login in one transaction.** The body
  carries exactly one of `identity_id` (existing person) or `identity` (a new
  manual identity); a duplicate employee ID, username or e-mail rolls the
  whole request back (409, nothing written). The Users tab's `Add user`
  gains a *New person* mode for someone who is in no feed yet (employee ID
  and login name required); the existing-identity picker marks people who
  already have a login.
- **`include_inactive=true` on `GET /api/identities`** - see Fixed; typeaheads
  keep the active-only default.
- `Typeahead` accepts an optional `initial` item for edit forms.
- **`PUT /api/sources/{id}`** — the U in the CRUD that `REQUIREMENTS.md` §4
  promises. Sources previously had Create/Read/Delete only, so an owner could
  be chosen at creation and never corrected (which silently broke
  `source_owner` reviewer resolution for every existing source). Absent keys
  keep their stored value; blank `description` / `owner_employee_id` clears.
- **Source owner is now readable.** `GET /api/sources` and
  `GET /api/sources/{id}` return `owner_identity_id` and a resolved `owner`
  block (`identity_id`, `employee_id`, `username`), because the owner drives
  reviewer resolution.
- **`entitlements_superseded` on CSV upload.** One account carries one
  entitlement reference (REQUIREMENTS 3.3), so a snapshot that repeats an
  account value supersedes the earlier row. That drop is now reported in the
  response and in the `source_upload` audit entry instead of being silent.
- **`DELETE /api/sources/{id}/connector`** — clears connector config, secret
  and schedule in one audited step (`source_connector_cleared`); answers
  `{"cleared": false}` when there was nothing to clear. This is the action the
  retype guard's 409 was always pointing at. Its audit entry records what was
  dropped (`had_secret`, `interval_minutes`). It is **not a cancel**: a run
  that already claimed the source finishes with the config it loaded.
- **`PUT /api/sources/{id}` echoes `description` and `source_type`** in the
  response, so a client need not GET to confirm what it just set.
- **The must-change allow-list is `root_path`-safe.** It compared the raw URL
  path; routing matches on the root_path-stripped path, so under a prefixed
  deployment the user would have been locked out of `/api/auth/me` itself.
- **LDAP connector: DN-first search.** `scope` (`subtree` by default, `one`,
  `base`) and `object_class` (`person` by default; `*` = every entry;
  comma-separated = any of them) replace hand-written filters for the
  common case; the custom `filter` stays as an advanced override. Entries
  without an account attribute (containers, groups in a wildcard search)
  and the bind account itself are never imported. Sync-run stats gain
  `accounts_fetched` and `entries_skipped`, shown in run history, so a run
  that fetched nothing against a populated source is visible instead of a
  clean "done" (found live: a glauth source synced "successfully" with 0
  accounts because the AD default filter matched nothing).

### Changed

- **LDAP account-value fallback order** is `account_attr` → `uid` →
  `userPrincipalName` → `mail`; previously `uid` was not consulted and the
  entry DN was the last resort, so posix-style directories imported
  `eng1@corp.example.com` — or containers under their DN — unless
  `account_attr` was set explicitly.
- **LDAP save-time validation probes with the configured filter and scope**
  (LIMIT 1) instead of a generic `(objectClass=*)`; an invalid `scope` or
  `object_class` is refused before any connection is made.

### Docs

- Frozen contract wording corrected with the user's approval (2026-12-23,
  recorded in HANDOFF Q8): `ARCHITECTURE.md` (resilience contract item 2,
  request flow item 3) and `REQUIREMENTS.md` (§4 Auth, §5 Security) said
  sessions were JWTs; they are signed stateless tokens
  (`base64url(payload).hmac_sha256`) carrying the login's session version,
  in an httpOnly cookie. Behaviour unchanged - only the description was
  wrong.
- Documentation accuracy pass (2026-12-23). The guide called sessions JWTs;
  they are HMAC-signed stateless tokens that carry the login's session
  version. Its validation header and the new Appendix C cover the
  2026-12-23 session, and the Identities / Users / Sources / Entitlements
  screenshots are re-captured from the current build (`docs-forge capture
  --only`). README lists identity
  and user administration and no longer calls the public site "current" by
  definition (it is the published copy and can lag); CONTRIBUTING and AGENTS
  point at the guide for the test count instead of carrying their own
  (§8.2: 361 → 363). MDX regenerated with `forge export`.
- No CSV-on-URL connector exists, and the docs no longer say it does
  (2026-12-23). `backend/app/core/connectors.py` registers LDAP, Entra ID and
  SQL adapters only, and the git history holds no other
  (`git log -S CsvAdapter -- backend` is empty); CSV and XLSX sources are
  upload-only by design (`POST /api/sources/{id}/sync` answers 400 for them).
  The guide overview, §4.3 and its connector list, the README feature list and
  the marketing site now name the three live connectors. The `[0.3.0]` entry
  below still lists CSV-on-URL and is left as written; this note is the
  correction. MDX regenerated.
- Admin guide 4.2 / 4.10 / 7: "off means off" across every path (Identities,
  API, SCIM), status is never changed by omission on `PUT`, who can act on
  whom (`certification_admin` exposure; keep two system admins), a re-enabled
  login needs a fresh sign-in, the audit `changes` diff, the CSV import row
  report; 8.2 test count 324 -> 361. MDX mirrors regenerated in sync.
- Admin guide: document source editing, owner visibility, upload supersede
  semantics, server-side password-change enforcement, and the connector
  lifecycle (merge-on-PUT, DELETE to detach), and the password-change rules
  (same password rejected, failures count toward lockout); test count
  290 → 324; new Appendix B with validation evidence (2026-12-22). The
  admin-guide edits live in `docs/admin-guide.md`, the source `forge export`
  regenerates the MDX from.
- Admin guide §6 (2026-12-23): the LDAP connector is DN-first — scope, object
  class, skipped entries, new run-stats fields; the connector form is
  relabelled accordingly (scope select, object-class suggestions, advanced
  filter last).
- Admin guide §4.2 and §4.10 (2026-12-23): local identity management (add /
  edit / deactivate / delete, Source: manual, what deactivation does to
  logins) and the Users tab's *New person* mode; test count 337 → 347.

## [0.3.1] - 2026-08-29

Never tagged: these changes were on `main` from 2026-08-29 and ship in the
`v0.4.0` tag. The entry stays as written.

### Added

- MIT license - the project is now open source under MIT, copyright
  Pono Finlayson.
- Contributor wiring: `CONTRIBUTING.md`, Code of Conduct, `SECURITY.md`
  with a disclosure policy, and issue/PR templates. PRs disclose AI
  assistance as a project convention.
- CI: backend tests (uv + pytest) and frontend build run on every PR
  and on push to `main`.

## [0.3.0] - 2026-08-24

Feature 7: RBAC user management and the theme system (light/dark with
accent dispersion). Users are administered in-app by system_admins;
the UI gains a validated light palette and a deliberate accent
hierarchy (identity + state, not decoration).

### Added

**User management (backend, system_admin)**
- `GET /api/users` - list with role, status, lock state, `last_login`
  from the most recent login audit row, and failure counts.
- `POST /api/users` - create a login account on an existing identity
  (admin-set password, `must_change_password` enforced; rejects
  identities that already have a user).
- `PUT /api/users/{id}/role` - change role; applies on the user next
  request (fresh DB role read), no re-login required.
- `PUT /api/users/{id}/status` - deactivate/reactivate. Users are
  never deleted, so the audit trail keeps referential integrity;
  deactivated users are rejected at login.
- `PUT /api/users/{id}/unlock` - clear lockout (failed-attempt counter
  and `locked_until`).
- `PUT /api/users/{id}/reset-password` - admin-set replacement with
  `must_change_password`.
- Self-guards: an admin cannot change their own role or deactivate
  their own account (409).
- All mutations audit-chained (`user_created`, `user_role_changed`,
  `user_status_changed`, `user_unlocked`, `user_password_reset`).

**Users view**
- DataTable over the user list: role/status badges, must-change and
  failure columns, last login, per-row actions (role, unlock when
  locked, deactivate/reactivate, reset password) with self-guards
  mirrored client-side as disabled buttons.
- Add-user modal with identity `Typeahead`, role picker, and
  generated-or-typed initial password (min 8).
- Reset/create passwords are revealed exactly once in a copy-now
  modal; never logged, never re-fetchable.

**Theme system**
- Light/dark themes via `data-theme` on `:root` with a pre-paint
  inline script in `index.html`: explicit choice (localStorage) wins;
  first visit follows the OS `prefers-color-scheme`; dark default.
  No flash of wrong theme on load.
- Sun/moon toggle in the top bar; choice is sticky across sessions.
- New tokens: `--accent-soft`, `--info`, `--overlay`; badge tints are
  token-derived (`color-mix`) so both themes stay in palette.

**Accent dispersion + stat semantics**
- Accent carries identity and state only: nav active link, card title
  bar, sorted-column indicator, active filter chips, admin/role
  badges. Buttons stay jade-filled; a `ghost` variant added for
  tertiary actions.
- `Stat` gains `ok`/`warn`/`bad` tones; Dashboard (unlinked/privileged
  pending = warn, active campaigns = ok) and Risk (critical = bad,
  high = warn, low = ok) now color by meaning.
- `Badge` gains `info` (source type, SCIM status) and `accent`
  (system_admin) tones.

### Changed
- `scripts/contrast_check.py` now validates the light palette with the
  same bar as dark (AA text, AAA text/muted on panels, badge-on-tint
  AA) and exits nonzero on failure. Light palette tuned to pass:
  muted `#47525f`, accent `#1b7450`, ok `#277044`, warn `#825d14`,
  info `#28659a`.
- Version markers unified at 0.3.0 (`pyproject.toml`,
  `package.json`, FastAPI app + `/api/health`; the latter two were a
  stale 0.1.0).

## [0.2.0] - 2026-08-24

UI Polish Pass 2: shared UI primitives, per-view conversions, and a jade
theme retune. Backend additions: SoD manual evaluation.

### Added

**Shared UI primitives**
- `Modal` component (Esc/backdrop close, focus trap with restore, wide
  variant) replacing all hand-rolled overlays (API key reveal, SCIM token
  reveal, review revocation).
- `Typeahead` debounced autocomplete (keyboard nav, `value` field for
  submit values distinct from display label).
- `DataTable` primitive: per-column text/select filters, header sort,
  global search with autocomplete chips, column show/hide + native
  drag-to-reorder in a Columns popover (pinned `id`/`name` excluded),
  sticky header + sticky first columns, per-view column prefs persisted
  to localStorage.

**Sources**
- Create-source modal with owner `Typeahead` over real identities
  (`GET /api/identities?q=`); unmatched owner text blocks submit with an
  inline error instead of silently passing an unknown ID to the API.

**Campaigns**
- Create-campaign modal (name, mode, description, deadline).

**SoD**
- Manual rule evaluation: `POST /api/sod/rules/{id}/run` evaluates a rule
  live across all identities, persists a `sod_evaluations` row with
  violations as JSON evidence (hash-chained audit entry, same discipline
  as every state change), and returns the violation list. Rules list now
  surfaces last-run (violations count + timestamp).
- SoD view: create-rule modal with debounced entitlement filtering; Run
  button per rule with a violations result modal (identity, entitlement
  pair, severity).

**Identities**
- Converted to `DataTable` (filters, sort, search chips) with active
  status and source columns; CSV export retained.

### Changed

**Theme**
- Accent retuned steel blue → jade (`--accent: #2fa87c` for text/links,
  new `--accent-strong: #17805c` fill ramp for buttons), all pairs
  WCAG-AA-validated against panel surfaces (white-on-fill 4.9, accent
  text 5.3–6.3, muted 8.0, text AAA 15.3).
- Buttons restyled as solid fills with distinct borders, hover/active
  states, and focus-visible rings (previously bare text-link pills).
- Table grid lines: visible column separators + row borders
  (`--border` bumped to `#3a4450`), so tables read as grids.
- Contrast bump: `--text` → `#eef1f5`, `--muted` → `#a8b1bd` (AAA on
  panels); badge tones unchanged.

## [0.1.0] - 2026-08-23

First release: complete clean-room rebuild of the IAG governance tool,
feature-complete against [REQUIREMENTS.md](REQUIREMENTS.md).

### Added

**Core governance**
- Identity model with canonical employee_id key, manager hierarchy
  (cycle-rejected), and role-based access: system_admin,
  certification_admin, reviewer, auditor, report_viewer.
- Data sources with CSV upload ingestion; entitlement catalog with stable
  natural keys (re-imports refresh, never duplicate) and privilege
  classification.
- Certification campaigns: draft → staged → active → completed/cancelled
  lifecycle, JSON scope filters (source, department, privilege,
  unlinked-only), reviewer resolution (source-owner or manager mode with
  fallback), single + bulk decisions, mandatory revoke comments,
  auto-completion at 100% decided, campaign reports with CSV export.
- Segregation-of-duties rules with read-side violation detection,
  surfaced in campaign previews and review details.
- Append-only, hash-chained audit trail written transactionally with
  every state change; chain-verification endpoint and a pull-only JSONL
  SIEM feed.
- Session auth with lockout, plus API keys for programmatic access.

**Live connectors (feature 2)**
- LDAP/AD, Microsoft Entra ID, SQL, and CSV-on-URL adapters with a
  fork-A sync worker (SKIP LOCKED claim, delivery outside transaction,
  stuck-run reclaim); upsert-only semantics — missing rows counted,
  never deleted.
- Live bind validation from the admin UI before saving connector
  credentials (secret stored write-only, non-secret config echoed back).

**Remediation & enforcement (features 3 + 6)**
- Decision-triggered remediation rules (AND filters, regex entitlement
  match, catch-all), high-privilege approval gate, action queue with
  retry/requeue/dead-letter and full snapshots.
- Deliverers: owner-notification email and webhook out of the box.
- Enforcement write-back arms — LDAP member removal, Entra group writes,
  SQL statements — all idempotent (clean state completes without
  writing), with per-adapter behavior documented in the admin guide.
- SCIM 2.0 provisioning router (token auth) plus identity lifecycle
  management UI (create/activate/deactivate into a SCIM target).

**Risk, reports, SIEM (feature 5)**
- Seven-signal risk engine (unreviewed-access age, privilege weighting,
  orphans, more), risk router, per-identity and campaign reports.
- SIEM pull-only feed serving audit entries as paginated JSONL.

**Email (feature 1)**
- Review reminder queue per reviewer with due dates, adaptive SMTP
  delivery (STARTTLS when offered, AUTH when offered, loud plaintext
  fallback), retry → dead-letter, cancellation-aware claims.
- Code-stored Jinja2 templates rendered at enqueue (template failure is
  a 400 at campaign start, never a silently dead email).

**UI polish from live browser testing (T3)**
- Connector config prefill from echoed storage; in-app revoke-comment
  modal; campaign scope editor (sources, departments, privileged-only,
  unlinked-only); remediation rule source filter.

**Operations**
- Docker Compose stack: nginx LB → 3 stateless FastAPI replicas →
  PostgreSQL 16, one-shot Alembic migrate container as the only schema
  authority, least-privilege DB roles, baked SPA bundle.
- `.env`-driven configuration for every knob (SMTP, worker cadences,
  session timeouts, risk window, CORS), documented in `.env.example`.
- `scripts/smoke.sh` fault-tolerance proof: kills a replica mid-service,
  expects uninterrupted service and a valid audit chain.
- Optional `connectors` compose profile with glauth (read-only LDAP) and
  OpenLDAP (writable) proof directories.

### Fixed

Live-container proofs caught three defects mocks could not (feature 6,
phase E):

- LDAP reachability probe treated `sizeLimitExceeded` (result 4) as
  failure — real directories return it for the size_limit=1 probe while
  remaining perfectly reachable.
- LDAP sync requested `attributes=['*']`, which never returns the
  operational `memberOf` attribute — entitlement mirroring would have
  silently produced zero rows against real directories.
- Audit chain forked under concurrent replicas: `SELECT ... FOR UPDATE`
  cannot serialize the head lookup under READ COMMITTED; replaced with a
  Postgres advisory transaction lock taken before the head read.
