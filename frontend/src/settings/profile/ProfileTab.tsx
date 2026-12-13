import { useEffect, useState } from "react";

import { useUpdateProfile } from "../../api/hooks";
import { errorDetail, useCurrentUser } from "../../auth/me";
import { PasswordForm } from "./PasswordForm";
import { LIMITS } from "../../api/limits";

const MIN_PASSWORD_LEN = 12;
const WRONG_CURRENT = "The current password is wrong.";

// /settings/profile — my display name and email (PUT /account/profile), then the change-password form. On a save
// the reply is written straight into the /auth/me cache, so the header's name changes at once. The email is the
// sign-in name, so changing it needs the current password: the field shows only while the email differs from the
// saved one (the server's rule: any difference after the trim, letter case included), and typing the saved email
// back takes it away again. A name-only save asks for nothing.
export function ProfileTab() {
  const me = useCurrentUser();
  const update = useUpdateProfile();
  const [name, setName] = useState(me?.display_name ?? "");
  const [email, setEmail] = useState(me?.email ?? "");
  const [current, setCurrent] = useState("");
  const [local, setLocal] = useState<string | null>(null);
  const emailChanged = me != null && email.trim() !== me.email;

  // the signed-in user arrives with the shell; follow it if it changes underneath (a save, a re-fetch)
  useEffect(() => {
    if (me) {
      setName(me.display_name);
      setEmail(me.email);
      setCurrent("");
    }
  }, [me]);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setLocal(null);
    update.reset();
    if (!emailChanged) return update.mutate({ display_name: name, email });
    // no stored password is shorter than this, so a shorter one is wrong without asking the server
    if (current.length < MIN_PASSWORD_LEN) return setLocal(WRONG_CURRENT);
    update.mutate({ display_name: name, email, current_password: current });
  };

  return (
    <div className="settings-section">
      {me && (
        <p className="muted">
          Signed in as {me.display_name} ({me.email}) · {me.role === "super_admin" ? "steward" : "user"}
        </p>
      )}
      <form className="login-form" onSubmit={submit} aria-label="Profile">
        <label>
          Display name
          <input type="text" autoComplete="name" maxLength={LIMITS.line} value={name} onChange={(e) => setName(e.target.value)} required />
        </label>
        <label>
          Email
          <input type="email" autoComplete="email" maxLength={LIMITS.email} value={email} onChange={(e) => setEmail(e.target.value)} required />
        </label>
        {emailChanged && (
          <label>
            Current password, to change your sign-in email
            <input
              type="password"
              autoComplete="current-password"
              maxLength={LIMITS.passwordMax}
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              required
            />
          </label>
        )}
        <button type="submit" disabled={update.isPending}>
          Save
        </button>
        {local && (
          <div className="login-error" role="alert">
            {local}
          </div>
        )}
        {!local && update.isError && (
          <div className="login-error" role="alert">
            {errorDetail(update.error, "The profile was not saved.")}
          </div>
        )}
        {!local && update.isSuccess && (
          <div className="muted" role="status">
            Saved.
          </div>
        )}
      </form>
      <h3>Password</h3>
      <PasswordForm />
    </div>
  );
}
