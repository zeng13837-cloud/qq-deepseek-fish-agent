import { HelpCircle, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { TEACHING_TIPS } from "../config/teachingTips";

interface TeachingPopoverProps {
  tipKey: string;
  align?: "left" | "right";
}

export function TeachingPopover({ tipKey, align = "left" }: TeachingPopoverProps) {
  const tip = TEACHING_TIPS[tipKey];
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const panelId = useId();

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    const onMouseDown = (e: MouseEvent) => {
      if (
        panelRef.current &&
        !panelRef.current.contains(e.target as Node) &&
        !triggerRef.current?.contains(e.target as Node)
      ) {
        setOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("mousedown", onMouseDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("mousedown", onMouseDown);
    };
  }, [open]);

  if (!tip) return null;

  return (
    <span className="relative inline-flex items-center">
      <button
        ref={triggerRef}
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        aria-label={`查看教学说明：${tip.title}`}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex h-5 w-5 items-center justify-center rounded-full border border-slate-300 bg-white text-slate-500 transition-colors hover:border-blue-400 hover:bg-blue-50 hover:text-blue-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 focus-visible:ring-offset-2"
      >
        <HelpCircle className="h-3.5 w-3.5" />
      </button>

      {open && (
        <div
          id={panelId}
          ref={panelRef}
          role="dialog"
          aria-label={tip.title}
          className={`absolute top-7 z-50 w-[360px] max-w-[90vw] rounded-lg border border-slate-200 bg-white p-4 text-left shadow-lg ${
            align === "right" ? "right-0" : "left-0"
          }`}
        >
          <div className="mb-2.5 flex items-start justify-between gap-2 border-b border-slate-100 pb-2">
            <h4 className="text-sm font-semibold text-slate-900">{tip.title}</h4>
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                triggerRef.current?.focus();
              }}
              aria-label="关闭说明"
              className="rounded p-0.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
          <div className="space-y-2.5 text-xs leading-relaxed text-slate-600">
            <div>
              <span className="font-semibold text-slate-900">【这是什么】</span>
              {tip.what}
            </div>
            <div>
              <span className="font-semibold text-slate-900">【为什么这样设计】</span>
              {tip.why}
            </div>
            <div>
              <span className="font-semibold text-slate-900">【怎么操作】</span>
              {tip.how}
            </div>
            <div className="rounded-md border-l-2 border-blue-600 bg-blue-50 px-2.5 py-2 text-slate-700">
              <span className="font-semibold text-blue-800">【避坑红线】</span>
              {tip.guardrail}
            </div>
          </div>
        </div>
      )}
    </span>
  );
}
