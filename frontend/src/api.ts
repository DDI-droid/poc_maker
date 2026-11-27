import type { AgentToken, AuthState, Member, Project, ProjectSummary, Question } from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** Fired when the session ended (401): the app shows the login screen. */
export const onUnauthorized = new EventTarget();

async function j<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = await res.text();
    try { detail = JSON.parse(detail).detail ?? detail; } catch { /* plain text */ }
    if (res.status === 401) onUnauthorized.dispatchEvent(new Event("401"));
    throw new ApiError(res.status, String(detail));
  }
  return res.json() as Promise<T>;
}

const json = (method: string, body?: unknown): RequestInit => ({
  method, headers: { "content-type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body),
});

export const api = {
  // login and collaboration
  me: () => fetch("/api/auth/me").then(j<AuthState>),
  login: (email: string, password: string) => fetch("/api/auth/login", json("POST", { email, password })).then(j<any>),
  register: (email: string, name: string, password: string) =>
    fetch("/api/auth/register", json("POST", { email, name, password })).then(j<any>),
  logout: () => fetch("/api/auth/logout", json("POST")).then(j<any>),
  members: (id: string) => fetch(`/api/projects/${id}/members`).then(j<Member[]>),
  addMember: (id: string, email: string) => fetch(`/api/projects/${id}/members`, json("POST", { email })).then(j<Member[]>),
  removeMember: (id: string, uid: string) => fetch(`/api/projects/${id}/members/${uid}`, json("DELETE")).then(j<Member[]>),
  myAgents: () => fetch("/api/me/agents").then(j<AgentToken[]>),
  addMyAgent: (name: string) => fetch("/api/me/agents", json("POST", { name })).then(j<AgentToken & { token: string }>),
  removeMyAgent: (tid: string) => fetch(`/api/me/agents/${tid}`, json("DELETE")).then(j<any>),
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
  rename: (id: string, name: string) =>
    fetch(`/api/projects/${id}`, {
      method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }),
    }).then(j<any>),
  send: (id: string, text: string, files: File[]) => {
    const fd = new FormData();
    fd.append("text", text);
    files.forEach((f) => fd.append("files", f, f.name));
    return fetch(`/api/projects/${id}/messages`, { method: "POST", body: fd }).then(j<any>);
  },
  // Voice input: a recording in, its text out (the composer inserts it; nothing is sent).
  transcribe: (audio: Blob, filename = "speech.webm") => {
    const fd = new FormData();
    fd.append("file", audio, filename);
    return fetch("/api/transcribe", { method: "POST", body: fd }).then(j<{ text: string }>);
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
  // Each segment encoded, so names like "Invoice#1.pdf" or "a b?.png" still resolve.
  fileUrl: (id: string, path: string) => `/api/projects/${id}/files/${path.split("/").map(encodeURIComponent).join("/")}`,
  events: (id: string) => new EventSource(`/api/projects/${id}/events`),
};
