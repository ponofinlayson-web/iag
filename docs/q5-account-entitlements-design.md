# Q5 design note: many entitlements per account

Status: DRAFT for review. Written from the code as it is at main
`dccf891`; every claim names the file and line it comes from. REQUIREMENTS.md
is FROZEN and is **not** edited by this note - section 5 carries the text
REQUIREMENTS 3.3 would carry after an amendment the owner ratifies. Nothing
here is implemented.

HANDOFF.md Q5 (line 402): "the model still cannot represent 'this account has
5 entitlements'. Fixing it properly means a junction table + migration + a
re-litigated REQUIREMENTS 3.3. Do NOT do this casually." This note is the
"not casually": what the code enforces today, what the change costs, and a
way to take the first half without waiting for the owner.

## 1. What the code enforces today

### 1.1 The model

`Account.entitlement_id` is one nullable integer column with a foreign key
to `entitlements.id`, `ON DELETE SET NULL`, indexed
(`backend/app/models/source.py:60-62`). One account, at most one catalog row.
The catalog side is already the many-side of what we need: `Entitlement` is
keyed by the natural key `source_id | column | value_lowercase` with
`uq_entitlement_natural_key`, a `catalog_id` (`ENT-00042`) assigned once and
never reused (`backend/app/models/entitlement.py:10-22`, REQUIREMENTS 3.4).

So the thing that is missing is only the link. The "what" exists.

### 1.2 CSV upload: one entitlement per row, and a second row replaces the first

The upload path (`backend/app/routers/sources.py`) matches each CSV row's
entitlement value to a catalog row by natural key, then upserts the account
by `(data_source_id, account_value)`. On an existing account it does:

```
if ent is not None and acc.entitlement_id is not None and acc.entitlement_id != ent.id:
    superseded += 1                                   # sources.py:435
acc.entitlement_id = ent.id if ent else acc.entitlement_id   # sources.py:437
```

and returns `{"accounts_created", "entitlements_created",
"entitlements_superseded"}` (`sources.py:463`). A file with five rows for one
account therefore yields one surviving link and `entitlements_superseded: 4`.
The four are reported, not dropped silently (HANDOFF Q5 says so, and the
comment at 432-434 is careful that a *first* assignment is not a supersede) -
but four of the five entitlements are not in the database afterwards, in any
form.

### 1.3 Connector sync: many entitlements per account, and the link is never written

The connectors already yield the many-shape: `AccountRecord.entitlements:
tuple[str, ...]` (`backend/app/core/sync_worker.py:39-43`); LDAP fills it from
`memberOf` and AD from `transitiveMemberOf` (`backend/app/core/connectors.py`).
The worker upserts every value into the catalog (the `_ent_for` helper,
`sync_worker.py:197-224`, same natural-key contract as the CSV path; it keeps
each row in `ent_cache` and returns nothing), and never links the account to
any of them:

```
for e_name in rec.entitlements:
    await _ent_for(e_name)                             # sync_worker.py:230
```

and `Account.entitlement_id` is left NULL on purpose - the docstring at
`sync_worker.py:153`: "single-valued (CSV shape) while connector accounts
carry many entitlements, so the catalog is the source of truth for those."

That design was right about what it refused to do (write one of many into a
one-valued column) and it is the honest reason the gap exists. It also has a
consequence the docstring does not state:

### 1.4 The consequence: SoD cannot see any connector account

`backend/app/core/sod_engine.py` builds its whole picture of who-holds-what
from two queries of the same shape:

```
select(Account.identity_id, Account.entitlement_id)   # sod_engine.py:23, 65
  .where(..., Account.entitlement_id.is_not(None))
```

An account with `entitlement_id` NULL contributes nothing. Since connector
sync sets it to NULL for every account, **every connector-sourced account is
invisible to SoD evaluation today** - the risk the feature exists to find is
only found on CSV-uploaded sources. The same column feeds the campaign
report's entitlement names (`backend/app/routers/campaigns.py:411, 512`, an
outer join, so there it is a blank column, not a wrong number), the
remediation trigger's entitlement lookup
(`backend/app/core/remediation_trigger.py:72`), and the accounts CSV export
(`sources.py:293-306`, `entitlement_name`).

This is the argument for the junction table that does not depend on product
taste: the model already cannot represent what the connectors produce, and
one consumer (SoD) is silently blind because of it.

## 2. The junction table

```python
# backend/app/models/account_entitlement.py
class AccountEntitlement(Base):
    __tablename__ = "account_entitlements"
    __table_args__ = (
        UniqueConstraint("account_id", "entitlement_id", name="uq_account_entitlement"),
        Index("ix_account_entitlements_entitlement", "entitlement_id"),
    )
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    entitlement_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("entitlements.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)  # 'csv' | 'connector'
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
```

Decisions and their reasons:

- **Composite primary key, no surrogate id.** The row *is* the pair; nothing
  references a link, so an id would be a second unique constraint to keep in
  step. `uq_account_entitlement` is then implied by the PK - keep the
  constraint named anyway so an integrity error names it (house style from
  `uq_account_per_source`).
- **CASCADE on both sides.** Deleting a source cascades to accounts
  (REQUIREMENTS 3.3), so it must cascade to their links; a deleted catalog row
  takes its links with it rather than leaving orphans the PK cannot express.
  This differs from the legacy column's `SET NULL`, which exists because a
  nullable column needs *some* answer; a link row has none to give.
- **`source` column.** A CSV upload and a connector sync can both reach the
  same account (a source with a connector that is also hand-uploaded). The
  upload must be able to say "these are the CSV's rows, replace the CSV's
  previous rows" without touching the connector's. Without the column, the
  upload would have to replace *all* links, and a connector sync that runs
  after an upload would resurrect entitlements the file had retired.
- **`last_seen_at`, and what "stale" means.** The catalog's `last_seen_at` is
  per entitlement, not per link; a link goes stale independently (a user
  removed from one group but not another). Rule: **a link is never deleted;
  a snapshot that no longer states it leaves it in place with an older
  `last_seen_at`, and that is what "stale" is** - `last_seen_at` older than
  the latest snapshot stamp of the path that owns it. This is the house rule
  the worker already applies to accounts ("missing from the snapshot are
  counted, never deleted", `sync_worker.py:150`), and it keeps the audit
  trail: a removed group is still a row with the date it was last seen. The
  cost: **every reader must filter stale links out, or a removed group keeps
  flagging forever.** So the filter lives in exactly one place - the shared
  helper of section 4 - and no reader queries `account_entitlements`
  directly.
- **The snapshot stamp, and the trap in the stamps that exist today.** The
  comparison only works if the stamp is **the same `now` the links were
  stamped with**, and it must live on the source, not be derived from the
  links (an account whose links all went stale has no fresh link to anchor
  on). The code does not have such a stamp yet: `sync_worker.py:83` stamps
  the rows with one `utcnow()`, and `source.last_sync_at` is set at
  `sync_worker.py:309` from a *different, later* `utcnow()` taken at `:285`
  - comparing against it would make every fresh connector link stale, and
  SoD would see nothing again, silently. The CSV path stamps `now` at
  `sources.py:373` but stores no upload timestamp on the source at all
  (`:521` sets only `next_sync_at`). So: stage A sets the source's snapshot
  stamp from the snapshot's own `now` (either write `last_sync_at` with the
  `now` of `:83`, or add a `last_snapshot_at` - the implementer picks one and
  the helper reads that one); stage B adds `last_upload_at` to the source,
  written with the upload's `now` of `:373`. Held means
  `last_seen_at >= that stamp`.
- **`Account.entitlement_id` stays** for now. Section 3 says for how long and
  why; it is the thing every reader still uses.

SQLite note: the two foreign keys are single-column (one per PK column)
under a composite primary key, each with `ON DELETE CASCADE`; SQLite enforces
FK actions only with `PRAGMA foreign_keys=ON`, which the test DB already sets
(`create_all`-built test DBs are the house pattern, `remediation_trigger.py:34`
mentions them) - verify in the migration's own test, do not assume.

## 3. Migration 0013

Alembic is the schema authority (`compose.yaml:39` runs `alembic upgrade head`
at boot in `iag-migrate`); head is `0012`, so this is `0013_account_entitlements`.
In the house style of `0012` (a docstring that states the problem and the
downgrade's limits):

upgrade:
1. `op.create_table("account_entitlements", ...)` as in section 2.
2. **Backfill from the legacy column**: `INSERT INTO account_entitlements
   (account_id, entitlement_id, source, last_seen_at) SELECT id,
   entitlement_id, 'csv', last_seen_at FROM accounts WHERE entitlement_id IS
   NOT NULL`. The legacy column was only ever written by the CSV path
   (1.3), so `'csv'` is the truthful label for every row. The insert is
   `ON CONFLICT DO NOTHING`-safe by construction (one row per account).
3. **`data_sources.last_upload_at` (nullable DateTime)** - the CSV path's
   snapshot stamp, which does not exist today (`sources.py:521` sets only
   `next_sync_at`). NULL until stage B's first upload writes it with the
   upload's `now` (`sources.py:373`). The connector stamp needs no new
   column if the implementer reuses `last_sync_at` written with the
   snapshot's `now`; if they prefer a separate `last_snapshot_at`, it is
   added here too.
4. **Do not drop `accounts.entitlement_id` in this migration.** Every reader
   in 1.4 uses it. It becomes a read-only legacy column; the readers move to
   the junction (section 4) in the same change set that starts writing it,
   and a later migration - 0014 or later, after the owner's amendment -
   drops it. The 8090 volume: the backfill is one `INSERT ... SELECT` over
   the accounts table; on the dev data that is milliseconds. On a real
   deployment it is bounded by the account count, and it runs in the
   migrate container before the app starts, as every migration does.

**A NULL stamp holds everything on that path.** The backfilled `'csv'` links
carry `accounts.last_seen_at` as their stamp and `last_upload_at` is NULL
until the first stage-B upload; a reader that treated "no stamp" as "older
than the stamp" would blank every CSV account from SoD on the day the
migration lands. So the helper's rule has one clause first: if the path's
stamp is NULL, every link on that path is held. A stamp that does not exist
yet cannot say a link is stale.

downgrade: drop the stamp column(s) - `last_upload_at`, and
`last_snapshot_at` if it was added - under `with
op.batch_alter_table("data_sources") as batch_op:` (SQLite before 3.35
cannot drop a column in place and the tests run on SQLite; no migration here
has dropped a column yet, so this is the first), then
`op.drop_table("account_entitlements")`. It cannot restore links that were
created after the backfill, and it does not touch the legacy column (which
was never unwritten). Say both in the docstring.

Cost on the 8090 volume, named plainly: the stack's data survives (the
migration is additive), the backfill is lossless for every row the model could
express, and nothing is deleted. What does not survive a downgrade is
work: links written after the migration.

## 4. Readers and writers, in two stages

The change is large enough that it should land in two stages. Both need the
owner: stage A changes what the risk engine evaluates, stage B changes what
the CSV upload stores. Section 5 puts both to the owner in one paragraph.

### Stage A - connector sync writes links; SoD reads the junction (additive)

- `sync_worker._apply_snapshot`: after `by_value` and the account upsert,
  write `(acc.id, ent.id, 'connector', now)` for every `rec.entitlements`
  value (the catalog rows `_ent_for` already resolved - it keeps them in
  `ent_cache`; either read them from there or make the helper return the
  row), stamping every link it states with the snapshot's `now` (the `now`
  of `sync_worker.py:83`) and bumping `last_seen_at = now` on links that
  already exist. **It also writes that same `now` to the source as the
  connector snapshot stamp** - today `last_sync_at` is written at `:309` from
  a later `utcnow()` of `:285`, which would stale every fresh link (section
  2); the implementer either sets `last_sync_at` with the snapshot's own
  `now` or adds `last_snapshot_at`, and the helper reads that one column. A
  `'connector'` link the snapshot no longer states is **left in place with
  its older `last_seen_at` - that is a stale link** (section 2); count it
  as `links_stale`, delete nothing. `'csv'` rows are never touched. Count
  `links_created` / `links_stale` next to the existing counts.
  `Account.entitlement_id` stays untouched - still NULL for connector
  accounts, still CSV's.
- One helper, `held_entitlements(db, account_ids) -> dict[account_id,
  set[entitlement_id]]`, is the only reader of links. It returns, per
  account, the **non-stale** links: a link is held when its path's stamp is
  NULL (a stamp that does not exist yet cannot say a link is stale - section
  3), or when `last_seen_at >= the snapshot stamp of its path`
  (`last_snapshot_at` or `last_sync_at` for `'connector'`, `last_upload_at`
  for `'csv'` - both written with the very `now` the links were stamped with,
  section 2), UNION the legacy column (`SELECT id, entitlement_id FROM
  accounts WHERE entitlement_id IS NOT NULL`) for as long as that column
  exists, so CSV-sourced accounts keep being seen whether or not the backfill
  ran. The two SoD queries, the campaigns report, the remediation trigger and
  the CSV export all call it - not five copies of the join, and none of them
  can forget the stale filter.
- Tests: a connector-sourced identity with both halves of an active SoD rule
  is a violation (it is not today); a CSV-sourced one still is; an account
  with no links is not; a stale link is counted, kept, and **not** seen by
  the helper; **a freshly synced link is held** (the stamp test - a link
  stamped at the snapshot's `now` must survive its own snapshot's stamp;
  this is the test that fails if anyone reintroduces the two-`utcnow()` gap).
- Why first: the schema change is additive (connector accounts have no legacy
  value to lose, the CSV path is untouched, CSV accounts stay visible through
  the helper's union) - but it is **not** free of consequence, and that is
  why the owner is asked before it, not after: stage A switches SoD
  evaluation ON for every connector-sourced account, so campaign previews
  start flagging rows they did not flag yesterday. That is the correct
  result - those rows hold the entitlements today and the engine cannot see
  them - and it is a change in what the risk engine reports, which is the
  owner's to approve. It is also the proof the table design is right, on the
  half of the system that already has the many-shape.
- REQUIREMENTS 3.3 today: "One account carries one entitlement reference."
  An account with five links carries five references whatever the legacy
  column says, so stage A does not hide behind the column's wording; the
  amendment in section 5 is written to cover both stages, and is ratified
  before stage A ships.

### Stage B - CSV upload writes links

- `sources.py` upload: for an existing account, upsert `(acc.id, ent.id,
  'csv', now)`; a row that re-states an existing link bumps `last_seen_at`.
  **A re-upload retires**: the file is a snapshot of the source, and a file
  that drops a row is the only "remove" signal the upload has, so `'csv'`
  links of that account the file no longer states are left in place with
  their older `last_seen_at` - stale, exactly as in stage A - and counted as
  `entitlements_retired`. Nothing is deleted. (Accumulating instead was
  considered and rejected: the export would then list entitlements no file
  states.) `'connector'` rows are never touched. The upload **writes the
  source's `last_upload_at` with the same `now` it stamps the links with**
  (`sources.py:373`) - the stamp of section 2; without it, every `'csv'`
  link would be held forever by the NULL clause and retirement would never
  take effect.
- `entitlements_superseded` goes to 0 by construction (nothing is replaced)
  and the field is **kept** in the response, documented as always 0 in this
  version and removed in the next - an API field is a contract.
- API shape: `GET /api/sources/{id}/accounts` gains `entitlements: [name,
  ...]` (non-stale links, sorted) next to `entitlement_name` (kept for one
  version: the first of those names, or null - the value it would have had).
- Export: **one row per link**, a separate `account_entitlements.csv`
  (`source, account_value, entitlement_name, path, last_seen_at`), rather
  than a multi-value cell in the accounts CSV. No separator to quote, no
  multi-value parsing on re-upload, and the stale links are visible as rows
  with an old `last_seen_at`. The accounts CSV keeps its single
  `entitlement_name` column for one version.
- Then the later migration drops `accounts.entitlement_id` and the helper's
  union.

## 5. The amendment and the ask

Draft text for REQUIREMENTS 3.3 (replaces the last two sentences of the
item; the first sentences are unchanged):

> 3. Accounts. ... An account holds zero or more entitlements through
> `account_entitlements`, each link labelled with the path that stated it
> (`csv` or `connector`) and carrying its own `last_seen_at`. A link is never
> deleted while its account and entitlement exist; a snapshot that no longer
> states it leaves it in place with a `last_seen_at` older than the path's
> latest snapshot stamp, and such a stale link is **not held** - no
> evaluation, report or export counts it. A path whose stamp is not yet set
> holds all its links. The CSV upload states the account's full set of `csv`
> links per file; a connector sync states the account's full set of
> `connector` links per snapshot. A person's access footprint is the set of
> non-stale entitlements linked to their linked accounts.

The owner paragraph (one yes or no):

> **Q5 - many entitlements per account.** Today an account can hold exactly
> one entitlement (REQUIREMENTS 3.3). The connectors already produce many per
> account (LDAP groups, AD groups), and because there is nowhere to put them,
> the SoD engine - which reads that one column - cannot see any
> connector-sourced account at all; only CSV-uploaded accounts are evaluated
> for segregation-of-duties risk. We propose a link table (account ↔
> entitlement, many per account) in two steps, under one amendment of
> REQUIREMENTS 3.3. Step 1: connector sync writes the links it already
> computes, and SoD reads them - closing the blind spot. Be aware of what that
> means: from then on, campaign previews flag every connector account that
> holds both sides of a rule, which they do not today. Step 2: the CSV upload
> stores every entitlement a file states (today a second row for the same
> account replaces the first, reported as `entitlements_superseded`) and
> retires the links a re-upload no longer states. Links are never deleted -
> a link the latest snapshot does not state stays as a stale row that nothing
> counts. The migration is additive: existing data is carried over, the
> stack's volume needs no rebuild, and the only cost is that links created
> after it would not survive a downgrade. **Do you ratify the amended 3.3
> above, and may we then take step 1?**

## 6. Decisions taken in review

1. Stage A does not ship without the amendment: an account with five links
   carries five entitlement references whatever the legacy column says, and
   stage A changes what the risk engine reports. Both stages are under the
   one amendment.
2. A re-upload retires the `'csv'` links it no longer states (stale, counted
   `entitlements_retired`), it does not accumulate.
3. `privilege_level` stays per account. REQUIREMENTS 3.5 defines privilege on
   the entitlement and the account's value is a convenience copy; with many
   links the copy is ambiguous (`very_high` on one, `low` on another). Left as
   is, recorded here, revisited when a report needs per-link privilege.
4. Export: one row per link in a separate `account_entitlements.csv`, no
   multi-value cell; the single-value upload parser stays as it is.
5. Stale links: never deleted, and **not held** - the filter lives in the one
   shared helper every reader calls (`held_entitlements`, section 4), so a
   removed group cannot keep flagging and no reader can forget the rule.
   The stamp it compares against must be the very `now` the links were
   stamped with (section 2's trap: `sync_worker.py:83` vs `:285`/`:309`; the
   CSV path stores no upload stamp today), it lives on the source, and a
   path with no stamp yet holds all its links (section 3).
