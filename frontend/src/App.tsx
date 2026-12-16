import React from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from './lib/auth';
import { ThemeProvider } from './lib/theme';
import { LoginPage } from './pages/LoginPage';
import { DashboardPage } from './pages/DashboardPage';
import { AuditoriaContratoPage } from './pages/AuditoriaContratoPage';
import { AuditoriaPavimentoPage } from './pages/AuditoriaPavimentoPage';

function ProtectedRoute({
  children,
  adminOnly,
  contrato,
}: {
  children: React.ReactNode;
  adminOnly?: boolean;
  contrato?: string;
}) {
  const { user, loading, hasContrato, contratosConfig } = useAuth();

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center text-xs" style={{ color: 'var(--muted)' }}>
        Verificando sessão...
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  if (adminOnly && user.cargo !== 'admin') {
    const first = contratosConfig.find((c) => hasContrato(c.codigo));
    return <Navigate to={first?.rota || '/login'} replace />;
  }
  if (contrato && !hasContrato(contrato)) {
    const first = contratosConfig.find((c) => hasContrato(c.codigo));
    return <Navigate to={user.cargo === 'admin' ? '/' : first?.rota || '/login'} replace />;
  }
  return <>{children}</>;
}

export function App() {
  return (
    <ThemeProvider>
      <AuthProvider>
        <BrowserRouter>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route
              path="/"
              element={
                <ProtectedRoute adminOnly>
                  <DashboardPage />
                </ProtectedRoute>
              }
            />
            <Route
              path="/auditoria-fiscalizacao"
              element={
                <ProtectedRoute contrato="fiscalizacao">
                  <AuditoriaContratoPage slug="fiscalizacao" titulo="Auditoria · Fiscalização" />
                </ProtectedRoute>
              }
            />
            <Route
              path="/auditoria-hidrometro"
              element={
                <ProtectedRoute contrato="hidrometro">
                  <AuditoriaContratoPage slug="hidrometro" titulo="Auditoria · Hidrômetro" />
                </ProtectedRoute>
              }
            />
            <Route
              path="/auditoria-pavimento-operacional"
              element={
                <ProtectedRoute contrato="pavimento_operacional">
                  <AuditoriaContratoPage slug="pavimento-operacional" titulo="Auditoria · Pavimento Operacional" />
                </ProtectedRoute>
              }
            />
            <Route
              path="/auditoria-pavimento"
              element={
                <ProtectedRoute contrato="pavimento_comercial">
                  <AuditoriaPavimentoPage />
                </ProtectedRoute>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </BrowserRouter>
      </AuthProvider>
    </ThemeProvider>
  );
}

export default App;
