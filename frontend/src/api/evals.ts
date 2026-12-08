import { apiRequest } from "./client";

export interface GoldenQueryItem {
  id: string;
  title: string;
  query_text: string;
  search_scope: "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL";
  expected_doc_ids: string[];
  expected_keywords: string[];
  last_run_score: number | null;
  last_run_detail: {
    prev_score?: number | null;
    delta?: number | null;
    doc_recall?: number | null;
    keyword_hit_rate?: number | null;
    mrr?: number;
    hit_doc_ids?: string[];
    missing_doc_ids?: string[];
    missing_keywords?: string[];
    degraded_mode?: boolean;
  } | null;
  last_run_at: string | null;
}

export const evalsApi = {
  list: () =>
    apiRequest<{ items: GoldenQueryItem[]; count: number; total: number }>(
      "/api/v1/evals/golden-queries",
    ),
  create: (payload: {
    title: string;
    query_text: string;
    search_scope: "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL";
    expected_doc_ids: string[];
    expected_keywords: string[];
  }) =>
    apiRequest<GoldenQueryItem>("/api/v1/evals/golden-queries", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  update: (
    queryId: string,
    payload: Partial<{
      title: string;
      query_text: string;
      search_scope: "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL";
      expected_doc_ids: string[];
      expected_keywords: string[];
    }>,
  ) =>
    apiRequest<GoldenQueryItem>(`/api/v1/evals/golden-queries/${queryId}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  remove: (queryId: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/evals/golden-queries/${queryId}`, {
      method: "DELETE",
    }),
  run: (payload: {
    query_ids?: string[] | null;
    top_k: number;
    vec_weight: number;
    bm25_weight: number;
    min_score: number;
  }) =>
    apiRequest<{
      ran_count: number;
      avg_score: number;
      avg_delta: number | null;
      aborted_by_budget: boolean;
      abort_message?: string;
      results: Array<{
        id: string;
        title: string;
        score: number;
        prev_score: number | null;
        delta: number | null;
      }>;
    }>("/api/v1/evals/golden-queries/run", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
