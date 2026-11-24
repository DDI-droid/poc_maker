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

/** Questions answered right in the chat thread (model choice and its key, docs offer, merge): no pop-up for these. */
export function shownInChat(q: Question): boolean {
  const t = q.topic ?? "";
  return t.startsWith("llm-") || t.startsWith("docs-") || t.startsWith("git-") || (q.kind === "secret" && q.secret_name === "LLM_API_KEY");
}

const EMPTY_HIDE_MS = 2500;

export function Notifications({ project }: { project: Project }) {
  const [open, setOpen] = useState(false);
  const pending = project.questions.filter((q) => q.answer === null);
  // Pop the panel open when an agent asks something new, unless the question is already in the chat (the model
  // choice comes as provider -> model -> key; popping for each made the panel jump open and shut).
  const popping = pending.filter((q) => !shownInChat(q));
  const newest = popping.length ? popping[popping.length - 1].id : null;
  const seen = useRef<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (newest && newest !== seen.current) setOpen(true);
    seen.current = newest;
  }, [newest]);
  useEffect(() => {
    // Nothing left to answer: say so briefly, then get out of the way.
    if (!open || pending.length > 0) return;
    const t = window.setTimeout(() => setOpen(false), EMPTY_HIDE_MS);
    return () => window.clearTimeout(t);
  }, [open, pending.length]);
  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", outside);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", outside); document.removeEventListener("keydown", esc); };
  }, [open]);
  return (
    <div className="notif" ref={box}>
      <button className={`bell ${pending.length ? "has" : ""}`} onClick={() => setOpen(!open)} title="Questions from the agents"
        aria-label={pending.length ? `${pending.length} open question${pending.length > 1 ? "s" : ""}` : "No open questions"}>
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
        <div className="notif-panel notif-empty"><div className="muted small">All caught up: no open questions.</div></div>
      )}
    </div>
  );
}
