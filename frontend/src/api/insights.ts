import { apiRequest } from "./client";

export type CredibilityGrade = "A" | "B" | "C";
export type BossReportTemplate = "ROI_BRIEF" | "LIGHTWEIGHT_TCO" | "PITFALL_CHECKLIST";

export interface InsightFunnelItem {
  id: string;
  title: string;
  topic: string;
  summary: string;
  url: string;
  published_at?: string;
  source_name?: string;
  bucket: string;
}

export interface WeeklyInsightReport {
  doc_id: string;
  title: string;
  week_key: string;
  status: string;
  skipped?: boolean;
  reason?: string;
  message?: string;
  endogenous_summary: {
    headline: string;
    hot_topics: Array<{ topic: string; count: number }>;
    arsenal_synergy: Array<{ doc_id: string; title: string; repo_url: string; topic_name: string }>;
    open_todos: Array<{ id: string; group_id: string; title: string; status: string }>;
    unsolved_gaps: string[];
  };
  layers: {
    precision_hit: InsightFunnelItem[];
    blind_spot: InsightFunnelItem[];
    cross_surprise: InsightFunnelItem[];
  };
  ratios: {
    precision_count: number;
    blind_count: number;
    surprise_count: number;
    total_count: number;
    precision_pct: number;
    blind_pct: number;
    surprise_pct: number;
    quota_satisfied: boolean;
  };
  source_health: Array<{ source: string; status: string; count: number; note: string }>;
  saved_case_doc_ids: string[];
  private_digest_text: string;
  llm_used: boolean;
  content_md: string;
  created_at: string;
  updated_at: string;
}

export interface BizCaseItem {
  doc_id: string;
  title: string;
  visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  topic_name: string;
  status: string;
  is_counter_sample: boolean;
  industry_baseline: Record<string, string>;
  tech_solution: Record<string, string>;
  tco: Record<string, string>;
  roi_profit: Record<string, string>;
  pitfalls: Record<string, string>;
  credibility: {
    source_url: string;
    published_at: string;
    credibility_grade: CredibilityGrade;
    multi_source_verified: boolean;
    cross_sources: string[];
    exaggerated_flag: boolean;
    days_old: number;
    is_stale_gt_6m: boolean;
    blocked_from_boss_report: boolean;
  };
  created_at: string;
  updated_at: string;
}

export interface WeightProposalItem {
  proposal_id: string;
  source: string;
  instruction: string;
  matched_topics: string[];
  before_weights: Record<string, number>;
  after_weights: Record<string, number>;
  status: string;
  summary: string;
  created_at: string;
  applied_at?: string;
}

export interface InsightsSettingsResponse {
  enabled: boolean;
  cron: string;
  custom_focus_prompt: string;
  proactive_nudge_enabled: boolean;
  rss_sources: Array<{
    id: string;
    name: string;
    url: string;
    platform: string;
    enabled: boolean;
  }>;
  topic_weights: Record<string, number>;
  effective_weights: Record<string, number>;
  recent_topic_streak: Record<string, number>;
  weight_history: Array<{
    snapshot_id: string;
    reason: string;
    weights: Record<string, number>;
    created_at: string;
  }>;
  weight_proposals: WeightProposalItem[];
  last_report_week: string;
  last_report_doc_id: string;
  quota_rules: {
    precision_hit_max_pct: number;
    blind_spot_min_pct: number;
    cross_surprise_min_pct: number;
    fatigue_streak_threshold: number;
    fatigue_multiplier: number;
  };
}

export interface BossReportResult {
  template_kind: BossReportTemplate;
  template_title: string;
  case_count: number;
  stale_warnings: string[];
  markdown_draft: string;
  json_bundle: Record<string, unknown>;
  llm_used: boolean;
  provider_used: string;
}

export const insightsApi = {
  getSettings: () => apiRequest<InsightsSettingsResponse>("/api/v1/insights/settings"),

  updateSettings: (payload: {
    enabled?: boolean;
    cron?: string;
    custom_focus_prompt?: string;
    proactive_nudge_enabled?: boolean;
    rss_sources?: InsightsSettingsResponse["rss_sources"];
    topic_weights?: Record<string, number>;
  }) =>
    apiRequest<InsightsSettingsResponse>("/api/v1/insights/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  resetWeights: () =>
    apiRequest<InsightsSettingsResponse>("/api/v1/insights/weights/reset", { method: "POST" }),

  rollbackWeights: (snapshotId?: string) =>
    apiRequest<{ rolled_back_to: unknown; settings: InsightsSettingsResponse }>(
      "/api/v1/insights/weights/rollback",
      {
        method: "POST",
        body: JSON.stringify({ snapshot_id: snapshotId || null }),
      },
    ),

  cardFeedback: (payload: {
    title: string;
    topic: string;
    action: "hit" | "meh" | "save_to_inbox";
    summary?: string;
    url?: string;
  }) =>
    apiRequest<{ action: string; message: string }>("/api/v1/insights/feedback/card", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  proposeNlFeedback: (instruction: string, autoApply = false) =>
    apiRequest<WeightProposalItem>("/api/v1/insights/feedback/nl", {
      method: "POST",
      body: JSON.stringify({ instruction, source: "WEB", auto_apply: autoApply }),
    }),

  applyNlProposal: (proposalId: string) =>
    apiRequest<WeightProposalItem>(
      `/api/v1/insights/feedback/nl/${encodeURIComponent(proposalId)}/apply`,
      { method: "POST" },
    ),

  listReports: (limit = 12) =>
    apiRequest<{ items: WeeklyInsightReport[]; count: number }>(
      `/api/v1/insights/reports?limit=${limit}`,
    ),

  runReport: (payload?: { force?: boolean; custom_focus_prompt?: string; use_llm?: boolean }) =>
    apiRequest<WeeklyInsightReport>("/api/v1/insights/reports/run", {
      method: "POST",
      body: JSON.stringify(payload || { force: true, use_llm: true }),
    }),

  listCases: (params?: { grade?: string; include_c_grade?: boolean; include_stale?: boolean }) => {
    const search = new URLSearchParams();
    if (params?.grade) search.set("grade", params.grade);
    if (params?.include_c_grade !== undefined) {
      search.set("include_c_grade", String(params.include_c_grade));
    }
    if (params?.include_stale !== undefined) {
      search.set("include_stale", String(params.include_stale));
    }
    const rawQs = search.toString();
    const qs = rawQs ? `?${rawQs}` : "";
    return apiRequest<{ items: BizCaseItem[]; count: number }>(
      `/api/v1/insights/cases${qs}`,
    );
  },

  upsertCase: (payload: {
    title: string;
    industry_baseline: Record<string, string>;
    tech_solution: Record<string, string>;
    tco: Record<string, string>;
    roi_profit: Record<string, string>;
    pitfalls: Record<string, string>;
    source_url?: string;
    published_at?: string;
    credibility_grade?: CredibilityGrade;
    cross_sources?: string[];
    exaggerated_flag?: boolean;
    is_counter_sample?: boolean;
    visibility_scope?: "PUBLIC_GROUP" | "PRIVATE_OWNER";
    topic_name?: string;
  }) =>
    apiRequest<{ item: BizCaseItem }>("/api/v1/insights/cases", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  generateBossReport: (payload: {
    case_doc_ids: string[];
    template_kind: BossReportTemplate;
    provider_id?: string | null;
    model_override?: string | null;
    custom_instruction?: string;
  }) =>
    apiRequest<BossReportResult>("/api/v1/insights/boss-report", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  evaluateNudge: (forceCheck = false) =>
    apiRequest<{ sent: boolean; reason?: string; message?: string }>(
      `/api/v1/insights/nudge/evaluate?force_check=${String(forceCheck)}`,
      { method: "POST" },
    ),
};
