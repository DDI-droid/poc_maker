import { useCallback, useEffect, useState } from "react";
import { api, onUnauthorized } from "./api";
import { Chat } from "./components/Chat";
import { Login } from "./components/Login";
import { Notifications } from "./components/Notifications";
import { People } from "./components/People";
import { EdgeHandle } from "./components/EdgeHandle";
import { NameEditor } from "./components/NameEditor";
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
  const [renaming, setRenaming] = useState<string | null>(null);  // "title" (header) or a channel id (list)
  const rename = async (id: string, name: string) => {
    try {
      await api.rename(id, name);
    } catch (e) {
      window.alert(`Couldn't rename: ${(e as Error).message}`);
    }
    await reload();
  };
  const removeChannel = async (id: string, name: string) => {
    if (!window.confirm(`Delete #${name}?\n\nThis stops its build and its running app, and removes its chat and files `
      + "from PoC Studio. Its Bitbucket repo, if it has one, is kept.")) return;
    try {
      await api.remove(id);
    } catch (e) {
      window.alert(`Couldn't delete #${name}: ${(e as Error).message}`);
      return;
    }
    if (id === active) { setActive(null); localStorage.removeItem("pocmaker.active"); }
    await reload();
  };
  // Two side panels, each with a handle («/») at the vertical middle of its edge, there at every window size: the
  // channel list on the left, details (brief, survey, plan, agents, deploy, files) on the right. Wide windows: they
  // sit beside the chat and the choice is remembered. Narrow windows: they slide in over it.
  const narrow = useNarrow();
  const [details, setDetails] = usePersisted("pocmaker.details", window.innerWidth > 1180);
  const [navCollapsed, setNavCollapsed] = usePersisted("pocmaker.navCollapsed", false);
  const [navOpen, setNavOpen] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);  // narrow windows only
  const navShown = narrow ? navOpen : !navCollapsed;
  const detailsShown = narrow ? detailsOpen : details;
  const toggleNav = () => (narrow ? setNavOpen(!navOpen) : setNavCollapsed(!navCollapsed));
  const toggleDetails = () => (narrow ? setDetailsOpen(!detailsOpen) : setDetails(!details));
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { setNavOpen(false); setDetailsOpen(false); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const me = auth.user;
  const repoUrl = (project?.repo as { url?: string } | null | undefined)?.url;
  const navHandle = (
    <EdgeHandle side="left" open={navShown} onClick={toggleNav} label={navShown ? "Hide channel list" : "Show channel list"} />
  );
  const detailsTitle = "details: brief, survey, plan, agents, deploy, files";

  return (
    <div className={`app ${navOpen ? "nav-open" : ""} ${navCollapsed ? "nav-collapsed" : ""}`}>
      <nav className="rail" aria-label="Workspaces">
        <div className="rail-icon rail-home on" title="PoC Studio · DPA workspace">◆</div>
        <div className="rail-sep" />
        <button className="rail-icon rail-add" onClick={create} title="New channel (a new POC)">＋</button>
      </nav>
      <aside className="nav">
        <div className="ws">
          <div className="ws-text">
            <div className="brand">PoC Studio</div>
            <div className="ws-sub">DPA workspace</div>
          </div>
        </div>
        <div className="nav-section">Text channels <span className="nav-count" title="Channels">{projects.length}</span>
          <button className="nav-add" onClick={create} title="New channel">＋</button></div>
        <div className="plist">
          {projects.map((p) => {
            const live = p.id === project?.id ? project : null;
            const stage = live?.stage ?? p.stage;
            const name = slug(live?.name ?? p.name);
            const canDelete = !auth.auth_required || (!!p.owner && p.owner === me?.id);
            return (
              <div key={p.id} className="chan-wrap">
                {renaming === p.id ? (
                  <div className="chan editing"><span className="hash">#</span>
                    <NameEditor value={live?.name ?? p.name} onSave={(n) => rename(p.id, n)} onDone={() => setRenaming(null)} />
                  </div>
                ) : (
                  <button className={`chan ${p.id === active ? "on" : ""}`}
                    onClick={() => { setActive(p.id); setNavOpen(false); }} onDoubleClick={() => setRenaming(p.id)}
                    title={`${live?.name ?? p.name} · ${STAGE_LABEL[stage]} (double-click to rename)`}>
                    <span className="hash">#</span>
                    <span className="chan-label">{name}</span>
                    {(live?.busy ?? p.busy) && <span className="spinner tiny" />}
                    {p.open_questions > 0 && <span className="badge inline">{p.open_questions}</span>}
                    <span className={`stage-dot s-${stage}`} />
                  </button>
                )}
                {renaming !== p.id && (
                  <div className="chan-actions">
                    <button className="chan-edit" onClick={() => setRenaming(p.id)} title={`Rename #${name}`} aria-label={`Rename #${name}`}>
                      <PencilIcon />
                    </button>
                    {canDelete && (
                      <button className="chan-del" onClick={() => removeChannel(p.id, name)} title={`Delete #${name}`} aria-label={`Delete #${name}`}>
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <path d="M3 6h18" /><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" /><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
                        </svg>
                      </button>
                    )}
                  </div>
                )}
              </div>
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
            <div className="chan-title">
              {renaming === "title" ? (
                <div className="chan-name editing"><span className="hash">#</span>
                  <NameEditor value={project.name} onSave={(n) => rename(project.id, n)} onDone={() => setRenaming(null)} />
                </div>
              ) : (
                <button className="chan-name editable" onClick={() => setRenaming("title")} title="Rename this channel">
                  <span className="hash">#</span>{slug(project.name)}<PencilIcon />
                </button>
              )}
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
            </div>
          </header>
          <StageBar project={project} />
          <div className={`work ${detailsShown && !narrow ? "with-details" : ""}`}>
            {navHandle}
            <Chat project={project} me={me} />
            {detailsShown
              ? <SidePanel project={project} className={narrow ? "drawer" : ""}
                  handle={<EdgeHandle side="right" open onClick={toggleDetails} label="Hide details" title={`Hide ${detailsTitle}`} />} />
              : <EdgeHandle side="right" open={false} onClick={toggleDetails} label="Show details" title={`Show ${detailsTitle}`} />}
          </div>
          {narrow && detailsOpen && <div className="details-scrim" onClick={() => setDetailsOpen(false)} />}
        </main>
      ) : (
        <main className="main landing">
          {navHandle}
          <div className="hero">
            <div className="hero-mark">◆</div>
            <h1>PoC Studio</h1>
            <p>From an idea, sketch or deck to a working, deployed proof-of-concept. Each POC is a channel: your team and
              their agents work in it together, and every request is planned and built by parallel agents.</p>
            <button className="new big" onClick={create}>＋ New channel</button>
          </div>
        </main>
      )}
    </div>
  );
}

function PencilIcon() {
  return (
    <svg className="pencil" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 20h9" /><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
    </svg>
  );
}

/** True when the window is narrow enough (<= 900px) that side panels slide in over the chat. */
function useNarrow(): boolean {
  const query = "(max-width: 900px)";
  const [narrow, setNarrow] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const m = window.matchMedia(query);
    const on = () => setNarrow(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return narrow;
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
