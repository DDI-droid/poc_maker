import { useCallback, useEffect, useState } from "react";
import { api, onUnauthorized } from "./api";
import { Chat } from "./components/Chat";
import { Login } from "./components/Login";
import { Notifications } from "./components/Notifications";
import { People } from "./components/People";
import { SidePanel } from "./components/SidePanel";
import { StageBar } from "./components/StageBar";
import { STAGE_LABEL, type AuthState, type ProjectSummary } from "./types";
import { useProject } from "./useProject";
import { slug, tint } from "./util";

export default function App() {
  // Login (POCMAKER_AUTH_REQUIRED): null while loading; then who is signed in, if anyone.
  const [auth, setAuth] = useState<AuthState | null>(null);
  // If the check fails (server restarting), keep waiting and retry: never guess "login is off".
  const loadMe = useCallback(async () => {
    try { setAuth(await api.me()); return true; } catch { return false; }
  }, []);
  useEffect(() => {
    let stopped = false;
    let retry: number | undefined;
    const attempt = async () => {
      if (!(await loadMe()) && !stopped) retry = window.setTimeout(attempt, 2000);
    };
    attempt();
    // Session ended: drop the user now, and re-check (the server may have turned login on since the page loaded).
    const out = () => { setAuth((a) => (a ? { ...a, user: null } : a)); loadMe(); };
    onUnauthorized.addEventListener("401", out);
    return () => { stopped = true; window.clearTimeout(retry); onUnauthorized.removeEventListener("401", out); };
  }, [loadMe]);
  const signedOut = !!auth?.auth_required && !auth.user;
  return auth === null ? <div className="app" /> : signedOut
    ? <Login allowSignup={auth.allow_signup} onDone={loadMe} />
    : <Workspace auth={auth} onSignOut={async () => { await api.logout(); localStorage.removeItem("pocmaker.active"); await loadMe(); }} />;
}

function Workspace({ auth, onSignOut }: { auth: AuthState; onSignOut: () => void }) {
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [active, setActive] = useState<string | null>(() => localStorage.getItem("pocmaker.active"));
  const { project, connected, gone } = useProject(active);
  useEffect(() => {
    // The POC was deleted, or you were removed from it: back to the landing page.
    if (gone) { setActive(null); localStorage.removeItem("pocmaker.active"); }
  }, [gone]);

  const reload = useCallback(async () => {
    try {
      setProjects(await api.list());
    } catch {
      /* backend restarting */
    }
  }, []);
  useEffect(() => {
    reload();
    const t = setInterval(reload, 5000);
    return () => clearInterval(t);
  }, [reload]);
  useEffect(() => {
    if (active) localStorage.setItem("pocmaker.active", active);
  }, [active]);

  const create = async () => {
    const p = await api.create();
    await reload();
    setActive(p.id);
    setNavOpen(false);
  };
  // Details (brief, survey, plan graph, agents, deploy, files) beside the channel; both side panels collapse and
  // remember it.
  const [details, setDetails] = usePersisted("pocmaker.details", window.innerWidth > 1180);
  const [navCollapsed, setNavCollapsed] = usePersisted("pocmaker.navCollapsed", false);
  const [navOpen, setNavOpen] = useState(false);
  const me = auth.user;
  const repoUrl = (project?.repo as { url?: string } | null | undefined)?.url;

  return (
    <div className={`app ${navOpen ? "nav-open" : ""} ${navCollapsed ? "nav-collapsed" : ""}`}>
      <nav className="rail" aria-label="Workspaces">
        <button className="rail-icon rail-home on" onClick={() => setNavCollapsed(!navCollapsed)}
          title={navCollapsed ? "Show channels" : "POC Maker · DPA workspace (click to hide channels)"}>◆</button>
        <div className="rail-sep" />
        <button className="rail-icon rail-add" onClick={create} title="New channel (a new POC)">＋</button>
        {navCollapsed && <button className="rail-icon rail-expand" onClick={() => setNavCollapsed(false)} title="Show channels">»</button>}
      </nav>
      <aside className="nav">
        <div className="ws">
          <div className="ws-text">
            <div className="brand">POC Maker</div>
            <div className="ws-sub">DPA workspace</div>
          </div>
          <button className="collapse-btn" onClick={() => setNavCollapsed(true)} title="Collapse the channel list">«</button>
        </div>
        <div className="nav-section">Text channels <span className="nav-count" title="Channels">{projects.length}</span>
          <button className="nav-add" onClick={create} title="New channel">＋</button></div>
        <div className="plist">
          {projects.map((p) => {
            const live = p.id === project?.id ? project : null;
            const stage = live?.stage ?? p.stage;
            return (
              <button key={p.id} className={`chan ${p.id === active ? "on" : ""}`}
                onClick={() => { setActive(p.id); setNavOpen(false); }} title={`${live?.name ?? p.name} · ${STAGE_LABEL[stage]}`}>
                <span className="hash">#</span>
                <span className="chan-label">{slug(live?.name ?? p.name)}</span>
                {(live?.busy ?? p.busy) && <span className="spinner tiny" />}
                {p.open_questions > 0 && <span className="badge inline">{p.open_questions}</span>}
                <span className={`stage-dot s-${stage}`} />
              </button>
            );
          })}
          {projects.length === 0 && <div className="nav-empty">No channels yet. Each POC gets its own channel.</div>}
        </div>
        <div className="nav-foot">
          {active && <div className="conn">{connected ? "● live" : "○ reconnecting"}</div>}
          <div className="me">
            <span className="avatar person" style={{ background: tint(me?.name ?? "You") }}>{(me?.name ?? "You").slice(0, 1).toUpperCase()}</span>
            <div className="me-text">
              <span className="me-name">{me?.name ?? "Local mode"}</span>
              <span className="me-mail">{me?.email ?? "login is off"}</span>
            </div>
            {me && <button className="link small" onClick={onSignOut}>Sign out</button>}
          </div>
        </div>
      </aside>
      <div className="nav-scrim" onClick={() => setNavOpen(false)} />

      {project ? (
        <main className="main">
          <header className="chan-head">
            <button className="icon-btn nav-toggle" onClick={() => setNavOpen(true)} title="Channels">☰</button>
            <div className="chan-title">
              <div className="chan-name"><span className="hash">#</span>{slug(project.name)}</div>
              <span className="chan-divider" />
              <div className="chan-sub">{project.brief?.one_liner || project.name}</div>
            </div>
            <div className="top-actions">
              {project.deployment?.url && project.deployment?.status === "running" && (
                <a className="live-link" href={String(project.deployment.url)} target="_blank" rel="noreferrer">● Open live POC</a>
              )}
              {repoUrl && <a className="repo-link" href={repoUrl} target="_blank" rel="noreferrer">⎇ Bitbucket</a>}
              {me && <People project={project} me={me} />}
              <Notifications project={project} />
              <button className={`pill-btn ${details ? "on" : ""}`} onClick={() => setDetails(!details)} title="Brief, survey, plan, agents, deploy, files">
                Details
              </button>
            </div>
          </header>
          <StageBar project={project} />
          <div className={`work ${details ? "with-details" : ""}`}>
            <Chat project={project} me={me} />
            {details && <SidePanel project={project} onCollapse={() => setDetails(false)} />}
          </div>
        </main>
      ) : (
        <main className="main landing">
          <button className="icon-btn nav-toggle floating" onClick={() => setNavOpen(true)} title="Channels">☰</button>
          <div className="hero">
            <div className="hero-mark">◆</div>
            <h1>POC Maker</h1>
            <p>From an idea, sketch or deck to a working, deployed proof-of-concept. Each POC is a channel: your team and
              their agents work in it together, and every request is planned and built by parallel agents.</p>
            <button className="new big" onClick={create}>＋ New channel</button>
          </div>
        </main>
      )}
    </div>
  );
}

/** A boolean UI preference kept in localStorage (falls back to `initial` when storage is unavailable). */
function usePersisted(key: string, initial: boolean): [boolean, (v: boolean) => void] {
  const [value, setValue] = useState<boolean>(() => {
    try {
      const saved = localStorage.getItem(key);
      return saved === null ? initial : saved === "1";
    } catch {
      return initial;
    }
  });
  useEffect(() => {
    try { localStorage.setItem(key, value ? "1" : "0"); } catch { /* private mode: keep it in memory */ }
  }, [key, value]);
  return [value, setValue];
}
