import {
  AlertTriangle,
  Archive,
  Award,
  BarChart3,
  Briefcase,
  CheckCircle2,
  ClipboardCopy,
  Compass,
  Download,
  ExternalLink,
  Layers,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  TrendingUp,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { finopsApi, type ModelProviderItem } from "../api/finops";
import {
  type BizCaseItem,
  type BossReportResult,
  type BossReportTemplate,
  type CredibilityGrade,
  type InsightFunnelItem,
  insightsApi,
  type InsightsSettingsResponse,
  type WeeklyInsightReport,
} from "../api/insights";
import { ScopeBadge } from "../components/ScopeBadge";

const BOSS_TEMPLATES: Array<{ kind: BossReportTemplate; title: string; desc: string }> = [
  {
    kind: "ROI_BRIEF",
    title: "《老板立项 ROI 对比简报》",
    desc: "聚焦投入产出比、回本周期与可量化增收点，适合管理层 3 分钟拍板。",
  },
  {
    kind: "LIGHTWEIGHT_TCO",
    title: "《本团队轻量化复刻路径与 TCO 测算》",
    desc: "按当前本地优先+免费/低成本模型算清初期/月度/隐性维护成本。",
  },
  {
    kind: "PITFALL_CHECKLIST",
    title: "《同业踩坑与避雷清单》",
    desc: "直击脏数据、幻觉越权、隐性人工审校工时与证伪前提条件。",
  },
];

function gradeBadgeClass(grade: CredibilityGrade): string {
  if (grade === "A") return "bg-emerald-100 text-emerald-800 border-emerald-200";
  if (grade === "B") return "bg-sky-100 text-sky-800 border-sky-200";
  return "bg-rose-100 text-rose-800 border-rose-200";
}

export function InsightsPage() {
  const [tab, setTab] = useState<"weekly" | "cases" | "tuning">("weekly");
  const [settings, setSettings] = useState<InsightsSettingsResponse | null>(null);
  const [reports, setReports] = useState<WeeklyInsightReport[]>([]);
  const [activeReport, setActiveReport] = useState<WeeklyInsightReport | null>(null);
  const [viewMode, setViewMode] = useState<"web" | "private_digest">("web");
  const [cases, setCases] = useState<BizCaseItem[]>([]);
  const [gradeFilter, setGradeFilter] = useState<string>("");
  const [hideStale, setHideStale] = useState(false);
  const [selectedCaseIds, setSelectedCaseIds] = useState<string[]>([]);
  const [providers, setProviders] = useState<ModelProviderItem[]>([]);
  const [templateKind, setTemplateKind] = useState<BossReportTemplate>("ROI_BRIEF");
  const [selectedProviderId, setSelectedProviderId] = useState<string>("");
  const [modelOverride, setModelOverride] = useState<string>("");
  const [bossCustomInst, setBossCustomInst] = useState<string>("");
  const [bossReport, setBossReport] = useState<BossReportResult | null>(null);

  // 自然语言调权与配置编辑态
  const [nlInput, setNlInput] = useState("");
  const [focusPromptDraft, setFocusPromptDraft] = useState("");
  const [cronDraft, setCronDraft] = useState("30 20 * * 0");
  const [enabledDraft, setEnabledDraft] = useState(false);
  const [nudgeDraft, setNudgeDraft] = useState(false);
  const [rssUrlInput, setRssUrlInput] = useState("");
  const [rssNameInput, setRssNameInput] = useState("");

  // 手工录入 6 维案例表单
  const [showNewCase, setShowNewCase] = useState(false);
  const [caseTitle, setCaseTitle] = useState("");
  const [caseGrade, setCaseGrade] = useState<CredibilityGrade>("B");
  const [casePubDate, setCasePubDate] = useState("");
  const [caseSourceUrl, setCaseSourceUrl] = useState("");
  const [caseIndustry, setCaseIndustry] = useState("");
  const [caseSolution, setCaseSolution] = useState("");
  const [caseTco, setCaseTco] = useState("");
  const [caseRoi, setCaseRoi] = useState("");
  const [casePitfalls, setCasePitfalls] = useState("");
  const [caseCounter, setCaseCounter] = useState(false);

  const [busy, setBusy] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [sRes, rRes, cRes, pRes] = await Promise.all([
        insightsApi.getSettings(),
        insightsApi.listReports(12),
        insightsApi.listCases({ include_c_grade: true, include_stale: !hideStale }),
        finopsApi.providers().catch(() => ({ providers: [] })),
      ]);
      setSettings(sRes);
      setFocusPromptDraft(sRes.custom_focus_prompt || "");
      setCronDraft(sRes.cron || "30 20 * * 0");
      setEnabledDraft(sRes.enabled);
      setNudgeDraft(sRes.proactive_nudge_enabled);
      setReports(rRes.items);
      setActiveReport((prev) => {
        if (!rRes.items.length) return null;
        if (!prev) return rRes.items[0];
        return rRes.items.find((x) => x.doc_id === prev.doc_id) || rRes.items[0];
      });
      setCases(cRes.items);
      setProviders(pRes.providers.filter((p) => p.tier !== "EMBEDDING"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载每周商情洞察失败");
    }
  }, [hideStale]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleRunWeekly = async () => {
    setBusy("run_weekly");
    setError(null);
    setBanner(null);
    try {
      const res = await insightsApi.runReport({ force: true, use_llm: true });
      if (res.skipped) {
        setBanner(res.message || "本周无新增活跃内容，0-Token 跳过生成。");
      } else {
        setBanner(`已生成 ${res.week_key} 三层洞察周报并沉淀最新 6 维商业案例！`);
        setActiveReport(res);
      }
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成周报失败");
    } finally {
      setBusy(null);
    }
  };

  const handleCardAction = async (
    item: InsightFunnelItem,
    action: "hit" | "meh" | "save_to_inbox",
  ) => {
    setBusy(`fb_${item.id}`);
    setError(null);
    try {
      const res = await insightsApi.cardFeedback({
        title: item.title,
        topic: item.topic || "AI商业落地",
        action,
        summary: item.summary,
        url: item.url,
      });
      setBanner(res.message);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "记录卡片反馈失败");
    } finally {
      setBusy(null);
    }
  };

  const handleNlFeedback = async (e: FormEvent) => {
    e.preventDefault();
    if (!nlInput.trim()) return;
    setBusy("nl");
    setError(null);
    setBanner(null);
    try {
      const prop = await insightsApi.proposeNlFeedback(nlInput.trim(), false);
      setNlInput("");
      setBanner(`已生成自然语言权重调整提案（${prop.proposal_id}），请确认差异后点击应用。`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "解析自然语言调权失败");
    } finally {
      setBusy(null);
    }
  };

  const handleApplyProposal = async (proposalId: string) => {
    setBusy(`apply_${proposalId}`);
    setError(null);
    try {
      await insightsApi.applyNlProposal(proposalId);
      setBanner("已应用自然语言雷达调权提案，可随时回滚或一键重置。");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "应用调权提案失败");
    } finally {
      setBusy(null);
    }
  };

  const handleSaveSettings = async () => {
    setBusy("save_settings");
    setError(null);
    try {
      await insightsApi.updateSettings({
        enabled: enabledDraft,
        cron: cronDraft,
        custom_focus_prompt: focusPromptDraft,
        proactive_nudge_enabled: nudgeDraft,
      });
      setBanner("每周商情洞察定时与关注雷达配置已保存。");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存洞察配置失败");
    } finally {
      setBusy(null);
    }
  };

  const handleAddRssSource = async () => {
    if (!rssUrlInput.trim() || !settings) return;
    setBusy("add_rss");
    setError(null);
    try {
      const next = [
        ...(settings.rss_sources || []),
        {
          id: `src_${Date.now()}`,
          name: rssNameInput.trim() || "自定义聚合源",
          url: rssUrlInput.trim(),
          platform: "RSS",
          enabled: true,
        },
      ];
      await insightsApi.updateSettings({ rss_sources: next });
      setRssUrlInput("");
      setRssNameInput("");
      setBanner("已新增合规外源聚合 RSS 地址。");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加外源失败");
    } finally {
      setBusy(null);
    }
  };

  const handleGenerateBossReport = async () => {
    if (selectedCaseIds.length === 0) {
      setError("请至少勾选 1 份 A/B 级商业案例再生成老板汇报。");
      return;
    }
    setBusy("boss_report");
    setError(null);
    setBanner(null);
    try {
      const res = await insightsApi.generateBossReport({
        case_doc_ids: selectedCaseIds,
        template_kind: templateKind,
        provider_id: selectedProviderId || null,
        model_override: modelOverride.trim() || null,
        custom_instruction: bossCustomInst.trim(),
      });
      setBossReport(res);
      setBanner(`已基于 ${res.case_count} 份 A/B 级真实案例生成 ${res.template_title}。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成老板汇报失败");
    } finally {
      setBusy(null);
    }
  };

  const handleCreateBizCase = async (e: FormEvent) => {
    e.preventDefault();
    if (!caseTitle.trim()) return;
    setBusy("create_case");
    setError(null);
    try {
      await insightsApi.upsertCase({
        title: caseTitle.trim(),
        credibility_grade: caseGrade,
        published_at: casePubDate.trim() || undefined,
        source_url: caseSourceUrl.trim(),
        cross_sources: caseSourceUrl.trim() ? [caseSourceUrl.trim()] : [],
        is_counter_sample: caseCounter,
        industry_baseline: { summary: caseIndustry.trim() || "待补充" },
        tech_solution: { summary: caseSolution.trim() || "待补充" },
        tco: { summary: caseTco.trim() || "待补充" },
        roi_profit: { summary: caseRoi.trim() || "待补充" },
        pitfalls: { summary: casePitfalls.trim() || "待补充" },
      });
      setCaseTitle("");
      setShowNewCase(false);
      setBanner("已录入 6 维 AI 商业案例并自动计算可信度与时效衰减标记。");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "录入商业案例失败");
    } finally {
      setBusy(null);
    }
  };

  const handleDownloadJson = () => {
    if (!bossReport) return;
    const blob = new Blob([JSON.stringify(bossReport.json_bundle, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `dafeiyu_boss_report_${bossReport.template_kind.toLowerCase()}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const filteredCases = cases.filter((c) =>
    !gradeFilter ? true : c.credibility.credibility_grade === gradeFilter,
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-slate-900">每周三层商情洞察与 6 维商业情报</h1>
          <p className="mt-0.5 text-xs text-slate-500">
            1 份内生复盘 + 3 层反茧房发现（≤50% 精准 / ≥30% 盲区 / ≥20% 跨界）+ AI 落地 6 维盈利库与老板汇报导出。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void handleRunWeekly()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-violet-700 px-3.5 py-2 font-medium text-white hover:bg-violet-800 disabled:opacity-50"
          >
            <Sparkles className="h-3.5 w-3.5" />
            <span>{busy === "run_weekly" ? "生成中..." : "立即生成本周三层周报"}</span>
          </button>
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void loadAll()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span>刷新</span>
          </button>
        </div>
      </div>

      {banner && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-800">
          {banner}
        </div>
      )}
      {error && (
        <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}

      {/* 导航 Tabs */}
      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-2 text-xs">
        <button
          type="button"
          onClick={() => setTab("weekly")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 font-medium ${
            tab === "weekly" ? "bg-violet-700 text-white" : "bg-slate-100 text-slate-700 hover:bg-slate-200"
          }`}
        >
          <TrendingUp className="h-3.5 w-3.5" />
          <span>三层破茧周报 ({reports.length})</span>
        </button>
        <button
          type="button"
          onClick={() => setTab("cases")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 font-medium ${
            tab === "cases" ? "bg-violet-700 text-white" : "bg-slate-100 text-slate-700 hover:bg-slate-200"
          }`}
        >
          <Briefcase className="h-3.5 w-3.5" />
          <span>6 维商业盈利库与老板汇报 ({cases.length})</span>
        </button>
        <button
          type="button"
          onClick={() => setTab("tuning")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 font-medium ${
            tab === "tuning" ? "bg-violet-700 text-white" : "bg-slate-100 text-slate-700 hover:bg-slate-200"
          }`}
        >
          <Compass className="h-3.5 w-3.5" />
          <span>自然语言调权与外源定时配置</span>
        </button>
      </div>

      {/* TAB 1: 三层破茧周报 */}
      {tab === "weekly" && (
        <div className="space-y-4">
          {reports.length === 0 ? (
            <div className="dfy-surface rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center text-xs text-slate-500">
              尚未生成每周三层洞察周报。点击右上角「立即生成本周三层周报」，系统会自动融合近 7 天群内讨论、开源兵器库线索及手工外链池。
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-slate-700">历史周报期次：</span>
                  <select
                    aria-label="选择周报期次"
                    value={activeReport?.doc_id || ""}
                    onChange={(e) => {
                      const found = reports.find((r) => r.doc_id === e.target.value) || null;
                      setActiveReport(found);
                    }}
                    className="rounded border border-slate-300 bg-white px-2.5 py-1 font-medium text-slate-900"
                  >
                    {reports.map((r) => (
                      <option key={r.doc_id} value={r.doc_id}>
                        {r.week_key || r.created_at.slice(0, 10)} · {r.title}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
                  <button
                    type="button"
                    onClick={() => setViewMode("web")}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      viewMode === "web" ? "bg-white text-violet-800 shadow-xs" : "text-slate-600"
                    }`}
                  >
                    Web 完整证据卡
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewMode("private_digest")}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      viewMode === "private_digest" ? "bg-white text-violet-800 shadow-xs" : "text-slate-600"
                    }`}
                  >
                    QQ 私聊精简预览
                  </button>
                </div>
              </div>

              {activeReport && viewMode === "private_digest" && (
                <section className="dfy-surface rounded-xl border border-violet-200 bg-violet-50/40 p-5 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-bold text-violet-900">QQ 私聊精简速览文本（零打扰群聊）</span>
                    <button
                      type="button"
                      onClick={() => void navigator.clipboard?.writeText(activeReport.private_digest_text)}
                      className="inline-flex items-center gap-1 rounded border border-violet-300 bg-white px-2.5 py-1 text-xs text-violet-800"
                    >
                      <ClipboardCopy className="h-3 w-3" />
                      <span>复制私聊摘要</span>
                    </button>
                  </div>
                  <pre className="whitespace-pre-wrap rounded-lg border border-violet-100 bg-white p-4 text-xs leading-relaxed text-slate-800">
                    {activeReport.private_digest_text}
                  </pre>
                </section>
              )}

              {activeReport && viewMode === "web" && (
                <>
                  {/* 内生复盘 + 破茧比例条 */}
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
                    <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-3 lg:col-span-7">
                      <div className="flex items-center gap-2 text-sm font-bold text-slate-900">
                        <Layers className="h-4 w-4 text-violet-600" />
                        <span>一、本周群内与库内主动归纳（内生复盘）</span>
                      </div>
                      <p className="text-xs leading-relaxed text-slate-800">
                        {activeReport.endogenous_summary?.headline}
                      </p>
                      {(activeReport.endogenous_summary?.unsolved_gaps || []).length > 0 && (
                        <div className="rounded-lg border border-slate-100 bg-slate-50 p-3 text-xs space-y-1">
                          <div className="font-semibold text-slate-700">悬而未决分歧与待结合线索：</div>
                          {activeReport.endogenous_summary.unsolved_gaps.map((g, i) => (
                            <div key={i} className="text-slate-600">• {g}</div>
                          ))}
                        </div>
                      )}
                      {(activeReport.endogenous_summary?.arsenal_synergy || []).length > 0 && (
                        <div className="flex flex-wrap gap-1.5 text-[11px]">
                          <span className="font-semibold text-slate-600">兵器库协同项目：</span>
                          {activeReport.endogenous_summary.arsenal_synergy.map((a) => (
                            <span
                              key={a.doc_id}
                              className="rounded border border-teal-200 bg-teal-50 px-2 py-0.5 text-teal-800"
                            >
                              {a.title}
                            </span>
                          ))}
                        </div>
                      )}
                    </section>

                    <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-3 lg:col-span-5">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2 text-sm font-bold text-slate-900">
                          <BarChart3 className="h-4 w-4 text-emerald-600" />
                          <span>50% / 30% / 20% 反信息茧房硬配额</span>
                        </div>
                        <span
                          className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                            activeReport.ratios?.quota_satisfied
                              ? "bg-emerald-100 text-emerald-800"
                              : "bg-amber-100 text-amber-800"
                          }`}
                        >
                          {activeReport.ratios?.quota_satisfied ? "配额锁合规" : "已重平衡"}
                        </span>
                      </div>
                      <div className="space-y-2 text-xs">
                        <div>
                          <div className="flex justify-between text-slate-700">
                            <span>精准命中 · 你想看的（硬上限 ≤ 50%）</span>
                            <span className="font-mono font-bold">{activeReport.ratios?.precision_pct ?? 0}%</span>
                          </div>
                          <div className="mt-1 h-2 overflow-hidden rounded-full bg-slate-100">
                            <div className="h-full bg-violet-600" style={{ width: `${activeReport.ratios?.precision_pct ?? 0}%` }} />
                          </div>
                        </div>
                        <div>
                          <div className="flex justify-between text-slate-700">
                            <span>关键盲区 · 没搜但重要（硬下限 ≥ 30%）</span>
                            <span className="font-mono font-bold">{activeReport.ratios?.blind_pct ?? 0}%</span>
                          </div>
                          <div className="mt-1 h-2 overflow-hidden rounded-full bg-slate-100">
                            <div className="h-full bg-amber-500" style={{ width: `${activeReport.ratios?.blind_pct ?? 0}%` }} />
                          </div>
                        </div>
                        <div>
                          <div className="flex justify-between text-slate-700">
                            <span>跨界惊喜 · 意外之喜（硬下限 ≥ 20%）</span>
                            <span className="font-mono font-bold">{activeReport.ratios?.surprise_pct ?? 0}%</span>
                          </div>
                          <div className="mt-1 h-2 overflow-hidden rounded-full bg-slate-100">
                            <div className="h-full bg-teal-600" style={{ width: `${activeReport.ratios?.surprise_pct ?? 0}%` }} />
                          </div>
                        </div>
                      </div>
                      <div className="border-t border-slate-100 pt-2 text-[11px] text-slate-500">
                        信源健康：
                        {(activeReport.source_health || []).map((sh, i) => (
                          <span key={i} className="ml-2">
                            {sh.source}({sh.status === "OK" ? "✅" : "⚠️降级"})
                          </span>
                        ))}
                      </div>
                    </section>
                  </div>

                  {/* 三栏外源发现漏斗卡片 */}
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
                    {[
                      {
                        key: "precision_hit" as const,
                        title: "① 精准命中 · 你想看的 (≤ 50%)",
                        accent: "border-violet-200 bg-violet-50/40",
                        items: activeReport.layers?.precision_hit || [],
                      },
                      {
                        key: "blind_spot" as const,
                        title: "② 关键盲区 · 没搜但重要 (≥ 30%)",
                        accent: "border-amber-200 bg-amber-50/40",
                        items: activeReport.layers?.blind_spot || [],
                      },
                      {
                        key: "cross_surprise" as const,
                        title: "③ 跨界惊喜 · 意外之喜 (≥ 20%)",
                        accent: "border-teal-200 bg-teal-50/40",
                        items: activeReport.layers?.cross_surprise || [],
                      },
                    ].map((col) => (
                      <section
                        key={col.key}
                        className={`rounded-xl border p-4 space-y-3 ${col.accent}`}
                      >
                        <div className="flex items-center justify-between text-xs font-bold text-slate-900">
                          <span>{col.title}</span>
                          <span className="rounded bg-white px-2 py-0.5 font-mono text-[11px]">
                            {col.items.length} 条
                          </span>
                        </div>
                        {col.items.length === 0 ? (
                          <div className="rounded-lg border border-dashed border-slate-300 bg-white/70 p-4 text-center text-xs text-slate-500">
                            本栏当前暂无补充条目
                          </div>
                        ) : (
                          col.items.map((item) => (
                            <div
                              key={item.id}
                              className="rounded-lg border border-slate-200 bg-white p-3 space-y-2 text-xs"
                            >
                              <div className="flex items-start justify-between gap-2">
                                <div className="font-semibold text-slate-900">{item.title}</div>
                                {item.url && (
                                  <a
                                    href={item.url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="shrink-0 text-violet-700 hover:text-violet-900"
                                    title="查看原始出处"
                                  >
                                    <ExternalLink className="h-3.5 w-3.5" />
                                  </a>
                                )}
                              </div>
                              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                                <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-700">
                                  {item.topic || "商业观察"}
                                </span>
                                {item.source_name && (
                                  <span className="text-slate-400">{item.source_name}</span>
                                )}
                              </div>
                              <p className="text-[11px] leading-relaxed text-slate-600">
                                {item.summary}
                              </p>
                              <div className="flex flex-wrap gap-1.5 border-t border-slate-100 pt-2">
                                <button
                                  type="button"
                                  disabled={busy !== null}
                                  onClick={() => void handleCardAction(item, "hit")}
                                  className="inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-800 hover:bg-emerald-100"
                                >
                                  <ThumbsUp className="h-3 w-3" />
                                  <span>戳中 +权</span>
                                </button>
                                <button
                                  type="button"
                                  disabled={busy !== null}
                                  onClick={() => void handleCardAction(item, "meh")}
                                  className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-100"
                                >
                                  <ThumbsDown className="h-3 w-3" />
                                  <span>无感 -权</span>
                                </button>
                                <button
                                  type="button"
                                  disabled={busy !== null}
                                  onClick={() => void handleCardAction(item, "save_to_inbox")}
                                  className="inline-flex items-center gap-1 rounded border border-violet-200 bg-violet-50 px-2 py-1 text-[11px] font-medium text-violet-800 hover:bg-violet-100"
                                >
                                  <Archive className="h-3 w-3" />
                                  <span>转存待审箱</span>
                                </button>
                              </div>
                            </div>
                          ))
                        )}
                      </section>
                    ))}
                  </div>
                </>
              )}
            </>
          )}
        </div>
      )}

      {/* TAB 2: 6 维商业盈利案例库与老板汇报 */}
      {tab === "cases" && (
        <div className="space-y-4">
          <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-4 space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-slate-800">可信度与时效筛选：</span>
                {(["", "A", "B", "C"] as const).map((g) => (
                  <button
                    key={g || "ALL"}
                    type="button"
                    onClick={() => setGradeFilter(g)}
                    className={`rounded border px-2.5 py-1 font-medium ${
                      gradeFilter === g
                        ? "border-violet-600 bg-violet-50 text-violet-900"
                        : "border-slate-200 text-slate-600 hover:bg-slate-50"
                    }`}
                  >
                    {g ? `${g} 级` : "全部级别"}
                  </button>
                ))}
                <label className="ml-2 inline-flex items-center gap-1.5 text-slate-700">
                  <input
                    type="checkbox"
                    checked={hideStale}
                    onChange={(e) => setHideStale(e.target.checked)}
                  />
                  <span>隐藏超 6 个月时效衰减样本</span>
                </label>
              </div>
              <button
                type="button"
                onClick={() => setShowNewCase((prev) => !prev)}
                className="inline-flex items-center gap-1 rounded-md border border-violet-300 bg-violet-50 px-3 py-1.5 font-medium text-violet-800 hover:bg-violet-100"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>{showNewCase ? "收起录入表单" : "手工录入 6 维商业案例"}</span>
              </button>
            </div>

            {showNewCase && (
              <form
                onSubmit={handleCreateBizCase}
                className="grid grid-cols-1 gap-3 rounded-lg border border-violet-200 bg-violet-50/30 p-4 md:grid-cols-2"
              >
                <input
                  type="text"
                  required
                  value={caseTitle}
                  onChange={(e) => setCaseTitle(e.target.value)}
                  placeholder="案例标题（必填）"
                  className="rounded border border-slate-300 bg-white px-2.5 py-1.5 md:col-span-2"
                />
                <div className="flex flex-wrap gap-2 md:col-span-2">
                  <select
                    aria-label="案例可信度等级"
                    value={caseGrade}
                    onChange={(e) => setCaseGrade(e.target.value as CredibilityGrade)}
                    className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                  >
                    <option value="A">A 级（财报/白皮书/公开实测）</option>
                    <option value="B">B 级（具名企业一线复盘）</option>
                    <option value="C">C 级（匿名自媒体/默认拦截汇报）</option>
                  </select>
                  <input
                    type="date"
                    value={casePubDate}
                    onChange={(e) => setCasePubDate(e.target.value)}
                    className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                  />
                  <input
                    type="text"
                    value={caseSourceUrl}
                    onChange={(e) => setCaseSourceUrl(e.target.value)}
                    placeholder="原始来源 URL（可选）"
                    className="flex-1 rounded border border-slate-300 bg-white px-2.5 py-1.5"
                  />
                  <label className="inline-flex items-center gap-1.5 text-slate-700">
                    <input
                      type="checkbox"
                      checked={caseCounter}
                      onChange={(e) => setCaseCounter(e.target.checked)}
                    />
                    <span>标为反方失败/证伪样本</span>
                  </label>
                </div>
                <input
                  type="text"
                  value={caseIndustry}
                  onChange={(e) => setCaseIndustry(e.target.value)}
                  placeholder="1. 业务场景与基线痛点"
                  className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                />
                <input
                  type="text"
                  value={caseSolution}
                  onChange={(e) => setCaseSolution(e.target.value)}
                  placeholder="2. 技术方案与实施难度"
                  className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                />
                <input
                  type="text"
                  value={caseTco}
                  onChange={(e) => setCaseTco(e.target.value)}
                  placeholder="3. 真实投入成本（TCO）"
                  className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                />
                <input
                  type="text"
                  value={caseRoi}
                  onChange={(e) => setCaseRoi(e.target.value)}
                  placeholder="4. 量化收益与盈利模式"
                  className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                />
                <input
                  type="text"
                  value={casePitfalls}
                  onChange={(e) => setCasePitfalls(e.target.value)}
                  placeholder="5. 踩坑与证伪边界"
                  className="rounded border border-slate-300 bg-white px-2.5 py-1.5 md:col-span-2"
                />
                <div className="flex justify-end md:col-span-2">
                  <button
                    type="submit"
                    disabled={busy !== null}
                    className="rounded-md bg-violet-700 px-4 py-1.5 font-medium text-white hover:bg-violet-800"
                  >
                    保存至 6 维商业案例库
                  </button>
                </div>
              </form>
            )}
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            {/* 左：6 维案例勾选列表 */}
            <div className="space-y-3 lg:col-span-7">
              {filteredCases.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center text-xs text-slate-500">
                  暂无符合筛选条件的 6 维商业案例。可先运行每周周报自动沉淀，或点击上方「手工录入 6 维商业案例」。
                </div>
              ) : (
                filteredCases.map((c) => {
                  const cred = c.credibility;
                  const blocked = cred.blocked_from_boss_report || cred.credibility_grade === "C";
                  const checked = selectedCaseIds.includes(c.doc_id);
                  return (
                    <div
                      key={c.doc_id}
                      className={`rounded-xl border p-4 text-xs space-y-2 transition-opacity ${
                        cred.is_stale_gt_6m ? "border-slate-200 bg-slate-50 opacity-80" : "border-slate-200 bg-white"
                      }`}
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <label className="flex items-start gap-2 cursor-pointer">
                          <input
                            type="checkbox"
                            disabled={blocked}
                            checked={checked}
                            onChange={() =>
                              setSelectedCaseIds((prev) =>
                                prev.includes(c.doc_id)
                                  ? prev.filter((x) => x !== c.doc_id)
                                  : [...prev, c.doc_id],
                              )
                            }
                            className="mt-0.5"
                          />
                          <div>
                            <div className="font-bold text-slate-900">{c.title}</div>
                            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px]">
                              <ScopeBadge scope={c.visibility_scope} compact />
                              <span
                                className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-semibold ${gradeBadgeClass(
                                  cred.credibility_grade,
                                )}`}
                              >
                                <Award className="h-3 w-3" />
                                {cred.credibility_grade} 级
                              </span>
                              {cred.multi_source_verified && (
                                <span className="inline-flex items-center gap-0.5 rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
                                  <CheckCircle2 className="h-3 w-3" /> 多源印证
                                </span>
                              )}
                              {cred.is_stale_gt_6m && (
                                <span className="rounded bg-slate-200 px-1.5 py-0.5 text-slate-700">
                                  超 6 个月时效衰减 ({cred.published_at})
                                </span>
                              )}
                              {c.is_counter_sample && (
                                <span className="rounded bg-amber-100 px-1.5 py-0.5 font-medium text-amber-800">
                                  反方失败/证伪样本
                                </span>
                              )}
                              {blocked && (
                                <span className="inline-flex items-center gap-1 rounded bg-rose-100 px-1.5 py-0.5 font-semibold text-rose-800">
                                  <ShieldAlert className="h-3 w-3" /> 疑似夸大/C级拦截禁入汇报
                                </span>
                              )}
                            </div>
                          </div>
                        </label>
                      </div>

                      <div className="grid grid-cols-1 gap-2 rounded-lg bg-slate-50 p-2.5 text-[11px] sm:grid-cols-2">
                        <div><span className="font-semibold text-slate-700">1. 基线痛点：</span>{JSON.stringify(c.industry_baseline)}</div>
                        <div><span className="font-semibold text-slate-700">2. 技术方案：</span>{JSON.stringify(c.tech_solution)}</div>
                        <div><span className="font-semibold text-slate-700">3. 真实 TCO：</span>{JSON.stringify(c.tco)}</div>
                        <div><span className="font-semibold text-slate-700">4. 收益盈利：</span>{JSON.stringify(c.roi_profit)}</div>
                        <div className="sm:col-span-2">
                          <span className="font-semibold text-slate-700">5. 踩坑边界：</span>{JSON.stringify(c.pitfalls)}
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            {/* 右：三套老板汇报模板 + 模型选择 + JSON 导出 */}
            <section className="dfy-surface rounded-xl border border-violet-200 bg-white p-5 space-y-4 text-xs lg:col-span-5">
              <div>
                <h2 className="text-sm font-bold text-slate-900">三套老板汇报与新 API 深度分析出口</h2>
                <p className="mt-0.5 text-[11px] text-slate-500">
                  已勾选 <strong>{selectedCaseIds.length}</strong> 份 A/B 级案例；C 级与疑似夸大素材已在前后端双层硬隔离。
                </p>
              </div>

              <div className="space-y-2">
                {BOSS_TEMPLATES.map((tpl) => (
                  <button
                    key={tpl.kind}
                    type="button"
                    onClick={() => setTemplateKind(tpl.kind)}
                    className={`w-full rounded-lg border p-3 text-left ${
                      templateKind === tpl.kind
                        ? "border-violet-600 bg-violet-50/70 text-violet-950"
                        : "border-slate-200 hover:bg-slate-50"
                    }`}
                  >
                    <div className="font-semibold">{tpl.title}</div>
                    <div className="mt-0.5 text-[11px] text-slate-600">{tpl.desc}</div>
                  </button>
                ))}
              </div>

              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <label>
                  <span className="block font-medium text-slate-700">指定 FinOps 分析模型 Provider</span>
                  <select
                    value={selectedProviderId}
                    onChange={(e) => setSelectedProviderId(e.target.value)}
                    className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5"
                  >
                    <option value="">自动（HIGH_IQ 主备路由）</option>
                    {providers.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.display_name} · {p.model_name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  <span className="block font-medium text-slate-700">可选模型名覆盖</span>
                  <input
                    type="text"
                    value={modelOverride}
                    onChange={(e) => setModelOverride(e.target.value)}
                    placeholder="如 deepseek-reasoner / qwen2.5:7b"
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                  />
                </label>
              </div>

              <textarea
                rows={2}
                value={bossCustomInst}
                onChange={(e) => setBossCustomInst(e.target.value)}
                placeholder="补充针对老板口吻、重点预算红线或团队现有人力的要求（可选）"
                className="w-full rounded border border-slate-300 p-2.5"
              />

              <button
                type="button"
                disabled={busy !== null || selectedCaseIds.length === 0}
                onClick={() => void handleGenerateBossReport()}
                className="w-full rounded-lg bg-violet-700 px-4 py-2 font-medium text-white hover:bg-violet-800 disabled:opacity-50"
              >
                {busy === "boss_report" ? "生成中..." : "一键生成老板汇报与 JSON 分析包"}
              </button>

              {bossReport && (
                <div className="space-y-2 border-t border-slate-200 pt-3">
                  {bossReport.stale_warnings.length > 0 && (
                    <div className="flex items-start gap-1.5 rounded border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-800">
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>{bossReport.stale_warnings.join("；")}</span>
                    </div>
                  )}
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={() => void navigator.clipboard?.writeText(bossReport.markdown_draft)}
                      className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-50"
                    >
                      <ClipboardCopy className="h-3.5 w-3.5" />
                      <span>复制 Markdown 草稿</span>
                    </button>
                    <button
                      type="button"
                      onClick={handleDownloadJson}
                      className="inline-flex items-center gap-1 rounded border border-teal-300 bg-teal-50 px-2.5 py-1 font-medium text-teal-800 hover:bg-teal-100"
                    >
                      <Download className="h-3.5 w-3.5" />
                      <span>导出结构化 JSON 数据包</span>
                    </button>
                  </div>
                  <pre className="max-h-72 overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-200 bg-slate-50 p-3 text-[11px] leading-relaxed text-slate-800">
                    {bossReport.markdown_draft}
                  </pre>
                </div>
              )}
            </section>
          </div>
        </div>
      )}

      {/* TAB 3: 自然语言调权与外源定时配置 */}
      {tab === "tuning" && settings && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4 text-xs lg:col-span-6">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-bold text-slate-900">自然语言调权与当前专题权重表</h2>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={busy !== null || settings.weight_history.length === 0}
                  onClick={() => void insightsApi.rollbackWeights().then(() => loadAll())}
                  className="inline-flex items-center gap-1 rounded border border-slate-300 px-2.5 py-1 text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>回滚上一步</span>
                </button>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void insightsApi.resetWeights().then(() => loadAll())}
                  className="rounded border border-rose-200 bg-rose-50 px-2.5 py-1 font-medium text-rose-700 hover:bg-rose-100"
                >
                  一键重置权重
                </button>
              </div>
            </div>

            <form onSubmit={handleNlFeedback} className="flex gap-2">
              <input
                type="text"
                value={nlInput}
                onChange={(e) => setNlInput(e.target.value)}
                placeholder="例：多关注开源兵器生态和降本增效ROI，少看通用概念（高危权限修改将被 0-Token 拦截）"
                className="flex-1 rounded border border-slate-300 px-3 py-1.5"
              />
              <button
                type="submit"
                disabled={busy !== null}
                className="rounded bg-violet-700 px-3.5 py-1.5 font-medium text-white hover:bg-violet-800"
              >
                解析调权提案
              </button>
            </form>

            <div className="space-y-1.5">
              {Object.entries(settings.topic_weights).map(([topic, w]) => {
                const eff = settings.effective_weights[topic] ?? w;
                const streak = settings.recent_topic_streak[topic] ?? 0;
                return (
                  <div
                    key={topic}
                    className="flex items-center justify-between rounded border border-slate-100 bg-slate-50 px-3 py-1.5"
                  >
                    <span className="font-medium text-slate-800">{topic}</span>
                    <div className="flex items-center gap-2 font-mono text-[11px]">
                      <span>设定 {w}</span>
                      {streak >= 2 && (
                        <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-800">
                          连榜 {streak} 周·疲劳降权至 {eff}
                        </span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            {settings.weight_proposals.length > 0 && (
              <div className="space-y-2 border-t border-slate-100 pt-3">
                <div className="font-semibold text-slate-800">近期自然语言调权提案（对比确认后生效）：</div>
                {settings.weight_proposals.slice(0, 5).map((p) => (
                  <div key={p.proposal_id} className="rounded-lg border border-slate-200 p-3 space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-slate-900">「{p.instruction}」</span>
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px]">
                        {p.status}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-600">{p.summary}</div>
                    {p.status === "PENDING" && (
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => void handleApplyProposal(p.proposal_id)}
                        className="rounded bg-emerald-700 px-3 py-1 text-[11px] font-medium text-white hover:bg-emerald-800"
                      >
                        确认应用该调权
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4 text-xs lg:col-span-6">
            <h2 className="text-sm font-bold text-slate-900">每周定时任务、合规 RSS 信源与轻量主动建议</h2>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="flex items-center gap-2 rounded border border-slate-200 p-2.5">
                <input
                  type="checkbox"
                  checked={enabledDraft}
                  onChange={(e) => setEnabledDraft(e.target.checked)}
                />
                <span className="font-medium text-slate-800">启用每周自动生成洞察周报</span>
              </label>
              <label className="flex items-center gap-2 rounded border border-slate-200 p-2.5">
                <input
                  type="checkbox"
                  checked={nudgeDraft}
                  onChange={(e) => setNudgeDraft(e.target.checked)}
                />
                <span className="font-medium text-slate-800">开启事件驱动轻量私聊建议（默认关）</span>
              </label>
            </div>

            <label className="block">
              <span className="font-medium text-slate-700">每周定时 Cron（默认周日晚 20:30）</span>
              <input
                type="text"
                value={cronDraft}
                onChange={(e) => setCronDraft(e.target.value)}
                className="mt-1 w-full rounded border border-slate-300 px-3 py-1.5 font-mono"
              />
            </label>

            <label className="block">
              <span className="font-medium text-slate-700">自定义语义专注提示词</span>
              <textarea
                rows={3}
                value={focusPromptDraft}
                onChange={(e) => setFocusPromptDraft(e.target.value)}
                className="mt-1 w-full rounded border border-slate-300 p-2.5"
              />
            </label>

            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleSaveSettings()}
              className="rounded-md bg-violet-700 px-4 py-1.5 font-medium text-white hover:bg-violet-800"
            >
              保存每周洞察配置
            </button>

            <div className="border-t border-slate-100 pt-3 space-y-2">
              <div className="font-semibold text-slate-800">已托管合规公开聚合 / RSS 信源（单源异常自动降级）：</div>
              {settings.rss_sources.map((src) => (
                <div
                  key={src.id}
                  className="flex items-center justify-between gap-2 rounded border border-slate-200 bg-slate-50 px-3 py-2"
                >
                  <div className="min-w-0">
                    <div className="font-medium text-slate-900">{src.name}</div>
                    <div className="truncate font-mono text-[10px] text-slate-500">{src.url}</div>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      const next = settings.rss_sources.map((s) =>
                        s.id === src.id ? { ...s, enabled: !s.enabled } : s,
                      );
                      void insightsApi.updateSettings({ rss_sources: next }).then(() => loadAll());
                    }}
                    className={`shrink-0 rounded px-2.5 py-1 font-medium ${
                      src.enabled
                        ? "bg-emerald-100 text-emerald-800"
                        : "bg-slate-200 text-slate-600"
                    }`}
                  >
                    {src.enabled ? "已启用" : "已停用"}
                  </button>
                </div>
              ))}
              <div className="flex gap-2 pt-1">
                <input
                  type="text"
                  value={rssNameInput}
                  onChange={(e) => setRssNameInput(e.target.value)}
                  placeholder="信源名称"
                  className="w-32 rounded border border-slate-300 px-2.5 py-1.5"
                />
                <input
                  type="url"
                  value={rssUrlInput}
                  onChange={(e) => setRssUrlInput(e.target.value)}
                  placeholder="https://... RSS/Atom/JSON 公开聚合源"
                  className="flex-1 rounded border border-slate-300 px-2.5 py-1.5"
                />
                <button
                  type="button"
                  onClick={() => void handleAddRssSource()}
                  className="rounded border border-violet-300 bg-violet-50 px-3 py-1.5 font-medium text-violet-800"
                >
                  添加
                </button>
              </div>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
