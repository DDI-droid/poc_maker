import type { Project } from "../types";
import { Empty } from "./SidePanel";

export function DeployView({ project }: { project: Project }) {
  const d = project.deployment;
  const integ = (project.plan as any)?.integration;
  if (!d) {
    return <Empty text={project.stage === "deploy" ? "Containerising and starting the POC…" : "Once built, the POC is containerised and deployed on this machine."} />;
  }
  const running = d.status === "running";
  return (
    <div className="deploy">
      <div className={`deploy-hero ${running ? "ok" : "bad"}`}>
        <div className="deploy-state">{running ? "● Live" : "✕ Not running"}</div>
        <div className="muted small">{d.mode === "docker" ? `Docker · ${d.container}` : "Local process (install Docker in WSL for containers)"}</div>
        {d.url && running && <a className="new big" href={String(d.url)} target="_blank" rel="noreferrer">Open the POC ↗</a>}
        {d.deployed_at ? <div className="muted small">deployed {new Date(Number(d.deployed_at) * 1000).toLocaleString()}</div> : null}
      </div>
      {running && d.url && (
        <div className="preview">
          <iframe src={String(d.url)} title="POC preview" />
        </div>
      )}
      {integ && (
        <div className="kv">
          <div className="kv-k">Integration check · {integ.status}</div>
          <p className="small">{integ.summary}</p>
          {integ.remaining?.length > 0 && <ul className="small">{integ.remaining.map((r: string) => <li key={r}>{r}</li>)}</ul>}
        </div>
      )}
      {d.logs && (
        <div className="kv">
          <div className="kv-k">Logs</div>
          <pre className="json">{String(d.logs)}</pre>
        </div>
      )}
    </div>
  );
}
