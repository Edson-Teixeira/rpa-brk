import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Lock, Moon, Sun, User } from 'lucide-react';
import { useAuth } from '../lib/auth';
import { useTheme } from '../lib/theme';

export function LoginPage() {
  const { login } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const navigate = useNavigate();

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      const { redirect } = await login(username.trim(), password);
      navigate(redirect || '/', { replace: true });
    } catch (err) {
      setError((err as Error).message || 'Falha ao autenticar.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen flex flex-col">
      {/* Faixa superior corporativa */}
      <div
        className="h-12 px-5 flex items-center justify-between border-b"
        style={{
          background: 'var(--header-bg)',
          color: 'var(--header-text)',
          borderColor: 'var(--header-border)',
        }}
      >
        <div className="flex items-center gap-2 text-xs font-bold tracking-wide">
          <span>SGA</span>
          <span className="opacity-40">|</span>
          <span className="font-medium opacity-90">Plataforma RPA & Auditoria de BM</span>
        </div>
        <button
          onClick={toggleTheme}
          className="px-2.5 py-1 rounded text-xs font-medium flex items-center gap-1.5 cursor-pointer"
          style={{ background: 'rgba(255,255,255,0.1)', border: '1px solid rgba(255,255,255,0.15)' }}
        >
          {theme === 'light' ? <Moon className="w-3.5 h-3.5" /> : <Sun className="w-3.5 h-3.5" />}
          <span>{theme === 'light' ? 'Modo Dark' : 'Modo Light'}</span>
        </button>
      </div>

      {/* Formulário central sóbrio */}
      <div className="flex-1 flex items-center justify-center p-4">
        <div className="erp-card w-full max-w-sm overflow-hidden">
          <div
            className="px-6 py-4 border-b"
            style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
          >
            <h1 className="text-base font-bold" style={{ color: 'var(--text-strong)' }}>
              Acesso ao Sistema
            </h1>
            <p className="text-xs mt-0.5" style={{ color: 'var(--muted)' }}>
              Informe suas credenciais corporativas para continuar.
            </p>
          </div>

          <form onSubmit={handleSubmit} className="p-6 space-y-4">
            {error && (
              <div
                className="px-3 py-2.5 rounded-md text-xs font-medium border"
                style={{
                  background: 'var(--err-bg)',
                  color: 'var(--err)',
                  borderColor: 'var(--err-border)',
                }}
              >
                {error}
              </div>
            )}

            <div className="space-y-1.5">
              <label className="block text-xs font-semibold" style={{ color: 'var(--text)' }}>
                Usuário
              </label>
              <div className="relative">
                <User
                  className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2"
                  style={{ color: 'var(--muted)' }}
                />
                <input
                  type="text"
                  required
                  autoFocus
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="Ex: admin"
                  className="erp-input w-full pl-9 pr-3 py-2 text-sm"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <label className="block text-xs font-semibold" style={{ color: 'var(--text)' }}>
                Senha
              </label>
              <div className="relative">
                <Lock
                  className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2"
                  style={{ color: 'var(--muted)' }}
                />
                <input
                  type="password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••"
                  className="erp-input w-full pl-9 pr-3 py-2 text-sm"
                />
              </div>
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="erp-btn-primary w-full py-2.5 text-sm cursor-pointer disabled:opacity-60"
            >
              {submitting ? 'Autenticando...' : 'Entrar'}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
