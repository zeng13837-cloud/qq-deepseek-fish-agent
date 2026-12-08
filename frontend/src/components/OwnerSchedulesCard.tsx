import { BellRing, Clock, MessageCircleHeart, Play, Plus, RefreshCw, Trash2 } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import {
  type OwnerScheduleMode,
  type OwnerSchedulesResponse,
  type OwnerTriggerKind,
  personaApi,
} from "../api/persona";

export function OwnerSchedulesCard() {
  const [data, setData] = useState<OwnerSchedulesResponse | null>(null);
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<OwnerTriggerKind>("TASK_REMINDER");
  const [mode, setMode] = useState<OwnerScheduleMode>("ONCE");
  const [runAtInput, setRunAtInput] = useState("");
  const [cronInput, setCronInput] = useState("0 21 * * wed");
  const [topicPrompt, setTopicPrompt] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const loadSchedules = useCallback(async () => {
    try {
      const res = await personaApi.listSchedules();
      setData(res);
    } catch {
      // ignore on partial load
    }
  }, []);

  useEffect(() => {
    void loadSchedules();
  }, [loadSchedules]);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    setBusy(true);
    setErr(null);
    setMsg(null);
    try {
      const isoRun =
        mode === "ONCE"
          ? runAtInput.trim()
            ? runAtInput.includes("+")
              ? runAtInput.trim()
              : `${runAtInput.trim()}:00+08:00`
            : new Date(Date.now() + 3600_000).toISOString().replace("Z", "+08:00")
          : undefined;
      await personaApi.createSchedule({
        title: title.trim(),
        trigger_kind: kind,
        schedule_mode: mode,
        run_at_cst: isoRun,
        cron_expr: mode === "CRON" ? cronInput.trim() : undefined,
        topic_prompt: topicPrompt.trim() || title.trim(),
      });
      setTitle("");
      setTopicPrompt("");
      setMsg("已登记主人私聊专属日程（仅限 MASTER_QQ_ID 私聊投递）。");
      await loadSchedules();
    } catch (error) {
      setErr(error instanceof Error ? error.message : "创建定时日程失败");
    } finally {
      setBusy(false);
    }
  };

  const handleToggle = async (id: string, nextEnabled: boolean) => {
    setBusy(true);
    setErr(null);
    try {
      await personaApi.patchSchedule(id, { is_enabled: nextEnabled });
      await loadSchedules();
    } catch (error) {
      setErr(error instanceof Error ? error.message : "切换状态失败");
    } finally {
      setBusy(false);
    }
  };

  const handleTrigger = async (id: string) => {
    setBusy(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await personaApi.triggerSchedule(id, 0);
      setMsg(
        res.sent_qq
          ? "已通过 QQ 私聊向主人推送。"
          : `已按护盾/离线策略转存 Web 温和提示：${String(res.reason || "")}`,
      );
      await loadSchedules();
    } catch (error) {
      setErr(error instanceof Error ? error.message : "触发失败");
    } finally {
      setBusy(false);
    }
  };

  const handleReconcile = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await personaApi.reconcileSchedules();
      setMsg(`已完成关机宽限巡检，本次处理 ${res.processed_count} 条到期日程。`);
      await loadSchedules();
    } catch (error) {
      setErr(error instanceof Error ? error.message : "巡检失败");
    } finally {
      setBusy(false);
    }
  };

  const handleAckAll = async () => {
    await personaApi.ackNotices();
    await loadSchedules();
  };

  return (
    <div className="space-y-4">
      {/* 养号护盾 / 离线期 Web 驾驶舱温和提示横幅 */}
      {data && data.pending_web_notices.length > 0 && (
        <div className="rounded-xl border border-amber-300 bg-amber-50/90 p-3.5 text-xs text-amber-900 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold">
              <BellRing className="h-4 w-4 text-amber-600" />
              <span>养号/离线期温柔提示（已暂停向 QQ 推送，仅在 Web 驾驶舱呈现）</span>
            </div>
            <button
              type="button"
              onClick={() => void handleAckAll()}
              className="rounded border border-amber-300 bg-white px-2.5 py-0.5 text-[11px] font-medium text-amber-800 hover:bg-amber-100"
            >
              全部已知悉收起
            </button>
          </div>
          {data.pending_web_notices.map((n) => (
            <div key={n.id} className="rounded border border-amber-200 bg-white/80 p-2.5 space-y-1">
              <div className="flex items-center justify-between text-[11px] text-amber-700">
                <span>
                  {n.trigger_kind === "PROACTIVE_CHAT" ? "💬 预约主动约聊" : "⏰ 定时事务提醒"} · {n.title}
                </span>
                <span>{n.reason}</span>
              </div>
              <div className="whitespace-pre-wrap text-xs text-slate-800">{n.preview_text}</div>
            </div>
          ))}
        </div>
      )}

      <section className="dfy-surface rounded-xl border border-violet-200 bg-white p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <MessageCircleHeart className="h-4 w-4 text-violet-600" />
              <h2 className="text-sm font-bold text-slate-900">
                主人私聊定时事务提醒 & 预约定时主动开话题
              </h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-500">
              100% 物理限定 MASTER_QQ_ID 私聊（零打扰群聊）；支持 QQ 私聊 `/提醒` / `/约聊`，关机错过按「提醒&le;24h 补发 / 约聊&gt;2h 跳过」处理。
            </p>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleReconcile()}
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            立即巡检到期/补发
          </button>
        </div>

        {msg && <div className="rounded bg-green-50 px-3 py-1.5 text-xs text-green-800">{msg}</div>}
        {err && <div className="rounded bg-red-50 px-3 py-1.5 text-xs text-red-700">{err}</div>}

        <form onSubmit={handleCreate} className="grid grid-cols-1 gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs md:grid-cols-12">
          <input
            type="text"
            placeholder="标题（例如：整理老板汇报 / 聊聊今天的新灵感）"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            className="rounded border border-slate-300 bg-white px-2.5 py-1.5 md:col-span-4"
          />
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value as OwnerTriggerKind)}
            className="rounded border border-slate-300 bg-white px-2 py-1.5 md:col-span-2"
          >
            <option value="TASK_REMINDER">定时事务提醒</option>
            <option value="PROACTIVE_CHAT">预约主动约聊</option>
          </select>
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value as OwnerScheduleMode)}
            className="rounded border border-slate-300 bg-white px-2 py-1.5 md:col-span-2"
          >
            <option value="ONCE">单次指定</option>
            <option value="CRON">Cron 周期</option>
          </select>
          {mode === "ONCE" ? (
            <input
              type="datetime-local"
              value={runAtInput}
              onChange={(e) => setRunAtInput(e.target.value)}
              className="rounded border border-slate-300 bg-white px-2 py-1.5 font-mono md:col-span-2"
            />
          ) : (
            <input
              type="text"
              placeholder="0 21 * * wed"
              value={cronInput}
              onChange={(e) => setCronInput(e.target.value)}
              className="rounded border border-slate-300 bg-white px-2 py-1.5 font-mono md:col-span-2"
            />
          )}
          <button
            type="submit"
            disabled={busy || !title.trim()}
            className="inline-flex items-center justify-center gap-1 rounded bg-violet-600 px-3 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-50 md:col-span-2"
          >
            <Plus className="h-3.5 w-3.5" />
            添加日程
          </button>
          <input
            type="text"
            placeholder="可选细化说明 / 开场白方向（留空默认同标题）"
            value={topicPrompt}
            onChange={(e) => setTopicPrompt(e.target.value)}
            className="rounded border border-slate-300 bg-white px-2.5 py-1.5 md:col-span-12"
          />
        </form>

        <div className="space-y-2 text-xs">
          {(data?.items || []).length === 0 ? (
            <div className="rounded border border-dashed border-slate-200 p-4 text-center text-slate-500">
              暂无定时事务或约聊日程，可在上方新增或在 QQ 私聊发送 `/提醒 周五下午3点提醒我整理老板汇报`。
            </div>
          ) : (
            (data?.items || []).map((item) => (
              <div
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-white p-3"
              >
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      className={`rounded px-1.5 py-0.5 text-[11px] font-semibold ${
                        item.trigger_kind === "PROACTIVE_CHAT"
                          ? "bg-fuchsia-100 text-fuchsia-800"
                          : "bg-sky-100 text-sky-800"
                      }`}
                    >
                      {item.trigger_kind === "PROACTIVE_CHAT" ? "主动约聊" : "事务提醒"}
                    </span>
                    <span className="font-semibold text-slate-900">{item.title}</span>
                    <span className="font-mono text-[11px] text-slate-400">{item.id}</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                    <span className="inline-flex items-center gap-1">
                      <Clock className="h-3 w-3" />
                      {item.schedule_mode === "CRON"
                        ? `Cron: ${item.cron_expr}`
                        : `单次: ${item.run_at_cst}`}
                    </span>
                    <span>状态：{item.last_status}</span>
                    {item.next_due_cst && <span>下次：{item.next_due_cst}</span>}
                  </div>
                </div>

                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleToggle(item.id, !item.is_enabled)}
                    className={`rounded border px-2 py-1 text-[11px] font-medium ${
                      item.is_enabled
                        ? "border-emerald-300 bg-emerald-50 text-emerald-800"
                        : "border-slate-300 bg-slate-100 text-slate-600"
                    }`}
                  >
                    {item.is_enabled ? "启用中" : "已停用"}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleTrigger(item.id)}
                    className="inline-flex items-center gap-1 rounded border border-violet-300 bg-violet-50 px-2 py-1 text-[11px] font-medium text-violet-800 hover:bg-violet-100"
                  >
                    <Play className="h-3 w-3" />
                    立即发送
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void personaApi.deleteSchedule(item.id).then(loadSchedules)}
                    aria-label={`删除日程 ${item.title}`}
                    className="rounded border border-slate-200 p-1 text-slate-400 hover:border-red-200 hover:text-red-600"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
