import { apiRequest } from "./client";

export interface FinOpsSummaryResponse {
  today_budget: {
    budget_date_cst: string;
    default_amount_limit_cny: number;
    default_token_limit: number;
    temp_extra_amount_cny: number;
    temp_extra_token_limit: number;
    per_call_token_cap: number;
    spent_amount_cny: number;
    spent_tokens: number;
    is_tripped: boolean;
    tripped_reason: string | null;
    total_amount_limit_cny: number;
    total_token_limit: number;
    remaining_amount_cny: number;
    remaining_tokens: number;
  };
  today_modules: Array<{
    module_name: string;
    call_count: number;
    total_tokens: number;
    cost_cny: number;
  }>;
  period_days: number;
  period_modules: Array<{
    module_name: string;
    call_count: number;
    total_tokens: number;
    cost_cny: number;
  }>;
  status_counts: Record<string, number>;
}

export interface ModelProviderItem {
  id: string;
  provider_code: string;
  display_name: string;
  tier: string;
  base_url: string;
  model_name: string;
  api_key_env_var: string;
  has_api_key: boolean;
  input_price_per_1m_cny: number;
  output_price_per_1m_cny: number;
  free_quota_note: string;
  is_enabled: boolean;
  priority: number;
  is_custom?: boolean;
}

export interface ProviderTestResult {
  provider_id: string;
  ok: boolean;
  latency_ms: number;
  available_models: string[];
  configured_model_found: boolean;
  error: string;
}

export interface FinOpsLogItem {
  id: string;
  module_name: string;
  provider_id: string | null;
  model_name: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_cny: number;
  usage_source: string;
  status: string;
  latency_ms: number;
  budget_date_cst: string;
  created_at: string;
}

export const finopsApi = {
  summary: (days = 30) => apiRequest<FinOpsSummaryResponse>(`/api/v1/finops/summary?days=${days}`),
  topUp: (extraAmountCny: number, extraTokens: number) =>
    apiRequest<FinOpsSummaryResponse["today_budget"]>("/api/v1/finops/budget/top-up", {
      method: "POST",
      body: JSON.stringify({ extra_amount_cny: extraAmountCny, extra_tokens: extraTokens }),
    }),
  updateDefaults: (payload: {
    default_amount_limit_cny: number;
    default_token_limit: number;
    per_call_token_cap: number;
  }) =>
    apiRequest<FinOpsSummaryResponse["today_budget"]>("/api/v1/finops/budget/defaults", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  providers: () => apiRequest<{ providers: ModelProviderItem[] }>("/api/v1/finops/providers"),
  createProvider: (payload: {
    provider_code: string;
    display_name: string;
    tier: string;
    base_url: string;
    model_name: string;
    api_key_env_var: string;
    input_price_per_1m_cny?: number;
    output_price_per_1m_cny?: number;
    free_quota_note?: string;
    is_enabled?: boolean;
    priority?: number;
  }) =>
    apiRequest<ModelProviderItem>("/api/v1/finops/providers", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateProvider: (
    providerId: string,
    payload: Partial<{
      display_name: string;
      base_url: string;
      model_name: string;
      api_key_env_var: string;
      input_price_per_1m_cny: number;
      output_price_per_1m_cny: number;
      free_quota_note: string;
      is_enabled: boolean;
      priority: number;
    }>,
  ) =>
    apiRequest<ModelProviderItem>(`/api/v1/finops/providers/${providerId}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteProvider: (providerId: string) =>
    apiRequest<{ deleted: boolean; provider_id: string }>(
      `/api/v1/finops/providers/${providerId}`,
      { method: "DELETE" },
    ),
  testProvider: (providerId: string) =>
    apiRequest<ProviderTestResult>(`/api/v1/finops/providers/${providerId}/test`, {
      method: "POST",
    }),
  logs: (limit = 50) =>
    apiRequest<{ items: FinOpsLogItem[]; count: number }>(`/api/v1/finops/logs?limit=${limit}`),
};
