import type { Project, ProjectSummary, Question } from "./types";

async function j<T>(res: Response): Promise<T> {
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.json() as Promise<T>;
}

export const api = {
  health: () => fetch("/api/health").then(j<any>),
  list: () => fetch("/api/projects").then(j<ProjectSummary[]>),
  create: (name?: string) =>
    fetch("/api/projects", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ name }),
    }).then(j<Project>),
  get: (id: string) => fetch(`/api/projects/${id}`).then(j<Project>),
  remove: (id: string) => fetch(`/api/projects/${id}`, { method: "DELETE" }).then(j<any>),
  send: (id: string, text: string, files: File[]) => {
    const fd = new FormData();
    fd.append("text", text);
    files.forEach((f) => fd.append("files", f, f.name));
    return fetch(`/api/projects/${id}/messages`, { method: "POST", body: fd }).then(j<any>);
  },
  answer: (id: string, qid: string, answer: string) =>
    fetch(`/api/projects/${id}/questions/${qid}/answer`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ answer }),
    }).then(j<Question>),
  // Keys for the POC: the value goes only to the key store, never into answers or chat.
  setSecret: (id: string, name: string, value: string) =>
    fetch(`/api/projects/${id}/secrets/${encodeURIComponent(name)}`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ value }),
    }).then(j<any>),
  secretLater: (id: string, name: string) =>
    fetch(`/api/projects/${id}/secrets/${encodeURIComponent(name)}/later`, { method: "POST" }).then(j<any>),
  removeSecret: (id: string, name: string) =>
    fetch(`/api/projects/${id}/secrets/${encodeURIComponent(name)}`, { method: "DELETE" }).then(j<any>),
  fileUrl: (id: string, path: string) => `/api/projects/${id}/files/${path}`,
  events: (id: string) => new EventSource(`/api/projects/${id}/events`),
};
