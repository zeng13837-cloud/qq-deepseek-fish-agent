import { History, Mic, RotateCcw, Save, ShieldCheck, Sparkles, Wifi } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import {
  type AsrStatusResponse,
  type AsrTestResponse,
  type PersonaIntensity,
  personaApi,
  type PrivatePersonaState,
} from "../api/persona";

export function PrivatePersonaAsrPanel() {
  const [persona, setPersona] = useState<PrivatePersonaState | null>(null);
  const [asr, setAsr] = useState<AsrStatusResponse | null>(null);
  const [asrTest, setAsrTest] = useState<AsrTestResponse | null>(null);

  const [enabled, setEnabled] = useState(true);
  const [intensity, setIntensity] = useState<PersonaIntensity>("BALANCED");
  const [nickname, setNickname] = useState("主人");
  const [habits, setHabits] = useState("");
  const [taboos, setTaboos] = useState("");
  const [toneNotes, setToneNotes] = useState("");
  const [reason, setReason] = useState("");

  const [busy, setBusy] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setError(null);
    try {
      const [pRes, aRes] = await Promise.all([
        personaApi.getPrivatePersona(),
        personaApi.getAsrStatus(),
      ]);
      setPersona(pRes);
      setEnabled(pRes.enabled);
      setIntensity(pRes.style_intensity);
      setNickname(pRes.owner_nickname);
      setHabits(pRes.schedule_habits);
      setTaboos(pRes.emotional_taboos);
      setToneNotes(pRes.companion_tone_notes);
      setAsr(aRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载私聊性格与 ASR 配置失败");
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleSavePersona = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setBanner(null);
    setError(null);
    try {
      const updated = await personaApi.updatePrivatePersona({
        enabled,
        style_intensity: intensity,
        owner_nickname: nickname,
        schedule_habits: habits,
        emotional_taboos: taboos,
        companion_tone_notes: toneNotes,
        reason: reason || "Web 后台保存私聊精细性格",
      });
      setPersona(updated);
      setReason("");
      setBanner(`已保存私聊性格 v${updated.version}（${updated.token_count}/${updated.token_limit} Tokens，群聊 100% 物理零泄露）`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存私聊性格失败");
    } finally {
      setBusy(false);
    }
  };

  const handleRollbackPersona = async (ver: number) => {
    setBusy(true);
    setBanner(null);
    setError(null);
    try {
      const updated = await personaApi.rollbackPrivatePersona(ver);
      setPersona(updated);
      setEnabled(updated.enabled);
      setIntensity(updated.style_intensity);
      setNickname(updated.owner_nickname);
      setHabits(updated.schedule_habits);
      setTaboos(updated.emotional_taboos);
      setToneNotes(updated.companion_tone_notes);
      setBanner(`已回滚私聊性格至历史版本 v${ver}。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "回滚私聊性格失败");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveAsr = async (patch: Parameters<typeof personaApi.updateAsrConfig>[0]) => {
    setBusy(true);
    setBanner(null);
    setError(null);
    try {
      const updated = await personaApi.updateAsrConfig(patch);
      setAsr(updated);
      setBanner("已更新双路线语音 ASR 策略。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新 ASR 策略失败");
    } finally {
      setBusy(false);
    }
  };

  const handleTestAsr = async () => {
    setBusy(true);
    setBanner(null);
    setError(null);
    try {
      const res = await personaApi.testAsr("ALL");
      setAsrTest(res);
      setBanner("已完成云端与宿主机本地 ASR 只读连通探测。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "ASR 连通探测失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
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

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* 左栏：主人私聊专属性格 (<=250T 独立配额 + 群聊物理零泄露) */}
        <section className="lg:col-span-7 dfy-surface rounded-xl border border-violet-200 bg-white p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-violet-600" />
                <h2 className="text-sm font-bold text-slate-900">
                  主人私聊专属精细性格（独立 &le; {persona?.token_limit ?? 250} Tokens 配额）
                </h2>
              </div>
              <p className="mt-0.5 text-xs text-slate-500">
                仅在校验 MASTER_QQ_ID 且为私聊通道时挂载，群聊代码级物理零泄露。
              </p>
            </div>
            <span className="inline-flex items-center gap-1 rounded-full bg-violet-100 px-2.5 py-0.5 text-[11px] font-semibold text-violet-800">
              <ShieldCheck className="h-3.5 w-3.5" />
              当前 v{persona?.version ?? 1} · {persona?.token_count ?? 0}/{persona?.token_limit ?? 250} T
            </span>
          </div>

          <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200">
            <div
              className={`h-full transition-all ${
                (persona?.token_count ?? 0) > 250 ? "bg-red-600" : "bg-violet-600"
              }`}
              style={{ width: `${Math.min(100, ((persona?.token_count ?? 0) / 250) * 100)}%` }}
            />
          </div>

          <form onSubmit={handleSavePersona} className="space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="inline-flex items-center gap-2 font-medium text-slate-800">
                <input
                  type="checkbox"
                  checked={enabled}
                  onChange={(e) => setEnabled(e.target.checked)}
                />
                <span>启用私聊专属精细性格</span>
              </label>

              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  { id: "ADVISOR_ONLY" as const, label: "纯私人幕僚" },
                  { id: "BALANCED" as const, label: "默契均衡（推荐）" },
                  { id: "GENTLE_COMPANION" as const, label: "温和轻陪伴" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setIntensity(opt.id)}
                    className={`rounded-md px-2.5 py-1 font-medium transition ${
                      intensity === opt.id
                        ? "bg-violet-600 text-white"
                        : "border border-slate-300 bg-white text-slate-600 hover:bg-slate-50"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1 block font-medium text-slate-700">专属称呼</label>
                <input
                  type="text"
                  maxLength={32}
                  value={nickname}
                  onChange={(e) => setNickname(e.target.value)}
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="mb-1 block font-medium text-slate-700">变更快照说明</label>
                <input
                  type="text"
                  maxLength={120}
                  placeholder="例如：夜间开启温和轻陪伴"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
            </div>

            <div>
              <label className="mb-1 block font-medium text-slate-700">作息与协作习惯</label>
              <input
                type="text"
                maxLength={300}
                placeholder="例如：工作日晚上 21 点复盘灵感，早 9 点看重点待办"
                value={habits}
                onChange={(e) => setHabits(e.target.value)}
                className="w-full rounded border border-slate-300 px-2.5 py-1.5"
              />
            </div>

            <div>
              <label className="mb-1 block font-medium text-slate-700">绝对情绪雷区</label>
              <input
                type="text"
                maxLength={300}
                placeholder="例如：深夜疲劳时禁止长篇说教或机械催促"
                value={taboos}
                onChange={(e) => setTaboos(e.target.value)}
                className="w-full rounded border border-slate-300 px-2.5 py-1.5"
              />
            </div>

            <div>
              <label className="mb-1 block font-medium text-slate-700">分寸感语气补充</label>
              <textarea
                rows={2}
                maxLength={300}
                placeholder="例如：工作探讨保持敏锐结论先行；私下倾诉时多倾听与温暖回应"
                value={toneNotes}
                onChange={(e) => setToneNotes(e.target.value)}
                className="w-full rounded border border-slate-300 p-2"
              />
            </div>

            <div className="flex justify-end">
              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center gap-1.5 rounded-md bg-violet-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-violet-700 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                <span>保存私聊性格（硬核验 &le; 250T）</span>
              </button>
            </div>
          </form>

          {persona && persona.history.length > 0 && (
            <div className="border-t border-slate-100 pt-3 space-y-2">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                <History className="h-3.5 w-3.5 text-slate-500" />
                <span>历史版本快照（支持一键回滚）</span>
              </div>
              <div className="max-h-36 divide-y divide-slate-100 overflow-y-auto text-[11px]">
                {persona.history.map((h) => (
                  <div key={h.version} className="flex items-center justify-between py-1.5">
                    <span className="text-slate-700">
                      <strong className="font-mono">v{h.version}</strong> · {h.style_intensity} · {h.reason || h.owner_nickname}
                    </span>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleRollbackPersona(h.version)}
                      className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] hover:bg-slate-50"
                    >
                      <RotateCcw className="h-3 w-3" />
                      回滚
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>

        {/* 右栏：可插拔双路线语音 ASR 与轻量 ffmpeg 状态 */}
        <section className="lg:col-span-5 dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Mic className="h-4 w-4 text-teal-600" />
              <h2 className="text-sm font-bold text-slate-900">双路线语音 ASR（按需转写）</h2>
            </div>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleTestAsr()}
              className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
            >
              <Wifi className="h-3 w-3" />
              连通探测
            </button>
          </div>
          <p className="text-xs text-slate-500">
            平时接收 QQ 语音保持 0-Token 占位；在收件流点击预估并批准后，由轻量 ffmpeg 预处理后直连云端或宿主机本地语音服务。
          </p>

          {asr && (
            <div className="space-y-3 text-xs">
              <div>
                <label className="mb-1 block font-medium text-slate-700">默认语音路由优先级</label>
                <div className="grid grid-cols-3 gap-1.5">
                  {(["AUTO", "CLOUD", "LOCAL"] as const).map((r) => (
                    <button
                      key={r}
                      type="button"
                      disabled={busy}
                      onClick={() => void handleSaveAsr({ preferred_route: r })}
                      className={`rounded-md border px-2 py-1.5 text-[11px] font-medium ${
                        asr.preferred_route === r
                          ? "border-teal-500 bg-teal-600 text-white"
                          : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                      }`}
                    >
                      {r === "AUTO" ? "智能自动" : r === "CLOUD" ? "云端优先" : "本地优先"}
                    </button>
                  ))}
                </div>
              </div>

              <label className="flex items-center justify-between rounded-md border border-slate-200 bg-slate-50 px-3 py-2">
                <span className="text-slate-700">私密轨语音优先宿主机本地 ASR（防出云）</span>
                <input
                  type="checkbox"
                  checked={asr.private_prefer_local}
                  onChange={(e) => void handleSaveAsr({ private_prefer_local: e.target.checked })}
                />
              </label>

              <label className="flex items-center justify-between rounded-md border border-slate-200 bg-slate-50 px-3 py-2">
                <span className="text-slate-700">私密轨严格禁止使用云端 ASR</span>
                <input
                  type="checkbox"
                  checked={asr.private_strict_local}
                  onChange={(e) => void handleSaveAsr({ private_strict_local: e.target.checked })}
                />
              </label>

              <label className="flex items-center justify-between rounded-md border border-slate-200 bg-slate-50 px-3 py-2">
                <span className="text-slate-700">启用轻量 ffmpeg 16kHz WAV 预处理</span>
                <input
                  type="checkbox"
                  checked={asr.ffmpeg_preprocess_enabled}
                  onChange={(e) => void handleSaveAsr({ ffmpeg_preprocess_enabled: e.target.checked })}
                />
              </label>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-1 text-[11px] text-slate-600">
                <div>云端配置状态：{asr.cloud_configured ? "✅ 已就绪" : "⚪ 未配置 CLOUD_ASR_API_KEY"}</div>
                <div>
                  宿主机本地接口：<span className="font-mono">{asr.local_asr_base_url || "未配置"}</span>
                  {asr.local_proxy_bypassed ? "（已自动绕过代理）" : ""}
                </div>
                <div>容器/本机 ffmpeg：{asr.ffmpeg_available ? "✅ 可用" : "⚠️ 当前未检测到（自动直传原音频）"}</div>
              </div>

              {asrTest && (
                <div className="rounded-lg border border-teal-200 bg-teal-50/50 p-3 space-y-1 text-[11px] text-slate-700">
                  {asrTest.cloud && <div>云端探测：{asrTest.cloud.message}</div>}
                  {asrTest.local && <div>本地探测：{asrTest.local.message}</div>}
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
