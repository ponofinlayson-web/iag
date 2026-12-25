"""Sync the repo's user-facing docs into a RAGFlow dataset, idempotently (stdlib only).

CLI: ragflow_sync.py --dataset iag-support [--repo DIR] [--files PATH ...] [--base-url URL]
                      [--api-key-file FILE] [--prune] [--dry-run] [--adopt] [--poll-interval S] [--timeout S]

A run:
1. finds the dataset by name (GET /api/v1/datasets) or creates it (POST /api/v1/datasets:
   embedding BAAI/bge-small-en-v1.5@Builtin, the built-in "general" parser - the API default).
   The script writes only to a dataset it manages, i.e. one whose description carries the marker
   "managed_by=ragflow_sync": a dataset it creates is marked right after the create
   (PUT /api/v1/datasets/{id} {"description": ...} - the create endpoint refuses that field), and an
   existing dataset without the marker is refused with exit code 2 before any write, saying what
   the run would have done. --adopt marks it (the marker sentence is appended to a description a
   human wrote, never replacing it) and goes on. --dry-run marks nothing, but says whether a real
   run would be refused;
2. lists its documents and compares each with a local file by name and sha256. The name is
   stable: "iag-" + the repo-relative path with "/" and "\\" as "-" (docs/admin-guide.md ->
   iag-docs-admin-guide.md). The sha256 is the document's meta_fields.sha256, written at upload;
3. plans: same name + same sha256 -> skip; same name + other sha256 -> delete, upload, parse;
   new name -> upload, parse; a document in the iag- namespace that is not in the file set ->
   delete, only with --prune. A document outside the namespace is never touched;
4. uploads with meta_fields {"sha256": ..., "source_path": ...}, parses (POST .../chunks) and
   polls until every document's progress is 1, or reports its progress_msg.

--dry-run prints the plan and writes nothing. Markdown is hashed and uploaded with LF line
endings, so a Windows checkout (CRLF) and a Linux one (LF) give the same sha256 and the same
skip - the trap proof.py's tests already guard. The API key comes from RAGFLOW_API_KEY, else
--api-key-file, else the container's /home/openhands/.openhands/integrations/ragflow-api-key.txt;
the base URL from --base-url, else RAGFLOW_BASE_URL, else the container's ragflow-base-url.txt.
The key is never printed, logged or written; an authentication failure reports only the HTTP code.

Every HTTP call goes through Client.request - the tests run the same sync against a fake client.
"""
import argparse
import glob
import hashlib
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request

PREFIX = "iag-"
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5@Builtin"  # what the other datasets on the server use
PARSER_ID = "general"  # the create endpoint's built-in default; its parser_config is not overridden
PAGE_SIZE = 100  # the maximum page_size of both list endpoints
TEXT_SUFFIXES = (".md", ".txt")  # hashed and uploaded with LF line endings
DEFAULT_FILES = [
    "README.md", "ARCHITECTURE.md", "REQUIREMENTS.md", "SECURITY.md", "CHANGELOG.md",
    "docs/admin-guide.md", "docs/release-checklist.md", "docs/TROUBLESHOOTING.md", "SPECS/*.md",
]
CONTAINER_CRED_DIR = "/home/openhands/.openhands/integrations"
CONTAINER_BASE_URL = "http://host.docker.internal:9380"
TERMINAL_RUNS = ("DONE", "FAIL", "CANCEL")
INGESTION_TERMINAL = {"COMPLETED": "DONE", "FAILED": "FAIL", "STOPPED": "CANCEL"}  # 1.1.0's names for the same states
# The script writes only to a dataset whose description carries MANAGED_MARKER. A dataset has no
# meta_fields in RAGFlow 1.1.0, and the create endpoint refuses "description" (dataset.go's
# createDatasetAllowedFields) - so the marker goes in with the update endpoint right after a create.
MANAGED_MARKER = "managed_by=ragflow_sync"
MANAGED_SENTENCE = (MANAGED_MARKER + ": documents named iag-* in this dataset are added, replaced (deleted,"
                    " uploaded and parsed) and, with --prune, deleted by scripts/docs-forge/ragflow_sync.py;"
                    " documents with any other name are never touched.")
REFUSED_EXIT = 2  # main()'s exit code for a dataset without the marker (1 is a failed sync)


class SyncError(Exception):
    """A failed sync. The message never carries the API key."""


def doc_name(source_path: str) -> str:
    """The stable document name of a repo-relative path: "iag-" + the path with / and \\ as -."""
    return PREFIX + source_path.replace("\\", "/").replace("/", "-")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_bytes(path: str) -> bytes:
    """The file as uploaded: text with LF line endings (checkout-independent), else the raw bytes."""
    with open(path, "rb") as fh:
        data = fh.read()
    if path.lower().endswith(TEXT_SUFFIXES):
        data = data.replace(b"\r\n", b"\n")
    return data


def default_repo() -> str:
    """scripts/docs-forge/ragflow_sync.py -> the repo root."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def repo_relative(path: str, repo: str) -> str:
    """The file's path relative to the repo root, with / separators. Outside the repo is an error:
    ../x.md would be named iag-..-x.md - inside the namespace, so it would be uploaded and, with
    --prune, pruned like any document of the file set."""
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(repo)).replace("\\", "/")
    except ValueError:  # another drive on Windows: relpath has no way to say it
        rel = "../"
    if rel == ".." or rel.startswith("../"):
        raise SyncError(f"{path}: not under {repo} - --files takes files inside the repo")
    return rel


def collect_files(repo: str, patterns: list | None = None) -> tuple[dict, list]:
    """-> ({document name: {"path", "sha256", "data"}}, [patterns that matched nothing]).
    Patterns are relative to --repo unless absolute; the default is DEFAULT_FILES. A --files
    entry that matches nothing is an error; a missing default-list entry is reported and skipped;
    a file outside --repo is an error too (its name would still land inside the iag- namespace)."""
    explicit = patterns is not None
    files, missing = {}, []
    for pat in patterns if explicit else DEFAULT_FILES:
        full = pat if os.path.isabs(pat) else os.path.join(repo, pat)
        found = sorted(glob.glob(full)) if any(c in pat for c in "*?[") else [full]
        found = [f for f in found if os.path.isfile(f)]
        if not found:
            if explicit:
                raise SyncError(f"--files {pat}: no such file under {repo}")
            missing.append(pat)
            continue
        for f in found:
            rel = repo_relative(f, repo)
            data = file_bytes(f)
            files[doc_name(rel)] = {"path": rel, "sha256": sha256_hex(data), "data": data}
    return files, missing


def _read(path: str) -> str:
    """A credential file as one trimmed line (a Windows-written file carries a trailing CR/LF)."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def credentials(args: argparse.Namespace) -> tuple[str, str]:
    """-> (base_url, api_key). Key: env, else --api-key-file, else the container's file.
    Base URL: --base-url, else env, else the container's file."""
    key = os.environ.get("RAGFLOW_API_KEY", "").strip()
    if not key and args.api_key_file:
        key = _read(args.api_key_file)
    if not key:
        key = _read(os.path.join(CONTAINER_CRED_DIR, "ragflow-api-key.txt"))
    if not key:
        raise SyncError("no API key: set RAGFLOW_API_KEY, pass --api-key-file, or run in the container")
    base = (args.base_url or os.environ.get("RAGFLOW_BASE_URL", "")).strip()
    if not base:
        base = _read(os.path.join(CONTAINER_CRED_DIR, "ragflow-base-url.txt")) or CONTAINER_BASE_URL
    return base, key


def multipart(filename: str, data: bytes, boundary: str) -> bytes:
    """A one-file multipart/form-data body: the single "file" field the upload endpoint takes."""
    ctype = "text/markdown" if filename.lower().endswith(".md") else "application/octet-stream"
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n").encode("utf-8")
    return head + data + f"\r\n--{boundary}--\r\n".encode("utf-8")


def _http_error(method: str, path: str, e: urllib.error.HTTPError) -> str:
    if e.code in (401, 403):
        return f"{method} {path}: HTTP {e.code}"  # authentication refused: the code, nothing from the reply
    try:
        msg = json.loads(e.read().decode("utf-8", "replace")).get("message", "")
    except Exception:
        msg = ""
    return f"{method} {path}: HTTP {e.code}" + (f": {str(msg)[:200]}" if msg else "")


class Client:
    """The one function that speaks HTTP: request(method, path, body=None, upload=None) -> the
    parsed reply. `body` goes as JSON; `upload` is (filename, bytes) as multipart/form-data.
    A dropped connection (the server closes some) is retried; an HTTP error is the server's
    answer and is not. On 401/403 the message is the status code only - never the reply body."""

    def __init__(self, base_url: str, api_key: str, retries: int = 3, retry_wait: float = 2.0,
                 timeout: float = 120.0):
        self.base_url = base_url.rstrip("/")
        self._key = api_key
        self.retries, self.retry_wait, self.timeout = retries, retry_wait, timeout

    def request(self, method: str, path: str, body=None, upload=None) -> dict:
        headers = {"Authorization": "Bearer " + self._key}
        if upload is not None:
            boundary = "iagsync" + hashlib.sha256(f"{time.time_ns()}-{upload[0]}".encode()).hexdigest()[:16]
            headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
            data = multipart(upload[0], upload[1], boundary)
        elif body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        else:
            data = None
        last = "no attempt made"
        for _ in range(self.retries):
            req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                try:
                    return json.loads(raw)
                except ValueError:
                    raise SyncError(f"{method} {path}: not a JSON reply: {raw[:120]!r}")
            except urllib.error.HTTPError as e:
                raise SyncError(_http_error(method, path, e))
            except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
                last = f"{type(e).__name__}: {str(e)[:120]}"
                time.sleep(self.retry_wait)
        raise SyncError(f"{method} {path}: no reply after {self.retries} attempts ({last})")


def _data(reply, what: str):
    """The reply's data, or SyncError with the server's code and message."""
    if not isinstance(reply, dict):
        raise SyncError(f"{what}: unexpected reply {str(reply)[:120]}")
    if reply.get("code") not in (0, None):
        raise SyncError(f"{what}: code {reply.get('code')}: {str(reply.get('message'))[:200]}")
    return reply.get("data")


def list_datasets(client) -> list:
    out, page = [], 1
    while True:
        rows = _data(client.request("GET", f"/api/v1/datasets?page={page}&page_size={PAGE_SIZE}"),
                     "list datasets") or []
        out.extend(rows)
        if len(rows) < PAGE_SIZE:
            return out
        page += 1


def create_dataset(client, name: str) -> str:
    body = {"name": name, "parse_type": 1, "parser_id": PARSER_ID, "embedding_model": EMBEDDING_MODEL}
    data = _data(client.request("POST", "/api/v1/datasets", body), "create dataset") or {}
    if not data.get("id"):
        raise SyncError("create dataset: the reply has no id")
    return data["id"]


def is_managed(description) -> bool:
    """A dataset is managed when its description carries the marker; a missing key or null is not
    (a dataset nobody described answers "description": null, or no key at all)."""
    return isinstance(description, str) and MANAGED_MARKER in description


def description_after_mark(description) -> str | None:
    """The description that marks the dataset: None when it already carries the marker (nothing to
    send); the marker sentence when nobody wrote a description; a human's text - verbatim - with
    the marker sentence appended."""
    if is_managed(description):
        return None
    written = description if isinstance(description, str) else ""
    return f"{written} {MANAGED_SENTENCE}" if written.strip() else MANAGED_SENTENCE


def mark_dataset(client, dataset_id: str, description) -> str | None:
    """PUT the description that carries the marker. -> the description written, or None when it
    already carried the marker (no redundant write on every run). Only "description" is sent:
    the update endpoint refuses a field it does not know ("Extra inputs are not permitted")."""
    new = description_after_mark(description)
    if new is not None:
        _data(client.request("PUT", f"/api/v1/datasets/{dataset_id}", {"description": new}),
              "set the dataset description")
    return new


def refusal_lines(dataset: str, dataset_id: str, p: dict, total: int) -> list[str]:
    """The exit-2 message for an existing dataset without the marker: what the plan would have done,
    the marker, and the way out. Nothing in it comes from the server's reply."""
    if p["add"] or p["replace"] or p["prune"]:
        would = f"add {len(p['add'])}, replace {len(p['replace'])}, prune {len(p['prune'])} of its {total} documents"
    else:
        would = "nothing to write today"
    return [
        f"refused: dataset {dataset} (id={dataset_id[:8]}) is not managed by this script - nothing was written",
        f"   a real run would have written: {would}",
        f"   this script only writes to a dataset whose description carries '{MANAGED_MARKER}'",
        "   to mark this dataset and go ahead, re-run with --adopt (the marker is appended to its description)",
    ]


def list_documents(client, dataset_id: str) -> list:
    out, page = [], 1
    while True:
        data = _data(client.request("GET", f"/api/v1/datasets/{dataset_id}/documents?page={page}&page_size={PAGE_SIZE}"),
                     "list documents") or {}
        rows = data.get("docs") or []
        out.extend(rows)
        if len(rows) < PAGE_SIZE:
            return out
        page += 1


def delete_documents(client, dataset_id: str, ids: list) -> None:
    if ids:
        _data(client.request("DELETE", f"/api/v1/datasets/{dataset_id}/documents", {"ids": ids}),
              "delete documents")


def upload(client, dataset_id: str, name: str, data: bytes) -> str:
    rows = _data(client.request("POST", f"/api/v1/datasets/{dataset_id}/documents", upload=(name, data)),
                 f"upload {name}") or []
    for row in rows:
        if row.get("name") == name and row.get("id"):
            return row["id"]
    raise SyncError(f"upload {name}: the reply does not name the document")


def set_meta(client, dataset_id: str, doc_id: str, meta: dict) -> None:
    _data(client.request("PATCH", f"/api/v1/datasets/{dataset_id}/documents/{doc_id}", {"meta_fields": meta}),
          f"meta_fields of document {doc_id}")


def parse_documents(client, dataset_id: str, ids: list) -> None:
    if ids:
        _data(client.request("POST", f"/api/v1/datasets/{dataset_id}/chunks", {"document_ids": ids}),
              "parse documents")


def plan(files: dict, remote: list, prune: bool) -> dict:
    """What to do, from {name: file info} and the dataset's documents. Pure.
    skip / add / replace / prune are document names; keep is (name, why it stays)."""
    by_name = {d.get("name"): d for d in remote}
    p = {"skip": [], "add": [], "replace": [], "prune": [], "keep": []}
    for name in sorted(files):
        doc = by_name.get(name)
        if doc is None:
            p["add"].append(name)
        elif (doc.get("meta_fields") or {}).get("sha256") == files[name]["sha256"]:
            p["skip"].append(name)
        else:
            p["replace"].append(name)
    for name in sorted(n for n in by_name if n is not None):
        if name in files:
            continue
        if not name.startswith(PREFIX):
            p["keep"].append((name, "outside the iag- namespace"))
        elif prune:
            p["prune"].append(name)
        else:
            p["keep"].append((name, "in the iag- namespace, but --prune was not given"))
    return p


def status_of(doc: dict):
    """A document's parse status as DONE / FAIL / CANCEL, or None while it is still running.
    RAGFlow 1.1.0 answers ingestion_status (COMPLETED, FAILED, STOPPED) with run=None; older
    builds answer run. The same order as the official SDK's _get_documents_status."""
    status = INGESTION_TERMINAL.get(doc.get("ingestion_status"))
    if status:
        return status
    run = doc.get("run")
    return str(run).upper() if isinstance(run, str) and run else None


def wait_parsed(client, dataset_id: str, ids: dict, interval: float, timeout: float, out) -> list:
    """Poll until every document is DONE, FAIL or CANCEL (or at progress 1), or the timeout passes.
    ids: {document id: name}. -> a row per document; done only when the status is DONE."""
    deadline = time.monotonic() + timeout
    docs, pending = {}, list(ids)
    while pending and time.monotonic() < deadline:
        docs = {d.get("id"): d for d in list_documents(client, dataset_id)}
        for doc_id in list(pending):
            d = docs.get(doc_id)
            if d is None:
                raise SyncError(f"document {doc_id} ({ids[doc_id]}) left the dataset while parsing")
            if status_of(d) in TERMINAL_RUNS or (d.get("progress") or 0) >= 1:
                pending.remove(doc_id)
        if pending:
            time.sleep(interval)
    rows = []
    for doc_id, name in ids.items():
        d = docs.get(doc_id) or {}
        progress = d.get("progress") or 0
        status = status_of(d) or ("DONE" if progress >= 1 and doc_id not in pending
                                 else d.get("ingestion_status") or d.get("run"))
        done = status == "DONE"
        msg = (d.get("progress_msg") or "").strip() or str((d.get("latest_ingestion_event") or {}).get("message") or "")
        row = {"name": name, "id": doc_id, "status": status, "progress": progress,
               "chunks": d.get("chunk_count"), "msg": msg, "done": done}
        out(f"   parsed  {name}  status={row['status']} progress={row['progress']:.2f} chunks={row['chunks']}"
            + ("" if done else f"  <- NOT DONE: {row['msg'][:200] or 'still parsing at the timeout'}"))
        rows.append(row)
    return rows


def execute(client, dataset_id: str, files: dict, remote: list, p: dict, out, interval: float, timeout: float) -> list:
    ids = {d.get("name"): d.get("id") for d in remote}
    gone = [ids[n] for n in p["replace"] + p["prune"]]
    if gone:
        delete_documents(client, dataset_id, gone)
        out(f"   deleted {len(gone)} document(s)")
    new = {}
    for name in p["add"] + p["replace"]:
        info = files[name]
        doc_id = upload(client, dataset_id, name, info["data"])
        set_meta(client, dataset_id, doc_id, {"sha256": info["sha256"], "source_path": info["path"]})
        new[doc_id] = name
        out(f"   uploaded {name}  id={doc_id}")
    if not new:
        return []
    parse_documents(client, dataset_id, list(new))
    return wait_parsed(client, dataset_id, new, interval, timeout, out)


def sync(client, dataset: str, files: dict, prune: bool = False, dry_run: bool = False, adopt: bool = False,
         out=print, poll_interval: float = 3.0, timeout: float = 600.0) -> dict:
    """One run against one dataset. -> {"dataset_id", "created", "plan", "parsed", "ok", "refused",
    "marked"}: refused (exit REFUSED_EXIT) when the dataset exists without the marker and --adopt
    was not given - nothing is sent but the two lists; marked when the description was written."""
    found = [d for d in list_datasets(client) if str(d.get("name", "")).casefold() == dataset.casefold()]
    if len(found) > 1:
        raise SyncError(f"{len(found)} datasets are named {dataset!r}")
    created, description, remote = False, None, []
    if found:
        dataset_id = found[0]["id"]
        description = found[0].get("description")
        remote = list_documents(client, dataset_id)
        state = f"id={dataset_id[:8]} existing, {len(remote)} document(s), " + (
            "managed" if is_managed(description) else "NOT managed")
    elif dry_run:
        dataset_id, state = None, "missing - would be created"
    else:
        dataset_id = create_dataset(client, dataset)
        created, state = True, f"id={dataset_id[:8]} created"
    p = plan(files, remote, prune)
    out(f"dataset {dataset}: {state}")
    out(f"plan: skip={len(p['skip'])} add={len(p['add'])} replace={len(p['replace'])} "
        f"prune={len(p['prune'])} keep={len(p['keep'])}")
    for name in p["skip"]:
        out(f"   skip     {name}")
    for verb in ("add", "replace"):
        for name in p[verb]:
            out(f"   {verb:<8} {name}  <- {files[name]['path']}")
    for name in p["prune"]:
        out(f"   prune    {name}")
    for name, why in p["keep"]:
        out(f"   keep     {name}  ({why})")
    res = {"dataset_id": dataset_id, "created": created, "plan": p, "parsed": [], "ok": True,
           "refused": False, "marked": False}
    if dry_run:
        if found and not is_managed(description):
            if adopt:
                out(f"dry run: nothing written and nothing marked - a real run would first mark this dataset "
                    f"('{MANAGED_MARKER}' appended to its description, --adopt), then write as planned")
            else:
                out(f"dry run: nothing written and nothing marked - without --adopt a real run on this dataset is "
                    f"refused (its description does not carry '{MANAGED_MARKER}')")
        else:
            out("dry run: nothing written")
        return res
    if created:
        try:
            mark_dataset(client, dataset_id, None)  # before the first upload: an unmarked dataset gets no document
        except SyncError as e:
            raise SyncError(f"dataset {dataset} (id={dataset_id[:8]}) was created but not marked, so no document "
                            f"was uploaded - mark it with --adopt and re-run: {e}") from e
        res["marked"], how = True, "description set"
    elif not is_managed(description):
        if not adopt:
            res["refused"] = True
            for line in refusal_lines(dataset, dataset_id, p, len(remote)):
                out(line)
            return res
        how = "marker appended to the existing description" if (description or "").strip() else "description set"
        mark_dataset(client, dataset_id, description)
        res["marked"] = True
    if res["marked"]:
        out(f"   marked {dataset} (id={dataset_id[:8]}) as managed: {how} ('{MANAGED_MARKER}' in its description)")
    parsed = execute(client, dataset_id, files, remote, p, out, poll_interval, timeout)
    ok = all(r["done"] for r in parsed)
    out(f"parsed {len(parsed)} document(s): " + ("all at progress 1" if ok else "NOT all at progress 1"))
    res.update(parsed=parsed, ok=ok)
    return res


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ragflow_sync",
                                 description="Sync repo docs into a RAGFlow dataset the script manages, idempotently.")
    ap.add_argument("--dataset", required=True,
                    help="dataset name: created when missing, reused when its description carries the marker (or --adopt)")
    ap.add_argument("--repo", default=default_repo(),
                    help="root the file paths are relative to (default: the repo holding this script)")
    ap.add_argument("--files", nargs="*", metavar="PATH",
                    help="files or globs under --repo (default: the repo's user-facing docs)")
    ap.add_argument("--base-url", help="RAGFlow HTTP API base (default: RAGFLOW_BASE_URL, else the container's file)")
    ap.add_argument("--api-key-file", help="a file holding the API key (default: RAGFLOW_API_KEY, else the container's file)")
    ap.add_argument("--prune", action="store_true", help="delete iag- documents that are not in the file set")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    ap.add_argument("--adopt", action="store_true",
                    help="mark an existing dataset as managed (the marker sentence is appended to its description) "
                         f"and sync; without it such a dataset is refused with exit code {REFUSED_EXIT}")
    ap.add_argument("--poll-interval", type=float, default=3.0, help="seconds between parse-status polls (default 3)")
    ap.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for parsing (default 600)")
    args = ap.parse_args(argv)
    try:
        files, missing = collect_files(args.repo, args.files)
        for pat in missing:
            print(f"missing {pat}: in the default list, not under {args.repo} - not synced")
        base_url, key = credentials(args)
        result = sync(Client(base_url, key), args.dataset, files, args.prune, args.dry_run, adopt=args.adopt,
                      poll_interval=args.poll_interval, timeout=args.timeout)
    except SyncError as e:
        print(f"ragflow_sync: {e}", file=sys.stderr)
        return 1
    if result["refused"]:
        return REFUSED_EXIT
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
