"""Screenshot proof number for a docs-forge profile.

The number ties the committed screenshots to the fixture that produced
them, so a PNG edited by hand, a screenshot missing from the manifest, or
a fixture changed without a re-capture cannot pass silently:

    proof = sha256(fixture bytes, CRLF normalised to LF
                   || "shots:" + ",".join(file:sha1 for each manifest shot)
                   || "shots_n:" + N)[:12]

Inputs are the manifest's `shots` list only. `generated`, `base`,
`note`, `recaptured` and `problems` are deliberately excluded: they
describe a run, not the pixels, and would change the number on an
identical re-capture.

Refusals (exit 1, a reason on stderr, no number):
  - manifest.json missing or unreadable
  - manifest `ok` is false
  - a PNG on disk is not in the manifest, or a manifest shot is not on disk
  - a manifest sha1 does not match the file (the hand-edit case)

Trust anchor: the manifest is reviewed in git. A PNG edited TOGETHER with
its manifest sha1 passes and yields a new number - by design; the proof
binds pixels to the committed manifest and fixture, it does not sign them.

Stdlib only; runs on Linux and Windows and prints the same number on both
(the fixture's line endings are normalised before hashing). Import
`compute_proof` from forge.py, or call the CLI:

    python scripts/docs-forge/proof.py --profile scripts/docs-forge/profiles/iag.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

START = "<!-- forge:proof start -->"
END = "<!-- forge:proof end -->"


class ProofError(Exception):
    """A refusal: the inputs cannot yield a number."""


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as exc:
        raise ProofError(f"cannot read {path}: {exc.strerror or exc}") from None


def compute_proof(shots_dir: str, fixture: str | None) -> dict:
    """Return {proof, shots, fixture_sha256} or raise ProofError."""
    manifest_path = os.path.join(shots_dir, "manifest.json")
    try:
        manifest = json.loads(_read(manifest_path).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProofError(f"{manifest_path} is not valid JSON: {exc}") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("shots"), list):
        raise ProofError(f"{manifest_path} has no 'shots' list")
    if manifest.get("ok") is not True:
        raise ProofError(f"{manifest_path}: ok is {manifest.get('ok')!r} (capture problems)")

    shots = sorted(manifest["shots"], key=lambda s: str(s.get("file", "")))
    on_disk = {fn for fn in os.listdir(shots_dir) if fn.lower().endswith(".png")}
    listed = {str(s.get("file", "")) for s in shots}
    if unlisted := sorted(on_disk - listed):
        raise ProofError(f"PNG on disk but not in the manifest: {', '.join(unlisted)}")
    if missing := sorted(listed - on_disk):
        raise ProofError(f"in the manifest but not on disk: {', '.join(missing)}")

    parts = []
    for shot in shots:
        fn = str(shot["file"])
        digest = hashlib.sha1(_read(os.path.join(shots_dir, fn))).hexdigest()
        recorded = str(shot.get("sha1", ""))
        # capture writes sha1[:12]; anything else is not a manifest entry we wrote
        if len(recorded) != 12 or not digest.startswith(recorded):
            raise ProofError(f"{fn}: manifest sha1 {recorded!r} does not match the file ({digest[:12]}) - edited by hand?")
        parts.append(f"{fn}:{digest[:12]}")

    # `.gitattributes` is `* text=auto`: the same fixture is checked out with CRLF on
    # Windows and LF on Linux, so hash the LF bytes or the number depends on the OS.
    fixture_bytes = _read(fixture).replace(b"\r\n", b"\n") if fixture else b""
    h = hashlib.sha256()
    h.update(fixture_bytes)
    h.update(b"shots:" + ",".join(parts).encode("utf-8"))
    h.update(f"shots_n:{len(parts)}".encode("utf-8"))
    return {
        "proof": h.hexdigest()[:12],
        "shots": len(parts),
        "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest()[:12] if fixture else None,
    }


def render(result: dict) -> str:
    """The one line the guide carries between the markers."""
    fixture = result.get("fixture_sha256")
    return (f"proof `{result['proof']}` - {result['shots']} screenshots"
            + (f", fixture `{fixture}`" if fixture else "") + ".")


def _profile_dirs(profile_path: str) -> tuple[str, str | None]:
    """Mirror forge.load_profile's resolution: paths are relative to the
    profile's `root`, and `proof.fixture` is repo-relative. utf-8-sig: a BOM
    from a Windows editor must not make the profile unreadable."""
    profile = json.loads(_read(profile_path).decode("utf-8-sig"))
    base = os.path.dirname(os.path.abspath(profile_path))
    if profile.get("root"):
        base = os.path.normpath(os.path.join(base, profile["root"]))
    shots = os.path.normpath(os.path.join(base, profile["output_dir"]))
    repo = profile.get("git", {}).get("repo", ".")
    repo = os.path.normpath(os.path.join(base, repo))
    fixture_rel = (profile.get("proof") or {}).get("fixture")
    fixture = os.path.normpath(os.path.join(repo, fixture_rel)) if fixture_rel else None
    return shots, fixture


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Screenshot proof number (see module docstring).")
    ap.add_argument("--profile", help="docs-forge profile; supplies output_dir and proof.fixture")
    ap.add_argument("--shots-dir", help="directory holding manifest.json and the PNGs")
    ap.add_argument("--fixture", help="fixture file; defaults to the profile's proof.fixture")
    args = ap.parse_args(argv)

    shots_dir, fixture = None, None
    try:
        if args.profile:
            shots_dir, fixture = _profile_dirs(args.profile)
        if args.shots_dir:
            shots_dir = args.shots_dir
        if args.fixture:
            fixture = args.fixture
        if not shots_dir:
            ap.print_usage(sys.stderr)
            print("error: --profile or --shots-dir is required", file=sys.stderr)
            return 2
        result = compute_proof(shots_dir, fixture)
    except (ProofError, ValueError) as exc:  # ValueError: a profile that is not JSON
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
