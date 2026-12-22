import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronDown, Download, FileSpreadsheet, History, Upload, X } from 'lucide-react';
import { apiFetch, withAuthToken } from '../lib/api';

interface ImportLogItem {
  id: number;
  usuario_nome: string;
  nome_arquivo: string;
  total_linhas: number;
  linhas_substituidas: number;
  linhas_preservadas: number;
  data_referencia_fmt?: string;
  acao: string;
  status: string;
  mensagem: string;
  criado_em_fmt: string;
}

interface BaseActionsProps {
  slug: 'fiscalizacao' | 'hidrometro' | 'pavimento-operacional' | 'pavimento-comercial';
  tituloContrato: string;
  exportParams: Record<string, string>;
  onImported: () => void;
  extraExportLabel?: string;
  onExtraExport?: () => void;
}

export function BaseActions({
  slug,
  tituloContrato,
  exportParams,
  onImported,
  extraExportLabel,
  onExtraExport,
}: BaseActionsProps) {
  const [importOpen, setImportOpen] = useState(false);
  const [exportMenuOpen, setExportMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setExportMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  const triggerExport = (formato: 'xlsx' | 'csv') => {
    const qs = new URLSearchParams({ formato });
    Object.entries(exportParams).forEach(([k, v]) => {
      if (v) qs.set(k, v);
    });
    window.open(withAuthToken(`/api/bases/${slug}/exportar?${qs.toString()}`), '_blank');
    setExportMenuOpen(false);
  };

  return (
    <>
      <button
        type="button"
        onClick={() => setImportOpen(true)}
        className="px-2.5 py-1.5 rounded-md text-xs font-semibold flex items-center gap-1.5 cursor-pointer"
        style={{
          background: 'rgba(255,255,255,0.14)',
          color: '#FFFFFF',
          border: '1px solid rgba(255,255,255,0.2)',
        }}
      >
        <Upload className="w-3.5 h-3.5" />
        <span className="hidden sm:inline">Importar Base</span>
      </button>

      <div className="relative" ref={menuRef}>
        <button
          type="button"
          onClick={() => setExportMenuOpen((v) => !v)}
          className="px-2.5 py-1.5 rounded-md text-xs font-semibold flex items-center gap-1.5 cursor-pointer"
          style={{
            background: 'rgba(255,255,255,0.18)',
            color: '#FFFFFF',
            border: '1px solid rgba(255,255,255,0.24)',
          }}
        >
          <Download className="w-3.5 h-3.5" />
          <span className="hidden sm:inline">Exportar Base</span>
          <ChevronDown className="w-3 h-3 opacity-80" />
        </button>

        {exportMenuOpen && (
          <div
            className="absolute right-0 mt-1.5 w-56 rounded-lg border shadow-lg py-1 z-50 text-xs"
            style={{
              background: 'var(--surface)',
              borderColor: 'var(--border)',
              color: 'var(--text)',
            }}
          >
            <button
              type="button"
              onClick={() => triggerExport('xlsx')}
              className="w-full px-3.5 py-2 text-left flex items-center gap-2 cursor-pointer hover:opacity-90"
              style={{ background: 'transparent' }}
              onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--surface-hover)')}
              onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
            >
              <FileSpreadsheet className="w-3.5 h-3.5" style={{ color: 'var(--ok)' }} />
              <span>Exportar Base (.xlsx Excel)</span>
            </button>

            <button
              type="button"
              onClick={() => triggerExport('csv')}
              className="w-full px-3.5 py-2 text-left flex items-center gap-2 cursor-pointer"
              style={{ background: 'transparent' }}
              onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--surface-hover)')}
              onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
            >
              <Download className="w-3.5 h-3.5" style={{ color: 'var(--accent-soft-text)' }} />
              <span>Exportar Base (.csv PT-BR)</span>
            </button>

            {onExtraExport && extraExportLabel && (
              <>
                <div className="my-1 border-t" style={{ borderColor: 'var(--border-subtle)' }} />
                <button
                  type="button"
                  onClick={() => {
                    setExportMenuOpen(false);
                    onExtraExport();
                  }}
                  className="w-full px-3.5 py-2 text-left flex items-center gap-2 cursor-pointer"
                  style={{ background: 'transparent' }}
                  onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--surface-hover)')}
                  onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
                >
                  <Download className="w-3.5 h-3.5" style={{ color: 'var(--muted)' }} />
                  <span>{extraExportLabel}</span>
                </button>
              </>
            )}
          </div>
        )}
      </div>

      {importOpen && (
        <ImportBaseModal
          slug={slug}
          tituloContrato={tituloContrato}
          onClose={() => setImportOpen(false)}
          onImported={onImported}
        />
      )}
    </>
  );
}

function ImportBaseModal({
  slug,
  tituloContrato,
  onClose,
  onImported,
}: {
  slug: string;
  tituloContrato: string;
  onClose: () => void;
  onImported: () => void;
}) {
  const [files, setFiles] = useState<FileList | null>(null);
  const [action, setAction] = useState<'substituir_data' | 'somente_novos'>('substituir_data');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tipo: 'ok' | 'err'; texto: string } | null>(null);
  const [historico, setHistorico] = useState<ImportLogItem[]>([]);
  const [loadingHist, setLoadingHist] = useState(true);

  const carregarHist = useCallback(async () => {
    setLoadingHist(true);
    try {
      const res = await apiFetch<{ historico: ImportLogItem[] }>(`/api/bases/${slug}/importacoes`);
      setHistorico(res.historico || []);
    } catch {
      setHistorico([]);
    } finally {
      setLoadingHist(false);
    }
  }, [slug]);

  useEffect(() => {
    carregarHist();
  }, [carregarHist]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!files || files.length === 0) return;
    setBusy(true);
    setMsg(null);
    try {
      const fd = new FormData();
      Array.from(files).forEach((f) => fd.append('files', f));
      fd.append('action', action);
      fd.append('date_format', 'auto');
      const res = await apiFetch<{ ok: boolean; mensagem?: string }>(`/api/bases/${slug}/importar`, {
        method: 'POST',
        body: fd,
      });
      setMsg({ tipo: 'ok', texto: res.mensagem || 'Base importada com sucesso.' });
      setFiles(null);
      carregarHist();
      onImported();
    } catch (err) {
      setMsg({ tipo: 'err', texto: (err as Error).message });
      carregarHist();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'rgba(0,0,0,0.58)' }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="erp-card w-full max-w-2xl max-h-[88vh] flex flex-col overflow-hidden">
        <div
          className="px-5 py-3.5 border-b flex items-center justify-between"
          style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
        >
          <div>
            <h3 className="text-sm font-bold" style={{ color: 'var(--text-strong)' }}>
              Importar Base — {tituloContrato}
            </h3>
            <p className="text-xs" style={{ color: 'var(--muted)' }}>
              Envie planilhas .xlsx ou .csv (aceita exportação do portal ou planilha modelo).
            </p>
          </div>
          <button onClick={onClose} className="erp-btn-secondary p-1.5 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-5 text-xs">
          {/* Download de Modelos */}
          <div
            className="p-3.5 rounded-lg border flex flex-wrap items-center justify-between gap-2"
            style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
          >
            <div>
              <div className="font-semibold" style={{ color: 'var(--text-strong)' }}>
                Planilha Modelo ({tituloContrato})
              </div>
              <div style={{ color: 'var(--muted)' }}>
                Baixe com os cabeçalhos exatos esperados pelo banco.
              </div>
            </div>
            <div className="flex items-center gap-2">
              <a
                href={withAuthToken(`/api/bases/${slug}/modelo?formato=xlsx`)}
                className="erp-btn-secondary px-3 py-1.5 inline-flex items-center gap-1.5"
              >
                <FileSpreadsheet className="w-3.5 h-3.5" style={{ color: 'var(--ok)' }} />
                <span>Modelo XLSX</span>
              </a>
              <a
                href={withAuthToken(`/api/bases/${slug}/modelo?formato=csv`)}
                className="erp-btn-secondary px-3 py-1.5 inline-flex items-center gap-1.5"
              >
                <Download className="w-3.5 h-3.5" />
                <span>Modelo CSV</span>
              </a>
            </div>
          </div>

          {/* Formulário de Upload */}
          <form onSubmit={handleSubmit} className="space-y-3.5">
            <div>
              <label className="block font-semibold mb-1">Arquivo(s) (.xlsx, .xls ou .csv)</label>
              <input
                type="file"
                multiple
                accept=".xlsx,.xls,.csv"
                onChange={(e) => setFiles(e.target.files)}
                className="erp-input w-full p-2"
              />
            </div>

            <div>
              <label className="block font-semibold mb-1">Comportamento nas Datas do Arquivo</label>
              <select
                value={action}
                onChange={(e) => setAction(e.target.value as 'substituir_data' | 'somente_novos')}
                className="erp-input w-full px-3 py-2"
              >
                <option value="substituir_data">
                  Substituir registros das datas presentes no arquivo (preservando OS validadas quando aplicável)
                </option>
                <option value="somente_novos">Inserir apenas novas OS (não sobrescrever registros existentes)</option>
              </select>
            </div>

            {msg && (
              <div
                className="p-3 rounded-md border font-medium"
                style={
                  msg.tipo === 'ok'
                    ? { background: 'var(--ok-bg)', color: 'var(--ok)', borderColor: 'var(--ok-border)' }
                    : { background: 'var(--err-bg)', color: 'var(--err)', borderColor: 'var(--err-border)' }
                }
              >
                {msg.texto}
              </div>
            )}

            <div className="flex justify-end gap-2">
              <button type="button" onClick={onClose} className="erp-btn-secondary px-4 py-2 cursor-pointer">
                Fechar
              </button>
              <button
                type="submit"
                disabled={busy || !files?.length}
                className="erp-btn-primary px-4 py-2 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <Upload className="w-3.5 h-3.5" />
                <span>{busy ? 'Importando...' : 'Importar Base'}</span>
              </button>
            </div>
          </form>

          {/* Histórico de Importações do Contrato */}
          <div className="space-y-2 pt-2 border-t" style={{ borderColor: 'var(--border)' }}>
            <div className="flex items-center gap-1.5 font-semibold" style={{ color: 'var(--text-strong)' }}>
              <History className="w-3.5 h-3.5" />
              <span>Histórico de Importações ({tituloContrato})</span>
            </div>
            <div className="border rounded-lg overflow-x-auto max-h-48" style={{ borderColor: 'var(--border)' }}>
              <table className="w-full text-left border-collapse text-[11px] erp-table">
                <thead>
                  <tr>
                    <th className="py-2 px-2.5">Quando</th>
                    <th className="py-2 px-2.5">Usuário</th>
                    <th className="py-2 px-2.5">Arquivo</th>
                    <th className="py-2 px-2.5 text-right">Linhas</th>
                    <th className="py-2 px-2.5">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {loadingHist ? (
                    <tr>
                      <td colSpan={5} className="py-4 text-center" style={{ color: 'var(--muted)' }}>
                        Carregando histórico...
                      </td>
                    </tr>
                  ) : historico.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="py-4 text-center" style={{ color: 'var(--muted)' }}>
                        Nenhuma importação manual registrada ainda para este contrato.
                      </td>
                    </tr>
                  ) : (
                    historico.map((h) => (
                      <tr key={h.id}>
                        <td className="py-1.5 px-2.5 mono whitespace-nowrap">{h.criado_em_fmt}</td>
                        <td className="py-1.5 px-2.5 whitespace-nowrap">{h.usuario_nome}</td>
                        <td className="py-1.5 px-2.5 max-w-[200px] truncate" title={h.mensagem}>
                          {h.nome_arquivo}
                        </td>
                        <td className="py-1.5 px-2.5 mono text-right">{h.total_linhas}</td>
                        <td className="py-1.5 px-2.5">
                          <span
                            className="px-1.5 py-0.5 rounded font-semibold"
                            style={
                              h.status === 'sucesso'
                                ? { background: 'var(--ok-bg)', color: 'var(--ok)' }
                                : { background: 'var(--err-bg)', color: 'var(--err)' }
                            }
                          >
                            {h.status}
                          </span>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
