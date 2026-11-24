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

export default function App() {
  // Login (POCMAKER_AUTH_REQUIRED): null while loading; then who is signed in, if anyone.
  const [auth, setAuth] = useState<AuthState | null>(null);
  const loadMe = useCallback(async () => {
    try { setAuth(await api.me()); } catch { setAuth({ auth_required: false, allow_signup: false, user: null }); }
  }, []);
  useEffect(() => {
    loadMe();
    const out = () => setAuth((a) => (a ? { ...a, user: null } : a));
    onUnauthorized.addEventListener("401", out);
    return () => onUnauthorized.removeEventListener("401", out);
  }, [loadMe]);
  const signedOut = !!auth?.auth_required && !auth.user;
  return auth === null ? <div className="app" /> : signedOut
    ? <Login allowSignup={auth.allow_signup} onDone={loadMe} />
    : <Workspace auth={auth} onSignOut={async () => { await api.logout(); localStorage.removeItem("pocmaker.active"); await loadMe(); }} />;
}

function Workspace({ auth, onSignOut }: { auth: AuthState; onSignOut: () => void }) {
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [active, setActive] = useState<string | null>(() => localStorage.getItem("pocmaker.active"));
  const { project, connected } = useProject(active);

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
  };

  return (
    <div className="app">
      <aside className="nav">
        <div className="brand"><span className="brand-mark">◆</span> POC Maker</div>
        <button className="new" onClick={create}>＋ New POC</button>
        <div className="plist">
          {projects.map((p) => {
            const live = p.id === project?.id ? project : null;
            return (
              <button key={p.id} className={`pitem ${p.id === active ? "on" : ""}`} onClick={() => setActive(p.id)}>
                <span className="pname">{live?.name ?? p.name}</span>
                <span className="pmeta">
                  {(live?.busy ?? p.busy) && <span className="spinner tiny" />}
                  <span className={`stage-tag s-${live?.stage ?? p.stage}`}>{STAGE_LABEL[live?.stage ?? p.stage]}</span>
                  {p.open_questions > 0 && <span className="badge inline">{p.open_questions}</span>}
                </span>
              </button>
            );
          })}
        </div>
        <div className="nav-foot muted small">
          {active ? (connected ? "● live" : "○ reconnecting") : ""}
          {auth.user && (
            <div className="me">
              <span className="avatar small-avatar">{auth.user.name.slice(0, 1).toUpperCase()}</span>
              <span className="me-name">{auth.user.name}</span>
              <button className="link small" onClick={onSignOut}>Sign out</button>
            </div>
          )}
        </div>
      </aside>

      {project ? (
        <main className="main">
          <header className="top">
            <div className="title">
              <span className="ptitle">{project.name}</span>
              {project.deployment?.url && (
                <a className="live-link" href={String(project.deployment.url)} target="_blank" rel="noreferrer">● Open live POC</a>
              )}
            </div>
            <div className="top-actions">
              {auth.user && <People project={project} me={auth.user} />}
              <Notifications project={project} />
            </div>
          </header>
          <StageBar project={project} />
          <div className="work">
            <Chat project={project} />
            <SidePanel project={project} />
          </div>
        </main>
      ) : (
        <main className="main landing">
          <div className="hero">
            <div className="hero-mark">◆</div>
            <h1>POC Maker</h1>
            <p>From an idea, sketch or deck to a working, deployed proof-of-concept.</p>
            <button className="new big" onClick={create}>＋ Start a new POC</button>
          </div>
        </main>
      )}
    </div>
  );
}
