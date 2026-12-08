import {
  CheckSquare,
  ClipboardPaste,
  EyeOff,
  FileSearch,
  Radar,
  Sparkles,
  Square,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { kbApi, type VisibilityScope } from "../api/kb";
import { evolutionApi, type SchedulerConfig } from "../api/evolution";
import { multiGroupApi } from "../api/multiGroup";
import {
  type GroupProposalItem,
  type ModerationStatusResponse,
  opsApi,
  type TodoItem,
  type TodoStatus,
} from "../api/ops";
import {
  type InboxCluster,
  type IngestRulesConfig,
  type ParseEstimateResult,
  pipelineApi,
} from "../api/pipeline";
import { PipelineStepper } from "../components/PipelineStepper";
import { ProtectedImage } from "../components/ProtectedImage";
import { TeachingPopover } from "../components/TeachingPopover";
import { TrackBadge } from "../components/TrackBadge";
import { SCENE_PRESETS } from "../config/scenePresets";

export function InboxPage() {
  const navigate = useNavigate();
  const [inboxTab, setInboxTab] = useState<"clusters" | "todos" | "proposals">("clusters");
  const [todos, setTodos] = useState<TodoItem[]>([]);
  const [todoStatusFilter, setTodoStatusFilter] = useState<string>("");
  const [newTodoTitle, setNewTodoTitle] = useState("");
  const [proposals, setProposals] = useState<GroupProposalItem[]>([]);
  const [moderationInfo, setModerationInfo] = useState<ModerationStatusResponse | null>(null);
  const [copiedFallbackId, setCopiedFallbackId] = useState<string | null>(null);
  const [schedCfg, setSchedCfg] = useState<SchedulerConfig | null>(null);
  const [autoScreenEn, setAutoScreenEn] = useState(false);
  const [autoScreenCron, setAutoScreenCron] = useState("0 22 * * *");
  const [groupPropEn, setGroupPropEn] = useState(false);
  const [groupPropCron, setGroupPropCron] = useState("0 20 * * 0");
  const [clusters, setClusters] = useState<InboxCluster[]>([]);
  const [activeCluster, setActiveCluster] = useState<InboxCluster | null>(null);
  const [selectedMsgIds, setSelectedMsgIds] = useState<string[]>([]);
  const [statusesFilter, setStatusesFilter] = useState("UNPROCESSED,AI_SCREENED");
  const [topicsInput, setTopicsInput] = useState("");
  const [keywordsInput, setKeywordsInput] = useState("");
  const [excludeInput, setExcludeInput] = useState("");
  const [radarDirty, setRadarDirty] = useState(false);

  // 附件预估、解析与防爬手工补录状态
  const [estimates, setEstimates] = useState<Record<string, ParseEstimateResult>>({});
  const [pasteTargetId, setPasteTargetId] = useState<string | null>(null);
  const [pasteText, setPasteText] = useState("");

  // 右栏快速同源双轨建稿表单
  const [draftTitle, setDraftTitle] = useState("");
  const [draftPublic, setDraftPublic] = useState("");
  const [draftPrivate, setDraftPrivate] = useState("");
  const [draftScope, setDraftScope] = useState<VisibilityScope>("PUBLIC_GROUP");
  const lastLoadedClusterIdRef = useRef<string | null>(null);

  const [busy, setBusy] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showFlowTransform, setShowFlowTransform] = useState(false);
  const [ingestRules, setIngestRules] = useState<IngestRulesConfig | null>(null);
  const [showRulesPanel, setShowRulesPanel] = useState(false);

  const loadIngestRules = useCallback(async () => {
    try {
      const cfg = await pipelineApi.getIngestRules();
      setIngestRules(cfg);
    } catch {
      // ignore initial rules load failure
    }
  }, []);

  useEffect(() => {
    void loadIngestRules();
  }, [loadIngestRules]);

  const loadOpsOnly = useCallback(async () => {
    try {
      const [tRes, pRes, mRes, sRes] = await Promise.all([
        opsApi.listTodos({ status: todoStatusFilter || undefined }),
        opsApi.listProposals(),
        opsApi.getModerationStatus(),
        evolutionApi.getSchedulerConfig(),
      ]);
      setTodos(tRes.items);
      setProposals(pRes.items);
      setModerationInfo(mRes);
      setSchedCfg(sRes);
      setAutoScreenEn(sRes.auto_screen_enabled);
      setAutoScreenCron(sRes.auto_screen_cron);
      setGroupPropEn(sRes.group_proposal_enabled);
      setGroupPropCron(sRes.group_proposal_cron);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载待办与工单失败");
    }
  }, [todoStatusFilter]);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [cRes, rRes] = await Promise.all([
        pipelineApi.clusters({ statuses: statusesFilter }),
        pipelineApi.getRadar(),
      ]);
      setClusters(cRes.clusters);
      setActiveCluster((prev) => {
        if (!prev) return cRes.clusters[0] || null;
        return cRes.clusters.find((c) => c.cluster_id === prev.cluster_id) || cRes.clusters[0] || null;
      });
      setTopicsInput(rRes.topics.join(", "));
      setKeywordsInput(rRes.keywords.join(", "));
      setExcludeInput(rRes.exclude_terms.join(", "));
      setRadarDirty(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载待审聚簇失败");
    }
  }, [statusesFilter]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    void loadOpsOnly();
  }, [loadOpsOnly]);

  useEffect(() => {
    if (!activeCluster) {
      lastLoadedClusterIdRef.current = null;
      return;
    }
    if (lastLoadedClusterIdRef.current === activeCluster.cluster_id) {
      return;
    }
    lastLoadedClusterIdRef.current = activeCluster.cluster_id;
    const firstLine = (activeCluster.messages[0]?.plain_text || "").slice(0, 32);
    setDraftTitle(firstLine || `聚簇清洗草稿 ${activeCluster.cluster_id.slice(0, 8)}`);
    setDraftScope(activeCluster.visibility_scope);
    const merged = activeCluster.messages
      .map((m) => {
        const parsedAtt = m.attachments
          .filter((a) => a.extracted_text_md)
          .map((a) => `\n\n> 附件正文(${a.original_filename || a.id}):\n${a.extracted_text_md}`)
          .join("");
        return `- **${m.display_sender || "群友"}**：${m.plain_text}${parsedAtt}`;
      })
      .join("\n");
    setDraftPublic(merged);
    setDraftPrivate("");
  }, [activeCluster]);

  const splitTerms = (raw: string) =>
    raw
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);

  const handleSaveRadar = async () => {
    setBusy("radar");
    setError(null);
    try {
      await pipelineApi.updateRadar({
        profile_id: "prof_incubation_main",
        topics: splitTerms(topicsInput),
        keywords: splitTerms(keywordsInput),
        focus_directions: [],
        exclude_terms: splitTerms(excludeInput),
      });
      setRadarDirty(false);
      setBanner("关注雷达规则已持久化保存");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存雷达规则失败");
    } finally {
      setBusy(null);
    }
  };

  const handleApplyPresetToRadar = (presetId: string) => {
    if (radarDirty && !window.confirm("雷达当前有未保存修改，确定套用预设覆盖吗？")) {
      return;
    }
    const preset = SCENE_PRESETS.find((p) => p.id === presetId);
    if (!preset) return;
    setTopicsInput(preset.recommendedRadar.topics.join(", "));
    setKeywordsInput(preset.recommendedRadar.keywords.join(", "));
    setExcludeInput(preset.recommendedRadar.exclude_terms.join(", "));
    setRadarDirty(true);
    setBanner(`已填入「${preset.name}」推荐雷达词表，点击保存后生效`);
  };

  const toggleClusterMsgIds = (cluster: InboxCluster) => {
    const allIn = cluster.raw_msg_ids.every((id) => selectedMsgIds.includes(id));
    if (allIn) {
      setSelectedMsgIds((prev) => prev.filter((id) => !cluster.raw_msg_ids.includes(id)));
    } else {
      setSelectedMsgIds((prev) => Array.from(new Set([...prev, ...cluster.raw_msg_ids])));
    }
  };

  const handleBatchScreen = async () => {
    if (selectedMsgIds.length === 0) return;
    setBusy("screen");
    setError(null);
    try {
      const res = await pipelineApi.screenBatch(selectedMsgIds);
      setBanner(
        res.skipped
          ? `0-Token 跳过初筛：${res.reason}`
          : `雷达初筛完成：处理 ${res.processed_count} 条消息`,
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "批处理初筛失败");
    } finally {
      setBusy(null);
    }
  };

  const handleBatchStatus = async (targetStatus: string, ids?: string[]) => {
    const targetIds = ids || selectedMsgIds;
    if (targetIds.length === 0) return;
    setBusy("status");
    setError(null);
    try {
      await pipelineApi.markStatus(targetIds, targetStatus);
      setSelectedMsgIds((prev) => prev.filter((id) => !targetIds.includes(id)));
      setBanner(`已批量更新 ${targetIds.length} 条消息状态为 ${targetStatus}`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新消息状态失败");
    } finally {
      setBusy(null);
    }
  };

  const handleEstimate = async (attId: string) => {
    setBusy(`est_${attId}`);
    setError(null);
    try {
      const res = await pipelineApi.estimateAttachment(attId);
      setEstimates((prev) => ({ ...prev, [attId]: res }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "附件费用预估失败");
    } finally {
      setBusy(null);
    }
  };

  const handleParseApproved = async (attId: string) => {
    setBusy(`parse_${attId}`);
    setError(null);
    try {
      const res = await pipelineApi.parseAttachment(attId, true);
      setBanner(`附件解析结果（${res.parse_status}），已自动回填待审上下文`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof Error
          ? `${err.message}（可使用下方「手工粘贴补录」0-Token 兜底）`
          : "附件解析失败",
      );
    } finally {
      setBusy(null);
    }
  };

  const handleManualPasteSubmit = async (attId: string) => {
    if (!pasteText.trim()) return;
    setBusy(`paste_${attId}`);
    setError(null);
    try {
      await pipelineApi.manualPasteAttachment(attId, pasteText.trim());
      setPasteTargetId(null);
      setPasteText("");
      setBanner("手工补录正文已写入附件池（0-Token）");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "手工补录失败");
    } finally {
      setBusy(null);
    }
  };

  const handleCreateDualTrackDraft = async () => {
    if (!activeCluster || !draftTitle.trim()) return;
    setBusy("create_doc");
    setError(null);
    try {
      const created = await kbApi.create({
        title: draftTitle.trim(),
        public_content_md: draftPublic,
        private_note_md: draftPrivate,
        visibility_scope: draftScope,
        doc_kind: draftScope === "PUBLIC_GROUP" ? "INSIGHT_CARD" : "DOC_ARCHIVE",
        topic_name: splitTerms(topicsInput)[0] || "孵化沉淀",
        tags: [],
        maturity_status: "EMERGING",
        source_raw_msg_ids: activeCluster.raw_msg_ids,
        source_att_ids: activeCluster.attachments.map((a) => a.id),
        dynamic_metadata: {},
        sync_external_enabled: true,
        chunk_strategy_id: "default_paragraph",
        chunk_strategy_version: "v1",
      });
      navigate(`/kb/edit/${created.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "送入双轨知识库失败");
    } finally {
      setBusy(null);
    }
  };

  const handleCreateTodo = async () => {
    if (!newTodoTitle.trim()) return;
    setBusy("create_todo");
    setError(null);
    try {
      await opsApi.createTodo({ title: newTodoTitle.trim() });
      setNewTodoTitle("");
      setBanner("已新增群待办事项");
      await loadOpsOnly();
    } catch (err) {
      setError(err instanceof Error ? err.message : "新建群待办失败");
    } finally {
      setBusy(null);
    }
  };

  const handleUpdateTodo = async (todoId: string, targetStatus: TodoStatus) => {
    setBusy(`todo_${todoId}`);
    setError(null);
    try {
      await opsApi.updateTodoStatus(todoId, targetStatus);
      await loadOpsOnly();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新待办状态失败");
    } finally {
      setBusy(null);
    }
  };

  const handleProposalAction = async (
    proposal: GroupProposalItem,
    action: "confirm" | "cancel" | "activate",
  ) => {
    setBusy(`prop_${proposal.id}`);
    setError(null);
    try {
      const isMod = proposal.confirm_code.startsWith("#M");
      const res =
        isMod && action === "confirm"
          ? await multiGroupApi.confirmModerationTicket(proposal.id)
          : isMod && action === "cancel"
            ? await multiGroupApi.cancelModerationTicket(proposal.id)
            : action === "activate"
              ? await opsApi.activateProposal(proposal.id)
              : action === "confirm"
                ? await opsApi.confirmProposal(proposal.id)
                : await opsApi.cancelProposal(proposal.id);
      setBanner(res.message);
      await loadOpsOnly();
    } catch (err) {
      setError(err instanceof Error ? err.message : "工单操作失败");
    } finally {
      setBusy(null);
    }
  };

  const handleSaveScheduler = async () => {
    setBusy("sched_save");
    setError(null);
    try {
      const updated = await evolutionApi.updateSchedulerConfig({
        auto_screen_enabled: autoScreenEn,
        auto_screen_cron: autoScreenCron,
        group_proposal_enabled: groupPropEn,
        group_proposal_cron: groupPropCron,
      });
      setSchedCfg(updated);
      setBanner("已保存 Phase 6 定时流水线开关与 Cron 调度配置");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存定时调度配置失败");
    } finally {
      setBusy(null);
    }
  };

  const handleRunScheduledNow = async (kind: "screen" | "proposal") => {
    setBusy(`sched_${kind}`);
    setError(null);
    try {
      if (kind === "screen") {
        const res = await evolutionApi.runScheduledScreen(false);
        setBanner(
          res.skipped
            ? `定时初筛 0-Token 安全跳过：${String(res.reason || "NO_VALID_MESSAGES")}`
            : `定时初筛已完成：处理 ${String(res.processed_count || 0)} 条新消息`,
        );
      } else {
        const res = await evolutionApi.runGroupProposal(true);
        setBanner(
          res.skipped
            ? `群务提案跳过：${String(res.reason || "暂无公开素材")}`
            : `已生成 DRAFT 群务提案 (${String(res.proposal_id || "")})，请在「群管工单流水」激活 #Txx`,
        );
      }
      await loadAll();
      await loadOpsOnly();
    } catch (err) {
      setError(err instanceof Error ? err.message : "触发定时任务失败");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900">五段管线待审箱与群管工作台</h1>
            <TeachingPopover tipKey="radar_filter" />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            5 分钟自动聚簇清洗、群待办台账（To-Do）追踪与 5 分钟二次确认工单（#Txx）流水。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <div className="inline-flex rounded-lg border border-slate-200 bg-white p-1 text-xs">
            <button
              type="button"
              onClick={() => setInboxTab("clusters")}
              className={`rounded-md px-3 py-1.5 font-medium ${
                inboxTab === "clusters"
                  ? "bg-blue-700 text-white"
                  : "text-slate-600 hover:bg-slate-50"
              }`}
            >
              待审聚簇清洗 ({clusters.length})
            </button>
            <button
              type="button"
              onClick={() => setInboxTab("todos")}
              className={`rounded-md px-3 py-1.5 font-medium ${
                inboxTab === "todos"
                  ? "bg-blue-700 text-white"
                  : "text-slate-600 hover:bg-slate-50"
              }`}
            >
              群待办台账 ({todos.length})
            </button>
            <button
              type="button"
              onClick={() => setInboxTab("proposals")}
              className={`rounded-md px-3 py-1.5 font-medium ${
                inboxTab === "proposals"
                  ? "bg-blue-700 text-white"
                  : "text-slate-600 hover:bg-slate-50"
              }`}
            >
              群管工单流水 #Txx ({proposals.length})
            </button>
          </div>
          {inboxTab === "clusters" && <PipelineStepper currentStep={activeCluster ? 3 : 1} />}
        </div>
      </div>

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

      {inboxTab === "clusters" && (
        <>
          {/* Phase 6 防重定时流水线轻调度条 */}
          <section className="rounded-lg border border-slate-200 bg-white px-4 py-3 text-xs space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-slate-900">
                  Phase 6 防重自动调度（定时初筛 & 定时群务草案）
                </span>
                {schedCfg?.last_screen_job ? (
                  <span
                    className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                      schedCfg.last_screen_job.payload?.skipped_empty
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-slate-200 bg-slate-100 text-slate-700"
                    }`}
                  >
                    {schedCfg.last_screen_job.payload?.skipped_empty
                      ? `0-Token 空跑跳过 · ${String(schedCfg.last_screen_job.payload.reason || "NO_VALID_MESSAGES")}`
                      : `最近初筛 ${schedCfg.last_screen_job.status}`}
                  </span>
                ) : (
                  <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-500">
                    尚未自动运行
                  </span>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void handleRunScheduledNow("screen")}
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:bg-slate-50 disabled:opacity-45"
                >
                  立即试跑防重初筛
                </button>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void handleRunScheduledNow("proposal")}
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:bg-slate-50 disabled:opacity-45"
                >
                  生成 DRAFT 群务提案
                </button>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void handleSaveScheduler()}
                  className="rounded bg-blue-700 px-3 py-1 font-medium text-white hover:bg-blue-800 disabled:opacity-45"
                >
                  保存调度
                </button>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-4 text-slate-700">
              <label className="inline-flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={autoScreenEn}
                  onChange={(e) => setAutoScreenEn(e.target.checked)}
                />
                <span>启用定时纯文字初筛</span>
                <input
                  type="text"
                  value={autoScreenCron}
                  onChange={(e) => setAutoScreenCron(e.target.value)}
                  className="ml-1 w-28 rounded border border-slate-300 px-2 py-0.5 font-mono text-[11px]"
                />
              </label>
              <label className="inline-flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={groupPropEn}
                  onChange={(e) => setGroupPropEn(e.target.checked)}
                />
                <span>启用周期群务 DRAFT 提案</span>
                <input
                  type="text"
                  value={groupPropCron}
                  onChange={(e) => setGroupPropCron(e.target.value)}
                  className="ml-1 w-28 rounded border border-slate-300 px-2 py-0.5 font-mono text-[11px]"
                />
              </label>
            </div>
          </section>

          {/* 情报关注雷达配置 */}
      <section className="rounded-lg border border-slate-200 bg-white p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
            <Radar className="h-4 w-4 text-blue-700" />
            <span>情报关注雷达（纯文字批处理初筛指导词）</span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {SCENE_PRESETS.map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => handleApplyPresetToRadar(p.id)}
                className="rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-100"
              >
                套用：{p.name.split("/")[0]}
              </button>
            ))}
            <button
              type="button"
              disabled={busy !== null}
              onClick={handleSaveRadar}
              className="rounded-md bg-blue-700 px-3 py-1 text-xs font-medium text-white hover:bg-blue-800 disabled:opacity-50"
            >
              保存雷达
            </button>
          </div>
        </div>
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3 text-xs">
          <div>
            <label className="mb-1 block font-medium text-slate-600">重点主题（逗号分隔）</label>
            <input
              type="text"
              value={topicsInput}
              onChange={(e) => {
                setTopicsInput(e.target.value);
                setRadarDirty(true);
              }}
              className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-600">关注关键词</label>
            <input
              type="text"
              value={keywordsInput}
              onChange={(e) => {
                setKeywordsInput(e.target.value);
                setRadarDirty(true);
              }}
              className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-600">过滤水话屏蔽词</label>
            <input
              type="text"
              value={excludeInput}
              onChange={(e) => {
                setExcludeInput(e.target.value);
                setRadarDirty(true);
              }}
              className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
            />
          </div>
        </div>
      </section>

      {/* 聚簇列表 + 左右双栏工作台 */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* 聚簇队列 */}
        <div className="xl:col-span-4 rounded-lg border border-slate-200 bg-white flex flex-col">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 p-3">
            <select
              value={statusesFilter}
              onChange={(e) => setStatusesFilter(e.target.value)}
              className="rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="UNPROCESSED,AI_SCREENED">待审 / 已初筛</option>
              <option value="IN_CLEANING">清洗中</option>
              <option value="DEFERRED">搁置待定</option>
            </select>
            <div className="flex flex-wrap gap-1.5">
              <button
                type="button"
                disabled={selectedMsgIds.length === 0 || busy !== null}
                onClick={handleBatchScreen}
                className="inline-flex items-center gap-1 rounded border border-blue-200 bg-blue-50 px-2 py-1 text-[11px] font-medium text-blue-800 hover:bg-blue-100 disabled:opacity-50"
              >
                <Sparkles className="h-3 w-3" />
                AI初筛 ({selectedMsgIds.length})
              </button>
              <button
                type="button"
                disabled={selectedMsgIds.length === 0 || busy !== null}
                onClick={async () => {
                  setBusy("half_auto");
                  setError(null);
                  try {
                    await pipelineApi.halfAutoScreen(selectedMsgIds);
                    setBanner("已按白盒/半自动分流规则执行（半自动条目已保留可解剖轨迹）");
                    await loadAll();
                  } catch (err) {
                    setError(err instanceof Error ? err.message : "半自动分流执行失败");
                  } finally {
                    setBusy(null);
                  }
                }}
                className="rounded border border-violet-200 bg-violet-50 px-2 py-1 text-[11px] font-medium text-violet-800 hover:bg-violet-100 disabled:opacity-50"
              >
                半自动分流
              </button>
              <button
                type="button"
                onClick={() => setShowRulesPanel((v) => !v)}
                className="rounded border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
              >
                {showRulesPanel ? "收起分流规则" : "定制分流规则"}
              </button>
              <button
                type="button"
                disabled={selectedMsgIds.length === 0 || busy !== null}
                onClick={() => handleBatchStatus("IGNORED_NOISE")}
                className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                <EyeOff className="h-3 w-3" />
                标为水话
              </button>
            </div>
            {showRulesPanel && ingestRules && (
              <div className="mt-2 w-full rounded border border-violet-200 bg-violet-50/50 p-2.5 text-[11px] space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-violet-900">
                    白盒手动 / 轻内容低成本半自动分流配置
                  </span>
                  <select
                    value={ingestRules.default_channel}
                    onChange={(e) =>
                      setIngestRules({
                        ...ingestRules,
                        default_channel: e.target.value as "MANUAL_WHITEBOX" | "LOW_COST_HALF_AUTO",
                      })
                    }
                    className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px]"
                  >
                    <option value="MANUAL_WHITEBOX">默认：白盒学习手动通道</option>
                    <option value="LOW_COST_HALF_AUTO">默认：轻内容低成本半自动通道</option>
                  </select>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <label className="inline-flex items-center gap-1 text-slate-700">
                    <input
                      type="checkbox"
                      checked={ingestRules.half_auto_prefer_free_model}
                      onChange={(e) =>
                        setIngestRules({
                          ...ingestRules,
                          half_auto_prefer_free_model: e.target.checked,
                        })
                      }
                    />
                    <span>半自动优先使用本机 Ollama / 免费档模型（轨迹可解剖）</span>
                  </label>
                  <button
                    type="button"
                    onClick={async () => {
                      setBusy("save_rules");
                      try {
                        const saved = await pipelineApi.updateIngestRules(ingestRules);
                        setIngestRules(saved);
                        setBanner("已保存白盒/半自动分流规则。");
                      } catch (err) {
                        setError(err instanceof Error ? err.message : "保存分流规则失败");
                      } finally {
                        setBusy(null);
                      }
                    }}
                    className="rounded bg-violet-600 px-2.5 py-1 font-medium text-white hover:bg-violet-700"
                  >
                    保存分流规则
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="max-h-[620px] divide-y divide-slate-200 overflow-y-auto">
            {clusters.length === 0 ? (
              <div className="p-8 text-center text-xs text-slate-500">
                当前状态暂无待审聚簇。去「采集与历史补拉」录入笔记或等待群聊进入。
              </div>
            ) : (
              clusters.map((clu) => {
                const isActive = activeCluster?.cluster_id === clu.cluster_id;
                const checked = clu.raw_msg_ids.every((id) => selectedMsgIds.includes(id));
                return (
                  <div
                    key={clu.cluster_id}
                    className={`p-3 transition-colors ${
                      isActive ? "bg-blue-50/60" : "hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <button
                        type="button"
                        onClick={() => toggleClusterMsgIds(clu)}
                        className="mt-0.5 text-slate-500 hover:text-blue-700"
                        aria-label="勾选聚簇用于批处理"
                      >
                        {checked ? (
                          <CheckSquare className="h-4 w-4 text-blue-700" />
                        ) : (
                          <Square className="h-4 w-4" />
                        )}
                      </button>
                      <button
                        type="button"
                        onClick={() => setActiveCluster(clu)}
                        className="min-w-0 flex-1 text-left"
                      >
                        <div className="flex flex-wrap items-center gap-1.5">
                          <TrackBadge scope={clu.visibility_scope} compact />
                          <span className="font-mono text-[11px] tabular-nums text-slate-500">
                            {clu.message_count} 条 · {clu.attachment_count} 附件
                          </span>
                        </div>
                        <div className="mt-1 truncate text-xs font-medium text-slate-900">
                          {clu.messages[0]?.plain_text || "(纯附件消息)"}
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-500">
                          参与：{clu.participants.slice(0, 3).join("、")}
                        </div>
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* 左右双栏清洗工作台 */}
        <div className="xl:col-span-8 rounded-lg border border-slate-200 bg-white overflow-hidden">
          {!activeCluster ? (
            <div className="flex h-96 items-center justify-center text-xs text-slate-500">
              请在左侧选择一个聚簇开始同源双轨清洗
            </div>
          ) : (
            <div className="grid grid-cols-1 lg:grid-cols-2 divide-y lg:divide-y-0 lg:divide-x divide-slate-200">
              {/* 左栏：原始图文证据 + 附件控费解析 */}
              <div className="max-h-[680px] overflow-y-auto bg-slate-50/70 p-4 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-800">
                    左栏 · 原始群聊图文证据流（只读防篡改）
                  </span>
                  <TeachingPopover tipKey="attachment_estimate" align="right" />
                </div>

                {activeCluster.messages.map((msg) => (
                  <div key={msg.id} className="rounded-md border border-slate-200 bg-white p-3 space-y-2">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-900">
                        {msg.display_sender || "群友"}
                      </span>
                      <span className="font-mono text-[11px] tabular-nums text-slate-500">
                        {new Date(Number(msg.msg_timestamp) * 1000).toLocaleTimeString("zh-CN")}
                      </span>
                    </div>
                    <div className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
                      {msg.plain_text}
                    </div>
                    {msg.screen_suggestion && (
                      <div className="rounded bg-blue-50 px-2.5 py-1.5 text-[11px] text-blue-800">
                        雷达初筛建议：{String(msg.screen_suggestion.summary || "")}
                      </div>
                    )}

                    {msg.attachments.map((att) => {
                      const est = estimates[att.id];
                      return (
                        <div key={att.id} className="space-y-2 border-t border-slate-100 pt-2">
                          <ProtectedImage
                            attId={att.id}
                            filename={att.original_filename || att.id}
                            attachmentType={att.attachment_type}
                            hasLocalFile={Boolean(att.local_rel_path)}
                          />
                          {att.parse_status === "ANTI_CRAWL_FAILED" && (
                            <div className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-900">
                              触发登录墙/反爬保护（严禁绕过），已保留卡片元数据，请点击「手工粘贴补录」或上传长截图无损接续。
                            </div>
                          )}
                          <div className="flex flex-wrap items-center gap-1.5 text-xs">
                            <button
                              type="button"
                              onClick={() => handleEstimate(att.id)}
                              disabled={busy !== null}
                              className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                            >
                              <FileSearch className="h-3 w-3" />
                              0-Token 预估费用
                            </button>
                            <button
                              type="button"
                              disabled={!est || !est.can_parse || busy !== null}
                              title={!est ? "请先点击 0-Token 预估费用" : "批准消耗对应额度解析"}
                              onClick={() => handleParseApproved(att.id)}
                              className="rounded bg-blue-700 px-2 py-1 text-[11px] font-medium text-white hover:bg-blue-800 disabled:cursor-not-allowed disabled:opacity-45"
                            >
                              {att.attachment_type === "AUDIO_PLACEHOLDER" ? "批准语音转写" : "批准 AI 解析"}
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setPasteTargetId(att.id);
                                setPasteText(att.extracted_text_md || "");
                              }}
                              className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
                            >
                              <ClipboardPaste className="h-3 w-3" />
                              手工粘贴补录
                            </button>
                          </div>

                          {est && (
                            <div className="rounded border border-slate-200 bg-slate-50 p-2 text-[11px] text-slate-700 tabular-nums">
                              预估模型：{est.parser_kind}
                              {est.asr_route ? ` (${est.asr_route})` : ""} ·{" "}
                              {est.estimated_duration_sec ? `约 ${est.estimated_duration_sec.toFixed(1)}s · ` : ""}
                              预计{" "}
                              <span className="font-mono font-semibold">{est.estimated_tokens}</span>{" "}
                              Tokens / <span className="font-mono font-semibold">¥{est.estimated_cost_cny.toFixed(4)}</span>
                              {est.is_scanned_pdf && (
                                <span className="ml-1.5 text-amber-700">
                                  （扫描件占比 {(est.scanned_page_ratio * 100).toFixed(0)}%）
                                </span>
                              )}
                              {est.warning && <div className="text-amber-700">{est.warning}</div>}
                            </div>
                          )}

                          {pasteTargetId === att.id && (
                            <div className="space-y-1.5 rounded border border-amber-200 bg-amber-50 p-2">
                              <textarea
                                rows={3}
                                placeholder="遇反爬或预算熔断时，直接粘贴正文内容（0-Token）..."
                                value={pasteText}
                                onChange={(e) => setPasteText(e.target.value)}
                                className="w-full rounded border border-slate-300 bg-white p-2 text-xs"
                              />
                              <div className="flex justify-end gap-2">
                                <button
                                  type="button"
                                  onClick={() => setPasteTargetId(null)}
                                  className="text-xs text-slate-600"
                                >
                                  取消
                                </button>
                                <button
                                  type="button"
                                  onClick={() => handleManualPasteSubmit(att.id)}
                                  className="rounded bg-blue-700 px-2.5 py-1 text-xs font-medium text-white"
                                >
                                  写入正文
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                ))}
              </div>

              {/* 右栏：同源双轨建稿表单 + 即时数据流变形透视 */}
              <div className="p-4 space-y-4 bg-white">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-800">
                    右栏 · 同源双轨硬拆分建稿
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setShowFlowTransform((v) => !v)}
                      className={`rounded border px-2 py-0.5 text-[11px] font-medium ${
                        showFlowTransform
                          ? "border-violet-400 bg-violet-50 text-violet-800"
                          : "border-slate-300 bg-white text-slate-600"
                      }`}
                    >
                      {showFlowTransform ? "关闭即时变形透视" : "即时变形透视"}
                    </button>
                    <TeachingPopover tipKey="dual_track_isolation" align="right" />
                  </div>
                </div>

                {showFlowTransform && (
                  <div className="dfy-surface-subtle rounded-md border border-violet-200 bg-violet-50/50 p-2.5 text-[11px] text-slate-700 space-y-1">
                    <div className="font-semibold text-violet-900">
                      数据流即时变形预览（0-Token 实时观测）
                    </div>
                    <div>
                      原始输入 {activeCluster.messages.reduce((n, m) => n + (m.plain_text?.length || 0), 0)} 字
                      {" → "}公开清洗正文 {draftPublic.trim().length} 字（预计{" "}
                      {Math.max(1, Math.ceil(draftPublic.trim().length / 450))} 段向量切片）
                      {draftScope === "PUBLIC_GROUP" && draftPrivate.trim()
                        ? ` ＋ 独立剥离私密批注 ${draftPrivate.trim().length} 字（写 kb_private_vec.db）`
                        : ""}
                    </div>
                  </div>
                )}

                {/* 轨道硬选择分段器 */}
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => setDraftScope("PUBLIC_GROUP")}
                    className={`rounded-md border p-2.5 text-left text-xs transition-colors ${
                      draftScope === "PUBLIC_GROUP"
                        ? "border-teal-400 bg-teal-50 text-teal-900"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                    }`}
                  >
                    <div className="font-semibold">公开轨 · 群内可见</div>
                    <div className="mt-0.5 text-[11px] opacity-80">正文入公开库，批注自动剥离</div>
                  </button>
                  <button
                    type="button"
                    onClick={() => setDraftScope("PRIVATE_OWNER")}
                    className={`rounded-md border p-2.5 text-left text-xs transition-colors ${
                      draftScope === "PRIVATE_OWNER"
                        ? "border-violet-400 bg-violet-50 text-violet-900"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                    }`}
                  >
                    <div className="font-semibold">私密轨 · 仅主人可见</div>
                    <div className="mt-0.5 text-[11px] opacity-80">整条严格隔离，群聊不可触达</div>
                  </button>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">知识文档标题</label>
                  <input
                    type="text"
                    value={draftTitle}
                    onChange={(e) => setDraftTitle(e.target.value)}
                    className="w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
                  />
                </div>

                <div
                  className={`rounded-md border p-2.5 ${
                    draftScope === "PUBLIC_GROUP" ? "border-teal-300" : "border-violet-300"
                  }`}
                >
                  <label className="mb-1 block text-xs font-semibold text-slate-800">
                    主体内容区（{draftScope === "PUBLIC_GROUP" ? "公开给群" : "私密归档"}）
                  </label>
                  <textarea
                    rows={7}
                    value={draftPublic}
                    onChange={(e) => setDraftPublic(e.target.value)}
                    className="w-full rounded border border-slate-200 p-2 text-sm leading-relaxed"
                  />
                </div>

                <div className="rounded-md border border-violet-300 bg-violet-50/40 p-2.5">
                  <label className="mb-1 block text-xs font-semibold text-violet-800">
                    主人私密批注区（代码级强制隔离，绝不进公开库）
                  </label>
                  <textarea
                    rows={4}
                    placeholder="填写内部商业判断、供应商底价或待观察提醒..."
                    value={draftPrivate}
                    onChange={(e) => setDraftPrivate(e.target.value)}
                    className="w-full rounded border border-violet-200 bg-white p-2 text-sm leading-relaxed"
                  />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => handleBatchStatus("DEFERRED", activeCluster.raw_msg_ids)}
                    className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    暂存搁置
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null || !draftTitle.trim()}
                    onClick={handleCreateDualTrackDraft}
                    className="rounded-md bg-blue-700 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:opacity-50"
                  >
                    保存草稿并进入精细切片编辑
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
        </>
      )}

      {inboxTab === "todos" && (
        <section className="rounded-lg border border-slate-200 bg-white p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {(["", "DRAFT", "IN_PROGRESS", "DONE", "CANCELLED"] as const).map((st) => (
                <button
                  key={st || "ALL"}
                  type="button"
                  onClick={() => setTodoStatusFilter(st)}
                  className={`rounded-md border px-2.5 py-1 font-medium ${
                    todoStatusFilter === st
                      ? "border-blue-600 bg-blue-50 text-blue-700"
                      : "border-slate-200 text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  {st || "全部状态"}
                </button>
              ))}
            </div>
            <div className="flex gap-2 text-xs">
              <input
                type="text"
                value={newTodoTitle}
                onChange={(e) => setNewTodoTitle(e.target.value)}
                placeholder="输入新待办标题..."
                className="w-56 rounded-md border border-slate-300 px-3 py-1.5"
              />
              <button
                type="button"
                disabled={busy !== null || !newTodoTitle.trim()}
                onClick={handleCreateTodo}
                className="rounded-md bg-blue-700 px-3 py-1.5 font-medium text-white hover:bg-blue-800 disabled:opacity-50"
              >
                新建待办
              </button>
            </div>
          </div>

          {todos.length === 0 ? (
            <div className="rounded-md border border-dashed border-slate-200 p-8 text-center text-xs text-slate-500">
              当前筛选下暂无群待办事项（可通过上方输入框或 QQ `/待办 新增` 创建）。
            </div>
          ) : (
            <div className="divide-y divide-slate-200 text-xs">
              {todos.map((td) => (
                <div key={td.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[11px] text-slate-400">{td.id}</span>
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-700">
                        {td.status}
                      </span>
                      <span className="font-semibold text-slate-900">{td.title}</span>
                    </div>
                    <div className="mt-1 text-slate-500">
                      群号：{td.group_id || "-"} · 更新：{td.updated_at}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {td.status === "DRAFT" && (
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => handleUpdateTodo(td.id, "IN_PROGRESS")}
                        className="rounded border border-blue-300 bg-blue-50 px-2.5 py-1 text-blue-800 hover:bg-blue-100"
                      >
                        开始处理
                      </button>
                    )}
                    {(td.status === "DRAFT" || td.status === "IN_PROGRESS") && (
                      <>
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={() => handleUpdateTodo(td.id, "DONE")}
                          className="rounded border border-green-300 bg-green-50 px-2.5 py-1 text-green-800 hover:bg-green-100"
                        >
                          标为完成
                        </button>
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={() => handleUpdateTodo(td.id, "CANCELLED")}
                          className="rounded border border-slate-300 px-2.5 py-1 text-slate-600 hover:bg-slate-50"
                        >
                          取消
                        </button>
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {inboxTab === "proposals" && (
        <div className="space-y-4">
          <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-700">
            <span className="font-semibold text-slate-900">V1 群风控守卫只读状态：</span>
            <span className="ml-2 rounded bg-slate-200 px-2 py-0.5 font-mono font-semibold text-slate-800">
              {moderationInfo?.effective_action_mode || "DISABLED_V1"}
            </span>
            <span className="ml-2 text-slate-600">
              {moderationInfo?.frozen_reason || "V1 明确冻结：禁止任何自动踢人/禁言/撤回操作。"}
            </span>
          </div>

          <section className="rounded-lg border border-slate-200 bg-white p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-semibold text-slate-900">
                #Txx 群管与 #Mxx 风控 5 分钟确认工单流水（支持人工兜底复制）
              </div>
              <Link
                to="/groups"
                className="rounded border border-violet-200 bg-violet-50 px-2.5 py-1 text-xs font-medium text-violet-700 hover:bg-violet-100"
              >
                前往多群与三阶硬风控台 →
              </Link>
            </div>
            {proposals.length === 0 ? (
              <div className="rounded-md border border-dashed border-slate-200 p-8 text-center text-xs text-slate-500">
                暂无群管提案工单。主人可在 QQ 发送 `/群管 发公告 ...` 或 `/群管 导出共识文档` 发起 5 分钟工单。
              </div>
            ) : (
              <div className="space-y-3 text-xs">
                {proposals.map((p) => {
                  const fallbackText =
                    typeof p.payload?.fallback_manual_text === "string"
                      ? p.payload.fallback_manual_text
                      : "";
                  const badgeClass =
                    p.status === "DRAFT"
                      ? "bg-indigo-100 text-indigo-800"
                      : p.status === "PENDING_CONFIRM"
                        ? "bg-amber-100 text-amber-800"
                        : p.status === "EXECUTED"
                          ? "bg-green-100 text-green-800"
                          : p.status === "FALLBACK_MANUAL"
                            ? "bg-orange-100 text-orange-800"
                            : "bg-slate-100 text-slate-600";
                  return (
                    <div key={p.id} className="rounded-md border border-slate-200 p-3 space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="rounded bg-slate-900 px-2 py-0.5 font-mono font-semibold text-white">
                            {p.confirm_code}
                          </span>
                          {p.confirm_code.startsWith("#M") && (
                            <span className="rounded bg-rose-100 px-1.5 py-0.5 text-[11px] font-semibold text-rose-800">
                              #Mxx 硬风控
                            </span>
                          )}
                          <span className="font-semibold text-slate-900">{p.action_label}</span>
                          {p.trigger_source === "SCHEDULED_P1" && (
                            <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-[11px] text-indigo-700">
                              定时巡检生成
                            </span>
                          )}
                          <span className={`rounded px-2 py-0.5 font-mono font-semibold ${badgeClass}`}>
                            {p.status}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          {p.status === "DRAFT" && (
                            <>
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => handleProposalAction(p, "activate")}
                                className="rounded bg-blue-700 px-3 py-1 font-medium text-white hover:bg-blue-800 disabled:opacity-50"
                              >
                                激活 5 分钟确认工单
                              </button>
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => handleProposalAction(p, "cancel")}
                                className="rounded border border-slate-300 px-3 py-1 text-slate-700 hover:bg-slate-50"
                              >
                                丢弃草案
                              </button>
                            </>
                          )}
                          {p.status === "PENDING_CONFIRM" && (
                            <>
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => handleProposalAction(p, "confirm")}
                                className="rounded bg-blue-700 px-3 py-1 font-medium text-white hover:bg-blue-800 disabled:opacity-50"
                              >
                                确认执行
                              </button>
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => handleProposalAction(p, "cancel")}
                                className="rounded border border-slate-300 px-3 py-1 text-slate-700 hover:bg-slate-50"
                              >
                                取消
                              </button>
                            </>
                          )}
                        </div>
                      </div>
                      <div className="text-slate-500">
                        群号：{p.group_id} · 过期时间：{p.expires_at}
                        {p.execution_result ? ` · 结果：${p.execution_result}` : ""}
                      </div>
                      {fallbackText && (p.status === "FALLBACK_MANUAL" || p.status === "EXECUTED") && (
                        <div className="rounded border border-orange-200 bg-orange-50/60 p-2.5 space-y-1.5">
                          <div className="flex items-center justify-between">
                            <span className="font-semibold text-orange-900">
                              可执行内容 / 人工兜底文本
                            </span>
                            <button
                              type="button"
                              onClick={async () => {
                                if (!navigator.clipboard?.writeText) {
                                  setError("当前浏览器环境不支持一键剪贴板写入（非 HTTPS 环境请手动复制下方文本）");
                                  return;
                                }
                                try {
                                  await navigator.clipboard.writeText(fallbackText);
                                  setCopiedFallbackId(p.id);
                                } catch {
                                  setError("剪贴板写入被浏览器拒绝，请手动选中复制下方文本");
                                }
                              }}
                              className="rounded border border-orange-300 bg-white px-2 py-0.5 text-[11px] text-orange-800 hover:bg-orange-100"
                            >
                              {copiedFallbackId === p.id ? "已复制" : "复制文本"}
                            </button>
                          </div>
                          <pre className="whitespace-pre-wrap font-sans text-xs text-slate-800">
                            {fallbackText}
                          </pre>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
