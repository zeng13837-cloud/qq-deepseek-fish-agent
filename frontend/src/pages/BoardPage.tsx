import {
  CheckCircle2,
  ClipboardCopy,
  ExternalLink,
  Filter,
  Inbox,
  Layers,
  Lock,
  RotateCcw,
  Search,
  ShieldAlert,
  Sparkles,
  X,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  advisorBoardApi,
  type BoardCardItem,
  type BoardComposeResponse,
  type BoardTopicSummary,
} from "../api/advisorBoard";
import type { VisibilityScope } from "../api/kb";
import { TeachingPopover } from "../components/TeachingPopover";
import { TrackBadge } from "../components/TrackBadge";

const DOC_KIND_LABELS: Record<string, string> = {
  INSIGHT_CARD: "灵感卡片",
  TOPIC_DIGEST: "专题摘要",
  CONSOLIDATED_SPEC: "工程/规则规范",
  DOC_ARCHIVE: "开源兵器/商业案例",
  PRIVATE_NOTE: "私密批注",
};

const MATURITY_LABELS: Record<string, string> = {
  EMERGING: "萌芽期",
  DISCUSSING: "讨论中",
  TO_VERIFY: "待验证",
  ADOPTED: "已采纳",
  DISCARDED: "已归档",
};

export function BoardPage() {
  // 多维筛选状态（默认 0-Token SQL/FTS5 即时筛选，仅显式点击语义搜索时走向量）
  const [visibilityScope, setVisibilityScope] = useState<VisibilityScope | "">("");
  const [phaseMode, setPhaseMode] = useState<"CURRENT_AND_INHERITED" | "ALL" | "EXACT">(
    "CURRENT_AND_INHERITED",
  );
  const [phaseFilter, setPhaseFilter] = useState("");
  const [docKind, setDocKind] = useState("");
  const [maturityStatus, setMaturityStatus] = useState("");
  const [topicName, setTopicName] = useState("");
  const [statusFilter, setStatusFilter] = useState("PUBLISHED");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [keywordQ, setKeywordQ] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [semanticDraft, setSemanticDraft] = useState("");
  const [activeSemanticQ, setActiveSemanticQ] = useState("");

  // 列表数据与元数据
  const [cards, setCards] = useState<BoardCardItem[]>([]);
  const [total, setTotal] = useState(0);
  const [searchMode, setSearchMode] = useState<"sql_0token" | "semantic">("sql_0token");
  const [topicsSummary, setTopicsSummary] = useState<BoardTopicSummary[]>([]);
  const [phaseFacets, setPhaseFacets] = useState<Record<string, number>>({});
  const [activePhase, setActivePhase] = useState("INCUBATION");
  const [inheritedPhases, setInheritedPhases] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);

  // 多卡组稿篮与回流状态（selectedCardMap 跨筛选持久化已勾卡片，避免切过滤丢卡片）
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selectedCardMap, setSelectedCardMap] = useState<Record<string, BoardCardItem>>({});
  const [includePrivateNotes, setIncludePrivateNotes] = useState(false);
  const [composeInstruction, setComposeInstruction] = useState("");
  const [composing, setComposing] = useState(false);
  const [composeRes, setComposeRes] = useState<BoardComposeResponse | null>(null);

  const [draftTitle, setDraftTitle] = useState("");
  const [draftTopic, setDraftTopic] = useState("");
  const [draftContentMd, setDraftContentMd] = useState("");
  const [backflowScope, setBackflowScope] = useState<VisibilityScope>("PRIVATE_OWNER");
  const [confirmMixOverride, setConfirmMixOverride] = useState(false);
  const [backflowing, setBackflowing] = useState(false);
  const [backflowResult, setBackflowResult] = useState<{
    raw_message_id: string | null;
    visibility_scope: VisibilityScope;
    source_type: string;
  } | null>(null);

  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const fetchSeqRef = useRef(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQ(keywordQ.trim());
    }, 200);
    return () => window.clearTimeout(timer);
  }, [keywordQ]);

  const loadCards = useCallback(async () => {
    const reqSeq = ++fetchSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await advisorBoardApi.listBoardCards({
        visibility_scope: visibilityScope,
        topic_name: topicName.trim() || undefined,
        doc_kind: docKind || undefined,
        maturity_status: maturityStatus || undefined,
        phase: phaseFilter.trim() || undefined,
        phase_mode: phaseMode,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        status: statusFilter || undefined,
        q: debouncedQ || undefined,
        semantic_q: activeSemanticQ.trim() || undefined,
        limit: 40,
      });
      if (reqSeq !== fetchSeqRef.current) return;
      setCards(res.items);
      setTotal(res.total);
      setSearchMode(res.search_mode);
      setTopicsSummary(res.topics_summary);
      setPhaseFacets(res.facets.by_phase || {});
      setActivePhase(res.active_phase);
      setInheritedPhases(res.inherited_phases || []);
      setSelectedCardMap((prev) => {
        const next = { ...prev };
        for (const item of res.items) {
          if (next[item.id]) {
            next[item.id] = item;
          }
        }
        return next;
      });
    } catch (err) {
      if (reqSeq !== fetchSeqRef.current) return;
      setError(err instanceof Error ? err.message : "加载灵感看板失败");
    } finally {
      if (reqSeq === fetchSeqRef.current) {
        setLoading(false);
      }
    }
  }, [
    visibilityScope,
    topicName,
    docKind,
    maturityStatus,
    phaseMode,
    phaseFilter,
    dateFrom,
    dateTo,
    statusFilter,
    debouncedQ,
    activeSemanticQ,
  ]);

  useEffect(() => {
    void loadCards();
  }, [loadCards]);

  const handleTriggerSemanticSearch = (e: FormEvent) => {
    e.preventDefault();
    setActiveSemanticQ(semanticDraft.trim());
  };

  const handleResetFilters = () => {
    setVisibilityScope("");
    setPhaseMode("CURRENT_AND_INHERITED");
    setPhaseFilter("");
    setDocKind("");
    setMaturityStatus("");
    setTopicName("");
    setStatusFilter("PUBLISHED");
    setDateFrom("");
    setDateTo("");
    setKeywordQ("");
    setSemanticDraft("");
    setActiveSemanticQ("");
  };

  const toggleCard = (id: string) => {
    setError(null);
    const isRemoving = selectedIds.includes(id);
    if (!isRemoving && selectedIds.length >= 10) {
      setError("单次最多选择 10 张卡片进行合成");
      return;
    }
    setSelectedIds((prev) => (isRemoving ? prev.filter((item) => item !== id) : [...prev, id]));
    setSelectedCardMap((prev) => {
      if (isRemoving) {
        const next = { ...prev };
        delete next[id];
        return next;
      }
      const found = cards.find((c) => c.id === id);
      return found ? { ...prev, [id]: found } : prev;
    });
  };

  const selectedCards = selectedIds
    .map((id) => cards.find((c) => c.id === id) || selectedCardMap[id])
    .filter((c): c is BoardCardItem => Boolean(c));
  const selectedPrivateCount = selectedCards.filter((c) => c.visibility_scope === "PRIVATE_OWNER").length;
  const selectedPublicCount = selectedCards.length - selectedPrivateCount;

  const handleCompose = async (goal: "outline" | "draft" | "comparison") => {
    if (selectedIds.length < 2) {
      setError("请至少勾选 2 张卡片后再发起合成");
      return;
    }
    setComposing(true);
    setError(null);
    setToast(null);
    setBackflowResult(null);
    try {
      const res = await advisorBoardApi.composeBoardCards({
        doc_ids: selectedIds,
        compose_goal: goal,
        instruction: composeInstruction.trim() || undefined,
        include_private_notes: includePrivateNotes,
      });
      setComposeRes(res);
      setDraftTitle(res.draft_title);
      setDraftTopic(topicName || res.source_cards[0]?.topic_name || "未分专题");
      setDraftContentMd(res.draft_content_md);
      setBackflowScope(res.recommended_scope);
      setConfirmMixOverride(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "多卡片组稿失败");
    } finally {
      setComposing(false);
    }
  };

  const handleCopyMarkdown = async () => {
    const fullMd = `# ${draftTitle}\n\n${draftContentMd}`;
    try {
      await navigator.clipboard.writeText(fullMd);
      setToast("已将合成 Markdown 复制到剪贴板");
    } catch {
      setError("复制失败，请手动全选文本框内容复制");
    }
  };

  const handleBackflow = async () => {
    if (!composeRes) return;
    if (composeRes.has_private_mix && backflowScope === "PUBLIC_GROUP" && !confirmMixOverride) {
      setError("当前草稿混入私人来源，请先勾选“我确认已人工审查并脱敏”，或保持 PRIVATE_OWNER 轨道");
      return;
    }
    setBackflowing(true);
    setError(null);
    setToast(null);
    try {
      const res = await advisorBoardApi.backflowBoardDraft({
        title: draftTitle.trim() || composeRes.draft_title,
        content_md: draftContentMd,
        visibility_scope: backflowScope,
        source_doc_ids: composeRes.source_cards.map((c) => c.id),
        topic_name: draftTopic.trim() || undefined,
        confirm_mix_override: confirmMixOverride,
      });
      setBackflowResult({
        raw_message_id: res.raw_message_id,
        visibility_scope: res.visibility_scope,
        source_type: res.source_type,
      });
      setToast("草稿已 0-Token 回流至收件箱（raw_messages）");
    } catch (err) {
      setError(err instanceof Error ? err.message : "回流待审箱失败");
    } finally {
      setBackflowing(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* 顶部标题与时期围栏指示 */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900">灵感看板与多卡片组稿台</h1>
            <TeachingPopover tipKey="board_composition" />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            左栏默认 0-Token SQL 多维检索筛选（不消耗向量与 LLM），右栏勾选 2~10 张卡片按需合成大纲、初稿或对比稿，支持双轨隐私锁与 0-Token 回流待审箱。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium ${
              searchMode === "semantic"
                ? "bg-purple-100 text-purple-800"
                : "bg-emerald-100 text-emerald-800"
            }`}
          >
            {searchMode === "semantic" ? "模式：显式语义向量检索" : "模式：0-Token SQL 筛选"}
          </span>
          <Link
            to="/overview#phase-console"
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Layers className="h-3.5 w-3.5 text-blue-700" />
            <span>
              当前时期：{activePhase}
              {inheritedPhases.length > 0 ? ` · 继承(${inheritedPhases.join(",")})` : ""}
            </span>
          </Link>
          <Link
            to="/insights"
            className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-800 hover:bg-indigo-100"
          >
            <span>商情案例库 →</span>
          </Link>
        </div>
      </div>

      {/* 多维筛选 + 显式语义检索 */}
      <section className="space-y-3 rounded-lg border border-slate-200 bg-white p-4">
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-700">
              0-Token 关键词即时筛选（匹配标题/正文/专题）
            </label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
              <input
                type="text"
                value={keywordQ}
                onChange={(e) => setKeywordQ(e.target.value)}
                placeholder="输入关键词即时过滤，不花 Token..."
                className="w-full rounded-md border border-slate-300 py-1.5 pl-8 pr-3 text-xs focus:border-blue-500 focus:outline-none"
              />
            </div>
          </div>

          <form onSubmit={handleTriggerSemanticSearch}>
            <label className="mb-1 block text-xs font-medium text-slate-700">
              按需语义匹配搜索（仅点击“语义搜索”时调用 Embedding + 混合检索）
            </label>
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={semanticDraft}
                onChange={(e) => setSemanticDraft(e.target.value)}
                placeholder="输入完整意图句，例如：双轨隔离与 0-Token 门禁方案"
                className="flex-1 rounded-md border border-slate-300 px-3 py-1.5 text-xs focus:border-purple-500 focus:outline-none"
              />
              <button
                type="submit"
                className="inline-flex items-center gap-1 rounded-md bg-purple-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-purple-800"
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>语义搜索</span>
              </button>
              {activeSemanticQ && (
                <button
                  type="button"
                  onClick={() => {
                    setSemanticDraft("");
                    setActiveSemanticQ("");
                  }}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
                >
                  <X className="h-3.5 w-3.5" />
                  <span>退出语义</span>
                </button>
              )}
            </div>
          </form>
        </div>

        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">双轨权限</label>
            <select
              value={visibilityScope}
              onChange={(e) => setVisibilityScope(e.target.value as VisibilityScope | "")}
              className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">全部轨道</option>
              <option value="PUBLIC_GROUP">公开群聊 (PUBLIC_GROUP)</option>
              <option value="PRIVATE_OWNER">私人专属 (PRIVATE_OWNER)</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">时期范围</label>
            <select
              value={phaseMode}
              onChange={(e) => {
                const nextMode = e.target.value as "CURRENT_AND_INHERITED" | "ALL" | "EXACT";
                setPhaseMode(nextMode);
                if (nextMode !== "EXACT") {
                  setPhaseFilter("");
                }
              }}
              className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="CURRENT_AND_INHERITED">当前时期 ∪ 继承</option>
              <option value="ALL">全部历史时期</option>
              <option value="EXACT">仅指定时期</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">指定时期</label>
            <select
              value={phaseFilter}
              onChange={(e) => setPhaseFilter(e.target.value)}
              className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">不限时期</option>
              {Object.entries(phaseFacets).map(([code, cnt]) => (
                <option key={code} value={code}>
                  {code} ({cnt})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">卡片类型</label>
            <select
              value={docKind}
              onChange={(e) => setDocKind(e.target.value)}
              className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">全部类型</option>
              {Object.entries(DOC_KIND_LABELS).map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">成熟度</label>
            <select
              value={maturityStatus}
              onChange={(e) => setMaturityStatus(e.target.value)}
              className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">全部状态</option>
              {Object.entries(MATURITY_LABELS).map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">发布态</label>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="PUBLISHED">已发布 (PUBLISHED)</option>
              <option value="DRAFT">草稿态 (DRAFT)</option>
              <option value="ALL">全部非回收站</option>
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1 text-slate-500">
              <Filter className="h-3.5 w-3.5" />
              日期范围：
            </span>
            <input
              type="date"
              value={dateFrom}
              onChange={(e) => setDateFrom(e.target.value)}
              aria-label="开始日期"
              className="rounded border border-slate-300 px-2 py-0.5 text-xs"
            />
            <span className="text-slate-400">~</span>
            <input
              type="date"
              value={dateTo}
              onChange={(e) => setDateTo(e.target.value)}
              aria-label="结束日期"
              className="rounded border border-slate-300 px-2 py-0.5 text-xs"
            />
            {topicName && (
              <button
                type="button"
                onClick={() => setTopicName("")}
                className="inline-flex items-center gap-1 rounded-full bg-blue-100 px-2.5 py-0.5 text-xs font-medium text-blue-800"
              >
                专题：{topicName} <X className="h-3 w-3" />
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={handleResetFilters}
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
          >
            <RotateCcw className="h-3 w-3" />
            <span>重置全部筛选</span>
          </button>
        </div>

        {/* 专题聚合胶囊 */}
        {topicsSummary.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2.5">
            <span className="mr-1 text-[11px] font-medium text-slate-500">专题索引：</span>
            {topicsSummary.map((t) => {
              const active = topicName === t.topic_name;
              return (
                <button
                  key={t.topic_name}
                  type="button"
                  onClick={() => setTopicName(active ? "" : t.topic_name)}
                  className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] transition-colors ${
                    active
                      ? "border-blue-600 bg-blue-50 font-medium text-blue-800"
                      : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
                  }`}
                >
                  <span>{t.topic_name}</span>
                  <span className="font-mono text-[10px] text-slate-500">
                    {t.total_count} (公{t.public_count}/私{t.private_count})
                  </span>
                  {t.has_digest > 0 && <span className="text-amber-600">★</span>}
                </button>
              );
            })}
          </div>
        )}
      </section>

      {error && (
        <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-xs text-red-700">
          {error}
        </div>
      )}
      {toast && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-800">
          {toast}
        </div>
      )}

      {/* 双栏主体：左侧卡片瀑布流 + 右侧黏性组稿篮 */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* 左侧：卡片网格 */}
        <div className="space-y-3 lg:col-span-7">
          <div className="flex items-center justify-between rounded-md border border-slate-200 bg-white px-3.5 py-2 text-xs">
            <span className="text-slate-600">
              {loading
                ? "正在检索知识卡片..."
                : `共命中 ${total} 张卡片（当前展示 ${cards.length} 张）`}
            </span>
            <div className="flex items-center gap-3">
              <span className="font-medium text-slate-800">已勾选 {selectedIds.length} / 10</span>
              {selectedIds.length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setSelectedIds([]);
                    setSelectedCardMap({});
                  }}
                  className="text-blue-700 hover:underline"
                >
                  清空勾选
                </button>
              )}
            </div>
          </div>

          {cards.length === 0 && !loading ? (
            <div className="rounded-lg border border-dashed border-slate-300 bg-white p-10 text-center text-xs text-slate-500">
              当前筛选条件下暂无匹配的知识卡片，可尝试切换“时期范围”或清空关键词过滤。
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {cards.map((card) => {
                const isSelected = selectedIds.includes(card.id);
                return (
                  <article
                    key={card.id}
                    className={`flex flex-col justify-between rounded-lg border bg-white p-4 transition-colors ${
                      isSelected
                        ? "border-blue-600 ring-1 ring-blue-600 bg-blue-50/20"
                        : "border-slate-200 hover:border-slate-300"
                    }`}
                  >
                    <div className="space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <label className="flex cursor-pointer items-start gap-2">
                          <input
                            type="checkbox"
                            checked={isSelected}
                            disabled={!isSelected && selectedIds.length >= 10}
                            onChange={() => toggleCard(card.id)}
                            className="mt-1 h-4 w-4 rounded border-slate-300 text-blue-700"
                          />
                          <span className="text-sm font-semibold leading-snug text-slate-900">
                            {card.title}
                          </span>
                        </label>
                        {card.semantic_score !== null && (
                          <span className="shrink-0 rounded bg-purple-100 px-1.5 py-0.5 font-mono text-[10px] font-medium text-purple-800">
                            {card.semantic_score.toFixed(3)}
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <TrackBadge scope={card.visibility_scope} />
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                            card.is_inherited_readonly
                              ? "bg-amber-100 text-amber-800"
                              : "bg-slate-100 text-slate-700"
                          }`}
                        >
                          {card.phase_badge}
                        </span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                          {DOC_KIND_LABELS[card.doc_kind] || card.doc_kind}
                        </span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                          {MATURITY_LABELS[card.maturity_status] || card.maturity_status}
                        </span>
                        {card.has_private_note && (
                          <span className="inline-flex items-center gap-0.5 rounded bg-rose-100 px-1.5 py-0.5 text-[10px] font-medium text-rose-800">
                            <Lock className="h-2.5 w-2.5" />
                            附带私密批注
                          </span>
                        )}
                      </div>

                      <p className="line-clamp-3 text-xs leading-relaxed text-slate-600">
                        {card.content_preview || "（暂无正文摘要）"}
                      </p>

                      <div className="flex flex-wrap items-center gap-1 text-[11px] text-slate-500">
                        <span className="rounded bg-blue-50 px-1.5 py-0.5 font-medium text-blue-700">
                          #{card.topic_name || "未分专题"}
                        </span>
                        {card.tags.slice(0, 4).map((tag) => (
                          <span key={tag} className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">
                            {tag}
                          </span>
                        ))}
                      </div>
                    </div>

                    <div className="mt-3 flex items-center justify-between border-t border-slate-100 pt-2.5 text-[11px] text-slate-500">
                      <span>
                        {card.has_raw_evidence
                          ? `溯源：${card.raw_msg_count} 条原话 · ${card.att_count} 附件`
                          : "无直接原始消息溯源"}
                      </span>
                      <Link
                        to={`/kb/edit/${card.id}`}
                        className="inline-flex items-center gap-1 font-medium text-blue-700 hover:underline"
                      >
                        <span>原文穿透</span>
                        <ExternalLink className="h-3 w-3" />
                      </Link>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>

        {/* 右侧：黏性合成篮与回流工作台 */}
        <aside className="lg:col-span-5">
          <div className="sticky top-4 space-y-4 rounded-lg border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">多卡灵感组稿篮</h2>
                <p className="text-[11px] text-slate-500">
                  已选 {selectedCards.length} 张（公开 {selectedPublicCount} / 私密 {selectedPrivateCount}）
                </p>
              </div>
              {selectedCards.length >= 2 && (
                <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-medium text-emerald-800">
                  可发起合成
                </span>
              )}
            </div>

            {selectedCards.length === 0 ? (
              <div className="rounded-md bg-slate-50 p-4 text-xs text-slate-500">
                请从左侧勾选至少 2 张（最多 10 张）卡片。公开卡片与私人卡片可同篮混选，一旦混入私人内容，系统将强制激活双轨隐私保护锁。
              </div>
            ) : (
              <div className="flex max-h-36 flex-wrap gap-1.5 overflow-y-auto">
                {selectedCards.map((c) => (
                  <span
                    key={c.id}
                    className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] ${
                      c.visibility_scope === "PRIVATE_OWNER"
                        ? "border-amber-300 bg-amber-50 text-amber-900"
                        : "border-slate-200 bg-slate-50 text-slate-800"
                    }`}
                  >
                    <span className="max-w-[160px] truncate">{c.title}</span>
                    <button
                      type="button"
                      onClick={() => toggleCard(c.id)}
                      aria-label={`移除 ${c.title}`}
                      className="text-slate-400 hover:text-slate-700"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}

            <div className="space-y-2.5 border-t border-slate-100 pt-3">
              <label className="flex items-center gap-2 text-xs text-slate-700">
                <input
                  type="checkbox"
                  checked={includePrivateNotes}
                  onChange={(e) => setIncludePrivateNotes(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-slate-300 text-blue-700"
                />
                <span>附带融合公开卡片名下的私密批注（将强制触发 PRIVATE_OWNER 锁定）</span>
              </label>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-700">
                  补充组稿要求（可选）
                </label>
                <input
                  type="text"
                  value={composeInstruction}
                  onChange={(e) => setComposeInstruction(e.target.value)}
                  placeholder="例如：输出面向 Phase 7 验收的对比表格与实施优先级"
                  className="w-full rounded-md border border-slate-300 px-3 py-1.5 text-xs focus:border-blue-500 focus:outline-none"
                />
              </div>

              <div className="grid grid-cols-3 gap-2">
                <button
                  type="button"
                  disabled={composing || selectedIds.length < 2}
                  onClick={() => void handleCompose("outline")}
                  className="rounded-md border border-blue-700 bg-white px-2.5 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-50 disabled:cursor-not-allowed disabled:opacity-45"
                >
                  {composing ? "合成中..." : "生成大纲"}
                </button>
                <button
                  type="button"
                  disabled={composing || selectedIds.length < 2}
                  onClick={() => void handleCompose("draft")}
                  className="rounded-md bg-blue-700 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:cursor-not-allowed disabled:opacity-45"
                >
                  {composing ? "合成中..." : "合成初稿"}
                </button>
                <button
                  type="button"
                  disabled={composing || selectedIds.length < 2}
                  onClick={() => void handleCompose("comparison")}
                  className="rounded-md border border-slate-300 bg-slate-50 px-2.5 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-45"
                >
                  {composing ? "合成中..." : "正反对比"}
                </button>
              </div>
            </div>

            {composeRes && (
              <div className="space-y-3 border-t border-slate-200 pt-3">
                {composeRes.has_private_mix && (
                  <div className="rounded-md border border-red-300 bg-red-50 p-3 text-xs text-red-900">
                    <div className="flex items-start gap-2">
                      <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
                      <div className="space-y-1">
                        <div className="font-semibold">双轨隐私隔离警告：已混入私密来源</div>
                        <p>{composeRes.privacy_warning}</p>
                      </div>
                    </div>
                  </div>
                )}

                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-slate-600">草稿标题</label>
                    <input
                      type="text"
                      value={draftTitle}
                      onChange={(e) => setDraftTitle(e.target.value)}
                      className="w-full rounded border border-slate-300 px-2.5 py-1 text-xs"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-slate-600">目标专题</label>
                    <input
                      type="text"
                      value={draftTopic}
                      onChange={(e) => setDraftTopic(e.target.value)}
                      className="w-full rounded border border-slate-300 px-2.5 py-1 text-xs"
                    />
                  </div>
                </div>

                <div>
                  <div className="mb-1 flex items-center justify-between text-[11px] text-slate-600">
                    <span>合成内容预览与手工微调（Markdown）</span>
                    {composeRes.billing && (
                      <span className="font-mono text-[10px] text-slate-500">
                        {composeRes.billing.total_tokens ?? 0} tok · ¥
                        {Number(composeRes.billing.cost_cny ?? 0).toFixed(4)}
                      </span>
                    )}
                  </div>
                  <textarea
                    rows={8}
                    value={draftContentMd}
                    onChange={(e) => setDraftContentMd(e.target.value)}
                    className="w-full rounded-md border border-slate-300 p-2.5 font-mono text-xs leading-relaxed focus:border-blue-500 focus:outline-none"
                  />
                </div>

                <div className="space-y-1">
                  <div className="text-[11px] font-medium text-slate-600">参考来源卡片核验：</div>
                  <div className="flex flex-wrap gap-1.5">
                    {composeRes.source_cards.map((sc) => (
                      <Link
                        key={sc.id}
                        to={`/kb/edit/${sc.id}`}
                        className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] text-blue-700 hover:bg-blue-50"
                      >
                        <span>[{sc.scope_badge}]</span>
                        <span className="max-w-[140px] truncate">{sc.title}</span>
                        <ExternalLink className="h-2.5 w-2.5" />
                      </Link>
                    ))}
                  </div>
                </div>

                <div className="space-y-2 rounded-md border border-slate-200 bg-slate-50 p-3 text-xs">
                  <div className="font-medium text-slate-800">回流待审箱目标轨道</div>
                  <div className="flex flex-wrap items-center gap-4">
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="radio"
                        name="backflow_scope"
                        checked={backflowScope === "PRIVATE_OWNER"}
                        onChange={() => setBackflowScope("PRIVATE_OWNER")}
                      />
                      <span>PRIVATE_OWNER（推荐私人安全轨）</span>
                    </label>
                    <label className="inline-flex items-center gap-1.5">
                      <input
                        type="radio"
                        name="backflow_scope"
                        checked={backflowScope === "PUBLIC_GROUP"}
                        disabled={composeRes.has_private_mix && !confirmMixOverride}
                        onChange={() => setBackflowScope("PUBLIC_GROUP")}
                      />
                      <span
                        className={
                          composeRes.has_private_mix && !confirmMixOverride
                            ? "text-slate-400"
                            : "text-slate-800"
                        }
                      >
                        PUBLIC_GROUP（公开群聊轨）
                      </span>
                    </label>
                  </div>

                  {composeRes.has_private_mix && (
                    <label className="flex items-start gap-2 rounded border border-amber-300 bg-amber-50 p-2 text-[11px] text-amber-900">
                      <input
                        type="checkbox"
                        checked={confirmMixOverride}
                        onChange={(e) => {
                          setConfirmMixOverride(e.target.checked);
                          if (!e.target.checked && backflowScope === "PUBLIC_GROUP") {
                            setBackflowScope("PRIVATE_OWNER");
                          }
                        }}
                        className="mt-0.5 h-3.5 w-3.5 rounded border-amber-400"
                      />
                      <span>
                        我确认已人工审查并删去全部私人敏感内容，允许覆盖风险锁定并输出到 PUBLIC_GROUP。
                      </span>
                    </label>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void handleCopyMarkdown()}
                    className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <ClipboardCopy className="h-3.5 w-3.5" />
                    <span>复制 Markdown</span>
                  </button>
                  <button
                    type="button"
                    disabled={backflowing}
                    onClick={() => void handleBackflow()}
                    className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md bg-emerald-700 px-3 py-2 text-xs font-medium text-white hover:bg-emerald-800 disabled:opacity-50"
                  >
                    <Inbox className="h-3.5 w-3.5" />
                    <span>{backflowing ? "回流写入中..." : "一键回流待审箱"}</span>
                  </button>
                </div>

                {backflowResult && (
                  <div className="flex items-center justify-between rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900">
                    <div className="flex items-center gap-1.5">
                      <CheckCircle2 className="h-4 w-4 text-emerald-700" />
                      <span>
                        已入待审箱（{backflowResult.visibility_scope} ·{" "}
                        {backflowResult.raw_message_id}）
                      </span>
                    </div>
                    <Link to="/inbox" className="font-medium text-emerald-800 underline">
                      前往收件箱
                    </Link>
                  </div>
                )}
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
