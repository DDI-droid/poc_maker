import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "./api";
import type { Project } from "./types";

/** Loads a project and keeps it live: every server event triggers a (debounced) refetch. A (re)connect refetches
 *  too, a late reply for a channel you already left is dropped, and a 404 (deleted, or no longer shared with you)
 *  clears the view and sets `gone`. */
export function useProject(id: string | null) {
  const [project, setProject] = useState<Project | null>(null);
  const [connected, setConnected] = useState(false);
  const [gone, setGone] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const activeId = useRef<string | null>(id);

  const refresh = useCallback(async () => {
    if (!id) return;
    try {
      const p = await api.get(id);
      if (activeId.current === id) setProject(p);
    } catch (e) {
      if (activeId.current !== id) return;
      if (e instanceof ApiError && e.status === 404) {
        setProject(null);
        setGone(true);
      }
      /* otherwise the server is restarting; the reconnect or the next event retries */
    }
  }, [id]);

  useEffect(() => {
    activeId.current = id;
    setProject(null);
    setGone(false);
    if (!id) return;
    refresh();
    const es = api.events(id);
    const schedule = () => {
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(refresh, 120);
    };
    // After a dropped connection or a server restart, events may have been missed: refetch on every (re)connect.
    es.onopen = () => { setConnected(true); schedule(); };
    es.onerror = () => setConnected(false);
    es.onmessage = schedule;
    for (const t of ["hello", "message", "stage", "status", "question", "answer", "run", "survey", "plan", "deployment", "project", "brief", "attachment", "error"])
      es.addEventListener(t, schedule);
    return () => {
      es.close();
      window.clearTimeout(timer.current);
    };
  }, [id, refresh]);

  return { project, refresh, connected, gone };
}
