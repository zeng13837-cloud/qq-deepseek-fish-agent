import React from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./components/Layout/AppShell";
import { AuthProvider, useAuth } from "./hooks/useAuth";
import { ThemeModeProvider } from "./hooks/useThemeMode";
import { AdvisorPage } from "./pages/AdvisorPage";
import { ArsenalPage } from "./pages/ArsenalPage";
import { BoardPage } from "./pages/BoardPage";
import { DocEditorPage } from "./pages/DocEditorPage";
import { FinOpsPage } from "./pages/FinOpsPage";
import { InboxPage } from "./pages/InboxPage";
import { IngestPage } from "./pages/IngestPage";
import { InsightsPage } from "./pages/InsightsPage";
import { KnowledgeBasePage } from "./pages/KnowledgeBasePage";
import { LoginPage } from "./pages/LoginPage";
import { MemoryPage } from "./pages/MemoryPage";
import { MultiGroupPage } from "./pages/MultiGroupPage";
import { OverviewPage } from "./pages/OverviewPage";
import { QZonePage } from "./pages/QZonePage";
import { RagLabPage } from "./pages/RagLabPage";

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { isAuthenticated } = useAuth();
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

export function App() {
  return (
    <ThemeModeProvider>
      <BrowserRouter>
        <AuthProvider>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route
              path="/"
              element={
                <ProtectedRoute>
                  <AppShell />
                </ProtectedRoute>
              }
            >
              <Route index element={<Navigate to="/overview" replace />} />
              <Route path="overview" element={<OverviewPage />} />
              <Route path="ingest" element={<IngestPage />} />
              <Route path="inbox" element={<InboxPage />} />
              <Route path="lab" element={<RagLabPage />} />
              <Route path="kb" element={<KnowledgeBasePage />} />
              <Route path="arsenal" element={<ArsenalPage />} />
              <Route path="insights" element={<InsightsPage />} />
              <Route path="board" element={<BoardPage />} />
              <Route path="kb/edit/:docId" element={<DocEditorPage />} />
              <Route path="memories" element={<MemoryPage />} />
              <Route path="advisor" element={<AdvisorPage />} />
              <Route path="qzone" element={<QZonePage />} />
              <Route path="finops" element={<FinOpsPage />} />
              <Route path="groups" element={<MultiGroupPage />} />
            </Route>
            <Route path="*" element={<Navigate to="/overview" replace />} />
          </Routes>
        </AuthProvider>
      </BrowserRouter>
    </ThemeModeProvider>
  );
}

export default App;
