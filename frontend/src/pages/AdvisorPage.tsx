import {
  AlertTriangle,
  BookOpen,
  Compass,
  Cpu,
  Database,
  HardDrive,
  Loader2,
  RefreshCw,
  Send,
  Trash2,
  X,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  advisorBoardApi,
  type ArchitectAskResponse,
  type SanitizedMetricsSnapshot,
  type SessionTurnItem,
} from "../api/advisorBoard";
import { TeachingPopover } from "../components/TeachingPopover";

const STARTER_PROMPTS = [
  {
    label: "表结构演进评估",
    question:
      "在保持核心 25 张表零 DDL 变更的前提下，如果下一阶段要接入外部 Wiki 双向同步映射，应该如何利用现有表结构与状态机？",
  },
  {
    label: "切分与 Rerank 升级",
    question:
      "结合当前 30 天各模块 Token 消耗、活跃分块均值以及黄金测试题平均分，下一步切分策略或重排序有什么低成本优化建议？",
  },
  {
    label: "新群管插件风险审查",
    question:
      "如果后续给 QQ 群机器人新增一种指令交互功能，必须遵守哪些 0-Token 门禁、双轨隔离与历史上下文污染防线？",
  },
  {
    label: "2C2G 上云选型与容量",
    question:
      "结合当前磁盘占用、RSS 进程内存以及双轨向量索引规模，2C2G 云服务器生产部署应该重点控制哪些资源水位？",
  },
];

export function AdvisorPage() {
  const [metrics, setMetrics] = useState<SanitizedMetricsSnapshot | null>(null);
  const [checkedAt, setCheckedAt] = useState<string | null>(null);
  const [turns, setTurns] = useState<SessionTurnItem[]>([]);
  const [lastAsk, setLastAsk] = useState<ArchitectAskResponse | null>(null);
  const [mountedSections, setMountedSections] = useState<
    Array<{ doc_name: string; section_title: string; preview: string }>
  >([]);
  const [previewSection, setPreviewSection] = useState<{
    doc_name: string;
    section_title: string;
    preview: string;
  } | null>(null);

  const [question, setQuestion] = useState("");
  const [includeMetrics, setIncludeMetrics] = useState(true);
  const [refreshingMetrics, setRefreshingMetrics] = useState(false);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const sessionEpochRef = useRef(0);

  const loadInitial = useCallback(async () => {
    const reqEpoch = sessionEpochRef.current;
    setRefreshingMetrics(true);
    setError(null);
    try {
      const [mRes, hRes] = await Promise.all([
        advisorBoardApi.getArchitectMetrics(),
        advisorBoardApi.getArchitectHistory("main"),
      ]);
      if (reqEpoch !== sessionEpochRef.current) return;
      setMetrics(mRes.metrics);
      setCheckedAt(mRes.checked_at);
      setTurns(hRes.turns);
    } catch (err) {
      if (reqEpoch !== sessionEpochRef.current) return;
      setError(err instanceof Error ? err.message : "加载架构顾问工作台失败");
    } finally {
      setRefreshingMetrics(false);
    }
  }, []);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  const handleRefreshMetrics = async () => {
    setRefreshingMetrics(true);
    setError(null);
    try {
      const res = await advisorBoardApi.getArchitectMetrics();
      setMetrics(res.metrics);
      setCheckedAt(res.checked_at);
      setToast("已执行 0-Token 运行时白盒指标采集");
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新运行指标失败");
    } finally {
      setRefreshingMetrics(false);
    }
  };

  const submitQuestion = async (qText: string) => {
    const trimmed = qText.trim();
    if (!trimmed) return;
    const reqEpoch = sessionEpochRef.current;
    setAsking(true);
    setError(null);
    setToast(null);
    try {
      const res = await advisorBoardApi.askArchitect({
        question: trimmed,
        session_id: "main",
        include_metrics: includeMetrics,
      });
      if (reqEpoch !== sessionEpochRef.current) return;
      setLastAsk(res);
      setTurns(res.history_turns);
      setMountedSections(res.mounted_doc_sections);
      if (res.metrics_snapshot) {
        setMetrics(res.metrics_snapshot);
        setCheckedAt(res.metrics_snapshot.collected_at);
      }
      setQuestion("");
    } catch (err) {
      if (reqEpoch !== sessionEpochRef.current) return;
      setError(err instanceof Error ? err.message : "系统架构顾问请求失败");
    } finally {
      setAsking(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submitQuestion(question);
  };

  const handleClearHistory = async () => {
    sessionEpochRef.current += 1;
    setError(null);
    try {
      await advisorBoardApi.clearArchitectHistory("main");
      setTurns([]);
      setLastAsk(null);
      setMountedSections([]);
      setToast("已清空 WEB_ARCHITECT 短期架构顾问会话");
    } catch (err) {
      setError(err instanceof Error ? err.message : "清空架构会话失败");
    }
  };

  return (
    <div className="space-y-5">
      {/* 顶栏 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Compass className="h-5 w-5 text-blue-700" />
            <h1 className="text-xl font-semibold text-slate-900">系统架构顾问（Architect）</h1>
            <TeachingPopover tipKey="system_advisor" />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            按问题关键词分级挂载 `docs/` 自身文档，并注入严格脱敏的运行时白盒快照（零密钥/零路径泄漏），支持多轮独立架构推演与降级兜底。
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={refreshingMetrics}
            onClick={() => void handleRefreshMetrics()}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshingMetrics ? "animate-spin" : ""}`} />
            <span>0-Token 刷新指标</span>
          </button>
          <button
            type="button"
            disabled={asking}
            onClick={() => void handleClearHistory()}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Trash2 className="h-3.5 w-3.5 text-slate-500" />
            <span>重置架构会话</span>
          </button>
        </div>
      </div>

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

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* 左栏：1/3 脱敏白盒运行指标 + 已挂载文档章节 */}
        <div className="space-y-4 lg:col-span-4">
          <section className="rounded-lg border border-slate-200 bg-white p-4">
            <div className="flex items-center justify-between">
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                <Cpu className="h-4 w-4 text-blue-700" />
                <span>运行态白盒总览</span>
              </h2>
              {checkedAt && (
                <span className="font-mono text-[10px] text-slate-400">
                  {checkedAt.slice(11, 19)} CST
                </span>
              )}
            </div>

            {metrics ? (
              <dl className="mt-3 grid grid-cols-2 gap-2 text-xs">
                <div className="rounded bg-slate-50 p-2">
                  <dt className="text-[11px] text-slate-500">系统版本</dt>
                  <dd className="mt-0.5 font-mono font-medium text-slate-900">
                    {metrics.runtime.app_version}
                  </dd>
                </div>
                <div className="rounded bg-slate-50 p-2">
                  <dt className="text-[11px] text-slate-500">当前活跃时期</dt>
                  <dd className="mt-0.5 font-mono font-medium text-blue-800">
                    {metrics.runtime.active_phase}
                  </dd>
                </div>
                <div className="rounded bg-slate-50 p-2">
                  <dt className="text-[11px] text-slate-500">继承只读时期</dt>
                  <dd className="mt-0.5 font-mono text-slate-800">
                    {metrics.runtime.inherited_phases.length > 0
                      ? metrics.runtime.inherited_phases.join(", ")
                      : "无"}
                  </dd>
                </div>
                <div className="rounded bg-slate-50 p-2">
                  <dt className="text-[11px] text-slate-500">熔断 / 网关</dt>
                  <dd className="mt-0.5 font-medium text-slate-800">
                    {metrics.runtime.budget_tripped ? "已熔断" : "预算正常"} ·{" "}
                    {metrics.runtime.onebot_connected ? "QQ在线" : "QQ离线"}
                  </dd>
                </div>
              </dl>
            ) : (
              <div className="mt-3 text-xs text-slate-400">正在采集脱敏指标...</div>
            )}
          </section>

          {metrics && (
            <section className="rounded-lg border border-slate-200 bg-white p-4">
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                <Database className="h-4 w-4 text-emerald-700" />
                <span>双轨向量与文档水位</span>
              </h2>
              <div className="mt-3 space-y-2 text-xs">
                {metrics.active_vector_indices.length === 0 ? (
                  <div className="text-slate-400">尚无活跃向量索引记录</div>
                ) : (
                  metrics.active_vector_indices.map((idx) => (
                    <div
                      key={`${idx.visibility_scope}-${idx.index_generation}`}
                      className="flex items-center justify-between rounded bg-slate-50 px-2.5 py-1.5"
                    >
                      <div>
                        <div className="font-medium text-slate-800">{idx.visibility_scope}</div>
                        <div className="font-mono text-[10px] text-slate-500">
                          {idx.embed_model_id} · {idx.embed_dim}d · Gen {idx.index_generation}
                        </div>
                      </div>
                      <span className="font-mono font-semibold text-slate-900">
                        {idx.chunk_count} 块
                      </span>
                    </div>
                  ))
                )}

                {Object.keys(metrics.published_docs_by_phase).length > 0 && (
                  <div className="border-t border-slate-100 pt-2">
                    <div className="mb-1 text-[11px] text-slate-500">各时期已发布卡片分布</div>
                    <div className="flex flex-wrap gap-1.5">
                      {Object.entries(metrics.published_docs_by_phase).map(([ph, cnt]) => (
                        <span
                          key={ph}
                          className="rounded bg-blue-50 px-2 py-0.5 font-mono text-[11px] text-blue-800"
                        >
                          {ph}: {cnt}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </section>
          )}

          {metrics && (
            <section className="rounded-lg border border-slate-200 bg-white p-4">
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                <HardDrive className="h-4 w-4 text-slate-700" />
                <span>磁盘、内存与 30 天 FinOps</span>
              </h2>
              <div className="mt-3 space-y-2 text-xs">
                <div className="flex items-center justify-between rounded bg-slate-50 px-2.5 py-1.5">
                  <span className="text-slate-600">本地存储合计（SQLite+Vault+备份）</span>
                  <span className="font-mono font-semibold text-slate-900">
                    {metrics.disk_usage.total_mb} MB
                  </span>
                </div>
                <div className="flex items-center justify-between rounded bg-slate-50 px-2.5 py-1.5">
                  <span className="text-slate-600">
                    进程 RSS 内存（{metrics.process_memory.source}）
                  </span>
                  <span className="font-mono font-semibold text-slate-900">
                    {metrics.process_memory.rss_mb !== null
                      ? `${metrics.process_memory.rss_mb} MB`
                      : "不可用"}
                  </span>
                </div>
                <div className="flex items-center justify-between rounded bg-slate-50 px-2.5 py-1.5">
                  <span className="text-slate-600">
                    黄金集评估（{metrics.golden_queries_summary.evaluated_count}/
                    {metrics.golden_queries_summary.total_count}）
                  </span>
                  <span className="font-mono font-semibold text-slate-900">
                    {metrics.golden_queries_summary.avg_last_score !== null
                      ? `${metrics.golden_queries_summary.avg_last_score}`
                      : "未评测"}
                  </span>
                </div>

                {metrics.finops_30d_modules.length > 0 && (
                  <div className="border-t border-slate-100 pt-2">
                    <div className="mb-1 text-[11px] text-slate-500">30 天模块算力花费</div>
                    <div className="space-y-1">
                      {metrics.finops_30d_modules.map((m) => (
                        <div
                          key={m.module_name}
                          className="flex items-center justify-between text-[11px]"
                        >
                          <span className="font-mono text-slate-700">{m.module_name}</span>
                          <span className="font-mono text-slate-600">
                            {m.calls}次 · {m.total_tokens}tok · ¥{m.cost_cny.toFixed(4)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </section>
          )}

          {/* 动态挂载的自文档胶囊 */}
          <section className="rounded-lg border border-slate-200 bg-white p-4">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <BookOpen className="h-4 w-4 text-blue-700" />
              <span>本次分级挂载的系统文档章节</span>
            </h2>
            {mountedSections.length === 0 ? (
              <p className="mt-2 text-xs text-slate-400">
                发起提问后，顾问将按问题主题自动挂载 `docs/` 对应片段并在此显示溯源胶囊。
              </p>
            ) : (
              <div className="mt-2.5 flex flex-wrap gap-1.5">
                {mountedSections.map((sec, idx) => (
                  <button
                    key={`${sec.doc_name}-${sec.section_title}-${idx}`}
                    type="button"
                    onClick={() => setPreviewSection(sec)}
                    className="rounded border border-blue-200 bg-blue-50 px-2 py-1 text-left text-[11px] text-blue-800 hover:bg-blue-100"
                  >
                    {sec.doc_name} § {sec.section_title}
                  </button>
                ))}
              </div>
            )}
          </section>
        </div>

        {/* 右栏：2/3 架构师多轮对话区 */}
        <div className="flex flex-col rounded-lg border border-slate-200 bg-white lg:col-span-8">
          <div className="border-b border-slate-100 p-4">
            <div className="mb-2 text-xs font-medium text-slate-600">高频架构自检问题模板：</div>
            <div className="flex flex-wrap gap-2">
              {STARTER_PROMPTS.map((item) => (
                <button
                  key={item.label}
                  type="button"
                  disabled={asking}
                  onClick={() => void submitQuestion(item.question)}
                  className="rounded-full border border-slate-300 bg-slate-50 px-3 py-1 text-xs text-slate-700 hover:border-blue-400 hover:bg-blue-50 hover:text-blue-800 disabled:opacity-50"
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>

          {lastAsk?.degraded && (
            <div className="mx-4 mt-3 flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
              <div>
                <div className="font-semibold">
                  当前已触发 0-Token 离线诊断兜底（未调用外部大模型）
                </div>
                <div className="mt-0.5 text-amber-800">
                  原因：{lastAsk.degraded_reason || "预算熔断或模型不可用"}
                </div>
              </div>
            </div>
          )}

          {/* 对话流 */}
          <div className="flex-1 space-y-3 overflow-y-auto p-4 min-h-[380px] max-h-[580px]">
            {turns.length === 0 ? (
              <div className="flex h-full min-h-[300px] flex-col items-center justify-center text-center text-xs text-slate-400">
                <Compass className="mb-2 h-8 w-8 text-slate-300" />
                <p>尚未开启本轮架构会诊。</p>
                <p className="mt-1">可点击上方快捷模板，或在下方直接输入架构、数据库、RAG 或部署问题。</p>
              </div>
            ) : (
              turns.map((turn, idx) => {
                const isUser = turn.role === "user";
                return (
                  <div
                    key={`${turn.role}-${idx}-${turn.created_at || ""}`}
                    className={`flex ${isUser ? "justify-end" : "justify-start"}`}
                  >
                    <div
                      className={`max-w-[90%] rounded-lg px-3.5 py-2.5 text-xs leading-relaxed ${
                        isUser
                          ? "bg-blue-700 text-white"
                          : "border border-slate-200 bg-slate-50 text-slate-800"
                      }`}
                    >
                      <div className="mb-1 text-[10px] opacity-75">
                        {isUser ? "管理员（Architect 会诊）" : "Dafeiyu 系统架构顾问"}
                      </div>
                      <div className="whitespace-pre-wrap">{turn.content}</div>
                    </div>
                  </div>
                );
              })
            )}
          </div>

          {/* 底部输入框与预算栏 */}
          <form onSubmit={handleSubmit} className="space-y-2.5 border-t border-slate-200 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
              <label className="inline-flex items-center gap-1.5 text-slate-700">
                <input
                  type="checkbox"
                  checked={includeMetrics}
                  onChange={(e) => setIncludeMetrics(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-slate-300 text-blue-700"
                />
                <span>附带实时脱敏运行态指标快照</span>
              </label>

              {lastAsk && (
                <div className="font-mono">
                  提示词注入 {lastAsk.token_budget.used}/{lastAsk.token_budget.cap} tok
                  {lastAsk.billing
                    ? ` · 消耗 ${lastAsk.billing.total_tokens ?? 0} tok (¥${Number(
                        lastAsk.billing.cost_cny ?? 0,
                      ).toFixed(4)})`
                    : " · 0-Token 兜底"}
                </div>
              )}
            </div>

            <div className="flex items-end gap-2">
              <textarea
                rows={3}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="输入架构演进、索引调优、代码隔离边界或运维部署问题..."
                className="flex-1 rounded-md border border-slate-300 p-2.5 text-xs focus:border-blue-500 focus:outline-none"
              />
              <button
                type="submit"
                disabled={asking || !question.trim()}
                className="inline-flex items-center gap-1.5 rounded-md bg-blue-700 px-4 py-2.5 text-xs font-medium text-white hover:bg-blue-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {asking ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
                <span>{asking ? "分析中..." : "咨询顾问"}</span>
              </button>
            </div>
          </form>
        </div>
      </div>

      {/* 挂载文档章节预览弹窗 */}
      {previewSection && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
        >
          <div className="w-full max-w-2xl rounded-lg border border-slate-200 bg-white shadow-xl">
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
              <div className="text-sm font-semibold text-slate-900">
                {previewSection.doc_name} § {previewSection.section_title}
              </div>
              <button
                type="button"
                onClick={() => setPreviewSection(null)}
                className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="max-h-[60vh] overflow-y-auto p-4 font-mono text-xs leading-relaxed text-slate-700 whitespace-pre-wrap">
              {previewSection.preview}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
