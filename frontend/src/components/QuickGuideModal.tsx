import { BookOpen, Command, ShieldAlert, Terminal, Wrench, X } from "lucide-react";
import { useEffect } from "react";
import { Link } from "react-router-dom";

interface QuickGuideModalProps {
  open: boolean;
  onClose: () => void;
}

const DAILY_FLOW = [
  { step: "1. 查看驾驶舱状态", detail: "先确认顶部 OneBot 绿灯、账号护盾未停机、今日预算与开机补拉状态正常。" },
  { step: "2. 清理待审箱与防爬项", detail: "进入 /inbox 处理未清洗消息；遇到 403/登录墙卡片直接粘贴正文或长截图补录。" },
  { step: "3. 导入开源推荐清单", detail: "进入 /arsenal 粘贴或选择 .md 附件，先切换公开/私密，再分批零遗漏入库。" },
  { step: "4. 白盒实验室调参学习", detail: "顶栏切至【专业白盒实验室】，用 X 光机和对照沙盒查看切块与 RRF 精排 Delta。" },
];

const QQ_COMMANDS = [
  { scope: "群聊 / 私聊", cmd: "@大肥鱼 <问题>", desc: "在群内触发公开知识问答（严禁触发私密库，受冷却约束）" },
  { scope: "仅主人私聊", cmd: "/记灵感 <内容>", desc: "0-Token 秒速存入 PRIVATE_OWNER 私人收件箱" },
  { scope: "仅主人私聊", cmd: "/开源 + 附带 .md", desc: "直接触发 GitHub 开源项目推荐清单零遗漏解析建档" },
  { scope: "仅主人私聊", cmd: "/纠偏 <纠正说明>", desc: "基于上一轮回答创建 L0/L1 记忆修正提案" },
  { scope: "仅主人私聊", cmd: "/预算 /解锁额度", desc: "0-Token 查询当日额度或在熔断后追加临时应急额度" },
  { scope: "仅主人私聊", cmd: "/顾问 <系统问题>", desc: "调用自知架构师分析代码架构与实测水位" },
  { scope: "群管确认工单", cmd: "确认 #Txx / #Qxx", desc: "在 5 分钟有效期内审批发布公告或 QQ 空间说说" },
];

/** 脱离 AI 自助速查卡：100% 本地 0-Token 静态速查（断网或熔断时仍立即可用）。 */
export function QuickGuideModal({ open, onClose }: QuickGuideModalProps) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/55 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="脱离 AI 自助速查卡"
    >
      <div className="dfy-surface flex max-h-[88vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <BookOpen className="h-5 w-5 text-violet-600" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                脱离 AI 自助速查卡（本地 0-Token 常驻手册）
              </h2>
              <p className="text-xs text-slate-500">
                断网、预算熔断或容器离线时依然可直接查阅日常主线、QQ 指令与排障要点
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭速查卡"
            className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto p-5 text-xs">
          <section>
            <h3 className="mb-2.5 flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <Wrench className="h-4 w-4 text-violet-600" />
              一、单周 10 分钟日常治理主线
            </h3>
            <div className="grid gap-2.5 sm:grid-cols-2">
              {DAILY_FLOW.map((item) => (
                <div
                  key={item.step}
                  className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3"
                >
                  <div className="font-semibold text-slate-900">{item.step}</div>
                  <p className="mt-1 leading-relaxed text-slate-600">{item.detail}</p>
                </div>
              ))}
            </div>
          </section>

          <section>
            <h3 className="mb-2.5 flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <Command className="h-4 w-4 text-teal-600" />
              二、QQ 群聊 / 私聊高频 0-Token 指令速查
            </h3>
            <div className="overflow-x-auto rounded-lg border border-slate-200">
              <table className="w-full text-left">
                <thead className="bg-slate-100 text-[11px] text-slate-600">
                  <tr>
                    <th className="px-3 py-2">触发渠道</th>
                    <th className="px-3 py-2">指令格式</th>
                    <th className="px-3 py-2">作用说明</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200">
                  {QQ_COMMANDS.map((row) => (
                    <tr key={row.cmd}>
                      <td className="whitespace-nowrap px-3 py-2 text-slate-600">{row.scope}</td>
                      <td className="px-3 py-2 font-mono font-semibold text-violet-700">
                        {row.cmd}
                      </td>
                      <td className="px-3 py-2 text-slate-700">{row.desc}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="grid gap-3 sm:grid-cols-2">
            <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-3 text-slate-700">
              <div className="mb-1 flex items-center gap-1.5 font-semibold text-amber-900">
                <ShieldAlert className="h-4 w-4" />
                常见异常自助处理
              </div>
              <ul className="list-disc space-y-1 pl-4 leading-relaxed">
                <li>预算熔断 429：私聊发 /解锁额度 或去 /finops 追加；或切悬浮小窗离线诊断。</li>
                <li>QQ 异地告警/VPN 冲突：双击外层「启动大肥鱼控制面板.cmd」先切直连再重连 NapCat。</li>
                <li>防爬卡片失败：收件箱点击「手工粘贴正文」或拖入长截图无损接续。</li>
              </ul>
            </div>

            <div className="rounded-lg border border-violet-200 bg-violet-50/60 p-3 text-slate-700">
              <div className="mb-1 flex items-center gap-1.5 font-semibold text-violet-900">
                <Terminal className="h-4 w-4" />
                工作区桌面控制面板提示
              </div>
              <p className="leading-relaxed">
                容器停机或需修改 `.env` 密钥、执行 4 步热备还原与清理 D 盘悬空镜像时，请直接双击项目外层目录的
                <code className="mx-1 rounded bg-white/80 px-1 py-0.5 font-mono">启动大肥鱼控制面板.cmd</code>
                ，无需任何命令行操作。
              </p>
              <div className="mt-2 flex flex-wrap gap-2">
                <Link
                  to="/lab"
                  onClick={onClose}
                  className="rounded border border-violet-300 bg-white px-2.5 py-1 font-medium text-violet-800 hover:bg-violet-100"
                >
                  前往白盒实验室
                </Link>
                <Link
                  to="/finops"
                  onClick={onClose}
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-100"
                >
                  查看 FinOps 水位
                </Link>
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
