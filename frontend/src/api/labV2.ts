import { apiRequest } from "./client";

export interface LabCurriculumResponse {
  weights: { rag_and_db_pct: number; agent_and_dl_pct: number };
  ladder: Array<{
    step: number;
    key: string;
    title: string;
    weight_group: "MAIN_70" | "ADV_30" | string;
    summary: string;
    target_module: string;
  }>;
  glossary_bubbles: Array<{
    term: string;
    one_line: string;
    engineering_role: string;
    dafeiyu_location: string;
  }>;
}

export interface LabXRayCandidatesResponse {
  kb_docs: Array<{
    id: string;
    title: string;
    visibility_scope: string;
    doc_kind: string;
    status: string;
    phase: string;
    pipeline_step: number;
    updated_at: string;
  }>;
  raw_messages: Array<{
    id: string;
    source_type: string;
    visibility_scope: string;
    status: string;
    is_local_noise: number;
    preview: string;
    created_at: string;
  }>;
  attachments: Array<{
    id: string;
    attachment_type: string;
    original_filename: string;
    visibility_scope: string;
    parse_status: string;
    download_status: string;
    created_at: string;
  }>;
}

export interface LabXRayTraceResponse {
  item_type: "kb_doc" | "raw_msg" | "attachment";
  item_id: string;
  visibility_scope: string;
  doc_summary: {
    id: string;
    title: string;
    status: string;
    doc_kind: string;
    phase: string;
  } | null;
  nodes: Array<{
    step: number;
    key: string;
    title: string;
    status: string;
    before: string;
    after: string;
    tables: Array<{
      db_file: string;
      table: string;
      primary_keys: string[];
      why_isolated: string;
    }>;
  }>;
  chunk_count: number;
  fts_count: number;
  entity_relation_count: number;
  vector_indexed: boolean;
}

export interface SandboxVariantInput {
  top_k: number;
  vec_weight: number;
  bm25_weight: number;
  min_score: number;
  reranker_mode: "noop" | "rrf" | "remote";
  use_entity_graph: boolean;
  target_tokens: number;
  overlap_tokens: number;
}

export interface SandboxVariantResult {
  config: Omit<SandboxVariantInput, "target_tokens" | "overlap_tokens">;
  hits: Array<{
    chunk_id: number;
    doc_id: string;
    title: string;
    scope_badge: string;
    vec_score: number;
    bm25_score: number;
    fused_score: number;
    rerank_score: number | null;
    matched_terms: string[];
    preview: string;
  }>;
  debug_meta: Record<string, unknown>;
  golden_avg_score: number | null;
  golden_details: Array<{
    id: string;
    title: string;
    score: number;
    matched_doc_ids?: string[];
  }>;
}

export interface LabSandboxCompareResponse {
  query: string;
  search_scope: string;
  baseline: SandboxVariantResult;
  experiment: SandboxVariantResult;
  golden_delta: number | null;
  chunk_ab: {
    baseline_chunk_count: number;
    baseline_avg_tokens: number;
    experiment_chunk_count: number;
    experiment_avg_tokens: number;
  } | null;
  rank_changed: boolean;
  attribution_summary_zh: string;
}

export interface LabCaseItem {
  case_id: string;
  source_type: string;
  title: string;
  symptom: string;
  query_text: string;
  search_scope: string;
  baseline_score: number | null;
  action_hint: string;
}

export interface LabCaseDiagnoseResponse {
  case_id: string;
  title: string;
  query_text: string;
  before: { score: number; [k: string]: unknown };
  after: { score: number; [k: string]: unknown };
  score_delta: number;
  improved: boolean;
  principle_recap_zh: string;
}

export interface LabAgentReplayResponse {
  replay_timestamp: string;
  sandbox_trace: {
    steps: Array<{ step: number; name: string; detail: unknown }>;
    whitebox_bundle: {
      token_breakdown: Record<string, number>;
      l2_hits: Array<Record<string, unknown>>;
      messages: Array<Record<string, unknown>>;
      [k: string]: unknown;
    };
  } | null;
  recent_sessions: Array<Record<string, unknown>>;
  recent_finops_calls: Array<Record<string, unknown>>;
}

export interface LabDlIntuitionResponse {
  query: string;
  query_terms: string[];
  query_token_count: number;
  similarity_mode: string;
  chunk_points: Array<{
    chunk_id: number;
    doc_id: string;
    title: string;
    topic_name: string;
    visibility_scope: string;
    token_count: number;
    similarity_to_query: number;
    preview: string;
  }>;
  context_window_budget: {
    l0_cap_tokens: number;
    sample_chunks_tokens: number;
    lost_in_middle_warning: boolean;
    explanation_zh: string;
  };
}

export const labV2Api = {
  curriculum: () => apiRequest<LabCurriculumResponse>("/api/v1/lab/curriculum"),
  xrayCandidates: (limit = 24) =>
    apiRequest<LabXRayCandidatesResponse>(`/api/v1/lab/xray/candidates?limit=${limit}`),
  xrayTrace: (itemType: "kb_doc" | "raw_msg" | "attachment", itemId: string) =>
    apiRequest<LabXRayTraceResponse>(`/api/v1/lab/xray/trace/${itemType}/${itemId}`),
  sandboxCompare: (payload: {
    query: string;
    search_scope: "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL";
    baseline: SandboxVariantInput;
    experiment: SandboxVariantInput;
    golden_query_ids?: string[];
    sample_text?: string;
  }) =>
    apiRequest<LabSandboxCompareResponse>("/api/v1/lab/sandbox/compare", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  listCases: (limit = 12) =>
    apiRequest<{ cases: LabCaseItem[]; count: number; zero_mock: boolean }>(
      `/api/v1/lab/cases?limit=${limit}`,
    ),
  diagnoseCase: (
    caseId: string,
    payload: {
      vec_weight: number;
      bm25_weight: number;
      reranker_mode: "noop" | "rrf" | "remote";
      use_entity_graph: boolean;
      top_k: number;
    },
  ) =>
    apiRequest<LabCaseDiagnoseResponse>(
      `/api/v1/lab/cases/${encodeURIComponent(caseId)}/diagnose`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),
  agentReplay: (params: {
    query?: string;
    mode?: "GROUP" | "PRIVATE";
    group_id?: string;
    top_k?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params.query) qs.set("query", params.query);
    if (params.mode) qs.set("mode", params.mode);
    if (params.group_id) qs.set("group_id", params.group_id);
    if (params.top_k) qs.set("top_k", String(params.top_k));
    return apiRequest<LabAgentReplayResponse>(`/api/v1/lab/agent-replay?${qs}`);
  },
  dlIntuition: (payload: {
    query: string;
    search_scope: "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL";
    top_k?: number;
  }) =>
    apiRequest<LabDlIntuitionResponse>("/api/v1/lab/dl-intuition", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
