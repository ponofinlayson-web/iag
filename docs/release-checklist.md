# Release checklist

The steps that turn `main` into a tagged release with the docs site updated.
Work top to bottom and quote every command's output verbatim into the pull
request or `HANDOFF.md` - no remembered numbers. `X.Y.Z` is the new version,
`P.Q.R` the previous one.

## 1. Release pull request (branch `release/vX.Y.Z`)

- [ ] Every version surface says `X.Y.Z`: `backend/pyproject.toml`,
      `frontend/package.json` and `frontend/package-lock.json` (two lines),
      `backend/app/main.py` (FastAPI `version=` and `/api/health`),
      `README.md` (Status), `SECURITY.md` (supported versions),
      `docs/admin-guide.md` (title and the health row of the newest
      validation appendix).
- [ ] `CHANGELOG.md`: `## [Unreleased]` becomes `## [X.Y.Z] - YYYY-MM-DD`
      with a short lead paragraph (what a reader gets) and a fresh, empty
      `## [Unreleased]` on top. CI, docs tooling and version-surface changes
      go under `### Changed (release and pipeline)`.
- [ ] `git grep -nE "\bP\.Q\.R\b" -- ':!CHANGELOG.md' ':!HANDOFF.md' ':!SPECS' ':!docs-site' ':!docs/_evidence.json' ':!docs/marketing-site-refresh-plan.md'`
      leaves only history: the validation appendices' health rows (and
      nothing else - a `\b` before the digit also excludes prose such as
      "vP.Q.R added ...").
- [ ] Regenerate the docs export after the guide changes:
      `python scripts/docs-forge/forge.py export scripts/docs-forge/profiles/iag.json`
      (rewrites `docs-site/iag-admin.mdx`; the publish step takes it from
      there).
- [ ] Backend and frontend green on the branch: `uv run pytest -q` in
      `backend/`, `npm run build` in `frontend/`. Quote the lines.
- [ ] CI green; squash-merge; the branch is deleted automatically.

## 2. Tag

- [ ] `git switch main && git pull --ff-only`
- [ ] `git tag -a vX.Y.Z -m "vX.Y.Z" && git push origin vX.Y.Z`
- [ ] `git ls-remote --tags origin vX.Y.Z` prints the tag.
- [ ] Optional: a GitHub release for the tag - `gh release create vX.Y.Z
      --title "vX.Y.Z" --notes-file <the changelog section of this version>`.

## 3. Prove the artifact

- [ ] Rebuild the local stack from the tag (`docker compose up -d --build`),
      then `docker compose ps` until every `iag-app-*` replica is `healthy`.
- [ ] `curl -fsS http://localhost:8090/api/health` shows `"version":"X.Y.Z"`.
- [ ] Sign in once in the browser (the SPA is served from the new image).

## 4. Publish the docs (the safe path, never a mirror)

- [ ] `python scripts/docs-forge/forge.py publish scripts/docs-forge/profiles/iag.json --push`
      copies only `iag-admin.mdx` and `screenshots/` into the `iag-docs`
      clone, formats the page as that repo's CI does, and pushes a
      `docs/publish-<date>-<sha>` branch. It refuses a dirty clone, never
      touches `.github/`, `LICENSE`, `docs.json` or any other page, and
      never pushes to `main`.
- [ ] Open the pull request with the printed `gh pr create` line; wait for
      *Docs build validation* and *Format check*; squash-merge.
- [ ] Live check: `https://docs.iam-simplified.com/iag-admin` carries the
      new version in its title (Mintlify redeploys from `main`).
- [ ] Record in `HANDOFF.md` (session log): tag sha, the quoted build,
      health and test lines, the docs pull-request number.

## 5. Not part of a release

- The marketing site (`iag-site`) carries no version by design
  (`docs/marketing-site-refresh-plan.md`, section 5.1); its dated test count
  is corrected in its own pull request when it drifts.
- Security fixes ship on `main` with the next release; there are no
  backport branches (`SECURITY.md`).
