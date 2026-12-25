"""Connector-secret vault (core/vault.py): envelope, read rule, key tiers,
maintenance helpers. Design 006 sections 2.3-2.7; brief 007 checks C2-C3."""
import asyncio
import json

import pytest
from cryptography.fernet import Fernet

from app.core import vault
from app.core.settings import Settings
from app.models.source import DataSource, SourceType
from app.db import build_engine

KEY = vault.generate_key()
KEY2 = vault.generate_key()


# --- envelope -----------------------------------------------------------------

def test_seal_open_round_trip():
    token = vault.seal("s3cr3t-pässwörd", KEY)
    assert token.startswith("enc:v1:")
    assert "s3cr3t" not in token
    assert vault.open(token, KEY) == "s3cr3t-pässwörd"


def test_seal_is_randomised_but_opens_the_same():
    a, b = vault.seal("same", KEY), vault.seal("same", KEY)
    assert a != b and vault.open(a, KEY) == vault.open(b, KEY) == "same"


def test_empty_stays_empty():
    assert vault.seal("", KEY) == ""
    assert vault.open("", KEY) == "" and vault.open(None, KEY) == ""


def test_wrong_key_is_connector_key_error_not_plaintext():
    token = vault.seal("hunter2", KEY)
    with pytest.raises(vault.ConnectorKeyError) as ei:
        vault.open(token, KEY2)
    assert "hunter2" not in str(ei.value)
    assert vault.ENV_KEY in str(ei.value)


@pytest.mark.parametrize("stored", ["plain-secret", "pw:with:colons", "ENC:v1:x", " enc:v1:x"])
def test_unsealed_value_is_refused_with_the_migration_fix(stored):
    """A row the migration has not converted is never read as a password:
    refused, with what to do, and at most the first four characters."""
    with pytest.raises(ValueError) as ei:
        vault.open(stored, KEY)
    msg = str(ei.value)
    assert "alembic upgrade head" in msg
    assert stored[4:] not in msg  # nothing beyond the first four characters


def test_unknown_envelope_version_names_the_remedy():
    with pytest.raises(ValueError) as ei:
        vault.open("enc:v9:abcdefghijklmnop", KEY)
    msg = str(ei.value)
    assert "enc:v9" in msg and "decrypt-all" in msg
    assert "abcdefghijklmnop" not in msg


def test_malformed_token_is_a_value_error():
    # Fernet reports InvalidToken for garbage and for a wrong key alike;
    # the two must stay distinguishable because the remedies differ. A
    # token that is not base64 at all is a damaged row, not a key problem.
    for token in ("not-a-fernet-token", "abc.def", "", "tökén"):
        with pytest.raises(ValueError) as ei:
            vault.open(f"enc:v1:{token}", KEY)
        assert not isinstance(ei.value, vault.ConnectorKeyError), token


def test_well_formed_but_undecryptable_is_a_key_error():
    # Valid base64 that no key opens: indistinguishable from a wrong key,
    # and the remedy is the same - re-enter the bind password.
    with pytest.raises(vault.ConnectorKeyError):
        vault.open("enc:v1:AAAA", KEY)


def test_wrong_key_is_a_connector_key_error_with_the_remedy():
    with pytest.raises(vault.ConnectorKeyError) as ei:
        vault.open(vault.seal("bind-pw", KEY2), KEY)  # sealed under another key
    msg = str(ei.value)
    assert "wrong or rotated key" in msg and "re-enter" in msg
    assert "bind-pw" not in msg


def test_plaintext_refusal_never_leaks_a_prefix_of_the_value():
    # S1 (review 011): on the not-sealed branch the value IS the password.
    # The message reaches the 400 body and the sync run's error column, so
    # it must be the fixed template and nothing else - not "a short prefix".
    template = (
        "connector secret is not encrypted (no 'enc:' prefix): run "
        "`alembic upgrade head` (migration 0011) before starting this version"
    )
    for plain in ("s3cret-bind-pw", "ab", "x" * 64, "pw:with:colons", template):
        with pytest.raises(ValueError) as ei:
            vault.open(plain, KEY)
        assert str(ei.value) == template


# --- key tiers (brief 007 decision 2) -----------------------------------------

def test_test_env_uses_the_fixed_key_regardless_of_setting(monkeypatch):
    monkeypatch.delenv(vault.ENV_KEY, raising=False)
    assert vault.validate_key("", env="test") == vault.TEST_KEY
    assert vault.validate_key("garbage", env="test") == vault.TEST_KEY


def test_test_key_constant_is_well_formed():
    """Fernet accepts exactly 32 url-safe base64 bytes; a 33-byte literal
    would fail at the first seal instead of at boot."""
    Fernet(vault.TEST_KEY)


def test_development_refuses_a_missing_key(monkeypatch):
    monkeypatch.delenv(vault.ENV_KEY, raising=False)
    with pytest.raises(RuntimeError) as ei:
        vault.validate_key("", env="development")
    assert vault.ENV_KEY in str(ei.value) and "generate" in str(ei.value)


@pytest.mark.parametrize("env", ["development", "production", "staging"])
def test_every_tier_refuses_a_malformed_key(env):
    with pytest.raises(RuntimeError) as ei:
        vault.validate_key("not-a-key", env=env)
    assert "44-character" in str(ei.value)


def test_settings_boot_validation_goes_through_the_vault(monkeypatch):
    monkeypatch.setenv("IAG_ENV", "production")
    monkeypatch.setenv("IAG_SECRET_KEY", "x" * 40)
    monkeypatch.delenv(vault.ENV_KEY, raising=False)
    with pytest.raises(RuntimeError) as ei:
        Settings().validate_secrets()
    assert vault.ENV_KEY in str(ei.value)
    monkeypatch.setenv(vault.ENV_KEY, KEY)
    assert vault.key_for(Settings()) == KEY


# --- maintenance helpers (C3) ---------------------------------------------------

def _row(session_factory, secrets: dict[int, str]):
    async def go():
        async with session_factory() as s:
            for sid, secret in secrets.items():
                s.add(DataSource(id=sid, name=f"s{sid}", source_type=SourceType.LDAP,
                                 connector_config="{}", connector_secret=secret))
            await s.commit()
    asyncio.run(go())


def _stored(session_factory) -> dict[int, str]:
    async def go():
        async with session_factory() as s:
            rows = (await s.execute(vault._secret_rows_query())).all()
            return {r[0]: r[1] for r in rows}
    return asyncio.run(go())


@pytest.fixture()
def sessionmaker(client):
    """An `async_sessionmaker` on the per-test DB - the same shape as
    `app.db.SessionLocal`, which is what `vault._main` hands to rotate /
    decrypt_all. One engine per test; dispose is best effort."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    engine = build_engine(f"sqlite+aiosqlite:///{client.app.state.test_db_path}")
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    yield maker
    asyncio.run(engine.dispose())


def test_rotate_reseals_and_leaves_a_foreign_row_untouched(admin_client, sessionmaker):
    sealed = vault.seal("under-old", KEY)
    foreign = vault.seal("under-other", KEY2)
    _row(sessionmaker, {1: sealed, 2: foreign, 3: "legacy-plain"})
    out = asyncio.run(vault.rotate(sessionmaker, old=KEY, new=KEY2))
    assert out["rotated"] == 1
    assert [u["id"] for u in out["untouched"]] == [2, 3]
    after = _stored(sessionmaker)
    assert vault.open(after[1], KEY2) == "under-old"
    assert after[2] == foreign and after[3] == "legacy-plain"  # bytes untouched
    assert "under-other" not in json.dumps(out) and "legacy-plain" not in json.dumps(out)


def test_decrypt_all_writes_plaintext_and_reports_the_rest(admin_client, sessionmaker):
    sealed = vault.seal("down-me", KEY)
    _row(sessionmaker, {1: sealed, 2: vault.seal("other-key", KEY2), 3: "already-plain"})
    out = asyncio.run(vault.decrypt_all(sessionmaker, key=KEY))
    assert out["decrypted"] == 1
    assert [u["id"] for u in out["left_sealed"]] == [2]
    assert out["not_sealed"] == [3]
    assert _stored(sessionmaker)[1] == "down-me"
    assert "down-me" not in json.dumps(out)


def test_rotate_is_idempotent_under_the_same_key(admin_client, sessionmaker):
    _row(sessionmaker, {1: vault.seal("x", KEY)})
    asyncio.run(vault.rotate(sessionmaker, old=KEY, new=KEY))
    asyncio.run(vault.rotate(sessionmaker, old=KEY, new=KEY))
    assert vault.open(_stored(sessionmaker)[1], KEY) == "x"


def test_keys_from_env_never_from_argv(monkeypatch):
    monkeypatch.delenv(vault.ENV_KEY + "_OLD", raising=False)
    with pytest.raises(SystemExit) as ei:
        vault._keys_from_env()
    assert vault.ENV_KEY + "_OLD" in str(ei.value)
    monkeypatch.setenv(vault.ENV_KEY + "_OLD", KEY)
    monkeypatch.setenv(vault.ENV_KEY + "_NEW", "bad")
    with pytest.raises(SystemExit):
        vault._keys_from_env()


def test_generate_key_matches_fernet():
    k = vault.generate_key()
    assert len(k) == 44
    Fernet(k)
