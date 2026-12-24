# Contributing to IAG

Thanks for your interest in making IAG better.

## Read this first

- [REQUIREMENTS.md](../REQUIREMENTS.md) and [ARCHITECTURE.md](../ARCHITECTURE.md) are
  the frozen domain contracts. If your change touches behavior described there,
  update the spec in the same PR.
- [README.md](../README.md) has the Docker quickstart.

## Development setup

The fastest loop is Docker (see the README quickstart). For backend-only work:

```bash
cd backend
uv sync
```

## Development posture

Nothing in this repo is production. Build and experiment freely on your
own machine — local stacks are disposable (`docker compose down -v` is
fine). The protected things are `main` (PRs + CI) and the published
artifacts (docs site, marketing site), which update only through their
deliberate publish pipelines. If a real production deployment ever
exists, it will be explicitly documented in HANDOFF.md — never experiment
there.

## Running the tests

The full backend suite runs without any external services:

```bash
cd backend
IAG_ENV=test IAG_SECRET_KEY=test-secret-key-0123456789abcdef0123456789abcdef uv run pytest tests/ -x -q
```

CI runs this exact command on every PR (`.github/workflows/ci.yml`). If it passes
locally it should pass in CI.

## Pull requests

1. Branch from `main` (`feat/...`, `fix:...`, `docs/...`).
2. Keep PRs small and single-purpose.
3. Add or update tests for any behavior change. Bug fixes should include a
   test that fails without the fix.
4. Fill in the PR template. If any part of the change was generated with AI
   assistance, tick the AI-assistance box - this is a disclosure convention
   for this project, not a judgment.

## Day-to-day: local Git → GitHub

All work happens locally on short-lived branches; `main` only moves by
squash-merging a PR with green CI. The loop:

    git sync                  # fetch --prune + checkout main + pull --ff-only
    git wip fix/thing         # branch off fresh main
    # work; verify as you go:
    #   backend:  uv run pytest -q
    #   frontend: npm run build
    git add -A && git commit
    git push                  # autoSetupRemote sets upstream on first push
    git pr                    # gh pr create --fill --base main
    git ship                  # squash-merge + delete remote branch (after CI)
    git sync && git cleanup   # clean main, merged branches pruned

Those are aliases from `~/.gitconfig` (machine setup, not repo content).
To reproduce on a new machine:

    git config --global pull.ff only
    git config --global push.autoSetupRemote true
    git config --global fetch.prune true
    git config --global alias.sync '!git fetch --prune && git checkout main && git pull --ff-only'
    git config --global alias.wip '!f() { git checkout main && git pull --ff-only && git checkout -b "$1"; }; f'
    git config --global alias.pr '!gh pr create --fill --base main'
    git config --global alias.ship '!gh pr merge --squash --delete-branch'
    git config --global alias.cleanup '!git fetch --prune && git branch --merged main | grep -vE "^\*|main" | xargs -r git branch -d'

One-time per machine: `gh auth login` (then `gh auth setup-git` for the
credential helper), `uv` for the backend, Node 20+ (or Docker) for the
frontend build.

House rules: never push to `main` directly; keep PRs single-purpose;
`uv run pytest -q` is the merge gate (every test green; the current count is
in `docs/admin-guide.md` §8.2).

### Protected `main`

`main` is protected: the `backend-tests` (full pytest gate) and
`frontend-build` checks must pass, the branch must be up to date, and
history is kept linear. Merging is squash-only (repo-enforced) and branches
auto-delete on merge. Repo admins can bypass the gate — by convention they
don't: everything lands through a PR.

## Commit style

Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:`, `refactor:`).
The changelog is assembled from these.

## Reporting vulnerabilities

Do **not** open a public issue for security problems - see [SECURITY.md](SECURITY.md).
