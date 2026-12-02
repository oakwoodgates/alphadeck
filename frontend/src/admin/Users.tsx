import { useState, type FormEvent } from "react";

import type { AdminTotalsOut, AdminUserOut, AdminWorkspaceCapsIn, AdminWorkspaceOut } from "../api/hooks";
import {
  useAdminUsers,
  useCreateAdminUser,
  useMe,
  useSetAdminUserDisabled,
  useSetAdminUserRole,
  useSetWorkspaceCaps,
} from "../api/hooks";
import { errText } from "../workbench/format";

type Role = AdminUserOut["role"];

const ROLE_WORD: Record<Role, string> = { user: "plain user", super_admin: "steward" };

// One unit of each allowance action, as the Users table names it.
const ACTION_WORD: Record<string, string> = {
  extract: "extracts",
  price_pull: "new names",
  holdings: "holdings",
  chain_draft: "chain drafts",
  term_run: "term runs",
  flag: "flags",
};

const day = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" }) : "—";
const stamp = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" }) : "never";

const cap = (n: number | null | undefined) => (n == null ? "no cap" : String(n));

/** "2 of 30 extracts, 1 of 10 flags": only the actions the user spent today; a limit of 0 is no limit. */
function usedToday(u: AdminUserOut, limits: Record<string, number>): string {
  if (u.allowance_exempt) return "not counted";
  const parts = Object.entries(u.allowance_used)
    .filter(([, n]) => n > 0)
    .map(([a, n]) => `${n}${limits[a] ? ` of ${limits[a]}` : ""} ${ACTION_WORD[a] ?? a}`);
  return parts.length ? parts.join(", ") : "nothing";
}

/** One earlier day's use, "3 extracts, 1 flags": the counts as they were recorded, with no limit beside them. */
const usedOn = (used: Record<string, number>): string =>
  Object.entries(used)
    .filter(([, n]) => n > 0)
    .map(([a, n]) => `${n} ${ACTION_WORD[a] ?? a}`)
    .join(", ");

/** A token's scopes in the Settings Agents tab's words: `read`, `read steward`, or `full access` for none. */
export const scopeWords = (scopes: string[] | null | undefined): string =>
  scopes == null ? "full access" : scopes.join(" ");

const n = (v: number) => v.toLocaleString("en-US");

/** The platform in one quiet line: exact counts, and when the newest complete backup was taken. */
export function totalsWords(t: AdminTotalsOut): string {
  return [
    `${n(t.users)} ${t.users === 1 ? "user" : "users"} (${n(t.users_enabled)} enabled)`,
    `${n(t.workspaces)} ${t.workspaces === 1 ? "workspace" : "workspaces"}`,
    `${n(t.live_cards)} live ${t.live_cards === 1 ? "card" : "cards"}`,
    `${n(t.companies)} ${t.companies === 1 ? "company" : "companies"} in the security master`,
    `${n(t.calls)} ${t.calls === 1 ? "row" : "rows"} in the calls log`,
    t.newest_backup_at ? `newest complete backup ${stamp(t.newest_backup_at)}` : "no complete backup on disk",
  ].join(" · ");
}

/** What an account holds, folded: its live personal tokens and connected apps (names, scopes and times, never a
 *  token or a secret) and its allowance use on the earlier days still held. Nothing renders when it holds none. */
function Holdings({ u }: { u: AdminUserOut }) {
  const tokens = u.tokens ?? [];
  const apps = u.apps ?? [];
  const history = u.allowance_history ?? [];
  return (
    <>
      {tokens.length + apps.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-users-access">
          <summary>
            {[
              tokens.length ? `${tokens.length} ${tokens.length === 1 ? "token" : "tokens"}` : null,
              apps.length ? `${apps.length} connected ${apps.length === 1 ? "app" : "apps"}` : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </summary>
          {tokens.map((t, i) => (
            <div className="adm-sub" key={`t${i}`} data-testid="adm-users-token">
              Token <b>{t.name}</b> · {scopeWords(t.scopes)} · created {day(t.created_at)} · last used{" "}
              {stamp(t.last_used_at)}
            </div>
          ))}
          {apps.map((a, i) => (
            <div className="adm-sub" key={`a${i}`} data-testid="adm-users-app">
              App <b>{a.client_name}</b>
              {a.client_known ? "" : " (self-registered)"} · {a.scopes.join(" ")} · granted {day(a.granted_at)}
            </div>
          ))}
        </details>
      )}
      {history.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-users-history">
          <summary>
            earlier days ({history.length})
          </summary>
          {history.map((h) => (
            <div className="adm-sub" key={h.market_day}>
              {h.market_day}: {usedOn(h.used)}
            </div>
          ))}
        </details>
      )}
    </>
  );
}

type Pending = { kind: "disable" | "enable"; user: AdminUserOut } | { kind: "role"; user: AdminUserOut; role: Role };

/** What a confirm step says before the click: the change, what it does, and its way back (WB#1). */
function pendingWords(p: Pending): string {
  const who = p.user.email;
  if (p.kind !== "role" && p.kind === "disable")
    return `Disable ${who}? Sign-in is refused and their live sessions and tokens stop at once. Nothing is deleted; Enable restores the account.`;
  if (p.kind !== "role")
    return `Enable ${who}? They can sign in again, and their sessions and tokens that have not expired work again. Disable is the way back.`;
  return p.role === "super_admin"
    ? `Make ${who} a steward? A steward reaches Admin and curates the shared platform data. Make plain user is the way back.`
    : `Make ${who} a plain user? They lose Admin on their next request. Make steward is the way back.`;
}

const CAP_FIELDS = [
  { key: "live_cards", label: "Live cards" },
  { key: "companies", label: "Companies" },
  { key: "terms_per_card", label: "Terms per card" },
] as const;
type CapKey = (typeof CAP_FIELDS)[number]["key"];
type CapDraft = Record<CapKey, string>;

const NO_DRAFT: CapDraft = { live_cards: "", companies: "", terms_per_card: "" };

/** The caps a draft would set: a filled field replaces that cap, a blank one leaves it. `null` = a bad number. */
function capsBody(draft: CapDraft): AdminWorkspaceCapsIn | null {
  const body: AdminWorkspaceCapsIn = { clear: false };
  for (const { key } of CAP_FIELDS) {
    const raw = draft[key].trim();
    if (!raw) continue;
    if (!/^\d+$/.test(raw)) return null;
    body[key] = Number(raw);
  }
  return body;
}

interface CreateForm {
  email: string;
  display_name: string;
  role: Role;
  workspace_id: string;
}

/** The Admin "Users" tab (docs/AUTH.md, "The Users tab"): every account and every workspace, and the four
 *  account writes `python -m pipeline.users` also makes: create a user, disable and enable one, change a role, set
 *  a workspace's caps. QUIET throughout: nothing here is owed, so nothing is loud (WB#3). Every action asks once
 *  before it fires and names its way back (WB#1); a disabled account is grayed and stays in the table (WB#2). A
 *  new account's generated password is shown ONCE, held in this component's state only: leaving the tab drops it. */
export function Users() {
  const q = useAdminUsers();
  const me = useMe();
  const setDisabled = useSetAdminUserDisabled();
  const setRole = useSetAdminUserRole();
  const setCaps = useSetWorkspaceCaps();
  const create = useCreateAdminUser();

  const [pending, setPending] = useState<Pending | null>(null);
  const [capsFor, setCapsFor] = useState<string | null>(null);
  const [draft, setDraft] = useState<CapDraft>(NO_DRAFT);
  const [capsConfirm, setCapsConfirm] = useState<AdminWorkspaceCapsIn | null>(null);
  const [form, setForm] = useState<CreateForm | null>(null);
  const [confirmCreate, setConfirmCreate] = useState(false);
  const [created, setCreated] = useState<{ email: string; password: string } | null>(null);

  if (q.isError) {
    return (
      <section className="adm-card" data-testid="adm-users">
        <div className="adm-h">Users</div>
        <div className="adm-err">{errText(q.error)}</div>
      </section>
    );
  }
  const d = q.data;
  if (!d) return null;

  const accountBusy = setDisabled.isPending || setRole.isPending;
  const accountError = setDisabled.isError ? setDisabled.error : setRole.isError ? setRole.error : null;

  const ask = (p: Pending) => {
    setDisabled.reset();
    setRole.reset();
    setPending(p);
  };
  const confirmPending = () => {
    if (!pending) return;
    const done = { onSuccess: () => setPending(null) };
    if (pending.kind === "role") setRole.mutate({ userId: pending.user.id, role: pending.role }, done);
    else setDisabled.mutate({ userId: pending.user.id, disabled: pending.kind === "disable" }, done);
  };

  const openCaps = (w: AdminWorkspaceOut) => {
    setCaps.reset();
    setCapsConfirm(null);
    setDraft(NO_DRAFT);
    setCapsFor(w.id);
  };
  const closeCaps = () => {
    setCapsFor(null);
    setCapsConfirm(null);
  };
  const body = capsBody(draft);
  const capsReady = body !== null && CAP_FIELDS.some((f) => body[f.key] != null);
  const sendCaps = (workspaceId: string) => {
    if (!capsConfirm) return;
    setCaps.mutate({ workspaceId, body: capsConfirm }, { onSuccess: closeCaps });
  };

  const openCreate = () => {
    create.reset();
    setConfirmCreate(false);
    setForm({ email: "", display_name: "", role: "user", workspace_id: "" });
  };
  const reviewCreate = (e: FormEvent) => {
    e.preventDefault();
    if (form && form.email.trim() && form.display_name.trim()) setConfirmCreate(true);
  };
  const sendCreate = () => {
    if (!form) return;
    create.mutate(
      {
        email: form.email.trim(),
        display_name: form.display_name.trim(),
        role: form.role,
        workspace_id: form.workspace_id || null,
      },
      {
        onSuccess: (out) => {
          setCreated({ email: out.user.email, password: out.password });
          setForm(null);
          setConfirmCreate(false);
          create.reset(); // the reply held the password: drop it from the mutation's state
        },
        onError: () => setConfirmCreate(false),
      },
    );
  };
  const formWorkspace = form?.workspace_id ? d.workspaces.find((w) => w.id === form.workspace_id) : undefined;

  return (
    <>
      <section className="adm-card" data-testid="adm-users">
        <div className="adm-h">
          Users
          <span className="adm-h-tool">
            {d.users.length} {d.users.length === 1 ? "account" : "accounts"}
          </span>
        </div>
        <div className="adm-sub">
          Reset a password, revoke another user&apos;s token and manage OAuth clients from the CLI (
          <span className="adm-mono">python -m pipeline.users</span>). Every change here is recorded with who made it.
        </div>
        <div className="adm-line adm-quiet" data-testid="adm-users-totals">
          {totalsWords(d.totals)}
        </div>

        {created && (
          <div className="adm-users-once" data-testid="adm-users-password" role="status">
            <div className="adm-line">
              Password for <b>{created.email}</b>: <code className="adm-mono">{created.password}</code>
            </div>
            <div className="adm-sub">
              This password will not be shown again. Copy it now and pass it to the user; it is stored only as a hash.
              If it is lost, reset it from the CLI.
            </div>
            <div className="adm-repair-act">
              <button type="button" className="adm-minibtn" onClick={() => setCreated(null)}>
                I copied it
              </button>
            </div>
          </div>
        )}

        <div className="adm-tblscroll">
          <table className="sf-table adm-users-table" data-testid="adm-users-table">
            <thead>
              <tr>
                <th scope="col">Account</th>
                <th scope="col">Role</th>
                <th scope="col">Workspace</th>
                <th scope="col">Status</th>
                <th scope="col">Last seen</th>
                <th scope="col">Sessions · tokens</th>
                <th scope="col">Webhook</th>
                <th scope="col">Used today ({d.market_day})</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {d.users.map((u) => {
                const off = u.disabled_at != null;
                const other: Role = u.role === "super_admin" ? "user" : "super_admin";
                return (
                  <tr key={u.id} className={off ? "adm-grayed" : undefined} data-testid="adm-users-row">
                    <td>
                      <b>{u.email}</b>
                      {me.data?.id === u.id ? <span className="adm-sub"> (you)</span> : null}
                      <div className="adm-sub">
                        {u.display_name} · created {day(u.created_at)}
                      </div>
                    </td>
                    <td>{ROLE_WORD[u.role]}</td>
                    <td>{u.workspace_name}</td>
                    <td>{off ? `disabled ${day(u.disabled_at)}` : "enabled"}</td>
                    <td>{stamp(u.last_seen_at)}</td>
                    <td>
                      {u.live_sessions} · {u.live_tokens}
                    </td>
                    <td>{u.webhook_set ? "set" : "—"}</td>
                    <td>
                      {usedToday(u, d.allowance_limits)}
                      <Holdings u={u} />
                    </td>
                    <td>
                      <div className="adm-repair-act">
                        <button
                          type="button"
                          className="adm-minibtn"
                          disabled={accountBusy}
                          onClick={() => ask({ kind: off ? "enable" : "disable", user: u })}
                        >
                          {off ? "Enable" : "Disable"}
                        </button>
                        <button
                          type="button"
                          className="adm-minibtn"
                          disabled={accountBusy}
                          onClick={() => ask({ kind: "role", user: u, role: other })}
                        >
                          Make {ROLE_WORD[other]}
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {pending && (
          <div className="adm-users-confirm" data-testid="adm-users-confirm">
            <div className="adm-line">{pendingWords(pending)}</div>
            <div className="adm-repair-act">
              <button type="button" className="adm-minibtn primary" disabled={accountBusy} onClick={confirmPending}>
                Confirm
              </button>
              <button
                type="button"
                className="adm-minibtn adm-ghost"
                disabled={accountBusy}
                onClick={() => setPending(null)}
              >
                Cancel
              </button>
            </div>
          </div>
        )}
        {accountError != null && (
          <div className="adm-err" data-testid="adm-users-error">
            {errText(accountError)}
          </div>
        )}

        {form === null ? (
          <div className="adm-repair-act">
            <button type="button" className="adm-minibtn" onClick={openCreate}>
              Create user
            </button>
          </div>
        ) : (
          <form className="adm-users-form" data-testid="adm-users-create" onSubmit={reviewCreate}>
            <div className="adm-line adm-quiet">Create user</div>
            <label className="adm-sub">
              Email
              <input
                className="adm-input adm-input-sm"
                type="email"
                required
                maxLength={254}
                autoComplete="off"
                value={form.email}
                disabled={confirmCreate}
                onChange={(e) => setForm({ ...form, email: e.target.value })}
              />
            </label>
            <label className="adm-sub">
              Display name
              <input
                className="adm-input adm-input-sm"
                type="text"
                required
                maxLength={200}
                autoComplete="off"
                value={form.display_name}
                disabled={confirmCreate}
                onChange={(e) => setForm({ ...form, display_name: e.target.value })}
              />
            </label>
            <label className="adm-sub">
              Role
              <select
                className="adm-input adm-input-sm"
                value={form.role}
                disabled={confirmCreate}
                onChange={(e) => setForm({ ...form, role: e.target.value as Role })}
              >
                <option value="user">plain user</option>
                <option value="super_admin">steward</option>
              </select>
            </label>
            <label className="adm-sub">
              Workspace
              <select
                className="adm-input adm-input-sm"
                value={form.workspace_id}
                disabled={confirmCreate}
                onChange={(e) => setForm({ ...form, workspace_id: e.target.value })}
              >
                <option value="">a new workspace of their own</option>
                {d.workspaces.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name}
                  </option>
                ))}
              </select>
            </label>
            {confirmCreate ? (
              <div className="adm-users-confirm" data-testid="adm-users-create-confirm">
                <div className="adm-line">
                  Create {form.email.trim()} as a {ROLE_WORD[form.role]} in{" "}
                  {formWorkspace ? formWorkspace.name : "a new workspace of their own"}? A password is generated and
                  shown once. An account is never deleted; Disable is the way back.
                </div>
                <div className="adm-repair-act">
                  <button
                    type="button"
                    className="adm-minibtn primary"
                    disabled={create.isPending}
                    onClick={sendCreate}
                  >
                    Confirm
                  </button>
                  <button
                    type="button"
                    className="adm-minibtn adm-ghost"
                    disabled={create.isPending}
                    onClick={() => setConfirmCreate(false)}
                  >
                    Back
                  </button>
                </div>
              </div>
            ) : (
              <div className="adm-repair-act">
                <button type="submit" className="adm-minibtn primary">
                  Review
                </button>
                <button type="button" className="adm-minibtn adm-ghost" onClick={() => setForm(null)}>
                  Cancel
                </button>
              </div>
            )}
            {create.isError && (
              <div className="adm-err" data-testid="adm-users-create-error">
                {errText(create.error)}
              </div>
            )}
          </form>
        )}
      </section>

      <section className="adm-card" data-testid="adm-workspaces">
        <div className="adm-h">
          Workspaces
          <span className="adm-h-tool">
            {d.workspaces.length} {d.workspaces.length === 1 ? "workspace" : "workspaces"}
          </span>
        </div>
        <div className="adm-sub">
          A cap refuses only a request that adds past it; a workspace already over a cap still reads, edits and
          removes.
        </div>
        <div className="adm-tblscroll">
          <table className="sf-table adm-users-table" data-testid="adm-workspaces-table">
            <thead>
              <tr>
                <th scope="col">Workspace</th>
                <th scope="col">Members</th>
                <th scope="col">Live cards</th>
                <th scope="col">Companies</th>
                <th scope="col">Most terms on a card</th>
                <th scope="col">Waiting in onboarding</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {d.workspaces.map((w) => (
                <tr key={w.id} data-testid="adm-workspaces-row">
                  <td>
                    <b>{w.name}</b>
                    <div className="adm-sub adm-mono">{w.id.slice(0, 8)}</div>
                  </td>
                  <td>{w.members}</td>
                  <td>
                    {w.live_cards} <span className="adm-sub">/ {cap(w.cap_live_cards)}</span>
                  </td>
                  <td>
                    {w.companies} <span className="adm-sub">/ {cap(w.cap_companies)}</span>
                  </td>
                  <td>
                    {w.max_terms_on_a_card} <span className="adm-sub">/ {cap(w.cap_terms_per_card)}</span>
                  </td>
                  <td data-testid="adm-workspaces-waiting">{w.onboarding_waiting ?? 0}</td>
                  <td>
                    <div className="adm-repair-act">
                      <button
                        type="button"
                        className="adm-minibtn"
                        disabled={setCaps.isPending}
                        onClick={() => (capsFor === w.id ? closeCaps() : openCaps(w))}
                      >
                        {capsFor === w.id ? "Close" : "Edit caps"}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {d.workspaces
          .filter((w) => w.id === capsFor)
          .map((w) => (
            <div className="adm-users-form" key={w.id} data-testid="adm-caps-edit">
              <div className="adm-line adm-quiet">Caps of {w.name}</div>
              <div className="adm-sub">
                Fill a field to set that cap (0 means nothing more may be added); leave it blank to keep it as it is.
                To remove one cap, remove all three and set the others again.
              </div>
              {CAP_FIELDS.map((f) => (
                <label className="adm-sub" key={f.key}>
                  {f.label} (now {cap(w[`cap_${f.key}`])})
                  <input
                    className="adm-input adm-input-sm"
                    inputMode="numeric"
                    aria-label={f.label}
                    value={draft[f.key]}
                    disabled={capsConfirm !== null}
                    onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })}
                  />
                </label>
              ))}
              {body === null && <div className="adm-sub">A cap is a whole number, 0 or more.</div>}
              {capsConfirm === null ? (
                <div className="adm-repair-act">
                  <button
                    type="button"
                    className="adm-minibtn primary"
                    disabled={!capsReady}
                    onClick={() => body && setCapsConfirm(body)}
                  >
                    Review
                  </button>
                  <button type="button" className="adm-minibtn" onClick={() => setCapsConfirm({ clear: true })}>
                    Remove all caps
                  </button>
                  <button type="button" className="adm-minibtn adm-ghost" onClick={closeCaps}>
                    Cancel
                  </button>
                </div>
              ) : (
                <div className="adm-users-confirm" data-testid="adm-caps-confirm">
                  <div className="adm-line">
                    {capsConfirm.clear
                      ? `Remove all three caps of ${w.name}? `
                      : `Set ${CAP_FIELDS.filter((f) => capsConfirm[f.key] != null)
                          .map((f) => `${f.label.toLowerCase()} to ${capsConfirm[f.key]}`)
                          .join(", ")} for ${w.name}? `}
                    It was: {CAP_FIELDS.map((f) => `${f.label.toLowerCase()} ${cap(w[`cap_${f.key}`])}`).join(", ")}.
                    Edit caps again to set them back.
                  </div>
                  <div className="adm-repair-act">
                    <button
                      type="button"
                      className="adm-minibtn primary"
                      disabled={setCaps.isPending}
                      onClick={() => sendCaps(w.id)}
                    >
                      Confirm
                    </button>
                    <button
                      type="button"
                      className="adm-minibtn adm-ghost"
                      disabled={setCaps.isPending}
                      onClick={() => setCapsConfirm(null)}
                    >
                      Back
                    </button>
                  </div>
                </div>
              )}
              {setCaps.isError && (
                <div className="adm-err" data-testid="adm-caps-error">
                  {errText(setCaps.error)}
                </div>
              )}
            </div>
          ))}
      </section>
    </>
  );
}
