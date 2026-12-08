import {
  Activity,
  Download,
  HardDriveDownload,
  Pencil,
  Plus,
  ShieldAlert,
  Trash2,
  Zap,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { fetchProtectedBlob } from "../api/client";
import {
  type FinOpsLogItem,
  type FinOpsSummaryResponse,
  type ModelProviderItem,
  type ProviderTestResult,
  finopsApi,
} from "../api/finops";
import { type BackupEntry, systemApi } from "../api/system";
import { TeachingPopover } from "../components/TeachingPopover";

const OLLAMA_PRESETS = [
  {
    label: "Ollama 经济对话 (qwen2.5:7b)",
    provider_code: "ollama_qwen25_7b",
    display_name: "本地 Ollama Qwen2.5-7B",
    tier: "ECONOMY_FREE",
    base_url: "http://host.docker.internal:11434/v1",
    model_name: "qwen2.5:7b",
    api_key_env_var: "OLLAMA_API_KEY",
    priority: 5,
    note: "宿主机本地零成本运行；设 priority=5 可优先于云端免费模型",
  },
  {
    label: "Ollama 高智商推理 (deepseek-r1:8b)",
    provider_code: "ollama_ds_r1_8b",
    display_name: "本地 Ollama DeepSeek-R1-8B",
    tier: "HIGH_IQ_ON_DEMAND",
    base_url: "http://host.docker.internal:11434/v1",
    model_name: "deepseek-r1:8b",
    api_key_env_var: "OLLAMA_API_KEY",
    priority: 30,
    note: "默认 priority=30 作为云端 DeepSeek 备用（改 <10 则优先本地）",
  },
  {
    label: "Ollama 1024维向量 (bge-m3)",
    provider_code: "ollama_bge_m3",
    display_name: "本地 Ollama BGE-M3 向量",
    tier: "EMBEDDING",
    base_url: "http://host.docker.internal:11434/v1",
    model_name: "bge-m3",
    api_key_env_var: "OLLAMA_API_KEY",
    priority: 5,
    note: "与默认 BAAI/bge-m3 同为 1024 维，请确认先执行 ollama pull bge-m3",
  },
];

export function FinOpsPage() {
  const [summary, setSummary] = useState<FinOpsSummaryResponse | null>(null);
  const [providers, setProviders] = useState<ModelProviderItem[]>([]);
  const [logs, setLogs] = useState<FinOpsLogItem[]>([]);
  const [backups, setBackups] = useState<BackupEntry[]>([]);

  const [extraCny, setExtraCny] = useState(2.0);
  const [extraTokens, setExtraTokens] = useState(100000);
  const [defAmount, setDefAmount] = useState(1.0);
  const [defTokens, setDefTokens] = useState(500000);
  const [perCallCap, setPerCallCap] = useState(32000);

  const [busy, setBusy] = useState(false);
  const [showAddProvider, setShowAddProvider] = useState(false);
  const [newCode, setNewCode] = useState("ollama_qwen25_7b");
  const [newName, setNewName] = useState("本地 Ollama Qwen2.5-7B");
  const [newTier, setNewTier] = useState("ECONOMY_FREE");
  const [newBaseUrl, setNewBaseUrl] = useState("http://host.docker.internal:11434/v1");
  const [newModelName, setNewModelName] = useState("qwen2.5:7b");
  const [newEnvVar, setNewEnvVar] = useState("OLLAMA_API_KEY");
  const [newPriority, setNewPriority] = useState(5);
  const [newNote, setNewNote] = useState("");
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<ProviderTestResult | null>(null);
  const [editingProviderId, setEditingProviderId] = useState<string | null>(null);
  const [editModelName, setEditModelName] = useState("");
  const [editBaseUrl, setEditBaseUrl] = useState("");
  const [editPriority, setEditPriority] = useState(10);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [sRes, pRes, lRes, bRes] = await Promise.all([
        finopsApi.summary(30),
        finopsApi.providers(),
        finopsApi.logs(30),
        systemApi.listBackups(),
      ]);
      setSummary(sRes);
      setDefAmount(sRes.today_budget.default_amount_limit_cny);
      setDefTokens(sRes.today_budget.default_token_limit);
      setPerCallCap(sRes.today_budget.per_call_token_cap);
      setProviders(pRes.providers);
      setLogs(lRes.items);
      setBackups(bRes.backups);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 FinOps 控制台失败");
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleTopUp = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await finopsApi.topUp(extraCny, extraTokens);
      setBanner("已追加今日临时额度（次日 UTC+8 00:00 自动失效）");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "追加预算失败");
    } finally {
      setBusy(false);
    }
  };

  const handleUpdateDefaults = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await finopsApi.updateDefaults({
        default_amount_limit_cny: defAmount,
        default_token_limit: defTokens,
        per_call_token_cap: perCallCap,
      });
      setBanner("默认三道保险丝阈值已更新");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新默认阈值失败");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleProvider = async (p: ModelProviderItem) => {
    if (p.is_enabled) {
      const enabledInTier = providers.filter((x) => x.tier === p.tier && x.is_enabled).length;
      if (
        enabledInTier <= 1 &&
        !window.confirm(`关闭后，层级「${p.tier}」将没有可用模型，可能导致相关 AI 能力降级失败。确定关闭吗？`)
      ) {
        return;
      }
    }
    try {
      await finopsApi.updateProvider(p.id, { is_enabled: !p.is_enabled });
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "修改模型状态失败");
    }
  };

  const handleCreateProvider = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      const created = await finopsApi.createProvider({
        provider_code: newCode.trim(),
        display_name: newName.trim(),
        tier: newTier,
        base_url: newBaseUrl.trim(),
        model_name: newModelName.trim(),
        api_key_env_var: newEnvVar.trim(),
        input_price_per_1m_cny: 0,
        output_price_per_1m_cny: 0,
        free_quota_note: newNote.trim(),
        is_enabled: true,
        priority: newPriority,
      });
      setBanner(`已添加模型线路「${created.display_name}」（${created.model_name}），可点击右侧「测连通」验证。`);
      setShowAddProvider(false);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "新增模型线路失败");
    } finally {
      setBusy(false);
    }
  };

  const handleTestProvider = async (p: ModelProviderItem) => {
    setTestingId(p.id);
    setError(null);
    try {
      const res = await finopsApi.testProvider(p.id);
      setTestResult(res);
      if (res.ok && res.configured_model_found) {
        setBanner(`「${p.display_name}」连通成功（${res.latency_ms} ms），目标模型 ${p.model_name} 已就绪！`);
      } else if (!res.ok) {
        setError(res.error || "模型接口连通测试失败");
      } else {
        setError(res.error || `未找到模型 ${p.model_name}`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "模型连通测试请求失败");
    } finally {
      setTestingId(null);
    }
  };

  const handleSaveProviderEdit = async (providerId: string) => {
    setBusy(true);
    setError(null);
    try {
      await finopsApi.updateProvider(providerId, {
        model_name: editModelName.trim(),
        base_url: editBaseUrl.trim(),
        priority: editPriority,
      });
      setEditingProviderId(null);
      setBanner("模型线路配置与优先级已更新");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新模型配置失败");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteProvider = async (p: ModelProviderItem) => {
    if (!window.confirm(`确定删除自定义模型线路「${p.display_name}」吗？`)) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await finopsApi.deleteProvider(p.id);
      setBanner(`已删除模型线路「${p.display_name}」`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除模型线路失败");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateBackup = async () => {
    setBusy(true);
    setError(null);
    try {
      await systemApi.createBackup();
      setBanner("已使用 SQLite 在线备份 API 生成热备压缩包（物理排除 .env 密钥）");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建备份失败");
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadBackup = async (filename: string) => {
    setError(null);
    try {
      const { blob } = await fetchProtectedBlob(
        `/api/v1/system/backups/${encodeURIComponent(filename)}`,
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "下载备份失败");
    }
  };

  const b = summary?.today_budget;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900">FinOps 成本熔断与灾备台</h1>
            <TeachingPopover tipKey="finops_fuses" />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            三道保险丝（日金额 + 日 Token + 单次上限）、四级省钱路由单价表、调用流水与 SQLite 在线安全备份。
          </p>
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

      {/* 预算水位 + 一键追加 + 默认上限 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div
          className={`rounded-lg border p-4 space-y-2 ${
            b?.is_tripped ? "border-red-300 bg-red-50" : "border-slate-200 bg-white"
          }`}
        >
          <div className="flex items-center justify-between text-xs font-semibold">
            <span className="flex items-center gap-1.5">
              <ShieldAlert className="h-4 w-4 text-blue-700" />
              今日实时熔断水位 ({b?.budget_date_cst})
            </span>
            <span className={b?.is_tripped ? "text-red-700" : "text-green-700"}>
              {b?.is_tripped ? `已熔断 (${b.tripped_reason})` : "运行正常"}
            </span>
          </div>
          <div className="font-mono text-xl font-semibold tabular-nums text-slate-900">
            ¥{(b?.spent_amount_cny ?? 0).toFixed(4)} / ¥{(b?.total_amount_limit_cny ?? 0).toFixed(2)}
          </div>
          <div className="text-xs font-mono tabular-nums text-slate-600">
            Token: {b?.spent_tokens ?? 0} / {b?.total_token_limit ?? 0}（单次帽 {b?.per_call_token_cap ?? 0}）
          </div>
        </div>

        <form onSubmit={handleTopUp} className="rounded-lg border border-slate-200 bg-white p-4 space-y-2.5 text-xs">
          <div className="flex items-center gap-1.5 font-semibold text-slate-900">
            <Zap className="h-4 w-4 text-amber-600" />
            渠道 3：一键追加今日临时额度（次日失效）
          </div>
          <div className="grid grid-cols-2 gap-2">
            <label>
              <span className="text-slate-600">追加金额 (元)</span>
              <input
                type="number"
                step="0.5"
                min={0}
                value={extraCny}
                onChange={(e) => setExtraCny(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1 font-mono"
              />
            </label>
            <label>
              <span className="text-slate-600">追加 Tokens</span>
              <input
                type="number"
                step="10000"
                min={0}
                value={extraTokens}
                onChange={(e) => setExtraTokens(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1 font-mono"
              />
            </label>
          </div>
          <button
            type="submit"
            disabled={busy}
            className="w-full rounded bg-blue-700 py-1.5 font-medium text-white hover:bg-blue-800 disabled:opacity-50"
          >
            立即追加并解除熔断
          </button>
        </form>

        <form onSubmit={handleUpdateDefaults} className="rounded-lg border border-slate-200 bg-white p-4 space-y-2.5 text-xs">
          <div className="font-semibold text-slate-900">调整常规默认保险丝阈值</div>
          <div className="grid grid-cols-3 gap-2">
            <label>
              <span className="text-slate-600">日金额(元)</span>
              <input
                type="number"
                step="0.5"
                min={0.1}
                value={defAmount}
                onChange={(e) => setDefAmount(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1 font-mono"
              />
            </label>
            <label>
              <span className="text-slate-600">日Token</span>
              <input
                type="number"
                step="10000"
                min={1000}
                value={defTokens}
                onChange={(e) => setDefTokens(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1 font-mono"
              />
            </label>
            <label>
              <span className="text-slate-600">单次帽</span>
              <input
                type="number"
                step="1000"
                min={500}
                value={perCallCap}
                onChange={(e) => setPerCallCap(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1 font-mono"
              />
            </label>
          </div>
          <button
            type="submit"
            disabled={busy}
            className="w-full rounded border border-slate-300 bg-white py-1.5 font-medium text-slate-700 hover:bg-slate-50"
          >
            更新常规上限
          </button>
        </form>
      </div>

      {/* 四级模型单价与状态表 */}
      <section className="rounded-lg border border-slate-200 bg-white overflow-x-auto">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
          <div>
            <div className="text-sm font-semibold text-slate-900">
              四级模型路由与脱敏单价表（真实 Key 仅存环境变量）
            </div>
            <div className="text-[11px] text-slate-500">
              同一层级内按「优先级数字越小越优先」调用；本机/Docker 宿主机地址（如 Ollama）自动绕过外网 HTTP_PROXY。
            </div>
          </div>
          <button
            type="button"
            onClick={() => setShowAddProvider((v) => !v)}
            className="inline-flex items-center gap-1 rounded-md border border-blue-200 bg-blue-50 px-3 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-100"
          >
            <Plus className="h-3.5 w-3.5" />
            {showAddProvider ? "收起添加表单" : "添加本地 Ollama / 自定义模型"}
          </button>
        </div>

        {showAddProvider && (
          <form
            onSubmit={handleCreateProvider}
            className="border-b border-slate-200 bg-slate-50/80 p-4 space-y-3 text-xs"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-slate-700">一键预设：</span>
              {OLLAMA_PRESETS.map((preset) => (
                <button
                  key={preset.provider_code}
                  type="button"
                  onClick={() => {
                    setNewCode(preset.provider_code);
                    setNewName(preset.display_name);
                    setNewTier(preset.tier);
                    setNewBaseUrl(preset.base_url);
                    setNewModelName(preset.model_name);
                    setNewEnvVar(preset.api_key_env_var);
                    setNewPriority(preset.priority);
                    setNewNote(preset.note);
                  }}
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:border-blue-400 hover:text-blue-700"
                >
                  {preset.label}
                </button>
              ))}
            </div>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              <label>
                <span className="block font-medium text-slate-600">唯一编码 (provider_code)</span>
                <input
                  type="text"
                  required
                  value={newCode}
                  onChange={(e) => setNewCode(e.target.value)}
                  className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
                />
              </label>
              <label>
                <span className="block font-medium text-slate-600">展示名称</span>
                <input
                  type="text"
                  required
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1"
                />
              </label>
              <label>
                <span className="block font-medium text-slate-600">路由层级 (Tier)</span>
                <select
                  value={newTier}
                  onChange={(e) => setNewTier(e.target.value)}
                  className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
                >
                  <option value="ECONOMY_FREE">ECONOMY_FREE（日常经济）</option>
                  <option value="HIGH_IQ_ON_DEMAND">HIGH_IQ_ON_DEMAND（高智商）</option>
                  <option value="EMBEDDING">EMBEDDING（向量 1024维）</option>
                  <option value="VLM">VLM（多模态视觉）</option>
                </select>
              </label>
              <label>
                <span className="block font-medium text-slate-600">优先级（数字越小越先用）</span>
                <input
                  type="number"
                  min={1}
                  max={999}
                  value={newPriority}
                  onChange={(e) => setNewPriority(Number(e.target.value))}
                  className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
                />
              </label>
              <label className="sm:col-span-2">
                <span className="block font-medium text-slate-600">OpenAI 兼容 Base URL（Docker 调宿主机 Ollama 用 host.docker.internal）</span>
                <input
                  type="text"
                  required
                  value={newBaseUrl}
                  onChange={(e) => setNewBaseUrl(e.target.value)}
                  className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
                />
              </label>
              <label>
                <span className="block font-medium text-slate-600">模型名 (ollama list 里的 NAME)</span>
                <input
                  type="text"
                  required
                  value={newModelName}
                  onChange={(e) => setNewModelName(e.target.value)}
                  className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
                />
              </label>
              <label>
                <span className="block font-medium text-slate-600">环境变量名（非密钥原文）</span>
                <input
                  type="text"
                  required
                  value={newEnvVar}
                  onChange={(e) => setNewEnvVar(e.target.value)}
                  className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
                />
              </label>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-600">
              <span>
                Windows 跑容器注意：宿主机需设环境变量 <code className="rounded bg-slate-200 px-1">OLLAMA_HOST=0.0.0.0:11434</code> 并重启 Ollama。
              </span>
              <button
                type="submit"
                disabled={busy}
                className="rounded bg-blue-700 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:opacity-50"
              >
                保存新增线路
              </button>
            </div>
          </form>
        )}

        {testResult && (
          <div
            className={`border-b px-4 py-2.5 text-xs ${
              testResult.ok && testResult.configured_model_found
                ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                : "border-amber-200 bg-amber-50 text-amber-900"
            }`}
          >
            <div className="font-medium">
              连通诊断（{testResult.latency_ms} ms）：
              {testResult.error ? testResult.error : "目标模型已响应就绪"}
            </div>
            {testResult.available_models.length > 0 && (
              <div className="mt-1 font-mono text-[11px] text-slate-600">
                已发现可用模型：{testResult.available_models.join(", ")}
              </div>
            )}
          </div>
        )}

        <table className="w-full text-left text-xs">
          <thead className="bg-slate-50 text-slate-600">
            <tr>
              <th className="px-4 py-2.5">层级</th>
              <th className="px-4 py-2.5">模型展示名 / 接口地址</th>
              <th className="px-4 py-2.5">环境变量 / Key 态</th>
              <th className="px-4 py-2.5 text-right">输入/输出 (¥/1M)</th>
              <th className="px-4 py-2.5 text-right">优先级</th>
              <th className="px-4 py-2.5 text-right">状态操作</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200 tabular-nums">
            {providers.map((p) => {
              const isEditing = editingProviderId === p.id;
              return (
                <tr key={p.id}>
                  <td className="px-4 py-2.5 font-mono text-[11px]">{p.tier}</td>
                  <td className="px-4 py-2.5">
                    <div className="font-medium text-slate-900">{p.display_name}</div>
                    {isEditing ? (
                      <div className="mt-1 space-y-1">
                        <input
                          type="text"
                          aria-label="编辑模型名称"
                          value={editModelName}
                          onChange={(e) => setEditModelName(e.target.value)}
                          className="w-full rounded border border-slate-300 px-2 py-0.5 font-mono text-[11px]"
                        />
                        <input
                          type="text"
                          aria-label="编辑接口BaseURL"
                          value={editBaseUrl}
                          onChange={(e) => setEditBaseUrl(e.target.value)}
                          className="w-full rounded border border-slate-300 px-2 py-0.5 font-mono text-[11px]"
                        />
                      </div>
                    ) : (
                      <>
                        <div className="font-mono text-[11px] text-slate-500">{p.model_name}</div>
                        <div className="font-mono text-[10px] text-slate-400">{p.base_url}</div>
                      </>
                    )}
                  </td>
                  <td className="px-4 py-2.5">
                    <span className="font-mono text-[11px]">{p.api_key_env_var}</span>
                    <span
                      className={`ml-2 rounded px-1.5 py-0.5 text-[11px] ${
                        p.has_api_key ? "bg-green-50 text-green-700" : "bg-amber-50 text-amber-800"
                      }`}
                    >
                      {p.has_api_key ? "已配置" : "未配置"}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono">
                    ¥{p.input_price_per_1m_cny} / ¥{p.output_price_per_1m_cny}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono">
                    {isEditing ? (
                      <input
                        type="number"
                        aria-label="编辑优先级"
                        min={1}
                        max={999}
                        value={editPriority}
                        onChange={(e) => setEditPriority(Number(e.target.value))}
                        className="w-16 rounded border border-slate-300 px-1.5 py-0.5 text-right font-mono text-[11px]"
                      />
                    ) : (
                      p.priority
                    )}
                  </td>
                  <td className="px-4 py-2.5 text-right">
                    <div className="inline-flex flex-wrap items-center justify-end gap-1.5">
                      {isEditing ? (
                        <>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void handleSaveProviderEdit(p.id)}
                            className="rounded bg-blue-700 px-2 py-1 text-[11px] font-medium text-white hover:bg-blue-800"
                          >
                            保存
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingProviderId(null)}
                            className="rounded border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-600"
                          >
                            取消
                          </button>
                        </>
                      ) : (
                        <>
                          <button
                            type="button"
                            disabled={testingId === p.id}
                            onClick={() => void handleTestProvider(p)}
                            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50 disabled:opacity-45"
                          >
                            <Activity className="h-3 w-3" />
                            {testingId === p.id ? "测试中" : "测连通"}
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setEditingProviderId(p.id);
                              setEditModelName(p.model_name);
                              setEditBaseUrl(p.base_url);
                              setEditPriority(p.priority);
                            }}
                            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
                          >
                            <Pencil className="h-3 w-3" />
                            改配置
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleToggleProvider(p)}
                            className={`rounded px-2.5 py-1 text-[11px] font-medium ${
                              p.is_enabled
                                ? "border border-green-300 bg-green-50 text-green-800"
                                : "border border-slate-300 bg-slate-100 text-slate-600"
                            }`}
                          >
                            {p.is_enabled ? "启用中" : "已停用"}
                          </button>
                          {p.is_custom && (
                            <button
                              type="button"
                              aria-label={`删除模型线路 ${p.display_name}`}
                              onClick={() => void handleDeleteProvider(p)}
                              className="inline-flex items-center rounded border border-red-200 bg-red-50 p-1 text-red-700 hover:bg-red-100"
                            >
                              <Trash2 className="h-3 w-3" />
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      {/* 在线安全备份 + 调用流水 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <section className="rounded-lg border border-slate-200 bg-white p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">SQLite 在线安全热备</h2>
            <button
              type="button"
              disabled={busy}
              onClick={handleCreateBackup}
              className="inline-flex items-center gap-1.5 rounded bg-slate-800 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-900"
            >
              <HardDriveDownload className="h-3.5 w-3.5" />
              立即生成安全备份
            </button>
          </div>
          {backups.length === 0 ? (
            <div className="text-xs text-slate-500">暂无备份快照，建议点击右上角立即创建第一份备份。</div>
          ) : (
            <div className="divide-y divide-slate-200 text-xs">
              {backups.map((bk) => (
                <div key={bk.filename} className="flex items-center justify-between py-2">
                  <div>
                    <div className="font-mono font-medium text-slate-900">{bk.filename}</div>
                    <div className="text-slate-500 tabular-nums">
                      {(bk.size_bytes / 1024).toFixed(1)} KB · {bk.modified_at || bk.created_at}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void handleDownloadBackup(bk.filename)}
                    className="inline-flex items-center gap-1 rounded border border-slate-300 px-2.5 py-1 hover:bg-slate-50"
                  >
                    <Download className="h-3 w-3" />
                    下载 ZIP
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="rounded-lg border border-slate-200 bg-white p-4 space-y-3">
          <h2 className="text-sm font-semibold text-slate-900">近期 AI 调用流水（{logs.length} 条）</h2>
          {logs.length === 0 ? (
            <div className="text-xs text-slate-500">尚未发生 AI 调用（当前全程保持 0-Token）。</div>
          ) : (
            <div className="max-h-72 divide-y divide-slate-200 overflow-y-auto text-xs tabular-nums">
              {logs.map((log) => (
                <div key={log.id} className="flex items-center justify-between py-2">
                  <div>
                    <span className="font-mono font-semibold text-slate-800">{log.module_name}</span>
                    <span className="ml-2 text-slate-500">{log.model_name}</span>
                  </div>
                  <div className="font-mono text-slate-700">
                    {log.total_tokens} T · ¥{log.cost_cny.toFixed(5)} · {log.status}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
