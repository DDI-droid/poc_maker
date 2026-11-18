import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { Project, Question } from "../types";

function QuestionCard({ q, pid }: { q: Question; pid: string }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (a: string) => {
    if (!a.trim()) return;
    setBusy(true);
    try {
      await api.answer(pid, q.id, a.trim());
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
