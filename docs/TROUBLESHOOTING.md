# Troubleshooting

One section per symptom, for the people who use and run IAG. Every message
here is copied verbatim from the code that produces it (or from the admin
guide where the guide says it). Each section has the same shape: what you
see, the cause, the fix, where to look, and the source. Operator and
developer symptoms - compose, shell, proofs, screenshots - are not repeated
here: see section 9 of the [admin guide](admin-guide.md#9-troubleshooting).

## Sources: deleting a source is refused because active SoD rules point at its catalog

**What you see** - the Sources page's delete dialog shows the server's
`detail` verbatim (HTTP 409 from `DELETE /api/sources/{id}`) and offers a
"Go to SoD Rules" button:

```text
Source is referenced by active SoD rule(s): <rule names>. Deactivate or retarget the rule(s) before deleting the source.
```

**Cause** - deleting a source cascades its accounts, its entitlement catalog
and its sync runs. An active SoD rule points into that catalog, so the
catalog cannot vanish out from under a rule that is still enforcing.

**Fix**

1. Click "Go to SoD Rules" (or open SoD Rules from the navigation).
2. Deactivate each rule the message names, or retarget it to another source.
3. Return to Sources and delete the source again. It now succeeds; inactive
   rules that pointed into the catalog are removed with it.

**Where to look** - Sources page, SoD Rules page, the `source_deleted` audit
entry (`accounts_deleted`, `entitlements_deleted`, `rules_removed`).

**Source** - admin guide 4.3 and 4.7, Appendix E;
`backend/app/routers/sources.py` (`delete_source`);
`frontend/src/views/Sources.tsx`; PRs #65 and #69.

## Sources: changing a source's type is refused until the connector is cleared

**What you see** - the API answers 409 to `PUT /api/sources/{id}` with this
`detail`:

```text
Clear the connector config and secret before changing source_type (DELETE /api/sources/{id}/connector)
```

**Cause** - connector config and secret are adapter-specific: retyping the
source underneath them would leave the sync worker holding config for a
different adapter. Blanking every key through `PUT /api/sources/{id}/connector`
only empties the config and keeps the secret, so the 409 stays until the
connector is cleared.

**Fix**

1. Clear the connector: `DELETE /api/sources/{id}/connector` answers
   `{"ok": true, "cleared": true}` and drops the config, the secret and the
   schedule (audit `source_connector_cleared`). The source is now a plain
   CSV-upload source.
2. Change the type: `PUT /api/sources/{id}` with the new `source_type`.
3. Open the source's connector panel and enter the new connector's config.

**Where to look** - the source's connector panel on the Sources page
(`configured` / `not configured`), the `source_connector_cleared` audit
entry.

**Source** - admin guide 4.3 and 6, Appendix C ("Connector lifecycle");
`backend/app/routers/sources.py` (`update_source`, `delete_connector`);
PR #23.

## Startup: the app refuses to start, or docker compose config refuses to render, without IAG_CONNECTOR_KEY

**What you see** - compose stops before starting anything with the message
from `compose.yaml` (`${IAG_CONNECTOR_KEY:?set IAG_CONNECTOR_KEY in .env}`):

```text
set IAG_CONNECTOR_KEY in .env
```

An app replica that starts without the key fails settings validation at
boot (the same check runs in the migrate container):

```text
IAG_CONNECTOR_KEY is required in env '<env>'. generate one with: python -c "import secrets,base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

A key of the wrong shape is refused the same way:

```text
IAG_CONNECTOR_KEY must be a 44-character url-safe base64 key. generate one with: python -c "import secrets,base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

**Cause** - the key seals connector passwords at rest (Fernet). Every
environment needs a usable one and development is not given an ephemeral
key: stored secrets must survive a restart. Compose requires it for the
migrate container too, because migration 0011 seals any secret an earlier
version stored in plaintext.

**Fix**

1. Generate a key: `python -c "import secrets,base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`.
2. Put it in `.env` as `IAG_CONNECTOR_KEY=<key>`. When upgrading from 0.4.0
   or earlier, add the line by hand first: `scripts/gen_env.py` never
   overwrites an existing `.env`.
3. Use the same key for the migrate container and every app replica.
4. Back the key up with the database. Without it every stored connector
   secret is unreadable.
5. `docker compose up -d`.

**Where to look** - `.env`, `.env.example` (the `IAG_CONNECTOR_KEY=` line),
the `iag-migrate` and `iag-app-*` container logs.

**Source** - admin guide 3, 6 and 8.7; `backend/app/core/settings.py`
(`validate_connector_key`); `backend/app/core/vault.py` (`validate_key`);
`compose.yaml`; PR #29.

## Startup: a lost IAG_CONNECTOR_KEY makes every connector sync fail

**What you see** - the sync run fails and its error ends with the fix; the
same text is the 400 `detail` when the connector panel is saved:

```text
stored connector secret cannot be read with IAG_CONNECTOR_KEY (wrong or rotated key, or a damaged row); re-enter the connector's bind password under Sources -> connector
```

**Cause** - the key that sealed the stored secrets is gone. Nothing decrypts
them any more; that is by design. The app never falls back to plaintext.

**Fix**

1. Generate a new key and put it in `.env` (the steps above), then start
   the stack.
2. Re-enter every connector's bind password under Sources -> connector for
   each source.
3. Nothing else is affected: the catalog, campaigns and history stay
   intact; only the bind credential was lost.

**Where to look** - the source's sync history, the `source_connector_configured`
audit entry.

**Source** - admin guide 8.7 ("The key is lost"); `backend/app/core/vault.py`
(`open`, `ConnectorKeyError`); PR #29.

## Connectors: a sync run fails with "run `alembic upgrade head`" after an upgrade

**What you see** - the run's error in the source's sync history (the run
ended `failed`), or the 400 `detail` on `PUT /api/sources/{id}/connector`:

```text
ValueError: connector secret is not encrypted (no 'enc:' prefix): run `alembic upgrade head` (migration 0011) before starting this version
```

**Cause** - the database still holds a connector secret in plaintext, written
by a version before migration 0011, and the migrate container has not sealed
it. The app refuses to read a value that is not a sealed envelope rather
than fall back to plaintext.

**Fix**

1. Check `.env` has `IAG_CONNECTOR_KEY`: migration 0011 refuses to run
   without a valid key.
2. Run the migrate container: `docker compose up iag-migrate` (or
   `docker compose up -d`, which waits for it). Its command is
   `alembic upgrade head`, then the admin bootstrap.
3. Retry the sync with "Sync now".

**Where to look** - the source's sync history (`GET /api/sources/{id}/syncs`),
the `iag-migrate` container log, the `connector_secret` column (an `enc:v1:`
envelope once sealed).

**Source** - admin guide 6 ("Where the secret is stored") and 8.7;
`backend/app/core/vault.py` (`open`); `backend/app/core/sync_worker.py`;
PR #29.

## Connectors: the bind account is never imported as an account, and the sync run shows skip 1

**What you see** - the source's sync history line, with the run's counts in
place of the placeholders:

```text
<n> fetched / +<n> acc / <n> upd / <n> ent / <n> linked / miss <n> / skip <n>
```

A run that imported the bind account, for example, ends `... / miss 0 / skip 1`.

The number is the run's `entries_skipped` stat.

**Cause** - the bind account is a credential, never an identity: an LDAP
entry whose DN equals the configured `bind_dn` is counted in
`entries_skipped` and not imported. Entries with none of the account
attributes (`sAMAccountName`, `uid`, `userPrincipalName`, `mail` - containers
and groups returned by a broad search) are counted the same way.

**Fix**

1. `skip 1` with the bind account configured is expected: nothing to fix.
2. A larger `skip` means the search returned non-account entries. Narrow
   the filter or scope so it matches only accounts; saving the connector
   runs a one-entry search with your filter and scope.

**Where to look** - the source's sync history; the run's
`stats.entries_skipped`; the connector panel's field labelled
`Bind DN (optional; this account is never imported)`.

**Source** - admin guide 6; `backend/app/core/connectors.py` (the LDAP
fetch, the bind-account check); `backend/app/core/sync_worker.py`;
`frontend/src/views/Sources.tsx`.

## SCIM: the IdP gets 409 "userName already exists" on a user it pushes twice

**What you see** - `POST /api/scim/v2/Users` answers 409 with a SCIM error
envelope in `application/scim+json`; `detail` names the attribute that
collided (`userName`, `externalId` or `email`):

```text
{"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "status": "409", "detail": "userName already exists"}
```

When two creates race and the winner's row is not visible after the
rollback, the detail is:

```text
a unique value already exists
```

**Cause** - the identity already exists (the pre-write check), or two
requests were in flight at once and the UNIQUE constraint fired at the
flush. The failed write is rolled back and the check runs again, so the
IdP gets a protocol answer it can recover from instead of a 500.

**Fix**

1. Treat 409 as "already there": look the user up with a filter
   (`GET /api/scim/v2/Users?filter=userName eq "..."`) and PATCH or PUT it
   instead of re-posting.
2. Provisioning in parallel? Serialize the writes per user.

**Where to look** - the `scim_user_created` audit entry (only a 201 writes
one), the IdP's provisioning log.

**Source** - admin guide 7; `backend/app/routers/scim.py`
(`_assert_unique`, `_recheck_and_409`); `backend/app/core/scim.py`
(`ScimError.envelope`); `backend/tests/test_scim_api.py`; PR #42.

## SCIM: the IdP gets 400 "Invalid request body" for a body sent as text/plain or without Content-Type

**What you see** - `POST /api/scim/v2/Users` answers 400 with a SCIM error
envelope whose `status` is `"400"` and whose `detail` has the form:

```text
Invalid request body at <field>: <validator message>
```

Nothing is written: no identity, no audit row.

**Cause** - the request body is parsed as JSON only under a JSON media
type. `application/scim+json` and `application/json` are both accepted (201);
no `Content-Type`, or a non-JSON one such as `text/plain`, is refused rather
than guessed at. The validation handler renders every failure on `/api/scim/`
as a 400 SCIM envelope, never FastAPI's 422 body.

**Fix**

1. Configure the IdP to send `Content-Type: application/scim+json`
   (RFC 7644) or `application/json`.
2. Retry the request; every `/api/scim/v2/*` response comes back as
   `application/scim+json` whichever way the client named its body.

**Where to look** - the IdP's request headers; the 400 envelope's `detail`.

**Source** - admin guide 7; `backend/app/main.py`
(`validation_error_handler`); `backend/app/routers/scim.py`
(`ScimJsonResponse`); `backend/tests/test_scim_api.py`
(`test_create_media_types_an_idp_may_send`); PR #52.

## SCIM: the IdP gets 401 "Invalid SCIM bearer token"

**What you see** - every `/api/scim/v2/*` request answers 401 with the
header `WWW-Authenticate: Bearer` and this envelope:

```text
{"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "status": "401", "detail": "Invalid SCIM bearer token"}
```

A 503 instead means the surface is off:

```text
{"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "status": "503", "detail": "SCIM provisioning is not enabled on this installation"}
```

**Cause** - the bearer token is missing or wrong. SCIM tokens are their own
credential class: an API key is not accepted here, and rotating the token
revokes the old one instantly. 503 means provisioning is not enabled or no
token was generated.

**Fix**

1. On a 503: enable SCIM provisioning (`PUT /api/scim/config`).
2. Generate a token (`POST /api/scim/token`); it shows once.
3. Put that token in the IdP as the bearer secret.

**Where to look** - the SCIM settings (guide 7), the IdP's secret field.

**Source** - admin guide 7; `backend/app/routers/scim.py`
(`require_scim_token`, `admin_router`); `backend/app/core/scim.py`; PR #52.

## API: a 422 validation error no longer shows the value that was submitted

**What you see** - a request that fails validation answers 422 with a
`detail` list whose entries carry `type`, `loc`, `msg` and, where the rule
has one, `ctx` - and no `input`:

```text <!-- unpinnable: the 422 envelope is FastAPI's RequestValidationError body, not IAG text; IAG's part is the redaction of the submitted value, tested in backend/tests/test_validation_errors.py -->
{"detail": [{"type": "<error type>", "loc": ["body", "<field>"], "msg": "<validator message>", "ctx": {...}}]}
```

On `/api/scim/` paths the same failure is a 400 SCIM envelope instead.

**Cause** - `input` echoed the submitted value (for a missing field, the
whole body): a password that failed validation came back verbatim to any
client that logs the body. It is removed on purpose; this is not a bug to
re-enable.

**Fix**

1. Read `loc` for the field and `msg` (with `ctx`, for example `min_length`)
   for the rule it broke.
2. Correct the request. The value is deliberately not echoed back.

**Where to look** - the response body itself; `GET /api/openapi.json` for
each field's rules.

**Source** - `backend/app/main.py` (`validation_error_handler`); PR #37.

## People: deleting a person who has a login or linked accounts is refused - "deactivate it instead"

**What you see** - the Identities page's delete dialog shows the 409 `detail`
from `DELETE /api/identities/{id}` and offers a "Deactivate instead" button:

```text
Identity has <n> login(s) and <n> linked account(s) - deactivate it instead of deleting
```

**Cause** - a referential guard: the audit chain keeps actor ids and accounts
keep their owner. Deleting your own identity is refused the same way, because
every signed-in principal has a login.

**Fix**

1. Click "Deactivate instead" (or the row's "Deactivate").
2. Deactivating the person also disables their login(s); the row stays
   listed as `inactive`.
3. A person with no login and no linked accounts can be deleted: the
   dialog's confirmation reads `Deleted <employee id>.`.

**Where to look** - Identities page; the `identity_deactivated`,
`user_status_changed` (with `via`) and `identity_deleted` audit entries.

**Source** - admin guide 4.2; `backend/app/routers/identities.py`
(`delete_identity`); `frontend/src/views/Identities.tsx`; the UI
walkthrough, Acts 13a and 13b.

## People: adding a person with a taken username or e-mail answers 409 "<label> '<value>' is already in use"

**What you see** - the Add identity dialog (or Add user with a new person)
shows the 409 `detail` in its error text, and nothing is written:

```text
<label> '<value>' is already in use
```

With a taken username, for example: `username 'ui.person' is already in use`.
The same form for the other unique values: `email '<value>' is already in use`
and, for the employee ID, `employee_id <value> already exists`.

**Cause** - `username` and `email` are UNIQUE columns. The pre-write check
answers 409 instead of letting a hand-entered duplicate surface as an
IntegrityError 500; the constraints are the last word and answer 409 too
when two requests race.

**Fix**

1. Pick another username or e-mail, or cancel.
2. Meant to give the existing person a login? Open Add user and pick the
   person from the picker instead of creating a new one.

**Where to look** - the dialog's error text; the row that already holds the
value (search the Identities list).

**Source** - admin guide 4.2; `backend/app/routers/identities.py`
(`_reject_taken`, `_flush_or_409`); the UI walkthrough, Acts 5 and 8.

## Logins: creating a login for a person who already has one answers 409 "Identity already has a login account"

**What you see** - in the Add user dialog's person picker the name is
followed by `already has a login`; choosing it anyway shows the 409 `detail`:

```text
Identity already has a login account
```

A deactivated person answers 409 as well:

```text
Identity is inactive - reactivate it before creating a login
```

**Cause** - `users.identity_id` is UNIQUE: one login per person, and
provisioning access for a deactivated person is the one thing deactivation
exists to prevent.

**Fix**

1. Use the existing login: reset its password or re-enable it on the Users
   page.
2. For a deactivated person: reactivate the person on the Identities page
   first, then create the login.

**Where to look** - Users page (the login's `active` / `disabled` badge),
Identities page.

**Source** - admin guide 4.10; `backend/app/routers/users.py`
(`create_user`); `frontend/src/views/Users.tsx`; the UI walkthrough, Act 9.

## Sign-in: a new or reset password lands on "Change your password", and saving ends the session

**What you see** - after signing in with the temporary password the whole
page is the forced change (no navigation), heading `Change your password`:

```text
<username> — your password was set or reset by an administrator and must be changed before you can continue.
```

Click "Set new password" (labels: `Current password`, `New password (min 8
characters)`, `Confirm new password`). On success the browser is back on
"Sign in": the change signed the session out. Re-submitting the temporary
password as the new one answers 400:

```text
New password must differ from the current password
```

Any other API route meanwhile answers 403:

```text
Password change required
```

**Cause** - `must_change_password` is set when an administrator creates or
resets a login, and it is enforced server-side. A password change ends every
session of the login, this one included: a cookie is a bearer credential,
and whoever warranted the change may hold a copy.

**Fix**

1. Enter the current (temporary) password and a new one of at least 8
   characters, twice.
2. Sign in again with the new password. This is the expected flow.

**Where to look** - the `password_changed` audit entry; the user's
`must change` badge on the Users page clears.

**Source** - admin guide 5 ("Password changes are enforced server-side");
`backend/app/routers/auth.py` (`change_password`); `backend/app/routers/deps.py`;
`frontend/src/views/ForcedPasswordChange.tsx`; the UI walkthrough, Act 10;
PR #29.

## Sign-in: a locked account answers 423 "Account locked"

**What you see** - the Sign in page's error text after the allowed number of
failed attempts (HTTP 423):

```text
Account locked
```

The same text on the change-password form after wrong current passwords.
Before the lock, each failure shows `Invalid credentials` (401). A
deactivated login or person shows `Account disabled` (403).

**Cause** - `IAG_MAX_LOGIN_ATTEMPTS` failures (default 5) - on sign-in or on
`current_password` - lock the login for `IAG_LOCKOUT_DURATION_MINUTES`
(default 15). A successful sign-in or password change resets the counters.

**Fix**

1. Wait for the lockout to expire, or
2. have an administrator click "Unlock" on the user's row on the Users page
   (`PUT /api/users/{id}/unlock`, audit `user_unlocked`). A signed-in
   administrator can unlock their own login.
3. Sign in with the correct password.

**Where to look** - the `login` audit entries, the Users page, the two
settings in `.env`.

**Source** - admin guide 5, Appendix C ("Password-change rules");
`backend/app/routers/auth.py` (`login`, `change_password`);
`backend/app/routers/users.py` (`unlock_user`); `frontend/src/views/Users.tsx`.

## People and logins: your own row - Deactivate and Delete are disabled

**What you see** - on your own row in Identities the "Deactivate" and
"Delete" buttons are disabled; in the edit dialog the `inactive` status
option is disabled. On the Users page your own role control and
"Deactivate" are disabled. The API answers 400 to the same acts:

```text
Cannot deactivate your own identity
```

```text
Cannot change your own role
```

```text
Cannot deactivate your own account
```

**Cause** - self-guards: an administrator must not lock themselves out or
remove the principal the audit chain names.

**Fix**

1. Nothing to fix. Another administrator makes the change.

**Where to look** - Identities page and Users page, your own row.

**Source** - `backend/app/routers/identities.py` (`update_identity`),
`backend/app/routers/users.py` (`change_role`, `change_status`);
`frontend/src/views/Identities.tsx`, `frontend/src/views/Users.tsx`; the UI
walkthrough, Act 14.

## Sessions: a session ends after a password change or an admin reset (401, back to Sign in)

**What you see** - the next API request after the change answers 401 with
this `detail`, and the browser returns to Sign in:

```text
Not authenticated
```

After a forced change the change itself deletes the cookie. After an
administrator's reset (`PUT /api/users/{id}/reset-password`) the target's
next request gets the same 401; they sign in with the temporary password
and land on "Change your password".

**Cause** - expected behaviour (PR #29), and it is how session revocation
works: the change signs out every device holding a cookie for this login,
this one included. Sessions are stateless signed cookies, so there is
nothing to delete server-side. Every login carries a `session_version` that
the cookie embeds at issue time; every credential change (self-service
password change, admin reset, deactivation, re-enable) bumps the version -
that is the revocation - and a cookie whose version no longer matches is
refused.

**Fix**

1. Sign in again with the new password.
2. After a reset, sign in with the temporary password and change it.

**Where to look** - the `password_changed`, `password_reset` and
`user_status_changed` audit entries; `users.session_version`.

**Source** - admin guide 5; `backend/app/core/deactivation.py`
(`revoke_sessions`); `backend/app/routers/auth.py`;
`backend/app/routers/deps.py` (`get_current_user`); the UI walkthrough, Acts
10, 11c and 12b; PR #29.

## SoD Rules: an account synced from a connector is never flagged by a rule

**What you see** - a campaign preview shows no violation for an account that
was synced from LDAP, Entra ID or SQL, although a rule matches the groups it
is in. Accounts that came in through a CSV upload are flagged.

**Cause** - known limitation. Evaluation covers the one entitlement
reference an account carries from a CSV upload. Connector sync creates the
accounts and the entitlement catalog and deliberately leaves
`account.entitlement_id` / `account.identity_id` NULL, so there is nothing to
evaluate against a rule yet.

**Fix**

1. Nothing to fix today: a rule can only flag an account whose access came
   in through a file.
2. Linking synced accounts is a separate, explicit step (bulk-link or CSV
   import); the Sources page's `Unlinked` column shows the work remaining.

**Where to look** - SoD Rules page (rule definitions), the campaign preview
(flagged rows), the source's `Unlinked` count on the Sources page.

**Source** - admin guide 4.7 and the note in 4.3; CHANGELOG, Unreleased,
"SoD scope, stated".

## Operator and developer symptoms

A replica that crash-loops on `IAG_SMTP_HOST`, a clone that adopted the live
compose project, `.env` sourcing under bash, "no reviews created" in a live
proof, blank screenshots, and the other symptoms of running and proving the
stack are in section 9 of the [admin guide](admin-guide.md#9-troubleshooting).
