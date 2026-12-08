import { apiRequest } from "./client";

export type PromptMode = "GROUP" | "PRIVATE";
export type TodoStatus = "DRAFT" | "IN_PROGRESS" | "DONE" | "CANCELLED";
export type ProposalActionType =
  | "SET_ESSENCE"
  | "PUBLISH_ANNOUNCEMENT"
  | "GROUP_INTRO_DRAFT"
  | "EXPORT_CONSENSUS_DOC"
  | "ORGANIZE_GROUP_FILES"
  | "DELETE_GROUP_FILE";
export type ProposalStatus =
  | "DRAFT"
  | "PENDING_CONFIRM"
  | "EXECUTED"
  | "FALLBACK_MANUAL"
  | "EXPIRED"
  | "CANCELLED";

export interface PromptPreviewResult {
  track: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  session_key: string;
  messages: Array<{ role: string; content: string }>;
  l0_items: Array<{
    id: string;
    memory_layer: string;
    category: string;
    visibility_scope: string;
    title: string;
    content: string;
    token_count: number;
  }>;
  l1_items: Array<{
    id: string;
    memory_layer: string;
    category: string;
    visibility_scope: string;
    title: string;
    content: string;
    token_count: number;
  }>;
  l2_hits: Array<{
    chunk_id: string;
    doc_id: string;
    title: string;
    visibility_scope: string;
    source_tag: string;
    fused_score: number;
    snippet: string;
    matched_terms: string[];
  }>;
  short_term_turns: Array<{
    role: string;
    sender_name?: string;
    content: string;
    created_at?: string;
  }>;
  token_breakdown: {
    l0_tokens: number;
    l1_tokens: number;
    l2_tokens: number;
    history_tokens: number;
    query_tokens: number;
    total_prompt_tokens: number;
    l0_budget_limit: number;
  };
  provenance_summary: {
    has_hits: boolean;
    public_hit_count: number;
    private_hit_count: number;
    anti_hallucination_guard: boolean;
  };
  debug_trace: {
    injected_memory_ids: string[];
    excluded_private_memory_ids: string[];
    blocked_l0_overflow: boolean;
    track_isolation_verified: boolean;
  };
}

export interface TodoItem {
  id: string;
  group_id: string;
  visibility_scope: string;
  title: string;
  description: string;
  assignee_qq_id: string | null;
  status: TodoStatus;
  due_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface GroupProposalItem {
  id: string;
  group_id: string;
  action_type: ProposalActionType;
  action_label: string;
  confirm_code: string;
  payload: Record<string, unknown>;
  trigger_source: string;
  status: ProposalStatus;
  expires_at: string;
  executed_at: string | null;
  execution_result: string | null;
  created_at: string;
}

export interface ModerationStatusResponse {
  v1_frozen: boolean;
  effective_action_mode: string;
  frozen_reason: string;
  count: number;
  items: Array<{
    id: string;
    group_id: string;
    rule_type: string;
    risk_level: string;
    effective_action_mode: string;
    v1_frozen: boolean;
  }>;
}

export const opsApi = {
  previewPrompt(payload: {
    mode: PromptMode;
    query: string;
    group_id?: string;
    top_k?: number;
  }): Promise<PromptPreviewResult> {
    return apiRequest("/api/v1/lab/prompt-preview", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listTodos(params: { group_id?: string; status?: string; limit?: number } = {}): Promise<{
    items: TodoItem[];
    total: number;
  }> {
    const qs = new URLSearchParams();
    if (params.group_id) qs.set("group_id", params.group_id);
    if (params.status) qs.set("status", params.status);
    if (params.limit) qs.set("limit", String(params.limit));
    const q = qs.toString();
    return apiRequest(`/api/v1/ops/todos${q ? `?${q}` : ""}`);
  },

  createTodo(payload: {
    title: string;
    group_id?: string;
    description?: string;
    status?: TodoStatus;
  }): Promise<{ item: TodoItem }> {
    return apiRequest("/api/v1/ops/todos", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateTodoStatus(todoId: string, status: TodoStatus): Promise<{ item: TodoItem }> {
    return apiRequest(`/api/v1/ops/todos/${encodeURIComponent(todoId)}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    });
  },

  listProposals(params: { group_id?: string; status?: string; limit?: number } = {}): Promise<{
    items: GroupProposalItem[];
    total: number;
  }> {
    const qs = new URLSearchParams();
    if (params.group_id) qs.set("group_id", params.group_id);
    if (params.status) qs.set("status", params.status);
    if (params.limit) qs.set("limit", String(params.limit));
    const q = qs.toString();
    return apiRequest(`/api/v1/ops/proposals${q ? `?${q}` : ""}`);
  },

  createProposal(payload: {
    action_type: ProposalActionType;
    group_id: string;
    payload?: Record<string, unknown>;
  }): Promise<{ item: GroupProposalItem }> {
    return apiRequest("/api/v1/ops/proposals", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  confirmProposal(ticketId: string): Promise<{
    executed: boolean;
    status: ProposalStatus;
    message: string;
    proposal: GroupProposalItem;
  }> {
    return apiRequest(`/api/v1/ops/proposals/${encodeURIComponent(ticketId)}/confirm`, {
      method: "POST",
    });
  },

  activateProposal(ticketId: string): Promise<{
    activated: boolean;
    message: string;
    proposal: GroupProposalItem;
  }> {
    return apiRequest(`/api/v1/ops/proposals/${encodeURIComponent(ticketId)}/activate`, {
      method: "POST",
    });
  },

  cancelProposal(ticketId: string): Promise<{
    changed: boolean;
    message: string;
    proposal: GroupProposalItem;
  }> {
    return apiRequest(`/api/v1/ops/proposals/${encodeURIComponent(ticketId)}/cancel`, {
      method: "POST",
    });
  },

  getModerationStatus(groupId?: string): Promise<ModerationStatusResponse> {
    const qs = groupId ? `?group_id=${encodeURIComponent(groupId)}` : "";
    return apiRequest(`/api/v1/ops/moderation${qs}`);
  },
};
