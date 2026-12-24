"""0011 proof (task #3): a volume upgraded from 0010 with PLAINTEXT
connector secrets ends up fully sealed, the pass is idempotent, and the
migration refuses to run without a usable key.

    uv run python scripts/_check_0011.py

Prints one PASS/FAIL line per check and exits non-zero on any FAIL.
"""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.core import vault  # noqa: E402

PLAINS = {1: "bind-pw-one", 2: "bind:pw:two", 3: "pw with spaces ", 4: "", 5: "enc:v9:foreign-envelope"}

FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILURES.append(name)


def _secrets(db_path: str) -> dict[int, str]:
    con = sqlite3.connect(db_path)
    try:
        return dict(con.execute("SELECT id, connector_secret FROM data_sources").fetchall())
    finally:
        con.close()


def _run(cmd: str, db_url: str, key_env: dict[str, str]) -> None:
    # alembic/env.py takes the URL from Settings(), i.e. IAG_DATABASE_URL.
    env = {"IAG_ENV": "production", "IAG_SECRET_KEY": "x" * 40,
           "IAG_DATABASE_URL": db_url.replace("sqlite://", "sqlite+aiosqlite://"), **key_env}
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        cfg = Config(str(BACKEND / "alembic.ini"))
        getattr(command, cmd)(cfg, "head" if cmd == "upgrade" else "0010")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    key = vault.generate_key()
    with tempfile.TemporaryDirectory() as tmp:
        db = str(Path(tmp) / "proof.db")
        url = f"sqlite:///{db}"

        # 1. A 0010 volume with plaintext secrets (the state a real
        #    deployment is in before this release). Building it to head
        #    needs a key (0011 refuses without one - see check 4).
        _run("upgrade", url, {vault.ENV_KEY: key})
        con = sqlite3.connect(db)
        con.execute("DELETE FROM data_sources")
        for sid, secret in PLAINS.items():
            con.execute(
                "INSERT INTO data_sources (id, name, source_type, is_active, connector_config, connector_secret, "
                "created_at, updated_at) VALUES (?, ?, 'LDAP', 1, '{}', ?, datetime('now'), datetime('now'))",
                (sid, f"s{sid}", secret))
        con.commit()
        con.close()
        _run("downgrade", url, {})  # back to 0010, data kept
        before = _secrets(db)
        check("0010 volume holds plaintext", before == PLAINS, f"{len(before)} rows")

        # 2. upgrade head seals every non-empty plaintext row.
        _run("upgrade", url, {vault.ENV_KEY: key})
        after = _secrets(db)
        sealed_ok = all(after[s].startswith(vault.PREFIX) for s in (1, 2, 3))
        opens_ok = all(vault.open(after[s], key) == PLAINS[s] for s in (1, 2, 3))
        check("plaintext rows are sealed", sealed_ok)
        check("sealed rows open back to the original", opens_ok)
        check("empty stays empty (never sealed)", after[4] == "")
        check("foreign envelope (enc:v9) left untouched, not double-wrapped", after[5] == "enc:v9:foreign-envelope")
        check("no plaintext left in the column", not any(v in ("bind-pw-one", "bind:pw:two") for v in after.values()))

        # 3. Re-running the pass changes nothing (idempotent, byte-for-byte).
        _run("downgrade", url, {})
        _run("upgrade", url, {vault.ENV_KEY: key})
        check("re-run is byte-for-byte idempotent", _secrets(db) == after)

        # 4. Without a key the migration refuses (fail closed), rows untouched.
        _run("downgrade", url, {})
        con = sqlite3.connect(db)
        con.execute("UPDATE data_sources SET connector_secret = 'late-plaintext' WHERE id = 2")
        con.commit()
        con.close()
        try:
            _run("upgrade", url, {})
            refused = False
        except Exception as exc:  # RuntimeError from validate_key
            refused = "IAG_CONNECTOR_KEY" in str(exc)
        check("refuses to run without a key", refused)
        check("refused run left the rows untouched", _secrets(db)[2] == "late-plaintext")

    print(f"\n{'ALL PASS' if not FAILURES else 'FAILED: ' + ', '.join(FAILURES)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
