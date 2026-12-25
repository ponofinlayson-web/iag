# Release checklist

The steps that turn `main` into a tagged release with the docs site updated.
Work top to bottom and quote every command's output verbatim into the pull
request or `HANDOFF.md` - no remembered numbers. `X.Y.Z` is the new version,
`P.Q.R` the previous one.

## 1. Release pull request (branch `release/vX.Y.Z`)

- [ ] Every version surface says `X.Y.Z`: `backend/pyproject.toml`,
      `backend/app/__init__.py` (`__version__` - the one place the code reads
      it: FastAPI `version=`, `/api/health` and the OpenAPI document follow;
      `tests/test_version.py` fails if it and `pyproject.toml` disagree),
      `frontend/package.json` and `frontend/package-lock.json` (two lines),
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

- [ ] Every `uses:` in `.github/workflows/*.yml` is a commit SHA (the tag in a
      trailing comment). A step added or left on a mutable `@vN` is pinned first:
      the workflow that builds the image signs in to the registry, so it runs with
      exactly the versions this line pinned.
- [ ] `git switch main && git pull --ff-only`
- [ ] `git tag -a vX.Y.Z -m "vX.Y.Z" && git push origin vX.Y.Z`
- [ ] `git ls-remote --tags origin vX.Y.Z` prints the tag.
- [ ] The tag push starts the **Release image** workflow
      (`.github/workflows/release-image.yml`):
      `gh run list --workflow "Release image" --limit 3` - wait for both jobs
      (about ten minutes). `verify` refuses a tag that differs from
      `backend/pyproject.toml`, a stale `backend/uv.lock`, or a version
      `backend/app/__init__.py` does not state (`__version__`, the code's one
      source); it runs the backend suite and the frontend build,
      and writes the `BUILD_SUMMARY ... head=<sha>` line; `image` builds
      `ghcr.io/ponofinlayson-web/iag:X.Y.Z` (and `:sha-<12>`), pushes it with
      build provenance, pulls it back and fails unless `/api/health` answers
      `X.Y.Z`. Quote the `BUILD_SUMMARY` line from the job summary. A red run
      means the tag has no proven image: fix forward with a patch release,
      never move a tag.
- [ ] Optional: a GitHub release for the tag - `gh release create vX.Y.Z
      --title "vX.Y.Z" --notes-file <the changelog section of this version>`.

## 3. Prove the artifact

From the tree or from the published image - the published one is what a
customer pulls, so prove that once the package is public.

- [ ] From the tree: rebuild the local stack (`docker compose up -d --build`),
      then `docker compose ps` until every `iag-app-*` replica is `healthy`.
- [ ] From the published image: `docker compose down`, then
      `IAG_IMAGE_TAG=X.Y.Z docker compose -f compose.yaml -f compose.release.yaml up -d`.
      `compose.release.yaml` replaces the four application services' `build:`
      with `image: ghcr.io/ponofinlayson-web/iag:X.Y.Z` - nothing is built, a
      missing tag is an error. A private package needs `docker login ghcr.io`
      with a token that has `read:packages` first. `docker compose ps` until
      every `iag-app-*` replica is `healthy`.
- [ ] `curl -fsS http://localhost:8090/api/health` shows `"version":"X.Y.Z"`.
- [ ] The image carries the build line of the tagged commit:
      `docker inspect --format '{{ index .Config.Labels "io.iam-simplified.iag.build-summary" }}' ghcr.io/ponofinlayson-web/iag:X.Y.Z`
      prints `BUILD_SUMMARY pytest_exit=0 ... head=<the tag's sha>`.
- [ ] Sign in once in the browser (the SPA is served from the image).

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

## 6. Once, not per release

- [ ] The package `ghcr.io/ponofinlayson-web/iag` is created private by the
      first tag. Make it public in the repository's Packages settings when
      the image should be pullable without a token (step 3 then needs no
      `docker login`).
