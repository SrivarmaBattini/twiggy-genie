import { useState } from "react";
import { api } from "./api";

export default function PasswordReset({
  token,
  back,
}: {
  token: string;
  back: (updated: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const updating = Boolean(token);

  return (
    <div className="auth-form">
      <form
        className="account"
        aria-label="Reset password"
        onSubmit={async (event) => {
          event.preventDefault();
          if (busy || message) return;
          const form = new FormData(event.currentTarget);
          const password = form.get("password");
          setError("");
          if (updating && password !== form.get("confirm")) {
            setError("The passwords do not match.");
            return;
          }
          setBusy(true);
          try {
            const result = updating
              ? await api("reset-password", { token, password })
              : await api("forgot-password", { email: form.get("email") });
            if (updating) sessionStorage.removeItem("token");
            setMessage(result.message);
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <h2>{updating ? "Choose a new password" : "Forgot password?"}</h2>
        {message ? (
          <p role="status">{message}</p>
        ) : updating ? (
          <>
            <label>
              New password
              <input
                name="password"
                type="password"
                autoComplete="new-password"
                minLength={8}
                maxLength={128}
                required
              />
            </label>
            <label>
              Confirm new password
              <input
                name="confirm"
                type="password"
                autoComplete="new-password"
                minLength={8}
                maxLength={128}
                required
              />
            </label>
          </>
        ) : (
          <label>
            Email
            <input
              name="email"
              type="email"
              autoComplete="email"
              maxLength={254}
              required
            />
          </label>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {!message && (
          <button className="primary" disabled={busy}>
            {updating ? "Update password" : "Send reset link"}
          </button>
        )}
        <button
          type="button"
          className="link"
          disabled={busy}
          onClick={() => back(updating && Boolean(message))}
        >
          Back to sign in
        </button>
      </form>
    </div>
  );
}
