import {
  Activity,
  Bot,
  ChevronRight,
  Cpu,
  Database,
  Flag,
  FlaskConical,
  HelpCircle,
  Microscope,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  SlidersHorizontal,
  Stethoscope,
  Trash2,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { type GoldenQueryItem, evalsApi } from "../api/evals";
import {
  evolutionApi,
  type ReindexEstimate,
  type ShadowReindexJob,
  type VectorRegistryItem,
} from "../api/evolution";
import { type VisibilityScope } from "../api/kb";
import {
  type LabAgentReplayResponse,
  type LabCaseDiagnoseResponse,
  type LabCaseItem,
  type LabCurriculumResponse,
  type LabDlIntuitionResponse,
  type LabSandboxCompareResponse,
  type LabXRayCandidatesResponse,
  type LabXRayTraceResponse,
  type SandboxVariantInput,
  labV2Api,
} from "../api/labV2";
import { type PromptMode, type PromptPreviewResult, opsApi } from "../api/ops";
import {
  type ChunkPresetMeta,
  type DebugRetrieveResult,
  pipelineApi,
} from "../api/pipeline";
import {
  AttentionUCurveSvg,
  CosineOrbitSvg,
  SandboxScoreBarsSvg,
} from "../components/lab/LabSvgVisuals";
import { ScopeBadge } from "../components/ScopeBadge";
import { TeachingPopover } from "../components/TeachingPopover";
import { useThemeMode } from "../hooks/useThemeMode";

type LabModuleTab = "xray" | "sandbox" | "cases" | "agent_dl";

export function RagLabPage() {
  const { uiMode, setUiMode } = useThemeMode();
  const [tab, setTab] = useState<LabModuleTab>("xray");

  // 导览路线与白话三件套气泡（Zero Mock 后端读取）
  const [curriculum, setCurriculum] = useState<LabCurriculumResponse | null>(null);
  const [activeTerm, setActiveTerm] = useState<string | null>(null);

  // 模块 ① X 光显微镜
  const [xrayCands, setXrayCands] = useState<LabXRayCandidatesResponse | null>(null);
  const [xrayTrace, setXrayTrace] = useState<LabXRayTraceResponse | null>(null);
  const [selectedNodeStep, setSelectedNodeStep] = useState<number>(1);

  // 模块 ② 控制变量对照沙盒 + 黄金题 CRUD
  const [sandboxQuery, setSandboxQuery] = useState("RRF 精排与双物理库向量隔离");
  const [sandboxScope, setSandboxScope] = useState<"PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL">("ALL");
  const [sampleText, setSampleText] = useState(
    "# 大肥鱼切片对照示例\n\n群聊经常会把一个技术方案拆成很多零散消息。好的切片策略需要在完整上下文和精准召回之间取得平衡。\n\n## 重叠与精排的作用\n如果重叠长度为 0，跨段落因果容易被截断；再配合 0-Token RRF 精排可以有效消除分数偏差。",
  );
  const [baselineCfg, setBaselineCfg] = useState<SandboxVariantInput>({
    top_k: 5,
    vec_weight: 0.7,
    bm25_weight: 0.3,
    min_score: 0.0,
    reranker_mode: "noop",
    use_entity_graph: false,
    target_tokens: 450,
    overlap_tokens: 80,
  });
  const [expCfg, setExpCfg] = useState<SandboxVariantInput>({
    top_k: 5,
    vec_weight: 0.5,
    bm25_weight: 0.5,
    min_score: 0.0,
    reranker_mode: "rrf",
    use_entity_graph: true,
    target_tokens: 220,
    overlap_tokens: 45,
  });
  const [compareRes, setCompareRes] = useState<LabSandboxCompareResponse | null>(null);
  const [goldenList, setGoldenList] = useState<GoldenQueryItem[]>([]);
  const [selectedGoldenIds, setSelectedGoldenIds] = useState<string[]>([]);
  const [gqTitle, setGqTitle] = useState("");
  const [gqQuery, setGqQuery] = useState("");
  const [gqKeywords, setGqKeywords] = useState("");
  const [gqScope, setGqScope] = useState<"PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL">("ALL");
  const [runningEval, setRunningEval] = useState(false);

  // 单组快速检索调试（兼容 V1）
  const [templates, setTemplates] = useState<ChunkPresetMeta[]>([]);
  const [debugRes, setDebugRes] = useState<DebugRetrieveResult | null>(null);

  // 模块 ③ 真实病例诊断
  const [casesList, setCasesList] = useState<LabCaseItem[]>([]);
  const [selectedCase, setSelectedCase] = useState<LabCaseItem | null>(null);
  const [caseResult, setCaseResult] = useState<LabCaseDiagnoseResponse | null>(null);

  // 模块 ④ Agent 决策回放 + 深度学习直觉 + 影子重索引 + 纠偏闭环
  const [replayMode, setReplayMode] = useState<PromptMode>("GROUP");
  const [replayGroupId, setReplayGroupId] = useState("");
  const [replayQuery, setReplayQuery] = useState("公开群目前沉淀的核心共识有哪些？");
  const [agentReplay, setAgentReplay] = useState<LabAgentReplayResponse | null>(null);
  const [promptPreviewRes, setPromptPreviewRes] = useState<PromptPreviewResult | null>(null);
  const [dlQuery, setDlQuery] = useState("向量余弦相似度与 RRF 精排原理");
  const [dlScope, setDlScope] = useState<"PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL">("ALL");
  const [dlResult, setDlResult] = useState<LabDlIntuitionResponse | null>(null);

  // 送回纠偏提案箱 & 影子重索引（完整保留 Phase 5/6）
  const [feedbackCtx, setFeedbackCtx] = useState<{
    key: string;
    title: string;
    origQuery: string;
    origAnswer: string;
    retrievedContext: Array<Record<string, unknown>>;
  } | null>(null);
  const [feedbackNote, setFeedbackNote] = useState("");
  const [feedbackLayer, setFeedbackLayer] = useState<"L1_SOP" | "L0_CORE">("L1_SOP");
  const [feedbackSavedId, setFeedbackSavedId] = useState<string | null>(null);

  const [reindexScope, setReindexScope] = useState<VisibilityScope>("PUBLIC_GROUP");
  const [reindexProviderId, setReindexProviderId] = useState("");
  const [reindexModelOverride, setReindexModelOverride] = useState("");
  const [reindexEst, setReindexEst] = useState<ReindexEstimate | null>(null);
  const [reindexModalOpen, setReindexModalOpen] = useState(false);
  const [activeRegistries, setActiveRegistries] = useState<
    Partial<Record<VisibilityScope, VectorRegistryItem>>
  >({});
  const [embProviders, setEmbProviders] = useState<
    Array<{ id: string; display_name: string; model_name: string; input_price_per_1m_cny: number }>
  >([]);
  const [reindexJobs, setReindexJobs] = useState<ShadowReindexJob[]>([]);

  const [busy, setBusy] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadLabInit = useCallback(async () => {
    try {
      const [curRes, candRes, casesRes, gqRes, tplRes, reindexRes] = await Promise.all([
        labV2Api.curriculum(),
        labV2Api.xrayCandidates(20),
        labV2Api.listCases(12),
        evalsApi.list(),
        pipelineApi.chunkTemplates(),
        evolutionApi.getReindexOverview(),
      ]);
      setCurriculum(curRes);
      setXrayCands(candRes);
      setCasesList(casesRes.cases);
      if (casesRes.cases.length > 0) {
        setSelectedCase((prev) => prev || casesRes.cases[0]);
      }
      setGoldenList(gqRes.items);
      setSelectedGoldenIds(gqRes.items.slice(0, 3).map((g) => g.id));
      setTemplates(tplRes.templates);

      setActiveRegistries(reindexRes.active_by_scope || {});
      setEmbProviders(reindexRes.embedding_providers || []);
      setReindexJobs(reindexRes.jobs || []);

      // 自动为 X 光显微镜选中第 1 条真实文档
      if (candRes.kb_docs.length > 0) {
        const firstDocId = candRes.kb_docs[0].id;
        void labV2Api
          .xrayTrace("kb_doc", firstDocId)
          .then((tr) => setXrayTrace(tr))
          .catch(() => {});
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载白盒实验室真实数据失败");
    }
  }, []);

  useEffect(() => {
    void loadLabInit();
  }, [loadLabInit]);

  const handleInspectXray = async (itemType: "kb_doc" | "raw_msg" | "attachment", itemId: string) => {
    setBusy(true);
    setError(null);
    try {
      const tr = await labV2Api.xrayTrace(itemType, itemId);
      setXrayTrace(tr);
      setSelectedNodeStep(1);
      window.dispatchEvent(
        new CustomEvent("dafeiyu:floating-context", {
          detail: { targetId: itemId, label: `X光样本 ${itemType}:${itemId}` },
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "展开 X 光全链路追踪失败");
    } finally {
      setBusy(false);
    }
  };

  const handleRunSandboxCompare = async (e: FormEvent) => {
    e.preventDefault();
    if (!sandboxQuery.trim()) return;
    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      const res = await labV2Api.sandboxCompare({
        query: sandboxQuery.trim(),
        search_scope: sandboxScope,
        baseline: baselineCfg,
        experiment: expCfg,
        golden_query_ids: selectedGoldenIds,
        sample_text: sampleText,
      });
      setCompareRes(res);
      const single = await pipelineApi.retrieveDebug({
        query: sandboxQuery.trim(),
        search_scope: sandboxScope,
        top_k: expCfg.top_k,
        vec_weight: expCfg.vec_weight,
        bm25_weight: expCfg.bm25_weight,
        min_score: expCfg.min_score,
        reranker_mode: expCfg.reranker_mode,
        use_entity_graph: expCfg.use_entity_graph,
      });
      setDebugRes(single);
      setBanner(res.attribution_summary_zh);
    } catch (err) {
      setError(err instanceof Error ? err.message : "控制变量对照实验失败");
    } finally {
      setBusy(false);
    }
  };

  const handleAddGolden = async (e: FormEvent) => {
    e.preventDefault();
    if (!gqTitle.trim() || !gqQuery.trim()) return;
    setError(null);
    try {
      await evalsApi.create({
        title: gqTitle.trim(),
        query_text: gqQuery.trim(),
        search_scope: gqScope,
        expected_doc_ids: [],
        expected_keywords: gqKeywords
          .split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean),
      });
      setGqTitle("");
      setGqQuery("");
      setGqKeywords("");
      await loadLabInit();
      setBanner("已新增黄金测试题并自动纳入对照范围");
    } catch (err) {
      setError(err instanceof Error ? err.message : "新增黄金测试题失败");
    }
  };

  const handleRunGoldenBatch = async () => {
    setRunningEval(true);
    setError(null);
    try {
      const res = await evalsApi.run({
        top_k: expCfg.top_k,
        vec_weight: expCfg.vec_weight,
        bm25_weight: expCfg.bm25_weight,
        min_score: expCfg.min_score,
      });
      setBanner(
        `黄金测试集全量回测完成：${res.ran_count} 题，均分 ${(res.avg_score * 100).toFixed(1)}%${
          res.aborted_by_budget ? `（${res.abort_message}）` : ""
        }`,
      );
      await loadLabInit();
    } catch (err) {
      setError(err instanceof Error ? err.message : "黄金题回测失败");
    } finally {
      setRunningEval(false);
    }
  };

  const handleDiagnoseCase = async () => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    try {
      const res = await labV2Api.diagnoseCase(selectedCase.case_id, {
        vec_weight: expCfg.vec_weight,
        bm25_weight: expCfg.bm25_weight,
        reranker_mode: expCfg.reranker_mode,
        use_entity_graph: expCfg.use_entity_graph,
        top_k: expCfg.top_k,
      });
      setCaseResult(res);
      setBanner(res.principle_recap_zh);
    } catch (err) {
      setError(err instanceof Error ? err.message : "病例调参复测失败");
    } finally {
      setBusy(false);
    }
  };

  const handleRunAgentAndDl = async (e?: FormEvent) => {
    if (e) e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const [rep, prev, dl] = await Promise.all([
        labV2Api.agentReplay({
          query: replayQuery.trim(),
          mode: replayMode,
          group_id: replayGroupId.trim(),
          top_k: expCfg.top_k,
        }),
        opsApi.previewPrompt({
          mode: replayMode,
          query: replayQuery.trim() || "核心共识",
          group_id: replayGroupId.trim(),
          top_k: expCfg.top_k,
        }),
        labV2Api.dlIntuition({
          query: dlQuery.trim() || replayQuery.trim() || "向量检索",
          search_scope: dlScope,
          top_k: 6,
        }),
      ]);
      setAgentReplay(rep);
      setPromptPreviewRes(prev);
      setDlResult(dl);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 Agent 回放与深度学习直觉失败");
    } finally {
      setBusy(false);
    }
  };

  const handleSubmitFeedback = async (e: FormEvent) => {
    e.preventDefault();
    if (!feedbackCtx || !feedbackNote.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const res = await evolutionApi.createMemoryProposal({
        proposal_source: "WEB_LOG_FEEDBACK",
        proposed_title: feedbackCtx.title.slice(0, 80),
        proposed_content: feedbackNote.trim(),
        proposed_layer: feedbackLayer,
        proposed_category: "SOP_RULE",
        original_query: feedbackCtx.origQuery,
        original_answer: feedbackCtx.origAnswer,
        retrieved_context: feedbackCtx.retrievedContext,
      });
      setFeedbackSavedId(res.item.id);
      setFeedbackCtx(null);
      setFeedbackNote("");
      setBanner(`已送回 /纠偏 记忆提案箱 (${res.item.id})`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "送回纠偏提案箱失败");
    } finally {
      setBusy(false);
    }
  };

  const handleEstimateReindex = async () => {
    setBusy(true);
    setError(null);
    try {
      const est = await evolutionApi.estimateReindex({
        visibility_scope: reindexScope,
        provider_id: reindexProviderId || null,
        target_model_id: reindexModelOverride.trim() || null,
      });
      setReindexEst(est);
    } catch (err) {
      setError(err instanceof Error ? err.message : "影子重索引费用预估失败");
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmStartReindex = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await evolutionApi.startReindex({
        visibility_scope: reindexScope,
        approved: true,
        provider_id: reindexProviderId || null,
        target_model_id: reindexModelOverride.trim() || null,
      });
      setReindexModalOpen(false);
      setBanner(`已启动不断服影子重索引任务 ${res.job.id}`);
      await loadLabInit();
    } catch (err) {
      setError(err instanceof Error ? err.message : "启动影子重索引失败");
    } finally {
      setBusy(false);
    }
  };

  const activeXrayNode =
    xrayTrace?.nodes.find((n) => n.step === selectedNodeStep) || xrayTrace?.nodes[0] || null;
  const activeBubble =
    curriculum?.glossary_bubbles.find((b) => b.term === activeTerm) || null;

  return (
    <div className="space-y-5">
      {/* 实验室顶部栏：70/30 权重标识 + 深空紫暗蓝模式提示 */}
      <div className="dfy-surface dfy-lab-glow-card flex flex-wrap items-center justify-between gap-3 rounded-xl border border-violet-300 bg-white p-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <FlaskConical className="h-5 w-5 text-violet-500" />
            <h1 className="text-lg font-bold text-slate-900">
              4 合 1 Zero Mock 专业白盒实验室
            </h1>
            <span className="rounded-full bg-violet-100 px-2.5 py-0.5 font-mono text-[11px] font-semibold text-violet-800">
              {curriculum?.weights.rag_and_db_pct ?? 70}% RAG/数据库工程 ·{" "}
              {curriculum?.weights.agent_and_dl_pct ?? 30}% Agent/深度学习直觉
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            100% 绑定 core.db 与双物理向量库真实数据；每次对照实验与病例诊改均给出白话因果归因。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {uiMode !== "lab" && (
            <button
              type="button"
              onClick={() => setUiMode("lab")}
              className="rounded-md bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-700"
            >
              切换深空紫流光实验室视图
            </button>
          )}
          <button
            type="button"
            onClick={() =>
              window.dispatchEvent(
                new CustomEvent("dafeiyu:floating-ask", {
                  detail: {
                    label: `白盒实验室 (${tab})`,
                    question: "请用白话解释当前实验参数变化为什么会影响召回顺序？",
                  },
                }),
              )
            }
            className="inline-flex items-center gap-1.5 rounded-md border border-violet-300 bg-violet-50 px-3 py-1.5 text-xs font-medium text-violet-800 hover:bg-violet-100"
          >
            <Bot className="h-3.5 w-3.5" />
            <span>呼叫实验室随身导师</span>
          </button>
        </div>
      </div>

      {/* 新手 5 步阶梯导览路线 + 专业术语白话三件套气泡 */}
      {curriculum && (
        <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-slate-900">新手阶梯学习路线（点击直接跳转模块）</div>
            <span className="text-[11px] text-slate-500">主线 70%（步骤 1~4）→ 进阶 30%（步骤 5）</span>
          </div>

          <div className="grid grid-cols-1 gap-2 md:grid-cols-5">
            {curriculum.ladder.map((step) => {
              const isCurrent = tab === step.target_module;
              return (
                <button
                  key={step.key}
                  type="button"
                  onClick={() => setTab(step.target_module as LabModuleTab)}
                  className={`rounded-lg border p-2.5 text-left text-xs transition ${
                    isCurrent
                      ? "border-violet-400 bg-violet-50/70"
                      : "border-slate-200 bg-slate-50/60 hover:border-violet-300"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-[11px] font-bold text-violet-600">
                      Step {step.step}
                    </span>
                    <span className="rounded bg-white/80 px-1.5 py-0.5 text-[10px] text-slate-600">
                      {step.weight_group === "MAIN_70" ? "主线70%" : "进阶30%"}
                    </span>
                  </div>
                  <div className="mt-1 font-semibold text-slate-900">{step.title}</div>
                  <p className="mt-0.5 line-clamp-2 text-[11px] text-slate-500">{step.summary}</p>
                </button>
              );
            })}
          </div>

          <div className="border-t border-slate-200 pt-2.5">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold text-slate-600">
              <HelpCircle className="h-3.5 w-3.5 text-violet-500" />
              <span>专业术语白话三件套气泡（点选查看：一句话白话 + 工程作用 + 大肥鱼真实位置）：</span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {curriculum.glossary_bubbles.map((b) => (
                <button
                  key={b.term}
                  type="button"
                  onClick={() => setActiveTerm((prev) => (prev === b.term ? null : b.term))}
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                    activeTerm === b.term
                      ? "border-violet-500 bg-violet-600 text-white"
                      : "border-slate-200 bg-slate-50 text-slate-700 hover:border-violet-300"
                  }`}
                >
                  {b.term}
                </button>
              ))}
            </div>
            {activeBubble && (
              <div className="dfy-surface-subtle mt-2.5 grid grid-cols-1 gap-2 rounded-lg border border-violet-300 bg-violet-50/60 p-3 text-xs md:grid-cols-3">
                <div>
                  <div className="font-semibold text-violet-800">① 一句话白话</div>
                  <p className="mt-0.5 text-slate-700">{activeBubble.one_line}</p>
                </div>
                <div>
                  <div className="font-semibold text-teal-800">② 工程作用</div>
                  <p className="mt-0.5 text-slate-700">{activeBubble.engineering_role}</p>
                </div>
                <div>
                  <div className="font-semibold text-fuchsia-800">③ 大肥鱼真实位置</div>
                  <p className="dfy-wrap-safe mt-0.5 font-mono text-[11px] text-slate-700">
                    {activeBubble.dafeiyu_location}
                  </p>
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      {error && (
        <div role="alert" className="rounded-md border border-red-300 bg-red-50 px-4 py-2 text-xs text-red-700">
          {error}
        </div>
      )}
      {banner && (
        <div className="rounded-md border border-emerald-300 bg-emerald-50 px-4 py-2 text-xs text-emerald-800">
          {banner}
        </div>
      )}
      {feedbackSavedId && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-800">
          已将实验室发现送回 `/纠偏` 记忆提案箱（ID: <code className="font-mono">{feedbackSavedId}</code>），可前往{" "}
          <Link to="/memories" className="font-semibold underline">
            L0/L1 核心记忆审批
          </Link>
        </div>
      )}

      {/* 四合一核心模块切换栏 */}
      <div className="flex flex-wrap gap-2">
        {[
          { key: "xray", label: "① 全链路 X 光显微镜", icon: Microscope },
          { key: "sandbox", label: "② 控制变量对照沙盒与黄金题", icon: SlidersHorizontal },
          { key: "cases", label: "③ 实战病例诊断微任务", icon: Stethoscope },
          { key: "agent_dl", label: "④ Agent 决策回放与深度学习直觉", icon: Cpu },
        ].map((item) => {
          const Icon = item.icon;
          const active = tab === item.key;
          return (
            <button
              key={item.key}
              type="button"
              onClick={() => setTab(item.key as LabModuleTab)}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3.5 py-2 text-xs font-semibold transition ${
                active
                  ? "border-violet-500 bg-violet-600 text-white shadow-xs"
                  : "border-slate-200 bg-white text-slate-700 hover:border-violet-300"
              }`}
            >
              <Icon className="h-4 w-4" />
              <span>{item.label}</span>
            </button>
          );
        })}
      </div>

      {/* ==================== 模块 ① 全链路 X 光显微镜 ==================== */}
      {tab === "xray" && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-4 space-y-3 lg:col-span-4">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-bold text-slate-900">真实样本库选择器（Zero Mock）</h2>
              <button
                type="button"
                onClick={() => void loadLabInit()}
                className="inline-flex items-center gap-1 text-xs text-violet-600 hover:underline"
              >
                <RefreshCw className="h-3 w-3" />
                刷新
              </button>
            </div>

            <div className="space-y-3 max-h-[540px] overflow-y-auto pr-1 text-xs">
              <div>
                <div className="mb-1.5 font-semibold text-slate-600">知识库文档 ({xrayCands?.kb_docs.length || 0})</div>
                <div className="space-y-1.5">
                  {(xrayCands?.kb_docs || []).map((d) => (
                    <button
                      key={d.id}
                      type="button"
                      onClick={() => void handleInspectXray("kb_doc", d.id)}
                      className={`w-full rounded-lg border p-2.5 text-left transition ${
                        xrayTrace?.item_id === d.id
                          ? "border-violet-500 bg-violet-50/70"
                          : "border-slate-200 bg-slate-50/60 hover:border-violet-300"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-semibold text-slate-900">{d.title}</span>
                        <ScopeBadge scope={d.visibility_scope} compact />
                      </div>
                      <div className="mt-1 font-mono text-[10px] text-slate-500">
                        {d.status} · step={d.pipeline_step} · phase={d.phase}
                      </div>
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <div className="mb-1.5 font-semibold text-slate-600">原始群/私聊消息 ({xrayCands?.raw_messages.length || 0})</div>
                <div className="space-y-1.5">
                  {(xrayCands?.raw_messages || []).slice(0, 8).map((m) => (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => void handleInspectXray("raw_msg", m.id)}
                      className={`w-full rounded-lg border p-2 text-left transition ${
                        xrayTrace?.item_id === m.id
                          ? "border-violet-500 bg-violet-50/70"
                          : "border-slate-200 bg-slate-50/60 hover:border-violet-300"
                      }`}
                    >
                      <div className="truncate font-medium text-slate-800">{m.preview || m.id}</div>
                      <div className="mt-0.5 font-mono text-[10px] text-slate-500">
                        {m.source_type} · {m.status}
                      </div>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </section>

          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4 lg:col-span-8">
            {!xrayTrace ? (
              <div className="flex h-64 items-center justify-center text-xs text-slate-500">
                请从左侧选中一条真实文档或原始消息展开全链路变换透视。
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-sm font-bold text-slate-900">
                      {xrayTrace.doc_summary?.title || xrayTrace.item_id}
                    </h2>
                    <ScopeBadge scope={xrayTrace.visibility_scope} compact />
                  </div>
                  <div className="flex flex-wrap gap-2 font-mono text-[11px] text-slate-600 tabular-nums">
                    <span>分片: {xrayTrace.chunk_count}</span>
                    <span>· FTS5: {xrayTrace.fts_count}</span>
                    <span>· 实体边: {xrayTrace.entity_relation_count}</span>
                    <span>· 向量就绪: {xrayTrace.vector_indexed ? "YES" : "NO"}</span>
                  </div>
                </div>

                {/* 可交互 4 阶段节点流水线 */}
                <div className="flex flex-wrap items-center gap-2">
                  {xrayTrace.nodes.map((node, idx) => (
                    <div key={node.key} className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setSelectedNodeStep(node.step)}
                        className={`rounded-lg border px-3 py-2 text-left text-xs transition ${
                          selectedNodeStep === node.step
                            ? "border-violet-500 bg-violet-600 text-white"
                            : "border-slate-200 bg-slate-50 text-slate-800 hover:border-violet-300"
                        }`}
                      >
                        <div className="font-mono text-[10px] opacity-80">
                          节点 {node.step} · {node.status}
                        </div>
                        <div className="font-semibold">{node.title}</div>
                      </button>
                      {idx < xrayTrace.nodes.length - 1 && (
                        <ChevronRight className="h-4 w-4 text-slate-400" />
                      )}
                    </div>
                  ))}
                </div>

                {/* 变换前后 Diff + 底层数据库表结构透视卡 */}
                {activeXrayNode && (
                  <div className="space-y-4">
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                      <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                        <div className="mb-1 font-semibold text-slate-600">处理前输入（Before）</div>
                        <pre className="dfy-wrap-safe whitespace-pre-wrap font-mono text-[11px] leading-relaxed text-slate-800">
                          {activeXrayNode.before}
                        </pre>
                      </div>
                      <div className="dfy-surface-subtle rounded-lg border border-violet-300 bg-violet-50/50 p-3 text-xs">
                        <div className="mb-1 font-semibold text-violet-800">处理后产物（After）</div>
                        <pre className="dfy-wrap-safe whitespace-pre-wrap font-mono text-[11px] leading-relaxed text-slate-900">
                          {activeXrayNode.after}
                        </pre>
                      </div>
                    </div>

                    <div className="space-y-2">
                      <div className="flex items-center gap-1.5 text-xs font-bold text-slate-900">
                        <Database className="h-4 w-4 text-teal-600" />
                        <span>底层数据库表映射与物理隔离说明</span>
                      </div>
                      <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
                        {activeXrayNode.tables.map((tbl) => (
                          <div
                            key={`${tbl.db_file}_${tbl.table}`}
                            className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-1">
                              <span className="font-mono font-bold text-violet-700">
                                {tbl.db_file} → {tbl.table}
                              </span>
                            </div>
                            <div className="dfy-wrap-safe mt-1 font-mono text-[11px] text-slate-500">
                              主键：{tbl.primary_keys.join(", ") || "（尚未生成主键）"}
                            </div>
                            <p className="mt-1.5 leading-relaxed text-slate-700">{tbl.why_isolated}</p>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                )}
              </>
            )}
          </section>
        </div>
      )}

      {/* ==================== 模块 ② 控制变量对照沙盒 + 黄金题 ==================== */}
      {tab === "sandbox" && (
        <div className="space-y-5">
          <form
            onSubmit={handleRunSandboxCompare}
            className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold text-slate-900">控制变量对照沙盒（Baseline vs Experiment）</h2>
                <p className="text-xs text-slate-500">
                  支持调整权重配比、切换 Reranker 精排（noop/0T RRF/Remote）、启用同轨实体图谱及试切长度，实时计算得分 Delta。
                </p>
              </div>
              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center gap-1.5 rounded-md bg-violet-600 px-4 py-2 text-xs font-semibold text-white hover:bg-violet-700 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                <span>{busy ? "运行对比实验中..." : "运行左右对照实验"}</span>
              </button>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-3 text-xs">
              <div className="md:col-span-2">
                <label className="mb-1 block font-medium text-slate-700">测试问题（Query）</label>
                <input
                  type="text"
                  value={sandboxQuery}
                  onChange={(e) => setSandboxQuery(e.target.value)}
                  className="w-full rounded-md border border-slate-300 px-3 py-1.5 text-xs"
                />
              </div>
              <div>
                <label className="mb-1 block font-medium text-slate-700">检索轨道范围</label>
                <select
                  value={sandboxScope}
                  onChange={(e) =>
                    setSandboxScope(e.target.value as "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL")
                  }
                  className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
                >
                  <option value="ALL">双轨融合 (ALL)</option>
                  <option value="PUBLIC_ONLY">仅公开轨 (PUBLIC_ONLY)</option>
                  <option value="PRIVATE_ONLY">仅私密轨 (PRIVATE_ONLY)</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 text-xs">
              {[
                { title: "基线组 (Baseline)", state: baselineCfg, setter: setBaselineCfg },
                { title: "实验组 (Experiment)", state: expCfg, setter: setExpCfg },
              ].map((panel) => (
                <div
                  key={panel.title}
                  className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3.5 space-y-2.5"
                >
                  <div className="font-bold text-slate-900">{panel.title}</div>
                  <div className="grid grid-cols-2 gap-2">
                    <label>
                      <span className="text-slate-600">向量权重 vec_weight</span>
                      <input
                        type="number"
                        step="0.05"
                        min={0}
                        max={1}
                        value={panel.state.vec_weight}
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          panel.setter({
                            ...panel.state,
                            vec_weight: v,
                            bm25_weight: Number((1 - v).toFixed(2)),
                          });
                        }}
                        className="mt-0.5 w-full rounded border border-slate-300 px-2 py-1 font-mono"
                      />
                    </label>
                    <label>
                      <span className="text-slate-600">BM25 权重</span>
                      <input
                        type="number"
                        step="0.05"
                        min={0}
                        max={1}
                        value={panel.state.bm25_weight}
                        onChange={(e) =>
                          panel.setter({ ...panel.state, bm25_weight: Number(e.target.value) })
                        }
                        className="mt-0.5 w-full rounded border border-slate-300 px-2 py-1 font-mono"
                      />
                    </label>
                    <label>
                      <span className="text-slate-600">精排器 Reranker</span>
                      <select
                        value={panel.state.reranker_mode}
                        onChange={(e) =>
                          panel.setter({
                            ...panel.state,
                            reranker_mode: e.target.value as "noop" | "rrf" | "remote",
                          })
                        }
                        className="mt-0.5 w-full rounded border border-slate-300 px-2 py-1"
                      >
                        <option value="noop">noop (V1 默认直通)</option>
                        <option value="rrf">rrf (0-Token 倒数融合)</option>
                        <option value="remote">remote (FinOps 精排·失败降级)</option>
                      </select>
                    </label>
                    <label>
                      <span className="text-slate-600">试切 Target / Overlap</span>
                      <div className="mt-0.5 flex gap-1">
                        <input
                          type="number"
                          value={panel.state.target_tokens}
                          onChange={(e) =>
                            panel.setter({
                              ...panel.state,
                              target_tokens: Number(e.target.value) || 400,
                            })
                          }
                          className="w-1/2 rounded border border-slate-300 px-1.5 py-1 font-mono"
                        />
                        <input
                          type="number"
                          value={panel.state.overlap_tokens}
                          onChange={(e) =>
                            panel.setter({
                              ...panel.state,
                              overlap_tokens: Number(e.target.value) || 0,
                            })
                          }
                          className="w-1/2 rounded border border-slate-300 px-1.5 py-1 font-mono"
                        />
                      </div>
                    </label>
                  </div>
                  <label className="inline-flex cursor-pointer items-center gap-1.5 text-slate-700">
                    <input
                      type="checkbox"
                      checked={panel.state.use_entity_graph}
                      onChange={(e) =>
                        panel.setter({ ...panel.state, use_entity_graph: e.target.checked })
                      }
                    />
                    <span>开启同轨 `entity_relations` 实体图谱关联加权</span>
                  </label>
                </div>
              ))}
            </div>

            <div className="text-xs">
              <label className="mb-1 flex items-center justify-between font-medium text-slate-700">
                <span>A/B 试切输入样本文本（可用官方预设参数参考）</span>
                <span className="font-mono text-[11px] text-slate-500">
                  内置策略模板数：{templates.length}
                </span>
              </label>
              <textarea
                rows={3}
                value={sampleText}
                onChange={(e) => setSampleText(e.target.value)}
                className="w-full rounded-md border border-slate-300 p-2.5 text-xs"
              />
            </div>

            {compareRes && (
              <div className="dfy-surface-subtle rounded-lg border border-violet-300 bg-violet-50/40 p-4 space-y-3">
                <div className="text-xs font-semibold text-violet-900">
                  白话因果归因：{compareRes.attribution_summary_zh}
                </div>
                {compareRes.chunk_ab && (
                  <div className="text-[11px] text-slate-600 font-mono">
                    切片对比：基线 {compareRes.chunk_ab.baseline_chunk_count} 段（均{" "}
                    {compareRes.chunk_ab.baseline_avg_tokens}T） → 实验组{" "}
                    {compareRes.chunk_ab.experiment_chunk_count} 段（均{" "}
                    {compareRes.chunk_ab.experiment_avg_tokens}T）
                  </div>
                )}
                <SandboxScoreBarsSvg compare={compareRes} />
              </div>
            )}

            {debugRes && debugRes.hits.length > 0 && (
              <div className="text-xs">
                <button
                  type="button"
                  onClick={() =>
                    setFeedbackCtx({
                      key: "sandbox_debug",
                      title: `检索调优建议: ${debugRes.query}`,
                      origQuery: debugRes.query,
                      origAnswer: debugRes.assembled_context_preview.slice(0, 600),
                      retrievedContext: debugRes.hits.map((h) => ({
                        doc_id: h.doc_id,
                        title: h.title,
                        scope_badge: h.scope_badge,
                      })),
                    })
                  }
                  className="inline-flex items-center gap-1 rounded border border-amber-300 bg-amber-50 px-2.5 py-1 font-medium text-amber-800 hover:bg-amber-100"
                >
                  <Flag className="h-3 w-3" />
                  <span>将本次检索发现送回 /纠偏 提案箱</span>
                </button>
              </div>
            )}
          </form>

          {/* 完整保留 V1 黄金测试题集（golden_queries）管理与一键回归 */}
          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-bold text-slate-900">黄金检索测试集（golden_queries）</h2>
                <TeachingPopover tipKey="golden_eval" />
              </div>
              <button
                type="button"
                disabled={runningEval || goldenList.length === 0}
                onClick={() => void handleRunGoldenBatch()}
                className="inline-flex items-center gap-1.5 rounded-md bg-emerald-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-45"
              >
                <Play className="h-3.5 w-3.5" />
                <span>{runningEval ? "全集回测中..." : "按当前实验配置一键回测"}</span>
              </button>
            </div>

            <form onSubmit={handleAddGolden} className="grid grid-cols-1 gap-2 sm:grid-cols-4 text-xs">
              <input
                type="text"
                required
                placeholder="测试题标题"
                value={gqTitle}
                onChange={(e) => setGqTitle(e.target.value)}
                className="rounded border border-slate-300 px-2.5 py-1.5"
              />
              <input
                type="text"
                required
                placeholder="标准检索问句"
                value={gqQuery}
                onChange={(e) => setGqQuery(e.target.value)}
                className="rounded border border-slate-300 px-2.5 py-1.5"
              />
              <input
                type="text"
                placeholder="期望命中关键词（逗号分隔）"
                value={gqKeywords}
                onChange={(e) => setGqKeywords(e.target.value)}
                className="rounded border border-slate-300 px-2.5 py-1.5"
              />
              <div className="flex gap-1.5">
                <select
                  value={gqScope}
                  onChange={(e) =>
                    setGqScope(e.target.value as "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL")
                  }
                  className="rounded border border-slate-300 px-2 py-1.5"
                >
                  <option value="ALL">ALL</option>
                  <option value="PUBLIC_ONLY">PUBLIC</option>
                  <option value="PRIVATE_ONLY">PRIVATE</option>
                </select>
                <button
                  type="submit"
                  className="inline-flex items-center gap-1 rounded bg-slate-800 px-3 py-1.5 font-medium text-white hover:bg-slate-900"
                >
                  <Plus className="h-3.5 w-3.5" />
                  添加
                </button>
              </div>
            </form>

            <div className="divide-y divide-slate-200 text-xs">
              {goldenList.map((gq) => {
                const delta = gq.last_run_detail?.delta;
                return (
                  <div key={gq.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                    <div className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={selectedGoldenIds.includes(gq.id)}
                        onChange={(e) =>
                          setSelectedGoldenIds((prev) =>
                            e.target.checked ? [...prev, gq.id] : prev.filter((id) => id !== gq.id),
                          )
                        }
                        title="勾选参与沙盒 Delta 对照"
                      />
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-slate-900">{gq.title}</span>
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px]">
                            {gq.search_scope}
                          </span>
                        </div>
                        <div className="text-slate-500">
                          问：{gq.query_text} · 关键词：{gq.expected_keywords.join("、") || "-"}
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center gap-3 tabular-nums">
                      {gq.last_run_score !== null ? (
                        <span className="font-mono font-semibold text-slate-900">
                          {(gq.last_run_score * 100).toFixed(1)}%
                        </span>
                      ) : (
                        <span className="text-slate-400">未测</span>
                      )}
                      {delta !== undefined && delta !== null && (
                        <span
                          className={`inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
                            delta >= 0 ? "bg-green-50 text-green-700" : "bg-red-50 text-red-700"
                          }`}
                        >
                          {delta >= 0 ? (
                            <TrendingUp className="h-3 w-3" />
                          ) : (
                            <TrendingDown className="h-3 w-3" />
                          )}
                          {delta >= 0 ? "+" : ""}
                          {(delta * 100).toFixed(1)}%
                        </span>
                      )}
                      <button
                        type="button"
                        onClick={async () => {
                          if (!window.confirm(`确定删除黄金测试题「${gq.title}」吗？`)) return;
                          await evalsApi.remove(gq.id);
                          await loadLabInit();
                        }}
                        aria-label={`删除黄金题 ${gq.title}`}
                        className="rounded p-1 text-slate-500 hover:bg-red-50 hover:text-red-700"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        </div>
      )}

      {/* ==================== 模块 ③ 实战病例诊断微任务 ==================== */}
      {tab === "cases" && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-4 space-y-2.5 lg:col-span-5">
            <h2 className="text-sm font-bold text-slate-900">
              真实系统病例库（低分黄金题 & /纠偏 现场）
            </h2>
            {casesList.length === 0 ? (
              <div className="rounded border border-dashed border-slate-300 p-6 text-center text-xs text-slate-500">
                暂无异常低分病例，可在模块②新增黄金测试题后于此调参诊断。
              </div>
            ) : (
              <div className="space-y-2">
                {casesList.map((c) => (
                  <button
                    key={c.case_id}
                    type="button"
                    onClick={() => {
                      setSelectedCase(c);
                      setCaseResult(null);
                    }}
                    className={`w-full rounded-lg border p-3 text-left text-xs transition ${
                      selectedCase?.case_id === c.case_id
                        ? "border-violet-500 bg-violet-50/70"
                        : "border-slate-200 bg-slate-50/60 hover:border-violet-300"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold text-slate-900">{c.title}</span>
                      <span className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px]">
                        {c.source_type}
                      </span>
                    </div>
                    <p className="mt-1 text-slate-600">{c.symptom}</p>
                    <p className="mt-1 text-[11px] text-violet-700">{c.action_hint}</p>
                  </button>
                ))}
              </div>
            )}
          </section>

          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4 lg:col-span-7">
            {!selectedCase ? (
              <div className="text-xs text-slate-500">请在左侧选择一条实战病例。</div>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-bold text-slate-900">{selectedCase.title}</h2>
                    <div className="mt-0.5 text-xs text-slate-500">
                      原始提问：{selectedCase.query_text}
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={busy || !selectedCase.case_id.startsWith("gq:")}
                    onClick={() => void handleDiagnoseCase()}
                    className="inline-flex items-center gap-1.5 rounded-md bg-violet-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-violet-700 disabled:opacity-45"
                  >
                    <Activity className="h-3.5 w-3.5" />
                    <span>应用实验组参数复测本病例</span>
                  </button>
                </div>

                <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                  当前复测方案：vec_weight=<strong>{expCfg.vec_weight}</strong> / bm25_weight=
                  <strong>{expCfg.bm25_weight}</strong> / reranker=
                  <strong>{expCfg.reranker_mode}</strong> / entity_graph=
                  <strong>{expCfg.use_entity_graph ? "开启" : "关闭"}</strong>（可在模块②微调）
                </div>

                {caseResult && (
                  <div className="space-y-3 rounded-lg border border-emerald-300 bg-emerald-50/40 p-4 text-xs">
                    <div className="flex flex-wrap items-center gap-4 font-mono">
                      <span>基准得分：{(caseResult.before.score * 100).toFixed(1)}%</span>
                      <span>→</span>
                      <span className="font-bold text-emerald-700">
                        调优后：{(caseResult.after.score * 100).toFixed(1)}%
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 font-semibold ${
                          caseResult.score_delta >= 0
                            ? "bg-emerald-100 text-emerald-800"
                            : "bg-rose-100 text-rose-800"
                        }`}
                      >
                        Delta: {caseResult.score_delta >= 0 ? "+" : ""}
                        {(caseResult.score_delta * 100).toFixed(2)}%
                      </span>
                    </div>
                    <p className="leading-relaxed text-slate-800">{caseResult.principle_recap_zh}</p>
                  </div>
                )}
              </>
            )}
          </section>
        </div>
      )}

      {/* ==================== 模块 ④ Agent 决策回放与深度学习直觉 ==================== */}
      {tab === "agent_dl" && (
        <div className="space-y-5">
          <form
            onSubmit={handleRunAgentAndDl}
            className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-bold text-slate-900">
                Agent 分层注入决策回放仪 & Embedding 余弦直觉透视（进阶 30%）
              </h2>
              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center gap-1.5 rounded-md bg-violet-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-violet-700 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                <span>{busy ? "执行回放与透视..." : "运行真实回放与余弦透视"}</span>
              </button>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-4 text-xs">
              <select
                value={replayMode}
                onChange={(e) => setReplayMode(e.target.value as PromptMode)}
                className="rounded border border-slate-300 px-2.5 py-1.5"
              >
                <option value="GROUP">QQ 群公开路由 (GROUP)</option>
                <option value="PRIVATE">主人私聊路由 (PRIVATE)</option>
              </select>
              <input
                type="text"
                value={replayGroupId}
                onChange={(e) => setReplayGroupId(e.target.value)}
                placeholder="群号（可选）"
                className="rounded border border-slate-300 px-2.5 py-1.5 font-mono"
              />
              <input
                type="text"
                value={replayQuery}
                onChange={(e) => setReplayQuery(e.target.value)}
                placeholder="Agent 注入回放问题"
                className="rounded border border-slate-300 px-2.5 py-1.5"
              />
              <div className="flex gap-1.5">
                <input
                  type="text"
                  value={dlQuery}
                  onChange={(e) => setDlQuery(e.target.value)}
                  placeholder="余弦聚簇透视问题"
                  className="min-w-0 flex-1 rounded border border-slate-300 px-2.5 py-1.5"
                />
                <select
                  value={dlScope}
                  onChange={(e) =>
                    setDlScope(e.target.value as "PUBLIC_ONLY" | "PRIVATE_ONLY" | "ALL")
                  }
                  className="rounded border border-slate-300 px-2 py-1.5"
                >
                  <option value="ALL">ALL</option>
                  <option value="PUBLIC_ONLY">PUBLIC</option>
                  <option value="PRIVATE_ONLY">PRIVATE</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {/* 左：Agent L0/L1/L2 决策步骤 + 送回纠偏 */}
              <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-slate-900">Agent 真实决策回放流水</span>
                  {promptPreviewRes && (
                    <button
                      type="button"
                      onClick={() =>
                        setFeedbackCtx({
                          key: "agent_replay",
                          title: `注入沙盒纠偏: ${replayQuery}`,
                          origQuery: replayQuery,
                          origAnswer: JSON.stringify(promptPreviewRes.token_breakdown),
                          retrievedContext: promptPreviewRes.l2_hits || [],
                        })
                      }
                      className="inline-flex items-center gap-1 rounded border border-amber-300 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800"
                    >
                      <Flag className="h-3 w-3" />
                      送回 /纠偏
                    </button>
                  )}
                </div>

                {agentReplay?.sandbox_trace ? (
                  <div className="space-y-2">
                    {agentReplay.sandbox_trace.steps.map((s) => (
                      <div key={s.step} className="dfy-surface rounded border border-slate-200 bg-white p-2.5">
                        <div className="font-semibold text-violet-700">
                          步骤 {s.step}：{s.name}
                        </div>
                        <pre className="dfy-wrap-safe mt-1 whitespace-pre-wrap font-mono text-[11px] text-slate-600">
                          {typeof s.detail === "string"
                            ? s.detail
                            : JSON.stringify(s.detail, null, 2)}
                        </pre>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="text-slate-500">点击右上角按钮执行实时 L0/L1/L2 分层回放。</div>
                )}
              </div>

              {/* 右：深度学习余弦语义靶图与 U 型注意力曲线 */}
              <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-4 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-slate-900">
                    Embedding 余弦聚簇与 U 型注意力分布
                  </span>
                  {dlResult && (
                    <span className="rounded bg-violet-100 px-2 py-0.5 font-mono text-[10px] font-semibold text-violet-800">
                      {dlResult.similarity_mode} · {dlResult.query_token_count}T
                    </span>
                  )}
                </div>

                {dlResult ? (
                  <>
                    <CosineOrbitSvg data={dlResult} />
                    <AttentionUCurveSvg
                      l0Cap={dlResult.context_window_budget.l0_cap_tokens}
                      sampleTokens={dlResult.context_window_budget.sample_chunks_tokens}
                      lostWarning={dlResult.context_window_budget.lost_in_middle_warning}
                    />
                    <p className="leading-relaxed text-slate-600">
                      {dlResult.context_window_budget.explanation_zh}
                    </p>
                  </>
                ) : (
                  <div className="text-slate-500">
                    点击右上角按钮基于真实切片向量绘制余弦距离同心靶图与上下文预算分布。
                  </div>
                )}
              </div>
            </div>
          </form>

          {/* 完整保留 Phase 6 不断服全库影子重索引 */}
          <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold text-slate-900">不断服全库影子重索引（Shadow Reindex）</h2>
                <p className="text-slate-500">
                  切换 Embedding 模型时先建影子表再原子切流，构建期间旧库零中断服务。
                </p>
              </div>
              <div className="flex gap-2">
                {activeRegistries.PUBLIC_GROUP && (
                  <span className="rounded bg-teal-50 px-2 py-1 font-mono text-[11px] text-teal-800">
                    公开活跃: {activeRegistries.PUBLIC_GROUP.embed_model_id}
                  </span>
                )}
                {activeRegistries.PRIVATE_OWNER && (
                  <span className="rounded bg-violet-50 px-2 py-1 font-mono text-[11px] text-violet-800">
                    私密活跃: {activeRegistries.PRIVATE_OWNER.embed_model_id}
                  </span>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-2 sm:grid-cols-4">
              <select
                value={reindexScope}
                onChange={(e) => setReindexScope(e.target.value as VisibilityScope)}
                className="rounded border border-slate-300 px-2.5 py-1.5"
              >
                <option value="PUBLIC_GROUP">公开库 (PUBLIC_GROUP)</option>
                <option value="PRIVATE_OWNER">私密库 (PRIVATE_OWNER)</option>
              </select>
              <select
                value={reindexProviderId}
                onChange={(e) => setReindexProviderId(e.target.value)}
                className="rounded border border-slate-300 px-2.5 py-1.5"
              >
                <option value="">默认 Embedding 线路</option>
                {embProviders.map((ep) => (
                  <option key={ep.id} value={ep.id}>
                    {ep.display_name} ({ep.model_name})
                  </option>
                ))}
              </select>
              <input
                type="text"
                value={reindexModelOverride}
                onChange={(e) => setReindexModelOverride(e.target.value)}
                placeholder="覆盖模型 ID（可选）"
                className="rounded border border-slate-300 px-2.5 py-1.5 font-mono"
              />
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleEstimateReindex()}
                  className="rounded border border-slate-300 bg-white px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
                >
                  0T 预估
                </button>
                <button
                  type="button"
                  disabled={!reindexEst || busy}
                  onClick={() => setReindexModalOpen(true)}
                  className="rounded bg-violet-600 px-3 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-45"
                >
                  启动重索引
                </button>
              </div>
            </div>

            {reindexJobs.length > 0 && (
              <div className="space-y-1 font-mono text-[11px] text-slate-600">
                {reindexJobs.slice(0, 3).map((j) => (
                  <div key={j.id} className="flex justify-between">
                    <span>
                      {j.id} · {String(j.payload?.visibility_scope || "-")} ·{" "}
                      {String(j.payload?.target_model_id || "-")}
                    </span>
                    <span>
                      {j.status} ({j.progress_pct}%)
                    </span>
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      )}

      {/* 送回纠偏提案箱弹窗 */}
      {feedbackCtx && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
        >
          <form
            onSubmit={handleSubmitFeedback}
            className="dfy-surface w-full max-w-lg rounded-lg border border-slate-200 bg-white p-5 shadow-xl space-y-3 text-xs"
          >
            <div className="text-sm font-semibold text-slate-900">送回 /纠偏 记忆提案箱</div>
            <div className="dfy-surface-subtle rounded bg-slate-50 p-2.5 text-slate-600">
              原提问：{feedbackCtx.origQuery || "（沙盒调试）"}
            </div>
            <label className="block">
              <span className="mb-1 block font-medium text-slate-700">目标记忆层</span>
              <select
                value={feedbackLayer}
                onChange={(e) => setFeedbackLayer(e.target.value as "L1_SOP" | "L0_CORE")}
                className="w-full rounded border border-slate-300 px-2.5 py-1.5"
              >
                <option value="L1_SOP">L1_SOP（按需规则，推荐）</option>
                <option value="L0_CORE">L0_CORE（常驻规则，受 800T 限制）</option>
              </select>
            </label>
            <label className="block">
              <span className="mb-1 block font-medium text-slate-700">纠偏/补充规则正文</span>
              <textarea
                rows={4}
                required
                value={feedbackNote}
                onChange={(e) => setFeedbackNote(e.target.value)}
                className="w-full rounded border border-slate-300 p-2 text-xs"
              />
            </label>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setFeedbackCtx(null)}
                className="rounded border border-slate-300 px-3 py-1.5 text-slate-700 hover:bg-slate-50"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={busy}
                className="rounded bg-violet-600 px-3.5 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-45"
              >
                提交至纠偏提案箱
              </button>
            </div>
          </form>
        </div>
      )}

      {/* 影子重索引确认弹窗 */}
      {reindexModalOpen && reindexEst && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
        >
          <div className="dfy-surface w-full max-w-md rounded-lg border border-slate-200 bg-white p-5 shadow-xl space-y-3 text-xs">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              <ShieldAlert className="h-4 w-4 text-amber-600" />
              <span>确认启动不断服影子重索引</span>
            </div>
            <p className="text-slate-600 leading-relaxed">
              即将对 <strong>{reindexEst.visibility_scope}</strong> 的{" "}
              <span className="font-mono font-semibold">{reindexEst.chunk_count}</span> 条活跃切片
              （约 <span className="font-mono">{reindexEst.total_tokens}</span> Tokens，预计{" "}
              <span className="font-mono">&yen;{reindexEst.estimated_cost_cny.toFixed(6)}</span>）使用{" "}
              <code>{reindexEst.target_model_id}</code> 构建新影子向量表。
            </p>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setReindexModalOpen(false)}
                className="rounded border border-slate-300 px-3 py-1.5 text-slate-700 hover:bg-slate-50"
              >
                取消
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleConfirmStartReindex()}
                className="rounded bg-violet-600 px-3.5 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-45"
              >
                确认启动
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
