"""End-to-end UI walkthrough: 27 checks across 16 acts in a real Chromium, like a person.

Drives the admin interface the way a user does - clicks, per-key typing,
hover, a screenshot after every step - against a stack with a FRESH database
(the first act signs in as the bootstrap admin; later acts create identities
and users with employee ids E-UI-0xx). Every act records PASS/FAIL with the
error text; the run exits non-zero if any act failed and writes result.json.

    # a fresh local stack (see docs/admin-guide.md section 8.4) or the dev one
    python scripts/gen_env.py && docker compose up -d --build
    pip install -r scripts/e2e/requirements.txt
    playwright install chromium
    python scripts/e2e/ui_walkthrough.py

Environment: IAG_BASE_URL (default http://localhost:8090), IAG_ADMIN_PASSWORD
(default: IAG_BOOTSTRAP_ADMIN_PASSWORD from the repo's .env), IAG_SHOTS_DIR
(default shots/ui-walkthrough, relative to the current directory).
"""
import json
import os
import random
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("IAG_BASE_URL", "http://localhost:8090").rstrip("/")
OUT = Path(os.environ.get("IAG_SHOTS_DIR", "shots/ui-walkthrough"))
OUT.mkdir(parents=True, exist_ok=True)
for _old in OUT.glob("*.png"):
    _old.unlink()

password = os.environ.get("IAG_ADMIN_PASSWORD", "")
if not password:
    _env = Path(__file__).resolve().parents[2] / ".env"
    if _env.exists():
        for line in _env.read_text().splitlines():
            if line.startswith("IAG_BOOTSTRAP_ADMIN_PASSWORD="):
                password = line.split("=", 1)[1].strip().strip('"')
if not password:
    sys.exit("no admin password: set IAG_ADMIN_PASSWORD or IAG_BOOTSTRAP_ADMIN_PASSWORD in .env")

results = []
console_errors: list[str] = []
failed_api: list[str] = []
shot_n = 0


def record(name, ok, detail=""):
    results.append({"step": name, "ok": bool(ok), "detail": str(detail)[:300]})
    print(("PASS " if ok else "FAIL ") + name + ("  -- " + str(detail)[:200] if detail else ""))
    if not ok:
        print("----- detail -----" + "\n" + str(detail)[:1800] + "\n----- end detail -----")


def shot(page, name):
    global shot_n
    shot_n += 1
    page.screenshot(path=str(OUT / f"{shot_n:02d}-{name}.png"))


def close_modals(page):
    if page.locator(".modal").count() and page.locator(".modal").first.is_visible():
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)


def type_like(locator, text, delay=55):
    locator.click()
    locator.press_sequentially(text, delay=delay)


def pause(page, lo=250, hi=600):
    page.wait_for_timeout(random.randint(lo, hi))


def login(page, username, pw):
    page.goto(BASE, wait_until="networkidle")
    type_like(page.get_by_label("Username"), username)
    type_like(page.get_by_label("Password"), pw, delay=35)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_load_state("networkidle")


def attach_listeners(page):
    page.on("console", lambda m: console_errors.append(f"{m.type}: {m.text}") if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append(f"pageerror: {e}"))
    page.on("response", lambda r: failed_api.append(f"{r.status} {r.request.method} {r.url}")
            if r.status >= 400 and "/api/" in r.url else None)


def fill_identity_form(modal, *, emp, username, first, last, email, dept, title=""):
    type_like(modal.get_by_label("Employee ID *"), emp)
    type_like(modal.get_by_label("Username (login name)"), username)
    type_like(modal.get_by_label("First name"), first)
    type_like(modal.get_by_label("Last name"), last)
    type_like(modal.get_by_label("Email", exact=True), email)
    type_like(modal.get_by_label("Department"), dept)
    if title:
        type_like(modal.get_by_label("Job title"), title)


def row_for(page, text):
    return page.locator(".dt-table tbody tr", has_text=text)


def add_user_new_person(page, *, emp, username, first, last, email, dept, role=None):
    """Users > Add user > New person; returns the revealed temp password."""
    page.get_by_role("button", name="Add user").click()
    modal = page.locator(".modal")
    expect(modal).to_be_visible()
    modal.get_by_label("Person").select_option("new")
    expect(modal.get_by_label("Employee ID *")).to_be_visible()
    type_like(modal.get_by_label("Employee ID *"), emp)
    type_like(modal.get_by_label("Username / login name *"), username)
    type_like(modal.get_by_label("First name"), first)
    type_like(modal.get_by_label("Last name"), last)
    type_like(modal.get_by_label("E-mail"), email)
    type_like(modal.get_by_label("Department"), dept)
    if role:
        modal.get_by_label("Role").select_option(role)
    pw = modal.get_by_label("Initial password (min 8)").input_value()
    modal.get_by_role("button", name="Create user").click()
    reveal = page.locator(".modal", has_text="Copy the password now")
    expect(reveal).to_be_visible()
    shown = reveal.locator(".key-box").inner_text().strip()
    reveal.get_by_role("button", name="Done").click()
    expect(page.locator(".modal")).not_to_be_visible()
    page.wait_for_load_state("networkidle")
    return pw, shown


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, slow_mo=110)
    admin = browser.new_context(viewport={"width": 1440, "height": 900}, locale="en-US")
    page = admin.new_page()
    attach_listeners(page)

    # ---------------------------------------------------------------- Act 1: admin login
    try:
        login(page, "admin", password)
        expect(page.get_by_role("link", name="Identities")).to_be_visible()
        record("A1 admin login lands in the shell", True, page.url)
        shot(page, "admin-home")
    except Exception as e:  # noqa: BLE001
        record("A1 admin login lands in the shell", False, e)
        shot(page, "admin-home-FAIL")

    # ---------------------------------------------------------------- Act 1b: the header fits a 1280 viewport
    # The check that would have caught the nav overflow (#14): with every link on one line the
    # page was 169px wider than a 1280 viewport on Windows fonts (about 160px on Linux) and
    # Logout was clipped. Every role's nav is measured here through the admin's 13 links.
    narrow = None
    try:
        narrow = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US")
        npage = narrow.new_page()
        login(npage, "admin", password)
        expect(npage.get_by_role("button", name="Logout")).to_be_visible()  # the shell renders after networkidle
        fits = npage.evaluate(
            """() => {
                const de = document.documentElement;
                const logout = [...document.querySelectorAll('.userbox button')]
                    .find(b => /logout/i.test(b.textContent));
                const rows = new Set([...document.querySelectorAll('.navlink')]
                    .map(a => Math.round(a.getBoundingClientRect().top)));
                return {
                    overflow: de.scrollWidth - window.innerWidth,
                    logoutRight: logout ? logout.getBoundingClientRect().right : null,
                    inner: window.innerWidth,
                    navRows: rows.size,
                };
            }"""
        )
        assert fits["overflow"] <= 0, f"page is {fits['overflow']}px wider than the viewport"
        assert fits["logoutRight"] is not None and fits["logoutRight"] <= fits["inner"], f"Logout right edge {fits['logoutRight']} is outside the {fits['inner']}px viewport"
        record("A1b header fits a 1280 viewport: no horizontal overflow, Logout fully visible", True, json.dumps(fits))
        shot(npage, "header-1280")
        narrow.close()
    except Exception as e:  # noqa: BLE001
        record("A1b header fits a 1280 viewport: no horizontal overflow, Logout fully visible", False, e)
        if narrow is not None:  # review 024 D1: new_context() may itself fail; never mask the real error
            try:
                narrow.close()
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- Act 2: Identities > Add identity (first person, no manager)
    try:
        close_modals(page)
        page.get_by_role("link", name="Identities").click()
        page.wait_for_load_state("networkidle")
        expect(page.locator(".card").get_by_role("button", name="Add identity")).to_be_visible()
        m = re.search(r"Identities \((\d+)\)", page.locator(".card").first.inner_text())
        count_before = int(m.group(1)) if m else -1
        shot(page, "identities-list")
        page.locator(".card").get_by_role("button", name="Add identity").click()
        modal = page.locator(".modal")
        expect(modal.get_by_role("heading", name="Add identity")).to_be_visible()
        expect(modal.get_by_label("Status")).not_to_be_visible()  # create is always active
        shot(page, "identities-add-modal")
        fill_identity_form(modal, emp="E-UI-001", username="ui.manager", first="Uta", last="Manager",
                           email="uta.manager@ui.test", dept="Engineering", title="Engineering Manager")
        modal.get_by_role("button", name="Add identity").hover()
        modal.get_by_role("button", name="Add identity").click()
        expect(page.locator(".ok-text")).to_have_text(re.compile("Added E-UI-001"))
        expect(modal).not_to_be_visible()
        row = row_for(page, "E-UI-001")
        expect(row).to_be_visible()
        txt = row.inner_text()
        assert "manual" in txt and "active" in txt, txt
        record("A2 Identities > Add identity (E-UI-001, Source manual, active)", True, f"count {count_before} -> +1")
        shot(page, "identities-after-add")
    except Exception as e:  # noqa: BLE001
        record("A2 Identities > Add identity", False, e)
        shot(page, "identities-add-FAIL")

    # ---------------------------------------------------------------- Act 3: second person with a manager picked from the typeahead
    try:
        close_modals(page)
        page.locator(".card").get_by_role("button", name="Add identity").click()
        modal = page.locator(".modal")
        expect(modal).to_be_visible()
        fill_identity_form(modal, emp="E-UI-002", username="ui.person", first="Uli", last="Person",
                           email="uli.person@ui.test", dept="Engineering", title="Engineer")
        mgr = modal.get_by_label("Manager")
        type_like(mgr, "ui.man", delay=90)
        expect(page.locator(".typeahead-item").first).to_be_visible()
        suggestion = page.locator(".typeahead-item").first.inner_text().replace("\n", " | ")
        shot(page, "identities-manager-typeahead")
        page.locator(".typeahead-item").first.click()
        expect(mgr).to_have_value(re.compile("E-UI-001"))
        modal.get_by_role("button", name="Add identity").click()
        expect(page.locator(".ok-text")).to_have_text(re.compile("Added E-UI-002"))
        row = row_for(page, "E-UI-002")
        expect(row).to_be_visible()
        assert "E-UI-001" in row.inner_text()
        record("A3 manager picked from typeahead (E-UI-002 -> E-UI-001)", True, f"suggestion: {suggestion}")
        shot(page, "identities-with-manager")
    except Exception as e:  # noqa: BLE001
        record("A3 manager typeahead", False, e)
        shot(page, "identities-manager-FAIL")
        try:
            page.locator(".modal .actions button", has_text="Cancel").click()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- Act 4: Edit - manager pre-selected, change department
    try:
        row_for(page, "E-UI-002").get_by_role("button", name="Edit").click()
        modal = page.locator(".modal")
        expect(modal.get_by_text(re.compile("^Edit - E-UI-002"))).to_be_visible()
        expect(modal.get_by_label("Manager")).to_have_value(re.compile("E-UI-001"))
        expect(modal.get_by_label("Status")).to_have_value("active")
        dept = modal.get_by_label("Department")
        dept.click()
        dept.fill("")
        type_like(dept, "Platform Engineering")
        shot(page, "identities-edit-modal")
        modal.get_by_role("button", name="Save").click()
        expect(page.locator(".ok-text")).to_have_text(re.compile("Saved E-UI-002"))
        expect(row_for(page, "E-UI-002")).to_contain_text("Platform Engineering")
        record("A4 Edit: manager pre-selected, department saved", True)
        shot(page, "identities-after-edit")
    except Exception as e:  # noqa: BLE001
        record("A4 Edit identity", False, e)
        shot(page, "identities-edit-FAIL")

    # ---------------------------------------------------------------- Act 5: duplicate username -> 409 inside the modal, nothing written
    try:
        close_modals(page)
        page.locator(".card").get_by_role("button", name="Add identity").click()
        modal = page.locator(".modal")
        fill_identity_form(modal, emp="E-UI-DUP", username="ui.person", first="Dupe", last="licate",
                           email="dupe@ui.test", dept="Engineering")
        modal.get_by_role("button", name="Add identity").click()
        expect(modal.locator(".error-text")).to_contain_text("already in use")
        shot(page, "identities-duplicate-409")
        modal.get_by_role("button", name="Cancel").click()
        expect(modal).not_to_be_visible()
        expect(row_for(page, "E-UI-DUP")).not_to_be_visible()
        record("A5 duplicate username -> 409 shown in modal, no row written", True)
    except Exception as e:  # noqa: BLE001
        record("A5 duplicate handling", False, e)
        shot(page, "identities-dup-FAIL")

    # ---------------------------------------------------------------- Act 6: typed-but-unpicked manager blocks saving
    try:
        close_modals(page)
        page.locator(".card").get_by_role("button", name="Add identity").click()
        modal = page.locator(".modal")
        fill_identity_form(modal, emp="E-UI-003", username="ui.third", first="Thi", last="rd",
                           email="third@ui.test", dept="Sales")
        type_like(modal.get_by_label("Manager"), "zzz-nomatch", delay=80)
        expect(modal.get_by_text("Pick a manager from the list, or clear the field.")).to_be_visible()
        expect(modal.get_by_role("button", name="Add identity")).to_be_disabled()
        shot(page, "identities-manager-unresolved")
        mgr = modal.get_by_label("Manager")
        mgr.click()
        mgr.fill("")
        expect(modal.get_by_role("button", name="Add identity")).to_be_enabled()
        modal.get_by_role("button", name="Add identity").click()
        expect(page.locator(".ok-text")).to_have_text(re.compile("Added E-UI-003"))
        record("A6 unpicked manager blocks Save; clearing it re-enables", True)
    except Exception as e:  # noqa: BLE001
        record("A6 unpicked manager guard", False, e)
        shot(page, "identities-unresolved-FAIL")

    # ---------------------------------------------------------------- Act 7: Users > Add user > New person (person + login in one step)
    temp_pw = ""
    try:
        close_modals(page)
        page.get_by_role("link", name="Users").click()
        page.wait_for_load_state("networkidle")
        page.get_by_role("button", name="Add user").click()
        modal = page.locator(".modal")
        expect(modal.get_by_text("Identity (searches username / employee_id)")).to_be_visible()
        shot(page, "users-add-existing-mode")
        modal.get_by_role("button", name="Cancel").click()
        temp_pw, shown = add_user_new_person(page, emp="E-UI-010", username="ui.newuser", first="Nova",
                                             last="Newuser", email="nova@ui.test", dept="Engineering")
        assert temp_pw == shown and len(temp_pw) >= 8, (temp_pw, shown)
        row = row_for(page, "ui.newuser")
        expect(row).to_be_visible()
        txt = row.inner_text()
        assert "reviewer" in txt and "active" in txt and "must change" in txt, txt
        record("A7 Users > New person: login created, temp password revealed once, must change", True)
        shot(page, "users-after-new-person")
    except Exception as e:  # noqa: BLE001
        record("A7 Users > New person", False, e)
        shot(page, "users-new-person-FAIL")

    # ---------------------------------------------------------------- Act 8: New person with a taken username -> 409, nothing written
    try:
        page.get_by_role("button", name="Add user").click()
        modal = page.locator(".modal")
        modal.get_by_label("Person").select_option("new")
        type_like(modal.get_by_label("Employee ID *"), "E-UI-011")
        type_like(modal.get_by_label("Username / login name *"), "ui.newuser")
        modal.get_by_role("button", name="Create user").click()
        expect(modal.locator(".error-text")).to_contain_text("already in use")
        shot(page, "users-new-person-duplicate-409")
        modal.get_by_role("button", name="Cancel").click()
        record("A8 New person with taken username -> 409 in modal", True)
    except Exception as e:  # noqa: BLE001
        record("A8 New person duplicate", False, e)
        shot(page, "users-dup-FAIL")

    # ---------------------------------------------------------------- Act 9: existing-identity picker marks people who already have a login
    try:
        close_modals(page)
        page.get_by_role("button", name="Add user").click()
        modal = page.locator(".modal")
        type_like(modal.get_by_placeholder("Type a username or employee id…"), "ui.new", delay=80)
        expect(page.locator(".typeahead-item").first).to_be_visible()
        item_txt = page.locator(".typeahead-item").first.inner_text().replace("\n", " | ")
        assert "already has a login" in item_txt, item_txt
        shot(page, "users-picker-has-login")
        page.locator(".typeahead-item").first.click()
        modal.get_by_role("button", name="Create user").click()
        expect(modal.locator(".error-text")).to_contain_text("already has a login account")
        modal.get_by_role("button", name="Cancel").click()
        record("A9 picker marks 'already has a login'; API still guards (409)", True, item_txt)
    except Exception as e:  # noqa: BLE001
        record("A9 picker has-login marker", False, e)
        shot(page, "users-picker-FAIL")

    # ---------------------------------------------------------------- Act 10: the new person signs in and is forced to change the password
    new_pw = "NovaPass!2026x"
    user_ctx = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US")
    upage = user_ctx.new_page()
    attach_listeners(upage)
    try:
        login(upage, "ui.newuser", temp_pw)
        expect(upage.get_by_text("Change your password")).to_be_visible()
        shot(upage, "newuser-forced-change")
        type_like(upage.get_by_label("Current password"), temp_pw)
        type_like(upage.get_by_label("New password (min 8 characters)"), new_pw)
        type_like(upage.get_by_label("Confirm new password"), new_pw)
        upage.get_by_role("button", name="Set new password").click()
        # A password change ends every session of the person: the
        # changing cookie is deleted, so the browser is back on Sign in. Show
        # it, then sign in again on the new password (review 015, W1).
        expect(upage.get_by_role("button", name="Sign in")).to_be_visible()
        shot(upage, "newuser-signed-out-by-change")
        login(upage, "ui.newuser", new_pw)
        expect(upage.get_by_role("link", name="Reviews")).to_be_visible()
        record("A10 forced change: lands on Sign in (sessions revoked), fresh sign-in on the new password lands in shell", True, upage.url)
        shot(upage, "newuser-after-change")
    except Exception as e:  # noqa: BLE001
        record("A10 forced password change", False, e)
        shot(upage, "newuser-change-FAIL")

    # ---------------------------------------------------------------- Act 11: deactivate the person -> login disabled + session revoked
    try:
        close_modals(page)
        page.get_by_role("link", name="Identities").click()
        page.wait_for_load_state("networkidle")
        row = row_for(page, "E-UI-010")
        row.get_by_role("button", name="Deactivate").hover()
        row.get_by_role("button", name="Deactivate").click()
        expect(page.locator(".ok-text")).to_contain_text("deactivated")
        expect(row).to_contain_text("inactive")
        shot(page, "identities-deactivated")
        record("A11a Deactivate from Identities: row stays listed as inactive", True)
    except Exception as e:  # noqa: BLE001
        record("A11a Deactivate person", False, e)
        shot(page, "identities-deactivate-FAIL")
    try:
        close_modals(page)
        page.get_by_role("link", name="Users").click()
        page.wait_for_load_state("networkidle")
        expect(row_for(page, "ui.newuser")).to_contain_text("disabled")
        shot(page, "users-login-disabled")
        record("A11b Users tab shows the login disabled", True)
    except Exception as e:  # noqa: BLE001
        record("A11b login disabled in Users", False, e)
    try:
        upage.reload(wait_until="networkidle")
        expect(upage.get_by_role("button", name="Sign in")).to_be_visible()
        shot(upage, "newuser-session-revoked")
        type_like(upage.get_by_label("Username"), "ui.newuser")
        type_like(upage.get_by_label("Password"), new_pw, delay=35)
        upage.get_by_role("button", name="Sign in").click()
        expect(upage.locator(".error-text")).to_contain_text("Account disabled")
        record("A11c live session revoked (401 -> login) and re-login refused", True)
        shot(upage, "newuser-login-refused")
    except Exception as e:  # noqa: BLE001
        record("A11c session revoked / login refused", False, e)
        shot(upage, "newuser-revoke-FAIL")

    # ---------------------------------------------------------------- Act 12: reactivate the person - login stays disabled until re-enabled in Users
    try:
        close_modals(page)
        page.get_by_role("link", name="Identities").click()
        page.wait_for_load_state("networkidle")
        row = row_for(page, "E-UI-010")
        row.get_by_role("button", name="Reactivate").click()
        expect(page.locator(".ok-text")).to_contain_text("logins stay disabled")
        expect(row).to_contain_text("active")
        page.get_by_role("link", name="Users").click()
        page.wait_for_load_state("networkidle")
        expect(row_for(page, "ui.newuser")).to_contain_text("disabled")
        shot(page, "users-after-reactivate-still-disabled")
        record("A12a Reactivate person: login stays disabled", True)
    except Exception as e:  # noqa: BLE001
        record("A12a Reactivate person", False, e)
    try:
        row_for(page, "ui.newuser").get_by_role("button", name="Reactivate").click()
        expect(row_for(page, "ui.newuser")).to_contain_text("active")
        # The cookie issued BEFORE the deactivation is still in this
        # browser's jar (A11c ended on the login page holding it). Re-enabling
        # the login must not revive it: the person signs in again
        # (session_version - the finding of the first run of this test).
        upage.goto(BASE, wait_until="networkidle")
        expect(upage.get_by_role("button", name="Sign in")).to_be_visible()
        shot(upage, "newuser-old-cookie-still-dead")
        login(upage, "ui.newuser", new_pw)
        expect(upage.get_by_role("link", name="Reviews")).to_be_visible()
        record("A12b Re-enable login: old cookie stays dead, a fresh sign-in works", True)
        shot(upage, "newuser-back-in")
    except Exception as e:  # noqa: BLE001
        record("A12b Re-enable login", False, e)

    # ---------------------------------------------------------------- Act 13: delete guards
    try:
        close_modals(page)
        page.get_by_role("link", name="Identities").click()
        page.wait_for_load_state("networkidle")
        row_for(page, "E-UI-010").get_by_role("button", name="Delete").click()
        modal = page.locator(".modal")
        expect(modal.get_by_text(re.compile("^Delete E-UI-010"))).to_be_visible()
        shot(page, "identities-delete-confirm")
        focused = page.evaluate("document.activeElement ? document.activeElement.textContent.trim() : ''")
        record("A13c delete dialog focuses Cancel (Enter cannot confirm)", focused == "Cancel", f"focused={focused!r}")
        modal.get_by_role("button", name="Delete", exact=True).click()
        expect(modal.locator(".error-text")).to_contain_text("deactivate it instead")
        expect(modal.get_by_role("button", name="Deactivate instead")).to_be_visible()
        shot(page, "identities-delete-409")
        modal.get_by_role("button", name="Cancel").click()
        expect(row_for(page, "E-UI-010")).to_be_visible()
        record("A13a Delete of a person with a login -> 409, 'Deactivate instead' offered", True)
    except Exception as e:  # noqa: BLE001
        record("A13a Delete guard", False, e)
        shot(page, "identities-delete-FAIL")
    try:
        row_for(page, "E-UI-003").get_by_role("button", name="Delete").click()
        modal = page.locator(".modal")
        modal.get_by_role("button", name="Delete", exact=True).click()
        expect(page.locator(".ok-text")).to_have_text(re.compile("Deleted E-UI-003"))
        expect(row_for(page, "E-UI-003")).not_to_be_visible()
        shot(page, "identities-deleted-plain")
        record("A13b Delete of a plain person succeeds and the row goes", True)
    except Exception as e:  # noqa: BLE001
        record("A13b Delete plain", False, e)

    # ---------------------------------------------------------------- Act 14: self-guards (admin's own row)
    try:
        # string form on purpose: Playwright's regex has_text matched 0 rows
        # here while the string form matched exactly this one
        me_row = page.locator(".dt-table tbody tr", has_text="admin").first
        expect(me_row.get_by_role("button", name="Deactivate")).to_be_disabled()
        expect(me_row.get_by_role("button", name="Delete")).to_be_disabled()
        record("A14 own identity: Deactivate/Delete disabled", True)
        shot(page, "identities-self-guards")
    except Exception as e:  # noqa: BLE001
        record("A14 self-guards", False, e)

    # ---------------------------------------------------------------- Act 15: certification_admin - Identities writable, Users hidden
    ca_pw = ""
    try:
        close_modals(page)
        page.get_by_role("link", name="Users").click()
        page.wait_for_load_state("networkidle")
        ca_pw, _ = add_user_new_person(page, emp="E-UI-020", username="ui.certadmin", first="Cia",
                                       last="Certadmin", email="cia@ui.test", dept="Compliance",
                                       role="certification_admin")
        record("A15a certification_admin created via New person (role select)", True)
        shot(page, "users-certadmin-created")
    except Exception as e:  # noqa: BLE001
        record("A15a create cert admin", False, e)
    ca_ctx = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US")
    cpage = ca_ctx.new_page()
    attach_listeners(cpage)
    try:
        login(cpage, "ui.certadmin", ca_pw)
        expect(cpage.get_by_text("Change your password")).to_be_visible()
        type_like(cpage.get_by_label("Current password"), ca_pw)
        type_like(cpage.get_by_label("New password (min 8 characters)"), "CiaPass!2026x")
        type_like(cpage.get_by_label("Confirm new password"), "CiaPass!2026x")
        cpage.get_by_role("button", name="Set new password").click()
        # As in A10: the change signs the person out; sign in again on the
        # new password and read the nav on that fresh session (review 015, W1).
        expect(cpage.get_by_role("button", name="Sign in")).to_be_visible()
        login(cpage, "ui.certadmin", "CiaPass!2026x")
        expect(cpage.get_by_role("link", name="Identities")).to_be_visible()
        expect(cpage.get_by_role("link", name="Users")).not_to_be_visible()
        cpage.get_by_role("link", name="Identities").click()
        cpage.wait_for_load_state("networkidle")
        expect(cpage.locator(".card").get_by_role("button", name="Add identity")).to_be_visible()
        shot(cpage, "certadmin-identities")
        cpage.locator(".card").get_by_role("button", name="Add identity").click()
        modal = cpage.locator(".modal")
        fill_identity_form(modal, emp="E-UI-021", username="ui.byca", first="By", last="Certadmin",
                           email="byca@ui.test", dept="Compliance")
        modal.get_by_role("button", name="Add identity").click()
        expect(cpage.locator(".ok-text")).to_have_text(re.compile("Added E-UI-021"))
        record("A15b cert admin: Users nav hidden, Identities writable", True)
        cpage.goto(BASE + "/users", wait_until="networkidle")
        expect(cpage.get_by_text("403 — Forbidden")).to_be_visible()
        shot(cpage, "certadmin-users-forbidden")
        record("A15c cert admin: direct /users -> 403 page", True)
    except Exception as e:  # noqa: BLE001
        record("A15b/c cert admin permissions", False, e)
        shot(cpage, "certadmin-FAIL")

    # ------------------------------------------------------ Act 16: Sources > Delete source
    # Seeds through the API (the admin page's context carries the session
    # cookie): a CSV source with two catalog rows, and an active SoD rule on
    # them - so the first delete answers 409 and the dialog offers the way
    # to the rules. Then the rule is deactivated through the API and the
    # delete goes through: the row leaves the list and the notice names it.
    src_name = f"E-UI-SRC-{random.randint(100, 999)}"
    try:
        close_modals(page)
        r = page.request.post(BASE + "/api/sources", data=json.dumps({"name": src_name, "source_type": "csv"}),
                               headers={"Content-Type": "application/json"})
        assert r.ok, f"create source {r.status}: {r.text()}"
        sid = r.json()["id"]
        r = page.request.post(
            BASE + f"/api/sources/{sid}/upload",
            multipart={"file": {"name": "access.csv", "mimeType": "text/csv",
                                "buffer": b"account,entitlement\nann,Admin\nbob,Audit\n"}},
        )
        assert r.ok, f"upload {r.status}: {r.text()}"
        r = page.request.get(BASE + f"/api/entitlements?source_id={sid}&page_size=10")
        assert r.ok, f"entitlements {r.status}: {r.text()}"
        ents = r.json()["items"]
        assert len(ents) == 2, f"expected 2 catalog rows, got {ents}"
        r = page.request.post(BASE + "/api/sod/rules",
                              data=json.dumps({"name": f"{src_name} rule",
                                               "entitlement_a_id": ents[0]["id"],
                                               "entitlement_b_id": ents[1]["id"]}),
                              headers={"Content-Type": "application/json"})
        assert r.ok, f"rule {r.status}: {r.text()}"
        rule_id = r.json()["id"]

        page.get_by_role("link", name="Sources").click()
        page.wait_for_load_state("networkidle")
        row_for(page, src_name).get_by_role("button", name="Delete").click()
        modal = page.locator(".modal")
        expect(modal.get_by_text(re.compile(f"^Delete {src_name}"))).to_be_visible()
        expect(modal.get_by_text(re.compile(r"2 accounts and 2 entitlements"))).to_be_visible()
        shot(page, "sources-delete-confirm")
        focused = page.evaluate("document.activeElement ? document.activeElement.textContent.trim() : ''")
        record("A16a delete dialog: counts (2 accounts, 2 entitlements), Cancel focused", focused == "Cancel", f"focused={focused!r}")
        modal.get_by_role("button", name="Delete", exact=True).click()
        expect(modal.locator(".error-text")).to_contain_text("active SoD rule")
        expect(modal.locator(".error-text")).to_contain_text(f"{src_name} rule")
        expect(modal.get_by_role("button", name="Go to SoD Rules")).to_be_visible()
        shot(page, "sources-delete-409")
        record("A16b Delete with an active rule -> 409 names the rule, 'Go to SoD Rules' offered", True)
        modal.get_by_role("button", name="Go to SoD Rules").click()
        page.wait_for_load_state("networkidle")
        expect(page).to_have_url(re.compile(r"/sod$"))
        expect(page.get_by_role("button", name="Create rule")).to_be_visible()
        record("A16c 'Go to SoD Rules' lands on the rules page", True)
        r = page.request.put(BASE + f"/api/sod/rules/{rule_id}",
                             data=json.dumps({"name": f"{src_name} rule",
                                              "entitlement_a_id": ents[0]["id"],
                                              "entitlement_b_id": ents[1]["id"],
                                              "severity": "high", "is_active": False}),
                             headers={"Content-Type": "application/json"})
        assert r.ok, f"deactivate rule {r.status}: {r.text()}"
        page.get_by_role("link", name="Sources").click()
        page.wait_for_load_state("networkidle")
        row_for(page, src_name).get_by_role("button", name="Delete").click()
        modal = page.locator(".modal")
        modal.get_by_role("button", name="Delete", exact=True).click()
        expect(page.locator(".ok-text")).to_have_text(re.compile(f"Deleted {src_name}"))
        expect(row_for(page, src_name)).to_have_count(0)
        shot(page, "sources-deleted")
        record("A16d rule deactivated -> Delete 200: notice names the source, row gone", True)
    except Exception as e:  # noqa: BLE001
        record("A16 Sources delete", False, e)
        shot(page, "sources-delete-FAIL")

    browser.close()

summary = {
    "base": BASE,
    "passed": sum(1 for r in results if r["ok"]),
    "failed": sum(1 for r in results if not r["ok"]),
    "steps": results,
    "console_errors": console_errors,
    "failed_api_calls": failed_api,
    "screenshots": shot_n,
}
(OUT / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
print(json.dumps({k: summary[k] for k in ("passed", "failed", "screenshots")}))
print("console errors:", len(console_errors))
print("failed api calls:", len(failed_api), "(expected 409/401/403 from the guard acts)")
print(f"report: {OUT / 'result.json'}")
sys.exit(1 if summary["failed"] else 0)
