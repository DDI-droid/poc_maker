import { useEffect, useState, type ReactElement } from "react";
import { api } from "../api";
import type { AgentRun, Project } from "../types";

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

function FilesView({ project }: { project: Project }) {
  if (!project.attachments.length) return <Empty text="Files you share are read and summarised here." />;
  return (
    <div className="files">
      {project.attachments.map((a) => (
        <details key={a.id} className="file">
          <summary>
            {a.preview && <img src={api.fileUrl(project.id, a.preview)} alt="" />}
            <span>{a.filename}</span>
            <span className="tag soft">{a.kind}</span>
          </summary>
          <pre>{a.digest}</pre>
        </details>
      ))}
    </div>
  );
}

function JsonView({ value, empty }: { value: unknown; empty: string }) {
  if (!value) return <Empty text={empty} />;
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}

export function Empty({ text }: { text: string }) {
  return <div className="empty">{text}</div>;
}

export function SidePanel({ project, renderers }: { project: Project; renderers?: Partial<Record<Tab, (p: Project) => ReactElement>> }) {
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
      </nav>
      <div className="side-body">
        {custom ? custom(project) :
          tab === "brief" ? <BriefView project={project} /> :
          tab === "agents" ? <AgentsView project={project} /> :
          tab === "files" ? <FilesView project={project} /> :
          tab === "survey" ? <JsonView value={project.survey} empty="The survey of existing work and reusable components lands here." /> :
          tab === "plan" ? <JsonView value={project.plan} empty="The plan appears here as an interactive graph." /> :
          <JsonView value={project.deployment} empty="Once built, the POC is containerised and deployed on this machine." />}
      </div>
    </aside>
  );
}
