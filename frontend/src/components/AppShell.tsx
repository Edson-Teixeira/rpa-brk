import React, { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  ClipboardCheck,
  Gauge,
  LogOut,
  Moon,
  RefreshCw,
  HardHat,
  Ruler,
  Shield,
  Sun,
  Users,
} from 'lucide-react';
import { useAuth } from '../lib/auth';
import { useTheme } from '../lib/theme';
import { UsersModal } from './UsersModal';

interface AppShellProps {
  title: string;
  subtitle?: string;
  onRefresh?: () => void;
  refreshing?: boolean;
  actions?: React.ReactNode;
  children: React.ReactNode;
}

function getContratoIcon(codigo: string) {
  switch (codigo) {
    case 'fiscalizacao':
      return <ClipboardCheck className="w-3.5 h-3.5" />;
    case 'hidrometro':
      return <Gauge className="w-3.5 h-3.5" />;
    case 'pavimento_operacional':
      return <HardHat className="w-3.5 h-3.5" />;
    case 'pavimento_comercial':
      return <Ruler className="w-3.5 h-3.5" />;
    default:
      return <ClipboardCheck className="w-3.5 h-3.5" />;
  }
}

export function AppShell({ title, subtitle, onRefresh, refreshing, actions, children }: AppShellProps) {
  const { user, contratosConfig, logout, hasContrato } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const location = useLocation();
  const navigate = useNavigate();
  const [usersOpen, setUsersOpen] = useState(false);

  const isAdmin = user?.cargo === 'admin';
  const acessiveis = contratosConfig.filter((c) => hasContrato(c.codigo));

  const handleLogout = async () => {
    await logout();
    navigate('/login');
  };

  return (
    <div className="min-h-screen flex flex-col">
      {/* Faixa 1: Cabeçalho Institucional (Estilo 05 Light Navy / Estilo 04 Dark Carbon) */}
      <header
        className="sticky top-0 z-40 border-b"
        style={{
          background: 'var(--header-bg)',
          color: 'var(--header-text)',
          borderColor: 'var(--header-border)',
        }}
      >
        <div className="max-w-[1600px] mx-auto px-4 sm:px-6 h-14 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <Link
              to={isAdmin ? '/' : acessiveis[0]?.rota || '/'}
              className="flex items-center gap-2.5 shrink-0"
            >
              <span
                className="w-8 h-8 rounded-md flex items-center justify-center font-bold text-xs tracking-wider"
                style={{
                  background: theme === 'dark' ? '#182433' : 'rgba(255,255,255,0.16)',
                  color: theme === 'dark' ? '#38BDF8' : '#FFFFFF',
                  border: theme === 'dark' ? '1px solid #263A52' : '1px solid rgba(255,255,255,0.2)',
                }}
              >
                SGA
              </span>
              <div className="min-w-0">
                <div className="text-sm font-bold leading-tight truncate">{title}</div>
                {subtitle && (
                  <div className="text-[11px] truncate" style={{ color: 'var(--header-muted)' }}>
                    {subtitle}
                  </div>
                )}
              </div>
            </Link>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {actions}

            {onRefresh && (
              <button
                onClick={onRefresh}
                disabled={refreshing}
                title="Atualizar dados"
                className="px-2.5 py-1.5 rounded-md text-xs font-medium flex items-center gap-1.5 transition cursor-pointer"
                style={{
                  background: 'rgba(255,255,255,0.1)',
                  color: 'var(--header-text)',
                  border: '1px solid rgba(255,255,255,0.14)',
                }}
              >
                <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? 'animate-spin' : ''}`} />
                <span className="hidden sm:inline">Atualizar</span>
              </button>
            )}

            {/* Toggle Light (05) / Dark (04) */}
            <button
              onClick={toggleTheme}
              title={theme === 'light' ? 'Alternar para Modo Dark (Command Center)' : 'Alternar para Modo Light (ERP Moderno)'}
              className="px-2.5 py-1.5 rounded-md text-xs font-medium flex items-center gap-1.5 transition cursor-pointer"
              style={{
                background: 'rgba(255,255,255,0.1)',
                color: 'var(--header-text)',
                border: '1px solid rgba(255,255,255,0.14)',
              }}
            >
              {theme === 'light' ? <Moon className="w-3.5 h-3.5" /> : <Sun className="w-3.5 h-3.5" />}
              <span className="hidden md:inline">{theme === 'light' ? 'Dark' : 'Light'}</span>
            </button>

            {isAdmin && (
              <button
                onClick={() => setUsersOpen(true)}
                className="px-2.5 py-1.5 rounded-md text-xs font-medium flex items-center gap-1.5 transition cursor-pointer"
                style={{
                  background: 'rgba(255,255,255,0.1)',
                  color: 'var(--header-text)',
                  border: '1px solid rgba(255,255,255,0.14)',
                }}
              >
                <Users className="w-3.5 h-3.5" />
                <span className="hidden lg:inline">Usuários</span>
              </button>
            )}

            {user && (
              <div
                className="hidden xl:flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs"
                style={{
                  background: 'rgba(255,255,255,0.08)',
                  border: '1px solid rgba(255,255,255,0.12)',
                }}
              >
                <Shield className="w-3.5 h-3.5 opacity-80" />
                <span className="font-semibold">{user.nome || user.username}</span>
                <span className="uppercase text-[10px] opacity-75 px-1.5 py-0.5 rounded bg-white/10">
                  {user.cargo}
                </span>
              </div>
            )}

            <button
              onClick={handleLogout}
              title="Sair"
              className="px-2.5 py-1.5 rounded-md text-xs font-medium flex items-center gap-1.5 transition cursor-pointer"
              style={{
                background: 'rgba(225, 29, 72, 0.2)',
                color: '#FFE4E6',
                border: '1px solid rgba(251, 113, 133, 0.35)',
              }}
            >
              <LogOut className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">Sair</span>
            </button>
          </div>
        </div>

        {/* Faixa 2: Barra de Contratos (Disposição Atual) */}
        <nav
          className="border-t"
          style={{
            background: 'var(--surface)',
            borderColor: 'var(--border)',
            color: 'var(--text)',
          }}
        >
          <div className="max-w-[1600px] mx-auto px-4 sm:px-6 py-2 flex items-center gap-1.5 overflow-x-auto text-xs">
            {isAdmin && (
              <Link
                to="/"
                className="shrink-0 px-3 py-1.5 rounded-md font-medium flex items-center gap-1.5 transition"
                style={
                  location.pathname === '/'
                    ? {
                        background: 'var(--accent)',
                        color: 'var(--accent-text)',
                      }
                    : {
                        background: 'var(--surface-alt)',
                        color: 'var(--text)',
                        border: '1px solid var(--border)',
                      }
                }
              >
                <Activity className="w-3.5 h-3.5" />
                <span>Painel RPA</span>
              </Link>
            )}

            {acessiveis.map((c) => {
              const active = location.pathname === c.rota;
              return (
                <Link
                  key={c.codigo}
                  to={c.rota}
                  className="shrink-0 px-3 py-1.5 rounded-md font-medium flex items-center gap-1.5 transition"
                  style={
                    active
                      ? {
                          background: 'var(--accent)',
                          color: 'var(--accent-text)',
                        }
                      : {
                          background: 'var(--surface-alt)',
                          color: 'var(--text)',
                          border: '1px solid var(--border)',
                        }
                  }
                >
                  {getContratoIcon(c.codigo)}
                  <span>{c.nome_curto || c.nome}</span>
                </Link>
              );
            })}
          </div>
        </nav>
      </header>

      {/* Conteúdo Principal */}
      <main className="flex-1 w-full max-w-[1600px] mx-auto px-4 sm:px-6 py-5 space-y-4">
        {children}
      </main>

      {isAdmin && usersOpen && <UsersModal onClose={() => setUsersOpen(false)} />}
    </div>
  );
}
