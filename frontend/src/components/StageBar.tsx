import { STAGES, STAGE_LABEL, type Project } from "../types";

export function StageBar({ project }: { project: Project }) {
  const current = STAGES.indexOf(project.stage);
  // Only real progress shows here. The first-step hint lives in the chat itself (older POCs saved it as their
  // status line, so it is filtered out too).
  const line = project.status_line?.startsWith("Describe the POC you want") ? "" : project.status_line;
  return (
    <div className="stagebar">
      <ol>
        {STAGES.map((s, i) => {
          const state = i < current ? "done" : i === current ? (project.busy ? "active" : "current") : "todo";
          return (
            <li key={s} className={`stage ${state}`}>
              <span className="dot">{i < current ? "✓" : i + 1}</span>
              <span className="label">{STAGE_LABEL[s]}</span>
            </li>
          );
        })}
      </ol>
      {line && (
        <div className={`status ${project.busy ? "busy" : ""}`}>
          {project.busy && <span className="spinner" />}
          {line}
        </div>
      )}
    </div>
  );
}
