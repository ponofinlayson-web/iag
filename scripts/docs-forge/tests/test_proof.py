"""Repo tests for scripts/docs-forge: stdlib unittest, no stack, no browser.

The test imports proof.py the way forge.py does (sys.path from the file's own directory), so
the tests run from any cwd: python -m unittest discover -s scripts/docs-forge/tests
"""
import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import proof  # noqa: E402


def _tiny_sha1_png(tag: bytes) -> bytes:
    """The bytes proof.py needs: anything whose sha1 is stable. Not a real PNG - proof.py
    hashes the file, it does not decode it (the extension is what makes it a shot)."""
    return b"\x89PNG\r\n\x1a\n" + tag


class _Shots:
    """A temporary shots dir with `n` shots and a matching manifest."""

    def __init__(self, n: int = 2):
        self.dir = tempfile.mkdtemp(prefix="proof-shots-")
        self.manifest = os.path.join(self.dir, "manifest.json")
        self.shots = []
        for i in range(n):
            fn = f"{i:02d}-shot.png"
            data = _tiny_sha1_png(f"shot-{i}".encode())
            with open(os.path.join(self.dir, fn), "wb") as fh:
                fh.write(data)
            self.shots.append({"file": fn, "sha1": hashlib.sha1(data).hexdigest()[:12]})
        self.write_manifest(ok=True)

    def write_manifest(self, ok: bool = True, shots: list | None = None):
        with open(self.manifest, "w", encoding="utf-8", newline="") as fh:
            json.dump({"ok": ok, "shots": self.shots if shots is None else shots}, fh)

    def add_png(self, fn: str) -> None:
        with open(os.path.join(self.dir, fn), "wb") as fh:
            fh.write(_tiny_sha1_png(b"rogue"))


class ProofLineEndings(unittest.TestCase):
    """The proof must not depend on the checkout's core.autocrlf (.gitattributes: `* text=auto`).
    Found by the capture of efc44a7: the Windows checkout hashed the CRLF fixture."""

    def setUp(self):
        self.shots = _Shots()
        self.fixture_dir = tempfile.mkdtemp(prefix="proof-fixture-")

    def _fixture(self, name: str, data: bytes) -> str:
        path = os.path.join(self.fixture_dir, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_crlf_and_lf_fixture_give_the_same_proof(self):
        body = b'{\n  "version": 1,\n  "identities": [{"employee_id": "E-X-1"}]\n}\n'
        lf = self._fixture("lf.json", body)
        crlf = self._fixture("crlf.json", body.replace(b"\n", b"\r\n"))
        a = proof.compute_proof(self.shots.dir, lf)
        b = proof.compute_proof(self.shots.dir, crlf)
        self.assertEqual(a["proof"], b["proof"])
        self.assertEqual(a["fixture_sha256"], b["fixture_sha256"])

    def test_the_lf_bytes_are_the_hashed_bytes(self):
        body = b'{\n  "version": 1\n}\n'
        res = proof.compute_proof(self.shots.dir, self._fixture("f.json", body))
        self.assertEqual(res["fixture_sha256"], hashlib.sha256(body).hexdigest()[:12])

    def test_a_fixture_without_line_endings_is_hashed_as_is(self):
        body = b'{"v": 1}'
        res = proof.compute_proof(self.shots.dir, self._fixture("none.json", body))
        self.assertEqual(res["fixture_sha256"], hashlib.sha256(body).hexdigest()[:12])

    def test_a_changed_fixture_still_changes_the_proof(self):
        a = proof.compute_proof(self.shots.dir, self._fixture("a.json", b'{"v": 1}'))
        b = proof.compute_proof(self.shots.dir, self._fixture("b.json", b'{"v": 2}'))
        self.assertNotEqual(a["proof"], b["proof"])


class ComputeProof(unittest.TestCase):
    def setUp(self):
        self.shots = _Shots()

    def test_shape_and_determinism(self):
        a = proof.compute_proof(self.shots.dir, None)
        b = proof.compute_proof(self.shots.dir, None)
        self.assertEqual(a, b)
        self.assertEqual(set(a), {"proof", "shots", "fixture_sha256"})
        self.assertEqual(a["shots"], 2)
        self.assertIsNone(a["fixture_sha256"])
        self.assertEqual(len(a["proof"]), 12)

    def test_order_of_manifest_shots_does_not_matter(self):
        self.shots.write_manifest(shots=list(reversed(self.shots.shots)))
        self.assertEqual(proof.compute_proof(self.shots.dir, None)["proof"],
                         proof.compute_proof(self.shots.dir, None)["proof"])

    def test_manifest_ok_false_is_refused(self):
        self.shots.write_manifest(ok=False)
        with self.assertRaises(proof.ProofError):
            proof.compute_proof(self.shots.dir, None)

    def test_edited_png_is_refused(self):
        path = os.path.join(self.shots.dir, self.shots.shots[0]["file"])
        with open(path, "ab") as fh:
            fh.write(b"hand edit")
        with self.assertRaises(proof.ProofError):
            proof.compute_proof(self.shots.dir, None)

    def test_rogue_png_is_refused(self):
        self.shots.add_png("99-rogue.png")
        with self.assertRaises(proof.ProofError):
            proof.compute_proof(self.shots.dir, None)

    def test_manifest_shot_missing_on_disk_is_refused(self):
        os.remove(os.path.join(self.shots.dir, self.shots.shots[1]["file"]))
        with self.assertRaises(proof.ProofError):
            proof.compute_proof(self.shots.dir, None)

    def test_missing_manifest_is_refused(self):
        os.remove(self.shots.manifest)
        with self.assertRaises(proof.ProofError):
            proof.compute_proof(self.shots.dir, None)


if __name__ == "__main__":
    unittest.main()
