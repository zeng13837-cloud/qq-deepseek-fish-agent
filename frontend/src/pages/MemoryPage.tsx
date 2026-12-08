import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  GitMerge,
  History,
  Plus,
  RotateCcw,
  Save,
  SlidersHorizontal,
  Trash2,
  XCircle,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  evolutionApi,
  type MemoryProposalItem,
  type ReviewAction,
} from "../api/evolution";
import {
  type CoreMemoryItem,
  type CoreMemoryVersion,
  type L0BudgetSummary,
  type MemoryCategory,
  type MemoryLayer,
  memoriesApi,
} from "../api/memories";
import { PrivatePersonaAsrPanel } from "../components/PrivatePersonaAsrPanel";
import { TeachingPopover } from "../components/TeachingPopover";
import { TrackBadge } from "../components/TrackBadge";

function estimateLocalTokens(title: string, content: string): number {
  const txt = `${title.trim()}\n${content.trim()}`.trim();
  if (!txt) return 0;
  let cjk = 0;
  for (const ch of txt) {
    if (ch >= "\u4e00" && ch <= "\u9fff") cjk += 1;
  }
  const other = txt.length - cjk;
  return Math.max(1, Math.ceil(cjk * 1.5 + other / 3.5));
}

export function MemoryPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [activeTab, setActiveTab] = useState<"rules" | "proposals" | "persona_asr">(
    searchParams.get("tab") === "proposals"
      ? "proposals"
      : searchParams.get("tab") === "persona_asr"
        ? "persona_asr"
        : "rules",
  );
  const [items, setItems] = useState<CoreMemoryItem[]>([]);
  const [l0Budget, setL0Budget] = useState<L0BudgetSummary>({
    used_tokens: 0,
    limit_tokens: 800,
    remaining_tokens: 800,
    is_warning: false,
    is_over_limit: false,
  });
  const [selected, setSelected] = useState<CoreMemoryItem | null>(null);
  const [versions, setVersions] = useState<CoreMemoryVersion[]>([]);

  // 纠偏提案箱状态（Phase 6）
  const [proposals, setProposals] = useState<MemoryProposalItem[]>([]);
  const [pendingCount, setPendingCount] = useState(0);
  const [proposalFilter, setProposalFilter] = useState<string>("PENDING");
  const [selectedProposal, setSelectedProposal] = useState<MemoryProposalItem | null>(null);
  const [contextExpanded, setContextExpanded] = useState(false);
  const [pendingModifyProposal, setPendingModifyProposal] = useState<MemoryProposalItem | null>(null);

  // 编辑表单
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [layer, setLayer] = useState<MemoryLayer>("L0_CORE");
  const [category, setCategory] = useState<MemoryCategory>("OWNER_PREF");
  const [scope, setScope] = useState<"PUBLIC_GROUP" | "PRIVATE_OWNER">("PRIVATE_OWNER");
  const [priority, setPriority] = useState(50);
  const [isEnabled, setIsEnabled] = useState(true);
  const [reason, setReason] = useState("");

  const [busy, setBusy] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadMemories = useCallback(async () => {
    setError(null);
    try {
      const [res, propRes] = await Promise.all([
        memoriesApi.list(),
        evolutionApi.listMemoryProposals({
          status: proposalFilter || undefined,
          limit: 80,
        }),
      ]);
      setItems(res.items);
      setL0Budget(res.l0_budget);
      setProposals(propRes.items);
      setPendingCount(propRes.pending_count);
      setSelectedProposal((prev) => {
        if (!prev) return propRes.items[0] || null;
        return propRes.items.find((p) => p.id === prev.id) || propRes.items[0] || null;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载核心记忆与提案箱失败");
    }
  }, [proposalFilter]);

  useEffect(() => {
    void loadMemories();
  }, [loadMemories]);

  const selectItem = async (item: CoreMemoryItem | null) => {
    setSelected(item);
    setBanner(null);
    setError(null);
    if (!item) {
      setTitle("");
      setContent("");
      setLayer("L0_CORE");
      setCategory("OWNER_PREF");
      setScope("PRIVATE_OWNER");
      setPriority(50);
      setIsEnabled(true);
      setReason("");
      setVersions([]);
      return;
    }
    setTitle(item.title);
    setContent(item.content);
    setLayer(item.memory_layer);
    setCategory(item.category);
    setScope(item.visibility_scope);
    setPriority(item.priority);
    setIsEnabled(item.is_enabled);
    setReason("");
    try {
      const vRes = await memoriesApi.versions(item.id);
      setVersions(vRes.versions);
    } catch {
      setVersions([]);
    }
  };

  const draftTokens = useMemo(() => estimateLocalTokens(title, content), [title, content]);
  const projectedL0 = useMemo(() => {
    const othersUsed =
      selected && selected.memory_layer === "L0_CORE" && selected.is_enabled
        ? Math.max(0, l0Budget.used_tokens - selected.token_count)
        : l0Budget.used_tokens;
    if (layer !== "L0_CORE" || !isEnabled) return othersUsed;
    return othersUsed + draftTokens;
  }, [selected, l0Budget.used_tokens, layer, isEnabled, draftTokens]);

  const overBudget = projectedL0 > 800;

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (overBudget) return;
    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      if (pendingModifyProposal) {
        const res = await evolutionApi.reviewMemoryProposal(pendingModifyProposal.id, {
          action: "MODIFIED_ACCEPTED",
          title,
          content,
          memory_layer: layer,
          category,
          visibility_scope: scope,
          priority,
          merge_target_memory_id: selected?.id,
          change_reason: reason.trim() || `微调采纳纠偏提案 ${pendingModifyProposal.id}`,
        });
        setL0Budget(res.l0_budget);
        setPendingModifyProposal(null);
        await loadMemories();
        if (res.memory) await selectItem(res.memory);
        setBanner(`已微调采纳提案 ${res.proposal.id} 并更新记忆快照`);
      } else if (selected) {
        const res = await memoriesApi.update(selected.id, {
          title,
          content,
          memory_layer: layer,
          category,
          visibility_scope: scope,
          priority,
          is_enabled: isEnabled,
          change_reason: reason.trim() || "后台可视化编辑",
        });
        setL0Budget(res.l0_budget);
        await loadMemories();
        await selectItem(res.item);
        setBanner(`已保存新快照 v${res.item.current_version}`);
      } else {
        const res = await memoriesApi.create({
          title,
          content,
          memory_layer: layer,
          category,
          visibility_scope: scope,
          priority,
          is_enabled: isEnabled,
          change_reason: reason.trim() || "新建核心记忆",
        });
        setL0Budget(res.l0_budget);
        await loadMemories();
        await selectItem(res.item);
        setBanner("已新建记忆并生成 v1 快照");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存核心记忆失败");
    } finally {
      setBusy(false);
    }
  };

  const handleReviewProposal = async (
    proposal: MemoryProposalItem,
    action: ReviewAction,
  ) => {
    if (action === "MODIFIED_ACCEPTED") {
      if (
        (title.trim() || content.trim()) &&
        !pendingModifyProposal &&
        !window.confirm("右侧编辑框已有草稿内容，确认载入该纠偏提案进行微调吗？")
      ) {
        return;
      }
      const mergeTargetId = proposal.target_memory_id || proposal.conflict_memory_id;
      const existingTarget = mergeTargetId ? items.find((i) => i.id === mergeTargetId) || null : null;
      await selectItem(existingTarget);
      setTitle(proposal.proposed_title);
      setContent(proposal.proposed_content);
      setLayer(proposal.proposed_layer);
      setCategory(proposal.proposed_category);
      setScope(existingTarget?.visibility_scope || "PRIVATE_OWNER");
      setIsEnabled(true);
      setReason(`微调采纳纠偏提案 ${proposal.id}`);
      setPendingModifyProposal(proposal);
      setActiveTab("rules");
      setSearchParams({});
      return;
    }

    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      const targetId = proposal.target_memory_id || proposal.conflict_memory_id || undefined;
      const existingTarget = targetId ? items.find((i) => i.id === targetId) : undefined;
      const res = await evolutionApi.reviewMemoryProposal(proposal.id, {
        action,
        visibility_scope: existingTarget?.visibility_scope,
        merge_target_memory_id: action === "MERGED" ? targetId : undefined,
      });
      setL0Budget(res.l0_budget);
      await loadMemories();
      setBanner(
        action === "REJECTED"
          ? `已驳回提案 ${proposal.id}`
          : `提案 ${proposal.id} 已按 ${action} 完成处置并同步核心记忆`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "处置纠偏提案失败");
    } finally {
      setBusy(false);
    }
  };

  const handleRollback = async (versionNo: number) => {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      const res = await memoriesApi.rollback(selected.id, versionNo);
      setL0Budget(res.l0_budget);
      await loadMemories();
      await selectItem(res.item);
      setBanner(`已回滚至 v${versionNo}（当前新版本 v${res.item.current_version}）`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "回滚失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900">核心记忆与 SOP 管理台</h1>
            <TeachingPopover tipKey={activeTab === "proposals" ? "correction_proposals" : "l0_token_budget"} />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            维护 L0 常驻底线（&le; 800 Tokens 硬上限）、L1 按需 SOP 及 `/纠偏` 记忆变更提案箱。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-slate-200 bg-white p-1 text-xs">
            <button
              type="button"
              onClick={() => {
                setActiveTab("rules");
                setSearchParams({});
              }}
              className={`rounded-md px-3 py-1.5 font-medium ${
                activeTab === "rules"
                  ? "bg-blue-700 text-white"
                  : "text-slate-600 hover:bg-slate-50"
              }`}
            >
              生效规则 (L0/L1)
            </button>
            <button
              type="button"
              onClick={() => {
                setActiveTab("proposals");
                setSearchParams({ tab: "proposals" });
              }}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium ${
                activeTab === "proposals"
                  ? "bg-blue-700 text-white"
                  : "text-slate-600 hover:bg-slate-50"
              }`}
            >
              <span>纠偏提案箱</span>
              <span
                className={`rounded-full px-1.5 py-0.2 font-mono text-[11px] tabular-nums ${
                  pendingCount > 0
                    ? "bg-red-600 text-white"
                    : "bg-slate-200 text-slate-600"
                }`}
              >
                {pendingCount}
              </span>
            </button>
            <button
              type="button"
              onClick={() => {
                setActiveTab("persona_asr");
                setSearchParams({ tab: "persona_asr" });
              }}
              className={`rounded-md px-3 py-1.5 font-medium ${
                activeTab === "persona_asr"
                  ? "bg-violet-600 text-white"
                  : "text-slate-600 hover:bg-slate-50"
              }`}
            >
              私聊性格与语音 ASR
            </button>
          </div>

          {activeTab === "rules" && (
            <button
              type="button"
              onClick={() => {
                setPendingModifyProposal(null);
                void selectItem(null);
              }}
              className="inline-flex items-center gap-1 rounded-md bg-blue-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-blue-800"
            >
              <Plus className="h-3.5 w-3.5" />
              新建记忆条目
            </button>
          )}
        </div>
      </div>

      {/* L0 三色分段红线进度条 */}
      <section
        className={`rounded-lg border p-4 ${
          overBudget
            ? "border-red-300 bg-red-50"
            : projectedL0 >= 560
              ? "border-amber-200 bg-amber-50/70"
              : "border-slate-200 bg-white"
        }`}
      >
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <div className="text-xs font-semibold text-slate-800">
            L0 常驻核心层启用总占用（以保存时服务端 Tokenizer 为最终门禁）
          </div>
          <div className="font-mono text-sm font-semibold tabular-nums">
            服务端实测 {l0Budget.used_tokens} T · 预计保存后{" "}
            <span className={overBudget ? "text-red-700" : "text-slate-900"}>{projectedL0}</span> /{" "}
            800 Tokens
          </div>
        </div>
        <div className="mt-2.5 h-3 w-full overflow-hidden rounded-full bg-slate-200">
          <div
            className={`h-full transition-all ${
              overBudget
                ? "bg-red-600"
                : projectedL0 >= 720
                  ? "bg-red-500"
                  : projectedL0 >= 560
                    ? "bg-amber-500"
                    : "bg-green-600"
            }`}
            style={{ width: `${Math.min(100, (projectedL0 / 800) * 100)}%` }}
          />
        </div>
        {overBudget && (
          <div role="alert" className="mt-2 text-xs font-medium text-red-700">
            已超出 800 Token 硬上限！请精简 L0 正文或改放入按需加载的 L1_SOP，否则前后端均拒绝保存。
          </div>
        )}
      </section>

      {banner && (
        <div className="rounded-md border border-green-200 bg-green-50 px-4 py-2 text-xs text-green-800">
          {banner}
        </div>
      )}
      {error && (
        <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-xs text-red-700">
          {error}
        </div>
      )}

      {activeTab === "persona_asr" ? (
        <PrivatePersonaAsrPanel />
      ) : activeTab === "proposals" ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <section className="lg:col-span-5 rounded-lg border border-slate-200 bg-white flex flex-col">
            <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-200 px-3 py-2.5 text-xs">
              {[
                { key: "PENDING", label: "待审核" },
                { key: "", label: "全部提案" },
                { key: "ACCEPTED", label: "已采纳" },
                { key: "MERGED", label: "已合并" },
                { key: "REJECTED", label: "已驳回" },
              ].map((st) => (
                <button
                  key={st.key || "ALL"}
                  type="button"
                  onClick={() => setProposalFilter(st.key)}
                  className={`rounded px-2.5 py-1 font-medium ${
                    proposalFilter === st.key
                      ? "bg-blue-700 text-white"
                      : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                  }`}
                >
                  {st.label}
                </button>
              ))}
            </div>
            <div className="max-h-[640px] divide-y divide-slate-200 overflow-y-auto">
              {proposals.length === 0 ? (
                <div className="p-8 text-center text-xs text-slate-500">
                  暂无符合筛选的纠偏提案。主人发送 `/纠偏 ...` 或在「切分与检索白盒」点【送回纠偏箱】将汇聚于此。
                </div>
              ) : (
                proposals.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => {
                      setSelectedProposal(p);
                      setContextExpanded(false);
                    }}
                    className={`w-full p-3.5 text-left transition-colors ${
                      selectedProposal?.id === p.id ? "bg-blue-50/70" : "hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-700">
                          {p.proposed_layer}
                        </span>
                        <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[11px] text-blue-800">
                          {p.proposal_source === "CHAT_CORRECTION"
                            ? "QQ /纠偏"
                            : p.proposal_source === "WEB_LOG_FEEDBACK"
                              ? "白盒送回"
                              : "AI 提炼"}
                        </span>
                        {p.has_conflict && (
                          <span className="inline-flex items-center gap-0.5 rounded border border-red-200 bg-red-100 px-1.5 py-0.5 text-[11px] font-semibold text-red-800">
                            <AlertTriangle className="h-3 w-3" />
                            规则冲突
                          </span>
                        )}
                      </div>
                      <span className="font-mono text-[11px] text-slate-500 tabular-nums">
                        +{p.proposed_tokens} T · {p.status}
                      </span>
                    </div>
                    <div className="mt-1.5 text-sm font-semibold text-slate-900">
                      {p.proposed_title}
                    </div>
                    <div className="mt-0.5 line-clamp-2 text-xs text-slate-600">
                      {p.proposed_content}
                    </div>
                  </button>
                ))
              )}
            </div>
          </section>

          <section className="lg:col-span-7">
            {!selectedProposal ? (
              <div className="rounded-lg border border-dashed border-slate-300 bg-white p-12 text-center text-xs text-slate-500">
                在左侧选择一条纠偏提案进行冲突比对与四态裁决。
              </div>
            ) : (
              <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                  <div>
                    <div className="text-sm font-semibold text-slate-900">
                      {selectedProposal.proposed_title}
                    </div>
                    <div className="mt-0.5 font-mono text-[11px] text-slate-500">
                      {selectedProposal.id} · {selectedProposal.created_at} · 状态：{selectedProposal.status}
                    </div>
                  </div>
                  <span className="rounded bg-slate-100 px-2 py-1 font-mono text-xs tabular-nums text-slate-700">
                    预计 +{selectedProposal.proposed_tokens} Tokens
                  </span>
                </div>

                {selectedProposal.has_conflict && selectedProposal.conflict_detail && (
                  <div className="rounded-lg border border-red-300 border-l-4 border-l-red-600 bg-red-50/90 p-3.5 text-xs text-red-900 space-y-1.5">
                    <div className="flex items-center gap-1.5 font-semibold">
                      <AlertTriangle className="h-4 w-4 text-red-700" />
                      <span>检测到与现有生效规则冲突（需人工裁决）</span>
                    </div>
                    <ul className="list-disc pl-5 space-y-0.5">
                      {(selectedProposal.conflict_detail.reasons || []).map((r) => (
                        <li key={r}>{r}</li>
                      ))}
                    </ul>
                  </div>
                )}

                <div className="grid grid-cols-1 gap-3 md:grid-cols-2 text-xs">
                  <div
                    className={`rounded-lg border p-3 space-y-2 ${
                      selectedProposal.conflict_detail
                        ? "border-red-300 bg-red-50/40"
                        : "border-dashed border-slate-300 bg-slate-50"
                    }`}
                  >
                    <div className="font-semibold text-slate-800">现有生效规则（基准对照）</div>
                    {selectedProposal.conflict_detail ? (
                      <>
                        <div className="flex items-center justify-between text-[11px] text-slate-600">
                          <span>
                            [{selectedProposal.conflict_detail.existing_layer} ·{" "}
                            {selectedProposal.conflict_detail.existing_category}]{" "}
                            {selectedProposal.conflict_detail.existing_title}
                          </span>
                          <TrackBadge scope={selectedProposal.conflict_detail.existing_scope} compact />
                        </div>
                        <p className="whitespace-pre-wrap rounded bg-white p-2 text-slate-800 border border-red-200">
                          {selectedProposal.conflict_detail.existing_content}
                        </p>
                      </>
                    ) : (
                      <div className="text-slate-500">无冲突旧规则（审批采纳后将作为新条目写入）</div>
                    )}
                  </div>

                  <div
                    className={`rounded-lg border p-3 space-y-2 ${
                      selectedProposal.has_conflict
                        ? "border-amber-300 bg-amber-50/40"
                        : "border-blue-300 bg-blue-50/40"
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-800">候选提案内容</span>
                      {selectedProposal.proposed_layer === "L0_CORE" &&
                        l0Budget.used_tokens + selectedProposal.proposed_tokens > 800 && (
                          <span className="rounded bg-red-100 px-1.5 py-0.5 text-[11px] font-semibold text-red-700">
                            将超 800T 上限
                          </span>
                        )}
                    </div>
                    <div className="text-[11px] text-slate-600">
                      [{selectedProposal.proposed_layer} · {selectedProposal.proposed_category}]
                    </div>
                    <p className="whitespace-pre-wrap rounded bg-white p-2 text-slate-800 border border-slate-200">
                      {selectedProposal.proposed_content}
                    </p>
                  </div>
                </div>

                {/* 现场上下文折叠面板 */}
                <div className="rounded-md border border-slate-200">
                  <button
                    type="button"
                    aria-expanded={contextExpanded}
                    onClick={() => setContextExpanded((v) => !v)}
                    className="flex w-full items-center justify-between px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <span>触发来源与现场上下文（原提问 / 回答 / 命中切片）</span>
                    {contextExpanded ? (
                      <ChevronDown className="h-4 w-4" />
                    ) : (
                      <ChevronRight className="h-4 w-4" />
                    )}
                  </button>
                  {contextExpanded && (
                    <div className="border-t border-slate-200 bg-slate-50 p-3 text-xs space-y-2">
                      <div>
                        <span className="font-semibold text-slate-700">原始提问：</span>
                        <span className="text-slate-700">{selectedProposal.original_query || "（无）"}</span>
                      </div>
                      <div>
                        <span className="font-semibold text-slate-700">历史回答：</span>
                        <p className="mt-1 whitespace-pre-wrap rounded bg-white p-2 border border-slate-200 text-slate-700">
                          {selectedProposal.original_answer || "（无）"}
                        </p>
                      </div>
                      {selectedProposal.retrieved_context.length > 0 && (
                        <div>
                          <span className="font-semibold text-slate-700">
                            命中切片现场（{selectedProposal.retrieved_context.length} 条）：
                          </span>
                          <pre className="mt-1 max-h-36 overflow-y-auto whitespace-pre-wrap rounded bg-white p-2 border border-slate-200 font-sans text-[11px] text-slate-600">
                            {JSON.stringify(selectedProposal.retrieved_context, null, 2)}
                          </pre>
                        </div>
                      )}
                    </div>
                  )}
                </div>

                {selectedProposal.status === "PENDING" ? (
                  <div className="flex flex-wrap items-center justify-end gap-2 border-t border-slate-100 pt-3 text-xs">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleReviewProposal(selectedProposal, "REJECTED")}
                      className="inline-flex items-center gap-1 rounded border border-red-200 bg-white px-3 py-1.5 font-medium text-red-700 hover:bg-red-50 disabled:opacity-45"
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      驳回
                    </button>
                    {(selectedProposal.target_memory_id || selectedProposal.conflict_memory_id) && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleReviewProposal(selectedProposal, "MERGED")}
                        className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-45"
                      >
                        <GitMerge className="h-3.5 w-3.5" />
                        合并至冲突记忆
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleReviewProposal(selectedProposal, "MODIFIED_ACCEPTED")}
                      className="inline-flex items-center gap-1 rounded border border-blue-300 bg-blue-50 px-3 py-1.5 font-medium text-blue-800 hover:bg-blue-100 disabled:opacity-45"
                    >
                      <SlidersHorizontal className="h-3.5 w-3.5" />
                      微调后采纳
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleReviewProposal(selectedProposal, "ACCEPTED")}
                      className="inline-flex items-center gap-1 rounded bg-blue-700 px-3.5 py-1.5 font-medium text-white hover:bg-blue-800 disabled:opacity-45"
                    >
                      <Check className="h-3.5 w-3.5" />
                      直接采纳写入
                    </button>
                  </div>
                ) : (
                  <div className="rounded bg-slate-50 px-3 py-2 text-xs text-slate-600">
                    该提案已于 {selectedProposal.reviewed_at || "-"} 完成处置（终态：{selectedProposal.status}）。
                  </div>
                )}
              </div>
            )}
          </section>
        </div>
      ) : (
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* 记忆列表 */}
        <section className="lg:col-span-5 rounded-lg border border-slate-200 bg-white divide-y divide-slate-200 max-h-[680px] overflow-y-auto">
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => void selectItem(item)}
              className={`w-full p-3.5 text-left transition-colors ${
                selected?.id === item.id ? "bg-blue-50/70" : "hover:bg-slate-50"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <span
                    className={`rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
                      item.memory_layer === "L0_CORE"
                        ? "bg-blue-100 text-blue-800"
                        : "bg-slate-100 text-slate-700"
                    }`}
                  >
                    {item.memory_layer}
                  </span>
                  <TrackBadge scope={item.visibility_scope} compact />
                  {!item.is_enabled && (
                    <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[11px] text-slate-600">
                      已停用
                    </span>
                  )}
                </div>
                <span className="font-mono text-[11px] tabular-nums text-slate-500">
                  {item.token_count} T · v{item.current_version}
                </span>
              </div>
              <div className="mt-1.5 text-sm font-semibold text-slate-900">{item.title}</div>
              <div className="mt-0.5 line-clamp-2 text-xs text-slate-600">{item.content}</div>
            </button>
          ))}
        </section>

        {/* 编辑器 + 历史快照 */}
        <section className="lg:col-span-7 space-y-4">
          <form onSubmit={handleSave} className="rounded-lg border border-slate-200 bg-white p-4 space-y-3">
            {pendingModifyProposal && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-blue-200 bg-blue-50 px-3 py-2 text-xs text-blue-900">
                <span>
                  正在微调纠偏提案 <span className="font-mono font-semibold">{pendingModifyProposal.id}</span>
                  ：提交保存后将写入核心记忆并自动将提案标记为 MODIFIED_ACCEPTED。
                </span>
                <button
                  type="button"
                  onClick={() => setPendingModifyProposal(null)}
                  className="text-blue-700 underline hover:text-blue-900"
                >
                  取消微调模式
                </button>
              </div>
            )}
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900">
                {selected ? `编辑记忆（v${selected.current_version}）` : "新建记忆规则"}
              </h2>
              {selected && (
                <button
                  type="button"
                  onClick={async () => {
                    if (!window.confirm(`确定删除核心记忆「${selected.title}」吗？该条目的版本快照将一并删除。`)) {
                      return;
                    }
                    setError(null);
                    try {
                      await memoriesApi.remove(selected.id);
                      await loadMemories();
                      await selectItem(null);
                      setBanner("已删除核心记忆条目");
                    } catch (err) {
                      setError(err instanceof Error ? err.message : "删除核心记忆失败");
                    }
                  }}
                  className="inline-flex items-center gap-1 text-xs text-red-700 hover:underline"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  删除条目
                </button>
              )}
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-xs">
              <label>
                <span className="block font-medium text-slate-600">记忆层级</span>
                <select
                  value={layer}
                  onChange={(e) => setLayer(e.target.value as MemoryLayer)}
                  className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                >
                  <option value="L0_CORE">L0_CORE (常驻 &le; 800T)</option>
                  <option value="L1_SOP">L1_SOP (按需操作手册)</option>
                  <option value="L1_PROFILE">L1_PROFILE (群友画像)</option>
                </select>
              </label>
              <label>
                <span className="block font-medium text-slate-600">分类</span>
                <select
                  value={category}
                  onChange={(e) => setCategory(e.target.value as MemoryCategory)}
                  className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                >
                  <option value="OWNER_PREF">主人偏好</option>
                  <option value="PERSONA">人设基线</option>
                  <option value="PRIVACY_RULE">隐私铁律</option>
                  <option value="SOP_RULE">SOP 规则</option>
                  <option value="MEMBER_PORTRAIT">群友画像</option>
                </select>
              </label>
              <label>
                <span className="block font-medium text-slate-600">可见域</span>
                <select
                  value={scope}
                  onChange={(e) =>
                    setScope(e.target.value as "PUBLIC_GROUP" | "PRIVATE_OWNER")
                  }
                  className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                >
                  <option value="PRIVATE_OWNER">PRIVATE_OWNER</option>
                  <option value="PUBLIC_GROUP">PUBLIC_GROUP</option>
                </select>
              </label>
            </div>

            <div>
              <label className="mb-1 block text-xs font-medium text-slate-700">规则标题</label>
              <input
                type="text"
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                className="w-full rounded border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>

            <div>
              <div className="mb-1 flex justify-between text-xs">
                <label className="font-medium text-slate-700">规则正文</label>
                <span className="font-mono tabular-nums text-slate-500">
                  本地预估 ~{draftTokens} Tokens
                </span>
              </div>
              <textarea
                rows={5}
                required
                value={content}
                onChange={(e) => setContent(e.target.value)}
                className="w-full rounded border border-slate-300 p-2.5 text-sm"
              />
              {category === "MEMBER_PORTRAIT" && (
                <div className="mt-1 text-[11px] text-amber-700">
                  隐私红线：群友画像仅可记录协作偏好与擅长领域，严禁写入身份证/手机号/住址等敏感 PII。
                </div>
              )}
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-xs items-center">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={isEnabled}
                  onChange={(e) => setIsEnabled(e.target.checked)}
                />
                <span>当前启用注入</span>
              </label>
              <label className="flex items-center gap-2">
                <span>优先级</span>
                <input
                  type="number"
                  min={1}
                  max={9999}
                  value={priority}
                  onChange={(e) => setPriority(Number(e.target.value))}
                  className="w-20 rounded border border-slate-300 px-2 py-1 font-mono"
                />
              </label>
              <input
                type="text"
                placeholder="变更说明（记入快照）"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                className="rounded border border-slate-300 px-2.5 py-1.5"
              />
            </div>

            <div className="flex justify-end">
              <button
                type="submit"
                disabled={busy || overBudget}
                className="inline-flex items-center gap-1.5 rounded-md bg-blue-700 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:cursor-not-allowed disabled:opacity-45"
              >
                <Save className="h-3.5 w-3.5" />
                <span>保存并生成版本快照</span>
              </button>
            </div>
          </form>

          {selected && (
            <div className="rounded-lg border border-slate-200 bg-white p-4 space-y-2.5">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
                <History className="h-4 w-4 text-slate-500" />
                版本快照历史与一键回滚（{versions.length} 个版本）
              </div>
              <div className="max-h-60 divide-y divide-slate-200 overflow-y-auto text-xs">
                {versions.map((v) => (
                  <div key={v.id} className="py-2.5 space-y-1">
                    <div className="flex items-center justify-between">
                      <div>
                        <span className="font-mono font-semibold text-slate-900">
                          v{v.version_no}
                        </span>
                        <span className="ml-2 text-slate-600">{v.change_reason}</span>
                      </div>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleRollback(v.version_no)}
                        className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                      >
                        <RotateCcw className="h-3 w-3" />
                        回滚到此版本
                      </button>
                    </div>
                    <div className="rounded bg-slate-50 p-2 text-slate-700 whitespace-pre-wrap">
                      {v.content}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>
      </div>
      )}
    </div>
  );
}
