import type { Project } from "../types";
import { Empty } from "./SidePanel";

const VERDICT: Record<string, string> = { ok: "done", caution: "waiting", reject: "failed" };

function Link({ name, url }: { name: string; url?: string }) {
  return url && /^https?:/.test(url) ? <a href={url} target="_blank" rel="noreferrer">{name}</a> : <span>{name}</span>;
}

export function SurveyView({ project }: { project: Project }) {
  const s = project.survey;
  if (!s) {
    const running = project.runs.some((r) => r.stage === "survey");
    return <Empty text={running ? "Research agents are surveying existing work… watch them in the Agents tab." : "The survey of existing work and reusable components lands here."} />;
  }
  const security: any[] = s.security ?? [];
  const verdictOf = (name: string) => security.find((x) => String(x.name ?? "").toLowerCase().includes(String(name).toLowerCase().split("/").pop() ?? ""));
  return (
    <div className="survey">
      <div className="strategy">
        <span className={`strategy-tag st-${s.strategy}`}>{String(s.strategy ?? "compose").toUpperCase()}</span>
        <p>{s.recommendation}</p>
      </div>

      {s.base?.name && (
        <div className="card hl">
          <div className="kv-k">Base to adapt</div>
          <div className="card-title"><Link name={s.base.name} url={s.base.url} /></div>
          <p className="muted">{s.base.why}</p>
          {s.base.edits_needed?.length > 0 && <ul>{s.base.edits_needed.map((e: string) => <li key={e}>{e}</li>)}</ul>}
        </div>
      )}

      {s.components?.length > 0 && (
        <div className="kv">
          <div className="kv-k">Reusable components</div>
          <div className="grid">
            {s.components.map((c: any) => {
              const v = verdictOf(c.name);
              return (
                <div key={c.name} className="card">
                  <div className="card-title">
                    <Link name={c.name} url={c.url} />
                    {v && <span className={`pill ${VERDICT[v.verdict] ?? ""}`}>{v.verdict}</span>}
                  </div>
                  <div className="muted small">{c.use_for}</div>
                  {c.source && <span className="tag soft">{c.source}</span>}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {s.dpa_assets?.length > 0 && (
        <div className="kv">
          <div className="kv-k">DPA assets</div>
          <ul>{s.dpa_assets.map((a: any) => <li key={a.name}><b>{a.name}</b>: {a.use_for}</li>)}</ul>
        </div>
      )}

      {security.length > 0 && (
        <div className="kv">
          <div className="kv-k">Security scan</div>
          <div className="lanes">
            {security.map((x, i) => (
              <details key={i} className="lane">
                <summary>
                  <span className={`pill ${VERDICT[x.verdict] ?? ""}`}>{x.verdict ?? "?"}</span>
                  <span className="lane-name">{x.name}</span>
                  <span className="muted small">{x.license}</span>
                </summary>
                {x.issues?.length > 0 && <ul className="small">{x.issues.map((i: string) => <li key={i}>{i}</li>)}</ul>}
                {x.notes && <div className="small muted">{x.notes}</div>}
              </details>
            ))}
          </div>
        </div>
      )}

      {s.references?.length > 0 && (
        <div className="kv">
          <div className="kv-k">References</div>
          <ul>{s.references.map((r: any) => <li key={r.name}><Link name={r.name} url={r.url} />: <span className="muted">{r.takeaway}</span></li>)}</ul>
        </div>
      )}

      {s.risks?.length > 0 && (
        <div className="kv">
          <div className="kv-k">Risks</div>
          <ul>{s.risks.map((r: string) => <li key={r}>{r}</li>)}</ul>
        </div>
      )}

      {s.findings?.length > 0 && (
        <details className="kv">
          <summary className="kv-k">All {s.findings.length} candidates</summary>
          <table className="tbl">
            <tbody>
              {s.findings.map((f: any, i: number) => (
                <tr key={i}>
                  <td><Link name={f.name} url={f.url} /></td>
                  <td><span className="tag soft">{f.source}</span></td>
                  <td className="muted small">{f.fit}</td>
                  <td>{Number(f.score ?? 0).toFixed(2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </div>
  );
}
