import {
  ArrowLeft,
  ArrowRight,
  Ban,
  CheckCircle2,
  Copy,
  ImagePlus,
  Layers,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { fetchProtectedBlob } from "../api/client";
import {
  type QZoneFreedomMode,
  type QZoneMaterialItem,
  type QZoneMaterialsResponse,
  type QZonePostItem,
  type QZoneSettingsResponse,
  type QZoneVisibilityMode,
  qzoneApi,
} from "../api/qzone";

const FREEDOM_OPTIONS: Array<{
  mode: QZoneFreedomMode;
  title: string;
  desc: string;
  badge: string;
}> = [
  {
    mode: "DISABLED",
    title: "禁止发布 (DISABLED)",
    desc: "全面锁定 QQ 空间发说说指令（后台与私聊一律拦截防误发）。",
    badge: "完全停用",
  },
  {
    mode: "CONFIRM_REQUIRED",
    title: "二次确认制 (CONFIRM_REQUIRED)",
    desc: "私聊指令或 AI 润色后生成图文预览 + #Qxx 确认码，你回复 /确认 #Qxx 后才发。",
    badge: "安全推荐",
  },
  {
    mode: "OWNER_DIRECT_ALLOWED",
    title: "主人指令直发 (OWNER_DIRECT)",
    desc: "允许主人私聊带「直发」或在后台勾选直发免确认发出（仍受每日条数/冷却/隐私防泄护栏限制）。",
    badge: "高自由度",
  },
];

function QZoneThumb({ postId, filename }: { postId: string; filename: string }) {
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    let objUrl = "";
    void fetchProtectedBlob(
      `/api/v1/qzone/posts/${encodeURIComponent(postId)}/media/${encodeURIComponent(filename)}`,
      { signal: controller.signal },
    )
      .then(({ blob }) => {
        if (!active) return;
        objUrl = URL.createObjectURL(blob);
        setSrc(objUrl);
      })
      .catch(() => {});

    return () => {
      active = false;
      controller.abort();
      if (objUrl) URL.revokeObjectURL(objUrl);
    };
  }, [postId, filename]);

  if (!src) {
    return (
      <div className="flex h-16 w-16 items-center justify-center rounded border border-slate-200 bg-slate-100 text-[10px] text-slate-400">
        加载中
      </div>
    );
  }
  return (
    <img
      src={src}
      alt={filename}
      className="h-16 w-16 rounded border border-slate-200 object-cover"
    />
  );
}

export function QZonePage() {
  const [settings, setSettings] = useState<QZoneSettingsResponse | null>(null);
  const [posts, setPosts] = useState<QZonePostItem[]>([]);
  const [busy, setBusy] = useState(false);

  // 权限与自由度控制态
  const [freedomMode, setFreedomMode] = useState<QZoneFreedomMode>("CONFIRM_REQUIRED");
  const [defaultVisibility, setDefaultVisibility] = useState<QZoneVisibilityMode>("SELF_ONLY");
  const [allowAiRewrite, setAllowAiRewrite] = useState(true);
  const [dailyLimit, setDailyLimit] = useState(3);
  const [minIntervalMin, setMinIntervalMin] = useState(10);
  const [tonePrompt, setTonePrompt] = useState("");

  // 图文合成器状态
  const [contentText, setContentText] = useState("");
  const [useAiRewrite, setUseAiRewrite] = useState(false);
  const [postVisibility, setPostVisibility] = useState<QZoneVisibilityMode>("SELF_ONLY");
  const [publishImmediately, setPublishImmediately] = useState(false);
  const [selectedFiles, setSelectedFiles] = useState<Array<{ file: File; previewUrl: string }>>([]);
  const [materials, setMaterials] = useState<QZoneMaterialsResponse | null>(null);
  const [materialTab, setMaterialTab] = useState<keyof QZoneMaterialsResponse>("insight_cards");
  const [selectedMaterialIds, setSelectedMaterialIds] = useState<string[]>([]);
  const [hasPrivateMaterialRisk, setHasPrivateMaterialRisk] = useState(false);
  const [confirmPrivateMaterial, setConfirmPrivateMaterial] = useState(false);

  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [sRes, pRes, mRes] = await Promise.all([
        qzoneApi.getSettings(),
        qzoneApi.listPosts(),
        qzoneApi.listMaterials().catch(() => null),
      ]);
      setSettings(sRes);
      setFreedomMode(sRes.freedom_mode);
      setDefaultVisibility(sRes.default_visibility);
      setPostVisibility(sRes.default_visibility);
      setAllowAiRewrite(sRes.allow_ai_rewrite);
      setDailyLimit(sRes.daily_post_limit);
      setMinIntervalMin(sRes.min_interval_minutes);
      setTonePrompt(sRes.default_tone_prompt);
      setPosts(pRes.items);
      if (mRes) setMaterials(mRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 QQ 空间控制台失败");
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    return () => {
      for (const item of selectedFiles) {
        URL.revokeObjectURL(item.previewUrl);
      }
    };
  }, [selectedFiles]);

  const handleSaveSettings = async (overrideFreedom?: QZoneFreedomMode) => {
    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      const res = await qzoneApi.updateSettings({
        freedom_mode: overrideFreedom ?? freedomMode,
        default_visibility: defaultVisibility,
        allow_ai_rewrite: allowAiRewrite,
        daily_post_limit: dailyLimit,
        min_interval_minutes: minIntervalMin,
        default_tone_prompt: tonePrompt,
      });
      setSettings(res);
      setFreedomMode(res.freedom_mode);
      setPostVisibility(res.default_visibility);
      setBanner("QQ 空间发布权限与自由度设置已保存并实时生效");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存权限设置失败");
    } finally {
      setBusy(false);
    }
  };

  const handleAddFiles = (fileList: FileList | null) => {
    if (!fileList) return;
    const incoming = Array.from(fileList).slice(0, Math.max(0, 9 - selectedFiles.length));
    const wrapped = incoming.map((file) => ({
      file,
      previewUrl: URL.createObjectURL(file),
    }));
    setSelectedFiles((prev) => [...prev, ...wrapped].slice(0, 9));
  };

  const handleRemoveFile = (idx: number) => {
    setSelectedFiles((prev) => {
      const target = prev[idx];
      if (target) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((_, i) => i !== idx);
    });
  };

  const handleMoveFile = (idx: number, dir: -1 | 1) => {
    setSelectedFiles((prev) => {
      const nextIdx = idx + dir;
      if (nextIdx < 0 || nextIdx >= prev.length) return prev;
      const copy = [...prev];
      const [picked] = copy.splice(idx, 1);
      copy.splice(nextIdx, 0, picked);
      return copy;
    });
  };

  const handlePickMaterial = (item: QZoneMaterialItem) => {
    setSelectedMaterialIds((prev) => (prev.includes(item.id) ? prev : [...prev, item.id]));
    if (item.private_risk_warning) {
      setHasPrivateMaterialRisk(true);
    }
    const snippet = `【${item.title}】${item.excerpt.slice(0, 120)}`;
    setContentText((prev) => (prev.trim() ? `${prev.trim()}\n${snippet}` : snippet));
    setBanner(`已从多源选材填入「${item.title}」`);
  };

  const handleCreatePost = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      const res = await qzoneApi.createPost({
        contentText,
        useAiRewrite,
        visibilityMode: postVisibility,
        publishImmediately,
        images: selectedFiles.map((s) => s.file),
        materialDocIds: selectedMaterialIds,
        confirmPrivateMaterial,
      });
      setContentText("");
      setSelectedMaterialIds([]);
      setHasPrivateMaterialRisk(false);
      setConfirmPrivateMaterial(false);
      for (const item of selectedFiles) URL.revokeObjectURL(item.previewUrl);
      setSelectedFiles([]);
      if (res.status === "PUBLISHED") {
        setBanner(`说说已成功发送至 QQ 空间（TID: ${res.qzone_tid}）！`);
      } else if (res.status === "FALLBACK_MANUAL") {
        setError(res.error_message || "自动发送受阻，已保存至下方人工兜底列表。");
      } else {
        setBanner(
          res.auto_downgrade_reason
            ? `${res.auto_downgrade_reason}（预览确认码：${res.confirm_code}）`
            : `已生成图文预览工单 ${res.confirm_code}，请核对后点击确认发送或私聊 /确认 ${res.confirm_code}`,
        );
      }
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建说说失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">QQ 空间图文说说助手</h1>
          <p className="mt-0.5 text-xs text-slate-500">
            通过主人 QQ 私聊指令或本控制台发送文字 + 最多 9 张配图说说；严格过出口隐私脱敏，遇风控自动转人工兜底。
          </p>
        </div>
        {settings && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              className={`rounded-full border px-2.5 py-1 font-medium ${
                settings.onebot_connected
                  ? "border-green-200 bg-green-50 text-green-700"
                  : "border-amber-200 bg-amber-50 text-amber-800"
              }`}
            >
              {settings.onebot_connected ? "NapCat 已连接（可取空间 Cookie）" : "NapCat 待连（可先存草稿）"}
            </span>
            <span className="rounded-full border border-slate-200 bg-white px-2.5 py-1 font-mono text-slate-700">
              今日已发 {settings.today_published_count} / {settings.daily_post_limit}
            </span>
          </div>
        )}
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

      {/* 1. 权限与自由度控制面板 */}
      <section className="rounded-lg border border-slate-200 bg-white p-5 space-y-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
            <ShieldCheck className="h-4 w-4 text-blue-700" />
            <span>后台发送权限与自由度控制</span>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleSaveSettings()}
            className="rounded-md bg-blue-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:opacity-50"
          >
            保存权限策略
          </button>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {FREEDOM_OPTIONS.map((opt) => {
            const active = freedomMode === opt.mode;
            return (
              <button
                key={opt.mode}
                type="button"
                onClick={() => setFreedomMode(opt.mode)}
                className={`rounded-lg border p-3 text-left transition-colors ${
                  active
                    ? "border-blue-600 bg-blue-50/70 text-blue-950"
                    : "border-slate-200 bg-slate-50/50 text-slate-700 hover:bg-slate-50"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold">{opt.title}</span>
                  <span className="rounded bg-white px-1.5 py-0.5 text-[10px] font-medium text-slate-600 border border-slate-200">
                    {opt.badge}
                  </span>
                </div>
                <p className="mt-1.5 text-[11px] leading-relaxed text-slate-600">{opt.desc}</p>
              </button>
            );
          })}
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4 text-xs">
          <label>
            <span className="block font-medium text-slate-700">默认可见范围</span>
            <select
              value={defaultVisibility}
              onChange={(e) => setDefaultVisibility(e.target.value as QZoneVisibilityMode)}
              className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5"
            >
              <option value="SELF_ONLY">仅自己可见（安全测试推荐）</option>
              <option value="FRIENDS_ALL">全部 QQ 好友可见</option>
            </select>
          </label>
          <label>
            <span className="block font-medium text-slate-700">每日自动直发限额 (条)</span>
            <input
              type="number"
              min={1}
              max={20}
              value={dailyLimit}
              onChange={(e) => setDailyLimit(Number(e.target.value))}
              className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
            />
          </label>
          <label>
            <span className="block font-medium text-slate-700">最短发表冷却间隔 (分钟)</span>
            <input
              type="number"
              min={0}
              max={1440}
              value={minIntervalMin}
              onChange={(e) => setMinIntervalMin(Number(e.target.value))}
              className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
            />
          </label>
          <label className="flex items-center gap-2 pt-5">
            <input
              type="checkbox"
              checked={allowAiRewrite}
              onChange={(e) => setAllowAiRewrite(e.target.checked)}
            />
            <span className="font-medium text-slate-700">允许 AI 代写 / 润色配文</span>
          </label>
        </div>

        <label className="block text-xs">
          <span className="font-medium text-slate-700">AI 说说默认口吻约束（Prompt）</span>
          <input
            type="text"
            value={tonePrompt}
            onChange={(e) => setTonePrompt(e.target.value)}
            className="mt-1 w-full rounded border border-slate-300 px-3 py-1.5 text-xs"
          />
        </label>
      </section>

      {/* 2. 图文说说合成与私聊指令速查 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <form
          onSubmit={handleCreatePost}
          className="lg:col-span-8 rounded-lg border border-slate-200 bg-white p-5 space-y-3 text-xs"
        >
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">新建图文组合说说</h2>
            <div className="flex items-center gap-3">
              <label className="inline-flex items-center gap-1.5 text-slate-700">
                <input
                  type="checkbox"
                  disabled={!allowAiRewrite}
                  checked={useAiRewrite && allowAiRewrite}
                  onChange={(e) => setUseAiRewrite(e.target.checked)}
                />
                <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
                <span>让 AI 按要求润色成文</span>
              </label>
              <select
                aria-label="本次说说可见范围"
                value={postVisibility}
                onChange={(e) => setPostVisibility(e.target.value as QZoneVisibilityMode)}
                className="rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="SELF_ONLY">仅自己可见</option>
                <option value="FRIENDS_ALL">好友可见</option>
              </select>
            </div>
          </div>

          <textarea
            rows={4}
            placeholder={
              useAiRewrite
                ? "输入需求描述即可（例如：帮我配图发一条周末调试系统成功的轻松说说）"
                : "输入你要发表的说说正文（支持与下方上传图片组合发出；不勾选 AI 润色时 0-Token 原样发出）"
            }
            value={contentText}
            onChange={(e) => setContentText(e.target.value)}
            className="w-full rounded border border-slate-300 p-3 text-sm leading-relaxed"
          />

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <label className="inline-flex cursor-pointer items-center gap-1.5 rounded border border-slate-300 bg-slate-50 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-100">
                <ImagePlus className="h-3.5 w-3.5" />
                <span>添加配图（{selectedFiles.length}/9 张）</span>
                <input
                  type="file"
                  accept="image/*"
                  multiple
                  className="hidden"
                  onChange={(e) => {
                    handleAddFiles(e.target.files);
                    e.target.value = "";
                  }}
                />
              </label>

              {freedomMode === "OWNER_DIRECT_ALLOWED" && (
                <label className="inline-flex items-center gap-1.5 font-medium text-blue-800">
                  <input
                    type="checkbox"
                    checked={publishImmediately}
                    onChange={(e) => setPublishImmediately(e.target.checked)}
                  />
                  <Zap className="h-3.5 w-3.5" />
                  <span>直接发布（不经 #Qxx 二次确认）</span>
                </label>
              )}
            </div>

            {selectedFiles.length > 0 && (
              <div className="space-y-1.5">
                <div className="text-[11px] font-medium text-amber-800">
                  请逐张核对以下配图：严禁上传含聊天隐私/后台密钥或未打码群友头像的本地截图！
                </div>
                <div className="flex flex-wrap gap-2">
                  {selectedFiles.map((item, idx) => (
                    <div key={`${item.file.name}-${idx}`} className="relative rounded border border-slate-200 bg-slate-50 p-1">
                      <img
                        src={item.previewUrl}
                        alt={item.file.name}
                        className="h-20 w-20 rounded object-cover"
                      />
                      <div className="mt-1 flex items-center justify-between gap-1 text-[10px] text-slate-600">
                        <button
                          type="button"
                          disabled={idx === 0}
                          onClick={() => handleMoveFile(idx, -1)}
                          title="左移排序"
                          className="rounded border border-slate-200 bg-white px-1 disabled:opacity-30"
                        >
                          <ArrowLeft className="h-2.5 w-2.5" />
                        </button>
                        <span className="font-mono">{(item.file.size / 1024).toFixed(0)}K</span>
                        <button
                          type="button"
                          disabled={idx === selectedFiles.length - 1}
                          onClick={() => handleMoveFile(idx, 1)}
                          title="右移排序"
                          className="rounded border border-slate-200 bg-white px-1 disabled:opacity-30"
                        >
                          <ArrowRight className="h-2.5 w-2.5" />
                        </button>
                      </div>
                      <button
                        type="button"
                        aria-label={`移除图片 ${item.file.name}`}
                        onClick={() => handleRemoveFile(idx)}
                        className="absolute -right-1.5 -top-1.5 rounded-full bg-slate-900 p-0.5 text-white hover:bg-red-600"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {hasPrivateMaterialRisk && (
              <div className="rounded-md border border-rose-300 bg-rose-50 p-3 text-xs text-rose-800 space-y-1.5">
                <div className="flex items-center gap-1.5 font-semibold">
                  <ShieldAlert className="h-4 w-4 text-rose-600" />
                  <span>高危防误发红字提示：你选用了含 PRIVATE_OWNER 私密来源/批注的素材！</span>
                </div>
                <label className="inline-flex items-center gap-2 font-medium text-rose-900">
                  <input
                    type="checkbox"
                    checked={confirmPrivateMaterial}
                    onChange={(e) => setConfirmPrivateMaterial(e.target.checked)}
                  />
                  <span>我已手工复核脱敏正文与配图，确认不含私密截图/报价并允许继续拟稿</span>
                </label>
              </div>
            )}

            {/* 多源一键选材面板 */}
            {materials && (
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 font-semibold text-slate-800">
                    <Layers className="h-3.5 w-3.5 text-violet-600" />
                    <span>多源一键选材</span>
                  </div>
                  <div className="flex flex-wrap gap-1 text-[11px]">
                    {(
                      [
                        { k: "insight_cards", label: "灵感卡" },
                        { k: "github_repos", label: "开源兵器库" },
                        { k: "ai_biz_cases", label: "A/B商业情报" },
                        { k: "group_essences", label: "群精华" },
                      ] as const
                    ).map((t) => (
                      <button
                        key={t.k}
                        type="button"
                        onClick={() => setMaterialTab(t.k)}
                        className={`rounded px-2 py-0.5 font-medium ${
                          materialTab === t.k
                            ? "bg-violet-700 text-white"
                            : "bg-white text-slate-600 border border-slate-200"
                        }`}
                      >
                        {t.label} ({materials[t.k].length})
                      </button>
                    ))}
                  </div>
                </div>
                <div className="max-h-36 space-y-1.5 overflow-y-auto">
                  {materials[materialTab].length === 0 ? (
                    <div className="py-2 text-center text-[11px] text-slate-400">当前分类暂无可用已发布素材</div>
                  ) : (
                    materials[materialTab].map((m) => (
                      <div
                        key={m.id}
                        className="flex items-center justify-between gap-2 rounded border border-slate-200 bg-white px-2.5 py-1.5"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-medium text-slate-900">
                            {m.title}
                            {m.private_risk_warning && (
                              <span className="ml-1.5 rounded bg-rose-100 px-1 py-0.5 text-[10px] text-rose-700">
                                私密轨道来源
                              </span>
                            )}
                          </div>
                          <div className="truncate text-[10px] text-slate-500">{m.excerpt}</div>
                        </div>
                        <button
                          type="button"
                          onClick={() => handlePickMaterial(m)}
                          className="shrink-0 rounded border border-violet-200 bg-violet-50 px-2 py-1 text-[11px] font-medium text-violet-800 hover:bg-violet-100"
                        >
                          填入正文
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}
          </div>

          <div className="flex justify-end border-t border-slate-100 pt-3">
            <button
              type="submit"
              disabled={busy || freedomMode === "DISABLED"}
              className="inline-flex items-center gap-1.5 rounded-md bg-blue-700 px-4 py-2 font-medium text-white hover:bg-blue-800 disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Send className="h-3.5 w-3.5" />
              <span>
                {publishImmediately && freedomMode === "OWNER_DIRECT_ALLOWED"
                  ? "立即直发空间说说"
                  : "生成预览确认工单 (#Qxx)"}
              </span>
            </button>
          </div>
        </form>

        <aside className="lg:col-span-4 rounded-lg border border-slate-200 bg-slate-50/70 p-4 space-y-2.5 text-xs text-slate-700">
          <div className="font-semibold text-slate-900">QQ 私聊指令速查（仅限主人大号）</div>
          <div className="space-y-1.5 leading-relaxed">
            <div className="rounded border border-slate-200 bg-white p-2">
              <div className="font-mono text-[11px] font-semibold text-blue-800">
                /发说说 今天天气不错 + [附带图片]
              </div>
              <div className="text-[11px] text-slate-500">原样图文合成，生成 5 分钟 #Q01 预览确认单。</div>
            </div>
            <div className="rounded border border-slate-200 bg-white p-2">
              <div className="font-mono text-[11px] font-semibold text-indigo-800">
                /发说说 AI润色 仅自己 总结今天项目进展 + [图片]
              </div>
              <div className="text-[11px] text-slate-500">让 AI 润色后先发预览给你看，且仅自己可见安全试跑。</div>
            </div>
            <div className="rounded border border-slate-200 bg-white p-2">
              <div className="font-mono text-[11px] font-semibold text-emerald-800">
                /发说说 直发 早安打卡 + [图片]
              </div>
              <div className="text-[11px] text-slate-500">开启「主人指令直发」权限且未超每日上限时直接发出。</div>
            </div>
            <div className="rounded border border-slate-200 bg-white p-2 font-mono text-[11px]">
              确认发布：<span className="font-semibold text-slate-900">/确认 #Q01</span>
              <br />
              放弃作废：<span className="font-semibold text-slate-900">/取消 #Q01</span>
            </div>
          </div>
        </aside>
      </div>

      {/* 3. 说说发布台账 */}
      <section className="rounded-lg border border-slate-200 bg-white">
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
          <h2 className="text-sm font-semibold text-slate-900">说说发布台账（共 {posts.length} 条）</h2>
          <button
            type="button"
            onClick={() => void loadAll()}
            className="inline-flex items-center gap-1 rounded border border-slate-300 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3 w-3" />
            刷新
          </button>
        </div>

        {posts.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">
            暂无 QQ 空间说说记录；可先设成「仅自己可见」测试一条图文说说。
          </div>
        ) : (
          <div className="divide-y divide-slate-200">
            {posts.map((post) => (
              <div key={post.id} className="p-4 space-y-2.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded bg-slate-100 px-2 py-0.5 font-mono font-semibold text-slate-800">
                      {post.confirm_code}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 font-medium ${
                        post.status === "PUBLISHED"
                          ? "bg-emerald-50 text-emerald-700"
                          : post.status === "PENDING_CONFIRM"
                            ? "bg-blue-50 text-blue-700"
                            : post.status === "FALLBACK_MANUAL"
                              ? "bg-amber-50 text-amber-800"
                              : "bg-slate-100 text-slate-600"
                      }`}
                    >
                      {post.status}
                    </span>
                    <span className="rounded border border-slate-200 px-1.5 py-0.5 text-[11px] text-slate-600">
                      {post.visibility_mode === "SELF_ONLY" ? "仅自己可见" : "全部好友可见"}
                    </span>
                    <span className="text-[11px] text-slate-400">
                      来源：{post.source_channel} · {post.created_at}
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {post.status === "PENDING_CONFIRM" && (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={async () => {
                            setBusy(true);
                            setError(null);
                            try {
                              await qzoneApi.confirmPost(post.id);
                              await loadAll();
                            } catch (err) {
                              setError(err instanceof Error ? err.message : "发送失败");
                            } finally {
                              setBusy(false);
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-white hover:bg-emerald-700"
                        >
                          <CheckCircle2 className="h-3 w-3" />
                          确认发送
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={async () => {
                            setBusy(true);
                            try {
                              await qzoneApi.cancelPost(post.id);
                              await loadAll();
                            } finally {
                              setBusy(false);
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded border border-slate-300 px-2 py-1 text-slate-700 hover:bg-slate-50"
                        >
                          <Ban className="h-3 w-3" />
                          取消
                        </button>
                      </>
                    )}
                    {post.status === "FALLBACK_MANUAL" && (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={async () => {
                            setBusy(true);
                            try {
                              await qzoneApi.retryPost(post.id);
                              await loadAll();
                            } catch (err) {
                              setError(err instanceof Error ? err.message : "重试失败");
                            } finally {
                              setBusy(false);
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded bg-blue-700 px-2.5 py-1 text-white hover:bg-blue-800"
                        >
                          <RefreshCw className="h-3 w-3" />
                          重试发送
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            void navigator.clipboard?.writeText(post.content_text);
                            setBanner(`已复制 ${post.confirm_code} 文案到剪贴板`);
                          }}
                          className="inline-flex items-center gap-1 rounded border border-slate-300 px-2 py-1 text-slate-700 hover:bg-slate-50"
                        >
                          <Copy className="h-3 w-3" />
                          复制文案
                        </button>
                      </>
                    )}
                    <button
                      type="button"
                      aria-label={`删除说说记录 ${post.confirm_code}`}
                      onClick={async () => {
                        await qzoneApi.deletePost(post.id);
                        await loadAll();
                      }}
                      className="rounded border border-slate-200 p-1 text-slate-500 hover:border-red-200 hover:bg-red-50 hover:text-red-700"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                <div className="whitespace-pre-wrap rounded bg-slate-50 p-2.5 text-sm text-slate-800">
                  {post.content_text || "（无文字正文）"}
                </div>

                {post.media_filenames.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {post.media_filenames.map((fname) => (
                      <QZoneThumb key={fname} postId={post.id} filename={fname} />
                    ))}
                  </div>
                )}

                {post.error_message && (
                  <div className="text-[11px] text-amber-800">兜底原因：{post.error_message}</div>
                )}
                {post.qzone_tid && (
                  <div className="font-mono text-[11px] text-emerald-700">
                    QQ 空间 TID：{post.qzone_tid} · 发布时间：{post.published_at}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
