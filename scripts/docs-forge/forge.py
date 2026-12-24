"""docs-forge: capture -> evidence -> export -> publish/(commit).

CLI: forge.py run <profile.json> [--skip ...] [--commit] [--publish]
     forge.py capture <profile.json> [--base-url URL] [--only shot-name ...]
     forge.py export <profile.json> [--slug name]
     forge.py publish <profile.json> [--branch name] [--push]

Landed from the mirrors engine (D:/mirrors); the 2026-08-26 run produced the
current pages - see docs/screenshots/forge-report.json for that run.

Design rules (paid for on 2026-08-26, see AGENTS.md):
- agents/LLMs never invent numbers: evidence text comes from tools verbatim
- screenshot manifests fail on blank (<min_bytes) and byte-identical frames
- Mintlify: docs.json (navigation OBJECT, theme 'mint'), assets at SITE ROOT
  (public/ is not served), dev server caches its manifest (restart required)
- secrets live in env files referenced by the profile, never in the repo
- relative paths in a profile resolve against its "root", not the CWD
- publish owns ONLY the files it produces (the page + screenshots) in the
  public repo; everything else there is never deleted or overwritten, and
  the publish goes to a branch for a PR - never straight to the default
  branch (paid for 2026-12-23: a mirror-style publish wiped .github and
  LICENSE from the docs repo)
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date, datetime

# sibling module (stdlib only); found when forge.py is run as a script or imported by path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import proof  # noqa: E402


def _resolve(root: str, p: str) -> str:
    return os.path.normpath(os.path.join(root, p)) if not os.path.isabs(p) else p


def load_profile(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        profile = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    if profile.get("root"):
        base = _resolve(base, profile["root"])
    for field in ("output_dir", "site_dir", "guide_file"):
        if field in profile:
            profile[field] = _resolve(base, profile[field])
    git = profile.setdefault("git", {})
    if git.get("repo"):
        git["repo"] = _resolve(base, git["repo"])
    pw = ((profile.get("login") or {}).get("password") or {})
    if pw.get("env_file"):
        pw["env_file"] = _resolve(base, pw["env_file"])
    return profile


# ---------------------------------------------------------------- capture ---
def _password(profile: dict) -> str:
    spec = profile["login"]["password"]
    with open(spec["env_file"], encoding="utf-8") as f:
        for line in f:
            if line.startswith(spec["key"] + "="):
                return line.split("=", 1)[1].strip()
    raise SystemExit(f"no {spec['key']} in {spec['env_file']}")


def capture(profile: dict, base_override: str | None = None,
            only: list[str] | None = None) -> dict:
    """Screenshot every shot in the profile - or, with `only`, just the named
    ones. The manifest is rebuilt from the files on disk either way, so a
    partial refresh (the screens that changed since the last run) keeps the
    other shots and their hashes; the report records what was re-captured."""
    from playwright.sync_api import sync_playwright

    base = base_override or profile["base_url"]
    out = profile["output_dir"]
    os.makedirs(out, exist_ok=True)
    w, h = profile.get("viewport", [1280, 800])
    login, sel = profile.get("login") or {}, (profile.get("login") or {}).get("selectors", {})
    names = {s["name"] for s in profile.get("shots", [])} | {profile.get("theme", {}).get("name")}
    wanted = None
    if only:
        unknown = sorted(set(only) - names)
        if unknown:
            raise SystemExit(f"--only names not in the profile: {unknown}; known: {sorted(n for n in names if n)}")
        wanted = set(only)

    def due(shot: dict) -> bool:
        return wanted is None or shot.get("name") in wanted

    def shoot(page, name: str) -> None:
        page.wait_for_timeout(1200)
        page.screenshot(path=os.path.join(out, name + ".png"), full_page=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport={"width": w, "height": h}).new_page()
        for shot in profile["shots"]:
            if shot.get("pre_auth") and due(shot):
                page.goto(base + shot["path"], wait_until="domcontentloaded")
                shoot(page, shot["name"])
        if login:
            page.goto(base + "/", wait_until="domcontentloaded")
            page.locator(sel["user"]).first.fill(login.get("user", "admin"))
            page.locator(sel["password"]).first.fill(_password(profile))
            page.locator(sel["submit"]).first.click()
            page.wait_for_selector(login.get("success", "nav"), timeout=20000)
            page.wait_for_timeout(800)
        for shot in profile["shots"]:
            if not shot.get("pre_auth") and due(shot):
                page.goto(base + shot["path"], wait_until="domcontentloaded")
                shoot(page, shot["name"])
        theme = profile.get("theme")
        if theme and (wanted is None or theme["name"] in wanted):
            page.goto(base + theme.get("path", "/"), wait_until="domcontentloaded")
            page.wait_for_timeout(600)
            page.locator(theme["selector"]).first.click()
            shoot(page, theme["name"])
            if theme.get("toggle_back"):
                page.locator(theme["selector"]).first.click()
        browser.close()

    manifest, problems, sizes = [], [], {}
    for fn in sorted(os.listdir(out)):
        if fn.endswith(".png"):
            b = open(os.path.join(out, fn), "rb").read()
            manifest.append({"file": fn, "bytes": len(b),
                             "sha1": hashlib.sha1(b).hexdigest()[:12]})
    for m in manifest:
        if m["bytes"] < profile.get("min_bytes", 8000):
            problems.append(f"{m['file']}: {m['bytes']}B below minimum (blank?)")
        if m["bytes"] in sizes:
            problems.append(f"{m['file']}: byte-size twin of {sizes[m['bytes']]}")
        else:
            sizes[m["bytes"]] = m["file"]
    report = {"generated": datetime.now().isoformat(timespec="seconds"),
              "base": base, "shots": manifest,
              "ok": not problems, "problems": problems}
    if wanted is not None:
        report["recaptured"] = sorted(wanted)
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    return report


# --------------------------------------------------------------- evidence ---
def evidence(profile: dict) -> dict:
    r = subprocess.run(profile["evidence_command"], shell=True,
                       cwd=profile.get("git", {}).get("repo") or None,
                       capture_output=True, text=True, timeout=180)
    text = ((r.stdout or "") + (r.stderr or "")).strip()
    return {"exit": r.returncode, "output": text[-8000:]}


# ----------------------------------------------------------------- export ---
def _to_mdx(guide_md: str, title: str, description: str) -> str:
    body = re.sub(r"^# .*?\n", "", guide_md, count=1)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    return (f"---\ntitle: \"{title}\"\ndescription: \"{description}\"\n"
            f"date: {date.today().isoformat()}\n"
            "generated-by: docs-forge (from docs/admin-guide.md - do not edit)\n"
            "---\n\n" + body)


def _merge_nav(site: str, slug: str, group: str) -> None:
    cfg = os.path.join(site, "docs.json")
    if os.path.exists(cfg):
        mint = json.load(open(cfg, encoding="utf-8"))
    else:
        mint = {"$schema": "https://mintlify.com/docs.json", "name": "Project Docs",
                "theme": "mint", "favicon": "/favicon.png",
                "colors": {"primary": "#0F172A", "light": "#64748B", "dark": "#0F172A"},
                "navigation": {"pages": []}}
    nav = mint.setdefault("navigation", {}).setdefault("pages", [])
    tab = next((t for t in nav if str(t.get("group", "")).lower() == group.lower()), None)
    if tab is None:
        tab = {"group": group, "pages": []}
        nav.append(tab)
    if slug in tab["pages"]:
        return  # nothing to merge: leave the file (and its hand formatting) alone
    tab["pages"].append(slug)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(mint, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _slug(profile: dict, slug: str | None) -> str:
    slug = slug or profile.get("slug") or profile.get("name", "project") + "-admin"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", slug) or ".." in slug:
        raise SystemExit(f"slug {slug!r} must be a plain page name (letters, digits, . _ -)")
    return slug


def _write_proof_block(profile: dict, guide: str) -> dict:
    """Rewrite the guide's managed proof line from the files on disk.

    Only a profile that declares `proof` has a block; for such a profile a
    missing block is an export error (never a silent skip - a skip would be
    a way to publish without the proof). The number is computed by
    proof.py from the manifest and the fixture, never typed.
    """
    if not profile.get("proof"):
        return {"proof": None}

    # load_profile has already made output_dir absolute; proof.fixture is
    # repo-relative like every other path in the profile.
    repo = profile["git"]["repo"]
    fixture_rel = (profile["proof"] or {}).get("fixture")
    result = proof.compute_proof(profile["output_dir"],
                                 _resolve(repo, fixture_rel) if fixture_rel else None)
    line = proof.render(result)
    # newline="": read and write the bytes as they are, so a CRLF checkout is
    # not rewritten on the first export
    with open(guide, encoding="utf-8", newline="") as fh:
        raw = fh.read()
    pattern = re.escape(proof.START) + r".*?" + re.escape(proof.END)
    matches = list(re.finditer(pattern, raw, flags=re.S))
    if len(matches) != 1:
        raise proof.ProofError(f"{guide}: found {len(matches)} managed blocks, expected 1 "
                               f"(between {proof.START} and {proof.END})")
    m = matches[0]
    new = raw[:m.start()] + f"{proof.START}{line}{proof.END}" + raw[m.end():]
    changed = new != raw
    if changed:
        with open(guide, "w", encoding="utf-8", newline="") as fh:
            fh.write(new)
    return {"proof": result["proof"], "shots": result["shots"], "guide_changed": changed}


def export_mintlify(profile: dict, slug: str | None = None) -> dict:
    site = profile["site_dir"]
    slug = _slug(profile, slug)
    guide, shots_dir = profile["guide_file"], profile["output_dir"]
    try:
        proof_report = _write_proof_block(profile, guide)
    except (proof.ProofError, OSError) as exc:  # a refusal or an unreadable file; a
        raise RuntimeError(f"screenshot proof refused: {exc}") from exc  # bug keeps its traceback

    os.makedirs(os.path.join(site, "screenshots"), exist_ok=True)  # ROOT, not public/
    copied = 0
    if os.path.isdir(shots_dir):
        for fn in sorted(os.listdir(shots_dir)):
            if fn.endswith(".png"):
                shutil.copy2(os.path.join(shots_dir, fn),
                             os.path.join(site, "screenshots", fn))
                copied += 1
    msrc = os.path.join(shots_dir, "manifest.json")
    if os.path.exists(msrc):
        shutil.copy2(msrc, os.path.join(site, "screenshots", "manifest.json"))

    raw = open(guide, encoding="utf-8").read()
    md = raw.replace("](screenshots/", "](/screenshots/")
    title = re.search(r"^# (.+)$", raw, re.M).group(1)
    with open(os.path.join(site, slug + ".mdx"), "w", encoding="utf-8",
              newline="\n") as f:
        f.write(_to_mdx(md, title,
                        f"{profile.get('name', 'project')} admin guide (validated)"))
    _merge_nav(site, slug, profile.get("docs_group", profile.get("name", "Projects")))
    out = {"site": site, "page": slug + ".mdx", "screenshots_copied": copied}
    if proof_report.get("proof"):
        out["proof"] = proof_report
    return out


# ---------------------------------------------------------------- publish ---
def _managed_files(site: str, slug: str) -> list[str]:
    """Paths (relative to site_dir AND to the publish repo) that the forge
    owns: the exported page and the screenshots. Nothing else in the
    publish repo is ever written, formatted or deleted."""
    files = [slug + ".mdx"]
    shots = os.path.join(site, "screenshots")
    if os.path.isdir(shots):
        files += ["screenshots/" + fn for fn in sorted(os.listdir(shots))
                  if fn.endswith(".png") or fn == "manifest.json"]
    return files


def _alnum(text: str) -> str:
    """Letters and digits only: a formatter may move whitespace and markup,
    never content. The frontmatter is skipped - it carries today's date."""
    t = text.replace("\r\n", "\n")
    if t.startswith("---\n"):
        end = t.find("\n---\n", 4)
        t = t[end + 5:] if end != -1 else t
    return "".join(ch.lower() for ch in t if ch.isalnum())


def _win_env() -> dict[str, str]:
    """PATH with the tools the publish needs but a bare shell may lack:
    node (prettier) and, for git's `gh auth git-credential` helper, the
    GitHub CLI (paid for 2026-12-24: the first real push failed with
    `gh: command not found`)."""
    env = dict(os.environ)
    if os.name == "nt":
        env["PATH"] = (r"C:\Program Files\nodejs;C:\Program Files\GitHub CLI;"
                       + env["PATH"])
    return env


def _npx(repo: str, *args: str, text: str | None = None) -> subprocess.CompletedProcess:
    env = _win_env()
    npx = "npx.cmd" if os.name == "nt" else "npx"
    return subprocess.run([npx, "--yes", "prettier@3", *args], cwd=repo, env=env,
                          capture_output=True, text=True, encoding="utf-8", input=text)


def _format_like_ci(repo: str, rel: str, text: str) -> str:
    """Format `text` as the publish repo's CI does (prettier, stdin mode) and
    prove the content survived: the alnum streams must be identical."""
    r = _npx(repo, "--stdin-filepath", rel, text=text)
    if r.returncode != 0:
        raise SystemExit(f"prettier failed on {rel}: {(r.stdout + r.stderr).strip()[-400:]}")
    if _alnum(text) != _alnum(r.stdout):
        raise SystemExit(f"prettier changed the content of {rel} - not publishing")
    return r.stdout


def publish_site(profile: dict, slug: str | None = None, branch: str | None = None,
                 push: bool = False) -> dict:
    """Copy the forge's OWN files into the public docs repo and commit them
    on a branch - never on the publish branch itself.

    The publish repo keeps everything the forge does not produce (.github,
    LICENSE, docs.json, other pages): none of it is deleted or overwritten.
    Only a file the forge published before may be removed (a renamed
    screenshot). Open the PR from the branch this returns; `push` pushes
    that branch to origin, nothing else."""
    pub = profile["git"]["publish"]
    site, repo = profile["site_dir"], pub["repo"]
    if not os.path.isdir(os.path.join(repo, ".git")):
        raise SystemExit(f"publish repo {repo} is not a git clone - clone it first")
    dirty = subprocess.run(["git", "-C", repo, "status", "--porcelain"],
                           capture_output=True, text=True).stdout.strip()
    if dirty:
        raise SystemExit(f"publish repo {repo} has uncommitted changes - commit or stash first")

    slug = _slug(profile, slug)
    managed = _managed_files(site, slug)
    if not os.path.isfile(os.path.join(site, managed[0])):
        raise SystemExit(f"{managed[0]} missing in {site} - run export first")
    if branch and (branch.startswith("-") or ".." in branch or "\\" in branch):
        raise SystemExit(f"branch {branch!r} is not a usable git branch name")
    # Formatting is computed before anything is touched: a formatter failure
    # or a content mismatch leaves the repo exactly as it was.
    formatted = None
    if pub.get("format") == "prettier":
        with open(os.path.join(site, managed[0]), encoding="utf-8-sig") as f:
            formatted = _format_like_ci(repo, managed[0], f.read())

    subprocess.run(["git", "-C", repo, "fetch", "-q", "origin"], capture_output=True, env=_win_env())
    base = pub.get("branch", "main")
    sha = subprocess.run(["git", "-C", profile["git"]["repo"], "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True).stdout.strip()
    branch = branch or f"docs/publish-{date.today().isoformat()}-{sha}"
    # The branch comes first, on the clean tree: nothing on disk can be lost
    # by the switch, and the removals below happen on the branch they belong to.
    on = subprocess.run(["git", "-C", repo, "checkout", "-q", "-B", branch, f"origin/{base}"],
                        capture_output=True, text=True)
    if on.returncode != 0:
        subprocess.run(["git", "-C", repo, "checkout", "-q", "-B", branch], check=True)

    removed = []
    dst_shots = os.path.join(repo, "screenshots")
    if os.path.isdir(dst_shots):
        for fn in sorted(os.listdir(dst_shots)):
            if (fn.endswith(".png") or fn == "manifest.json") and "screenshots/" + fn not in managed:
                os.remove(os.path.join(dst_shots, fn))
                removed.append("screenshots/" + fn)
    copied = []
    for rel in managed:
        src, dst = os.path.join(site, rel), os.path.join(repo, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if formatted is not None and rel == managed[0]:
            with open(dst, "w", encoding="utf-8", newline="\n") as f:
                f.write(formatted)
        else:
            shutil.copy2(src, dst)
        copied.append(rel)

    # -A over the managed paths only, so a removed screenshot is staged as a
    # deletion. The dirty guard above guarantees there is nothing else under
    # these paths that -A could sweep in.
    paths = [managed[0]] + (["screenshots"] if os.path.isdir(dst_shots) else [])
    subprocess.run(["git", "-C", repo, "add", "-A", "--", *paths], check=True)
    out = {"repo": repo, "branch": branch, "copied": copied, "removed": removed,
           "untouched": "everything else in the repo (.github, LICENSE, docs.json, ...)"}
    staged = subprocess.run(["git", "-C", repo, "diff", "--cached", "--quiet"])
    if staged.returncode == 0:   # the export already is what origin/<base> carries
        out["commit"] = "nothing to commit - already published"
        return out
    c = subprocess.run(["git", "-C", repo, "commit", "-q", "-m",
                        f"docs: forge publish {date.today().isoformat()} from {profile.get('name')}@{sha}"],
                       capture_output=True, text=True)
    if c.returncode != 0:
        msg = (c.stdout + c.stderr).strip()
        out["commit"] = ("nothing to commit - already published" if "nothing to commit" in msg
                         else msg[-400:])
        return out
    out["commit"] = subprocess.run(["git", "-C", repo, "rev-parse", "--short", "HEAD"],
                                   capture_output=True, text=True).stdout.strip()
    if push:
        p = subprocess.run(["git", "-C", repo, "push", "-u", "origin", branch],
                           capture_output=True, text=True, env=_win_env())
        out["push"] = {"exit": p.returncode, "tail": (p.stdout + p.stderr)[-300:]}
    gh_repo = re.sub(r"^https://github.com/|\.git$", "", pub.get("push_url", ""))
    out["next"] = ("gh pr create " + (f"--repo {gh_repo} " if gh_repo else "")
                   + f"--base {base} --head {branch} "
                   f"--title \"docs: {slug} {date.today().isoformat()} ({profile.get('name')}@{sha})\" --fill")
    return out

# ------------------------------------------------------------------ commit ---
def git_commit(profile: dict, message: str) -> str:
    repo = profile["git"]["repo"]
    branch = profile["git"].get("branch")
    if branch:
        subprocess.run(["git", "-C", repo, "checkout", branch],
                       capture_output=True, text=True)
    for rel in [os.path.relpath(profile["guide_file"], repo),
                os.path.relpath(profile["output_dir"], repo),
                os.path.relpath(profile["site_dir"], repo)]:
        subprocess.run(["git", "-C", repo, "add", rel], capture_output=True)
    r = subprocess.run(["git", "-C", repo, "commit", "-m", message],
                       capture_output=True, text=True)
    return (r.stdout + r.stderr).strip()[-500:]


# --------------------------------------------------------------------- run ---
def run(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    skip = set(args.skip or [])
    report = {"profile": profile.get("name"),
              "generated": datetime.now().isoformat(timespec="seconds")}

    if "capture" not in skip and profile.get("shots"):
        m = capture(profile, args.base_url, args.only)
        report["capture"] = {"ok": m["ok"], "shots": len(m["shots"]),
                             "problems": m["problems"]}
        if not m["ok"]:
            report["verdict"] = "FAIL: capture problems — fix before publishing"
    elif "capture" not in skip:
        report["capture"] = {"ok": True, "shots": 0,
                             "note": "no shots in profile (static mode)"}
    if "evidence" not in skip:
        e = evidence(profile)
        report["evidence"] = {"exit": e["exit"]}
    if "export" not in skip:
        x = export_mintlify(profile, args.slug)
        report["export"] = x
    if "commit" not in skip and args.commit:
        msg = f"docs: forge refresh {date.today().isoformat()} ({profile.get('name')})"
        report["commit"] = git_commit(profile, msg)
    if args.publish:
        report["publish"] = publish_site(profile, args.slug, push=args.push)

    report.setdefault("verdict", "OK")
    out = os.path.join(profile["output_dir"], "forge-report.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    print(json.dumps(report, indent=1)[:4000])
    return 0 if report["verdict"] == "OK" else 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="docs-forge",
                                 description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="full pipeline: capture+evidence+export(+commit/publish)")
    r.add_argument("profile")
    r.add_argument("--skip", action="append",
                   choices=["capture", "evidence", "export", "commit"])
    r.add_argument("--base-url")
    r.add_argument("--only", action="append", help="capture only these shot names (refresh)")
    r.add_argument("--slug")
    r.add_argument("--commit", action="store_true")
    r.add_argument("--publish", action="store_true")
    r.add_argument("--push", action="store_true",
                   help="with --publish: push the docs branch to origin (never the base branch)")
    r.set_defaults(fn=run)
    c = sub.add_parser("capture", help="screenshots only (writes manifest.json)")
    c.add_argument("profile")
    c.add_argument("--base-url")
    c.add_argument("--only", action="append", help="capture only these shot names (refresh)")
    c.set_defaults(fn=lambda a: (_print(capture(load_profile(a.profile), a.base_url, a.only)), 0)[1])
    e = sub.add_parser("export", help="Mintlify export only")
    e.add_argument("profile")
    e.add_argument("--slug")
    e.set_defaults(fn=lambda a: (_print(export_mintlify(load_profile(a.profile), a.slug)), 0)[1])
    p = sub.add_parser("publish",
                        help="copy the page + screenshots into the public docs repo, commit on a branch")
    p.add_argument("profile")
    p.add_argument("--slug")
    p.add_argument("--branch", help="branch to commit on (default docs/publish-<date>-<sha>)")
    p.add_argument("--push", action="store_true", help="push that branch to origin")
    p.set_defaults(fn=lambda a: (_print(publish_site(load_profile(a.profile), a.slug, a.branch, a.push)), 0)[1])
    args = ap.parse_args(argv)
    return args.fn(args)


def _print(obj) -> None:
    print(json.dumps(obj, indent=1)[:3000])


if __name__ == "__main__":
    sys.exit(main())
