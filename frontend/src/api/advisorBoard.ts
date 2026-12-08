import { apiRequest } from "./client";
import type { VisibilityScope } from "./kb";
import type { SystemInfo } from "./system";

export interface CopilotAdvicePayload {
  cleaning_advice: string;
  chunking_advice: string;
  dual_track_advice: string;
  tags_and_topic_advice: {
    suggested_topic?: string;
    suggested_tags?: string[];
  };
  principle_explanation: string;
  follow_up_answer: string;
}

export interface SessionTurnItem {
  role: "user" | "assistant" | string;
  content: string;
  sender_name?: string;
  created_at?: string;
}

export interface CopilotAskResponse {
  advice: CopilotAdvicePayload;
  session_key: string;
  history_turns: SessionTurnItem[];
  billing: { total_tokens?: number; cost_cny?: number } | null;
  degraded: boolean;
  degraded_reason: string | null;
}

export interface SanitizedMetricsSnapshot {
  collected_at: string;
  runtime: {
    app_version: string;
    active_phase: string;
    inherited_phases: string[];
    scene_template: string;
    onebot_connected: boolean;
    budget_tripped: boolean;
  };
  raw_messages_by_status: Record<string, number>;
  raw_attachments_by_parse_status: Record<string, number>;
  kb_documents_summary: Array<{
    visibility_scope: VisibilityScope;
    status: string;
    cnt: number;
    digest_cnt: number;
  }>;
  published_docs_by_phase: Record<string, number>;
  active_chunks_distribution: Array<{
    visibility_scope: VisibilityScope;
    chunk_strategy_version: string;
    cnt: number;
    total_tokens: number;
  }>;
  active_vector_indices: Array<{
    visibility_scope: VisibilityScope;
    embed_model_id: string;
    embed_dim: number;
    index_generation: number;
    chunk_count: number;
  }>;
  disk_usage: {
    db_mb: number;
    raw_attachments_mb: number;
    markdown_vault_mb: number;
    backups_mb: number;
    total_mb: number;
  };
  process_memory: {
    rss_mb: number | null;
    source: string;
  };
  golden_queries_summary: {
    total_count: number;
    evaluated_count: number;
    avg_last_score: number | null;
    last_run_at: string | null;
  };
  finops_30d_modules: Array<{
    module_name: string;
    calls: number;
    total_tokens: number;
    cost_cny: number;
  }>;
}

export interface ArchitectAskResponse {
  answer_md: string;
  session_key: string;
  history_turns: SessionTurnItem[];
  mounted_doc_sections: Array<{
    doc_name: string;
    section_title: string;
    preview: string;
  }>;
  metrics_snapshot: SanitizedMetricsSnapshot | null;
  token_budget: { used: number; cap: number };
  billing: { total_tokens?: number; cost_cny?: number } | null;
  degraded: boolean;
  degraded_reason: string | null;
}

export interface BoardCardItem {
  id: string;
  title: string;
  content_preview: string;
  visibility_scope: VisibilityScope;
  scope_badge: string;
  doc_kind: string;
  topic_name: string;
  tags: string[];
  maturity_status: string;
  phase: string;
  phase_relation: "CURRENT" | "INHERITED" | "OTHER";
  phase_badge: string;
  is_inherited_readonly: boolean;
  status: string;
  has_raw_evidence: boolean;
  raw_msg_count: number;
  att_count: number;
  has_private_note: boolean;
  private_note_doc_id: string | null;
  semantic_score: number | null;
  created_at: string;
  updated_at: string;
}

export interface BoardTopicSummary {
  topic_name: string;
  total_count: number;
  public_count: number;
  private_count: number;
  has_digest: number;
  last_updated_at: string;
}

export interface BoardComposeResponse {
  draft_title: string;
  draft_content_md: string;
  has_private_mix: boolean;
  recommended_scope: VisibilityScope;
  privacy_warning: string | null;
  private_source_doc_ids: string[];
  source_cards: Array<{
    id: string;
    title: string;
    visibility_scope: VisibilityScope;
    scope_badge: string;
    phase: string;
    topic_name: string;
    has_private_notes: boolean;
  }>;
  billing: { total_tokens?: number; cost_cny?: number } | null;
}

export interface SystemPhaseItem {
  code: string;
  label: string;
  description: string;
  is_builtin: boolean;
  doc_count: number;
  raw_count: number;
  is_active: boolean;
  is_inherited: boolean;
}

export interface SystemPhasesResponse {
  profile_id: string;
  active_phase: string;
  inherited_phases: string[];
  scene_template: string;
  phases: SystemPhaseItem[];
}

export const advisorBoardApi = {
  getCopilotHistory(docKey = "draft_new"): Promise<{
    session_key: string;
    turns: SessionTurnItem[];
    turn_count: number;
  }> {
    return apiRequest(
      `/api/v1/advisor/copilot/history?doc_key=${encodeURIComponent(docKey)}`,
    );
  },

  askCopilot(payload: {
    explicit_trigger: true;
    doc_key: string;
    question?: string;
    title?: string;
    public_content_md?: string;
    private_note_md?: string;
    visibility_scope?: VisibilityScope;
    doc_kind?: string;
    topic_name?: string;
    tags?: string[];
    maturity_status?: string;
    chunk_strategy_id?: string;
    chunk_config?: Record<string, unknown>;
  }): Promise<CopilotAskResponse> {
    return apiRequest("/api/v1/advisor/copilot/ask", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  clearCopilotHistory(docKey: string): Promise<{ cleared: boolean; session_key: string }> {
    return apiRequest(
      `/api/v1/advisor/copilot/history/${encodeURIComponent(docKey)}`,
      { method: "DELETE" },
    );
  },

  getArchitectMetrics(): Promise<{
    metrics: SanitizedMetricsSnapshot;
    checked_at: string;
  }> {
    return apiRequest("/api/v1/advisor/architect/metrics");
  },

  getArchitectHistory(sessionId = "main"): Promise<{
    session_key: string;
    turns: SessionTurnItem[];
    turn_count: number;
  }> {
    return apiRequest(
      `/api/v1/advisor/architect/history?session_id=${encodeURIComponent(sessionId)}`,
    );
  },

  askArchitect(payload: {
    question: string;
    session_id?: string;
    include_metrics?: boolean;
  }): Promise<ArchitectAskResponse> {
    return apiRequest("/api/v1/advisor/architect/ask", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  clearArchitectHistory(sessionId = "main"): Promise<{ cleared: boolean; session_key: string }> {
    return apiRequest(
      `/api/v1/advisor/architect/history?session_id=${encodeURIComponent(sessionId)}`,
      { method: "DELETE" },
    );
  },

  listBoardCards(params: {
    visibility_scope?: VisibilityScope | "";
    topic_name?: string;
    doc_kind?: string;
    maturity_status?: string;
    phase?: string;
    phase_mode?: "ALL" | "CURRENT_AND_INHERITED" | "EXACT";
    tag?: string;
    date_from?: string;
    date_to?: string;
    status?: string;
    q?: string;
    semantic_q?: string;
    limit?: number;
    offset?: number;
  }): Promise<{
    items: BoardCardItem[];
    count: number;
    total: number;
    search_mode: "sql_0token" | "semantic";
    topics_summary: BoardTopicSummary[];
    facets: {
      by_phase: Record<string, number>;
      by_maturity: Record<string, number>;
    };
    active_phase: string;
    inherited_phases: string[];
  }> {
    const qs = new URLSearchParams();
    if (params.visibility_scope) qs.set("visibility_scope", params.visibility_scope);
    if (params.topic_name) qs.set("topic_name", params.topic_name);
    if (params.doc_kind) qs.set("doc_kind", params.doc_kind);
    if (params.maturity_status) qs.set("maturity_status", params.maturity_status);
    if (params.phase) qs.set("phase", params.phase);
    if (params.phase_mode) qs.set("phase_mode", params.phase_mode);
    if (params.tag) qs.set("tag", params.tag);
    if (params.date_from) qs.set("date_from", params.date_from);
    if (params.date_to) qs.set("date_to", params.date_to);
    if (params.status) qs.set("status", params.status);
    if (params.q) qs.set("q", params.q);
    if (params.semantic_q) qs.set("semantic_q", params.semantic_q);
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset) qs.set("offset", String(params.offset));
    const suffix = qs.toString();
    return apiRequest(`/api/v1/board/cards${suffix ? `?${suffix}` : ""}`);
  },

  composeBoardCards(payload: {
    doc_ids: string[];
    compose_goal: "outline" | "draft" | "comparison";
    instruction?: string;
    include_private_notes?: boolean;
  }): Promise<BoardComposeResponse> {
    return apiRequest("/api/v1/board/compose", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  backflowBoardDraft(payload: {
    title: string;
    content_md: string;
    visibility_scope: VisibilityScope;
    source_doc_ids: string[];
    topic_name?: string;
    confirm_mix_override?: boolean;
  }): Promise<{
    raw_message_id: string | null;
    visibility_scope: VisibilityScope;
    status: string;
    source_type: string;
    has_private_mix: boolean;
  }> {
    return apiRequest("/api/v1/board/backflow", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getPhases(profileId?: string): Promise<SystemPhasesResponse> {
    const qs = profileId ? `?profile_id=${encodeURIComponent(profileId)}` : "";
    return apiRequest(`/api/v1/system/phases${qs}`);
  },

  transitionPhase(payload: {
    profile_id?: string;
    active_phase: string;
    inherited_phases: string[];
    create_if_missing?: boolean;
    label?: string;
    description?: string;
    scene_template?: string;
  }): Promise<{
    runtime_context: SystemInfo["runtime_context"];
    phases_state: SystemPhasesResponse;
    updated_at: string;
  }> {
    return apiRequest("/api/v1/system/phases/transition", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};
