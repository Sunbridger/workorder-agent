import {
  mockGetTask,
  mockGetUsers,
  mockSeedPausedRun,
  mockSendChat
} from "./mockApi";

export type User = {
  id: string;
  name: string;
  role: "developer" | "support";
  department: string;
  active: boolean;
};

export type TraceStep = {
  id: string;
  node: string;
  title: string;
  status: "done" | "active" | "warning" | "error";
  detail: string;
  tool?: string | null;
  arguments: Record<string, unknown>;
  duration_ms: number;
  meta: Record<string, unknown>;
};

export type ClarificationField = {
  key: string;
  label: string;
  placeholder: string;
  required: boolean;
};

export type Clarification = {
  question: string;
  fields: ClarificationField[];
  missing_slots?: string[];
  candidates?: Array<{ value: unknown; label: string }>;
  source_step?: string | null;
  source_message?: string | null;
};

export type PendingAction = {
  action_id: string;
  tool: string;
  arguments: Record<string, unknown>;
  title: string;
  warning: string;
  expires_at: string;
  confirm_label?: string;
  cancel_label?: string;
};

export type RouteDecision = {
  intent: string;
  confidence: number;
  missing_slots: string[];
  tool?: string | null;
  tool_arguments: Record<string, unknown>;
  steps: Array<{
    tool: string;
    arguments: Record<string, unknown>;
  }>;
  pending_decision?: "confirm" | "cancel" | null;
  pending_action_id?: string | null;
  source: string;
  reason: string;
};

export type AsyncTaskStatus = "queued" | "running" | "succeeded" | "failed";
export type AsyncTaskPhase = "queued" | "querying" | "analyzing" | "done";

export type AsyncTask = {
  task_id: string;
  status: AsyncTaskStatus;
  phase: AsyncTaskPhase;
};

export type ReviewStats = {
  total: number;
  priority: Record<string, number>;
  category: Record<string, number>;
  avg_close_hours: number | null;
};

export type ReviewTicket = {
  id: string;
  title: string;
  priority: string | null;
  category: string | null;
  updated_at: string | null;
  resolution: string | null;
};

export type ReviewResult = {
  summary: string;
  highlights: string[];
  risks: string[];
  suggestions: string[];
  source: "llm" | "rule";
  stats: ReviewStats;
  tickets: ReviewTicket[];
};

export type TaskStatusResponse = AsyncTask & {
  submitted_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  result: ReviewResult | null;
  error: string | null;
};

export type ChatResponse = {
  run_id: string;
  status:
    | "running"
    | "paused"
    | "need_clarification"
    | "need_confirmation"
    | "completed"
    | "failed"
    | "cancelled";
  answer: string;
  intent: string;
  user: User;
  route: RouteDecision;
  actions: TraceStep[];
  citations: Array<Record<string, unknown>>;
  clarification?: Clarification | null;
  pending_action?: PendingAction | null;
  async_task?: AsyncTask | null;
  plan?: unknown;
  resume_from_step?: string | null;
  attempt?: number;
};

const API_BASE = import.meta.env.VITE_API_BASE || "/api";
const USE_MOCK = import.meta.env.VITE_MOCK === "1";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...init?.headers
    },
    ...init
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `请求失败：${response.status}`);
  }
  return response.json() as Promise<T>;
}

export function getUsers(): Promise<User[]> {
  if (USE_MOCK) return mockGetUsers();
  return request<User[]>("/users");
}

export function sendChat(input: {
  message: string;
  session_id: string;
  user_id: string;
  action_id?: string;
  action_decision?: "confirm" | "cancel";
}): Promise<ChatResponse> {
  if (USE_MOCK) return mockSendChat(input);
  return request<ChatResponse>("/chat", {
    method: "POST",
    body: JSON.stringify(input)
  });
}

export function seedPausedRun(input: {
  session_id: string;
  user_id: string;
}): Promise<ChatResponse> {
  if (USE_MOCK) return mockSeedPausedRun(input);
  return request<ChatResponse>("/demo/pause", {
    method: "POST",
    body: JSON.stringify(input)
  });
}

export function getTask(taskId: string): Promise<TaskStatusResponse> {
  if (USE_MOCK) return mockGetTask(taskId);
  return request<TaskStatusResponse>(`/tasks/${encodeURIComponent(taskId)}`);
}

