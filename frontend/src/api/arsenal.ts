import { apiRequest } from "./client";
import type { VisibilityScope } from "./kb";

export interface ArsenalParsedItemPreview {
  index: number;
  repo_name: string;
  repo_url: string;
  canonical_repo_key: string;
  has_repo_url: boolean;
  needs_url_attention: boolean;
  core_purpose: string;
  use_cases: string[];
  tech_stack: string[];
  value_rating: "HIGH" | "MEDIUM" | "LOW";
  follow_status: "#待调研" | "#已试用" | "#备选方案" | "#已淘汰";
  source_line: number;
  visibility_scope?: VisibilityScope | null;
  private_note_md?: string;
  status?: "PENDING" | "DONE" | "FAILED";
  doc_id?: string | null;
  action_taken?: string | null;
  error?: string | null;
}

export interface ArsenalPreviewResult {
  structural_count: number;
  url_count: number;
  expected_count: number;
  missing_url_count: number;
  traffic_light?: "GREEN" | "AMBER" | "RED" | string;
  source_hash?: string;
  items: ArsenalParsedItemPreview[];
}

export interface ArsenalImportJob {
  job_id: string;
  status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED";
  progress_pct: number;
  error_message?: string | null;
  default_visibility_scope: VisibilityScope;
  structural_count: number;
  url_count: number;
  expected_count: number;
  extracted_count: number;
  pending_count: number;
  failed_count: number;
  missing_count: number;
  missing_url_count: number;
  created_count: number;
  merged_count: number;
  traffic_light: "GREEN" | "AMBER" | "RED" | string;
  coverage_label: string;
  items: ArsenalParsedItemPreview[];
}

export interface ArsenalRepoCard {
  doc_id: string;
  title: string;
  visibility_scope: VisibilityScope;
  doc_kind: string;
  status: string;
  tags: string[];
  created_at: string;
  updated_at: string;
  repo_name: string;
  repo_url: string;
  canonical_repo_key: string;
  has_repo_url: boolean;
  core_purpose: string;
  use_cases: string[];
  tech_stack: string[];
  value_rating: "HIGH" | "MEDIUM" | "LOW";
  follow_status: "#待调研" | "#已试用" | "#备选方案" | "#已淘汰";
  source_refs: Array<Record<string, unknown>>;
}

export const arsenalApi = {
  preview: (mdText: string) =>
    apiRequest<ArsenalPreviewResult>("/api/v1/arsenal/import/preview", {
      method: "POST",
      body: JSON.stringify({ md_text: mdText }),
    }),
  createFromText: (payload: {
    md_text: string;
    default_visibility_scope?: VisibilityScope;
    batch_size?: number;
    use_llm?: boolean;
    fallback_zero_token_on_error?: boolean;
  }) =>
    apiRequest<ArsenalImportJob>("/api/v1/arsenal/import/from-text", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  createFromAttachment: (
    attId: string,
    payload: {
      default_visibility_scope?: VisibilityScope;
      batch_size?: number;
      use_llm?: boolean;
      fallback_zero_token_on_error?: boolean;
    },
  ) =>
    apiRequest<ArsenalImportJob>(`/api/v1/arsenal/import/from-attachment/${attId}`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getJob: (jobId: string) => apiRequest<ArsenalImportJob>(`/api/v1/arsenal/jobs/${jobId}`),
  updateJobOptions: (
    jobId: string,
    payload: {
      default_visibility_scope?: VisibilityScope;
      use_llm?: boolean;
      item_overrides?: Array<{
        index: number;
        visibility_scope?: VisibilityScope;
        private_note_md?: string;
        repo_url?: string;
        follow_status?: "#待调研" | "#已试用" | "#备选方案" | "#已淘汰";
        value_rating?: "HIGH" | "MEDIUM" | "LOW";
      }>;
    },
  ) =>
    apiRequest<ArsenalImportJob>(`/api/v1/arsenal/jobs/${jobId}/options`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  runJob: (
    jobId: string,
    payload: { max_batches?: number; use_llm?: boolean; fallback_zero_token_on_error?: boolean } = {},
  ) =>
    apiRequest<ArsenalImportJob>(`/api/v1/arsenal/jobs/${jobId}/run`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  listRepos: (params: {
    visibility_scope?: VisibilityScope | "";
    follow_status?: string;
    tech_stack?: string;
    q?: string;
    limit?: number;
  } = {}) => {
    const qs = new URLSearchParams();
    if (params.visibility_scope) qs.set("visibility_scope", params.visibility_scope);
    if (params.follow_status) qs.set("follow_status", params.follow_status);
    if (params.tech_stack) qs.set("tech_stack", params.tech_stack);
    if (params.q) qs.set("q", params.q);
    qs.set("limit", String(params.limit ?? 80));
    return apiRequest<{ items: ArsenalRepoCard[]; count: number }>(`/api/v1/arsenal/repos?${qs}`);
  },
  updateRepo: (
    docId: string,
    payload: {
      follow_status?: "#待调研" | "#已试用" | "#备选方案" | "#已淘汰";
      value_rating?: "HIGH" | "MEDIUM" | "LOW";
      repo_url?: string;
      core_purpose?: string;
      use_cases?: string[];
      tech_stack?: string[];
      private_note_md?: string;
    },
  ) =>
    apiRequest<Record<string, unknown>>(`/api/v1/arsenal/repos/${docId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  publishRepo: (docId: string) =>
    apiRequest<Record<string, unknown>>(`/api/v1/arsenal/repos/${docId}/publish`, {
      method: "POST",
    }),
};
