import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { Project, Question } from "../types";

export function SecretForm({ pid, name, onDone, allowLater = true, cta = "Save key" }: {
  pid: string; name: string; onDone?: () => void; allowLater?: boolean; cta?: string;
}) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      setValue("");
      onDone?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save the key.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="secret-form">
      <div className="qanswer">
        <input type="password" autoComplete="off" spellCheck={false} value={value} placeholder={`Paste your ${name}…`}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && value.trim() && run(() => api.setSecret(pid, name, value.trim()))} />
        <button disabled={busy || !value.trim()} onClick={() => run(() => api.setSecret(pid, name, value.trim()))}>{cta}</button>
        {allowLater && <button className="ghost" disabled={busy} onClick={() => run(() => api.secretLater(pid, name))}>Later</button>}
      </div>
      {error && <div className="secret-error small">{error}</div>}
    </div>
  );
}

export function QuestionCard({ q, pid }: { q: Question; pid: string }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (a: string) => {
    if (!a.trim()) return;
    setBusy(true);
    setError("");
    try {
      await api.answer(pid, q.id, a.trim());
    } catch (e) {
      setError(`Couldn't send the answer: ${e instanceof Error ? e.message.slice(0, 200) : "network error"}. Try again.`);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={`qcard ${q.blocking ? "blocking" : ""}`}>
      <div className="qmeta">
        <span className="tag">{q.asked_by}</span>
        <span className={`tag ${q.blocking ? "warn" : "soft"}`}>{q.blocking ? "blocking" : "non-blocking"}</span>
      </div>
      <div className="qtext">{q.text}</div>
      {q.context && <div className="muted small">{q.context}</div>}
      {q.kind === "secret" && q.secret_name ? <SecretForm pid={pid} name={q.secret_name} /> : <>
      {q.options.length > 0 && (
        <div className="chips">
          {q.options.map((o) => (
            <button key={o} className="chip" disabled={busy} onClick={() => submit(o)}>{o}</button>
          ))}
        </div>
      )}
      <div className="qanswer">
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Type an answer…"
          onKeyDown={(e) => e.key === "Enter" && submit(text)} />
        <button disabled={busy || !text.trim()} onClick={() => submit(text)}>Answer</button>
      </div>
      {error && <div className="secret-error small" role="alert">{error}</div>}
      </>}
    </div>
  );
}

export function Notifications({ project }: { project: Project }) {
  const [open, setOpen] = useState(false);
  const pending = project.questions.filter((q) => q.answer === null);
  const newest = pending.length ? pending[pending.length - 1].id : null;
  const seen = useRef<string | null>(null);
  useEffect(() => {
    // Pop the panel open whenever an agent asks something new.
    if (newest && newest !== seen.current) setOpen(true);
    seen.current = newest;
  }, [newest]);
  return (
    <div className="notif">
      <button className={`bell ${pending.length ? "has" : ""}`} onClick={() => setOpen(!open)} title="Questions from the agents">
        🔔{pending.length > 0 && <span className="badge">{pending.length}</span>}
      </button>
      {open && pending.length > 0 && (
        <div className="notif-panel">
          <div className="notif-head">
            The agents need your input
            <button className="link" onClick={() => setOpen(false)}>hide</button>
          </div>
          {pending.map((q) => <QuestionCard key={q.id} q={q} pid={project.id} />)}
        </div>
      )}
      {open && pending.length === 0 && (
        <div className="notif-panel"><div className="muted small">No open questions.</div></div>
      )}
    </div>
  );
}
