import React, { createContext, useContext, useEffect, useMemo, useState } from "react";

export type UIMode = "cockpit" | "lab";

interface ThemeModeContextValue {
  uiMode: UIMode;
  setUiMode: (mode: UIMode) => void;
  toggleUiMode: () => void;
  eyeCare: boolean;
  setEyeCare: (enabled: boolean) => void;
  toggleEyeCare: () => void;
}

const MODE_KEY = "dfy_ui_mode_v2";
const EYE_CARE_KEY = "dfy_eye_care_v2";

const ThemeModeContext = createContext<ThemeModeContextValue | null>(null);

export function ThemeModeProvider({ children }: { children: React.ReactNode }) {
  const [uiMode, setUiModeState] = useState<UIMode>(() => {
    try {
      const saved = localStorage.getItem(MODE_KEY);
      return saved === "lab" ? "lab" : "cockpit";
    } catch {
      return "cockpit";
    }
  });

  const [eyeCare, setEyeCareState] = useState<boolean>(() => {
    try {
      return localStorage.getItem(EYE_CARE_KEY) === "1";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    const root = document.documentElement;
    root.setAttribute("data-ui-mode", uiMode);
    root.setAttribute("data-eye-care", eyeCare ? "soft" : "standard");
    try {
      localStorage.setItem(MODE_KEY, uiMode);
      localStorage.setItem(EYE_CARE_KEY, eyeCare ? "1" : "0");
    } catch {
      // ignore storage errors
    }
  }, [uiMode, eyeCare]);

  const value = useMemo<ThemeModeContextValue>(
    () => ({
      uiMode,
      setUiMode: setUiModeState,
      toggleUiMode: () => setUiModeState((prev) => (prev === "cockpit" ? "lab" : "cockpit")),
      eyeCare,
      setEyeCare: setEyeCareState,
      toggleEyeCare: () => setEyeCareState((prev) => !prev),
    }),
    [uiMode, eyeCare],
  );

  return <ThemeModeContext.Provider value={value}>{children}</ThemeModeContext.Provider>;
}

export function useThemeMode(): ThemeModeContextValue {
  const ctx = useContext(ThemeModeContext);
  if (!ctx) {
    throw new Error("useThemeMode 必须在 ThemeModeProvider 内部调用");
  }
  return ctx;
}
