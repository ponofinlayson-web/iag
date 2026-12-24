"""S4 guard: within one function, no query may read a row that `db.add()`
queued and nothing flushed - in textual order, on sessions named db/session
(two limits; see "Two limits" below).

The project runs every session with `autoflush=False` (app/db.py). Under
that flag an object added with `session.add()` is invisible to SELECTs until
`flush()` or `commit()` runs, so a function that adds a row and then queries
for it in the same transaction reads the state from BEFORE its own write:
a duplicate check that never sees the duplicate, a chain head that skips the
entry just appended, a count that is one short. The 2b audit (brief 053)
walked every add site in `app/` by hand and found no such site; this test
turns that one-time audit into a guard that runs with the suite.

Audit record (2026-12-24, main 9ad5c44) - 21 add sites in 12 files, each
read, none queries a pending row before flushing:
  app/core/risk.py, users.py (via routers/users.py), campaigns.py, sources.py,
  sod.py, identities.py, remediation*.py, apikeys.py, bootstrap.py,
  audit_service.py, sync_worker.py, scim.py
  - users.py / scim.py: add -> `_flush_or_409` -> `append_audit` -> commit. No query follows the add
    at all, so the site is safe by structure, not only by the helper (removing `_flush_or_409` there
    does not create the hazard - it removes the 409 race fallback, which the SCIM tests guard).
  - campaigns.py `start_campaign`: add -> flush -> `append_audit`. The explicit flush is redundant for
    S4 (`append_audit` flushes first) and is kept: it makes `c.id` available for the audit row.
  - sync_worker.py / sources.py: add -> the next query is on a different table or comes after flush.
  - audit_service.py `append_audit`: flushes FIRST, then the head lookup - the lookup is of rows OTHER
    transactions committed, never a pending one.
  - risk.py: add -> `append_audit` (which flushes) -> no query on the row.

The checker is order-sensitive within a function body: a query that follows an add with no
flush/commit/rollback between them is a violation. Calls to helper functions are treated as opaque: a
helper whose name says it flushes (`_flush_or_409`, `append_audit`, `flush`) clears the pending state,
because the audit established that it does.

Two limits, so nobody reads the guard as more than it is. (a) The order is TEXTUAL inside one
function: a loop whose body SELECTs before its add (SELECT -> add -> flush, the upload_csv shape)
is seen only through that flush - remove the flush and the guard stays green. No such loop exists
today (the five loops with an add were read: remediation_trigger.py:128, sync_worker.py:96,
risk.py:61, campaigns.py:116, campaigns.py:297 - none queries inside the loop body). (b) A session
is recognised by its NAME (db, session, async_session, tx); a session under another name is not
checked at all - `test_every_session_parameter_is_named_for_the_guard` pins the convention so a
new name fails loudly instead of escaping the guard.

Red proof in the real tree (2026-12-24): a SELECT for the row planted directly after `db.add(u)` in
`routers/users.py create_user` -> the guard fails with
`app/routers/users.py:151 in create_user(): query after add at line 150 (add) with no flush`; reverted
-> green. Two other plants did NOT trip it, correctly: removing the flush in `campaigns.start_campaign`
or the helper in `users.create_user` leaves no query after the add (the next call is `append_audit`, which
flushes) - safe by structure.

Allowlist: EMPTY. The audit head lookup needs no entry - it flushes before it queries, which is exactly
what the checker demands. Add an entry only with a one-line reason, and only when the ordering cannot be
changed.
"""
from __future__ import annotations

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"

#: (file, function) -> reason. Empty on purpose: see the module docstring.
ALLOWLIST: dict[tuple[str, str], str] = {}

_SESSION_NAMES = {"db", "session", "async_session", "tx"}
_FLUSHING_HELPERS = {"flush", "commit", "rollback", "flush_objects", "_flush_or_409", "append_audit"}
_QUERY_METHODS = {"execute", "scalars", "scalar", "scalar_one", "scalar_one_or_none", "stream"}


def _attr_chain(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _call_name(node: ast.AST) -> tuple[str, str]:
    """('method', receiver) for a Call, e.g. ('add', 'db') or ('execute', 'db')."""
    if not isinstance(node, ast.Call):
        return "", ""
    chain = _attr_chain(node.func)
    if "." in chain:
        recv, _, method = chain.rpartition(".")
        return method, recv
    return chain, ""


def _is_add(node: ast.AST) -> bool:
    method, recv = _call_name(node)
    return method in {"add", "add_all"} and recv in _SESSION_NAMES


def _is_query(node: ast.AST) -> bool:
    method, recv = _call_name(node)
    if recv not in _SESSION_NAMES or method not in _QUERY_METHODS:
        return False
    # `.execute(...)`: a query only when the argument is a select()/text()/
    # an update()/delete() that returns rows; treat every execute as a read -
    # the checker is conservative, and a write-after-add that is NOT flushed
    # is the same hazard (the UPDATE cannot see the pending row).
    return True


def _is_flush(node: ast.AST) -> bool:
    method, recv = _call_name(node)
    if recv in _SESSION_NAMES and method in {"flush", "commit", "rollback"}:
        return True
    # A helper whose contract is "flushes", as a BARE call only: a receiver
    # here would be an object's method (file.flush(), response.flush()), which
    # says nothing about the session.
    return recv == "" and method in _FLUSHING_HELPERS


def _calls_in_source_order(fn: ast.AST) -> list[ast.Call]:
    """Every Call in `fn`, innermost-nested functions excluded, by line.

    `ast.walk` is breadth-first, which visits an `if` branch's query before an
    add that precedes it in the source; the checker reasons about order, so it
    must see the order the interpreter sees.
    """
    nested = [
        n for n in ast.walk(fn)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and n is not fn
    ]

    def inside_nested(node: ast.AST) -> bool:
        parent = getattr(node, "_parent", None)
        while parent is not None and parent is not fn:
            if parent in nested:
                return True
            parent = getattr(parent, "_parent", None)
        return False

    for parent in ast.walk(fn):
        for child in ast.iter_child_nodes(parent):
            child._parent = parent
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and not inside_nested(n)]
    return sorted(calls, key=lambda n: (n.lineno, n.col_offset))


def _violations_in(source: str, rel: str) -> list[str]:
    found: list[str] = []
    tree = ast.parse(source)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        pending: tuple[int, str] | None = None
        for node in _calls_in_source_order(fn):
            if pending and _is_query(node):
                key = (rel, fn.name)
                if key not in ALLOWLIST:
                    found.append(
                        f"{rel}:{node.lineno} in {fn.name}(): query after "
                        f"add at line {pending[0]} ({pending[1]}) with no flush"
                    )
                pending = None
            elif _is_add(node):
                pending = (node.lineno, _call_name(node)[0])
            elif _is_flush(node):
                pending = None
    return found


def _app_sources() -> list[tuple[str, str]]:
    return sorted((str(p.relative_to(APP_DIR.parent)), p.read_text(encoding="utf-8")) for p in APP_DIR.rglob("*.py"))


def test_no_query_reads_a_pending_row():
    """The real tree: every add site in app/ flushes before its next query."""
    violations = [v for rel, src in _app_sources() for v in _violations_in(src, rel)]
    assert not violations, "\n".join(violations)


def test_checker_detects_the_pattern():
    """Positive example: add -> select -> flush must be flagged (the guard
    proves it can see the hazard it guards against)."""
    bad = '''
async def create_user(db, name):
    db.add(User(name=name))
    existing = (await db.execute(select(User).where(User.name == name))).scalar_one_or_none()
    await db.flush()
    return existing
'''
    assert _violations_in(bad, "bad.py") == [
        "bad.py:4 in create_user(): query after add at line 3 (add) with no flush"
    ]


def test_checker_accepts_flush_before_query():
    """Negative example: add -> flush -> select is the audited pattern."""
    good = '''
async def create_user(db, name):
    db.add(User(name=name))
    await db.flush()
    existing = (await db.execute(select(User).where(User.name == name))).scalar_one_or_none()
    return existing
'''
    assert _violations_in(good, "good.py") == []


def test_checker_accepts_the_flushing_helper():
    """`_flush_or_409` and `append_audit` flush by contract; the audit read them."""
    good = '''
async def create_user(db, name):
    db.add(User(name=name))
    await _flush_or_409(db)
    existing = (await db.execute(select(User).where(User.name == name))).scalar_one_or_none()
    return existing
'''
    assert _violations_in(good, "good.py") == []


def test_an_objects_flush_method_is_not_a_session_flush():
    """N2: `response.flush()` clears nothing - only the session's own flush or a
    bare flushing helper does."""
    bad = '''
async def handler(db, response):
    db.add(User(name=name))
    await response.flush()
    existing = (await db.execute(select(User).where(User.name == name))).scalar_one_or_none()
    return existing
'''
    assert len(_violations_in(bad, "bad.py")) == 1


def test_allowlist_suppresses_a_named_site_with_a_reason():
    """N3: the suppression branch is exercised on an entry-shaped example (the
    real ALLOWLIST is empty; a copy stands in)."""
    bad = '''
async def create_user(db, name):
    db.add(User(name=name))
    existing = (await db.execute(select(User).where(User.name == name))).scalar_one_or_none()
    return existing
'''
    import test_s4_autoflush_guard as mod
    saved = dict(mod.ALLOWLIST)
    try:
        mod.ALLOWLIST[("bad.py", "create_user")] = "audited: the query reads another table"
        assert _violations_in(bad, "bad.py") == []
    finally:
        mod.ALLOWLIST.clear()
        mod.ALLOWLIST.update(saved)
    assert len(_violations_in(bad, "bad.py")) == 1


def test_every_session_parameter_is_named_for_the_guard():
    """N1(b): the checker recognises a session by name (db/session/...); a new
    name would escape it. Pin the convention so that fails loudly, here."""
    offenders = []
    for rel, src in _app_sources():
        for fn in ast.walk(ast.parse(src)):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs:
                ann = ast.unparse(a.annotation) if a.annotation else ""
                if ann in ("AsyncSession", "DbSession") and a.arg not in _SESSION_NAMES:
                    offenders.append(f"{rel}:{fn.name}({a.arg}: {ann})")
    assert not offenders, "a session under a name the guard does not know: " + "; ".join(offenders)


def test_checker_ignores_python_sets_and_other_receivers():
    """`seen.add(x)` on a set is not a session add; `conn.execute` is not db."""
    good = '''
async def sync(db, rows):
    seen = set()
    for row in rows:
        seen.add(row.id)
        account_ids.add(row.id)
    await db.execute(select(Account))
'''
    assert _violations_in(good, "good.py") == []


def test_allowlist_entries_are_well_formed():
    """Every entry names a function that exists and carries a reason."""
    sources = dict(_app_sources())
    for (rel, fn), reason in ALLOWLIST.items():
        assert reason.strip(), f"{rel}:{fn} has no reason"
        assert rel in sources and f"def {fn}(" in sources[rel], f"{rel}:{fn} not found"
