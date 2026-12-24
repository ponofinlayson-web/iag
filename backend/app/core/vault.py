"""Connector secrets at rest: sealed with Fernet under IAG_CONNECTOR_KEY.

Stored shape: ``enc:v1:<fernet token>``. The prefix outside the token makes
three states distinguishable without touching the key: sealed (ours), a
value from before migration 0011 (no prefix), and an envelope this build
does not know (``enc:v9:``). Reads never fall back to plaintext: a row the
migration has not converted is refused with the fix in the message, so
"did the migration run?" stays observable.

Fernet over AES-GCM: no nonce bookkeeping (a reused 96-bit nonce under GCM
silently breaks confidentiality; Fernet's random 128-bit IV + HMAC has no
such failure mode), one exception type for a wrong key. The key is the
44-char url-safe base64 form Fernet requires; raw 32 bytes are rejected.
"""
from __future__ import annotations

import base64
import functools
import os
import secrets

from cryptography.fernet import Fernet, InvalidToken

PREFIX = "enc:v1:"
ENV_KEY = "IAG_CONNECTOR_KEY"
# Test secret for a test secret: fixed so a database written by one test
# run can be read by the next (the suite builds a fresh DB per test anyway).
# Exactly 32 bytes before base64 - the one length Fernet accepts (a 33-byte
# literal is rejected at the first seal; validate_key checks it at boot).
TEST_KEY = base64.urlsafe_b64encode(b"IAG-test-connector-key-32-bytes!").decode()
GENERATE_HINT = (
    f'generate one with: python -c "import secrets,base64; '
    "print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())\""
)


class ConnectorKeyError(RuntimeError):
    """A sealed value cannot be read with the configured key."""


def generate_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def validate_key(key: str, *, env: str) -> str:
    """The key the process will use, or RuntimeError. Test env: the fixed
    key (deterministic, and nothing in it is secret), still checked for
    well-formedness so a bad constant fails at boot, not at the first
    seal. Any other env: the key must be present and well-formed.
    Development is NOT given an ephemeral key the way IAG_SECRET_KEY is -
    that key only has to outlive one process, this one has to outlive
    every restart or every stored connector secret becomes unreadable."""
    if env == "test":
        key = TEST_KEY
    elif not key:
        raise RuntimeError(f"{ENV_KEY} is required in env '{env}'. {GENERATE_HINT}")
    try:
        Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise RuntimeError(f"{ENV_KEY} must be a 44-character url-safe base64 key. {GENERATE_HINT}")
    return key


def _fernet(key: str) -> Fernet:
    # Cached by key string: workers build a fresh Settings() per run and
    # call this per row; one Fernet object per key is all that is needed.
    return _fernet_cached(key)


@functools.lru_cache(maxsize=8)
def _fernet_cached(key: str) -> Fernet:
    return Fernet(key.encode("ascii"))


def key_for(settings) -> str:
    """The usable key for a Settings instance (validated at boot or built
    on the fly by a worker) - the single place that maps settings to key."""
    return validate_key(settings.connector_key, env=settings.env)


def seal(plaintext: str, key: str) -> str:
    if not plaintext:
        return plaintext
    return PREFIX + _fernet(key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def open(stored: str | None, key: str) -> str:
    """Plaintext for a sealed value. Empty stays empty (DELETE /connector).

    Raises ValueError for a value that is not ours to decrypt (prefix,
    version, malformed) and ConnectorKeyError when the key does not match
    or the row is damaged. No message carries any part of the stored
    value: on the not-sealed branch it is a real password in plaintext.
    """
    if not stored:
        return stored or ""
    head, _, rest = stored.partition(":")
    if head != "enc":
        raise ValueError(
            "connector secret is not encrypted (no 'enc:' prefix): run "
            "`alembic upgrade head` (migration 0011) before starting this version"
        )
    version, _, token = rest.partition(":")
    if version != "v1":
        raise ValueError(
            "connector secret envelope enc:" + (version[:4] or "?") + " is not "
            "supported by this build; upgrade the app, or run "
            "`python -m app.core.vault decrypt-all` with the key that wrote it"
        )
    try:
        # One real check, Fernet's own: a token is url-safe base64 and at
        # least one byte. Anything else is a malformed row (ValueError,
        # design 006 5.1), not a key problem - Fernet would report
        # InvalidToken for both, and the two need different remedies.
        if not base64.b64decode(token.encode("ascii"), altchars=b"-_", validate=True):
            raise ValueError("empty token")
    except (ValueError, UnicodeEncodeError):
        raise ValueError("connector secret envelope is malformed")
    try:
        return _fernet(key).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise ConnectorKeyError(
            f"stored connector secret cannot be read with {ENV_KEY} "
            "(wrong or rotated key, or a damaged row); re-enter the connector's "
            "bind password under Sources -> connector"
        )
    except (UnicodeDecodeError, UnicodeEncodeError):
        raise ValueError("connector secret envelope is malformed")


def _keys_from_env(*, old: str = ENV_KEY + "_OLD", new: str = ENV_KEY + "_NEW") -> tuple[str, str]:
    """Keys for the maintenance helpers come from the environment, never
    from argv (argv lands in shell history and process listings)."""
    a, b = os.environ.get(old, ""), os.environ.get(new, "")
    for name, val in ((old, a), (new, b)):
        if not val:
            raise SystemExit(f"{name} is not set")
        try:
            Fernet(val.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            raise SystemExit(f"{name} is not a 44-character url-safe base64 key")
    return a, b


def _key_from_env(name: str = ENV_KEY) -> str:
    """One key from the environment, validated the same way as the pair
    above - so a typo is reported once, by name, instead of as one
    ConnectorKeyError per row."""
    val = os.environ.get(name, "")
    if not val:
        raise SystemExit(f"{name} is not set")
    try:
        Fernet(val.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise SystemExit(f"{name} is not a 44-character url-safe base64 key")
    return val


def _secret_rows_query():
    from sqlalchemy import select

    from app.models.source import DataSource

    return (
        select(DataSource.id, DataSource.connector_secret)
        .where(DataSource.connector_secret.is_not(None))
        .where(DataSource.connector_secret != "")
        .order_by(DataSource.id)
    )


async def rotate(session_factory, *, old: str, new: str) -> dict:
    """Re-seal every sealed row from `old` to `new` in one transaction.

    Run it with the app stopped (one writer rule, REQUIREMENTS 5 item 1):
    a replica that saves a connector meanwhile writes under the old key
    and the next reader refuses it. A row that fails under the old key is
    reported by id and left untouched; the summary never says "all
    rotated" unless it did. Prints ids only, never a value.
    """
    from sqlalchemy import update

    from app.models.source import DataSource

    summary = {"rotated": 0, "untouched": []}
    async with session_factory() as session:
        rows = (await session.execute(_secret_rows_query())).all()
        for row_id, stored in rows:
            try:
                plaintext = open(stored, old)
            except (ConnectorKeyError, ValueError) as exc:
                summary["untouched"].append({"id": row_id, "reason": type(exc).__name__})
                continue
            await session.execute(
                update(DataSource).where(DataSource.id == row_id)
                .values(connector_secret=seal(plaintext, new))
            )
            summary["rotated"] += 1
        await session.commit()
    return summary


async def decrypt_all(session_factory, *, key: str) -> dict:
    """Write every sealed row back as plaintext (a true downgrade).

    Run it with the app stopped, before ``alembic downgrade 0010``. Rows
    that fail under `key` are reported by id and left sealed; rows that
    are not sealed at all are reported too, not overwritten. Prints ids
    only, never a value.
    """
    from sqlalchemy import update

    from app.models.source import DataSource

    summary = {"decrypted": 0, "left_sealed": [], "not_sealed": []}
    async with session_factory() as session:
        rows = (await session.execute(_secret_rows_query())).all()
        for row_id, stored in rows:
            if not stored.startswith(PREFIX):
                summary["not_sealed"].append(row_id)
                continue
            try:
                plaintext = open(stored, key)
            except (ConnectorKeyError, ValueError) as exc:
                summary["left_sealed"].append({"id": row_id, "reason": type(exc).__name__})
                continue
            await session.execute(
                update(DataSource).where(DataSource.id == row_id)
                .values(connector_secret=plaintext)
            )
            summary["decrypted"] += 1
        await session.commit()
    return summary


def _main(argv: list[str] | None = None) -> int:
    """``python -m app.core.vault rotate|decrypt-all|generate-key`` - stop
    the app first for the first two."""
    import argparse
    import asyncio
    import json

    from app.db import SessionLocal

    ap = argparse.ArgumentParser(prog="python -m app.core.vault",
                                 description="Connector-secret maintenance. Stop the app first (one writer rule).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("rotate", help="re-seal every row under IAG_CONNECTOR_KEY_NEW")
    sub.add_parser("decrypt-all", help="write every row back as plaintext (true downgrade)")
    sub.add_parser("generate-key", help="print a new key (writes nothing)")
    args = ap.parse_args(argv)

    if args.cmd == "generate-key":
        print(generate_key())
        return 0

    if args.cmd == "rotate":
        old, new = _keys_from_env()
        result = asyncio.run(rotate(SessionLocal, old=old, new=new))
    else:
        result = asyncio.run(decrypt_all(SessionLocal, key=_key_from_env()))
    print(json.dumps(result, sort_keys=True))
    return 0 if not any(
        v for k, v in result.items() if k in ("untouched", "left_sealed", "not_sealed")
    ) else 1


if __name__ == "__main__":  # pragma: no cover - exercised by scripts/_check_0011.py
    raise SystemExit(_main())
