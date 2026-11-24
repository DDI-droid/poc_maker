import { api } from "../api";
import type { Project } from "../types";
import { SecretForm } from "./Notifications";
import { Empty } from "./SidePanel";

function KeysPanel({ project }: { project: Project }) {
  const keys = project.secrets ?? [];
  if (!keys.length) return null;
  return (
    <div className="kv keys">
      <div className="kv-k">Keys this POC needs</div>
      <p className="muted small">Your own keys for this POC only. Stored on this machine, never shown again, never sent
        to the build agents; PoC Studio never uses its own keys for the apps it builds. Saving a key restarts the POC with it.</p>
      {keys.map((k) => (
        <div className="key-row" key={k.name}>
          <div className="key-head">
            <strong>{k.service}</strong> <code>{k.name}</code>
            <span className={`tag ${k.status === "provided" ? "ok" : "warn"}`}>
              {k.status === "provided" ? `added ${k.hint}` : k.status === "later" ? "waiting (later)" : "missing"}
            </span>
          </div>
          {k.purpose && <div className="muted small">{k.purpose}</div>}
          <SecretForm pid={project.id} name={k.name} allowLater={false} cta={k.status === "provided" ? "Replace" : "Save key"} />
          {k.status === "provided" && (
            <button className="link small" onClick={() => api.removeSecret(project.id, k.name)}>Remove key</button>
          )}
        </div>
      ))}
    </div>
  );
}

export function DeployView({ project }: { project: Project }) {
  const d = project.deployment;
  const integ = (project.plan as any)?.integration;
  if (!d) {
    return <>
      <Empty text={project.stage === "deploy" ? "Containerising and starting the POC…" : "Once built, the POC is containerised and deployed on this machine."} />
      <KeysPanel project={project} />
    </>;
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
      <KeysPanel project={project} />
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
