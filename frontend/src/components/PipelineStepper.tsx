import { Check } from "lucide-react";

const STEPS = [
  { step: 1, label: "采集" },
  { step: 2, label: "初筛" },
  { step: 3, label: "清洗" },
  { step: 4, label: "切片" },
  { step: 5, label: "入库同步" },
];

export function PipelineStepper({ currentStep }: { currentStep: number }) {
  return (
    <ol className="flex flex-wrap items-center gap-2" aria-label="五步数据处理进度">
      {STEPS.map((item, idx) => {
        const done = currentStep > item.step;
        const active = currentStep === item.step;
        return (
          <li key={item.step} className="flex items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${
                done
                  ? "bg-green-50 text-green-700 border border-green-200"
                  : active
                    ? "bg-blue-50 text-blue-800 border border-blue-300 font-semibold"
                    : "bg-slate-100 text-slate-500 border border-slate-200"
              }`}
            >
              <span
                className={`inline-flex h-4 w-4 items-center justify-center rounded-full text-[11px] tabular-nums ${
                  done
                    ? "bg-green-600 text-white"
                    : active
                      ? "bg-blue-700 text-white"
                      : "bg-slate-300 text-slate-700"
                }`}
              >
                {done ? <Check className="h-2.5 w-2.5" /> : item.step}
              </span>
              <span>{item.label}</span>
            </span>
            {idx < STEPS.length - 1 && (
              <span className="hidden h-px w-3 bg-slate-300 sm:inline-block" aria-hidden="true" />
            )}
          </li>
        );
      })}
    </ol>
  );
}
