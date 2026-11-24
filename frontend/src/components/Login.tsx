import { useState, type FormEvent } from "react";
import { api } from "../api";

/** Sign in or create an account (shown when POCMAKER_AUTH_REQUIRED is on and nobody is logged in). */
export function Login({ allowSignup, onDone }: { allowSignup: boolean; onDone: () => void }) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (mode === "login") await api.login(email.trim(), password);
      else await api.register(email.trim(), name.trim(), password);
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login-page">
      <form className="login-card" onSubmit={submit}>
        <div className="login-brand"><span className="brand-mark">◆</span> PoC Studio</div>
        <h1>{mode === "login" ? "Sign in" : "Create your account"}</h1>
        <p className="muted small">
          {mode === "login" ? "Your POCs, and the ones colleagues shared with you." : "Build POCs with your team and your agents."}
        </p>
        {mode === "signup" && (
          <label>Name<input value={name} onChange={(e) => setName(e.target.value)} placeholder="Anshul Thakur" autoComplete="name" /></label>
        )}
        <label>Email<input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@company.com" autoComplete="email" /></label>
        <label>Password<input type="password" required minLength={mode === "signup" ? 8 : undefined} value={password}
          onChange={(e) => setPassword(e.target.value)} autoComplete={mode === "login" ? "current-password" : "new-password"} /></label>
        {error && <div className="login-error small">{error}</div>}
        <button className="new" disabled={busy || !email || !password}>{busy ? "…" : mode === "login" ? "Sign in" : "Create account"}</button>
        {allowSignup && (
          <button type="button" className="link small" onClick={() => { setMode(mode === "login" ? "signup" : "login"); setError(""); }}>
            {mode === "login" ? "New here? Create an account" : "Have an account? Sign in"}
          </button>
        )}
      </form>
    </main>
  );
}
