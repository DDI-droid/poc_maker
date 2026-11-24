import { useEffect, useRef, useState, type ClipboardEvent, type DragEvent, type KeyboardEvent } from "react";
import { api } from "../api";
import type { Attachment, Author, Message, Project } from "../types";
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

function Bubble({ m, project, onQuick, last }: { m: Message; project: Project; onQuick: (t: string) => void; last: boolean }) {
  const atts = project.attachments.filter((a) => m.attachments.includes(a.id));
  const author = m.role === "user" ? (m.meta.author as Author | undefined) : undefined;  // shared POCs: who said it
  return (
    <div className={`bubble ${m.role} ${m.meta.error ? "error" : ""}`}>
      {m.role === "assistant" && <div className="avatar">◆</div>}
      <div className="bubble-body">
        {author && (
          <div className={`author ${author.kind}`}>{author.kind === "agent" ? "🤖 " : ""}{author.name}</div>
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

export function Chat({ project }: { project: Project }) {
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
        {project.messages.filter((m) => m.role !== "system").map((m, i, arr) => (
          <Bubble key={m.id} m={m} project={project} onQuick={onQuick} last={i === arr.length - 1} />
        ))}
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
            placeholder={empty ? "Describe your idea… (drop files anywhere)" : "Reply, or ask for a change…"}
            rows={Math.min(6, Math.max(1, text.split("\n").length))}
          />
          <button className="send" disabled={sending || (!text.trim() && !files.length)} onClick={() => send()}>
            {sending ? "…" : "↑"}
          </button>
        </div>
      </div>
      {drag && <div className="dropzone">Drop files to attach</div>}
    </section>
  );
}
