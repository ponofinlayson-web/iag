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
The worker upserts every value into the catalog (the `_ent_for` helper, `sync_worker.py:197-224`, same
natural-key contract as the CSV path; it keeps each row in `ent_cache` and
returns nothing), and never links the account to any of them:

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
- **`last_seen_at`.** The catalog's `last_seen_at` is per entitlement, not per
  link; a link goes stale independently (a user removed from one group but not
  another). Sync counts stale links, never deletes them - the same rule the
  worker applies to accounts ("missing from the snapshot are counted, never
  deleted", `sync_worker.py:150`).
- **`Account.entitlement_id` stays** for now. Section 3 says for how long and
  why; it is the thing every reader still uses.

SQLite note: composite FKs with `ON DELETE CASCADE` need `PRAGMA
foreign_keys=ON`, which the test DB already sets (`create_all`-built test DBs
are the house pattern, `remediation_trigger.py:34` mentions them) - verify in
the migration's own test, do not assume.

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
3. **Do not drop `accounts.entitlement_id` in this migration.** Every reader
   in 1.4 uses it. It becomes a read-only legacy column; the readers move to
   the junction (section 4) in the same change set that starts writing it,
   and a later migration - 0014 or later, after the owner's amendment -
   drops it. The 8090 volume: the backfill is one `INSERT ... SELECT` over
   the accounts table; on the dev data that is milliseconds. On a real
   deployment it is bounded by the account count, and it runs in the
   migrate container before the app starts, as every migration does.

downgrade: `op.drop_table("account_entitlements")`. It cannot restore links
that were created after the backfill, and it does not touch the legacy
column (which was never unwritten). Say both in the docstring.

Cost on the 8090 volume, named plainly: the stack's data survives (the
migration is additive), the backfill is lossless for every row the model could
express, and nothing is deleted. What does not survive a downgrade is
work: links written after the migration.

## 4. Readers and writers, in two stages

The change is large enough that it should land in two stages. Stage A needs
no decision from the owner; stage B is the one REQUIREMENTS 3.3 is about.

### Stage A - connector sync writes links; SoD reads the junction (additive)

- `sync_worker._apply_snapshot`: after `by_value` and the account upsert,
  write `(acc.id, ent.id, 'connector', now)` for every `rec.entitlements`
  value (the catalog rows `_ent_for` already resolved - it keeps them in
  `ent_cache`; either read them from there or make the helper return the row),
  delete the account's stale `'connector'` rows that are absent from the
  snapshot, and leave `'csv'` rows alone. Count `links_created` / `links_stale`
  next to the existing counts. `Account.entitlement_id` stays untouched -
  still NULL for connector accounts, still CSV's.
- The two SoD queries read the junction instead: `select(Account.identity_id,
  AE.entitlement_id).join(AE, AE.account_id == Account.id)`. UNION the legacy
  column for as long as it exists (`SELECT account_id, entitlement_id FROM
  account_entitlements UNION SELECT id, entitlement_id FROM accounts WHERE
  entitlement_id IS NOT NULL`), so CSV-sourced accounts keep being seen
  whether or not the backfill ran. The campaigns report, the remediation
  trigger and the CSV export take the same union through one helper - not
  five copies of the join.
- Tests: a connector-sourced identity with both halves of an active SoD rule
  is a violation (it is not today); a CSV-sourced one still is; an account
  with no links is not; a stale link is counted and kept.
- Why first: nothing existing can break. Connector accounts have no legacy
  value to lose, the CSV path is untouched, and the SoD fix is the thing the
  owner would want even if the CSV shape never changed. It is also the proof
  the table design is right, on the half of the system that already has the
  many-shape.
- REQUIREMENTS 3.3 today: "One account carries one entitlement reference."
  Stage A keeps that literally true for the column and adds a table the
  sentence does not mention. I read that as *not* needing an amendment to
  ship, but it is the owner's sentence: if goose or the owner reads "one
  entitlement reference" as the whole rule, stage A waits with B. The ask in
  section 5 puts the question in one line.

### Stage B - CSV upload writes links (REQUIREMENTS 3.3 amended)

- `sources.py` upload: for an existing account, upsert `(acc.id, ent.id,
  'csv', now)`; a row that re-states an existing link bumps `last_seen_at`.
  **What happens to the other CSV links of that account is the product
  decision**: the file is a snapshot of the source, so a re-upload should
  retire `'csv'` links the file no longer states (counted as
  `entitlements_retired`, never deleted - same rule as everywhere else), or
  the file is a set of rows and links accumulate. The CSV cannot express
  "remove" otherwise. I propose: retire, and report it - a file that drops a
  row is the only signal the upload has.
- `entitlements_superseded` goes to 0 by construction (nothing is replaced)
  and the field is **kept** in the response, documented as always 0 in this
  version and removed in the next - an API field is a contract.
- API shape: `GET /api/sources/{id}/accounts` gains `entitlements: [name,
  ...]` next to `entitlement_name` (kept for one version, equal to the first
  name or null - the value it would have had). The accounts CSV export gains
  an `entitlements` column with `|`-joined names, sorted, so a re-upload of
  the export round-trips once the upload reads a multi-value cell (comma
  is unsafe in CSV; the upload already splits on nothing today, so this is
  new parsing and gets its own test).
- Then the later migration drops `accounts.entitlement_id` and the union.

## 5. The amendment and the ask

Draft text for REQUIREMENTS 3.3 (replaces the last two sentences of the
item; the first sentences are unchanged):

> 3. Accounts. ... An account holds zero or more entitlements through
> `account_entitlements`, each link labelled with the path that stated it
> (`csv` or `connector`) and carrying its own `last_seen_at`; a link is never
> deleted while its account and entitlement exist - a snapshot that no longer
> states it marks it stale. The CSV upload states the account's full set of
> `csv` links per file; a connector sync states the account's full set of
> `connector` links per snapshot. A person's access footprint is the set of
> entitlements linked to their linked accounts.

The owner paragraph (one yes or no):

> **Q5 - many entitlements per account.** Today an account can hold exactly
> one entitlement (REQUIREMENTS 3.3). The connectors already produce many per
> account (LDAP groups, AD groups), and because there is nowhere to put them,
> the SoD engine - which reads that one column - cannot see any
> connector-sourced account at all; only CSV-uploaded accounts are evaluated
> for segregation-of-duties risk. We propose a link table (account ↔
> entitlement, many per account) in two steps. Step 1 is additive and needs
> no change to REQUIREMENTS: connector sync writes the links it already
> computes, and SoD reads them - closing the blind spot. Step 2 changes the
> CSV upload to store every entitlement a file states (today a second row for
> the same account replaces the first, reported as
> `entitlements_superseded`) and amends REQUIREMENTS 3.3 to the text in the
> design note. The migration is additive: existing data is carried over, the
> stack's volume needs no rebuild, and the only cost is that links created
> after it would not survive a downgrade. **May we take step 1 now, and do
> you ratify step 2's wording of 3.3?**

## 6. Open questions for review

1. Stage A without an amendment (section 4): right reading of 3.3, or does
   "one entitlement reference" mean the rule?
2. Stage B's retire-or-accumulate for CSV links (section 4): retire, as
   proposed?
3. Should `privilege_level` follow the link? Today it is per account and
   the CSV row sets it; with many entitlements per account one of them
   being `very_high` and another `low` makes the account-level value
   ambiguous. REQUIREMENTS 3.5 defines privilege on the *entitlement*;
   `accounts.privilege_level` is a convenience copy. Proposed: leave it
   (the entitlement's own classification is the truth), note it in the
   design, revisit if a report needs per-link privilege.
4. The `entitlements` CSV export column and its `|` separator - or a
   separate `account_entitlements.csv` export (one row per link), which
   round-trips with no multi-value parsing at all? The second is simpler and
   I lean to it; it changes the answer to stage B's upload parsing.
