import { STAGES, STAGE_LABEL, type Project } from "../types";

export function StageBar({ project }: { project: Project }) {
  const current = STAGES.indexOf(project.stage);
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
      <div className={`status ${project.busy ? "busy" : ""}`}>
        {project.busy && <span className="spinner" />}
        {project.status_line}
      </div>
    </div>
  );
}
