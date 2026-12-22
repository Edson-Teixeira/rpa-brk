import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Calendar,
  Check,
  ExternalLink,
  Image as ImageIcon,
  Pencil,
  RotateCcw,
  Search,
  X,
} from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { BaseActions } from '../components/ImportExportControls';
import {
  apiFetch,
  calcularPeriodoPreset,
  DATA_MINIMA_CICLO,
  formatBRL,
  formatInt,
  formatM2,
  formatPct,
  PavimentoAnomaliasResponse,
  PavimentoRegistro,
  PeriodoPreset,
  withAuthToken,
} from '../lib/api';

const PRESETS: Array<{ id: PeriodoPreset; label: string }> = [
  { id: 'hoje', label: 'Hoje' },
  { id: 'ontem', label: 'Ontem' },
  { id: 'semana', label: 'Semana Atual' },
  { id: '7d', label: '7 dias' },
  { id: 'ciclo_atual', label: 'Ciclo Atual (16–15)' },
  { id: 'ciclo_anterior', label: 'Ciclo Anterior' },
  { id: '30d', label: '30 dias' },
  { id: 'todos', label: 'Todo o Histórico' },
];

export function AuditoriaPavimentoPage() {
  const periodoInit = calcularPeriodoPreset('ontem');

  const [preset, setPreset] = useState<PeriodoPreset>('ontem');
  const [dataInicio, setDataInicio] = useState(periodoInit.inicio);
  const [dataFim, setDataFim] = useState(periodoInit.fim);
  const [limPasseio, setLimPasseio] = useState('0');
  const [limMureta, setLimMureta] = useState('0');
  const [busca, setBusca] = useState('');
  const [soConcluidas, setSoConcluidas] = useState(true);
  const [incZeradas, setIncZeradas] = useState(true);
  const [incBaixas, setIncBaixas] = useState(false);
  const [incRevisadas, setIncRevisadas] = useState(false);
  const [apenasPrint, setApenasPrint] = useState(false);
  const [ordenacao, setOrdenacao] = useState<'metragem_desc' | 'metragem_asc' | 'valor_desc' | 'data_desc'>('metragem_desc');
  const [pagina, setPagina] = useState(1);
  const ITENS_POR_PAGINA = 50;

  const [dados, setDados] = useState<PavimentoAnomaliasResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  // Modais
  const [printItem, setPrintItem] = useState<PavimentoRegistro | null>(null);
  const [printTs, setPrintTs] = useState<number>(0);
  const [printMetragem, setPrintMetragem] = useState('');
  const [printObs, setPrintObs] = useState('');
  const [editItem, setEditItem] = useState<PavimentoRegistro | null>(null);
  const [editMetragem, setEditMetragem] = useState('');
  const [editObs, setEditObs] = useState('');
  const [savingRev, setSavingRev] = useState(false);

  const abrirModalPrint = (item: PavimentoRegistro) => {
    setPrintItem(item);
    setPrintTs(Date.now());
    setPrintMetragem(String(item.metragem));
    setPrintObs(item.observacao_revisao || '');
  };

  const carregar = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const p = new URLSearchParams();
      if (preset === 'todos') p.set('todos', '1');
      if (dataInicio) p.set('data_inicio', dataInicio);
      if (dataFim) p.set('data_fim', dataFim);
      p.set('limite_passeio', limPasseio !== '' ? limPasseio : '0');
      p.set('limite_mureta', limMureta !== '' ? limMureta : '0');
      p.set('apenas_concluidas', soConcluidas ? '1' : '0');
      p.set('incluir_zeradas', incZeradas ? '1' : '0');
      p.set('incluir_muito_baixas', incBaixas ? '1' : '0');
      p.set('incluir_revisadas', incRevisadas ? '1' : '0');
      p.set('apenas_com_print', apenasPrint ? '1' : '0');
      if (busca.trim()) p.set('busca', busca.trim());

      const res = await apiFetch<PavimentoAnomaliasResponse>(`/api/pavimento/anomalias?${p.toString()}`);
      setDados(res);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [preset, dataInicio, dataFim, limPasseio, limMureta, soConcluidas, incZeradas, incBaixas, incRevisadas, apenasPrint, busca]);

  useEffect(() => {
    setPagina(1);
    carregar();
  }, [dataInicio, dataFim, limPasseio, limMureta, soConcluidas, incZeradas, incBaixas, incRevisadas, apenasPrint]);

  const aplicarPreset = (p: PeriodoPreset) => {
    setPreset(p);
    const { inicio, fim } = calcularPeriodoPreset(p);
    setDataInicio(inicio);
    setDataFim(fim);
  };

  const registrosOrdenados = useMemo(() => {
    const list = [...(dados?.registros || [])];
    list.sort((a, b) => {
      if (ordenacao === 'metragem_desc') return b.metragem - a.metragem;
      if (ordenacao === 'metragem_asc') return a.metragem - b.metragem;
      if (ordenacao === 'valor_desc') return b.total - a.total;
      return (b.data || '').localeCompare(a.data || '');
    });
    return list;
  }, [dados, ordenacao]);

  const totalPaginas = Math.max(1, Math.ceil(registrosOrdenados.length / ITENS_POR_PAGINA));
  const paginaSegura = Math.min(pagina, totalPaginas);
  const inicioPag = (paginaSegura - 1) * ITENS_POR_PAGINA;
  const registrosPaginados = registrosOrdenados.slice(inicioPag, inicioPag + ITENS_POR_PAGINA);

  const salvarRevisao = async (
    item: PavimentoRegistro,
    statusRevisao: 'APROVADO' | 'CORRIGIDO' | 'PENDENTE',
    metragemCorrigida?: string,
    obs?: string
  ) => {
    setSavingRev(true);
    try {
      await apiFetch('/api/pavimento/revisao', {
        method: 'POST',
        body: JSON.stringify({
          ordem_servico: item.ordem_servico,
          status_revisao: statusRevisao,
          metragem_corrigida: statusRevisao === 'CORRIGIDO' ? metragemCorrigida : null,
          observacao: obs || '',
          registro_id: item.id,
        }),
      });
      setEditItem(null);
      setPrintItem(null);
      await carregar();
    } catch (e) {
      alert((e as Error).message);
    } finally {
      setSavingRev(false);
    }
  };

  const r = dados?.resumo;
  const pctValRisco = r && r.valor_total_periodo > 0 ? (r.valor_risco / r.valor_total_periodo) * 100 : 0;
  const pctValAprov = r && r.valor_total_periodo > 0 ? (r.valor_aprovado / r.valor_total_periodo) * 100 : 0;
  const pctMetRisco = r && r.metragem_total_periodo > 0 ? (r.metragem_risco / r.metragem_total_periodo) * 100 : 0;
  const pctMetAprov = r && r.metragem_total_periodo > 0 ? (r.metragem_aprovada / r.metragem_total_periodo) * 100 : 0;

  return (
    <AppShell
      title="Auditoria de Pavimento Comercial"
      subtitle="Detecção de Anomalias de Metragem, Conferência de Prints e Revisão Protegida"
      onRefresh={carregar}
      refreshing={loading}
      actions={
        <BaseActions
          slug="pavimento-comercial"
          tituloContrato="Pavimento Comercial"
          exportParams={{
            data_inicio: dataInicio,
            data_fim: dataFim,
            busca: busca.trim(),
          }}
          onImported={carregar}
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

      {/* BLOCO 1 (Disposição Atual): 3 Linhas de 3 Cards (OS | Valores | Metragem) */}
      <div className="space-y-2.5">
        {/* Linha 1: OS */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
              OS Totais
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
              {formatInt(r?.total_os_periodo)}
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              Total auditável no período (sem vistorias)
            </div>
          </div>

          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--err)' }}>
              OS em Alerta
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--err)' }}>
              {formatInt(r?.total_alertas_pendentes)}
            </div>
            <div className="text-[11px] mt-0.5 flex flex-wrap gap-x-2" style={{ color: 'var(--muted)' }}>
              <span style={{ color: 'var(--err)' }}>{formatInt(r?.criticos)} críticos</span>
              <span>·</span>
              <span style={{ color: 'var(--warn)' }}>{formatInt(r?.altos)} acima</span>
              <span>·</span>
              <span>{formatInt(r?.zeradas)} zeradas</span>
            </div>
          </div>

          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--ok)' }}>
              OS Aprovadas
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--ok)' }}>
              {formatInt(r?.total_revisadas)}
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              Validadas / protegidas contra sobrescrita
            </div>
          </div>
        </div>

        {/* Linha 2: Valores (R$) */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
              Valor Total
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
              {formatBRL(r?.valor_total_periodo)}
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              Valor acumulado no período
            </div>
          </div>

          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--warn)' }}>
              Valor em Alerta
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--warn)' }}>
              {formatBRL(r?.valor_risco)}
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              {formatPct(pctValRisco)} do valor total
            </div>
          </div>

          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--ok)' }}>
              Valor Aprovado
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--ok)' }}>
              {formatBRL(r?.valor_aprovado)}
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              {formatPct(pctValAprov)} do valor total
            </div>
          </div>
        </div>

        {/* Linha 3: Metragem (m²) */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--muted)' }}>
              Metragem Total
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--text-strong)' }}>
              {formatM2(r?.metragem_total_periodo)}
            </div>
            <div className="text-[11px] mt-0.5 truncate" style={{ color: 'var(--muted)' }}>
              Maior OS: {r?.maior_os || '-'} ({formatM2(r?.maior_metragem)})
            </div>
          </div>

          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--warn)' }}>
              Metragem em Alerta
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--warn)' }}>
              {formatM2(r?.metragem_risco)}
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              {formatPct(pctMetRisco)} da metragem total
            </div>
          </div>

          <div className="erp-card px-4 py-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--ok)' }}>
              Metragem Aprovada
            </div>
            <div className="text-xl font-bold mono tabular mt-1" style={{ color: 'var(--ok)' }}>
              {formatM2(r?.metragem_aprovada)}
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              {formatPct(pctMetAprov)} da metragem total
            </div>
          </div>
        </div>
      </div>

      {/* BLOCO 2 (Disposição Atual): Filtros e Parâmetros */}
      <section className="erp-card p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b" style={{ borderColor: 'var(--border-subtle)' }}>
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="font-semibold flex items-center gap-1 mr-1" style={{ color: 'var(--muted)' }}>
              <Calendar className="w-3.5 h-3.5" /> Período:
            </span>
            {PRESETS.map((p) => {
              const on = preset === p.id;
              return (
                <button
                  key={p.id}
                  onClick={() => aplicarPreset(p.id)}
                  className="px-2.5 py-1 rounded-md text-xs font-medium border cursor-pointer"
                  style={
                    on
                      ? { background: 'var(--accent-soft)', color: 'var(--accent-soft-text)', borderColor: 'var(--accent-soft-border)', fontWeight: 600 }
                      : { background: 'var(--surface-alt)', color: 'var(--text)', borderColor: 'var(--border)' }
                  }
                >
                  {p.label}
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-1.5 text-[11px] mono" style={{ color: 'var(--muted)' }}>
            {(dados?.medias_tipo || []).map((m) => (
              <span
                key={m.tipo}
                className="px-2 py-0.5 rounded border"
                style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
              >
                {m.tipo}: <strong>{Number(m.media || 0).toFixed(2)} m²</strong>
              </span>
            ))}
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 xl:grid-cols-12 gap-2.5 text-xs items-end">
          <div className="xl:col-span-2">
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>Data Início</label>
            <input type="date" min={DATA_MINIMA_CICLO} value={dataInicio} onChange={(e) => { setPreset('custom'); setDataInicio(e.target.value); }} className="erp-input w-full px-2.5 py-1.5 mono" />
          </div>
          <div className="xl:col-span-2">
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>Data Fim</label>
            <input type="date" min={DATA_MINIMA_CICLO} value={dataFim} onChange={(e) => { setPreset('custom'); setDataFim(e.target.value); }} className="erp-input w-full px-2.5 py-1.5 mono" />
          </div>
          <div className="xl:col-span-2">
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>Alerta Passeio/Outros ≥ (m²)</label>
            <input type="number" step="0.5" min="0" value={limPasseio} onChange={(e) => setLimPasseio(e.target.value)} className="erp-input w-full px-2.5 py-1.5 mono" />
          </div>
          <div className="xl:col-span-2">
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>Alerta Mureta ≥ (m²)</label>
            <input type="number" step="0.5" min="0" value={limMureta} onChange={(e) => setLimMureta(e.target.value)} className="erp-input w-full px-2.5 py-1.5 mono" />
          </div>
          <div className="lg:col-span-2 xl:col-span-3">
            <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>Buscar (OS, Equipe, CDC, Serviço)</label>
            <input
              type="text"
              value={busca}
              onChange={(e) => setBusca(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') carregar(); }}
              placeholder="Ex: 23-8573074..."
              className="erp-input w-full px-3 py-1.5"
            />
          </div>
          <div className="xl:col-span-1">
            <button onClick={carregar} className="erp-btn-primary w-full py-1.5 h-[34px] flex items-center justify-center gap-1 cursor-pointer">
              <Search className="w-3.5 h-3.5" />
              <span>Filtrar</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs pt-1">
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={soConcluidas} onChange={(e) => setSoConcluidas(e.target.checked)} />
            <span>Só concluídas</span>
          </label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={incZeradas} onChange={(e) => setIncZeradas(e.target.checked)} />
            <span>Incluir concluídas zeradas (= 0 m²)</span>
          </label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={incBaixas} onChange={(e) => setIncBaixas(e.target.checked)} />
            <span>Incluir muito baixas (&lt; 0,05 m²)</span>
          </label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={incRevisadas} onChange={(e) => setIncRevisadas(e.target.checked)} />
            <span>Mostrar já aprovadas/corrigidas</span>
          </label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={apenasPrint} onChange={(e) => setApenasPrint(e.target.checked)} />
            <span>Somente com print ({formatInt(r?.total_com_print)})</span>
          </label>
        </div>
      </section>

      {/* BLOCO 3 (Disposição Atual): Tabela de Registros Fora do Padrão */}
      <section className="erp-card overflow-hidden">
        <div
          className="px-4 py-3 border-b flex flex-wrap items-center justify-between gap-2"
          style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
        >
          <div className="flex items-baseline gap-2.5">
            <h2 className="text-xs font-bold uppercase tracking-wider" style={{ color: 'var(--text-strong)' }}>
              Registros Fora do Padrão
            </h2>
            <span className="text-xs mono" style={{ color: 'var(--muted)' }}>
              {formatInt(registrosOrdenados.length)} registro(s)
            </span>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <span style={{ color: 'var(--muted)' }}>Ordenar:</span>
            <select
              value={ordenacao}
              onChange={(e) => setOrdenacao(e.target.value as typeof ordenacao)}
              className="erp-input px-2.5 py-1 text-xs"
            >
              <option value="metragem_desc">Metragem: Maior → Menor</option>
              <option value="metragem_asc">Metragem: Menor → Maior</option>
              <option value="valor_desc">Valor BM: Maior → Menor</option>
              <option value="data_desc">Data: Mais recente</option>
            </select>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs erp-table">
            <thead>
              <tr>
                <th className="py-2.5 px-3 whitespace-nowrap">Data</th>
                <th className="py-2.5 px-3 whitespace-nowrap">Nº OS / CDC</th>
                <th className="py-2.5 px-3 whitespace-nowrap">Equipe</th>
                <th className="py-2.5 px-3 whitespace-nowrap">Tipo</th>
                <th className="py-2.5 px-3">Serviço / Alerta</th>
                <th className="py-2.5 px-3 text-right whitespace-nowrap">Metragem</th>
                <th className="py-2.5 px-3 text-right whitespace-nowrap">Total BM</th>
                <th className="py-2.5 px-3 whitespace-nowrap">Revisão</th>
                <th className="py-2.5 px-3 text-right whitespace-nowrap">Ações</th>
              </tr>
            </thead>
            <tbody>
              {registrosPaginados.map((item) => {
                const pendente = !item.validado && item.status_revisao === 'PENDENTE';
                const dataExibida =
                  item.data_formatada ||
                  item.data_fmt ||
                  (item.data ? item.data.split('-').reverse().join('/') : '—');
                const badge =
                  !pendente
                    ? { bg: 'var(--ok-bg)', fg: 'var(--ok)', lbl: item.status_revisao || 'APROVADO' }
                    : item.nivel_alerta === 'CRITICO'
                    ? { bg: 'var(--err-bg)', fg: 'var(--err)', lbl: 'CRÍTICO' }
                    : { bg: 'var(--warn-bg)', fg: 'var(--warn)', lbl: item.nivel_alerta };
                return (
                  <tr key={item.id} className={!pendente ? 'opacity-80' : ''}>
                    <td className="py-2 px-3 mono whitespace-nowrap" style={{ color: 'var(--muted)' }}>
                      {dataExibida}
                    </td>
                    <td className="py-2 px-3 whitespace-nowrap">
                      <div className="mono font-semibold" style={{ color: 'var(--text-strong)' }}>
                        {item.ordem_servico}
                      </div>
                      <div className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
                        CDC: {item.cdc_matricula || '—'}
                      </div>
                    </td>
                    <td className="py-2 px-3 mono whitespace-nowrap">{item.recurso}</td>
                    <td className="py-2 px-3 whitespace-nowrap">
                      <span
                        className="px-2 py-0.5 rounded text-[11px] font-semibold border"
                        style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)', color: 'var(--text)' }}
                      >
                        {item.tipo_pavimento}
                      </span>
                    </td>
                    <td className="py-2 px-3 min-w-[200px]">
                      <div className="font-medium">{item.habilidade_trabalho}</div>
                      <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                        {item.motivo_alerta}
                      </div>
                      {item.observacao_revisao && (
                        <div className="text-[11px] mt-0.5" style={{ color: 'var(--ok)' }}>
                          Obs: {item.observacao_revisao}
                        </div>
                      )}
                    </td>
                    <td
                      className="py-2 px-3 mono tabular text-right font-bold whitespace-nowrap"
                      style={{ color: pendente ? (item.nivel_alerta === 'CRITICO' ? 'var(--err)' : 'var(--warn)') : 'var(--text-strong)' }}
                    >
                      {formatM2(item.metragem)}
                    </td>
                    <td className="py-2 px-3 mono tabular text-right font-semibold whitespace-nowrap">
                      {formatBRL(item.total)}
                    </td>
                    <td className="py-2 px-3 whitespace-nowrap">
                      <span className="px-2 py-0.5 rounded text-[11px] font-semibold" style={{ background: badge.bg, color: badge.fg }}>
                        {badge.lbl}
                      </span>
                    </td>
                    <td className="py-2 px-3 text-right whitespace-nowrap">
                      <div className="inline-flex items-center justify-end gap-1.5">
                        <button
                          type="button"
                          disabled={!item.tem_print}
                          onClick={() => item.tem_print && abrirModalPrint(item)}
                          title={
                            item.tem_print
                              ? 'Ver print de evidência capturado pelo RPA'
                              : 'Sem print salvo localmente em output/prints_metragem/ para esta OS'
                          }
                          className="px-2 py-1 rounded text-[11px] font-semibold inline-flex items-center gap-1 border transition"
                          style={
                            item.tem_print
                              ? {
                                  background: 'var(--accent-soft)',
                                  color: 'var(--accent-soft-text)',
                                  borderColor: 'var(--accent-soft-border)',
                                  cursor: 'pointer',
                                }
                              : {
                                  background: 'var(--surface-alt)',
                                  color: 'var(--muted)',
                                  borderColor: 'var(--border)',
                                  opacity: 0.55,
                                  cursor: 'not-allowed',
                                }
                          }
                        >
                          <ImageIcon className="w-3.5 h-3.5" />
                          <span>Print</span>
                        </button>

                        <button
                          type="button"
                          onClick={() => {
                            setEditItem(item);
                            setEditMetragem(String(item.metragem));
                            setEditObs(item.observacao_revisao || '');
                          }}
                          title="Corrigir metragem e travar como Validado"
                          className="px-2 py-1 rounded text-[11px] font-semibold inline-flex items-center gap-1 border cursor-pointer"
                          style={{
                            background: 'var(--warn-bg)',
                            color: 'var(--warn)',
                            borderColor: 'var(--warn-border)',
                          }}
                        >
                          <Pencil className="w-3.5 h-3.5" />
                          <span>Corrigir</span>
                        </button>

                        {pendente ? (
                          <button
                            type="button"
                            disabled={savingRev}
                            onClick={() => salvarRevisao(item, 'APROVADO')}
                            title="Validar metragem atual (protege contra sobrescrita)"
                            className="px-2 py-1 rounded text-[11px] font-semibold inline-flex items-center gap-1 border cursor-pointer"
                            style={{ background: 'var(--ok-bg)', color: 'var(--ok)', borderColor: 'var(--ok-border)' }}
                          >
                            <Check className="w-3.5 h-3.5" />
                            <span>Validar</span>
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={savingRev}
                            onClick={() => salvarRevisao(item, 'PENDENTE')}
                            title="Remover validação e reabrir para pendente"
                            className="erp-btn-secondary px-2 py-1 text-[11px] inline-flex items-center gap-1 cursor-pointer"
                          >
                            <RotateCcw className="w-3.5 h-3.5" />
                            <span>Reabrir</span>
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
              {!loading && registrosOrdenados.length === 0 && (
                <tr>
                  <td colSpan={9} className="py-10 text-center" style={{ color: 'var(--muted)' }}>
                    Nenhum registro fora do padrão para os filtros selecionados.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        {registrosOrdenados.length > ITENS_POR_PAGINA && (
          <div
            className="px-4 py-2.5 border-t flex items-center justify-between text-xs"
            style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
          >
            <span style={{ color: 'var(--muted)' }}>
              Exibindo <strong className="mono">{inicioPag + 1}–{Math.min(inicioPag + ITENS_POR_PAGINA, registrosOrdenados.length)}</strong> de{' '}
              <strong className="mono">{formatInt(registrosOrdenados.length)}</strong> · Página{' '}
              <strong className="mono">{paginaSegura}/{totalPaginas}</strong>
            </span>
            <div className="flex items-center gap-1.5">
              <button
                disabled={paginaSegura <= 1}
                onClick={() => setPagina((p) => Math.max(1, p - 1))}
                className="erp-btn-secondary px-2.5 py-1 cursor-pointer disabled:opacity-40"
              >
                Anterior
              </button>
              <button
                disabled={paginaSegura >= totalPaginas}
                onClick={() => setPagina((p) => Math.min(totalPaginas, p + 1))}
                className="erp-btn-secondary px-2.5 py-1 cursor-pointer disabled:opacity-40"
              >
                Próxima
              </button>
            </div>
          </div>
        )}
      </section>

      {/* Modal Ver Print + Correção Inline */}
      {printItem && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-2 sm:p-4"
          style={{ background: 'rgba(0,0,0,0.72)' }}
          onClick={(e) => { if (e.target === e.currentTarget) setPrintItem(null); }}
        >
          <div className="erp-card w-[96vw] max-w-[1440px] max-h-[96vh] flex flex-col overflow-hidden">
            <div className="px-5 py-3 border-b flex flex-wrap items-center justify-between gap-2" style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}>
              <div className="min-w-0">
                <div className="text-sm font-bold mono">
                  {printItem.ordem_servico} · Atual: {formatM2(printItem.metragem)} · {formatBRL(printItem.total)}
                </div>
                <div className="text-xs truncate" style={{ color: 'var(--muted)' }}>
                  {printItem.recurso} · {printItem.habilidade_trabalho}
                </div>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <a
                  href={withAuthToken(`/api/pavimento/print?os=${encodeURIComponent(printItem.ordem_servico)}&t=${printTs}`)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="erp-btn-secondary px-3 py-1.5 text-xs inline-flex items-center gap-1.5"
                  title="Abrir imagem original em uma nova aba"
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                  <span>Abrir em nova aba</span>
                </a>
                <button onClick={() => setPrintItem(null)} className="erp-btn-secondary p-1.5 cursor-pointer" title="Fechar">
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            <div className="p-3 sm:p-4 overflow-auto flex-1 flex items-center justify-center" style={{ background: 'var(--bg)' }}>
              <img
                src={withAuthToken(`/api/pavimento/print?os=${encodeURIComponent(printItem.ordem_servico)}&t=${printTs}`)}
                alt={`Print OS ${printItem.ordem_servico}`}
                className="w-full h-auto max-h-[72vh] object-contain rounded border"
                style={{ borderColor: 'var(--border)' }}
              />
            </div>

            {/* Barra de Correção Direta olhando o Print */}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                salvarRevisao(printItem, 'CORRIGIDO', printMetragem, printObs);
              }}
              className="px-5 py-3 border-t flex flex-wrap items-end justify-between gap-3 text-xs"
              style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
            >
              <div className="flex flex-wrap items-end gap-3 flex-1 min-w-[260px]">
                <div className="w-36">
                  <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>
                    Metragem Corrigida (m²)
                  </label>
                  <input
                    required
                    type="number"
                    step="0.01"
                    min="0"
                    value={printMetragem}
                    onChange={(e) => setPrintMetragem(e.target.value)}
                    className="erp-input w-full px-3 py-1.5 mono text-sm font-semibold"
                  />
                </div>

                {printItem.valor > 0 && (
                  <div className="pb-1.5">
                    <div className="text-[11px]" style={{ color: 'var(--muted)' }}>Novo Total BM</div>
                    <div className="mono font-bold text-sm" style={{ color: 'var(--text-strong)' }}>
                      {formatBRL((parseFloat(printMetragem.replace(',', '.')) || 0) * Number(printItem.valor || 0))}
                    </div>
                  </div>
                )}

                <div className="flex-1 min-w-[200px]">
                  <label className="block text-[11px] font-semibold mb-1" style={{ color: 'var(--muted)' }}>
                    Observação da Revisão (opcional)
                  </label>
                  <input
                    type="text"
                    value={printObs}
                    onChange={(e) => setPrintObs(e.target.value)}
                    placeholder="Ex: Conferido no print, ajustado de 2,25 para 1,25"
                    className="erp-input w-full px-3 py-1.5"
                  />
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="submit"
                  disabled={savingRev}
                  className="px-4 py-2 rounded-md text-xs font-semibold inline-flex items-center gap-1.5 border cursor-pointer disabled:opacity-50"
                  style={{ background: 'var(--warn-bg)', color: 'var(--warn)', borderColor: 'var(--warn-border)' }}
                >
                  <Pencil className="w-3.5 h-3.5" />
                  <span>{savingRev ? 'Salvando...' : 'Salvar Correção'}</span>
                </button>
                <button
                  type="button"
                  disabled={savingRev}
                  onClick={() => salvarRevisao(printItem, 'APROVADO')}
                  className="erp-btn-primary px-4 py-2 text-xs inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                >
                  <Check className="w-3.5 h-3.5" />
                  <span>Aprovar Atual ({formatM2(printItem.metragem)})</span>
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal Corrigir Metragem */}
      {editItem && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          style={{ background: 'rgba(0,0,0,0.55)' }}
          onClick={(e) => { if (e.target === e.currentTarget) setEditItem(null); }}
        >
          <div className="erp-card w-full max-w-md overflow-hidden">
            <div className="px-5 py-3.5 border-b flex items-center justify-between" style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}>
              <h3 className="text-sm font-bold mono">Corrigir OS {editItem.ordem_servico}</h3>
              <button onClick={() => setEditItem(null)} className="erp-btn-secondary p-1 cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                salvarRevisao(editItem, 'CORRIGIDO', editMetragem, editObs);
              }}
              className="p-5 space-y-4 text-xs"
            >
              <div>
                <label className="block font-semibold mb-1">Metragem Corrigida (m²)</label>
                <input
                  required
                  type="number"
                  step="0.01"
                  min="0"
                  value={editMetragem}
                  onChange={(e) => setEditMetragem(e.target.value)}
                  className="erp-input w-full px-3 py-2 mono text-sm"
                />
              </div>
              <div>
                <label className="block font-semibold mb-1">Observação da Revisão</label>
                <textarea
                  rows={3}
                  value={editObs}
                  onChange={(e) => setEditObs(e.target.value)}
                  placeholder="Ex: Conferido via print, vírgula digitada incorretamente."
                  className="erp-input w-full px-3 py-2"
                />
              </div>
              <div className="flex justify-end gap-2">
                <button type="button" onClick={() => setEditItem(null)} className="erp-btn-secondary px-4 py-2 cursor-pointer">Cancelar</button>
                <button type="submit" disabled={savingRev} className="erp-btn-primary px-4 py-2 cursor-pointer">Salvar Correção</button>
              </div>
            </form>
          </div>
        </div>
      )}

    </AppShell>
  );
}
