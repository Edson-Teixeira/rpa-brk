import React, { useCallback, useEffect, useState } from 'react';
import {
  Calendar,
  ChevronLeft,
  ChevronRight,
  Download,
  Eraser,
  FileSpreadsheet,
  ListChecks,
  Search,
  Users,
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { BaseActions } from '../components/ImportExportControls';
import {
  apiFetch,
  AuditoriaContratoResponse,
  calcularPeriodoPreset,
  DATA_MINIMA_CICLO,
  formatBRL,
  formatInt,
  formatM2,
  formatPct,
  PeriodoPreset,
  withAuthToken,
} from '../lib/api';

interface AuditoriaContratoPageProps {
  slug: 'fiscalizacao' | 'hidrometro' | 'pavimento-operacional';
  titulo: string;
}

type Aba = 'periodo' | 'equipe' | 'bm' | 'os';

const PRESETS: Array<{ id: PeriodoPreset; label: string }> = [
  { id: 'hoje', label: 'Hoje' },
  { id: 'ontem', label: 'Ontem' },
  { id: 'semana', label: 'Semana Atual' },
  { id: '7d', label: '7 dias' },
  { id: 'ciclo_atual', label: 'Ciclo Atual (16–15)' },
  { id: 'ciclo_anterior', label: 'Ciclo Anterior' },
  { id: '30d', label: '30 dias' },
  { id: 'todos', label: 'Todos os Ciclos' },
];

export function AuditoriaContratoPage({ slug, titulo }: AuditoriaContratoPageProps) {
  const cicloInit = calcularPeriodoPreset('ciclo_atual');

  const [preset, setPreset] = useState<PeriodoPreset>('ciclo_atual');
  const [dataInicio, setDataInicio] = useState(cicloInit.inicio);
  const [dataFim, setDataFim] = useState(cicloInit.fim);
  const [agrupamento, setAgrupamento] = useState<'dia' | 'semana' | 'ciclo'>('dia');
  const [equipe, setEquipe] = useState('');
  const [statusFiltro, setStatusFiltro] = useState('todos');
  const [busca, setBusca] = useState('');
  const [incluirVistorias, setIncluirVistorias] = useState<boolean>(true);
  const [pagina, setPagina] = useState(1);
  const [aba, setAba] = useState<Aba>('periodo');

  const [dados, setDados] = useState<AuditoriaContratoResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const buildQuery = useCallback(
    (pg: number, extra?: Record<string, string>) => {
      const params = new URLSearchParams();
      if (dataInicio) params.set('data_inicio', dataInicio);
      if (dataFim) params.set('data_fim', dataFim);
      params.set('agrupamento', agrupamento);
      if (equipe) params.set('equipe', equipe);
      params.set('status', statusFiltro);
      if (busca.trim()) params.set('busca', busca.trim());
      params.set('incluir_vistorias', incluirVistorias ? '1' : '0');
      params.set('pagina', String(pg));
      params.set('por_pagina', '50');
      if (extra) {
        Object.entries(extra).forEach(([k, v]) => params.set(k, v));
      }
      return params.toString();
    },
    [dataInicio, dataFim, agrupamento, equipe, statusFiltro, busca, incluirVistorias]
  );

  const carregar = useCallback(
    async (pg = pagina) => {
      setLoading(true);
      setError('');
      try {
        const qs = buildQuery(pg);
        const res = await apiFetch<AuditoriaContratoResponse>(`/api/auditoria/${slug}?${qs}`);
        setDados(res);
        setPagina(res.paginacao.pagina);
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setLoading(false);
      }
    },
    [buildQuery, pagina, slug]
  );

  useEffect(() => {
    setEquipe('');
    setStatusFiltro('todos');
    setBusca('');
    setIncluirVistorias(true);
    setPagina(1);
    setAba('periodo');
  }, [slug]);

  useEffect(() => {
    carregar(1);
  }, [slug, dataInicio, dataFim, agrupamento, equipe, statusFiltro, incluirVistorias]);

  const aplicarPreset = (p: PeriodoPreset) => {
    setPreset(p);
    const { inicio, fim } = calcularPeriodoPreset(p);
    setDataInicio(inicio);
    setDataFim(fim);
  };

  const limparFiltros = () => {
    setEquipe('');
    setStatusFiltro('todos');
    setBusca('');
    setTimeout(() => carregar(1), 0);
  };

  const exportarCsv = () => {
    const tipoMap: Record<Aba, string> = {
      periodo: 'periodo',
      equipe: 'equipes',
      bm: 'bm',
      os: 'os',
    };
    const qs = buildQuery(1, { tipo: tipoMap[aba] });
    window.open(withAuthToken(`/api/auditoria/${slug}/csv?${qs}`), '_blank');
  };

  const exportarAbaXlsx = () => {
    const tipoMap: Record<Aba, string> = {
      periodo: 'periodo',
      equipe: 'equipes',
      bm: 'bm',
      os: 'os',
    };
    const qs = buildQuery(1, { tipo: tipoMap[aba] });
    window.open(withAuthToken(`/api/auditoria/${slug}/xlsx?${qs}`), '_blank');
  };

  const labelAbaAtiva: Record<Aba, string> = {
    periodo: 'Por Período',
    equipe: 'Por Equipe',
    bm: 'Resumo BM',
    os: 'Ordens de Serviço',
  };

  const abrirPeriodoOS = (ini: string, fim: string) => {
    setPreset('custom');
    setDataInicio(ini);
    setDataFim(fim);
    setAba('os');
  };

  const abrirEquipeOS = (eq: string) => {
    setEquipe(eq);
    setAba('os');
  };

  const r = dados?.resumo;
  const temMetragem = Boolean(dados?.contrato?.tem_metragem);
  const mediaEquipe = r && r.equipes_ativas > 0 ? (r.concluidas / r.equipes_ativas).toFixed(1) : '0';

  return (
    <AppShell
      title={titulo}
      subtitle="Auditoria Operacional & Boletim de Medição (BM)"
      onRefresh={() => carregar(pagina)}
      refreshing={loading}
      actions={
        <BaseActions
          slug={slug}
          tituloContrato={titulo.replace(/^Auditoria ·\s*/, '')}
          exportParams={{
            data_inicio: dataInicio,
            data_fim: dataFim,
            equipe,
            busca: busca.trim(),
          }}
          onImported={() => carregar(1)}
          extraExportLabel={`Exportar Resumo da Aba (${aba.toUpperCase()} .csv)`}
          onExtraExport={exportarCsv}
        />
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

      {/* BLOCO 1 (Disposição Atual): 6 KPIs Principais em Linha */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3">
        <div className="erp-card px-4 py-3">
          <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
            Total de OS
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
            {formatInt(r?.total_os)}
          </div>
          <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
            {formatInt(r?.equipes_ativas)} equipes · {formatInt(r?.dias_ativos)} dias
          </div>
        </div>

        <div className="erp-card px-4 py-3">
          <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--ok)' }}>
            Concluídas
          </div>
          <div className="flex items-baseline gap-2 mt-1">
            <span className="text-xl font-bold mono tabular" style={{ color: 'var(--ok)' }}>
              {formatInt(r?.concluidas)}
            </span>
            <span className="text-xs font-semibold mono" style={{ color: 'var(--ok)' }}>
              {formatPct(r?.taxa_conclusao)}
            </span>
          </div>
          <div className="w-full h-1.5 rounded-full overflow-hidden mt-1.5" style={{ background: 'var(--bar-track)' }}>
            <div className="h-full" style={{ width: `${Math.min(100, r?.taxa_conclusao || 0)}%`, background: 'var(--ok)' }} />
          </div>
        </div>

        <div className="erp-card px-4 py-3">
          <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--err)' }}>
            Não Concluídas
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--err)' }}>
            {formatInt((r?.nao_concluidas || 0) + (r?.outras || 0))}
          </div>
          <div className="text-[11px] mt-0.5 truncate" style={{ color: 'var(--muted)' }}>
            Canc: {formatInt(r?.canceladas)} · Susp: {formatInt(r?.suspensas)} · Pend: {formatInt(r?.pendentes)}
          </div>
        </div>

        <div className="erp-card px-4 py-3">
          <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--accent-soft-text)' }}>
            BM Concluído
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
            {formatBRL(r?.valor_bm_concluido)}
          </div>
          <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
            Ticket médio: {formatBRL(r?.ticket_medio)}
          </div>
        </div>

        <div className="erp-card px-4 py-3">
          <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--warn)' }}>
            Valor Não Concl.
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--warn)' }}>
            {formatBRL(r?.valor_nao_concluido)}
          </div>
          <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
            {formatInt(r?.concluidas_sem_valor)} concluídas sem valor
          </div>
        </div>

        <div className="erp-card px-4 py-3">
          <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
            {temMetragem ? 'Metragem Concluída' : 'Média / Equipe'}
          </div>
          <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
            {temMetragem ? formatM2(r?.metragem_concluida) : mediaEquipe}
          </div>
          <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
            {temMetragem ? 'Total executado no período' : 'OS concluídas por equipe'}
          </div>
        </div>
      </div>

      {/* BLOCO 2 (Disposição Atual): Cartão Completo de Filtros */}
      <section className="erp-card p-4 space-y-3">
        <div
          className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b"
          style={{ borderColor: 'var(--border-subtle)' }}
        >
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="font-semibold flex items-center gap-1 mr-1" style={{ color: 'var(--muted)' }}>
              <Calendar className="w-3.5 h-3.5" />
              Período:
            </span>
            {PRESETS.map((p) => {
              const on = preset === p.id;
              return (
                <button
                  key={p.id}
                  onClick={() => aplicarPreset(p.id)}
                  className="px-2.5 py-1 rounded-md text-xs font-medium border transition cursor-pointer"
                  style={
                    on
                      ? {
                          background: 'var(--accent-soft)',
                          color: 'var(--accent-soft-text)',
                          borderColor: 'var(--accent-soft-border)',
                          fontWeight: 600,
                        }
                      : {
                          background: 'var(--surface-alt)',
                          color: 'var(--text)',
                          borderColor: 'var(--border)',
                        }
                  }
                >
                  {p.label}
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <label
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border cursor-pointer"
              style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
            >
              <input
                type="checkbox"
                checked={incluirVistorias}
                onChange={(e) => setIncluirVistorias(e.target.checked)}
              />
              <span>Incluir Vistorias</span>
            </label>

            <div
              className="flex items-center rounded-md border overflow-hidden"
              style={{ borderColor: 'var(--border)', background: 'var(--surface-alt)' }}
            >
              <span className="text-[11px] font-semibold uppercase px-2" style={{ color: 'var(--muted)' }}>
                Agrupar:
              </span>
              {(['dia', 'semana', 'ciclo'] as const).map((g) => (
                <button
                  key={g}
                  onClick={() => setAgrupamento(g)}
                  className="px-2.5 py-1 text-xs font-medium cursor-pointer"
                  style={
                    agrupamento === g
                      ? { background: 'var(--accent)', color: 'var(--accent-text)', fontWeight: 600 }
                      : { color: 'var(--muted)' }
                  }
                >
                  {g === 'dia' ? 'Dia' : g === 'semana' ? 'Semana' : 'Ciclo'}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-2.5 text-xs items-end">
          <div>
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>
              Data Início
            </label>
            <input
              type="date"
              min={DATA_MINIMA_CICLO}
              value={dataInicio}
              onChange={(e) => {
                setPreset('custom');
                setDataInicio(e.target.value);
              }}
              className="erp-input w-full px-2.5 py-1.5 mono"
            />
          </div>
          <div>
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>
              Data Fim
            </label>
            <input
              type="date"
              min={DATA_MINIMA_CICLO}
              value={dataFim}
              onChange={(e) => {
                setPreset('custom');
                setDataFim(e.target.value);
              }}
              className="erp-input w-full px-2.5 py-1.5 mono"
            />
          </div>
          <div>
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>
              Equipe
            </label>
            <select value={equipe} onChange={(e) => setEquipe(e.target.value)} className="erp-input w-full px-2.5 py-1.5">
              <option value="">Todas as Equipes</option>
              {(dados?.equipes_disponiveis || []).map((eq) => (
                <option key={eq} value={eq}>
                  {eq}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>
              Status (Lista OS)
            </label>
            <select
              value={statusFiltro}
              onChange={(e) => setStatusFiltro(e.target.value)}
              className="erp-input w-full px-2.5 py-1.5"
            >
              <option value="todos">Todos os Status</option>
              <option value="concluidas">Somente Concluídas</option>
              <option value="nao_concluidas">Somente Não Concluídas</option>
              <option value="exceto_concluidas">Todas Não Concluídas (+ Canc/Susp/Pend)</option>
              <option value="outras">Outras (Canc / Susp / Pend)</option>
              <option value="sem_valor">Concluídas sem Valor (Alerta BM)</option>
            </select>
          </div>
          <div className="sm:col-span-2 flex items-end gap-2">
            <div className="flex-1">
              <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>
                Busca (OS, CDC, Equipe, Bairro, Serviço)
              </label>
              <input
                type="text"
                value={busca}
                onChange={(e) => setBusca(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') carregar(1);
                }}
                placeholder="Ex: 23-853..., RMM02..."
                className="erp-input w-full px-3 py-1.5"
              />
            </div>
            <button
              onClick={() => carregar(1)}
              className="erp-btn-primary px-3.5 py-1.5 flex items-center gap-1.5 h-[34px] cursor-pointer"
            >
              <Search className="w-3.5 h-3.5" />
              <span>Filtrar</span>
            </button>
            <button
              onClick={limparFiltros}
              title="Limpar filtros"
              className="erp-btn-secondary px-2.5 py-1.5 h-[34px] cursor-pointer"
            >
              <Eraser className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </section>

      {/* BLOCO 3 (Disposição Atual): 4 Abas de Visualização + Tabelas */}
      <div className="erp-card overflow-hidden">
        <div
          className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-2"
          style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
        >
          <div className="flex flex-wrap items-center gap-1 text-xs">
            {[
              {
                id: 'periodo' as Aba,
                label: `Por Período (${agrupamento === 'dia' ? 'Dia' : agrupamento === 'semana' ? 'Semana' : 'Ciclo'})`,
                icon: <Calendar className="w-3.5 h-3.5" />,
                cnt: dados?.por_periodo?.length ?? 0,
              },
              {
                id: 'equipe' as Aba,
                label: 'Por Equipe',
                icon: <Users className="w-3.5 h-3.5" />,
                cnt: dados?.por_equipe?.length ?? 0,
              },
              {
                id: 'bm' as Aba,
                label: 'Resumo BM',
                icon: <FileSpreadsheet className="w-3.5 h-3.5" />,
                cnt: dados?.bm_servicos?.length ?? 0,
              },
              {
                id: 'os' as Aba,
                label: 'Ordens de Serviço',
                icon: <ListChecks className="w-3.5 h-3.5" />,
                cnt: dados?.paginacao?.total_itens ?? 0,
              },
            ].map((t) => {
              const on = aba === t.id;
              return (
                <button
                  key={t.id}
                  onClick={() => setAba(t.id)}
                  className="shrink-0 px-3 py-1.5 rounded-md font-medium flex items-center gap-1.5 transition cursor-pointer"
                  style={
                    on
                      ? {
                          background: 'var(--surface)',
                          color: 'var(--text-strong)',
                          border: '1px solid var(--accent)',
                          fontWeight: 600,
                        }
                      : {
                          color: 'var(--muted)',
                          border: '1px solid transparent',
                        }
                  }
                >
                  {t.icon}
                  <span>{t.label}</span>
                  <span className="mono text-[11px] opacity-75">({formatInt(t.cnt)})</span>
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-[11px] hidden xl:inline" style={{ color: 'var(--muted)' }}>
              {loading ? 'Atualizando...' : 'Clique numa linha para abrir as OS'}
            </span>
            {(slug === 'fiscalizacao' || slug === 'hidrometro') && (
              <button
                type="button"
                onClick={exportarAbaXlsx}
                title={`Exportar apenas a tabela "${labelAbaAtiva[aba]}" em Excel (.xlsx)`}
                className="erp-btn-primary px-3 py-1.5 text-xs inline-flex items-center gap-1.5 cursor-pointer"
              >
                <Download className="w-3.5 h-3.5" />
                <span>Exportar {labelAbaAtiva[aba]}</span>
              </button>
            )}
          </div>
        </div>

        {/* ABA 1: POR PERÍODO */}
        {aba === 'periodo' && (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs erp-table">
              <thead>
                <tr>
                  <th className="py-2.5 px-4">Período</th>
                  <th className="py-2.5 px-3 text-right">Equipes</th>
                  <th className="py-2.5 px-3 text-right">Total OS</th>
                  <th className="py-2.5 px-3 text-right">Concluídas</th>
                  <th className="py-2.5 px-3 text-right">Não Concl.</th>
                  <th className="py-2.5 px-3 text-right">Outras</th>
                  <th className="py-2.5 px-3 text-right">Taxa</th>
                  {temMetragem && <th className="py-2.5 px-3 text-right">Metragem</th>}
                  <th className="py-2.5 px-4 text-right">BM Concluído</th>
                </tr>
              </thead>
              <tbody className="mono tabular">
                {(dados?.por_periodo || []).map((row) => (
                  <tr
                    key={`${row.data_ini}-${row.data_fim}`}
                    onClick={() => abrirPeriodoOS(row.data_ini, row.data_fim)}
                    className="cursor-pointer"
                  >
                    <td className="py-2.5 px-4 font-sans font-medium" style={{ color: 'var(--text-strong)' }}>
                      {row.label}
                    </td>
                    <td className="py-2.5 px-3 text-right">{row.equipes_ativas}</td>
                    <td className="py-2.5 px-3 text-right">{formatInt(row.total_os)}</td>
                    <td className="py-2.5 px-3 text-right font-semibold" style={{ color: 'var(--ok)' }}>
                      {formatInt(row.concluidas)}
                    </td>
                    <td className="py-2.5 px-3 text-right" style={{ color: 'var(--err)' }}>
                      {formatInt(row.nao_concluidas)}
                    </td>
                    <td className="py-2.5 px-3 text-right">{formatInt(row.outras)}</td>
                    <td className="py-2.5 px-3 text-right">{formatPct(row.taxa_conclusao)}</td>
                    {temMetragem && <td className="py-2.5 px-3 text-right">{formatM2(row.metragem_bm)}</td>}
                    <td className="py-2.5 px-4 text-right font-semibold">{formatBRL(row.valor_bm)}</td>
                  </tr>
                ))}
                {!loading && (dados?.por_periodo || []).length === 0 && (
                  <tr>
                    <td colSpan={9} className="py-10 text-center font-sans" style={{ color: 'var(--muted)' }}>
                      Nenhum dado encontrado para o filtro selecionado.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {/* ABA 2: POR EQUIPE */}
        {aba === 'equipe' && (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs erp-table">
              <thead>
                <tr>
                  <th className="py-2.5 px-4">Equipe</th>
                  <th className="py-2.5 px-3 text-right">Dias</th>
                  <th className="py-2.5 px-3 text-right">Total OS</th>
                  <th className="py-2.5 px-3 text-right">Concluídas</th>
                  <th className="py-2.5 px-3 text-right">Não Concl.</th>
                  <th className="py-2.5 px-3 text-right">Média/Dia</th>
                  <th className="py-2.5 px-3 text-right">Taxa</th>
                  {temMetragem && <th className="py-2.5 px-3 text-right">Metragem</th>}
                  <th className="py-2.5 px-4 text-right">BM Concluído</th>
                </tr>
              </thead>
              <tbody className="mono tabular">
                {(dados?.por_equipe || []).map((row) => (
                  <tr key={row.equipe} onClick={() => abrirEquipeOS(row.equipe)} className="cursor-pointer">
                    <td className="py-2.5 px-4 font-sans font-semibold" style={{ color: 'var(--text-strong)' }}>
                      {row.equipe}
                    </td>
                    <td className="py-2.5 px-3 text-right">{row.dias_ativos}</td>
                    <td className="py-2.5 px-3 text-right">{formatInt(row.total_os)}</td>
                    <td className="py-2.5 px-3 text-right font-semibold" style={{ color: 'var(--ok)' }}>
                      {formatInt(row.concluidas)}
                    </td>
                    <td className="py-2.5 px-3 text-right" style={{ color: 'var(--err)' }}>
                      {formatInt(row.nao_concluidas + row.outras)}
                    </td>
                    <td className="py-2.5 px-3 text-right">{row.media_dia}</td>
                    <td className="py-2.5 px-3 text-right">{formatPct(row.taxa_conclusao)}</td>
                    {temMetragem && <td className="py-2.5 px-3 text-right">{formatM2(row.metragem_bm)}</td>}
                    <td className="py-2.5 px-4 text-right font-semibold">{formatBRL(row.valor_bm)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {/* ABA 3: RESUMO BM POR SERVIÇO */}
        {aba === 'bm' && (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs erp-table">
              <thead>
                <tr>
                  <th className="py-2.5 px-4">Serviço / Habilidade</th>
                  <th className="py-2.5 px-3 text-right">Total OS</th>
                  <th className="py-2.5 px-3 text-right">Concluídas</th>
                  <th className="py-2.5 px-3 text-right">Valor Unit.</th>
                  {temMetragem && <th className="py-2.5 px-3 text-right">Metragem</th>}
                  <th className="py-2.5 px-3 text-right">% BM</th>
                  <th className="py-2.5 px-4 text-right">Subtotal BM</th>
                </tr>
              </thead>
              <tbody className="mono tabular">
                {(dados?.bm_servicos || []).map((row) => (
                  <tr key={row.servico}>
                    <td className="py-2.5 px-4 font-sans font-medium" style={{ color: 'var(--text-strong)' }}>
                      {row.servico}
                    </td>
                    <td className="py-2.5 px-3 text-right">{formatInt(row.total_os)}</td>
                    <td className="py-2.5 px-3 text-right">{formatInt(row.concluidas)}</td>
                    <td className="py-2.5 px-3 text-right">{formatBRL(row.valor_unitario)}</td>
                    {temMetragem && <td className="py-2.5 px-3 text-right">{formatM2(row.metragem_bm)}</td>}
                    <td className="py-2.5 px-3 text-right">{formatPct(row.pct_bm)}</td>
                    <td className="py-2.5 px-4 text-right font-semibold">{formatBRL(row.valor_bm)}</td>
                  </tr>
                ))}
              </tbody>
              {r && (
                <tfoot>
                  <tr
                    className="font-bold mono tabular border-t-2"
                    style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
                  >
                    <td className="py-2.5 px-4 font-sans">TOTAL CONSOLIDADO DO PERÍODO</td>
                    <td className="py-2.5 px-3 text-right">{formatInt(r.total_os)}</td>
                    <td className="py-2.5 px-3 text-right">{formatInt(r.concluidas)}</td>
                    <td className="py-2.5 px-3 text-right">—</td>
                    {temMetragem && <td className="py-2.5 px-3 text-right">{formatM2(r.metragem_concluida)}</td>}
                    <td className="py-2.5 px-3 text-right">100,0%</td>
                    <td className="py-2.5 px-4 text-right">{formatBRL(r.valor_bm_concluido)}</td>
                  </tr>
                </tfoot>
              )}
            </table>
          </div>
        )}

        {/* ABA 4: ORDENS DE SERVIÇO (PAGINADA) */}
        {aba === 'os' && (
          <div>
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs erp-table">
                <thead>
                  <tr>
                    <th className="py-2.5 px-3">Data</th>
                    <th className="py-2.5 px-3">Nº OS</th>
                    <th className="py-2.5 px-3">Equipe</th>
                    <th className="py-2.5 px-3">Serviço / Habilidade</th>
                    <th className="py-2.5 px-3">Bairro / Endereço</th>
                    <th className="py-2.5 px-3">Status</th>
                    {temMetragem && <th className="py-2.5 px-3 text-right">Metragem</th>}
                    <th className="py-2.5 px-3 text-right">Valor BM</th>
                  </tr>
                </thead>
                <tbody>
                  {(dados?.ordens_servico || []).map((os) => {
                    const stStyle =
                      os.status_grupo === 'CONCLUIDA'
                        ? { background: 'var(--ok-bg)', color: 'var(--ok)' }
                        : os.status_grupo === 'SUSPENSA' || os.status_grupo === 'PENDENTE'
                        ? { background: 'var(--warn-bg)', color: 'var(--warn)' }
                        : { background: 'var(--err-bg)', color: 'var(--err)' };
                    return (
                      <tr key={os.id}>
                        <td className="py-2 px-3 mono whitespace-nowrap" style={{ color: 'var(--muted)' }}>
                          {os.data_fmt}
                        </td>
                        <td className="py-2 px-3 mono font-semibold whitespace-nowrap" style={{ color: 'var(--text-strong)' }}>
                          {os.ordem_servico}
                        </td>
                        <td className="py-2 px-3 whitespace-nowrap">{os.equipe}</td>
                        <td className="py-2 px-3">{os.servico_limpo || os.habilidade_trabalho}</td>
                        <td className="py-2 px-3 max-w-[240px] truncate" style={{ color: 'var(--muted)' }} title={os.endereco}>
                          {os.bairro || os.endereco || '—'}
                        </td>
                        <td className="py-2 px-3 whitespace-nowrap">
                          <span className="px-2 py-0.5 rounded text-[11px] font-semibold" style={stStyle}>
                            {os.status_atividade}
                          </span>
                        </td>
                        {temMetragem && <td className="py-2 px-3 mono tabular text-right">{formatM2(os.metragem)}</td>}
                        <td className="py-2 px-3 mono tabular text-right font-semibold">{formatBRL(os.valor_servico)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {dados?.paginacao && (
              <div
                className="px-4 py-2.5 border-t flex items-center justify-between text-xs"
                style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
              >
                <span style={{ color: 'var(--muted)' }}>
                  Página <strong className="mono">{dados.paginacao.pagina}</strong> de{' '}
                  <strong className="mono">{dados.paginacao.total_paginas}</strong> ·{' '}
                  {formatInt(dados.paginacao.total_itens)} OS filtradas
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    disabled={dados.paginacao.pagina <= 1}
                    onClick={() => carregar(dados.paginacao.pagina - 1)}
                    className="erp-btn-secondary px-2.5 py-1 flex items-center gap-1 cursor-pointer disabled:opacity-40"
                  >
                    <ChevronLeft className="w-3.5 h-3.5" /> Anterior
                  </button>
                  <button
                    disabled={dados.paginacao.pagina >= dados.paginacao.total_paginas}
                    onClick={() => carregar(dados.paginacao.pagina + 1)}
                    className="erp-btn-secondary px-2.5 py-1 flex items-center gap-1 cursor-pointer disabled:opacity-40"
                  >
                    Próxima <ChevronRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </AppShell>
  );
}
