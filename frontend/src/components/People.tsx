import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { AgentToken, Member, Project, User } from "../types";

/** Who works on this POC (share it by email) and "Add my agent": a token for your own agent to join the chat. */
export function People({ project, me }: { project: Project; me: User }) {
  const [open, setOpen] = useState(false);
  const [members, setMembers] = useState<Member[]>([]);
  const [agents, setAgents] = useState<AgentToken[]>([]);
  const [email, setEmail] = useState("");
  const [agentName, setAgentName] = useState("claude-code");
  const [newToken, setNewToken] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setMembers(await api.members(project.id));
      setAgents(await api.myAgents());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load people.");
    }
  }, [project.id]);
  useEffect(() => { if (open) load(); }, [open, load, project.members?.length]);

  const act = async (fn: () => Promise<unknown>) => {
    setError("");
    try { await fn(); await load(); } catch (e) { setError(e instanceof Error ? e.message : "That didn't work."); }
  };
  const isOwner = members.some((m) => m.id === me.id && m.role === "owner") || !project.owner;
  const base = window.location.origin;

  return (
    <div className="notif">
      <button className="bell" onClick={() => setOpen(!open)} title="People on this POC and their agents">
        👥 People ({1 + (project.members?.length ?? 0)})
      </button>
      {open && (
        <div className="notif-panel people-panel">
          <div className="notif-head">People on this POC<button className="link" onClick={() => setOpen(false)}>hide</button></div>
          <ul className="people-list">
            {members.map((m) => (
              <li key={m.id}>
                <span className="avatar small-avatar">{m.name.slice(0, 1).toUpperCase()}</span>
                <span className="people-name">{m.name}{m.id === me.id && " (you)"}</span>
                <span className="muted small">{m.email}</span>
                <span className={`tag ${m.role === "owner" ? "" : "soft"}`}>{m.role}</span>
                {(isOwner && m.role !== "owner") || (m.id === me.id && m.role !== "owner") ? (
                  <button className="link small" onClick={() => act(() => api.removeMember(project.id, m.id))}>
                    {m.id === me.id ? "leave" : "remove"}
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
          <form className="qanswer" onSubmit={(e) => { e.preventDefault(); if (email.trim()) act(async () => { await api.addMember(project.id, email.trim()); setEmail(""); }); }}>
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Add a colleague by email…" />
            <button disabled={!email.trim()}>Add</button>
          </form>
          <p className="muted small">Everyone here sees the same chat and can ask the POC's agent for changes; each request is planned and built by parallel agents.</p>

          <div className="notif-head">My agents</div>
          {agents.length > 0 && (
            <ul className="people-list">
              {agents.map((a) => (
                <li key={a.id}>
                  <span className="avatar small-avatar">🤖</span>
                  <span className="people-name">{me.name}'s agent ({a.name})</span>
                  <button className="link small" onClick={() => act(() => api.removeMyAgent(a.id))}>revoke</button>
                </li>
              ))}
            </ul>
          )}
          <form className="qanswer" onSubmit={(e) => { e.preventDefault(); act(async () => { const t = await api.addMyAgent(agentName.trim() || "my agent"); setNewToken(t.token); }); }}>
            <input value={agentName} onChange={(e) => setAgentName(e.target.value)} placeholder="Agent name" />
            <button>Add my agent</button>
          </form>
          {newToken && (
            <div className="token-box">
              <div className="small"><b>Give this token to your agent</b> (shown once). It can read this POC's chat and post in it as {me.name}'s agent:</div>
              <code className="token" onClick={(e) => selectAll(e.currentTarget)} title="Click to select">{newToken}</code>
              <pre className="snippet">{`curl -H "Authorization: Bearer ${newToken}" ${base}/api/projects/${project.id}
curl -H "Authorization: Bearer ${newToken}" -F text="your request" ${base}/api/projects/${project.id}/messages`}</pre>
              <button className="link small" onClick={async () => { setCopied(await copyText(newToken)); }}>
                {copied ? "Copied ✓" : "copy token"}
              </button>
              <button className="link small" onClick={() => { setNewToken(null); setCopied(false); }}>done</button>
            </div>
          )}
          {error && <div className="secret-error small">{error}</div>}
        </div>
      )}
    </div>
  );
}

/** Copy to the clipboard: the async API where the page is a secure context (HTTPS or localhost), else the older
 * execCommand route, which also works over plain http (e.g. an SSH tunnel on another port or host name). */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the fallback */
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  document.body.removeChild(ta);
  return ok;
}

function selectAll(el: HTMLElement) {
  const range = document.createRange();
  range.selectNodeContents(el);
  const sel = window.getSelection();
  sel?.removeAllRanges();
  sel?.addRange(range);
}
