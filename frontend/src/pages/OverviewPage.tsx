import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Cloud,
  FileCode2,
  HardDrive,
  Layers,
  MessageSquarePlus,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  TrendingUp,
  XCircle,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { advisorBoardApi, type SystemPhasesResponse } from "../api/advisorBoard";
import {
  exportsApi,
  type FeishuSyncStatusResponse,
  type FeishuTestConnectionResponse,
} from "../api/exports";
import { type FinOpsSummaryResponse, finopsApi } from "../api/finops";
import { type IngestStatusResponse, ingestApi } from "../api/ingest";
import { type L0BudgetSummary, memoriesApi } from "../api/memories";
import { type GroupListResponse, multiGroupApi } from "../api/multiGroup";
import { opsApi } from "../api/ops";
import { type EvolutionStats, pipelineApi } from "../api/pipeline";
import {
  type AccountShieldStatus,
  type PreflightResult,
  type SystemInfo,
  systemApi,
} from "../api/system";
import { OwnerSchedulesCard } from "../components/OwnerSchedulesCard";
import { ScopeBadge } from "../components/ScopeBadge";
import { TeachingPopover } from "../components/TeachingPopover";
import { SCENE_PRESETS } from "../config/scenePresets";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function OverviewPage() {
  const navigate = useNavigate();
  const [sysInfo, setSysInfo] = useState<SystemInfo | null>(null);
  const [shield, setShield] = useState<AccountShieldStatus | null>(null);
  const [ingestSt, setIngestSt] = useState<IngestStatusResponse | null>(null);
  const [evo, setEvo] = useState<EvolutionStats | null>(null);
  const [finops, setFinops] = useState<FinOpsSummaryResponse | null>(null);
  const [l0Budget, setL0Budget] = useState<L0BudgetSummary | null>(null);
  const [pendingProposalsCount, setPendingProposalsCount] = useState(0);
  const [draftProposalsCount, setDraftProposalsCount] = useState(0);
  const [pendingTodosCount, setPendingTodosCount] = useState(0);
  const [lastBackupName, setLastBackupName] = useState<string>("");
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [checking, setChecking] = useState(false);
  const [savingScene, setSavingScene] = useState(false);
  const [shieldBusy, setShieldBusy] = useState(false);
  const [globalSearchQ, setGlobalSearchQ] = useState("");
  const [phasesState, setPhasesState] = useState<SystemPhasesResponse | null>(null);
  const [selectedInherited, setSelectedInherited] = useState<string[]>([]);
  const [transitioningPhase, setTransitioningPhase] = useState(false);
  const [customPhaseCode, setCustomPhaseCode] = useState("");
  const [customPhaseLabel, setCustomPhaseLabel] = useState("");
  const [customPhaseDesc, setCustomPhaseDesc] = useState("");
  const [feishuStatus, setFeishuStatus] = useState<FeishuSyncStatusResponse | null>(null);
  const [feishuTestRes, setFeishuTestRes] = useState<FeishuTestConnectionResponse | null>(null);
  const [feishuBusy, setFeishuBusy] = useState(false);
  const [groupsInfo, setGroupsInfo] = useState<GroupListResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [infoRes, evoRes, finRes, memRes, phaseRes, fsRes, ingRes, propRes, todoRes, bakRes, grpRes] =
        await Promise.all([
          systemApi.info(),
          pipelineApi.evolutionStats(),
          finopsApi.summary(30),
          memoriesApi.list("L0_CORE"),
          advisorBoardApi.getPhases(),
          exportsApi.getFeishuStatus(),
          ingestApi.status().catch(() => null),
          opsApi.listProposals({ limit: 100 }).catch(() => ({ items: [] })),
          opsApi.listTodos({ status: "OPEN" }).catch(() => ({ items: [] })),
          systemApi.listBackups().catch(() => ({ last_backup: null, backups: [] })),
          multiGroupApi.listGroups().catch(() => null),
        ]);
      setSysInfo(infoRes);
      setShield(infoRes.account_shield || null);
      setIngestSt(ingRes);
      setEvo(evoRes);
      setFinops(finRes);
      setL0Budget(memRes.l0_budget);
      setPhasesState(phaseRes);
      setSelectedInherited(phaseRes.inherited_phases || []);
      setFeishuStatus(fsRes);
      setGroupsInfo(grpRes);
      setPendingProposalsCount(
        (propRes.items || []).filter((p) => p.status === "PENDING_CONFIRM").length,
      );
      setDraftProposalsCount((propRes.items || []).filter((p) => p.status === "DRAFT").length);
      setPendingTodosCount((todoRes.items || []).length);
      setLastBackupName(String((bakRes.last_backup as { filename?: string } | null)?.filename || ""));
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载驾驶舱数据失败");
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const feishuActiveJobs =
    (feishuStatus?.queue_stats.queued ?? 0) + (feishuStatus?.queue_stats.running ?? 0);

  useEffect(() => {
    if (feishuActiveJobs <= 0) return undefined;
    const timer = window.setTimeout(() => {
      void exportsApi
        .getFeishuStatus()
        .then((fresh) => setFeishuStatus(fresh))
        .catch(() => {});
    }, 1500);
    return () => window.clearTimeout(timer);
  }, [feishuActiveJobs]);

  const handleToggleQuietNursing = async () => {
    if (!shield) return;
    setShieldBusy(true);
    setError(null);
    try {
      const updated = await systemApi.updateShield({
        quiet_nursing_mode: !shield.quiet_nursing_mode,
      });
      setShield(updated);
      window.dispatchEvent(new Event("dafeiyu:system-refresh"));
      setToast(
        updated.quiet_nursing_mode
          ? "已开启「静默养号观察模式」：对外零发送，本地 0-Token 采集照常运行"
          : "已关闭静默养号模式，恢复常规节流发送",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换静默养号模式失败");
    } finally {
      setShieldBusy(false);
    }
  };

  const handleGlobalSearch = (e: FormEvent) => {
    e.preventDefault();
    const q = globalSearchQ.trim();
    if (!q) {
      navigate("/kb");
      return;
    }
    navigate(`/kb?q=${encodeURIComponent(q)}`);
  };

  const handleRunPreflight = async () => {
    setChecking(true);
    setError(null);
    try {
      const res = await systemApi.preflight();
      setPreflight(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "一键自检请求失败");
    } finally {
      setChecking(false);
    }
  };

  const handleSwitchScene = async (templateId: string) => {
    setSavingScene(true);
    setToast(null);
    const preset = SCENE_PRESETS.find((p) => p.id === templateId);
    try {
      const res = await systemApi.updateSceneProfile({
        scene_template: templateId,
        dynamic_schema: preset ? { fields: preset.dynamicFields.map((f) => f.key) } : {},
      });
      setSysInfo((prev) =>
        prev ? { ...prev, runtime_context: res.runtime_context } : prev,
      );
      setToast(`已将默认场景模板切换为「${preset?.name || templateId}」并持久化`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新场景模板失败");
    } finally {
      setSavingScene(false);
    }
  };

  const handleTransitionPhase = async (
    targetPhase: string,
    nextInherited: string[],
    options?: { createIfMissing?: boolean; label?: string; description?: string },
  ) => {
    const cleanCode = targetPhase.trim();
    if (!cleanCode) return;
    setTransitioningPhase(true);
    setError(null);
    setToast(null);
    try {
      const filteredInherited = nextInherited.filter((p) => p !== cleanCode);
      const res = await advisorBoardApi.transitionPhase({
        active_phase: cleanCode,
        inherited_phases: filteredInherited,
        create_if_missing: Boolean(options?.createIfMissing),
        label: options?.label?.trim() || undefined,
        description: options?.description?.trim() || undefined,
      });
      setSysInfo((prev) =>
        prev ? { ...prev, runtime_context: res.runtime_context } : prev,
      );
      setPhasesState(res.phases_state);
      setSelectedInherited(res.phases_state.inherited_phases || []);
      window.dispatchEvent(new Event("dafeiyu:system-refresh"));
      if (options?.createIfMissing) {
        setCustomPhaseCode("");
        setCustomPhaseLabel("");
        setCustomPhaseDesc("");
      }
      setToast(
        `已切换活跃时期为「${res.phases_state.active_phase}」，只读继承：${
          res.phases_state.inherited_phases.length > 0
            ? res.phases_state.inherited_phases.join(", ")
            : "无"
        }`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "阶段切换与继承更新失败");
    } finally {
      setTransitioningPhase(false);
    }
  };

  const handleToggleInherited = (code: string) => {
    setSelectedInherited((prev) =>
      prev.includes(code) ? prev.filter((item) => item !== code) : [...prev, code],
    );
  };

  const handleToggleFeishu = async () => {
    if (!feishuStatus) return;
    setFeishuBusy(true);
    setError(null);
    setToast(null);
    try {
      const next = await exportsApi.toggleFeishu(!feishuStatus.runtime_enabled);
      setFeishuStatus(next);
      setToast(
        next.runtime_enabled
          ? "已启用飞书公开/私密双 Wiki 单向异步外推"
          : "已暂停飞书双 Wiki 同步（本地 Markdown 照常运行）",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换飞书同步开关失败");
    } finally {
      setFeishuBusy(false);
    }
  };

  const handleTestFeishu = async () => {
    setFeishuBusy(true);
    setError(null);
    setToast(null);
    try {
      const res = await exportsApi.testFeishuConnection();
      setFeishuTestRes(res);
      if (res.ok) {
        setToast(`飞书公开/私密双空间连通校验全部通过（${res.latency_ms} ms）`);
      } else {
        setError(res.error || "飞书双空间连通测试未全部通过");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "飞书连通测试请求失败");
    } finally {
      setFeishuBusy(false);
    }
  };

  const handleBackfillFeishu = async () => {
    if (!feishuStatus || feishuStatus.backfill_pending_count <= 0) return;
    if (
      !window.confirm(
        `发现 ${feishuStatus.backfill_pending_count} 篇已发布且勾选外推的知识条目待补推至飞书双空间，是否入队异步执行？`,
      )
    ) {
      return;
    }
    setFeishuBusy(true);
    setError(null);
    setToast(null);
    try {
      const res = await exportsApi.backfillFeishu({ limit: 100 });
      setToast(`已将 ${res.enqueued_count} 篇历史文档入队异步补推（EXPORT_SYNC）`);
      const fresh = await exportsApi.getFeishuStatus();
      setFeishuStatus(fresh);
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量补推失败");
    } finally {
      setFeishuBusy(false);
    }
  };

  const handleRetryFailedFeishu = async () => {
    setFeishuBusy(true);
    setError(null);
    setToast(null);
    try {
      const res = await exportsApi.retryFailedFeishu();
      setToast(`已重新入队 ${res.retried_count} 条飞书同步失败记录`);
      const fresh = await exportsApi.getFeishuStatus();
      setFeishuStatus(fresh);
    } catch (err) {
      setError(err instanceof Error ? err.message : "重试失败条目请求失败");
    } finally {
      setFeishuBusy(false);
    }
  };

  const pendingRaw =
    (evo?.raw_messages_by_status["UNPROCESSED"] || 0) +
    (evo?.raw_messages_by_status["AI_SCREENED"] || 0);
  const pubDocs = (evo?.kb_documents_breakdown || [])
    .filter((d) => d.visibility_scope === "PUBLIC_GROUP" && d.status !== "RECYCLE_BIN")
    .reduce((acc, d) => acc + d.cnt, 0);
  const privDocs = (evo?.kb_documents_breakdown || [])
    .filter((d) => d.visibility_scope === "PRIVATE_OWNER" && d.status !== "RECYCLE_BIN")
    .reduce((acc, d) => acc + d.cnt, 0);
  const diskTotal = evo
    ? Object.values(evo.disk_usage_bytes).reduce((a, b) => a + b, 0)
    : 0;

  const backfillWarn = Boolean(ingestSt?.backfill?.gap_warning);
  const onebotReady = Boolean(ingestSt?.onebot?.connected);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-bold text-slate-900">日常驾驶舱总览</h1>
            <TeachingPopover tipKey="preflight_check" />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            四板块高信噪比工作台：护盾开关、待办脉冲、跨库快捷操作与双轨资产脉搏。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={shieldBusy || !shield}
            onClick={() => void handleToggleQuietNursing()}
            className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-2 text-xs font-medium transition ${
              shield?.quiet_nursing_mode
                ? "border-violet-400 bg-violet-600 text-white"
                : "border-violet-200 bg-white text-violet-800 hover:bg-violet-50"
            }`}
          >
            <ShieldCheck className="h-4 w-4" />
            <span>{shield?.quiet_nursing_mode ? "养号静默中（点击解除）" : "开启静默养号模式"}</span>
          </button>

          <button
            type="button"
            onClick={handleRunPreflight}
            disabled={checking}
            className="inline-flex items-center gap-2 rounded-md bg-gradient-to-r from-fuchsia-600 to-violet-600 px-4 py-2 text-xs font-medium text-white hover:opacity-95 disabled:opacity-50"
          >
            <Play className="h-4 w-4" />
            <span>{checking ? "正在七维体检..." : "一键全链路绿灯自检"}</span>
          </button>
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700">
          {error}
        </div>
      )}
      {toast && (
        <div className="rounded-md border border-green-200 bg-green-50 px-4 py-2.5 text-xs text-green-700">
          {toast}
        </div>
      )}

      {/* 主人私聊定时提醒与预约主动私聊（含养号期 Web 温和提示） */}
      <OwnerSchedulesCard />

      {/* 板块 ①：系统与账号护盾、开机补拉与热备通栏 */}
      <section className="dfy-surface rounded-xl border border-violet-200 bg-white p-4 shadow-xs">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
          <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-[11px] font-semibold text-slate-500">① QQ 账号安全护盾</div>
            <div className="mt-1 flex items-center justify-between">
              <span className="text-sm font-bold text-slate-900">
                {shield?.disconnect_lock
                  ? "风控掉线已锁定"
                  : shield?.quiet_nursing_mode
                    ? "静默养号观察"
                    : onebotReady
                      ? "在线安全运行"
                      : "OneBot 待连接"}
              </span>
              <span
                className={`h-2.5 w-2.5 rounded-full ${
                  shield?.disconnect_lock
                    ? "bg-red-600"
                    : onebotReady
                      ? "bg-emerald-500"
                      : "bg-amber-500"
                }`}
              />
            </div>
            <div className="mt-1 text-[11px] text-slate-500 tabular-nums">
              全局总阀：{shield?.recent_min_count ?? 0}/{shield?.global_send_per_min_limit ?? 6} 次/分
            </div>
          </div>

          <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-[11px] font-semibold text-slate-500">开机断连补拉态</div>
            <div className="mt-1 flex items-center justify-between">
              <span className="text-sm font-bold text-slate-900">
                {backfillWarn
                  ? "存在缺口预警"
                  : String(ingestSt?.backfill?.last_result || "就绪待同步")}
              </span>
              <Link to="/ingest" className="text-xs font-medium text-violet-700 hover:underline">
                详情 →
              </Link>
            </div>
            <div
              className="mt-1 truncate text-[11px] text-slate-500"
              title={String(ingestSt?.backfill?.gap_warning_message || "")}
            >
              {String(
                ingestSt?.backfill?.gap_warning_message ||
                  `已入库 ${Number(ingestSt?.backfill?.inserted_count ?? 0)} 条漏收`,
              )}
            </div>
          </div>

          <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-[11px] font-semibold text-slate-500">FinOps 今日水位</div>
            <div className="mt-1 flex items-baseline justify-between">
              <span className="font-mono text-sm font-bold tabular-nums text-slate-900">
                ¥{(finops?.today_budget.spent_amount_cny ?? 0).toFixed(3)} / ¥
                {(finops?.today_budget.total_amount_limit_cny ?? 0).toFixed(2)}
              </span>
              <Link to="/finops" className="text-xs font-medium text-violet-700 hover:underline">
                明细 →
              </Link>
            </div>
            <div className="mt-1 text-[11px] text-slate-500 tabular-nums">
              Tokens: {finops?.today_budget.spent_tokens ?? 0} / {finops?.today_budget.total_token_limit ?? 0}
            </div>
          </div>

          <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-[11px] font-semibold text-slate-500">最近三库热备状态</div>
            <div className="mt-1 flex items-center justify-between">
              <span className="truncate text-sm font-bold text-slate-900" title={lastBackupName || "暂无快照"}>
                {lastBackupName ? "热备快照就绪" : "待首次备份"}
              </span>
              <Link to="/finops" className="text-xs font-medium text-violet-700 hover:underline">
                灾备 →
              </Link>
            </div>
            <div className="mt-1 truncate font-mono text-[11px] text-slate-500">
              {lastBackupName || "支持容器外控制面板四步还原"}
            </div>
          </div>
        </div>
      </section>

      {/* 板块 ② & 板块 ③：待办脉冲卡 + 高频快捷操作台 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 lg:col-span-6">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-900">② 待办与收件脉冲卡</h2>
            <span
              className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                pendingRaw + pendingProposalsCount + draftProposalsCount + pendingTodosCount === 0
                  ? "bg-emerald-100 text-emerald-800"
                  : "bg-fuchsia-100 text-fuchsia-800"
              }`}
            >
              {pendingRaw + pendingProposalsCount + draftProposalsCount + pendingTodosCount === 0
                ? "全绿已清零"
                : "有待处理项"}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
            <Link
              to="/inbox"
              className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 hover:border-violet-300"
            >
              <div className="text-slate-500">未清洗消息</div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums text-slate-900">
                {pendingRaw}
              </div>
              <div className="mt-1 text-[11px] text-violet-700">去收件箱 →</div>
            </Link>

            <Link
              to="/inbox"
              className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 hover:border-violet-300"
            >
              <div className="text-slate-500">待办事项</div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums text-slate-900">
                {pendingTodosCount}
              </div>
              <div className="mt-1 text-[11px] text-violet-700">去跟进 →</div>
            </Link>

            <Link
              to="/inbox"
              className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 hover:border-violet-300"
            >
              <div className="text-slate-500">待批工单</div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums text-slate-900">
                {pendingProposalsCount}
              </div>
              <div className="mt-1 text-[11px] text-violet-700">#Txx 审批 →</div>
            </Link>

            <Link
              to="/inbox"
              className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 hover:border-violet-300"
            >
              <div className="text-slate-500">定时群务草案</div>
              <div className="mt-1 font-mono text-xl font-bold tabular-nums text-slate-900">
                {draftProposalsCount}
              </div>
              <div className="mt-1 text-[11px] text-violet-700">激活确认 →</div>
            </Link>
          </div>
        </section>

        <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 lg:col-span-6">
          <h2 className="mb-3 text-sm font-bold text-slate-900">③ 高频快捷操作台</h2>
          <form onSubmit={handleGlobalSearch} className="flex gap-2">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" />
              <input
                type="text"
                value={globalSearchQ}
                onChange={(e) => setGlobalSearchQ(e.target.value)}
                placeholder="跨库直搜灵感、归档文档、开源项目关键词..."
                className="w-full rounded-md border border-slate-300 py-1.5 pl-8 pr-3 text-xs focus:border-violet-500 focus:outline-none"
              />
            </div>
            <button
              type="submit"
              className="rounded-md bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-700"
            >
              全局搜索
            </button>
          </form>

          <div className="mt-3 flex flex-wrap gap-2 text-xs">
            <Link
              to="/arsenal"
              className="inline-flex items-center gap-1.5 rounded-md border border-violet-200 bg-violet-50 px-3 py-1.5 font-medium text-violet-800 hover:bg-violet-100"
            >
              <FileCode2 className="h-3.5 w-3.5" />
              <span>导入 GitHub 推荐 MD（零遗漏）</span>
            </Link>
            <Link
              to="/qzone"
              className="inline-flex items-center gap-1.5 rounded-md border border-fuchsia-200 bg-fuchsia-50 px-3 py-1.5 font-medium text-fuchsia-800 hover:bg-fuchsia-100"
            >
              <MessageSquarePlus className="h-3.5 w-3.5" />
              <span>按需起草 QQ 空间说说</span>
            </Link>
            <Link
              to="/lab"
              className="inline-flex items-center gap-1.5 rounded-md border border-teal-200 bg-teal-50 px-3 py-1.5 font-medium text-teal-800 hover:bg-teal-100"
            >
              <ArrowRight className="h-3.5 w-3.5" />
              <span>进入 4 合 1 白盒实验室</span>
            </Link>
            <Link
              to="/insights"
              className="inline-flex items-center gap-1.5 rounded-md border border-indigo-200 bg-indigo-50 px-3 py-1.5 font-medium text-indigo-800 hover:bg-indigo-100"
            >
              <TrendingUp className="h-3.5 w-3.5" />
              <span>每周三层商情与老板汇报</span>
            </Link>
            <Link
              to="/groups"
              className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 font-medium ${
                groupsInfo?.emergency_global_mute
                  ? "border-red-300 bg-red-50 text-red-800 hover:bg-red-100"
                  : "border-slate-200 bg-slate-50 text-slate-800 hover:bg-slate-100"
              }`}
            >
              {groupsInfo?.emergency_global_mute ? (
                <ShieldAlert className="h-3.5 w-3.5 text-red-600" />
              ) : (
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
              )}
              <span>
                多群隔离与硬风控 ({groupsInfo?.count ?? 0} 群
                {groupsInfo?.emergency_global_mute ? " · 全群急停" : ""})
              </span>
            </Link>
          </div>
        </section>
      </div>

      {/* 板块 ④：双轨资产脉搏 + L0 记忆 + 盘面统计 */}
      <section className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-4">
          <div className="mb-2 text-xs font-medium text-slate-500">④ 双轨知识资产脉搏</div>
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-1.5">
              <ScopeBadge scope="PUBLIC_GROUP" compact />
              <span className="font-mono text-xl font-bold tabular-nums text-slate-900">
                {pubDocs}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <ScopeBadge scope="PRIVATE_OWNER" compact />
              <span className="font-mono text-xl font-bold tabular-nums text-slate-900">
                {privDocs}
              </span>
            </div>
          </div>
          <div className="mt-2 text-xs text-slate-500">物理分轨存储，群聊绝对零穿透</div>
        </div>

        <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs font-medium text-slate-500">L0 核心记忆硬配额</div>
          <div className="mt-2 flex items-baseline justify-between">
            <span className="font-mono text-xl font-bold tabular-nums text-slate-900">
              {l0Budget?.used_tokens ?? 0} / {l0Budget?.limit_tokens ?? 800} T
            </span>
            <Link to="/memories" className="text-xs font-medium text-violet-700 hover:underline">
              编辑 →
            </Link>
          </div>
          <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-100">
            <div
              className="h-full bg-violet-600 transition-all"
              style={{
                width: `${Math.min(
                  100,
                  ((l0Budget?.used_tokens ?? 0) / Math.max(1, l0Budget?.limit_tokens ?? 800)) * 100,
                )}%`,
              }}
            />
          </div>
        </div>

        <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs font-medium text-slate-500">三物理库占用汇总</div>
          <div className="mt-2 flex items-center justify-between">
            <span className="font-mono text-xl font-bold tabular-nums text-slate-900">
              {formatBytes(diskTotal)}
            </span>
            <HardDrive className="h-4 w-4 text-slate-400" />
          </div>
          <div className="mt-2 text-xs text-slate-500">
            活跃向量组 {(evo?.active_vector_indices || []).length} 个
          </div>
        </div>

        <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-4">
          <div className="text-xs font-medium text-slate-500">飞书双 Wiki 异步通道</div>
          <div className="mt-2 flex items-center justify-between">
            <span className="text-sm font-bold text-slate-900">
              {feishuStatus?.runtime_enabled ? "已开启外推" : "已暂停（本地照常）"}
            </span>
            <Cloud className="h-4 w-4 text-teal-600" />
          </div>
          <div className="mt-2 text-xs text-slate-500">
            待补推 {feishuStatus?.backfill_pending_count ?? 0} · 失败{" "}
            {feishuStatus?.queue_stats.failed ?? 0}
          </div>
        </div>
      </section>

      {/* 自检诊断明细 */}
      {preflight && (
        <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-bold text-slate-900">多维绿灯自检实测报告</h2>
              <span
                className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${
                  preflight.overall_status === "pass"
                    ? "bg-green-100 text-green-800"
                    : preflight.overall_status === "warn"
                      ? "bg-amber-100 text-amber-800"
                      : "bg-red-100 text-red-800"
                }`}
              >
                {preflight.overall_status === "pass"
                  ? "全绿通过"
                  : preflight.overall_status === "warn"
                    ? "部分告警（不影响 0-Token）"
                    : `阻塞 ${preflight.blocking_count} 项`}
              </span>
            </div>
            <span className="font-mono text-xs text-slate-500">{preflight.checked_at}</span>
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {preflight.checks.map((item) => (
              <div
                key={item.key}
                className={`rounded-lg border p-3.5 ${
                  item.status === "pass"
                    ? "border-green-200 bg-green-50/40"
                    : item.status === "warn"
                      ? "border-amber-200 bg-amber-50/50"
                      : "border-red-200 bg-red-50/50"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    {item.status === "pass" ? (
                      <CheckCircle2 className="h-4 w-4 text-green-600" />
                    ) : item.status === "warn" ? (
                      <AlertTriangle className="h-4 w-4 text-amber-600" />
                    ) : (
                      <XCircle className="h-4 w-4 text-red-600" />
                    )}
                    <span className="text-sm font-semibold text-slate-900">{item.title}</span>
                  </div>
                  <span className="font-mono text-[11px] tabular-nums text-slate-500">
                    {item.duration_ms} ms
                  </span>
                </div>
                <p className="dfy-wrap-safe mt-1.5 text-xs text-slate-700">{item.summary}</p>
                {item.remediation && (
                  <p className="mt-1.5 rounded bg-white/80 px-2 py-1 text-xs text-slate-600">
                    <strong className="text-slate-800">处理指引：</strong>
                    {item.remediation}
                  </p>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {/* 飞书双 Wiki 控制中心 */}
      <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Cloud className="h-4 w-4 text-teal-600" />
              <h2 className="text-sm font-bold text-slate-900">飞书公开/私密双 Wiki 空间总控台</h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              单向异步导出不阻塞入库发布；关掉开关仍可零影响使用本地双轨知识库与 Markdown 导出。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={feishuBusy || !feishuStatus}
              onClick={() => void handleToggleFeishu()}
              className={`rounded-md px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50 ${
                feishuStatus?.runtime_enabled
                  ? "bg-amber-600 hover:bg-amber-700"
                  : "bg-teal-600 hover:bg-teal-700"
              }`}
            >
              {feishuStatus?.runtime_enabled ? "暂停飞书同步" : "启用飞书同步"}
            </button>
            <button
              type="button"
              disabled={feishuBusy}
              onClick={() => void handleTestFeishu()}
              className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              测试双空间连通性
            </button>
            <button
              type="button"
              disabled={feishuBusy || !feishuStatus?.backfill_pending_count}
              onClick={() => void handleBackfillFeishu()}
              className="rounded-md border border-violet-300 bg-violet-50 px-3 py-1.5 text-xs font-medium text-violet-800 hover:bg-violet-100 disabled:opacity-50"
            >
              一键补推 ({feishuStatus?.backfill_pending_count ?? 0})
            </button>
            {(feishuStatus?.queue_stats.failed ?? 0) > 0 && (
              <button
                type="button"
                disabled={feishuBusy}
                onClick={() => void handleRetryFailedFeishu()}
                className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-red-50 px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-100 disabled:opacity-50"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                <span>重试失败项 ({feishuStatus?.queue_stats.failed ?? 0})</span>
              </button>
            )}
          </div>
        </div>

        {feishuTestRes && (
          <div
            className={`rounded-md border px-3 py-2 text-xs ${
              feishuTestRes.ok
                ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                : "border-red-200 bg-red-50 text-red-700"
            }`}
          >
            {feishuTestRes.ok
              ? `双空间鉴权与只读校验通过（耗时 ${feishuTestRes.latency_ms} ms）`
              : `校验告警：${feishuTestRes.error || "空间配置或网络异常"}`}
          </div>
        )}
      </section>

      {/* 活跃时期切换与只读继承控制台 */}
      <section id="phase-console" className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Layers className="h-4 w-4 text-violet-600" />
              <h2 className="text-sm font-bold text-slate-900">阶段切换与历史只读继承控制台</h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              默认检索仅激活当前时期 + 勾选的只读继承时期；历史知识安全退为只读参考，不丢失不串音。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="rounded-full bg-violet-100 px-3 py-1 font-mono font-semibold text-violet-900">
              当前时期：{phasesState?.active_phase || sysInfo?.runtime_context?.active_phase || "INCUBATION"}
            </span>
          </div>
        </div>

        {phasesState && (
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3">
              {phasesState.phases.map((p) => (
                <div
                  key={p.code}
                  className={`rounded-lg border p-3 ${
                    p.is_active
                      ? "border-violet-400 bg-violet-50/70"
                      : p.is_inherited
                        ? "border-amber-300 bg-amber-50/50"
                        : "border-slate-200 bg-white"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs font-semibold text-slate-900">{p.code}</span>
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] tabular-nums text-slate-600">
                      {p.doc_count} 篇
                    </span>
                  </div>
                  <div className="mt-1 text-xs font-medium text-slate-800">{p.label}</div>
                  <p className="mt-0.5 line-clamp-2 text-[11px] text-slate-500">{p.description}</p>
                  <div className="mt-2.5 flex items-center justify-between gap-2 border-t border-slate-100 pt-2">
                    <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-700">
                      <input
                        type="checkbox"
                        disabled={p.is_active || transitioningPhase}
                        checked={p.is_active ? false : selectedInherited.includes(p.code)}
                        onChange={() => handleToggleInherited(p.code)}
                      />
                      <span>只读继承</span>
                    </label>
                    <button
                      type="button"
                      disabled={transitioningPhase || p.is_active}
                      onClick={() =>
                        void handleTransitionPhase(
                          p.code,
                          selectedInherited.filter((item) => item !== p.code),
                        )
                      }
                      className={`rounded px-2.5 py-1 text-[11px] font-medium ${
                        p.is_active
                          ? "bg-violet-600 text-white"
                          : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                      }`}
                    >
                      {p.is_active ? "运行中" : "切换至此"}
                    </button>
                  </div>
                </div>
              ))}
            </div>

            <div className="dfy-surface-subtle flex flex-wrap items-center justify-between gap-3 rounded-md border border-slate-200 bg-slate-50 p-3">
              <span className="text-xs text-slate-600">
                勾选历史时期作为只读继承后点击保存，或在下方创建新时期。
              </span>
              <button
                type="button"
                disabled={transitioningPhase}
                onClick={() =>
                  void handleTransitionPhase(phasesState.active_phase, selectedInherited)
                }
                className="rounded-md bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700 disabled:opacity-50"
              >
                {transitioningPhase ? "保存中..." : "保存只读继承列表"}
              </button>
            </div>

            <div className="grid grid-cols-1 gap-2 rounded-md border border-dashed border-slate-300 p-3 sm:grid-cols-4">
              <input
                type="text"
                value={customPhaseCode}
                onChange={(e) => setCustomPhaseCode(e.target.value)}
                placeholder="新时期代码（如 LAUNCH_V2）"
                className="rounded border border-slate-300 px-2.5 py-1.5 font-mono text-xs"
              />
              <input
                type="text"
                value={customPhaseLabel}
                onChange={(e) => setCustomPhaseLabel(e.target.value)}
                placeholder="显示名称（如 上线运营期）"
                className="rounded border border-slate-300 px-2.5 py-1.5 text-xs"
              />
              <input
                type="text"
                value={customPhaseDesc}
                onChange={(e) => setCustomPhaseDesc(e.target.value)}
                placeholder="时期定位说明（可选）"
                className="rounded border border-slate-300 px-2.5 py-1.5 text-xs"
              />
              <button
                type="button"
                disabled={transitioningPhase || !customPhaseCode.trim()}
                onClick={() =>
                  void handleTransitionPhase(customPhaseCode.trim().toUpperCase(), selectedInherited, {
                    createIfMissing: true,
                    label: customPhaseLabel || customPhaseCode.trim().toUpperCase(),
                    description: customPhaseDesc,
                  })
                }
                className="rounded-md bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-700 disabled:opacity-50"
              >
                新建并切换时期
              </button>
            </div>
          </div>
        )}
      </section>

      {/* 场景预设模板 + 向量集合 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5">
          <h2 className="text-sm font-bold text-slate-900">群场景预设模板（持久化）</h2>
          <div className="mt-3 grid grid-cols-1 gap-2.5">
            {SCENE_PRESETS.map((preset) => {
              const active = sysInfo?.runtime_context?.scene_template === preset.id;
              return (
                <div
                  key={preset.id}
                  className={`flex items-start justify-between gap-3 rounded-md border p-3 ${
                    active ? "border-violet-300 bg-violet-50/50" : "border-slate-200 bg-white"
                  }`}
                >
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium text-slate-900">{preset.name}</span>
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">
                        {preset.badge}
                      </span>
                    </div>
                    <p className="mt-1 text-xs text-slate-600">{preset.summary}</p>
                  </div>
                  <button
                    type="button"
                    disabled={active || savingScene}
                    onClick={() => handleSwitchScene(preset.id)}
                    className={`shrink-0 rounded-md px-3 py-1.5 text-xs font-medium ${
                      active
                        ? "bg-violet-600 text-white"
                        : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                    }`}
                  >
                    {active ? "当前生效" : "切换"}
                  </button>
                </div>
              );
            })}
          </div>
        </section>

        <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-3">
          <div className="flex items-center gap-1.5 text-sm font-bold text-slate-900">
            <ShieldAlert className="h-4 w-4 text-slate-500" />
            <span>活跃向量集合与磁盘明细</span>
          </div>
          <div className="grid grid-cols-2 gap-2.5 text-xs">
            <div className="dfy-surface-subtle rounded-md bg-slate-50 p-2.5">
              <div className="text-slate-500">数据库（WAL/vec）</div>
              <div className="mt-1 font-mono font-semibold tabular-nums">
                {formatBytes(evo?.disk_usage_bytes.db_dir || 0)}
              </div>
            </div>
            <div className="dfy-surface-subtle rounded-md bg-slate-50 p-2.5">
              <div className="text-slate-500">附件池</div>
              <div className="mt-1 font-mono font-semibold tabular-nums">
                {formatBytes(evo?.disk_usage_bytes.raw_attachments_dir || 0)}
              </div>
            </div>
            <div className="dfy-surface-subtle rounded-md bg-slate-50 p-2.5">
              <div className="text-slate-500">本地 Markdown 库</div>
              <div className="mt-1 font-mono font-semibold tabular-nums">
                {formatBytes(evo?.disk_usage_bytes.markdown_vault_dir || 0)}
              </div>
            </div>
            <div className="dfy-surface-subtle rounded-md bg-slate-50 p-2.5">
              <div className="text-slate-500">热备快照</div>
              <div className="mt-1 font-mono font-semibold tabular-nums">
                {formatBytes(evo?.disk_usage_bytes.backups_dir || 0)}
              </div>
            </div>
          </div>
          <div className="dfy-surface-subtle rounded-md border border-slate-200 bg-slate-50 p-3 space-y-1 font-mono text-[11px] text-slate-700">
            {(evo?.active_vector_indices || []).map((v) => (
              <div key={v.id} className="flex items-center justify-between gap-2">
                <span className="truncate">
                  {v.visibility_scope} · {v.embed_model_id} ({v.embed_dim}d)
                </span>
                <span className="shrink-0 tabular-nums">{v.chunk_count} chunks</span>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
