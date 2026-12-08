import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
  apiRequest,
  clearStoredToken,
  getStoredToken,
  saveStoredToken,
  setUnauthorizedHandler,
} from "../api/client";

interface AuthContextValue {
  isAuthenticated: boolean;
  expiredBanner: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
  clearExpiredBanner: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [token, setToken] = useState<string | null>(() => getStoredToken());
  const [expiredBanner, setExpiredBanner] = useState(false);
  const navigate = useNavigate();
  const location = useLocation();

  useEffect(() => {
    setUnauthorizedHandler((withDraft: boolean) => {
      setToken(null);
      setExpiredBanner(true);
      if (location.pathname !== "/login") {
        navigate("/login", {
          replace: true,
          state: { from: location.pathname + location.search, expiredWithDraft: withDraft },
        });
      }
    });
    return () => setUnauthorizedHandler(null);
  }, [location.pathname, location.search, navigate]);

  const login = useCallback(
    async (username: string, password: string) => {
      const res = await apiRequest<{
        access_token: string;
        expires_in_seconds: number;
      }>("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
        skipAuthRedirect: true,
      });
      saveStoredToken(res.access_token, res.expires_in_seconds);
      setToken(res.access_token);
      setExpiredBanner(false);
    },
    [],
  );

  const logout = useCallback(() => {
    clearStoredToken();
    setToken(null);
    navigate("/login", { replace: true });
  }, [navigate]);

  const clearExpiredBanner = useCallback(() => setExpiredBanner(false), []);

  return (
    <AuthContext.Provider
      value={{
        isAuthenticated: Boolean(token),
        expiredBanner,
        login,
        logout,
        clearExpiredBanner,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
