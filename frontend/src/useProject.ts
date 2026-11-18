import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Project } from "./types";

/** Loads a project and keeps it live: every server event triggers a (debounced) refetch. */
export function useProject(id: string | null) {
  const [project, setProject] = useState<Project | null>(null);
  const [connected, setConnected] = useState(false);
  const timer = useRef<number | undefined>(undefined);

  const refresh = useCallback(async () => {
    if (!id) return;
    try {
      setProject(await api.get(id));
    } catch {
      /* project deleted or server restarting; the next event retries */
    }
  }, [id]);

  useEffect(() => {
    setProject(null);
    if (!id) return;
    refresh();
    const es = api.events(id);
    const schedule = () => {
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(refresh, 120);
    };
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    es.onmessage = schedule;
    for (const t of ["message", "stage", "status", "question", "answer", "run", "survey", "plan", "deployment", "project", "brief", "attachment", "error"])
      es.addEventListener(t, schedule);
    return () => {
      es.close();
      window.clearTimeout(timer.current);
    };
  }, [id, refresh]);

  return { project, refresh, connected };
}
