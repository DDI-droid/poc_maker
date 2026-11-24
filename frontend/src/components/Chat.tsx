import { useEffect, useRef, useState, type ClipboardEvent, type DragEvent, type KeyboardEvent } from "react";
import { api } from "../api";
import { nameTint, slug, tint } from "../util";
import type { Attachment, Author, Message, Project, User } from "../types";
import { Markdown } from "./Markdown";
import { QuestionCard } from "./Notifications";

const KIND_ICON: Record<string, string> = {
  pdf: "📄", document: "📝", presentation: "📊", spreadsheet: "📈", image: "🖼️", video: "🎬",
  audio: "🎧", code: "💻", text: "📃", archive: "🗜️", other: "📎",
};

function AttachmentChip({ a, pid }: { a: Attachment; pid: string }) {
  return (
    <a className="att" href={api.fileUrl(pid, a.path)} target="_blank" rel="noreferrer" title={a.digest.slice(0, 400)}>
      {a.preview ? <img src={api.fileUrl(pid, a.preview)} alt="" /> : <span className="att-icon">{KIND_ICON[a.kind] ?? "📎"}</span>}
      <span className="att-name">{a.filename}</span>
    </a>
  );
}

const FIVE_MIN = 300;

/** "Today at 17:03", "Yesterday at 09:12", or "24/11/2026 17:03". */
function when(ts: number): string {
  const d = new Date(ts * 1000);
  const hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(new Date()) - day(d)) / 86400000);
  return diff === 0 ? `Today at ${hm}` : diff === 1 ? `Yesterday at ${hm}` : `${d.toLocaleDateString()} ${hm}`;
}

function speaker(m: Message, me: User | null): { key: string; name: string; kind: "bot" | "agent" | "person" } {
  if (m.role === "assistant") return { key: "bot", name: "POC Maker", kind: "bot" };
  const a = m.meta.author as Author | undefined;  // shared POCs: a colleague, or their agent
  if (a) return { key: `${a.kind}:${a.id}:${a.name}`, name: a.name, kind: a.kind === "agent" ? "agent" : "person" };
  return { key: "me", name: me?.name ?? "You", kind: "person" };
}

function MessageRow({ m, project, onQuick, last, grouped, me }: {
  m: Message; project: Project; onQuick: (t: string) => void; last: boolean; grouped: boolean; me: User | null;
}) {
  const atts = project.attachments.filter((a) => m.attachments.includes(a.id));
  const who = speaker(m, me);
  const time = when(m.ts);
  const quiet = m.meta.kind === "ack";
  return (
    <div className={`msg ${grouped ? "grouped" : ""} ${m.meta.error ? "error" : ""} ${quiet ? "quiet" : ""} ${who.kind}`}>
      <div className="msg-gutter">
        {grouped ? <span className="msg-time-hover">{new Date(m.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span> : (
          <div className={`avatar ${who.kind}`} style={who.kind === "person" ? { background: tint(who.name) } : undefined}>
            {who.kind === "bot" ? "◆" : who.kind === "agent" ? "🤖" : who.name.slice(0, 1).toUpperCase()}
          </div>
        )}
      </div>
      <div className="msg-body">
        {!grouped && (
          <div className="msg-head">
            <span className="msg-name" style={who.kind === "person" ? { color: nameTint(who.name) } : undefined}>{who.name}</span>
            {who.kind !== "person" && <span className="app-tag">{who.kind === "bot" ? "APP" : "AGENT"}</span>}
            <span className="msg-time">{time}</span>
          </div>
        )}
        <Markdown text={m.content} />
        {atts.length > 0 && <div className="atts">{atts.map((a) => <AttachmentChip key={a.id} a={a} pid={project.id} />)}</div>}
        {m.meta.kind === "clarify" && last && m.meta.questions && (
          <div className="quick">
            {m.meta.questions.map((q, qi) => (
              <div key={qi} className="quick-q">
                <div className="quick-label">{qi + 1}. {q.q}</div>
                <div className="chips">
                  {q.options.map((o) => (
                    <button key={o} className="chip" onClick={() => onQuick(`${qi + 1}. ${o}`)}>{o}</button>
                  ))}
                </div>
              </div>
            ))}
            <button className="chip go" onClick={() => onQuick("Go ahead with your best assumptions.")}>Go ahead →</button>
          </div>
        )}
        {m.meta.kind === "brief" && m.meta.brief && (
          <div className="brief-card">
            <div className="brief-title">{m.meta.brief.title}</div>
            <div className="muted">{m.meta.brief.one_liner}</div>
            <ul>{m.meta.brief.core_features.slice(0, 6).map((f) => <li key={f}>{f}</li>)}</ul>
          </div>
        )}
      </div>
    </div>
  );
}

export function Chat({ project, me = null }: { project: Project; me?: User | null }) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [sending, setSending] = useState(false);
  const [drag, setDrag] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    // Braces matter: newer Chrome returns a Promise from scrollIntoView, and an effect that returns it makes React
    // call it as a cleanup function ("destroy is not a function"), blanking the whole page on the next message.
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [project.messages.length]);

  const send = async (override?: string) => {
    const body = (override ?? text).trim();
    if (!body && files.length === 0) return;
    setSending(true);
    try {
      await api.send(project.id, body, override ? [] : files);
      if (!override) {
        setText("");
        setFiles([]);
      }
    } finally {
      setSending(false);
    }
  };

  const onQuick = (t: string) => setText((cur) => (cur ? cur + "\n" : "") + t);
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };
  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDrag(false);
    setFiles((f) => [...f, ...Array.from(e.dataTransfer.files)]);
  };
  const onPaste = (e: ClipboardEvent) => {
    const pasted = Array.from(e.clipboardData.files);
    if (pasted.length) setFiles((f) => [...f, ...pasted]);
  };

  const empty = project.messages.length === 0;
  // The POC's model choice (provider, model, key) is asked right here in the chat, not only in the bell panel.
  const inChat = project.questions.filter((q) => q.answer === null
    && ((q.topic ?? "").startsWith("llm-") || (q.topic ?? "").startsWith("docs-") || (q.topic ?? "").startsWith("git-") || (q.kind === "secret" && q.secret_name === "LLM_API_KEY")));
  return (
    <section
      className={`chat ${drag ? "drag" : ""}`}
      onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
      onDragLeave={() => setDrag(false)}
      onDrop={onDrop}
    >
      <div className="messages">
        {empty && (
          <div className="hero">
            <div className="hero-mark">◆</div>
            <h1>What should we build?</h1>
            <p>Describe the POC in your own words, and drop in anything that helps: sketches, screenshots, videos,
              PDFs, decks, spreadsheets. I'll ask only what I need, then survey, plan, build and deploy it.</p>
            <div className="chips center">
              {["A RAG chatbot over our research PDFs", "ESG score dashboard for a portfolio", "Invoice extraction + review app"].map((s) => (
                <button key={s} className="chip" onClick={() => setText(s)}>{s}</button>
              ))}
            </div>
          </div>
        )}
        {!empty && <div className="chan-intro">
          <div className="chan-intro-title"><span className="hash">#</span>{slug(project.name)}</div>
          <div className="muted small">The start of this POC's channel. Everyone on it, and their agents, sees the same thread; each request is planned and built by parallel agents.</div>
        </div>}
        {project.messages.filter((m) => m.role !== "system").map((m, i, arr) => {
          const prev = arr[i - 1];
          const grouped = !!prev && speaker(prev, me).key === speaker(m, me).key && m.ts - prev.ts < FIVE_MIN
            && !prev.meta.kind && !m.meta.kind;
          return <MessageRow key={m.id} m={m} project={project} onQuick={onQuick} last={i === arr.length - 1} grouped={grouped} me={me} />;
        })}
        {inChat.length > 0 && (
          <div className="chat-questions">
            {inChat.map((q) => <QuestionCard key={q.id} q={q} pid={project.id} />)}
          </div>
        )}
        {project.busy && <div className="typing"><span /><span /><span /></div>}
        <div ref={endRef} />
      </div>

      <div className="composer">
        {files.length > 0 && (
          <div className="pending">
            {files.map((f, i) => (
              <span key={i} className="pending-file">
                {f.name}
                <button onClick={() => setFiles(files.filter((_, j) => j !== i))}>×</button>
              </span>
            ))}
          </div>
        )}
        <div className="composer-row">
          <button className="icon-btn" title="Attach files" onClick={() => fileRef.current?.click()}>＋</button>
          <input ref={fileRef} type="file" multiple hidden onChange={(e) => setFiles((f) => [...f, ...Array.from(e.target.files ?? [])])} />
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKey}
            onPaste={onPaste}
            placeholder={empty ? `Describe the POC for #${slug(project.name)}… (drop files anywhere)` : `Message #${slug(project.name)}`}
            rows={Math.min(6, Math.max(1, text.split("\n").length))}
          />
          <button className="send" disabled={sending || (!text.trim() && !files.length)} onClick={() => send()}>
            {sending ? "…" : "Send"}
          </button>
        </div>
        <div className="composer-hint">Enter to send, Shift+Enter for a new line. Attach or drop PDFs, images, decks, spreadsheets or zips.</div>
      </div>
      {drag && <div className="dropzone">Drop files to attach</div>}
    </section>
  );
}
