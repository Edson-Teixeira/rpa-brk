export interface ContratoConfig {
  codigo: string;
  nome: string;
  nome_curto: string;
  rota: string;
  cor: string;
  icone: string;
}

export interface Usuario {
  id: number;
  nome: string;
  username: string;
  cargo: 'admin' | 'analista';
  contratos: string[];
  ativo: boolean;
  criado_em_fmt?: string;
}

export interface DashboardStatus {
  is_running: boolean;
  job_info: {
    inicio?: string;
    data_alvo?: string;
    modulo?: string;
    origem?: string;
  };
  proximo_disparo: {
    data_hora: string;
    tempo_restante: string;
    cron: string;
  };
  ultimo_disparo: HistoricoExecucao | null;
  totais: {
    total_fiscalizacao?: number;
    total_hidrometria?: number;
    total_pavimento_comercial?: number;
    total_correcoes?: number;
    total_execucoes?: number;
  };
  banco_atual: {
    fiscalizacao: number;
    hidrometria: number;
    pavimento_comercial: number;
  };
  anomalias_pavimento_recentes: number;
  cloud_sync_enabled?: boolean;
  cloud_sync_configured?: boolean;
  historico: HistoricoExecucao[];
}

export interface HistoricoExecucao {
  id: number;
  execucao_formatada: string;
  data_alvo_formatada: string;
  modulo: string;
  status: string;
  fiscalizacao_linhas: number;
  hidrometria_linhas: number;
  pavimento_comercial_linhas: number;
  correcoes_linhas: number;
  detalhes_correcoes?: string;
  duracao: number;
  origem: string;
  mensagem?: string;
}

export interface AuditoriaContratoResponse {
  contrato: {
    codigo: string;
    titulo: string;
    tabela: string;
    tem_metragem: boolean;
  };
  filtros: {
    data_inicio: string;
    data_fim: string;
    agrupamento: string;
    equipe: string;
    status: string;
    busca: string;
    incluir_vistorias: boolean;
  };
  resumo: {
    total_os: number;
    concluidas: number;
    nao_concluidas: number;
    canceladas: number;
    suspensas: number;
    pendentes: number;
    outras: number;
    concluidas_sem_valor: number;
    taxa_conclusao: number;
    valor_bm_concluido: number;
    valor_nao_concluido: number;
    valor_total_geral: number;
    ticket_medio: number;
    metragem_concluida: number;
    equipes_ativas: number;
    dias_ativos: number;
  };
  por_periodo: Array<{
    label: string;
    data_ini: string;
    data_fim: string;
    total_os: number;
    concluidas: number;
    nao_concluidas: number;
    outras: number;
    taxa_conclusao: number;
    valor_bm: number;
    valor_nao_concluido: number;
    metragem_bm: number;
    equipes_ativas: number;
  }>;
  por_equipe: Array<{
    equipe: string;
    total_os: number;
    concluidas: number;
    nao_concluidas: number;
    canceladas: number;
    suspensas: number;
    pendentes: number;
    outras: number;
    taxa_conclusao: number;
    valor_bm: number;
    valor_nao_concluido: number;
    metragem_bm: number;
    dias_ativos: number;
    media_dia: number;
  }>;
  bm_servicos: Array<{
    servico: string;
    total_os: number;
    concluidas: number;
    nao_concluidas: number;
    valor_unitario: number;
    valor_bm: number;
    metragem_bm: number;
    pct_bm: number;
  }>;
  equipes_disponiveis: string[];
  paginacao: {
    pagina: number;
    por_pagina: number;
    total_itens: number;
    total_paginas: number;
  };
  ordens_servico: Array<{
    id: number;
    data: string;
    data_fmt: string;
    ordem_servico: string;
    cdc_matricula: string;
    equipe: string;
    status_atividade: string;
    status_grupo: string;
    habilidade_trabalho: string;
    tipo_servico: string;
    servico_limpo: string;
    endereco: string;
    bairro: string;
    cidade: string;
    inicio_fim: string;
    prazo_fmt?: string;
    no_prazo?: boolean | null;
    valor_servico: number;
    metragem: number;
  }>;
}

export interface PavimentoRegistro {
  id: number;
  data: string;
  data_formatada: string;
  data_fmt?: string;
  ordem_servico: string;
  cdc_matricula?: string;
  recurso: string;
  status_atividade: string;
  habilidade_trabalho: string;
  metragem: number;
  valor: number;
  total: number;
  observacao: string;
  validado: boolean;
  status_revisao: 'PENDENTE' | 'APROVADO' | 'CORRIGIDO';
  metragem_original?: number | null;
  metragem_corrigida?: number | null;
  observacao_revisao?: string;
  revisado_em_fmt?: string;
  tipo_pavimento: string;
  nivel_alerta: 'CRITICO' | 'ALTO' | 'ZERADA' | 'MUITO_BAIXA' | 'REVISADO';
  motivo_alerta: string;
  tem_print: boolean;
}

export interface PavimentoAnomaliasResponse {
  filtros: Record<string, unknown> & {
    apenas_concluidas?: boolean;
  };
  resumo: {
    total_alertas_pendentes: number;
    total_com_print: number;
    criticos: number;
    altos: number;
    zeradas: number;
    muito_baixas: number;
    valor_total_periodo: number;
    valor_risco: number;
    valor_aprovado: number;
    metragem_total_periodo: number;
    metragem_risco: number;
    metragem_aprovada: number;
    total_os_periodo: number;
    total_revisadas: number;
    maior_metragem: number;
    maior_os: string;
    maior_equipe: string;
    maior_data: string;
  };
  medias_tipo: Array<{ tipo: string; media: number; qtd: number }>;
  registros: PavimentoRegistro[];
}

const AUTH_TOKEN_KEY = 'sga_auth_token';
let memoryAuthToken: string | null = null;

export function getAuthToken(): string | null {
  try {
    const stored = sessionStorage.getItem(AUTH_TOKEN_KEY);
    if (stored) {
      memoryAuthToken = stored;
      return stored;
    }
  } catch {
    // Fallback em memória caso o navegador bloqueie sessionStorage no iframe
  }
  return memoryAuthToken;
}

export function setAuthToken(token: string | null): void {
  memoryAuthToken = token;
  try {
    if (token) {
      sessionStorage.setItem(AUTH_TOKEN_KEY, token);
    } else {
      sessionStorage.removeItem(AUTH_TOKEN_KEY);
    }
  } catch {
    // Fallback em memória caso o navegador bloqueie sessionStorage no iframe
  }
}

export function clearAuthToken(): void {
  setAuthToken(null);
}

export function withAuthToken(url: string): string {
  const token = getAuthToken();
  if (!token) return url;
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}token=${encodeURIComponent(token)}`;
}

export async function apiFetch<T>(url: string, options?: RequestInit): Promise<T> {
  const token = getAuthToken();
  const res = await fetch(url, {
    credentials: 'include',
    ...options,
    headers: {
      ...(options?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options?.headers || {}),
    },
  });

  if (res.status === 401 && !url.includes('/api/login') && !url.includes('/api/me')) {
    clearAuthToken();
    window.location.href = '/login';
    throw new Error('Sessão expirada');
  }

  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.erro || data.detail || data.mensagem || data.error || `Erro HTTP ${res.status}`);
    }
    return data as T;
  }

  const text = await res.text();
  if (!res.ok) {
    throw new Error(text || `Erro HTTP ${res.status}`);
  }
  return text as unknown as T;
}

export function formatBRL(val: number | undefined | null): string {
  const n = Number(val || 0);
  return n.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
}

export function formatInt(val: number | undefined | null): string {
  return Math.round(Number(val || 0)).toLocaleString('pt-BR');
}

export function formatM2(val: number | undefined | null): string {
  const n = Number(val || 0);
  return `${n.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} m²`;
}

export function formatPct(val: number | undefined | null): string {
  const n = Number(val || 0);
  return `${n.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}%`;
}

function isoDate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

export type PeriodoPreset =
  | 'hoje'
  | 'ontem'
  | 'semana'
  | '7d'
  | 'ciclo_atual'
  | 'ciclo_anterior'
  | '30d'
  | 'todos'
  | 'custom';

export const DATA_MINIMA_CICLO = '2026-04-16'; // Início do Ciclo 05/2026 (16/04 a 15/05)

export function calcularPeriodoPreset(preset: PeriodoPreset): { inicio: string; fim: string } {
  const hoje = new Date();
  hoje.setHours(0, 0, 0, 0);

  if (preset === 'hoje') {
    const s = isoDate(hoje);
    return { inicio: s, fim: s };
  }
  if (preset === 'ontem') {
    const d = new Date(hoje);
    d.setDate(d.getDate() - 1);
    const s = isoDate(d);
    return { inicio: s, fim: s };
  }
  if (preset === 'semana') {
    const dow = (hoje.getDay() + 6) % 7; // Segunda = 0
    const ini = new Date(hoje);
    ini.setDate(ini.getDate() - dow);
    return { inicio: isoDate(ini), fim: isoDate(hoje) };
  }
  if (preset === '7d') {
    const ini = new Date(hoje);
    ini.setDate(ini.getDate() - 6);
    return { inicio: isoDate(ini), fim: isoDate(hoje) };
  }
  if (preset === '30d') {
    const ini = new Date(hoje);
    ini.setDate(ini.getDate() - 29);
    return { inicio: isoDate(ini), fim: isoDate(hoje) };
  }
  if (preset === 'ciclo_atual') {
    const y = hoje.getFullYear();
    const m = hoje.getMonth();
    if (hoje.getDate() >= 16) {
      return {
        inicio: isoDate(new Date(y, m, 16)),
        fim: isoDate(new Date(y, m + 1, 15)),
      };
    }
    return {
      inicio: isoDate(new Date(y, m - 1, 16)),
      fim: isoDate(new Date(y, m, 15)),
    };
  }
  if (preset === 'ciclo_anterior') {
    const y = hoje.getFullYear();
    const m = hoje.getMonth();
    if (hoje.getDate() >= 16) {
      return {
        inicio: isoDate(new Date(y, m - 1, 16)),
        fim: isoDate(new Date(y, m, 15)),
      };
    }
    return {
      inicio: isoDate(new Date(y, m - 2, 16)),
      fim: isoDate(new Date(y, m - 1, 15)),
    };
  }
  return {
    inicio: DATA_MINIMA_CICLO,
    fim: isoDate(new Date(hoje.getFullYear() + 1, 11, 31)),
  };
}
