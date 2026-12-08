import { apiRequest } from "./client";
import type { RawAttachment, RawMessageItem } from "./ingest";

export interface InboxCluster {
  cluster_id: string;
  visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  group_id: string;
  phase: string;
  start_ts: string;
  end_ts: string;
  message_count: number;
  attachment_count: number;
  participants: string[];
  raw_msg_ids: string[];
  messages: RawMessageItem[];
  attachments: RawAttachment[];
}

export interface RadarConfig {
  profile_id: string;
  group_name: string;
  active_phase: string;
  topics: string[];
  keywords: string[];
  focus_directions: string[];
  exclude_terms: string[];
}

export interface ParseEstimateResult {
  att_id: string;
  can_parse: boolean;
  parser_kind: string;
  is_scanned_pdf: boolean;
  scanned_page_ratio: number;
  page_count: number;
  requires_vlm: boolean;
  requires_download: boolean;
  estimated_tokens: number;
  estimated_cost_cny: number;
  warning: string;
  estimated_duration_sec?: number;
  asr_route?: string;
}

export interface ChunkPresetMeta {
  strategy_id: string;
  label: string;
  description: string;
  teaching_tip: string;
  config: {
    strategy_id: string;
    version: string;
    target_tokens: number;
    overlap_tokens: number;
    min_chunk_tokens: number;
  };
  param_explanations: Record<string, string>;
}

export interface ChunkPiece {
  chunk_index: number;
  content: string;
  token_count: number;
  char_start: number;
  char_end: number;
  heading_path: string;
}

export interface ChunkABComparison {
  strategy_a: ChunkPresetMeta["config"];
  strategy_b: ChunkPresetMeta["config"];
  chunks_a: ChunkPiece[];
  chunks_b: ChunkPiece[];
  stats_a: { chunk_count: number; total_tokens: number; avg_tokens: number; max_tokens: number };
  stats_b: { chunk_count: number; total_tokens: number; avg_tokens: number; max_tokens: number };
}

export interface RetrievalHit {
  chunk_id: number;
  doc_id: string;
  visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  scope_badge: string;
  title: string;
  content: string;
  topic_name: string;
  doc_kind: string;
  vec_score: number;
  bm25_score: number;
  fused_score: number;
  rerank_score: number | null;
  matched_terms: string[];
  source_raw_msg_ids: string[];
  created_at: string;
}

export interface DebugRetrieveResult {
  query: string;
  search_scope: string;
  hits: RetrievalHit[];
  assembled_context_preview: string;
  debug_meta: Record<string, unknown>;
}

export interface IngestRuleSpec {
  id?: string | null;
  name: string;
  enabled: boolean;
  source_group_ids: string[];
  content_types: string[];
  platforms: string[];
  topic_keywords: string[];
  action: "MANUAL_WHITEBOX" | "LOW_COST_HALF_AUTO";
}

export interface IngestRulesConfig {
  profile_id: string;
  default_channel: "MANUAL_WHITEBOX" | "LOW_COST_HALF_AUTO";
  half_auto_prefer_free_model: boolean;
  rules: IngestRuleSpec[];
}

export interface EvolutionStats {
  raw_messages_by_status: Record<string, number>;
  kb_documents_breakdown: Array<{
    visibility_scope: string;
    status: string;
    doc_kind: string;
    cnt: number;
  }>;
  active_chunks_by_strategy: Array<{
    visibility_scope: string;
    chunk_strategy_version: string;
    cnt: number;
  }>;
  active_vector_indices: Array<{
    id: string;
    visibility_scope: string;
    embed_model_id: string;
    embed_dim: number;
    index_generation: number;
    table_name: string;
    status: string;
    chunk_count: number;
  }>;
  external_sync_breakdown: Array<{ adapter_name: string; sync_status: string; cnt: number }>;
  disk_usage_bytes: {
    db_dir: number;
    raw_attachments_dir: number;
    markdown_vault_dir: number;
    backups_dir: number;
  };
}

export const pipelineApi = {
  clusters: (params: {
    visibility_scope?: string;
    statuses?: string;
    gap_minutes?: number;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params.visibility_scope) qs.set("visibility_scope", params.visibility_scope);
    if (params.statuses) qs.set("statuses", params.statuses);
    if (params.gap_minutes) qs.set("gap_minutes", String(params.gap_minutes));
    qs.set("limit", String(params.limit ?? 50));
    return apiRequest<{
      clusters: InboxCluster[];
      total_clusters: number;
      gap_minutes: number;
    }>(`/api/v1/pipeline/inbox/clusters?${qs}`);
  },
  getRadar: () => apiRequest<RadarConfig>("/api/v1/pipeline/radar"),
  updateRadar: (payload: Omit<RadarConfig, "group_name" | "active_phase">) =>
    apiRequest<RadarConfig>("/api/v1/pipeline/radar", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  screenBatch: (rawMsgIds: string[]) =>
    apiRequest<{
      batch_id: string;
      skipped: boolean;
      reason: string;
      processed_count: number;
      suggestions_by_msg_id: Record<string, Record<string, unknown>>;
    }>("/api/v1/pipeline/screen/batch", {
      method: "POST",
      body: JSON.stringify({ raw_msg_ids: rawMsgIds }),
    }),
  markStatus: (rawMsgIds: string[], targetStatus: string) =>
    apiRequest<{ updated_count: number }>("/api/v1/pipeline/messages/status", {
      method: "POST",
      body: JSON.stringify({ raw_msg_ids: rawMsgIds, target_status: targetStatus }),
    }),
  estimateAttachment: (attId: string) =>
    apiRequest<ParseEstimateResult>(`/api/v1/pipeline/attachments/${attId}/estimate`, {
      method: "POST",
    }),
  parseAttachment: (attId: string, approved: boolean, maxVlmPages = 10) =>
    apiRequest<{
      att_id: string;
      parse_status: string;
      extracted_text_md: string;
      error?: string | null;
    }>(`/api/v1/pipeline/attachments/${attId}/parse`, {
      method: "POST",
      body: JSON.stringify({ approved, max_vlm_pages: maxVlmPages }),
    }),
  manualPasteAttachment: (attId: string, pastedTextMd: string) =>
    apiRequest<{ att_id: string; parse_status: string; extracted_text_md: string }>(
      `/api/v1/pipeline/attachments/${attId}/manual-paste`,
      {
        method: "POST",
        body: JSON.stringify({ pasted_text_md: pastedTextMd }),
      },
    ),
  chunkTemplates: () =>
    apiRequest<{ templates: ChunkPresetMeta[] }>("/api/v1/pipeline/chunking/templates"),
  chunkABPreview: (payload: {
    text_body: string;
    strategy_a: ChunkPresetMeta["config"];
    strategy_b: ChunkPresetMeta["config"];
  }) =>
    apiRequest<ChunkABComparison>("/api/v1/pipeline/chunking/ab-preview", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  retrieveDebug: (payload: {
    query: string;
    search_scope: "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL";
    top_k: number;
    vec_weight: number;
    bm25_weight: number;
    min_score: number;
    reranker_mode?: "noop" | "rrf" | "remote";
    use_entity_graph?: boolean;
  }) =>
    apiRequest<DebugRetrieveResult>("/api/v1/pipeline/retrieve/debug", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getIngestRules: () => apiRequest<IngestRulesConfig>("/api/v1/pipeline/ingest-rules"),
  updateIngestRules: (payload: IngestRulesConfig) =>
    apiRequest<IngestRulesConfig>("/api/v1/pipeline/ingest-rules", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  halfAutoScreen: (rawMsgIds: string[], force = false) =>
    apiRequest<Record<string, unknown>>("/api/v1/pipeline/ingest-rules/half-auto-screen", {
      method: "POST",
      body: JSON.stringify({ raw_msg_ids: rawMsgIds, force }),
    }),
  getMessageTrace: (rawMsgId: string) =>
    apiRequest<Record<string, unknown>>(`/api/v1/pipeline/messages/${rawMsgId}/trace`),
  evolutionStats: () => apiRequest<EvolutionStats>("/api/v1/pipeline/evolution/stats"),
};
