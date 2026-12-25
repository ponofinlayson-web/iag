"""Repo tests for scripts/docs-forge/ragflow_sync.py: stdlib unittest, no network, no RAGFlow.

A fake client with the same request() face as Client stands in for the server, so the plan
(skip / replace / add / prune / dry-run) and the managed-dataset guard (no write to a dataset
whose description lacks the marker, --adopt, the mark after a create) are checked against what
the sync would SEND, not against a live dataset. The import follows test_proof.py (sys.path from
the file's own directory), so the tests run from any cwd:
    python -m unittest discover -s scripts/docs-forge/tests
"""
import contextlib
import hashlib
import io
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ragflow_sync as rs  # noqa: E402

GUIDE = b"# IAG admin guide\n\nSign in, then open Sources.\n"
MANAGED = rs.MANAGED_SENTENCE  # the description the script writes at creation; it carries rs.MANAGED_MARKER


def info(path: str, data: bytes) -> dict:
    """The collect_files row for one file (the same three keys, the same sha)."""
    return {"path": path, "sha256": rs.sha256_hex(data), "data": data}


class FakeClient:
    """The server in memory: every call recorded as (method, path, body-or-None), the datasets
    as {id: {"name", "docs": {id: doc}}}. Replies follow the API's shapes (a list for datasets,
    {docs: [...]} for documents), so the sync code paths are the real ones."""

    def __init__(self, ingestion: bool = False):
        self.calls = []
        self.datasets = {}
        self._n = 0
        self.ingestion = ingestion  # answer like RAGFlow 1.1.0: run=None, ingestion_status set
        self.fail_put = False  # answer the dataset PUT like a refused update

    def _next(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def seed(self, name: str, *docs: dict, description: str | None = None) -> str:
        """A dataset that already exists, holding `docs`; no description = not managed."""
        did = self._next("ds")
        self.datasets[did] = {"name": name, "docs": {}, "description": description}
        for d in docs:
            self.datasets[did]["docs"][d["id"]] = d
        return did

    def doc(self, name: str, sha: str | None = None) -> dict:
        """A parsed document; sha None = uploaded by hand, no meta_fields."""
        return {"id": self._next("id-"), "name": name, "meta_fields": {"sha256": sha} if sha else {},
                "progress": 1.0, "run": "DONE", "chunk_count": 7, "progress_msg": ""}

    @property
    def writes(self) -> list:
        return [c for c in self.calls if c[0] != "GET"]

    def docs_of(self, dataset: str) -> dict:
        """{name: doc} of the dataset called `dataset`."""
        ds = next(d for d in self.datasets.values() if d["name"] == dataset)
        return {doc["name"]: doc for doc in ds["docs"].values()}

    def request(self, method, path, body=None, upload=None):
        self.calls.append((method, path, body))
        parts = path.split("?", 1)[0].strip("/").split("/")  # api v1 datasets {id} documents {doc}
        if method == "GET" and parts == ["api", "v1", "datasets"]:
            return {"code": 0, "data": [{"id": i, "name": d["name"], "description": d["description"]}
                                        for i, d in self.datasets.items()]}
        if method == "POST" and parts == ["api", "v1", "datasets"]:
            assert "description" not in body  # the create endpoint refuses that field ("Extra inputs are not permitted")
            did = self._next("ds")
            self.datasets[did] = {"name": body["name"], "docs": {}, "description": None}
            return {"code": 0, "data": {"id": did, "name": body["name"]}}
        if method == "PUT" and len(parts) == 4:  # the update endpoint: the description that marks the dataset
            if self.fail_put:
                return {"code": 102, "message": "update refused (fake)"}
            assert set(body) == {"description"}, body
            self.datasets[parts[3]]["description"] = body["description"]
            return {"code": 0, "data": True}
        ds = self.datasets[parts[3]]
        if method == "GET" and parts[4] == "documents":
            rows = list(ds["docs"].values())
            if self.ingestion:
                names = {"DONE": "COMPLETED", "FAIL": "FAILED", "CANCEL": "STOPPED"}
                rows = [dict(d, run=None, ingestion_status=names.get(d["run"], "RUNNING")) for d in rows]
            return {"code": 0, "data": {"docs": rows, "total": len(rows)}}
        if method == "DELETE" and parts[4] == "documents":
            for i in body["ids"]:
                ds["docs"].pop(i, None)
            return {"code": 0}
        if method == "POST" and parts[4] == "documents":  # upload: (filename, bytes) -> one multipart "file" part
            # the same encoder the real client uses, decoded back: the format is under test too
            body = rs.multipart(upload[0], upload[1], "fakeboundary")
            head, rest = body.split(b"\r\n\r\n", 1)
            assert head.startswith(b'--fakeboundary\r\nContent-Disposition: form-data; name="file"; filename="')
            assert body.endswith(b"\r\n--fakeboundary--\r\n")
            name = re.search(rb'filename="([^"]+)"', head).group(1).decode()
            data = rest[: rest.rindex(b"\r\n--")]
            assert (name, data) == tuple(upload)
            doc = {"id": self._next("id-"), "name": name, "meta_fields": {}, "progress": 0.0,
                   "run": "UNSTART", "chunk_count": 0, "progress_msg": "", "size": len(data)}
            ds["docs"][doc["id"]] = doc
            return {"code": 0, "data": [dict(doc)]}
        if method == "PATCH" and parts[4] == "documents":
            ds["docs"][parts[5]]["meta_fields"] = dict(body["meta_fields"])
            return {"code": 0}
        if method == "POST" and parts[4] == "chunks":
            for i in body["document_ids"]:
                ds["docs"][i].update(run="DONE", progress=1.0, chunk_count=7)
            return {"code": 0}
        raise AssertionError(f"unexpected call {method} {path}")


class NameAndSha(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ragflow-sync-")

    def _write(self, rel: str, data: bytes) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_path_becomes_a_flat_iag_name(self):
        self.assertEqual(rs.doc_name("docs/admin-guide.md"), "iag-docs-admin-guide.md")
        self.assertEqual(rs.doc_name("README.md"), "iag-README.md")
        self.assertEqual(rs.doc_name(r"SPECS\feature-6-scim-provisioning-enforcement.md"),
                         "iag-SPECS-feature-6-scim-provisioning-enforcement.md")

    def test_collect_files_resolves_the_default_list_and_reports_a_missing_entry(self):
        self._write("README.md", b"# IAG\n")
        self._write("docs/admin-guide.md", GUIDE)
        self._write("SPECS/b.md", b"# b\n")
        self._write("SPECS/a.md", b"# a\n")
        files, missing = rs.collect_files(self.tmp)
        self.assertEqual(sorted(files), ["iag-README.md", "iag-SPECS-a.md", "iag-SPECS-b.md",
                                         "iag-docs-admin-guide.md"])
        self.assertEqual(files["iag-SPECS-a.md"]["path"], "SPECS/a.md")
        self.assertEqual(files["iag-docs-admin-guide.md"]["sha256"], hashlib.sha256(GUIDE).hexdigest())
        self.assertIn("docs/TROUBLESHOOTING.md", missing)

    def test_crlf_and_lf_checkouts_give_the_same_sha256(self):
        self._write("docs/a.md", b"# A\n\r\ntext\r\n")
        self._write("docs/b.md", b"# A\n\ntext\n")
        files, _ = rs.collect_files(self.tmp, ["docs/a.md", "docs/b.md"])
        self.assertEqual(files["iag-docs-a.md"]["sha256"], files["iag-docs-b.md"]["sha256"])
        self.assertEqual(files["iag-docs-a.md"]["data"], b"# A\n\ntext\n")

    def test_an_explicit_file_that_does_not_exist_is_refused(self):
        with self.assertRaises(rs.SyncError):
            rs.collect_files(self.tmp, ["nope.md"])

    def test_an_explicit_file_outside_the_repo_is_refused(self):
        repo = os.path.join(self.tmp, "repo")
        self._write("repo/docs/guide.md", GUIDE)
        outside = self._write("other/x.md", b"# x\n")
        for pat in ("../other/x.md", outside):  # relative and absolute: both land in the iag- namespace
            with self.subTest(pat=pat), self.assertRaises(rs.SyncError) as caught:
                rs.collect_files(repo, [pat])
            self.assertIn("not under", str(caught.exception))
        files, _ = rs.collect_files(repo, ["./docs/guide.md"])
        self.assertEqual(list(files), ["iag-docs-guide.md"])


class PlanAgainstFake(unittest.TestCase):
    def setUp(self):
        self.fake = FakeClient()
        self.readme = info("README.md", b"# IAG\n")
        self.guide = info("docs/admin-guide.md", GUIDE)
        self.files = {"iag-README.md": self.readme, "iag-docs-admin-guide.md": self.guide}
        silenced = contextlib.redirect_stdout(io.StringIO())  # the sync's plan lines stay out of the test output
        silenced.__enter__()
        self.addCleanup(silenced.__exit__, None, None, None)

    def test_new_dataset_upload_carries_sha256_and_source_path_then_parses(self):
        res = rs.sync(self.fake, "iag-support", self.files)
        self.assertTrue(res["created"] and res["ok"])
        doc = self.fake.docs_of("iag-support")["iag-docs-admin-guide.md"]
        self.assertEqual(doc["meta_fields"], {"sha256": self.guide["sha256"], "source_path": "docs/admin-guide.md"})
        self.assertEqual(doc["run"], "DONE")
        self.assertEqual(self.fake.calls[0][0], "GET")  # look for the dataset before creating it
        patches = [i for i, (m, _, _) in enumerate(self.fake.calls) if m == "PATCH"]
        self.assertEqual(len(patches), 2)  # one meta_fields write per upload
        parse = next(i for i, (m, p, _) in enumerate(self.fake.calls) if p.endswith("/chunks"))
        self.assertGreater(parse, max(patches))  # meta_fields are set before the parse starts
        self.assertEqual(self.fake.calls[parse][2]["document_ids"],
                         [d["id"] for d in self.fake.docs_of("iag-support").values()])
        self.assertIn(rs.MANAGED_MARKER, self.fake.datasets[res["dataset_id"]]["description"])

    def test_second_run_skips_every_file_and_writes_nothing(self):
        rs.sync(self.fake, "iag-support", self.files)
        self.fake.calls.clear()
        res = rs.sync(self.fake, "iag-support", self.files)
        self.assertEqual(sorted(res["plan"]["skip"]), ["iag-README.md", "iag-docs-admin-guide.md"])
        self.assertEqual(res["plan"]["add"] + res["plan"]["replace"], [])
        self.assertEqual(self.fake.writes, [])  # no document write, and no repeated description PUT
        self.assertFalse(res["refused"])
        self.assertEqual(len(self.fake.docs_of("iag-support")), 2)

    def test_a_1_1_server_is_read_through_ingestion_status(self):
        """The first live run: 1.1.0 answers run=None and ingestion_status=COMPLETED, and the sync
        reported every parsed document NOT DONE. Found 2026-12-25 against iag-support."""
        self.assertEqual(rs.status_of({"ingestion_status": "COMPLETED", "run": None}), "DONE")
        self.assertEqual(rs.status_of({"ingestion_status": "FAILED", "run": None}), "FAIL")
        self.assertEqual(rs.status_of({"ingestion_status": "STOPPED", "run": None}), "CANCEL")
        self.assertEqual(rs.status_of({"ingestion_status": "RUNNING", "run": None}), None)
        self.assertEqual(rs.status_of({"run": "DONE", "ingestion_status": None}), "DONE")
        fake = FakeClient(ingestion=True)
        res = rs.sync(fake, "iag-support", self.files, poll_interval=0, out=lambda _: None)
        self.assertTrue(res["ok"])
        self.assertEqual([r["status"] for r in res["parsed"]], ["DONE", "DONE"])

    def test_a_changed_file_is_deleted_uploaded_and_parsed_once(self):
        rs.sync(self.fake, "iag-support", self.files)
        old_id = self.fake.docs_of("iag-support")["iag-README.md"]["id"]
        self.fake.calls.clear()
        changed = dict(self.files)
        changed["iag-README.md"] = info("README.md", b"# IAG - second edition\n")
        res = rs.sync(self.fake, "iag-support", changed)
        self.assertEqual(res["plan"]["replace"], ["iag-README.md"])
        self.assertIn(("DELETE", f"/api/v1/datasets/{res['dataset_id']}/documents", {"ids": [old_id]}), self.fake.calls)
        docs = self.fake.docs_of("iag-support")
        self.assertEqual(sorted(docs), ["iag-README.md", "iag-docs-admin-guide.md"])
        self.assertNotEqual(docs["iag-README.md"]["id"], old_id)
        self.assertEqual(docs["iag-README.md"]["meta_fields"]["sha256"], changed["iag-README.md"]["sha256"])

    def test_a_document_uploaded_by_hand_has_no_sha_and_is_replaced(self):
        self.fake.seed("iag-support", self.fake.doc("iag-README.md"), self.fake.doc("iag-docs-admin-guide.md", self.guide["sha256"]),
                       description=MANAGED)
        res = rs.sync(self.fake, "iag-support", self.files)
        self.assertEqual(res["plan"]["replace"], ["iag-README.md"])
        self.assertEqual(res["plan"]["skip"], ["iag-docs-admin-guide.md"])

    def test_prune_is_protected_without_the_flag(self):
        old = self.fake.doc("iag-OLD.md")
        self.fake.seed("iag-support", self.fake.doc("iag-README.md", self.readme["sha256"]), old, description=MANAGED)
        res = rs.sync(self.fake, "iag-support", {"iag-README.md": self.readme})
        self.assertFalse(res["refused"])  # a managed dataset: the protection under test is --prune's, not the marker's
        self.assertEqual(res["plan"]["prune"], [])
        self.assertEqual(res["plan"]["keep"], [("iag-OLD.md", "in the iag- namespace, but --prune was not given")])
        self.assertEqual(self.fake.writes, [])
        self.assertIn(old["id"], self.fake.docs_of("iag-support")["iag-OLD.md"]["id"])

    def test_prune_with_the_flag_deletes_iag_names_only(self):
        old, foreign = self.fake.doc("iag-OLD.md"), self.fake.doc("notes.md")
        did = self.fake.seed("iag-support", self.fake.doc("iag-README.md", self.readme["sha256"]), old, foreign,
                             description=MANAGED)
        res = rs.sync(self.fake, "iag-support", {"iag-README.md": self.readme}, prune=True)
        self.assertEqual(res["plan"]["prune"], ["iag-OLD.md"])
        self.assertEqual(res["plan"]["keep"], [("notes.md", "outside the iag- namespace")])
        self.assertEqual(self.fake.writes, [("DELETE", f"/api/v1/datasets/{did}/documents", {"ids": [old["id"]]})])
        self.assertEqual(sorted(self.fake.docs_of("iag-support")), ["iag-README.md", "notes.md"])

    def test_dry_run_prints_the_plan_and_writes_nothing(self):
        stale = self.fake.doc("iag-README.md", "stale")
        old, foreign = self.fake.doc("iag-OLD.md"), self.fake.doc("notes.md")
        did = self.fake.seed("iag-support", stale, old, foreign)
        lines = []
        res = rs.sync(self.fake, "iag-support", self.files, prune=True, dry_run=True, out=lines.append)
        self.assertEqual((len(res["plan"]["replace"]), len(res["plan"]["add"]), len(res["plan"]["prune"]), len(res["plan"]["keep"])), (1, 1, 1, 1))
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(res["dataset_id"], did)
        before = {d["id"]: d for d in self.fake.docs_of("iag-support").values()}
        self.assertEqual(sorted(before), sorted([stale["id"], old["id"], foreign["id"]]))
        self.assertIn("dry run", " ".join(lines))
        self.assertTrue(any("--adopt" in ln for ln in lines))  # the dataset is not managed: a real run would be refused
        self.assertTrue(any("iag-docs-admin-guide.md  <- docs/admin-guide.md" in ln for ln in lines))

    def test_dry_run_on_a_missing_dataset_creates_nothing(self):
        res = rs.sync(self.fake, "iag-support", self.files, dry_run=True, out=lambda _: None)
        self.assertIsNone(res["dataset_id"])
        self.assertEqual(self.fake.datasets, {})
        self.assertEqual(len(res["plan"]["add"]), 2)


class ManagedDataset(unittest.TestCase):
    """Only a dataset whose description carries the marker receives writes. The name check alone
    protects nothing inside a dataset someone else filled: a hand-kept dataset whose documents
    happen to be named iag-* would be replaced or pruned like our own."""

    def setUp(self):
        self.fake = FakeClient()
        self.readme = info("README.md", b"# IAG\n")
        self.guide = info("docs/admin-guide.md", GUIDE)
        self.files = {"iag-README.md": self.readme, "iag-docs-admin-guide.md": self.guide}
        self.lines = []
        silenced = contextlib.redirect_stdout(io.StringIO())  # the sync's plan lines stay out of the test output
        silenced.__enter__()
        self.addCleanup(silenced.__exit__, None, None, None)

    def seed_unmanaged(self, *docs: dict) -> str:
        return self.fake.seed("iag-support", *docs)  # no description at all

    def puts(self) -> list:
        return [c for c in self.fake.calls if c[0] == "PUT"]

    def uploads(self) -> list:
        return [c for c in self.fake.calls if c[0] == "POST" and c[1].endswith("/documents")]

    def test_an_unmanaged_dataset_with_a_replace_plan_is_refused(self):
        did = self.seed_unmanaged(self.fake.doc("iag-README.md", "stale"), self.fake.doc("iag-docs-admin-guide.md", self.guide["sha256"]))
        res = rs.sync(self.fake, "iag-support", self.files, out=self.lines.append)
        self.assertTrue(res["refused"] and not res["marked"])
        self.assertEqual((res["plan"]["add"], res["plan"]["replace"]), ([], ["iag-README.md"]))
        self.assertEqual(self.fake.writes, [])  # not one call that could change anything, the description PUT included
        self.assertEqual(len(self.fake.docs_of("iag-support")), 2)
        text = "\n".join(self.lines)
        self.assertIn(f"refused: dataset iag-support (id={did[:8]}) is not managed", text)
        self.assertIn("a real run would have written: add 0, replace 1, prune 0 of its 2 documents", text)
        self.assertIn(f"'{rs.MANAGED_MARKER}'", text)
        self.assertIn("--adopt", text)

    def test_the_refusal_is_exit_code_2_through_main(self):
        tmp = tempfile.mkdtemp(prefix="ragflow-sync-")
        with open(os.path.join(tmp, "README.md"), "wb") as fh:
            fh.write(b"# IAG\n")
        self.seed_unmanaged(self.fake.doc("iag-README.md", "stale"))
        out = io.StringIO()
        with mock.patch.object(rs, "Client", lambda base_url, key: self.fake), \
                mock.patch.object(rs, "credentials", lambda args: ("http://fake", "k3y")), \
                contextlib.redirect_stdout(out):
            rc = rs.main(["--dataset", "iag-support", "--repo", tmp, "--files", "README.md"])
        self.assertEqual(rc, 2)
        self.assertEqual(self.fake.writes, [])
        self.assertIn("replace 1, prune 0 of its 1 documents", out.getvalue())
        self.assertNotIn("k3y", out.getvalue())

    def test_an_unmanaged_dataset_with_a_prune_plan_is_refused(self):
        old = self.fake.doc("iag-01-current-state.md")
        did = self.seed_unmanaged(self.fake.doc("iag-README.md", self.readme["sha256"]), old)
        res = rs.sync(self.fake, "iag-support", {"iag-README.md": self.readme}, prune=True, out=self.lines.append)
        self.assertTrue(res["refused"])
        self.assertEqual(res["plan"]["prune"], ["iag-01-current-state.md"])
        self.assertEqual(self.fake.writes, [])
        self.assertIn(old["id"], self.fake.datasets[did]["docs"])  # still there
        self.assertIn("a real run would have written: add 0, replace 0, prune 1 of its 2 documents", "\n".join(self.lines))

    def test_an_unmanaged_dataset_with_nothing_to_write_is_refused_too(self):
        self.seed_unmanaged(self.fake.doc("iag-README.md", self.readme["sha256"]))
        res = rs.sync(self.fake, "iag-support", {"iag-README.md": self.readme}, out=self.lines.append)
        self.assertTrue(res["refused"])
        self.assertEqual(self.fake.writes, [])
        self.assertIn("a real run would have written: nothing to write today", "\n".join(self.lines))

    def test_adopt_appends_the_marker_to_a_written_description_then_syncs(self):
        old = self.fake.doc("iag-README.md", "stale")
        did = self.fake.seed("iag-support", old, description="Owner's notes: hand-written runbooks.")
        res = rs.sync(self.fake, "iag-support", self.files, adopt=True, out=self.lines.append)
        self.assertFalse(res["refused"])
        self.assertTrue(res["marked"] and res["ok"])
        self.assertEqual(self.puts(), [("PUT", f"/api/v1/datasets/{did}",
                                        {"description": "Owner's notes: hand-written runbooks. " + MANAGED})])
        self.assertEqual(res["plan"]["replace"], ["iag-README.md"])  # and the sync went on
        self.assertNotEqual(self.fake.docs_of("iag-support")["iag-README.md"]["id"], old["id"])
        self.assertTrue(any(ln.startswith("   marked iag-support") and "appended" in ln for ln in self.lines))

    def test_adopt_marks_a_dataset_nobody_described(self):
        did = self.seed_unmanaged(self.fake.doc("iag-README.md", self.readme["sha256"]))
        res = rs.sync(self.fake, "iag-support", self.files, adopt=True, out=self.lines.append)
        self.assertEqual(self.puts(), [("PUT", f"/api/v1/datasets/{did}", {"description": MANAGED})])
        self.assertEqual(res["plan"]["add"], ["iag-docs-admin-guide.md"])
        self.assertEqual(len(self.uploads()), 1)

    def test_a_created_dataset_is_marked_before_its_first_upload(self):
        res = rs.sync(self.fake, "iag-support", self.files, out=lambda _: None)
        self.assertTrue(res["created"] and res["marked"] and res["ok"])
        methods = [(m, p) for m, p, _ in self.fake.calls]
        create = methods.index(("POST", "/api/v1/datasets"))
        put = methods.index(("PUT", f"/api/v1/datasets/{res['dataset_id']}"))
        upload = next(i for i, (m, p) in enumerate(methods) if m == "POST" and p.endswith("/documents"))
        self.assertLess(create, put)
        self.assertLess(put, upload)
        self.assertEqual(self.fake.calls[put][2], {"description": MANAGED})
        self.assertIn(rs.MANAGED_MARKER + ":", MANAGED)

    def test_a_create_whose_description_put_fails_uploads_nothing(self):
        self.fake.fail_put = True
        with self.assertRaises(rs.SyncError) as ctx:
            rs.sync(self.fake, "iag-support", self.files, out=lambda _: None)
        self.assertIn("created but not marked, so no document was uploaded", str(ctx.exception))
        self.assertIn("--adopt", str(ctx.exception))
        did = next(iter(self.fake.datasets))
        self.assertEqual(self.puts(), [("PUT", f"/api/v1/datasets/{did}", {"description": MANAGED})])
        self.assertEqual([m for m, _, _ in self.fake.writes], ["POST", "PUT"])  # the create, the refused mark - and nothing else
        self.assertEqual(self.uploads(), [])
        self.assertEqual(self.fake.datasets[did]["docs"], {})

    def test_a_managed_dataset_gets_no_description_put(self):
        old = self.fake.doc("iag-README.md", "stale")
        self.fake.seed("iag-support", old, self.fake.doc("iag-docs-admin-guide.md", self.guide["sha256"]),
                       description="Runbooks etc. " + MANAGED)
        res = rs.sync(self.fake, "iag-support", self.files, out=self.lines.append)
        self.assertFalse(res["refused"] or res["marked"])
        self.assertEqual(self.puts(), [])
        self.assertEqual(res["plan"]["replace"], ["iag-README.md"])
        self.assertNotEqual(self.fake.docs_of("iag-support")["iag-README.md"]["id"], old["id"])

    def test_adopt_on_a_managed_dataset_repeats_no_put(self):
        self.fake.seed("iag-support", self.fake.doc("iag-README.md", self.readme["sha256"]), description=MANAGED)
        res = rs.sync(self.fake, "iag-support", {"iag-README.md": self.readme}, adopt=True, out=lambda _: None)
        self.assertFalse(res["marked"])
        self.assertEqual(self.fake.writes, [])

    def test_a_dry_run_on_an_unmanaged_dataset_marks_nothing_and_writes_nothing(self):
        did = self.seed_unmanaged(self.fake.doc("iag-README.md", "stale"), self.fake.doc("iag-OLD.md"))
        res = rs.sync(self.fake, "iag-support", {"iag-README.md": self.readme}, prune=True, dry_run=True, out=self.lines.append)
        self.assertFalse(res["refused"] and res["marked"])
        self.assertEqual((len(res["plan"]["replace"]), len(res["plan"]["prune"])), (1, 1))
        self.assertEqual(self.fake.writes, [])
        self.assertIsNone(self.fake.datasets[did]["description"])
        text = "\n".join(self.lines)
        self.assertIn("dry run: nothing written and nothing marked", text)
        self.assertIn("without --adopt", text)

    def test_a_dry_run_with_adopt_marks_nothing_either(self):
        did = self.seed_unmanaged(self.fake.doc("iag-README.md", "stale"))
        res = rs.sync(self.fake, "iag-support", {"iag-README.md": self.readme}, adopt=True, dry_run=True,
                      out=self.lines.append)
        self.assertFalse(res["marked"] and res["refused"])
        self.assertEqual(self.fake.writes, [])
        self.assertIsNone(self.fake.datasets[did]["description"])
        self.assertIn("a real run would first mark this dataset", "\n".join(self.lines))

    def test_a_missing_or_null_description_is_not_managed(self):
        self.assertFalse(rs.is_managed(None))
        self.assertFalse(rs.is_managed({}.get("description")))  # the key is absent
        self.assertFalse(rs.is_managed("the owner's notes"))
        self.assertTrue(rs.is_managed("the owner's notes " + MANAGED))
        self.assertEqual(rs.description_after_mark(None), MANAGED)
        self.assertEqual(rs.description_after_mark("   "), MANAGED)
        self.assertEqual(rs.description_after_mark("notes\n"), "notes\n " + MANAGED)  # a human's text verbatim
        self.assertIsNone(rs.description_after_mark("notes " + MANAGED))


class Transport(unittest.TestCase):
    """Client.request against a replaced urlopen: the credential and retry rules."""

    def test_auth_failure_reports_the_code_and_nothing_from_the_reply(self):
        def refuse(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"message":"echo-of-the-key"}'))
        with mock.patch.object(rs.urllib.request, "urlopen", refuse):
            with self.assertRaises(rs.SyncError) as ctx:
                rs.Client("http://x", "k3y-never-printed").request("GET", "/api/v1/datasets")
        msg = str(ctx.exception)
        self.assertIn("401", msg)
        self.assertNotIn("k3y", msg)
        self.assertNotIn("echo", msg)

    def test_another_http_error_keeps_the_servers_message(self):
        def fail(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 102, "OK", {}, io.BytesIO(b'{"code":102,"message":"no such dataset"}'))
        with mock.patch.object(rs.urllib.request, "urlopen", fail):
            with self.assertRaises(rs.SyncError) as ctx:
                rs.Client("http://x", "k").request("GET", "/api/v1/datasets/abc/documents")
        self.assertIn("HTTP 102: no such dataset", str(ctx.exception))

    def test_a_dropped_connection_is_retried(self):
        seen = []

        def flaky(req, timeout=None):
            seen.append(req.get_method())
            if len(seen) < 3:
                raise ConnectionResetError("connection reset by peer")
            return io.BytesIO(b'{"code":0,"data":[]}')
        with mock.patch.object(rs.urllib.request, "urlopen", flaky), mock.patch.object(rs.time, "sleep"):
            self.assertEqual(rs.Client("http://x", "k", retry_wait=0).request("GET", "/api/v1/datasets"),
                             {"code": 0, "data": []})
        self.assertEqual(seen, ["GET"] * 3)


if __name__ == "__main__":
    unittest.main()
