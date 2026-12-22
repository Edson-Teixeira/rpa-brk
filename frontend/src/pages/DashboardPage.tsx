import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  CloudUpload,
  Database,
  Play,
  Terminal,
  X,
  XCircle,
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { apiFetch, DashboardStatus, formatInt } from '../lib/api';

export function DashboardPage() {
  const [status, setStatus] = useState<DashboardStatus | null>(null);
  const [logs, setLogs] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [execModalOpen, setExecModalOpen] = useState(false);

  const [execData, setExecData] = useState('ontem');
  const [execDataCustom, setExecDataCustom] = useState('');
  const [execModulo, setExecModulo] = useState('all');
  const [execBusy, setExecBusy] = useState(false);
  const [execMsg, setExecMsg] = useState('');
  const [syncBusy, setSyncBusy] = useState(false);
  const [syncFeedback, setSyncFeedback] = useState<{ ok: boolean; msg: string } | null>(null);

  const carregar = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [st, lg] = await Promise.all([
        apiFetch<DashboardStatus>('/api/status'),
        apiFetch<string>('/api/logs?linhas=150'),
      ]);
      setStatus(st);
      setLogs(typeof lg === 'string' ? lg : String(lg));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    carregar();
    const id = setInterval(carregar, 15000);
    return () => clearInterval(id);
  }, [carregar]);

  const handleSyncNuvem = async () => {
    setSyncBusy(true);
    setSyncFeedback(null);
    try {
      const res = await apiFetch<{ sucesso: boolean; mensagem: string }>('/api/sync-nuvem', {
        method: 'POST',
      });
      setSyncFeedback({ ok: res.sucesso, msg: res.mensagem });
      setTimeout(() => {
        carregar();
      }, 600);
    } catch (err) {
      setSyncFeedback({ ok: false, msg: (err as Error).message });
    } finally {
      setSyncBusy(false);
    }
  };

  const handleExecutar = async (e: React.FormEvent) => {
    e.preventDefault();
    setExecBusy(true);
    setExecMsg('');
    try {
      const alvo = execData === 'custom' ? execDataCustom : execData;
      const res = await apiFetch<{ sucesso: boolean; mensagem: string }>('/api/executar', {
        method: 'POST',
        body: JSON.stringify({ data: alvo, modulo: execModulo }),
      });
      setExecMsg(res.mensagem);
      setTimeout(() => {
        setExecModalOpen(false);
        setExecMsg('');
        carregar();
      }, 900);
    } catch (err) {
      setExecMsg((err as Error).message);
    } finally {
      setExecBusy(false);
    }
  };

  const banco = status?.banco_atual || { fiscalizacao: 0, hidrometria: 0, pavimento_comercial: 0 };
  const totalBanco = banco.fiscalizacao + banco.hidrometria + banco.pavimento_comercial;

  return (
    <AppShell
      title="Painel de Controle RPA"
      subtitle="Monitoramento de Coletas, Agendamento e Base Consolidada"
      onRefresh={carregar}
      refreshing={loading}
      actions={
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleSyncNuvem}
            disabled={status?.is_running || syncBusy || status?.cloud_sync_configured === false}
            title={
              status?.cloud_sync_configured === false
                ? 'Configure as variáveis CLOUD_* no .env para habilitar o sync'
                : 'Espelhar as 4 bases no PostgreSQL da nuvem via túnel SSH'
            }
            className="px-3 py-1.5 rounded-md text-xs font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            style={{
              background: 'rgba(255,255,255,0.16)',
              color: '#FFFFFF',
              border: '1px solid rgba(255,255,255,0.28)',
            }}
          >
            <CloudUpload className="w-3.5 h-3.5" />
            <span>
              {status?.is_running && status?.job_info?.modulo === 'sync'
                ? 'Sincronizando...'
                : syncBusy
                ? 'Iniciando...'
                : 'Sincronizar Nuvem'}
            </span>
          </button>
          <button
            onClick={() => setExecModalOpen(true)}
            disabled={status?.is_running}
            className="px-3 py-1.5 rounded-md text-xs font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            style={{ background: 'var(--accent-2)', color: '#FFFFFF' }}
          >
            <Play className="w-3.5 h-3.5" />
            <span>{status?.is_running && status?.job_info?.modulo !== 'sync' ? 'Em Execução...' : 'Executar RPA'}</span>
          </button>
        </div>
      }
    >
      {error && (
        <div
          className="px-4 py-3 rounded-lg text-xs font-medium border"
          style={{ background: 'var(--err-bg)', color: 'var(--err)', borderColor: 'var(--err-border)' }}
        >
          {error}
        </div>
      )}

      {syncFeedback && (
        <div
          className="px-4 py-2.5 rounded-lg text-xs font-medium border flex items-center justify-between gap-2"
          style={
            syncFeedback.ok
              ? { background: 'var(--ok-bg)', color: 'var(--ok)', borderColor: 'var(--ok-border)' }
              : { background: 'var(--err-bg)', color: 'var(--err)', borderColor: 'var(--err-border)' }
          }
        >
          <span>{syncFeedback.msg}</span>
          <button type="button" onClick={() => setSyncFeedback(null)} className="cursor-pointer opacity-80 hover:opacity-100">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Linha 1: Status Operacional (Disposição Atual) */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="erp-card p-4">
          <div className="flex items-center justify-between text-xs" style={{ color: 'var(--muted)' }}>
            <span className="font-semibold uppercase tracking-wide">Status do Robô</span>
            <span
              className="w-2.5 h-2.5 rounded-full"
              style={{ background: status?.is_running ? 'var(--warn)' : 'var(--ok)' }}
            />
          </div>
          <div className="text-lg font-bold mt-1.5" style={{ color: 'var(--text-strong)' }}>
            {status?.is_running ? 'Executando Coleta' : 'Ocioso / Pronto'}
          </div>
          <div className="text-xs mt-1 mono" style={{ color: 'var(--muted)' }}>
            {status?.is_running
              ? `${status.job_info?.modulo || 'all'} · ${status.job_info?.data_alvo || '-'}`
              : 'Agendador 09h–18h (hoje) e 01h (ontem)'}
          </div>
        </div>

        <div className="erp-card p-4">
          <div className="flex items-center justify-between text-xs" style={{ color: 'var(--muted)' }}>
            <span className="font-semibold uppercase tracking-wide">Próximo Disparo</span>
            <Clock className="w-4 h-4" />
          </div>
          <div className="text-lg font-bold mono tabular mt-1.5" style={{ color: 'var(--text-strong)' }}>
            {status?.proximo_disparo?.data_hora || '—'}
          </div>
          <div className="text-xs mt-1" style={{ color: 'var(--muted)' }}>
            {status?.proximo_disparo
              ? `${status.proximo_disparo.cron} (${status.proximo_disparo.tempo_restante})`
              : 'Calculando...'}
          </div>
        </div>

        <div className="erp-card p-4">
          <div className="flex items-center justify-between text-xs" style={{ color: 'var(--muted)' }}>
            <span className="font-semibold uppercase tracking-wide">Última Execução</span>
            {status?.ultimo_disparo?.status === 'SUCESSO' ? (
              <CheckCircle2 className="w-4 h-4" style={{ color: 'var(--ok)' }} />
            ) : (
              <XCircle className="w-4 h-4" style={{ color: 'var(--muted)' }} />
            )}
          </div>
          <div className="text-lg font-bold mono tabular mt-1.5" style={{ color: 'var(--text-strong)' }}>
            {status?.ultimo_disparo?.execucao_formatada || '—'}
          </div>
          <div className="text-xs mt-1" style={{ color: 'var(--muted)' }}>
            {status?.ultimo_disparo
              ? `${status.ultimo_disparo.modulo} · ${status.ultimo_disparo.status} (${status.ultimo_disparo.duracao}s)`
              : 'Sem histórico recente'}
          </div>
        </div>

        <Link
          to="/auditoria-pavimento"
          className="erp-card p-4 block transition hover:opacity-95"
          style={{
            borderColor: (status?.anomalias_pavimento_recentes || 0) > 0 ? 'var(--warn-border)' : 'var(--border)',
          }}
        >
          <div className="flex items-center justify-between text-xs" style={{ color: 'var(--warn)' }}>
            <span className="font-semibold uppercase tracking-wide">Anomalias Pavimento (30d)</span>
            <AlertTriangle className="w-4 h-4" />
          </div>
          <div className="text-lg font-bold mono tabular mt-1.5" style={{ color: 'var(--warn)' }}>
            {formatInt(status?.anomalias_pavimento_recentes)}
          </div>
          <div className="text-xs mt-1" style={{ color: 'var(--muted)' }}>
            Clique para abrir Auditoria de Pavimento →
          </div>
        </Link>
      </div>

      {/* Linha 2: Volume Consolidado no PostgreSQL */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="erp-card p-4">
          <div className="flex items-center justify-between text-xs" style={{ color: 'var(--muted)' }}>
            <span className="font-semibold uppercase tracking-wide">Total no Banco</span>
            <Database className="w-4 h-4" />
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
            {formatInt(totalBanco)}
          </div>
          <div className="text-xs mt-0.5" style={{ color: 'var(--muted)' }}>
            Registros consolidados (PostgreSQL)
          </div>
        </div>

        <Link to="/auditoria-fiscalizacao" className="erp-card p-4 block">
          <div className="text-xs font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
            Base Fiscalização
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
            {formatInt(banco.fiscalizacao)}
          </div>
          <div className="text-xs mt-0.5" style={{ color: 'var(--accent-soft-text)' }}>
            Abrir Auditoria & BM →
          </div>
        </Link>

        <Link to="/auditoria-hidrometro" className="erp-card p-4 block">
          <div className="text-xs font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
            Base Hidrometria
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
            {formatInt(banco.hidrometria)}
          </div>
          <div className="text-xs mt-0.5" style={{ color: 'var(--accent-soft-text)' }}>
            Abrir Auditoria & BM →
          </div>
        </Link>

        <Link to="/auditoria-pavimento" className="erp-card p-4 block">
          <div className="text-xs font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
            Base Pavimento Comercial
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
            {formatInt(banco.pavimento_comercial)}
          </div>
          <div className="text-xs mt-0.5" style={{ color: 'var(--accent-soft-text)' }}>
            Abrir Conferência & Prints →
          </div>
        </Link>
      </div>

      {/* Linha 3: Histórico de Execuções + Logs Ao Vivo */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <div className="xl:col-span-7 erp-card overflow-hidden flex flex-col">
          <div
            className="px-4 py-3 border-b flex items-center justify-between"
            style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
          >
            <h2 className="text-xs font-bold uppercase tracking-wider" style={{ color: 'var(--text-strong)' }}>
              Histórico de Execuções (Últimas 30)
            </h2>
            <span className="text-xs mono" style={{ color: 'var(--muted)' }}>
              {status?.historico?.length || 0} registros
            </span>
          </div>
          <div className="overflow-x-auto max-h-[420px] overflow-y-auto">
            <table className="w-full text-left border-collapse text-xs erp-table">
              <thead className="sticky top-0">
                <tr>
                  <th className="py-2.5 px-3">Execução</th>
                  <th className="py-2.5 px-3">Alvo</th>
                  <th className="py-2.5 px-3">Módulo</th>
                  <th className="py-2.5 px-3 text-right">Fisc</th>
                  <th className="py-2.5 px-3 text-right">Hidro</th>
                  <th className="py-2.5 px-3 text-right">Pav</th>
                  <th className="py-2.5 px-3 text-right">Duração</th>
                  <th className="py-2.5 px-3">Status</th>
                </tr>
              </thead>
              <tbody className="mono tabular">
                {(status?.historico || []).map((h) => (
                  <tr key={h.id}>
                    <td className="py-2 px-3 whitespace-nowrap">{h.execucao_formatada}</td>
                    <td className="py-2 px-3 whitespace-nowrap">{h.data_alvo_formatada || '-'}</td>
                    <td className="py-2 px-3 font-sans">{h.modulo}</td>
                    <td className="py-2 px-3 text-right">{h.fiscalizacao_linhas}</td>
                    <td className="py-2 px-3 text-right">{h.hidrometria_linhas}</td>
                    <td className="py-2 px-3 text-right">{h.pavimento_comercial_linhas}</td>
                    <td className="py-2 px-3 text-right">{h.duracao}s</td>
                    <td className="py-2 px-3 font-sans">
                      <span
                        className="px-2 py-0.5 rounded text-[11px] font-semibold"
                        style={
                          (h.status || '').toUpperCase().includes('SUCESSO')
                            ? { background: 'var(--ok-bg)', color: 'var(--ok)' }
                            : { background: 'var(--err-bg)', color: 'var(--err)' }
                        }
                      >
                        {h.status}
                      </span>
                    </td>
                  </tr>
                ))}
                {!loading && (status?.historico || []).length === 0 && (
                  <tr>
                    <td colSpan={8} className="py-8 text-center font-sans" style={{ color: 'var(--muted)' }}>
                      Nenhuma execução registrada.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="xl:col-span-5 erp-card overflow-hidden flex flex-col">
          <div
            className="px-4 py-3 border-b flex items-center justify-between"
            style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
          >
            <h2 className="text-xs font-bold uppercase tracking-wider flex items-center gap-1.5" style={{ color: 'var(--text-strong)' }}>
              <Terminal className="w-3.5 h-3.5" />
              <span>Logs do Robô (execucao.log)</span>
            </h2>
            <span className="text-[11px] mono" style={{ color: 'var(--muted)' }}>
              Auto-refresh 15s
            </span>
          </div>
          <pre
            className="flex-1 p-3.5 text-[11px] mono leading-relaxed overflow-auto max-h-[420px] m-0 whitespace-pre-wrap"
            style={{ background: 'var(--log-bg)', color: 'var(--log-text)' }}
          >
            {logs || 'Carregando logs...'}
          </pre>
        </div>
      </div>

      {/* Modal Disparo Manual */}
      {execModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          style={{ background: 'rgba(0,0,0,0.55)' }}
          onClick={(e) => {
            if (e.target === e.currentTarget) setExecModalOpen(false);
          }}
        >
          <div className="erp-card w-full max-w-md overflow-hidden">
            <div
              className="px-5 py-3.5 border-b flex items-center justify-between"
              style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
            >
              <h3 className="text-sm font-bold" style={{ color: 'var(--text-strong)' }}>
                Disparo Manual de Coleta RPA
              </h3>
              <button onClick={() => setExecModalOpen(false)} className="erp-btn-secondary p-1 cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleExecutar} className="p-5 space-y-4 text-xs">
              {execMsg && (
                <div
                  className="p-2.5 rounded border font-medium"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent-soft-text)', borderColor: 'var(--accent-soft-border)' }}
                >
                  {execMsg}
                </div>
              )}
              <div>
                <label className="block font-semibold mb-1">Data Alvo</label>
                <select value={execData} onChange={(e) => setExecData(e.target.value)} className="erp-input w-full px-3 py-2">
                  <option value="ontem">Ontem (D-1 · Definitiva)</option>
                  <option value="hoje">Hoje (D-0 · Parcial)</option>
                  <option value="custom">Data específica (DD/MM/AAAA)</option>
                </select>
              </div>
              {execData === 'custom' && (
                <div>
                  <label className="block font-semibold mb-1">Informe a Data</label>
                  <input
                    required
                    placeholder="DD/MM/AAAA"
                    value={execDataCustom}
                    onChange={(e) => setExecDataCustom(e.target.value)}
                    className="erp-input w-full px-3 py-2 mono"
                  />
                </div>
              )}
              <div>
                <label className="block font-semibold mb-1">Módulo</label>
                <select value={execModulo} onChange={(e) => setExecModulo(e.target.value)} className="erp-input w-full px-3 py-2">
                  <option value="all">Todos os Módulos</option>
                  <option value="fiscalizacao">Fiscalização</option>
                  <option value="hidrometria">Hidrometria</option>
                  <option value="pavimento_comercial">Pavimento Comercial</option>
                  <option value="sync">Apenas Sincronizar Nuvem (4 bases)</option>
                </select>
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button type="button" onClick={() => setExecModalOpen(false)} className="erp-btn-secondary px-4 py-2 cursor-pointer">
                  Cancelar
                </button>
                <button type="submit" disabled={execBusy} className="erp-btn-primary px-4 py-2 cursor-pointer disabled:opacity-50">
                  {execBusy ? 'Iniciando...' : 'Iniciar Coleta'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </AppShell>
  );
}
