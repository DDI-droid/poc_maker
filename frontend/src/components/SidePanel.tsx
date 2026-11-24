import { useEffect, useState, type ReactElement } from "react";
import { api } from "../api";
import type { AgentRun, Attachment, Project } from "../types";
import { DeployView } from "./DeployView";
import { PlanView } from "./PlanView";
import { SurveyView } from "./SurveyView";

type Tab = "brief" | "survey" | "plan" | "agents" | "deploy" | "files";

function Section({ title, items }: { title: string; items: string[] }) {
  if (!items?.length) return null;
  return (
    <div className="kv">
      <div className="kv-k">{title}</div>
      <ul>{items.map((x) => <li key={x}>{x}</li>)}</ul>
    </div>
  );
}

function BriefView({ project }: { project: Project }) {
  const b = project.brief;
  if (!b) return <Empty text="The brief appears here once the orchestrator understands your idea." />;
  return (
    <div className="brief">
      <h2>{b.title}</h2>
      <p className="lead">{b.one_liner}</p>
      {b.problem && <div className="kv"><div className="kv-k">Problem</div><p>{b.problem}</p></div>}
      {b.users && <div className="kv"><div className="kv-k">Users</div><p>{b.users}</p></div>}
      <Section title="Core features" items={b.core_features} />
      <Section title="Data" items={b.data_sources} />
      {b.ui_style && <div className="kv"><div className="kv-k">Look & feel</div><p>{b.ui_style}</p></div>}
      <Section title="Constraints" items={b.tech_constraints} />
      <Section title="Success criteria" items={b.success_criteria} />
      <Section title="Assumptions" items={b.assumptions} />
    </div>
  );
}

function elapsed(r: AgentRun) {
  if (!r.started_at) return "";
  const s = Math.round((r.ended_at ?? Date.now() / 1000) - r.started_at);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${s % 60}s`;
}

export function AgentsView({ project }: { project: Project }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, []);
  if (!project.runs.length) return <Empty text="Parallel agent rounds (survey, planning, build) show up here live." />;
  const groups = new Map<string, AgentRun[]>();
  for (const r of project.runs) {
    const k = `${r.stage} · round ${r.round}`;
    groups.set(k, [...(groups.get(k) ?? []), r]);
  }
  return (
    <div className="rounds">
      {[...groups.entries()].reverse().map(([k, runs]) => (
        <div key={k} className="round">
          <div className="round-head">{k}<span className="muted"> · {runs.length} agent{runs.length > 1 ? "s" : ""} in parallel</span></div>
          <div className="lanes">
            {runs.map((r) => (
              <details key={r.id} className={`lane ${r.status}`}>
                <summary>
                  <span className={`pill ${r.status}`}>{r.status}</span>
                  <span className="lane-name">{r.name}</span>
                  <span className="muted small">{elapsed(r)}</span>
                </summary>
                <div className="small muted">{r.task}</div>
                {r.output && <pre className="lane-out">{r.output.slice(0, 3000)}</pre>}
              </details>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

function FileRow({ a, pid }: { a: Attachment; pid: string }) {
  const name = String(a.meta.archive_path ?? a.filename);
  return (
    <details className="file">
      <summary>
        {a.preview && <img src={api.fileUrl(pid, a.preview)} alt="" />}
        <span className="file-name" title={name}>{name}</span>
        <span className="tag soft">{a.kind}</span>
      </summary>
      <pre>{a.digest}</pre>
    </details>
  );
}

function FilesView({ project }: { project: Project }) {
  if (!project.attachments.length) return <Empty text="Files you share are read and summarised here." />;
  // Files from a zip are grouped under it (nested zips under their parent), instead of one long flat list.
  const childrenOf = (id: string) => project.attachments.filter((a) => a.meta.archive === id);
  const renderArchive = (z: Attachment) => {
    const kids = childrenOf(z.id);
    const skipped = (z.meta.skipped as string[] | undefined) ?? [];
    return (
      <details key={z.id} className="file archive" open={kids.length <= 12}>
        <summary>
          <span className="file-name" title={z.filename}>🗜️ {z.filename}</span>
          <span className="tag soft">{kids.filter((k) => k.kind !== "archive").length} files</span>
          {skipped.length > 0 && <span className="tag warn" title={skipped.join("\n")}>{skipped.length} skipped</span>}
        </summary>
        <div className="archive-children">
          {kids.map((k) => (k.kind === "archive" ? renderArchive(k) : <FileRow key={k.id} a={k} pid={project.id} />))}
        </div>
      </details>
    );
  };
  return (
    <div className="files">
      {project.attachments.filter((a) => !a.meta.archive).map((a) =>
        a.kind === "archive" ? renderArchive(a) : <FileRow key={a.id} a={a} pid={project.id} />)}
    </div>
  );
}

export function Empty({ text }: { text: string }) {
  return <div className="empty">{text}</div>;
}

export function SidePanel({ project, renderers, onCollapse }: {
  project: Project; renderers?: Partial<Record<Tab, (p: Project) => ReactElement>>; onCollapse?: () => void;
}) {
  const [tab, setTab] = useState<Tab>("brief");
  const auto: Record<string, Tab> = { survey: "survey", plan: "plan", develop: "agents", deploy: "deploy", live: "deploy" };
  useEffect(() => {
    if (auto[project.stage]) setTab(auto[project.stage]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.stage]);

  const tabs: [Tab, string, number?][] = [
    ["brief", "Brief"],
    ["survey", "Survey"],
    ["plan", "Plan"],
    ["agents", "Agents", project.runs.filter((r) => r.status === "running").length],
    ["deploy", "Deploy"],
    ["files", "Files", project.attachments.length],
  ];
  const custom = renderers?.[tab];
  return (
    <aside className="side">
      <nav className="tabs">
        {tabs.map(([t, label, n]) => (
          <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
            {label}{n ? <span className="count">{n}</span> : null}
          </button>
        ))}
        {onCollapse && <button className="collapse-btn" onClick={onCollapse} title="Collapse the details panel">»</button>}
      </nav>
      <div className="side-body">
        {custom ? custom(project) :
          tab === "brief" ? <BriefView project={project} /> :
          tab === "agents" ? <AgentsView project={project} /> :
          tab === "files" ? <FilesView project={project} /> :
          tab === "survey" ? <SurveyView project={project} /> :
          tab === "plan" ? <PlanView project={project} /> :
          <DeployView project={project} />}
      </div>
    </aside>
  );
}
