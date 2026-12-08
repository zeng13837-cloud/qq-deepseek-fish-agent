import { apiRequest } from "./client";
import type { VisibilityScope } from "./kb";
import type { CoreMemoryItem, L0BudgetSummary, MemoryCategory, MemoryLayer } from "./memories";

export type ProposalSource = "AI_EXTRACTED" | "CHAT_CORRECTION" | "WEB_LOG_FEEDBACK";
export type MemoryProposalStatus = "PENDING" | "ACCEPTED" | "MODIFIED_ACCEPTED" | "MERGED" | "REJECTED";
export type ReviewAction = "ACCEPTED" | "MODIFIED_ACCEPTED" | "MERGED" | "REJECTED";

export interface ConflictDetail {
  conflict_memory_id: string;
  existing_title: string;
  existing_content: string;
  existing_layer: MemoryLayer;
  existing_category: MemoryCategory;
  existing_scope: VisibilityScope;
  existing_version: number;
  existing_tokens: number;
  score: number;
  reasons: string[];
  suggested_action: string;
}

export interface MemoryProposalItem {
  id: string;
  group_id: string;
  phase: string;
  proposal_source: ProposalSource;
  target_memory_id: string | null;
  proposed_layer: MemoryLayer;
  proposed_category: MemoryCategory;
  proposed_title: string;
  proposed_content: string;
  conflict_memory_id: string | null;
  conflict_summary: string | null;
  conflict_detail: ConflictDetail | null;
  has_conflict: boolean;
  proposed_tokens: number;
  original_query: string | null;
  original_answer: string | null;
  retrieved_context: Array<Record<string, unknown>>;
  status: MemoryProposalStatus;
  reviewed_at: string | null;
  created_at: string;
}

export interface SchedulerConfig {
  profile_id: string;
  auto_screen_enabled: boolean;
  auto_screen_cron: string;
  screen_batch_limit: number;
  group_proposal_enabled: boolean;
  group_proposal_cron: string;
  digest_brief_enabled: boolean;
  digest_brief_cron: string;
  last_screen_job: {
    id: string;
    status: string;
    payload: Record<string, unknown>;
    error_message: string | null;
    updated_at: string;
  } | null;
  last_proposal_job: {
    id: string;
    status: string;
    payload: Record<string, unknown>;
    error_message: string | null;
    updated_at: string;
  } | null;
}

export interface TopicDigestSummary {
  topic_name: string;
  visibility_scope: VisibilityScope;
  source_doc_count: number;
  last_doc_updated_at: string | null;
  digest_doc_id: string | null;
  digest_title: string | null;
  digest_updated_at: string | null;
}

export interface VectorRegistryItem {
  id: string;
  visibility_scope: VisibilityScope;
  embed_model_id: string;
  embed_dim: number;
  index_generation: number;
  vec_db_filename: string;
  table_name: string;
  status: "BUILDING" | "ACTIVE" | "RETIRED";
  chunk_count: number;
  estimated_cost_cny: number;
  activated_at: string | null;
  created_at: string;
}

export interface ShadowReindexJob {
  id: string;
  job_type: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
  progress_pct: number;
  payload: Record<string, unknown>;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface ReindexEstimate {
  visibility_scope: VisibilityScope;
  provider_id?: string | null;
  provider_ready?: boolean;
  chunk_count: number;
  total_tokens: number;
  estimated_batches: number;
  target_model_id: string;
  estimated_cost_cny: number;
  budget_tripped: boolean;
  remaining_amount_cny: number;
  remaining_tokens: number;
  can_afford: boolean;
  current_active: VectorRegistryItem | null;
}

export const evolutionApi = {
  getSchedulerConfig(): Promise<SchedulerConfig> {
    return apiRequest("/api/v1/evolution/scheduler/config");
  },

  updateSchedulerConfig(payload: {
    auto_screen_enabled?: boolean;
    auto_screen_cron?: string;
    screen_batch_limit?: number;
    group_proposal_enabled?: boolean;
    group_proposal_cron?: string;
  }): Promise<SchedulerConfig> {
    return apiRequest("/api/v1/evolution/scheduler/config", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  runScheduledScreen(force = false): Promise<Record<string, unknown>> {
    return apiRequest(`/api/v1/evolution/scheduler/run-screen?force=${force ? "true" : "false"}`, {
      method: "POST",
    });
  },

  runGroupProposal(force = false): Promise<Record<string, unknown>> {
    return apiRequest(
      `/api/v1/evolution/scheduler/run-group-proposal?force=${force ? "true" : "false"}`,
      { method: "POST" },
    );
  },

  listMemoryProposals(params: { status?: string; limit?: number } = {}): Promise<{
    items: MemoryProposalItem[];
    total: number;
    pending_count: number;
  }> {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.limit) qs.set("limit", String(params.limit));
    const q = qs.toString();
    return apiRequest(`/api/v1/evolution/memory-proposals${q ? `?${q}` : ""}`);
  },

  createMemoryProposal(payload: {
    proposal_source?: ProposalSource;
    proposed_title: string;
    proposed_content: string;
    proposed_layer?: MemoryLayer;
    proposed_category?: MemoryCategory;
    original_query?: string;
    original_answer?: string;
    retrieved_context?: Array<Record<string, unknown>>;
  }): Promise<{ item: MemoryProposalItem }> {
    return apiRequest("/api/v1/evolution/memory-proposals", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  reviewMemoryProposal(
    proposalId: string,
    payload: {
      action: ReviewAction;
      title?: string;
      content?: string;
      memory_layer?: MemoryLayer;
      category?: MemoryCategory;
      visibility_scope?: VisibilityScope;
      priority?: number;
      merge_target_memory_id?: string;
      change_reason?: string;
    },
  ): Promise<{
    proposal: MemoryProposalItem;
    memory: CoreMemoryItem | null;
    l0_budget: L0BudgetSummary;
  }> {
    return apiRequest(
      `/api/v1/evolution/memory-proposals/${encodeURIComponent(proposalId)}/review`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },

  listTopicDigests(visibilityScope?: VisibilityScope): Promise<{
    items: TopicDigestSummary[];
    count: number;
  }> {
    const qs = visibilityScope ? `?visibility_scope=${encodeURIComponent(visibilityScope)}` : "";
    return apiRequest(`/api/v1/evolution/topic-digests${qs}`);
  },

  rebuildTopicDigest(payload: {
    topic_name: string;
    visibility_scope: VisibilityScope;
  }): Promise<{
    topic_name: string;
    visibility_scope: VisibilityScope;
    source_doc_count: number;
  }> {
    return apiRequest("/api/v1/evolution/topic-digests/rebuild", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getReindexOverview(): Promise<{
    active_by_scope: Partial<Record<VisibilityScope, VectorRegistryItem>>;
    registries: VectorRegistryItem[];
    jobs: ShadowReindexJob[];
    embedding_providers: Array<{
      id: string;
      provider_code: string;
      display_name: string;
      model_name: string;
      input_price_per_1m_cny: number;
      is_enabled: number;
    }>;
  }> {
    return apiRequest("/api/v1/evolution/reindex/overview");
  },

  estimateReindex(payload: {
    visibility_scope: VisibilityScope;
    provider_id?: string | null;
    target_model_id?: string | null;
  }): Promise<ReindexEstimate> {
    return apiRequest("/api/v1/evolution/reindex/estimate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  startReindex(payload: {
    visibility_scope: VisibilityScope;
    approved: boolean;
    provider_id?: string | null;
    target_model_id?: string | null;
  }): Promise<{ job: ShadowReindexJob }> {
    return apiRequest("/api/v1/evolution/reindex/start", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getReindexJob(jobId: string): Promise<{ job: ShadowReindexJob }> {
    return apiRequest(`/api/v1/evolution/reindex/jobs/${encodeURIComponent(jobId)}`);
  },
};
