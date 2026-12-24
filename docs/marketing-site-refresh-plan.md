# Marketing site refresh — EXECUTED 2026-12-23

**Status:** EXECUTED. Live at 2026-12-24 02:35Z (site) and about 02:50Z (docs).
The plan below is kept as written; §0 records what actually happened, including
the places where the plan's assumptions were wrong.
**Site:** https://iam-simplified.com/ · **Source:** `github.com/ponofinlayson-web/iag-site`
  (single `index.html` + `assets/{css,js,img}`, Cloudflare Pages, **git-connected to `main`**:
  a merge to `main` builds and deploys production - no wrangler push needed)
**Prepared:** 2026-12-22, after the v0.3.x hardening pass on `ponofinlayson-web/iag`
**Executed against:** iag `main` d46ca53 (N = **363**), iag-site PR #2 -> `4a423d5`,
  docs from iag `073cdbd` -> iag-docs PR #14 -> `e42a4ec`

## 0. Execution record (2026-12-23)

| Step | Result |
|---|---|
| §5.1 version | Option C: no version anywhere on the site; the footer reads `LEDGER · DEC 2026` |
| §5.2 count | `363 backend tests green · Dec 2026` (hero) and `363` / `backend tests · Dec 2026` (proof cell). N from `pytest -q` on `main` d46ca53: `363 passed, 3 warnings in 187.27s (0:03:07)` |
| §5.3 / §5.4 | `MIT-licensed self-host, no phoning home`; eyebrow `Self-hosted · Open source · MIT` |
| §2 edits | lines 38 / 52 / 54 / 139 / 154 / 186 / 281 applied as specified |
| Beyond §2 | line 213 `stateless JWTs` -> `stateless tokens` (the ratified ARCHITECTURE wording); line 149 FIG. 03 alt text (the re-captured screen has no risk column); line 83 `CSV-on-URL` dropped (no such connector exists - iag #24); ticker `● LIVE` -> `● SAMPLE` (random hashes, not a feed) |
| §3 screenshots | `03-identities` and `05-entitlements` replaced with the 2026-12-23 re-captures; the other six were already byte-identical |
| §6 step 8 | Chromium 1280x800 + 390x844: no console errors, `363` exactly twice, no stale strings, 8/8 images load, FIG. 05 caption computed style == FIG. 06, no mobile overflow |
| §6 step 9 | iag-site PR #2 squash-merged -> `4a423d5`; Cloudflare built production from `main` within about 5 minutes |
| §6 step 10 | docs published: iag-docs PR #14 -> `e42a4ec`, copied from `docs-site` (not `forge.py publish` - see below), MDX Prettier-formatted, alphanumeric stream equal to the export (25,216 chars) |
| §7 live | iam-simplified.com HTML == `4a423d5` after EOL normalisation; live PNG sha256 == docs-site for 03 and 05; docs.iam-simplified.com/iag-admin: `363 tests`, `Appendix C`, `Add identity`, `not a JWT`, `upload-only` present; `CSV-on-URL` and 290/324/357/361 absent |
| Order | site live about 02:35Z, docs about 02:50Z: roughly 15 minutes in which the site said 363 and the docs still said 290 |

What the plan got wrong: (1) the Pages project **is** git-connected - Cloudflare's
GitHub App leaves no repo webhook, which is why session 39 concluded otherwise;
(2) `iag.pages.dev` is an unrelated third-party site ("IAG System"), and the
account that authorised `wrangler login` on this machine (founder@iam-simplified.com)
has **no** Pages projects - the project behind the apex has another name in
another account, so a manual deploy needs that account (`G:\iag-test\deploy_site.ps1`);
(3) `forge.py publish` would delete `.github/` and `LICENSE` from iag-docs - use
`G:\iag-test\publish_docs.py` (copy + `prettier --write` + equality check) instead.

Open for the owner: confirm the "Open-core" removal (§5.4) and the `● SAMPLE`
relabel - both are one-line reverts in iag-site. iag-site PR #1 (night-ledger
redesign) is still open and needs a rebase onto `4a423d5`.

## Original plan (2026-12-22, kept as written)

---

## 1. Why the site is stale

The site hardcodes proof numbers and a version string. Those drifted in three
different directions at once:

| Claim | Live site | Docs (before) | Actual (verified 2026-12-22) |
|---|---|---|---|
| Backend tests | **288** | 290 | **N** (re-run pytest on the shipping commit; never copy a number from this document) |
| Version | v0.3.0 | 0.3.0 | last tag `v0.3.0`; `CHANGELOG.md` records an untagged `[0.3.1] - 2026-08-29` |

The docs were updated to the current count in this pass (this plan was first
written at 303 and the suite grew twice before anyone executed it — the exact
failure mode §1 describes). The site still says 288, which is
now two generations behind and *older than the docs it links to* — a visitor
who clicks through sees the number go **up**, which reads as sloppiness.

## 2. Exact edits required

All in `index.html` (287 lines, CRLF). Line numbers verified against the
local clone of `ponofinlayson-web/iag-site` on 2026-12-22; re-verify against
the live `main` before editing. No commit SHA is cited here on purpose —
re-derive it with `git -C iag-site rev-parse --short HEAD` at execution time.

| Line | Current | Required | Note |
|---|---|---|---|
| 38 | `Self-hosted · Open-core · v0.3.0` | version per §5.1; drop "Open-core" per §5.4 (do **not** substitute "self-hosted" — the line already opens with it) | eyebrow |
| 52 | `288 backend tests green` | `N backend tests green` (dated form per §5.2) | hero badge |
| 54 | `MIT-ish self-host, no phoning home` | `MIT-licensed self-host, no phoning home` | see §5.3 |
| 139 | `working views of IAG v0.3.0` | version per §5.1 | specimens caption |
| 154 | `</pagesfigcaption class="cap">` (line start) | `<figcaption class="cap">` — the *opening* tag is mangled; the closing `</figcaption>` at the end of the line is intact | FIG. 05 caption renders unstyled |
| 186 | `288` / `backend tests` | `N` | proof cell |
| 281 | `LEDGER NO. v0.3.0 · …` | version per §5.1 | footer |

**Rule (from `AGENTS.md`, docs-forge):** numbers in public artifacts are
captured verbatim from tool output, never typed from memory. `N` must come
from a fresh `uv run pytest tests/ -q` run on the commit being shipped, not
from this document. Everywhere below, `N` is that number.

## 3. Screenshots

The site embeds 8 of the 17 screenshots the docs pipeline captures:

```
assets/img/screenshots/
  02-dashboard.png  03-identities.png  05-entitlements.png  06-campaigns.png
  08-sod.png        09-remediation.png 14-audit.png         17-theme-dark.png
```

These are produced by `scripts/docs-forge/forge.py capture` against the
isolated `iag-test` stack on port 8091 — **not** hand-made. The site claims
"Not mockups… captured by an automated evidence pipeline", so they must be
regenerated, not edited.

Procedure (per `AGENTS.md` docs-forge rules):

1. Bring up the isolated stack: `docker compose -f compose.yaml -f compose.test.yaml up -d --build`
   (project `iag-test`, port 8091 — never touch the 8090 dev stack).
2. `forge.py capture` → regenerates all 17 + `manifest.json`. The manifest
   **fails the build** on blank frames (`< min_bytes`) or byte-identical
   frames, so a regression here is loud, not silent.
3. `forge.py export` → refreshes the MDX in `docs-site/`.
4. `forge.py publish` → copies the site into a local `iag-docs` clone, commits,
   pushes → live at `docs.iam-simplified.com`.
5. Copy the 8 site screenshots from `docs-site/screenshots/` into
   `iag-site/assets/img/screenshots/`.

Step 5 is a manual copy that is **not** covered by the forge profile — it is
the most likely step to be forgotten, and forgetting it leaves the marketing
site showing pre-fix screens while the docs show new ones.

## 4. What the screenshots should now show

Worth confirming visually after capture, because these changed in this pass:

- **Sources** (`04-sources.png`) — not used by the site, but the owner field
  is now readable and the source is editable; check the panel is populated.
- **Audit** (`14-audit.png`) — the chain now shows more entries and includes
  `source_updated` actions.
- **Dashboard** (`02-dashboard.png`) — counters must be consistent with
  whatever seed the forge uses; do not hand-edit.

## 5. Decisions to make before editing

These are judgment calls, not facts — they need a human decision.

### 5.1 Version string
The last tag is `v0.3.0` (2026-08-24; `git tag --list`, verified 2026-12-22).
`CHANGELOG.md` already records `[0.3.1] - 2026-08-29` without a tag, so
`0.3.1` is spoken for even though no tag exists. This pass added
`PUT /api/sources/{id}` and `DELETE /api/sources/{id}/connector` (new
endpoints) and made `must_change_password` blocking (behaviour change).

- **Option A — `v0.3.2`:** smallest honest step after the changelog's 0.3.1;
  implies patch-level changes. Weak, given new endpoints ship.
- **Option B — `v0.4.0`:** correct under SemVer for new backward-compatible
  endpoints. Recommended **if** a release is actually cut.
- **Option C — drop the version from the hero and footer** (the test count
  stays, in the dated form of §5.2); the version lives only in the docs.
  Removes version drift; the count can still drift, which is why §5.2 wants
  it dated. Strongest option if releases are irregular.

**Recommendation: C, with B if a tag is being cut anyway.** The site should
not carry a version it cannot keep current.

### 5.2 The 288 → N jump
A jump of N - 288 tests is a good story, not a correction to hide. Replace
the bare number with a dated one (`N backend tests · Dec 2026`) so it is
self-evidently a snapshot rather than a promise.

### 5.3 "MIT-ish"
The repo is **MIT** (`LICENSE`). "MIT-ish" is inaccurate on a public site and
undersells the licence. Change to `MIT-licensed`. Date discrepancy to settle
before printing a year anywhere: `AGENTS.md` says 2026-09, `CHANGELOG.md`
dates 0.3.1 to 2026-08-29.

### 5.4 "Open-core"
Open-core implies a proprietary edition. No such edition exists in this repo.
Drop "Open-core". Do **not** replace it with "self-hosted": line 38 already
opens with "Self-hosted", which would read "Self-hosted · self-hosted · …".
**Flagged, not decided** — this may be intentional forward-looking positioning.

## 6. Execution sequence

```
1. Decide §5.1–§5.4                                        [human]
2. Cut/confirm the release tag if going with 0.4.0          [human]
3. Re-run pytest on the shipping commit; capture N          [verify]
4. forge capture on iag-test:8091                           [verify]
5. forge export                                             [verify]
6. Copy 8 screenshots -> iag-site (un-automated)            [verify]
7. Edit index.html lines 38/52/54/139/154/186/281           [verify]
8. Local visual check of index.html                         [verify]
9. Commit + push iag-site -> Cloudflare Pages               [release act]
10. forge publish -> docs.iam-simplified.com                [verify, release act]
11. Verify live: curl the site AND the docs, same numbers    [verify]
```

`[verify]` = the step ends with a command whose output proves it (the repo's
`[V]` convention); `[human]` = needs the owner; `[release act]` = see below.

Step 5 regenerates `docs-site/iag-admin.mdx` from `docs/admin-guide.md`
(profile `guide_file`) and **overwrites hand edits to the MDX**. Admin-guide
changes therefore go into `docs/admin-guide.md`; this branch's are already
there.

Steps 9 and 10 are **publishing**, which `AGENTS.md` classifies as a deliberate
release act, not an experiment. Do not fold them into a batch. Publish the
site **before or together with** the docs, never after: the reverse order
puts the new count on the docs while the site still shows 288 — the §1
click-through jump, inverted.

## 7. Verification

- `curl -s https://iam-simplified.com/ | grep -c "N"` (N from step 3) → expect 2 (badge + proof cell)
- Confirm no leftover `288`
- Confirm screenshots changed: compare `sha256` of the 8 files before/after
- Confirm the docs link still resolves and shows the same N
- Confirm FIG. 05's caption renders styled (line 154 fix)
- Confirm no console errors on the deployed page

## 8. Risks

| Risk | Mitigation |
|---|---|
| Forgetting step 6 (screenshot copy) | It is the only un-automated step; checklist it |
| Site number diverges from docs again | Prefer §5.1 Option C (no version on site) plus the dated count (§5.2) |
| Hand-editing `docs-site/iag-admin.mdx` | It is generated from `docs/admin-guide.md`; `forge export` overwrites it |
| Publishing docs before the site | Order in §6; otherwise the click-through number jumps the wrong way |
| Forge capture runs against 8090 by mistake | Profile encodes 8091; never bypass |
| Publishing docs and site in one batch | Keep as two deliberate acts |
| Version bump without a tag | Site would claim a release that does not exist |

## 9. Out of scope

- Redesign or copy rewrite beyond the stale facts above
- New sections for the new capabilities (source editing, password enforcement)
  — too granular for a landing page; they belong in the admin guide, which is
  already updated
- Any change to Cloudflare Pages configuration or DNS
