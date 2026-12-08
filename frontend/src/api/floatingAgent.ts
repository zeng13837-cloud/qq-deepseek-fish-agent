import { apiRequest } from "./client";

export interface FloatingActionRoute {
  label: string;
  route: string;
  kind?: string;
}

export interface FloatingFaultReport {
  fault_code: string;
  severity: "INFO" | "LOW" | "MEDIUM" | "HIGH" | string;
  read_only: boolean;
  zero_token: boolean;
  sections: {
    location: string;
    blocked_stage: string;
    root_cause: string;
    fix_actions: FloatingActionRoute[];
  };
  fix_actions: FloatingActionRoute[];
  evidence: Record<string, unknown>;
  markdown_zh: string;
}

export interface FloatingGovernanceAudit {
  read_only: boolean;
  zero_token: boolean;
  checked_at: string;
  total_attention_items: number;
  summary_zh: string;
  items: Array<{
    key: string;
    title: string;
    count: number;
    route: string;
    suggestion_zh: string;
    samples?: Array<Record<string, unknown>>;
  }>;
}

export interface FloatingStatusResponse {
  ready: boolean;
  session_type: "WEB_COPILOT";
  idle_zero_token: boolean;
  read_only_guard: boolean;
  offline_fallback_available: boolean;
  budget_tripped: boolean;
  budget_reason: string;
}

export interface FloatingChatTurn {
  role: "USER" | "ASSISTANT" | string;
  content: string;
  created_at?: string;
}

export interface FloatingChatResponse {
  answer: string;
  degraded: boolean;
  zero_token_offline: boolean;
  read_only: boolean;
  session_type?: string;
  session_key?: string;
  provider_code?: string;
  model_name?: string;
  billing?: Record<string, unknown> | null;
  fault_report: FloatingFaultReport;
  governance: FloatingGovernanceAudit;
  page_guide: {
    route: string;
    page_title: string;
    purpose: string;
    steps: string[];
    actions: FloatingActionRoute[];
  };
  fix_actions: FloatingActionRoute[];
}

export const floatingAgentApi = {
  status: () => apiRequest<FloatingStatusResponse>("/api/v1/agent/floating/status"),
  diagnose: (params?: { query?: string; target_id?: string; current_route?: string }) => {
    const qs = new URLSearchParams();
    if (params?.query) qs.set("query", params.query);
    if (params?.target_id) qs.set("target_id", params.target_id);
    if (params?.current_route) qs.set("current_route", params.current_route);
    return apiRequest<FloatingFaultReport>(`/api/v1/agent/floating/diagnose?${qs}`);
  },
  governance: (staleDays = 7) =>
    apiRequest<FloatingGovernanceAudit>(
      `/api/v1/agent/floating/governance?stale_days=${staleDays}`,
    ),
  history: (sessionId = "global_floating") =>
    apiRequest<{
      session_type: string;
      session_key: string;
      turns: FloatingChatTurn[];
    }>(`/api/v1/agent/floating/history?session_id=${encodeURIComponent(sessionId)}`),
  clearHistory: (sessionId = "global_floating") =>
    apiRequest<{ cleared: boolean; session_key: string }>(
      `/api/v1/agent/floating/history?session_id=${encodeURIComponent(sessionId)}`,
      { method: "DELETE" },
    ),
  chat: (payload: {
    question: string;
    session_id?: string;
    current_route?: string;
    page_context?: Record<string, unknown>;
    target_id?: string | null;
    offline_only?: boolean;
    explicit_trigger?: boolean;
  }) =>
    apiRequest<FloatingChatResponse>("/api/v1/agent/floating/chat", {
      method: "POST",
      body: JSON.stringify({
        session_id: "global_floating",
        explicit_trigger: true,
        ...payload,
      }),
    }),
};
