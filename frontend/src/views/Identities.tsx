import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Identity, IdentityInput } from "../api/client";
import { useAuth } from "../auth";
import { Badge, Card, Empty, errMsg, Modal, Typeahead, type TypeaheadItem } from "../components/ui";
import { DataTable, type Column } from "../components/DataTable";

// The same set the API enforces (CertAdminUser) for identity writes.
const CAN_MANAGE = ["system_admin", "certification_admin"];

const EMPTY_FORM: IdentityInput = {
  employee_id: "",
  username: "",
  email: "",
  first_name: "",
  last_name: "",
  department: "",
  job_title: "",
  manager_employee_id: null,
  is_active: true,
};

/** PUT replaces the whole record: start from what is stored. The manager
 *  arrives already resolved as an employee_id (the key the API speaks), so
 *  no client-side join can lose it. */
function rowToInput(it: Identity): IdentityInput {
  return {
    employee_id: it.employee_id,
    username: it.username,
    email: it.email,
    first_name: it.first_name,
    last_name: it.last_name,
    department: it.department,
    job_title: it.job_title,
    manager_employee_id: it.manager_employee_id,
    is_active: it.is_active,
  };
}

/** Blank means "not set" (the CSV import rule): "" never reaches a UNIQUE column. */
function toInput(f: IdentityInput): IdentityInput {
  const s = (v: string | null | undefined) => (v ?? "").trim() || null;
  return {
    employee_id: (f.employee_id ?? "").trim(),
    username: s(f.username),
    email: s(f.email),
    first_name: s(f.first_name),
    last_name: s(f.last_name),
    department: s(f.department),
    job_title: s(f.job_title),
    manager_employee_id: s(f.manager_employee_id),
    is_active: f.is_active ?? true,
  };
}

function fullName(it: Identity): string {
  return [it.first_name, it.last_name].filter(Boolean).join(" ") || "—";
}

function toManagerItem(it: Identity): TypeaheadItem {
  const name = [it.first_name, it.last_name].filter(Boolean).join(" ");
  return {
    id: it.id,
    label: `${name || it.employee_id} (${it.employee_id})`,
    value: it.employee_id,
    sub: [it.username, it.department].filter(Boolean).join(" · "),
  };
}

export default function Identities() {
  const { me } = useAuth();
  const canManage = !!me && CAN_MANAGE.includes(me.role);
  const [rows, setRows] = useState<Identity[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // add / edit modal: "new" = create, an Identity row = edit
  const [editing, setEditing] = useState<Identity | "new" | null>(null);
  const [form, setForm] = useState<IdentityInput>(EMPTY_FORM);
  const [manager, setManager] = useState<TypeaheadItem | null>(null);
  const [managerText, setManagerText] = useState("");
  const [busy, setBusy] = useState(false);

  // delete confirmation
  const [deleteTarget, setDeleteTarget] = useState<Identity | null>(null);
  const [deleteError, setDeleteError] = useState("");
  const [deleteBusy, setDeleteBusy] = useState(false);

  const editingId = typeof editing === "object" && editing !== null ? editing.id : null;

  // Plan non-goal: server-side pagination. Fetch a large page and let the
  // DataTable filter/sort client-side; revisit when identity counts grow.
  // Inactive people are included so they can be reactivated from the same
  // screen that deactivated them (typeaheads keep the active-only default).
  function load() {
    api.identities
      .list({ page_size: 10000, include_inactive: true })
      .then((r) => {
        setRows(r.items);
        setTotal(r.total);
      })
      .catch((e) => setError(errMsg(e)));
  }

  useEffect(load, []);

  function lookupIdentities(q: string): Promise<TypeaheadItem[]> {
    return api.identities
      .list({ q, page_size: 8 })
      .then((r) => r.items.filter((i) => i.id !== editingId).map(toManagerItem));
  }

  function openAdd() {
    setError("");
    setForm(EMPTY_FORM);
    setManager(null);
    setManagerText("");
    setEditing("new");
  }

  function openEdit(it: Identity) {
    setError("");
    setForm(rowToInput(it));
    // Label the pre-selected manager with the person's name when that row
    // is loaded; the employee id alone is a fine fallback.
    const mgrRow = it.manager_id === null ? undefined : rows?.find((r) => r.id === it.manager_id);
    setManager(
      it.manager_employee_id
        ? mgrRow
          ? toManagerItem(mgrRow)
          : { id: it.manager_id ?? 0, label: it.manager_employee_id, value: it.manager_employee_id }
        : null,
    );
    setManagerText("");
    setEditing(it);
  }

  function closeEdit() {
    setEditing(null);
    setError("");
  }

  function set<K extends keyof IdentityInput>(key: K, value: IdentityInput[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  // Typed but not picked: refuse to save (an unmatched manager would be
  // rejected by the API anyway, or silently clear the stored one).
  const managerUnresolved = !!managerText.trim() && !manager;
  const canSave = !!form.employee_id.trim() && !busy && !managerUnresolved;

  function save() {
    if (!editing || !canSave) return;
    setError("");
    setBusy(true);
    const body = toInput(form);
    const req =
      typeof editing === "string"
        ? api.identities.create(body)
        : api.identities.update(editing.id, body);
    req
      .then((saved) => {
        setNotice(typeof editing === "string" ? `Added ${saved.employee_id}.` : `Saved ${saved.employee_id}.`);
        setEditing(null);
        load();
      })
      .catch((e) => setError(errMsg(e)))
      .finally(() => setBusy(false));
  }

  function toggleActive(it: Identity) {
    setError("");
    setNotice("");
    api.identities
      .update(it.id, { ...rowToInput(it), is_active: !it.is_active })
      .then(() => {
        setNotice(
          it.is_active
            ? `${it.employee_id} deactivated - their login (if any) is disabled too.`
            : `${it.employee_id} reactivated - logins stay disabled until re-enabled in Users.`,
        );
        load();
      })
      .catch((e) => setError(errMsg(e)));
  }

  function remove() {
    if (!deleteTarget) return;
    const target = deleteTarget;
    setDeleteError("");
    setDeleteBusy(true);
    api.identities
      .remove(target.id)
      .then(() => {
        setNotice(`Deleted ${target.employee_id}.`);
        setDeleteTarget(null);
        load();
      })
      .catch((e) => setDeleteError(errMsg(e)))
      .finally(() => setDeleteBusy(false));
  }

  function deactivateInstead() {
    const target = deleteTarget;
    setDeleteTarget(null);
    if (target) toggleActive(target);
  }

  const mine = (it: Identity) => !!me?.username && it.username === me.username;

  const columns: Column<Identity>[] = [
    { key: "employee_id", label: "Employee ID", pinned: true, filter: "text" },
    { key: "name", label: "Name", value: fullName, filter: "text" },
    {
      key: "username",
      label: "Username",
      value: (it) => it.username ?? "",
      filter: "text",
      render: (it) =>
        it.username ? <span className="mono">{it.username}</span> : <span className="muted">—</span>,
    },
    { key: "email", label: "Email", filter: "text" },
    { key: "department", label: "Department", filter: "select" },
    { key: "job_title", label: "Title", filter: "text" },
    {
      key: "manager",
      label: "Manager",
      value: (it) => it.manager_employee_id ?? "",
      render: (it) =>
        it.manager_employee_id ? <span>{it.manager_employee_id}</span> : <span className="muted">—</span>,
    },
    {
      key: "is_active",
      label: "Status",
      filter: "select",
      value: (it) => (it.is_active ? "active" : "inactive"),
      render: (it) =>
        it.is_active ? <Badge tone="ok">active</Badge> : <Badge tone="bad">inactive</Badge>,
    },
    {
      key: "source",
      label: "Source",
      filter: "select",
      value: (it) => it.source ?? "",
      render: (it) => (
        <Badge tone={it.source === "manual" ? "info" : "neutral"}>{it.source ?? "—"}</Badge>
      ),
    },
    {
      key: "actions",
      label: "Actions",
      sortable: false,
      render: (it) =>
        canManage ? (
          <span className="row">
            <button className="secondary" onClick={() => openEdit(it)}>
              Edit
            </button>
            <button
              className="secondary"
              disabled={mine(it)}
              title={mine(it) ? "You cannot deactivate your own identity" : undefined}
              onClick={() => toggleActive(it)}
            >
              {it.is_active ? "Deactivate" : "Reactivate"}
            </button>
            <button
              className="secondary"
              disabled={mine(it)}
              title={mine(it) ? "You cannot delete your own identity" : undefined}
              onClick={() => {
                setDeleteError("");
                setDeleteTarget(it);
              }}
            >
              Delete
            </button>
          </span>
        ) : (
          <span className="muted">—</span>
        ),
    },
  ];

  // Self-guards mirrored client-side (the API refuses too): the Status
  // select must not offer "Inactive" for the admin's own identity.
  const editingMine = typeof editing !== "string" && editing !== null && mine(editing);

  return (
    <div>
      {error && !editing && !deleteTarget && rows !== null && <p className="error-text">{error}</p>}
      {notice && <p className="ok-text">{notice}</p>}
      <Card title={`Identities (${total})`}>
        <p className="muted">
          The people directory behind every login and account. People created here are flagged{" "}
          <strong>Source: manual</strong>; people from a sync or a CSV import are listed alongside
          them. Deactivate rather than delete - a person with a login or linked accounts cannot be
          deleted.
        </p>
        <div className="row" style={{ marginBottom: 12 }}>
          {canManage && <button onClick={openAdd}>Add identity</button>}
          <span className="spacer" />
          <a href={api.identities.exportUrl()}>Export CSV</a>
        </div>
        {!rows ? (
          error ? (
            <p className="error-text">Identities could not be loaded. {error}</p>
          ) : (
            <p className="muted">Loading.</p>
          )
        ) : rows.length === 0 ? (
          <Empty>No identities yet. Add one, upload a snapshot or run a sync to populate.</Empty>
        ) : (
          <DataTable
            viewKey="identities"
            columns={columns}
            rows={rows}
            getRowKey={(it) => it.id}
            searchable
          />
        )}
      </Card>

      {editing && (
        <Modal
          title={typeof editing === "string" ? "Add identity" : `Edit - ${editing.employee_id}`}
          onClose={closeEdit}
        >
          {error && <p className="error-text">{error}</p>}
          <div className="form-grid">
            <label>
              Employee ID *
              <input
                value={form.employee_id}
                onChange={(e) => set("employee_id", e.target.value)}
                placeholder="E-0123"
                maxLength={100}
              />
            </label>
            <label>
              Username (login name)
              <input
                value={form.username ?? ""}
                onChange={(e) => set("username", e.target.value)}
                placeholder="jdoe"
                autoComplete="off"
                maxLength={100}
              />
            </label>
            <label>
              First name
              <input
                value={form.first_name ?? ""}
                onChange={(e) => set("first_name", e.target.value)}
                maxLength={100}
              />
            </label>
            <label>
              Last name
              <input
                value={form.last_name ?? ""}
                onChange={(e) => set("last_name", e.target.value)}
                maxLength={100}
              />
            </label>
            <label>
              Email
              <input
                type="email"
                value={form.email ?? ""}
                onChange={(e) => set("email", e.target.value)}
                autoComplete="off"
                maxLength={254}
              />
            </label>
            <label>
              Department
              <input
                value={form.department ?? ""}
                onChange={(e) => set("department", e.target.value)}
                maxLength={100}
              />
            </label>
            <label>
              Job title
              <input
                value={form.job_title ?? ""}
                onChange={(e) => set("job_title", e.target.value)}
                maxLength={100}
              />
            </label>
            <label>
              Manager
              <Typeahead
                key={editingId ?? "new"}
                lookup={lookupIdentities}
                initial={manager ?? undefined}
                placeholder="Search name, username or employee ID"
                onSelect={(item) => {
                  // Picking clears the typed query. A deselect (the user
                  // typed text) must LEAVE managerText alone - resetting it
                  // here from a stale closure made the unresolved-guard
                  // below unreachable (found by the browser test).
                  if (item) setManagerText("");
                  setManager(item);
                  set("manager_employee_id", item?.value ?? null);
                }}
                onTextChange={setManagerText}
              />
              {managerUnresolved && (
                <span className="error-text">
                  Pick a manager from the list, or clear the field.
                </span>
              )}
            </label>
            {typeof editing !== "string" && (
              <label>
                Status
                <select
                  value={form.is_active ? "active" : "inactive"}
                  onChange={(e) => set("is_active", e.target.value === "active")}
                >
                  <option value="active">Active</option>
                  <option value="inactive" disabled={editingMine}>
                    Inactive{editingMine ? " - not for your own identity" : ""}
                  </option>
                </select>
              </label>
            )}
          </div>
          <p className="muted">
            Username and email must be unique. Created here = Source: manual; CSV import upserts by
            employee ID.
            {typeof editing !== "string" && editing.is_active && !form.is_active
              ? " Deactivating also disables this person's login; reactivating does not restore it."
              : ""}
          </p>
          <div className="actions">
            <button disabled={!canSave} onClick={save}>
              {busy ? "Saving…" : typeof editing === "string" ? "Add identity" : "Save"}
            </button>
            <button className="secondary" onClick={closeEdit}>
              Cancel
            </button>
          </div>
        </Modal>
      )}

      {deleteTarget && (
        <Modal
          title={`Delete ${deleteTarget.employee_id}?`}
          onClose={() => setDeleteTarget(null)}
          initialFocus="last"
        >
          <p>
            Permanently removes <strong>{fullName(deleteTarget)}</strong> ({deleteTarget.employee_id}).
            Only a person with no login and no linked accounts can be deleted - otherwise deactivate
            instead, so the audit trail keeps its references.
          </p>
          {deleteError && <p className="error-text">{deleteError}</p>}
          <div className="actions">
            <button disabled={deleteBusy} onClick={remove}>
              {deleteBusy ? "Deleting…" : "Delete"}
            </button>
            {/deactivate it instead/i.test(deleteError) && (
              <button className="secondary" onClick={deactivateInstead}>
                Deactivate instead
              </button>
            )}
            <button className="secondary" onClick={() => setDeleteTarget(null)}>
              Cancel
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
