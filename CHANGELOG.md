# Changelog

All notable changes to IAG are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning is
[SemVer](https://semver.org/).

## [Unreleased]

### Changed (release and pipeline)

- **The version has one source in the code.** `backend/app/__init__.py` states
  `__version__`; `main.py`'s FastAPI `version=`, `/api/health` and the OpenAPI
  document read it, where three hand-edited literals used to be.
  `importlib.metadata` was not an option: the project has no build backend and
  the image syncs with `--no-install-project`, so there is no `iag` distribution
  to ask - in the image, in CI or in a dev venv. `pyproject.toml` still states
  the version for packaging and release tooling; `tests/test_version.py` fails
  if the two disagree, so a release bumps two files and a half-done one is red.
  The Release image workflow's `verify` job checks that one file instead of
  counting two literals in `main.py`; the release checklist names it.

- **CI starts the connectors profile.** A new `connectors-smoke` job runs
  glauth and openldap (compose profile `connectors`) and proves each directory
  answers and a _seeded_ entry binds: `uid=lp-alice` on openldap (so the seed
  ran, not only slapd), `svc-iag` on glauth - by `ldapsearch` from inside the
  openldap container, the way the app reaches them (no host ports). Until now
  no job started the profile, so a Dependabot bump of either image was green
  for the wrong reason; that is also the precondition for moving openldap to
  2.x, which ignores the `LDAP_*` variables the compose file sets. Non-required
  like the UI walkthrough; the nightly's check-run counts it, and its
  `BUILD_SUMMARY` line gains `connectors=<result>`.

### Changed

- **The Sources page can delete a source.** `api.sources.remove` existed with
  no caller, although REQUIREMENTS 3.3 says deleting a source deletes its
  accounts - and the API has done it correctly since #65 (cascade, a 409 that
  names the active SoD rules). A Delete action in the row opens the house
  confirm dialog: what goes (accounts from the list, the catalog fetched once
  on open - `total`, so a large catalog is not under-counted - and the sync
  history), Cancel focused, no typed-name gate (the Identities convention;
  the audit records the counts). On the 409 the server's detail is shown
  verbatim and a "Go to SoD Rules" button routes to `/sod`; deactivating a
  rule is a policy act and stays there. The walkthrough gains Act 16 (seed a
  source and a rule through the API, counts and Cancel focus, 409 with the
  rule named, the button lands on `/sod`, deactivate, delete, row gone), and
  `tests/test_source_delete_ui_contract.py` replays that request sequence in
  the suite on every run. Bundle: js 364.58 -> 366.04 kB, gzip 105.43 ->
  105.79 kB, css unchanged.

- **`iag-openldap` moves to osixia/openldap 2.6.15** (compose profile
  `connectors`; the optional writable directory for enforcement proofs - the
  default stack does not run it). The 2.x image is a different contract, so
  this is not a tag bump: it reads `OPENLDAP_BOOTSTRAP_*` and ignores the
  `LDAP_*` variables 1.x read, listens on 3890/6360 instead of 389/636, and
  takes the root password only as a hash. `compose.yaml` sets the bootstrap
  variables, the same `{SSHA}` of the same throwaway proof password, enables
  the memberOf overlay through the image (`groupOfNames`/`member`/`memberOf`,
  stated explicitly), and mounts `deploy/enforce.ldif` into the image's
  data-LDIF `custom/` directory, where the bootstrap renders it after the
  entry that creates the suffix. `scripts/live_enforce_check.py` binds on
  3890, reads the overlay config with `slapcat` (the 2.x image closes
  `cn=config` to peercred), asserts it instead of repointing it by hand, and
  keeps the member re-touch - which is what computes the seeded members'
  `memberOf`, because the seed is loaded with `slapadd` and `slapadd`
  bypasses the overlay. The `connectors-smoke` job keeps the same
  seeded-entry bind on the new port, so the move has a referee. **No data
  migration**: the profile mounts no volume - the container is throwaway and
  the seed is applied at every start - so there is nothing to carry from the
  1.x layout. Dependabot's ignore of openldap majors stays, for the next one.

- **SCIM responses carry `application/scim+json`.** Every `/api/scim/v2/*`
  response - resources and the 400/401/404/409/503 error envelopes alike - now
  uses RFC 7644 §3.1's media type instead of `application/json`; the 204 has
  no body and therefore no media type. Request bodies are accepted as before
  (`application/scim+json` or `application/json`). The admin console's
  `/api/scim/config` and `/api/scim/token` stay `application/json`. The RFC
  requires the server to answer `scim+json`, so a conformant IdP already
  accepts it; a client that strictly demands `application/json` back was
  relying on our deviation. An undefined `/api/scim/v2/...` path - the bare
  prefix included, any method, `HEAD` and `OPTIONS` too - now answers the SCIM
  404 envelope in that media type instead of FastAPI's
  `{"detail": "Not Found"}` / 405 (+`Allow:`) in `application/json`, behind the
  same bearer gate; the media type follows the path, not the exception class -
  a `ScimError` raised outside `/api/scim/v2` would still answer JSON.

### Documentation

- **A troubleshooting page for user-facing errors.** `docs/TROUBLESHOOTING.md`
  has one section per symptom - deleting or retyping a source, the connector
  key, a sync run that skips the bind account, SCIM's 409/400/401, the 422
  body, the people and login guards, lockout, forced and changed passwords,
  the SoD scope - each with the message verbatim from the code, the cause,
  numbered fix steps and its source. Guide section 9 links to it and keeps
  the operator symptoms. It is written for retrieval as much as for reading:
  `scripts/docs-forge/ragflow_sync.py` syncs the repo's docs into a RAGFlow
  dataset for the support bot (idempotent by name and sha256, stdlib only,
  tested in the docs-forge unittest step).

- **The guide documents deleting a source.** #65 made `DELETE
/api/sources/{id}` cascade (accounts, catalog and sync runs go with the
  source; a 409 names the active SoD rules on the catalog), but the admin
  guide still documented only `DELETE /api/sources/{id}/connector` — and the
  HANDOFF's 2026-08 gotcha still told live proofs to clean up via psql. The
  Sources section (4.3) now has a "Deleting a source" passage (what goes,
  the 409 and what to do, the audit fields, and the Sources page's Delete
  action that drives it), with the two live proofs as a new Appendix E; the
  gotcha carries a dated superseded line.

- **SoD scope, stated.** The admin guide's SoD Rules section (4.7) now says
  what the engine evaluates: the one entitlement reference an account carries
  from a CSV upload. Connector-synced accounts carry none (4.3's note says so,
  by design), so their memberships are in the catalog but not yet evaluated
  against rules - a rule can only flag access that came in through a file.
  The guide already documented both halves; this joins them, so a reader no
  longer assumes every account is checked.

- **Screenshot proof number.** `scripts/docs-forge/proof.py` derives a
  12-hex number from the committed screenshot manifest (file + sha1 per
  image, in file order) and, once the capture adds it, the seed fixture;
  `docs-forge export` writes it into the admin guide between
  `<!-- forge:proof start/end -->` markers and refuses to export when a
  profile declares `proof` and the block is missing, an image is not in the
  manifest, or a manifest hash does not match the file. The number is
  regenerated by the build and never typed. Not yet wired into the build
  attestation.

### Security

- **Validation errors no longer echo the submitted value.** FastAPI's default
  422 body carries `input` - the value that failed validation, or for a
  missing field the whole request body. On a credential field that is the
  credential itself: `POST /api/users` with a password under the minimum
  length answered `"input": "<the password>"`, and `POST /api/auth/login`
  without a password answered with the username that was sent - to any
  client that logs response bodies. The `RequestValidationError` handler now
  drops `input` from every non-SCIM 422; `type`, `loc`, `msg` and `ctx` are
  unchanged, so the diagnosis a client needs is intact. SCIM paths keep
  their 400 envelope byte for byte. Clients that read `input` from a 422
  (none in this repository) must stop.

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
  used — no second writer, no server-side store. A _failed_ change does not
  bump (it counts toward lockout as before). The UI already promised it
  (Layout.tsx: "Changing your password signs you out"); tests in
  `test_session_revocation.py`. Existing tests that changed a password and
  kept using the same cookie now sign in again on the new password.

### Build

- **The live-proof scripts delete their sources through the API.**
  `live_ldap_check.py` and `live_enforce_check.py` cleaned up a previous
  run's proof sources with psql - the workaround from when `DELETE
/api/sources/{id}` answered 500 instead of cascading. The API cascades
  now (accounts, catalog, sync runs), so the scripts use it: a `409` names
  the active SoD rules on the source's catalog, and the scripts deactivate
  those rules and retry once. psql remains only for what the API has no
  cascade for (campaigns, reviews, remediation). The two cleanup helpers are
  exercised against the real app in `tests/test_live_scripts_cleanup.py`.

- **The SQLite foreign-key pragma is bound to the engine it serves.** The
  `connect` listener that runs `PRAGMA foreign_keys=ON` was registered on
  the `Engine` class - so it fired for every engine in the process - and
  then asked the module-global app engine which dialect it was serving.
  Right only while the app engine is the SQLite one; the day it is Postgres
  and a test engine is SQLite, the pragma silently stops firing and the
  tests' delete semantics drift from production's. Now `build_engine`
  registers the listener on the SQLite engine it builds (the hook inspects
  nothing), and a sync twin, `build_engine_sync`, does the same for the
  sync callers - Alembic, scripts, sync probes in tests. The dialect is
  deliberately unreachable from a class-wide `connect` listener (the
  DBAPI connection carries none), which is why this is per-engine
  registration and not a one-line dialect check. Thirteen test sites built
  SQLite engines with a raw `create_engine` and had FK enforcement only as
  a side effect of the class-wide hook; under the per-engine bind they
  would have lost it with nothing red (a raw `create_engine("sqlite://")`
  reports `foreign_keys = 0`). They now come from the two factories, and a
  guard test fails on any SQLite engine a test builds outside them. Left
  raw on purpose: `connectors._sql_engine` (read-only SQL probe) and
  `alembic/env.py` (DDL only - SQLite batch migrations are safer with FK
  enforcement off).

- **The frontend bundle's size is printed by CI.** `frontend-build` ends with
  one line, `BUNDLE_SUMMARY js=<raw>kB js_gzip=<gzip>kB css=<raw>kB head=<7>`
  (gzip per file, summed; kB = bytes/1000), so a change to the bundle shows
  its cost in the run that causes it - the next React major, a new dependency.
  No budget gate: a hard limit on a vendor-driven number is deleted on the
  next major; the line makes the cost visible, the review decides. Today's
  number, and what it is made of: 364.58 kB raw / 105.43 kB gzip (CSS 10.08 kB
  raw). Of the raw JS, `react-dom` is 206.2 kB (57%), the app's own code
  106.7 kB (29%), `react-router` 38.5 kB (11%). The React 18.3.1 → 19.3.1
  bump took the bundle from 292.6 to 364.6 kB; `react-dom` alone accounts for
  +75.3 kB of that, the app code got 1.4 kB smaller. Nothing is left to
  tree-shake: the app imports only `react-dom/client`.

- **Two suite flakes end.** The webhook test's local HTTP server binds port 0
  instead of a fixed 8641 - two suites on one machine (two host builds at once)
  raced for it and one failed with "Address already in use". And
  `asyncio_default_fixture_loop_scope = "function"` is set explicitly in
  `pyproject.toml`: pytest-asyncio's "unset" warning printed at load on every
  run and was counted in the summary on some, so the suite read 3 or 4 warnings
  from run to run with no change to explain it. The count is now the same on
  every run.

- **The test client runs on `httpx2`.** starlette 1.6.0's `TestClient` imports
  `httpx2` first and falls back to `httpx` with a `StarletteDeprecationWarning`
  (seen on every run since #41, `fastapi/testclient.py:1`); the dev group now
  carries `httpx2`, so the fallback and the warning are gone - the suite's
  warnings drop from 4 to 3. The runtime stays on `httpx` (`connectors.py`), and
  the two mock-transport tests keep their `httpx.Request`/`Response` types for
  exactly that reason. `tests/test_testclient_httpx2.py` pins all three facts.

- **Nightly CI.** `ci.yml` runs `backend-tests` and `ui-walkthrough` on a
  schedule (`17 3 * * *`, main's HEAD) between releases, so drift - a dependency,
  a flaky test, a browser - surfaces while main is quiet instead of on the next
  PR. The run ends in one check-run named `nightly` on that commit, green only
  when both jobs succeeded (job `nightly-report`, `checks: write` scoped to it);
  the workflow run keeps the detail, the pytest step now records its own count
  line and exit code for the report. `frontend-build` is skipped on the
  schedule - the walkthrough's image build compiles the frontend on the same
  commit. Pull requests and pushes are unchanged.

- **Release images come from CI.** A tag `vX.Y.Z` runs the `Release image`
  workflow (`.github/workflows/release-image.yml`): it refuses a tag that
  differs from `backend/pyproject.toml`, runs the backend suite and the
  frontend build on the runner, builds the Dockerfile and pushes
  `ghcr.io/ponofinlayson-web/iag:X.Y.Z` (and `:sha-<12>`) with build
  provenance through `GITHUB_TOKEN` - no new secret - labels the image with
  the `BUILD_SUMMARY` line of the tagged commit, then pulls it back and
  fails unless `/api/health` answers the tag's version.
  `compose.release.yaml` runs the published image in place of the local
  build (`IAG_IMAGE_TAG=X.Y.Z docker compose -f compose.yaml -f
compose.release.yaml up -d`); `workflow_dispatch` is a dry run - build and
  proof, no push. Publishing stays a deliberate act: the owner pushes the
  tag.

- **CI asserts the lockfile.** `backend-tests` runs `uv lock --check` before
  `uv sync --frozen`: a `backend/pyproject.toml` edit made without `uv lock`
  is red on every pull request instead of being re-resolved quietly by
  `uv run`. The `Release image` workflow's `verify` job does the same before
  its suite, and refuses a version that `backend/app/main.py` does not name
  in both places (the `FastAPI(version=)` line and `/api/health`) - before
  anything is built or pushed.
- **GitHub Actions are pinned to commit SHAs.** Every `uses:` in
  `.github/workflows/*.yml` names the action's commit, with its tag in a
  trailing comment; Dependabot's `github-actions` ecosystem moves the SHA and
  keeps the comment, and a new release waits three days (`cooldown`) before it
  is bumped. The workflow that builds and pushes the release image signs in to
  the registry, so it runs with exactly the versions this pinned.
- **The Compose images are pinned by tag + digest.** `postgres`, `nginx`, `glauth` and
  `openldap` in `compose.yaml` - and the `uv` build stage of the `Dockerfile`, the one
  image that was still tag-only - name the digest their tag pointed to, and a pull
  fetches the bytes that digest names: a tag that moves upstream does not change the
  stack. Dependabot moves a tag and its digest together (`docker-compose` for the
  stack, `docker` for the `Dockerfile`): minors and patches grouped weekly, a major on
  its own - except `postgres` and `openldap`, whose majors are migrations (the postgres
  18+ image moves the data directory; openldap 2.x renamed its variables and ports)
  and are not proposed.

- **`passlib` is no longer a dependency.** It was declared in
  `backend/pyproject.toml` but never imported: passwords are hashed with
  `bcrypt` directly, with an explicit 72-byte truncation
  (`core/security.py`), and `hashlib.scrypt` is the fallback. A release of
  a dead dependency no longer produces a Dependabot pull request (its
  1.7.4 -> 1.9.6 bump rode in with the backend group).

- **Dependencies move only through reviewed pull requests.** Dependabot
  (`.github/dependabot.yml`) opens one pull request per ecosystem and week for
  the minor and patch updates of GitHub Actions, the Dockerfile images,
  `frontend/package-lock.json` and `backend/uv.lock` (security updates arrive
  on their own; a major upgrade is never folded into the weekly group - it
  arrives as its own pull request) and waits three days
  after a release before proposing it (`cooldown`). The Dockerfile pins `uv`
  (`ghcr.io/astral-sh/uv:0.14.0`) and its base images by tag and digest
  instead of `uv:latest`; CI installs the same uv version
  (`astral-sh/setup-uv` `version`), so the runner's uv equals the image's. A
  Dependabot pull request is reviewed and merged like any other (main is
  protected); a new major of `python` or `node` is ignored by configuration -
  a decision, not an update.

### Fixed

- **A source that has a catalog can be deleted.** `DELETE /api/sources/{id}`
  answered 500 for every source that had ever uploaded or synced: the
  route did `db.delete(s)`, the `accounts` relationship cascaded and the
  `entitlements` relationship did not, so SQLAlchemy nulled
  `entitlements.data_source_id` on the way out and the NOT NULL column
  refused. Only a source with accounts and no catalog deleted - the half
  that hid it; the tests deleted connectors only, and the live scripts
  cleaned up with psql. Now the catalog goes with its source (the column
  is NOT NULL and keyed to it). One guard, because the "obvious" fix has a
  trap: `sod_rules.entitlement_a_id/b_id` are `ON DELETE CASCADE`, so a
  plain cascade would have silently deleted every SoD rule pointing at the
  catalog. An **active** rule now blocks the delete with 409 naming the
  rules ("deactivate or retarget the rule(s) first"); inactive rules go
  with the cascade and are named in the `source_deleted` audit entry,
  which also records the counts of accounts and catalog rows that went.
  The relationship is `cascade="all, delete-orphan", passive_deletes=True`
  - not `passive_deletes` alone, which still nulls the FK of a collection
    that was loaded in the session (a test loads it, and fails with the
    original 500 if anyone simplifies it back). No UI change: the admin UI
    has no delete-source action.

- **A deleted entitlement's catalog id is never handed out again.** Both
  sites that create an entitlement - the CSV/connector sync and the
  snapshot upload - numbered `catalog_id` as `COUNT(*) + 1`. That is not a
  sequence: retire the highest `ENT-nnnnn` and the next insert reused its
  number with certainty, and the `UNIQUE` index could not see it (the row
  it would collide with is gone). A stable catalog id is the point of
  REQUIREMENTS 3.4. The number now comes from one counter row
  (`id_counters`, bumped with `UPDATE ... RETURNING` in the insert's own
  transaction, so a rolled-back insert rolls the counter back too), on
  PostgreSQL and SQLite alike; the `ENT-00001` shape is unchanged.
  Migration `0012` seeds the counter from the highest existing number, so
  the first id after the upgrade is one past it, never an existing one.
  Two consequences an operator should know: an upload or a sync pass that
  creates an entitlement holds the counter row until it commits, so a
  concurrent one waits for it instead of racing it; and if the counter is
  behind the data (a stale restore, a hand-inserted row), the upload answers
  `409` naming the id and writes nothing - the UNIQUE backstop, never a 500.

- **A SCIM write that loses a uniqueness race answers 409, not 500.** The
  uniqueness pre-check runs before the write; a second IdP request could commit
  the same `userName`, `email` or `externalId` between the check and the flush,
  and the database constraint then escaped as a 500 on `POST`, `PUT` and
  `PATCH /api/scim/v2/Users`. The constraint is now caught, the session rolled
  back (the losing request writes no identity and no audit row), and the
  pre-check re-run to name the attribute: `409 {"detail": "userName already
exists"}` in the standard SCIM error envelope, with a generic 409 as the
  fallback. The pre-check also reads columns instead of entities, which is
  what lets it run against a session that was just rolled back.
- **A campaign deadline with a timezone no longer answers 500.** `POST` and
  `PUT /api/campaigns` with an aware `deadline` (`2027-03-31T00:00:00Z` or an
  offset) failed on PostgreSQL (`can't subtract offset-naive and
offset-aware datetimes`: the column is TIMESTAMP WITHOUT TIME ZONE) and,
  on SQLite, stored the offset unconverted. An aware value is now converted
  to UTC and stored naive, the same way `expires_at` of an API key is; a
  naive value is taken as already UTC, and an unparsable one is still 422.
  Found by the documentation seed fixture. Regression tests cover create,
  update, clearing the deadline and the read-back shape.

- Nav links no longer wrap mid-label (`white-space: nowrap`, 13px). The first
  attempt (PR #29) also kept all 13 links on one line at any width, which
  made the page wider than the viewport below about 1545px: on Windows fonts
  (Segoe UI) by 169px at 1280, 83px at 1366 and 9px at 1440, with Logout
  clipped and the user box squeezed ("Change password" on two lines).
  **Fixed properly:** the nav may shrink (`min-width: 0`) and wraps whole
  links onto a second row (`flex-wrap: wrap`; each link stays on one line);
  the user box never shrinks or wraps. Measured on the built bundle in
  headless Chromium with Segoe UI: no horizontal overflow at 1280, 1366,
  1440, 1545 or 1920; Logout fully visible with a 20px margin on one text
  line; two nav rows below about 1565px (header 83px tall), one row above
  (52px); below about 1100px it takes a third row (header 116px at 1024,
  with one link on the last row) - 1280 is the smallest viewport the project
  tests. No script and no new component, and every section stays visible; an
  overflow menu remains the option if the nav outgrows two rows. The UI
  walkthrough now measures the header at 1280 (`A1b`), the check that would
  have caught this before release.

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
  Cancel); the Status select offered _Inactive_ for your own identity; the
  delete dialog focused _Delete_ (now _Cancel_); the Edit form joined the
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
  behind a confirmation that offers _Deactivate instead_ on 409. Created
  people carry the provenance flag `source = manual`; sync- and CSV-born
  people are listed alongside them (Source column). `system_admin` and
  `certification_admin` may write; others read. The buttons mirror the
  API's self-guards.
- **`POST /api/users` creates person and login in one transaction.** The body
  carries exactly one of `identity_id` (existing person) or `identity` (a new
  manual identity); a duplicate employee ID, username or e-mail rolls the
  whole request back (409, nothing written). The Users tab's `Add user`
  gains a _New person_ mode for someone who is in no feed yet (employee ID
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
  logins) and the Users tab's _New person_ mode; test count 337 → 347.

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
