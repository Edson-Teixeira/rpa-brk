import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { apiFetch, clearAuthToken, ContratoConfig, setAuthToken, Usuario } from './api';

interface AuthContextValue {
  user: Usuario | null;
  contratosConfig: ContratoConfig[];
  loading: boolean;
  refreshMe: () => Promise<void>;
  login: (username: string, password: string) => Promise<{ redirect: string }>;
  logout: () => Promise<void>;
  hasContrato: (codigo: string) => boolean;
}

const AuthContext = createContext<AuthContextValue>({
  user: null,
  contratosConfig: [],
  loading: true,
  refreshMe: async () => {},
  login: async () => ({ redirect: '/' }),
  logout: async () => {},
  hasContrato: () => false,
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<Usuario | null>(null);
  const [contratosConfig, setContratosConfig] = useState<ContratoConfig[]>([]);
  const [loading, setLoading] = useState(true);

  const refreshMe = useCallback(async () => {
    try {
      const data = await apiFetch<{ usuario: Usuario; contratos_config: ContratoConfig[] }>('/api/me');
      setUser(data.usuario);
      setContratosConfig(data.contratos_config || []);
    } catch {
      clearAuthToken();
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshMe();
  }, [refreshMe]);

  const login = async (username: string, password: string) => {
    const data = await apiFetch<{
      sucesso: boolean;
      redirect: string;
      token?: string;
      usuario: Usuario;
      contratos_config: ContratoConfig[];
    }>('/api/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    });
    if (data.token) {
      setAuthToken(data.token);
    }
    setUser(data.usuario);
    setContratosConfig(data.contratos_config || []);
    return { redirect: data.redirect || '/' };
  };

  const logout = async () => {
    try {
      await apiFetch('/api/logout', { method: 'POST' });
    } finally {
      clearAuthToken();
      setUser(null);
    }
  };

  const hasContrato = (codigo: string) => {
    if (!user) return false;
    if (user.cargo === 'admin') return true;
    return (user.contratos || []).includes(codigo);
  };

  return (
    <AuthContext.Provider value={{ user, contratosConfig, loading, refreshMe, login, logout, hasContrato }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
