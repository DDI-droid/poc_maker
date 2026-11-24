import { useEffect, useRef, useState, type ClipboardEvent, type DragEvent, type KeyboardEvent } from "react";
import { api } from "../api";
import { nameTint, slug, tint } from "../util";
import type { Attachment, Author, Message, Project, User } from "../types";
import { MAX_RECORDING_S, useDictation } from "../useDictation";
import { Markdown } from "./Markdown";
import { QuestionCard } from "./Notifications";

/** Put dictated words at the cursor (replacing a selection), with a space on either side where needed. */
function insertAt(cur: string, start: number, end: number, words: string): { text: string; caret: number } {
  const before = cur.slice(0, start);
  const after = cur.slice(end);
  const head = before + (before && !/\s$/.test(before) ? " " : "") + words;
  return { text: head + (after && !/^\s/.test(after) ? " " : "") + after, caret: head.length };
}

const clock = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

function MicIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="9" y="2" width="6" height="12" rx="3" />
      <path d="M5 11a7 7 0 0 0 14 0M12 18v4M8 22h8" />
    </svg>
  );
}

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

/** Who wrote the POC's earlier, unsigned messages (sent before login was on): its owner if we know them. */
type Legacy = { owner?: string | null; ownerName: string | null };

function speaker(m: Message, me: User | null, legacy: Legacy): { key: string; name: string; kind: "bot" | "agent" | "person" } {
  if (m.role === "assistant") return { key: "bot", name: "PoC Studio", kind: "bot" };
  const a = m.meta.author as Author | undefined;  // shared POCs: a colleague, or their agent
  if (a) return { key: `${a.kind}:${a.id}:${a.name}`, name: a.name, kind: a.kind === "agent" ? "agent" : "person" };
  if (!me) return { key: "me", name: "You", kind: "person" };  // login is off: everything is yours
  if (legacy.owner === me.id) return { key: "legacy", name: me.name, kind: "person" };
  if (legacy.owner) return { key: "legacy", name: legacy.ownerName ?? "POC owner", kind: "person" };
  return { key: "legacy", name: "Earlier user", kind: "person" };
}

function MessageRow({ m, project, onQuick, last, grouped, me, legacy }: {
  m: Message; project: Project; onQuick: (t: string) => void; last: boolean; grouped: boolean; me: User | null; legacy: Legacy;
}) {
  const atts = project.attachments.filter((a) => m.attachments.includes(a.id));
  const who = speaker(m, me, legacy);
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
  const [sendError, setSendError] = useState("");
  const [drag, setDrag] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  // Dictated words land in the message box at the cursor; the person reads them and sends (never auto-sent).
  const dictation = useDictation((words) => {
    const ta = inputRef.current;
    const cur = ta?.value ?? "";
    const start = Math.min(ta?.selectionStart ?? cur.length, cur.length);
    const end = Math.min(ta?.selectionEnd ?? cur.length, cur.length);
    const next = insertAt(cur, start, end, words);
    setText(next.text);
    requestAnimationFrame(() => {
      ta?.focus();
      ta?.setSelectionRange(next.caret, next.caret);
    });
  });
  const recording = dictation.phase === "recording";
  const micTitle = dictation.unavailable ?? (recording ? "Stop recording" : "Voice input: click to record, click again to stop");

  useEffect(() => {
    // Braces matter: newer Chrome returns a Promise from scrollIntoView, and an effect that returns it makes React
    // call it as a cleanup function ("destroy is not a function"), blanking the whole page on the next message.
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [project.messages.length]);

  const send = async (override?: string) => {
    const body = (override ?? text).trim();
    if (!body && files.length === 0) return;
    setSending(true);
    setSendError("");
    try {
      await api.send(project.id, body, override ? [] : files);
      if (!override) {
        setText("");
        setFiles([]);
      }
    } catch (e) {
      // The typed text and files stay in the box, so sending again is one click.
      setSendError(`Couldn't send: ${e instanceof Error ? e.message.slice(0, 200) : "network error"}`);
    } finally {
      setSending(false);
    }
  };

  // Messages sent before login was turned on carry no author: name the POC's owner rather than the viewer.
  const hasUnsigned = project.messages.some((m) => m.role === "user" && !m.meta.author);
  const [ownerName, setOwnerName] = useState<string | null>(null);
  useEffect(() => {
    setOwnerName(null);
    if (!me || !hasUnsigned || !project.owner || project.owner === me.id) return;
    let live = true;
    api.members(project.id)
      .then((ms) => { if (live) setOwnerName(ms.find((x) => x.role === "owner")?.name ?? null); })
      .catch(() => { /* keep the generic label */ });
    return () => { live = false; };
  }, [project.id, project.owner, me, hasUnsigned]);
  const legacy: Legacy = { owner: project.owner, ownerName };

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
          const grouped = !!prev && speaker(prev, me, legacy).key === speaker(m, me, legacy).key && m.ts - prev.ts < FIVE_MIN
            && !prev.meta.kind && !m.meta.kind;
          return <MessageRow key={m.id} m={m} project={project} onQuick={onQuick} last={i === arr.length - 1} grouped={grouped} me={me} legacy={legacy} />;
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
          <button
            type="button"
            className={`icon-btn mic ${dictation.phase}${dictation.unavailable ? " off" : ""}`}
            title={micTitle}
            aria-label={micTitle}
            aria-pressed={recording}
            aria-disabled={!!dictation.unavailable}
            disabled={dictation.phase === "starting" || dictation.phase === "transcribing"}
            onClick={dictation.toggle}
          >
            {recording ? <><span className="mic-stop" />{dictation.seconds}s</> : <MicIcon />}
          </button>
          <textarea
            ref={inputRef}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKey}
            onPaste={onPaste}
            placeholder={`Message #${slug(project.name)}`}
            rows={Math.min(6, Math.max(1, text.split("\n").length))}
          />
          <button className="send" disabled={sending || (!text.trim() && !files.length)} onClick={() => send()}>
            {sending ? "…" : "Send"}
          </button>
        </div>
        {sendError && (
          <div className="composer-hint voice-error" role="alert">
            {sendError}
            <button type="button" className="link-btn" aria-label="Dismiss" onClick={() => setSendError("")}>×</button>
          </div>
        )}
        {recording ? (
          <div className="composer-hint voice-status" role="status">
            <span className="rec-dot" />Recording {clock(dictation.seconds)} / {clock(MAX_RECORDING_S)}. Click the mic again to stop.
          </div>
        ) : dictation.phase === "transcribing" ? (
          <div className="composer-hint voice-status" role="status"><span className="spinner" />Transcribing…</div>
        ) : dictation.error ? (
          <div className="composer-hint voice-error" role="alert">
            {dictation.error}
            {dictation.canRetry && <button type="button" className="link-btn" onClick={dictation.retry}>Retry</button>}
            <button type="button" className="link-btn" aria-label="Dismiss" onClick={dictation.dismiss}>×</button>
          </div>
        ) : (
          <div className="composer-hint">Enter to send, Shift+Enter for a new line. Attach or drop PDFs, images, decks, spreadsheets or zips.{dictation.unavailable ? "" : " Use the mic to dictate."}</div>
        )}
      </div>
      {drag && <div className="dropzone">Drop files to attach</div>}
    </section>
  );
}
