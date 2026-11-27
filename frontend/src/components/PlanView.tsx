import { Background, Controls, MarkerType, ReactFlow, type Edge, type Node } from "@xyflow/react";
import { useEffect, useMemo, useState, type ReactElement } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import type { PlanTask, Project } from "../types";
import { Empty } from "./SidePanel";

const AREA: Record<string, string> = {
  frontend: "#7c5cff", backend: "#22d3ee", data: "#34d399", ai: "#f472b6", infra: "#fbbf24", docs: "#94a3b8",
};
const STATUS_BG: Record<string, string> = {
  todo: "#141823", running: "#2a2350", waiting: "#3b2f0b", done: "#0f3b2e", failed: "#3b1414", cancelled: "#26272b",
};

function layout(tasks: (PlanTask & { wave?: number })[]) {
  const byWave = new Map<number, PlanTask[]>();
  tasks.forEach((t) => byWave.set(t.wave ?? 0, [...(byWave.get(t.wave ?? 0) ?? []), t]));
  const nodes: Node[] = [];
  byWave.forEach((col, w) => {
    col.forEach((t, i) => {
      const color = AREA[t.area] ?? "#94a3b8";
      nodes.push({
        id: t.id,
        position: { x: w * 250, y: i * 92 - ((col.length - 1) * 92) / 2 },
        data: { label: <div className="fnode"><div className="fnode-area" style={{ color }}>{t.area}</div><div className="fnode-title">{t.title}</div></div> },
        style: { background: STATUS_BG[t.status ?? "todo"] ?? "#141823", border: `1.5px solid ${color}`, borderRadius: 12, color: "#e7eaf2", width: 200, padding: 8 },
        sourcePosition: "right" as any,
        targetPosition: "left" as any,
      });
    });
  });
  const edges: Edge[] = tasks.flatMap((t) =>
    (t.depends_on ?? []).map((d) => ({
      id: `${d}-${t.id}`, source: d, target: t.id, animated: t.status === "running",
      style: { stroke: "#3d4560" }, markerEnd: { type: MarkerType.ArrowClosed, color: "#3d4560" },
    })),
  );
  return { nodes, edges };
}

export function PlanView({ project }: { project: Project }) {
  const plan = project.plan;
  const [sel, setSel] = useState<string | null>(null);
  const [full, setFull] = useState(false);
  const graph = useMemo(() => layout((plan?.tasks ?? []) as any), [plan]);
  useEffect(() => {
    if (!full) return;
    // Capture phase, stopped here: Esc closes the full-screen graph only (not the details drawer behind it).
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); setFull(false); } };
    window.addEventListener("keydown", esc, true);
    return () => window.removeEventListener("keydown", esc, true);
  }, [full]);
  if (!plan) {
    const running = project.runs.some((r) => r.stage === "plan" && r.status !== "done");
    return <Empty text={running ? "The plan agent is designing the build…" : "The plan appears here as an interactive graph."} />;
  }
  const task = plan.tasks.find((t) => t.id === sel);
  const done = plan.tasks.filter((t) => t.status === "done").length;
  const title = `Task graph · ${plan.tasks.length} tasks · ${String(plan.waves ?? "")} waves${done > 0 ? ` · ${done} done` : ""}`;
  const flow = (key: string): ReactElement => (
    <ReactFlow key={key} nodes={graph.nodes} edges={graph.edges} fitView colorMode="dark" proOptions={{ hideAttribution: true }}
      onNodeClick={(_, n) => setSel(n.id)} nodesDraggable={false} minZoom={0.3}>
      <Background color="#252b3a" gap={20} />
      <Controls showInteractive={false} />
    </ReactFlow>
  );
  const taskCard = task && (
    <div className="card hl">
      <div className="card-title">{task.title}<span className="tag soft">{task.area}</span></div>
      <p className="small">{task.description}</p>
      {task.files?.length ? <div className="small muted">files: {task.files.join(", ")}</div> : null}
      {task.depends_on?.length ? <div className="small muted">after: {task.depends_on.join(", ")}</div> : null}
    </div>
  );
  return (
    <div className="plan">
      <p className="lead">{plan.summary}</p>
      <div className="stack">
        {Object.entries(plan.stack ?? {}).map(([k, v]) => <span key={k} className="stack-item"><b>{k}</b> {String(v)}</span>)}
      </div>
      {plan.animation && (
        <video className="plan-video" src={api.fileUrl(project.id, plan.animation)} controls autoPlay muted loop />
      )}
      <div className="kv-k" style={{ marginTop: 12 }}>{title}</div>
      <div className="flow">
        <button className="flow-full" onClick={() => setFull(true)} title="Show the task graph full screen" aria-label="Full screen">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M8 3H5a2 2 0 0 0-2 2v3" /><path d="M21 8V5a2 2 0 0 0-2-2h-3" /><path d="M3 16v3a2 2 0 0 0 2 2h3" /><path d="M16 21h3a2 2 0 0 0 2-2v-3" />
          </svg>
          Full screen
        </button>
        {!full && flow("inline")}
      </div>
      {taskCard}
      {full && createPortal(
        <div className="flow-overlay" role="dialog" aria-modal="true" aria-label={title}
          onMouseDown={(e) => { if (e.target === e.currentTarget) setFull(false); }}>
          <div className="flow-overlay-head">
            <span>{title}</span>
            <span className="muted small">Click a task for its details · Esc to close</span>
            <button className="flow-close" onClick={() => setFull(false)} aria-label="Close full screen">✕</button>
          </div>
          <div className="flow-overlay-body">
            <div className="flow-overlay-graph">{flow(taskCard ? "full-with-task" : "full")}</div>
            {taskCard && <aside className="flow-overlay-task">{taskCard}</aside>}
          </div>
        </div>,
        document.body,
      )}
      {plan.architecture?.length > 0 && (
        <div className="kv">
          <div className="kv-k">Architecture</div>
          <div className="grid">
            {plan.architecture.map((a) => (
              <div key={a.name} className="card" style={{ borderColor: AREA[a.kind] ?? undefined }}>
                <div className="card-title">{a.name}<span className="tag soft">{a.kind}</span></div>
                <div className="small muted">{a.description}</div>
              </div>
            ))}
          </div>
        </div>
      )}
      {Array.isArray(plan.acceptance) && plan.acceptance.length > 0 && (
        <div className="kv">
          <div className="kv-k">Acceptance checks</div>
          <ul>{(plan.acceptance as string[]).map((a) => <li key={a}>{a}</li>)}</ul>
        </div>
      )}
    </div>
  );
}
