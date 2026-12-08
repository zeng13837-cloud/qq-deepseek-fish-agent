import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  FileCode2,
  GitBranch,
  Play,
  RefreshCw,
  Search,
  Sparkles,
  Upload,
} from "lucide-react";
import { type ChangeEvent, type FormEvent, useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  type ArsenalImportJob,
  type ArsenalPreviewResult,
  type ArsenalRepoCard,
  arsenalApi,
} from "../api/arsenal";
import type { VisibilityScope } from "../api/kb";
import { ScopeBadge } from "../components/ScopeBadge";

const SAMPLE_GITHUB_MD = `# 大肥鱼推荐开源项目测试清单

1. [fastapi/fastapi](https://github.com/fastapi/fastapi) - 高性能异步 Python Web 框架，适合构建大模型 API 网关。标签：#Python #FastAPI
2. [sqlite-vec](https://github.com/asg017/sqlite-vec) - 轻量单文件向量检索扩展，2核2G 低内存首选。
3. 待补链参考工具：内部离线 OCR 预处理小脚本（暂无公开链接）`;

export function ArsenalPage() {
  const [mdText, setMdText] = useState(SAMPLE_GITHUB_MD);
  const [defaultScope, setDefaultScope] = useState<VisibilityScope>("PRIVATE_OWNER");
  const [batchSize, setBatchSize] = useState(5);
  const [useLlm, setUseLlm] = useState(false);

  const [previewRes, setPreviewRes] = useState<ArsenalPreviewResult | null>(null);
  const [activeJob, setActiveJob] = useState<ArsenalImportJob | null>(null);
  const [itemEdits, setItemEdits] = useState<
    Record<
      number,
      {
        repo_url?: string;
        visibility_scope?: VisibilityScope;
        private_note_md?: string;
        follow_status?: "#待调研" | "#已试用" | "#备选方案" | "#已淘汰";
        value_rating?: "HIGH" | "MEDIUM" | "LOW";
      }
    >
  >({});

  const [repos, setRepos] = useState<ArsenalRepoCard[]>([]);
  const [filterScope, setFilterScope] = useState<VisibilityScope | "">("");
  const [filterStatus, setFilterStatus] = useState("");
  const [filterQ, setFilterQ] = useState("");

  const [busy, setBusy] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadRepos = useCallback(async () => {
    try {
      const res = await arsenalApi.listRepos({
        visibility_scope: filterScope,
        follow_status: filterStatus || undefined,
        q: filterQ || undefined,
      });
      setRepos(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载开源项目兵器库失败");
    }
  }, [filterScope, filterStatus, filterQ]);

  useEffect(() => {
    void loadRepos();
  }, [loadRepos]);

  const handleUploadMdFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    setMdText(text);
    setBanner(`已读取文件「${file.name}」（${text.length} 字符），可直接 0-Token 预检条目数。`);
    e.target.value = "";
  };

  const handlePreview = async () => {
    if (!mdText.trim()) return;
    setBusy("preview");
    setError(null);
    setBanner(null);
    try {
      const res = await arsenalApi.preview(mdText);
      setPreviewRes(res);
      setBanner(
        `0-Token 双层交叉计数完成：结构条目 ${res.structural_count}，仓库链接 ${res.url_count}，预期建档 ${res.expected_count} 项。`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "0-Token 预检失败");
    } finally {
      setBusy(null);
    }
  };

  const handleCreateJob = async (e: FormEvent) => {
    e.preventDefault();
    if (!mdText.trim()) return;
    setBusy("create");
    setError(null);
    try {
      const job = await arsenalApi.createFromText({
        md_text: mdText,
        default_visibility_scope: defaultScope,
        batch_size: batchSize,
        use_llm: useLlm,
        fallback_zero_token_on_error: true,
      });
      setActiveJob(job);
      setItemEdits({});
      setBanner(job.coverage_label);
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建零遗漏导入任务失败");
    } finally {
      setBusy(null);
    }
  };

  const handleApplyJobOptions = async (overrideScope?: VisibilityScope) => {
    if (!activeJob) return;
    setBusy("options");
    setError(null);
    try {
      const overrides = Object.entries(itemEdits).map(([idxStr, val]) => ({
        index: Number(idxStr),
        ...val,
      }));
      const updated = await arsenalApi.updateJobOptions(activeJob.job_id, {
        default_visibility_scope: overrideScope || defaultScope,
        use_llm: useLlm,
        item_overrides: overrides,
      });
      setActiveJob(updated);
      setBanner("已保存核对页默认密级与单条微调参数。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新导入配置失败");
    } finally {
      setBusy(null);
    }
  };

  const handleRunJob = async (maxBatches?: number) => {
    if (!activeJob) return;
    setBusy("run");
    setError(null);
    try {
      if (Object.keys(itemEdits).length > 0) {
        await handleApplyJobOptions();
      }
      const next = await arsenalApi.runJob(activeJob.job_id, {
        max_batches: maxBatches,
        use_llm: useLlm,
        fallback_zero_token_on_error: true,
      });
      setActiveJob(next);
      setBanner(next.coverage_label);
      await loadRepos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "分批建档执行失败");
    } finally {
      setBusy(null);
    }
  };

  const handlePublishRepo = async (docId: string) => {
    setBusy(`pub_${docId}`);
    setError(null);
    try {
      await arsenalApi.publishRepo(docId);
      setBanner("已向量化发布该开源项目卡片，现在可在跨资产看板与群问答精准召回。");
      await loadRepos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "发布兵器库项目失败");
    } finally {
      setBusy(null);
    }
  };

  const handleUpdateFollowStatus = async (
    docId: string,
    followStatus: "#待调研" | "#已试用" | "#备选方案" | "#已淘汰",
  ) => {
    setError(null);
    try {
      await arsenalApi.updateRepo(docId, { follow_status: followStatus });
      await loadRepos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新跟进状态失败");
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FileCode2 className="h-5 w-5 text-violet-600" />
            <h1 className="text-xl font-bold text-slate-900">GitHub 开源项目兵器库（零遗漏引擎）</h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            0-Token 双层交叉计数校验、分批断点续传、重复项目增量合并（绝不覆盖既有私密批注）。
          </p>
        </div>

        {/* 显眼公开 / 私密默认切换开关 */}
        <div className="dfy-surface flex items-center gap-2 rounded-lg border border-violet-200 bg-white px-3 py-2 text-xs">
          <span className="font-semibold text-slate-700">默认入库轨道：</span>
          <button
            type="button"
            onClick={() => {
              setDefaultScope("PUBLIC_GROUP");
              if (activeJob) void handleApplyJobOptions("PUBLIC_GROUP");
            }}
            className={`rounded-md px-2.5 py-1 font-medium ${
              defaultScope === "PUBLIC_GROUP"
                ? "bg-teal-600 text-white"
                : "border border-slate-200 text-slate-600 hover:bg-slate-50"
            }`}
          >
            🌐 群公开库
          </button>
          <button
            type="button"
            onClick={() => {
              setDefaultScope("PRIVATE_OWNER");
              if (activeJob) void handleApplyJobOptions("PRIVATE_OWNER");
            }}
            className={`rounded-md px-2.5 py-1 font-medium ${
              defaultScope === "PRIVATE_OWNER"
                ? "bg-violet-600 text-white"
                : "border border-slate-200 text-slate-600 hover:bg-slate-50"
            }`}
          >
            🔒 主人私密库
          </button>
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700">
          {error}
        </div>
      )}
      {banner && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          {banner}
        </div>
      )}

      {/* Markdown 导入与 0-Token 交叉计数校验 */}
      <form
        onSubmit={handleCreateJob}
        className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold text-slate-900">一、投喂 GitHub 开源推荐 Markdown 清单</h2>
          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50">
            <Upload className="h-3.5 w-3.5" />
            <span>选择本地 .md 文件</span>
            <input type="file" accept=".md,.markdown,.txt" onChange={handleUploadMdFile} className="hidden" />
          </label>
        </div>

        <textarea
          rows={6}
          value={mdText}
          onChange={(e) => setMdText(e.target.value)}
          placeholder="粘贴开源推荐清单（兼容编号列表、标题列表、无链项目与纯链接混合写法）..."
          className="w-full rounded-lg border border-slate-300 p-3 font-mono text-xs leading-relaxed focus:border-violet-500 focus:outline-none"
        />

        <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
          <div className="flex flex-wrap items-center gap-4">
            <label className="inline-flex items-center gap-1.5 text-slate-700">
              <span>每批大小</span>
              <input
                type="number"
                min={1}
                max={20}
                value={batchSize}
                onChange={(e) => setBatchSize(Number(e.target.value) || 5)}
                className="w-16 rounded border border-slate-300 px-2 py-1 text-xs tabular-nums"
              />
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-slate-700">
              <input
                type="checkbox"
                checked={useLlm}
                onChange={(e) => setUseLlm(e.target.checked)}
              />
              <span>分批时启用经济档 AI 提炼用途/技术栈</span>
            </label>
          </div>

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy === "preview"}
              onClick={() => void handlePreview()}
              className="rounded-md border border-slate-300 bg-white px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {busy === "preview" ? "拆解计数中..." : "0-Token 交叉计数预检"}
            </button>
            <button
              type="submit"
              disabled={busy === "create"}
              className="inline-flex items-center gap-1.5 rounded-md bg-violet-600 px-4 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-50"
            >
              <Sparkles className="h-3.5 w-3.5" />
              <span>{busy === "create" ? "生成核对单..." : "创建零遗漏核对任务"}</span>
            </button>
          </div>
        </div>

        {previewRes && (
          <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-slate-900">
                结构拆解 M = {previewRes.structural_count} · 链接识别 N = {previewRes.url_count} · 预期提取 = {previewRes.expected_count}
              </span>
              <span
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                  previewRes.missing_url_count === 0
                    ? "bg-emerald-100 text-emerald-800"
                    : "bg-amber-100 text-amber-800"
                }`}
              >
                {previewRes.missing_url_count === 0
                  ? "全量链接完整"
                  : `${previewRes.missing_url_count} 条无链接项目已保留兜底`}
              </span>
            </div>
          </div>
        )}
      </form>

      {/* 二、核对页与覆盖率红绿灯 + 断点续传 */}
      {activeJob && (
        <section className="dfy-surface rounded-xl border border-violet-200 bg-white p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-bold text-slate-900">二、零遗漏核对页（Job: {activeJob.job_id}）</h2>
                <span
                  className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                    activeJob.traffic_light === "GREEN"
                      ? "bg-emerald-100 text-emerald-800"
                      : activeJob.traffic_light === "AMBER"
                        ? "bg-amber-100 text-amber-800"
                        : "bg-red-100 text-red-800"
                  }`}
                >
                  {activeJob.traffic_light === "GREEN" ? (
                    <CheckCircle2 className="h-3 w-3" />
                  ) : (
                    <AlertTriangle className="h-3 w-3" />
                  )}
                  {activeJob.coverage_label}（待处理 {activeJob.pending_count}）
                </span>
              </div>
              <p className="mt-0.5 text-xs text-slate-600">
                总预期 {activeJob.expected_count} 项 · 新建 {activeJob.created_count} · 增量合并{" "}
                {activeJob.merged_count} · 缺链接告警 {activeJob.missing_url_count} 项
              </p>
            </div>

            <div className="flex flex-wrap gap-2 text-xs">
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => void handleApplyJobOptions()}
                className="rounded-md border border-slate-300 bg-white px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
              >
                保存单条微调
              </button>
              <button
                type="button"
                disabled={busy !== null || activeJob.pending_count === 0}
                onClick={() => void handleRunJob(1)}
                className="inline-flex items-center gap-1 rounded-md border border-violet-300 bg-violet-50 px-3 py-1.5 font-medium text-violet-800 hover:bg-violet-100 disabled:opacity-50"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                <span>运行 1 批（测试续传）</span>
              </button>
              <button
                type="button"
                disabled={busy !== null || activeJob.pending_count === 0}
                onClick={() => void handleRunJob()}
                className="inline-flex items-center gap-1 rounded-md bg-violet-600 px-3 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                <span>{busy === "run" ? "分批建档中..." : "全量完成建档"}</span>
              </button>
            </div>
          </div>

          <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100">
            <div
              className="h-full bg-emerald-500 transition-all"
              style={{ width: `${activeJob.progress_pct}%` }}
            />
          </div>

          <div className="space-y-2 max-h-96 overflow-y-auto pr-1">
            {activeJob.items.map((item) => {
              const edit = itemEdits[item.index] || {};
              const effScope = edit.visibility_scope || item.visibility_scope || activeJob.default_visibility_scope;
              return (
                <div
                  key={item.index}
                  className={`rounded-lg border p-3 text-xs ${
                    item.needs_url_attention && !(edit.repo_url ?? item.repo_url)
                      ? "border-amber-300 bg-amber-50/60"
                      : "border-slate-200 bg-slate-50/50"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[11px] text-slate-500">
                        #{item.index + 1} (第 {item.source_line} 行)
                      </span>
                      <span className="font-semibold text-slate-900">{item.repo_name}</span>
                      <ScopeBadge scope={effScope} compact />
                      {item.status === "DONE" && (
                        <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800">
                          {item.action_taken || "已建档"}
                        </span>
                      )}
                    </div>
                    <select
                      value={effScope}
                      onChange={(e) =>
                        setItemEdits((prev) => ({
                          ...prev,
                          [item.index]: {
                            ...prev[item.index],
                            visibility_scope: e.target.value as VisibilityScope,
                          },
                        }))
                      }
                      className="rounded border border-slate-300 px-2 py-0.5 text-[11px]"
                    >
                      <option value="PRIVATE_OWNER">私密归档</option>
                      <option value="PUBLIC_GROUP">公开共享</option>
                    </select>
                  </div>

                  <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-2">
                    <input
                      type="text"
                      value={edit.repo_url ?? item.repo_url}
                      onChange={(e) =>
                        setItemEdits((prev) => ({
                          ...prev,
                          [item.index]: { ...prev[item.index], repo_url: e.target.value },
                        }))
                      }
                      placeholder="补录 GitHub / 官网链接（无链则按无链项目归档）"
                      className="rounded border border-slate-300 px-2.5 py-1 font-mono text-[11px]"
                    />
                    <input
                      type="text"
                      value={edit.private_note_md ?? item.private_note_md ?? ""}
                      onChange={(e) =>
                        setItemEdits((prev) => ({
                          ...prev,
                          [item.index]: { ...prev[item.index], private_note_md: e.target.value },
                        }))
                      }
                      placeholder="同源私密批注（增量合并绝不覆盖既有批注）"
                      className="rounded border border-slate-300 px-2.5 py-1 text-[11px]"
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* 三、开源项目兵器库对比矩阵 */}
      <section className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-sm font-bold text-slate-900">三、开源项目兵器库台账与跟进矩阵（{repos.length}）</h2>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <select
              value={filterScope}
              onChange={(e) => setFilterScope(e.target.value as VisibilityScope | "")}
              className="rounded border border-slate-300 px-2.5 py-1"
            >
              <option value="">全部双轨</option>
              <option value="PUBLIC_GROUP">公开轨</option>
              <option value="PRIVATE_OWNER">私密轨</option>
            </select>
            <select
              value={filterStatus}
              onChange={(e) => setFilterStatus(e.target.value)}
              className="rounded border border-slate-300 px-2.5 py-1"
            >
              <option value="">全部跟进状态</option>
              <option value="#待调研">#待调研</option>
              <option value="#已试用">#已试用</option>
              <option value="#备选方案">#备选方案</option>
              <option value="#已淘汰">#已淘汰</option>
            </select>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-2 h-3.5 w-3.5 text-slate-400" />
              <input
                type="text"
                value={filterQ}
                onChange={(e) => setFilterQ(e.target.value)}
                placeholder="搜项目名/用途..."
                className="rounded border border-slate-300 py-1 pl-7 pr-2.5"
              />
            </div>
          </div>
        </div>

        {repos.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-300 p-8 text-center text-xs text-slate-500">
            暂未收录开源项目条目，请在上方粘贴或上传 `.md` 推荐清单一键建档。
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {repos.map((repo) => (
              <article
                key={repo.doc_id}
                className="dfy-surface-subtle flex flex-col justify-between rounded-lg border border-slate-200 bg-slate-50/70 p-4 text-xs"
              >
                <div>
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <GitBranch className="h-3.5 w-3.5 shrink-0 text-violet-600" />
                        <h3 className="dfy-wrap-safe text-sm font-bold text-slate-900">
                          {repo.repo_name}
                        </h3>
                        <ScopeBadge scope={repo.visibility_scope} compact />
                      </div>
                      {repo.repo_url && (
                        <a
                          href={repo.repo_url}
                          target="_blank"
                          rel="noreferrer"
                          className="dfy-wrap-safe mt-1 inline-flex items-center gap-1 font-mono text-[11px] text-violet-700 hover:underline"
                        >
                          <span>{repo.repo_url}</span>
                          <ExternalLink className="h-3 w-3 shrink-0" />
                        </a>
                      )}
                    </div>

                    <select
                      value={repo.follow_status}
                      onChange={(e) =>
                        void handleUpdateFollowStatus(
                          repo.doc_id,
                          e.target.value as "#待调研" | "#已试用" | "#备选方案" | "#已淘汰",
                        )
                      }
                      className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] font-medium"
                    >
                      <option value="#待调研">#待调研</option>
                      <option value="#已试用">#已试用</option>
                      <option value="#备选方案">#备选方案</option>
                      <option value="#已淘汰">#已淘汰</option>
                    </select>
                  </div>

                  <p className="dfy-wrap-safe mt-2 leading-relaxed text-slate-700">
                    {repo.core_purpose || "待完善核心用途"}
                  </p>

                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {repo.tech_stack.map((t) => (
                      <span
                        key={t}
                        className="rounded bg-white px-2 py-0.5 font-mono text-[10px] text-slate-700 ring-1 ring-slate-200"
                      >
                        {t}
                      </span>
                    ))}
                    <span className="rounded bg-violet-100 px-2 py-0.5 text-[10px] font-semibold text-violet-800">
                      价值:{repo.value_rating}
                    </span>
                  </div>
                </div>

                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-2.5">
                  <span className="font-mono text-[10px] text-slate-500">
                    状态: {repo.status} · 来源 {repo.source_refs.length} 处
                  </span>
                  <div className="flex items-center gap-2">
                    <Link
                      to={`/kb/edit/${repo.doc_id}`}
                      className="rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                    >
                      详情与脉络
                    </Link>
                    {repo.status !== "PUBLISHED" && (
                      <button
                        type="button"
                        disabled={busy === `pub_${repo.doc_id}`}
                        onClick={() => void handlePublishRepo(repo.doc_id)}
                        className="rounded bg-violet-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-violet-700 disabled:opacity-50"
                      >
                        {busy === `pub_${repo.doc_id}` ? "入库中..." : "向量化发布"}
                      </button>
                    )}
                  </div>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
