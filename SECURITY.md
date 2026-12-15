# Security Policy

## Supported versions

IAG has one supported line: the latest release on `main` (currently v0.3.0).
Security fixes land on `main` and ship with the next release; there are no
backport branches.

## Reporting a vulnerability

Please report security issues **privately** — do not open a public issue.

- **Preferred:** use GitHub's private vulnerability reporting on this repo
  (**Security** tab → **Report a vulnerability**). You'll be able to track
  the report and coordinate a fix before anything is public.
- Include: what's affected, how to reproduce it, and the impact you believe
  it has. PoC code is welcome.

## What happens next

- You'll get an acknowledgement, typically within a few days. IAG is
  maintained by a single maintainer, so response times are best-effort —
  critical issues (auth bypass, audit-chain forgery, credential exposure)
  jump the queue.
- Fixes ship as normal PRs (tests required); you're credited in the release
  notes unless you prefer otherwise.

## Scope

- **In scope:** the IAG backend, frontend, deployment stack (`compose.yaml`,
  nginx config), and the scripts in this repo, as deployed by the docs in
  `README.md`.
- **Out of scope:** the public documentation site (docs.iam-simplified.com)
  and marketing site (iam-simplified.com) — they host no IAG instance.
- Good-faith research is welcome; please don't test against production
  systems you don't own.

## Disclosure

Please give a reasonable window (90 days is typical) for a fix before any
public disclosure. Ask for more time if you need it — it'll be granted.
