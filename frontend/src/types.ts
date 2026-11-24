// Mirrors backend/pocmaker/domain.py

export type Stage = "intake" | "clarify" | "survey" | "plan" | "develop" | "deploy" | "live" | "failed";
export const STAGES: Stage[] = ["intake", "clarify", "survey", "plan", "develop", "deploy", "live"];
export const STAGE_LABEL: Record<Stage, string> = {
  intake: "Idea",
  clarify: "Clarify",
  survey: "Survey",
  plan: "Plan",
  develop: "Build",
  deploy: "Deploy",
  live: "Live",
  failed: "Failed",
};

export interface Attachment {
  id: string;
  filename: string;
  mime: string;
  kind: string;
  size: number;
  path: string;
  digest: string;
  preview: string | null;
  meta: Record<string, unknown>;
}

export interface ClarifyQuestion {
  q: string;
  options: string[];
}

export interface Message {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  attachments: string[];
  ts: number;
  meta: { kind?: string; questions?: ClarifyQuestion[]; brief?: Brief; error?: boolean; [k: string]: unknown };
}

export interface Question {
  id: string;
  asked_by: string;
  stage: Stage;
  text: string;
  options: string[];
  blocking: boolean;
  blocks: string[];
  context: string;
  kind?: "text" | "secret";
  secret_name?: string | null;
  topic?: string;
  answer: string | null;
  asked_at: number;
  answered_at: number | null;
}

export interface Brief {
  title: string;
  one_liner: string;
  problem: string;
  users: string;
  core_features: string[];
  data_sources: string[];
  ui_style: string;
  tech_constraints: string[];
  success_criteria: string[];
  assumptions: string[];
}

export interface AgentRun {
  id: string;
  stage: Stage;
  round: number;
  name: string;
  role: string;
  task: string;
  status: "queued" | "running" | "waiting" | "done" | "failed";
  output: string;
  started_at: number | null;
  ended_at: number | null;
  steps: number;
}

export interface PlanTask {
  id: string;
  title: string;
  description: string;
  area: string;
  depends_on: string[];
  status?: string;
  files?: string[];
}

export interface Plan {
  summary: string;
  architecture: { name: string; kind: string; description: string }[];
  stack: Record<string, string>;
  tasks: PlanTask[];
  animation?: string | null;
  [k: string]: unknown;
}

export interface SecretRequirement {
  name: string;
  service: string;
  purpose: string;
  status: "missing" | "provided" | "later";
  question_id: string | null;
  hint: string;
}

export interface Project {
  id: string;
  name: string;
  stage: Stage;
  busy: boolean;
  status_line: string;
  created_at: number;
  updated_at: number;
  messages: Message[];
  attachments: Attachment[];
  questions: Question[];
  clarify_rounds: number;
  brief: Brief | null;
  survey: Record<string, any> | null;
  plan: Plan | null;
  runs: AgentRun[];
  deployment: { url?: string; status?: string; mode?: string; [k: string]: unknown } | null;
  secrets?: SecretRequirement[];
  owner?: string | null;
  members?: string[];
  repo?: { url?: string; slug?: string; workspace?: string; prs?: unknown[] } | null;
  error: string | null;
}

export interface ProjectSummary {
  id: string;
  name: string;
  stage: Stage;
  busy: boolean;
  status_line: string;
  updated_at: number;
  open_questions: number;
  deployment: Project["deployment"];
  owner?: string | null;
  shared?: boolean;
}

export interface User { id: string; name: string; email: string }
export interface AuthState { auth_required: boolean; allow_signup: boolean; user: User | null }
export interface Member extends User { role: "owner" | "member" }
export interface AgentToken { id: string; name: string; created: number }
export interface Author { id: string; name: string; kind: "user" | "agent" }
