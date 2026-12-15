import csv
import html
import io
import json
import logging
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from psycopg2.extras import RealDictCursor

from src.config import get_agora_brt
from src.database import get_db_connection
from src.web_auth import CONTRATOS_CONFIG, CONTRATOS_MAP, WebAuthService

logger = logging.getLogger(__name__)


AUDITORIA_CONTRATO_META: Dict[str, Dict[str, Any]] = {
    "fiscalizacao": {
        "codigo": "fiscalizacao",
        "slug": "fiscalizacao",
        "titulo": "Auditoria de Fiscalização",
        "subtitulo": "Ordens de Serviço, Diagnóstico (Secundária) e BM consolidado por Equipe, Dia, Semana e Ciclo",
        "tabela": "brk_fiscalizacao",
        "tabela_exibicao": "brk_fiscalizacao + brk_fisca_secundaria",
        "tabela_secundaria": "brk_fisca_secundaria",
        "tabela_valores": "brk_fisca_valores",
        "excluir_vistoria_padrao": True,
        "icone": "fa-clipboard-check",
        "badge": "Fiscalização Terceiros",
        "cor": "sky",
        "cor_hex": "#38bdf8",
        "tem_metragem": False,
        "tem_tipo_servico": True,
        "tem_endereco": True,
        "tem_inicio_fim": True,
        "fim_eh_time": True,
        "equipe_sql": "COALESCE(NULLIF(TRIM(t.nome_equipe), ''), NULLIF(TRIM(t.recurso), ''), 'Sem Equipe')",
        "valor_sql": "COALESCE(NULLIF(t.valor_servico, 0), v.valor_servico, 0)",
        "valido_sql": "COALESCE(t.valido, TRUE) = TRUE AND COALESCE(TRIM(t.ordem_servico), '') <> ''",
        "servico_sql": "COALESCE(NULLIF(TRIM(t.habilidade_trabalho), ''), NULLIF(TRIM(t.tipo_servico), ''), 'Sem Serviço')",
    },
    "hidrometro": {
        "codigo": "hidrometro",
        "slug": "hidrometro",
        "titulo": "Auditoria de Hidrômetro",
        "subtitulo": "Ordens de Serviço, BM, Concluídas/Não Concluídas por Equipe, Dia, Semana e Ciclo",
        "tabela": "brk_hidrometro",
        "tabela_valores": "brk_hidro_valores",
        "excluir_vistoria_padrao": False,
        "icone": "fa-gauge-high",
        "badge": "Hidrometria",
        "cor": "cyan",
        "cor_hex": "#22d3ee",
        "tem_metragem": False,
        "tem_tipo_servico": False,
        "tem_endereco": True,
        "tem_inicio_fim": True,
        "fim_eh_time": False,
        "equipe_sql": "COALESCE(NULLIF(TRIM(t.nome_equipe), ''), NULLIF(TRIM(t.recurso), ''), 'Sem Equipe')",
        "valor_sql": "COALESCE(NULLIF(t.valor_servico, 0), v.valor_servico, 0)",
        "valido_sql": "COALESCE(t.valido, TRUE) = TRUE AND COALESCE(TRIM(t.ordem_servico), '') <> ''",
        "servico_sql": "COALESCE(NULLIF(TRIM(t.habilidade_trabalho), ''), 'Sem Serviço')",
    },
    "pavimento_operacional": {
        "codigo": "pavimento_operacional",
        "slug": "pavimento-operacional",
        "titulo": "Auditoria de Pavimento Operacional",
        "subtitulo": "Ordens de Serviço, BM, Metragem e Conclusão por Equipe, Dia, Semana e Ciclo",
        "tabela": "brk_pav_opera",
        "tabela_valores": None,
        "excluir_vistoria_padrao": True,
        "icone": "fa-road",
        "badge": "Pavimento Operacional",
        "cor": "emerald",
        "cor_hex": "#34d399",
        "tem_metragem": True,
        "tem_tipo_servico": False,
        "tem_endereco": False,
        "tem_inicio_fim": False,
        "fim_eh_time": False,
        "equipe_sql": "COALESCE(NULLIF(TRIM(t.recurso), ''), 'Sem Equipe')",
        "valor_sql": "COALESCE(t.total, 0)",
        "valido_sql": "COALESCE(TRIM(t.ordem_servico), '') <> ''",
        "servico_sql": "COALESCE(NULLIF(TRIM(t.habilidade_trabalho), ''), 'Sem Serviço')",
    },
}

STATUS_CONCLUIDO_SQL = "LOWER(TRIM(COALESCE(t.status_atividade, ''))) IN ('concluído', 'concluido', 'complete')"
STATUS_NAO_CONCLUIDO_SQL = "LOWER(TRIM(COALESCE(t.status_atividade, ''))) IN ('não concluído', 'nao concluido', 'notdone')"
STATUS_CANCELADO_SQL = "LOWER(TRIM(COALESCE(t.status_atividade, ''))) IN ('cancelado', 'cancelled', 'canceled')"
STATUS_SUSPENSO_SQL = "LOWER(TRIM(COALESCE(t.status_atividade, ''))) IN ('suspenso', 'suspended')"
STATUS_PENDENTE_SQL = "LOWER(TRIM(COALESCE(t.status_atividade, ''))) IN ('pendente', 'pending', 'iniciado', 'started', '')"


def _build_from_clause(meta: Dict[str, Any]) -> str:
    """
    Monta cláusula FROM com:
      - UNION ALL da tabela secundária (brk_fisca_secundaria -> Diagnóstico) quando configurada;
      - LEFT JOIN na tabela de valores (quando existir) para precificação resiliente.
    """
    tbl = meta["tabela"]
    tbl_sec = meta.get("tabela_secundaria")
    tbl_val = meta.get("tabela_valores")

    if tbl_sec == "brk_fisca_secundaria":
        base_src = (
            "("
            "  SELECT "
            "    id, data, ordem_servico, cdc_matricula::text AS cdc_matricula, "
            "    recurso, nome_equipe, status_atividade, habilidade_trabalho, tipo_servico, "
            "    endereco, bairro, cidade, inicio_fim, prazo_cliente, fim, valor_servico, valido "
            "  FROM brk_fiscalizacao "
            "  UNION ALL "
            "  SELECT "
            "    (-id)::bigint AS id, "
            "    data, "
            "    ('DIAG-' || COALESCE(object_id::text, id::text)) AS ordem_servico, "
            "    COALESCE(cdc, '') AS cdc_matricula, "
            "    COALESCE(equipe, '') AS recurso, "
            "    COALESCE(equipe, '') AS nome_equipe, "
            "    'concluído'::varchar AS status_atividade, "
            "    'DIAGNÓSTICO DE CAMPO (SECUNDÁRIA)'::text AS habilidade_trabalho, "
            "    'Diagnóstico'::varchar AS tipo_servico, "
            "    TRIM(CONCAT_WS(', ', NULLIF(TRIM(logradouro), ''), NULLIF(TRIM(numero_imovel), ''))) AS endereco, "
            "    COALESCE(situacao_imovel, '')::varchar AS bairro, "
            "    (CASE WHEN LOWER(COALESCE(possivel_clandestino, '')) = 'sim' THEN 'Possível Clandestino' ELSE '' END)::varchar AS cidade, "
            "    COALESCE(to_char(creation_date, 'HH24:MI'), '')::varchar AS inicio_fim, "
            "    NULL::timestamp without time zone AS prazo_cliente, "
            "    NULL::time without time zone AS fim, "
            "    COALESCE(valor_servico, 17.26)::numeric AS valor_servico, "
            "    TRUE AS valido "
            "  FROM brk_fisca_secundaria "
            "  WHERE data IS NOT NULL "
            ") t"
        )
    else:
        base_src = f"{tbl} t"

    if not tbl_val:
        return base_src
    return (
        f"{base_src} "
        f"LEFT JOIN ("
        f"  SELECT UPPER(TRIM(tipo_servico)) AS tipo_norm, MAX(valor_servico) AS valor_servico "
        f"  FROM {tbl_val} GROUP BY 1"
        f") v ON v.tipo_norm = UPPER(TRIM(REGEXP_REPLACE(REGEXP_REPLACE(COALESCE(t.habilidade_trabalho, ''), '^\\d+', ''), '\\(\\d+/\\d+\\)$', '')))"
    )


def limpar_nome_servico(texto: str) -> str:
    """Remove código numérico inicial e sufixo '(1/100)' para exibição limpa no BM."""
    if not texto:
        return "Sem Serviço"
    t = str(texto).strip()
    t = re.sub(r"^\d+", "", t)
    t = re.sub(r"\(\d+/\d+\)$", "", t)
    return t.strip() or texto.strip()


def calcular_ciclo_atual(ref: Optional[date] = None) -> Tuple[date, date]:
    """Retorna (inicio, fim) do ciclo BM BRK vigente (dia 16 ao dia 15 do mês seguinte)."""
    hoje = ref or get_agora_brt().date()
    if hoje.day >= 16:
        ini = date(hoje.year, hoje.month, 16)
        prox_mes = (date(hoje.year, hoje.month, 1) + timedelta(days=32)).replace(day=1)
        fim = date(prox_mes.year, prox_mes.month, 15)
    else:
        mes_ant = (date(hoje.year, hoje.month, 1) - timedelta(days=1))
        ini = date(mes_ant.year, mes_ant.month, 16)
        fim = date(hoje.year, hoje.month, 15)
    return ini, fim


def _build_filters(
    meta: Dict[str, Any],
    data_inicio: Optional[date],
    data_fim: Optional[date],
    equipe: str = "",
    status_filtro: str = "todos",
    busca: str = "",
    ignorar_status: bool = False,
    incluir_vistorias: bool = True,
) -> Tuple[str, List[Any]]:
    """Monta cláusula WHERE e lista de parâmetros para o contrato."""
    clauses = [meta["valido_sql"], "t.data IS NOT NULL", "t.data >= DATE '2020-01-01'"]
    params: List[Any] = []

    if not incluir_vistorias:
        clauses.append("UPPER(COALESCE(t.habilidade_trabalho, '')) NOT LIKE '%%VISTORIA%%'")

    if data_inicio:
        clauses.append("t.data >= %s")
        params.append(data_inicio)
    if data_fim:
        clauses.append("t.data <= %s")
        params.append(data_fim)

    eq_clean = (equipe or "").strip()
    if eq_clean:
        clauses.append(f"{meta['equipe_sql']} = %s")
        params.append(eq_clean)

    if not ignorar_status:
        st = (status_filtro or "todos").strip().lower()
        if st == "concluidas":
            clauses.append(STATUS_CONCLUIDO_SQL)
        elif st == "nao_concluidas":
            clauses.append(STATUS_NAO_CONCLUIDO_SQL)
        elif st == "outras":
            clauses.append(f"NOT ({STATUS_CONCLUIDO_SQL}) AND NOT ({STATUS_NAO_CONCLUIDO_SQL})")
        elif st == "exceto_concluidas":
            clauses.append(f"NOT ({STATUS_CONCLUIDO_SQL})")
        elif st == "sem_valor":
            clauses.append(f"({STATUS_CONCLUIDO_SQL}) AND {meta['valor_sql']} <= 0")

    busca_clean = (busca or "").strip()
    if busca_clean:
        termo = f"%{busca_clean}%"
        search_fields = [
            "COALESCE(t.ordem_servico, '') ILIKE %s",
            "COALESCE(t.cdc_matricula::text, '') ILIKE %s",
            f"{meta['equipe_sql']} ILIKE %s",
            "COALESCE(t.habilidade_trabalho, '') ILIKE %s",
        ]
        params.extend([termo, termo, termo, termo])
        if meta["tem_endereco"]:
            search_fields.append("COALESCE(t.bairro, '') ILIKE %s")
            search_fields.append("COALESCE(t.cidade, '') ILIKE %s")
            search_fields.append("COALESCE(t.endereco, '') ILIKE %s")
            params.extend([termo, termo, termo])
        clauses.append("(" + " OR ".join(search_fields) + ")")

    return " AND ".join(clauses), params


def obter_auditoria_contrato(
    contrato: str,
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    agrupamento: str = "dia",
    equipe: str = "",
    status_filtro: str = "todos",
    busca: str = "",
    pagina: int = 1,
    por_pagina: int = 50,
    incluir_vistorias: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Retorna auditoria completa de um contrato (Fiscalização, Hidrômetro ou Pavimento Operacional):
      - resumo (KPIs de OS, concluídas, não concluídas, BM financeiro, equipes ativas)
      - por_periodo (agrupado por dia, semana ou ciclo 16-15)
      - por_equipe (agrupado por equipe)
      - bm_servicos (resumo BM por serviço/habilidade)
      - equipes_disponiveis (lista para filtro dropdown)
      - ordens_servico (lista paginada de OS)
    """
    if contrato not in AUDITORIA_CONTRATO_META:
        raise ValueError(f"Contrato não suportado para auditoria: {contrato}")

    meta = AUDITORIA_CONTRATO_META[contrato]
    from_sql = _build_from_clause(meta)
    eq_sql = meta["equipe_sql"]
    val_sql = meta["valor_sql"]
    srv_sql = meta["servico_sql"]
    metr_sql = "COALESCE(t.metragem, 0)" if meta["tem_metragem"] else "0::numeric"

    if incluir_vistorias is None:
        incluir_vistorias = not bool(meta.get("excluir_vistoria_padrao", False))

    if data_inicio is None and data_fim is None:
        data_inicio, data_fim = calcular_ciclo_atual()

    agr = (agrupamento or "dia").strip().lower()
    if agr not in ("dia", "semana", "ciclo"):
        agr = "dia"

    pagina = max(1, int(pagina or 1))
    por_pagina = min(200, max(10, int(por_pagina or 50)))
    offset = (pagina - 1) * por_pagina

    # Filtros para KPIs / agrupamentos (respeitam data, equipe, vistorias e busca; ignoram status para manter visão Concluídas vs Não Concluídas intacta)
    where_base, params_base = _build_filters(
        meta, data_inicio, data_fim, equipe=equipe, status_filtro=status_filtro, busca=busca,
        ignorar_status=True, incluir_vistorias=incluir_vistorias
    )
    # Filtros para listagem de OS (respeitam também status_filtro)
    where_os, params_os = _build_filters(
        meta, data_inicio, data_fim, equipe=equipe, status_filtro=status_filtro, busca=busca,
        ignorar_status=False, incluir_vistorias=incluir_vistorias
    )
    # Filtros para dropdown de equipes (apenas data, para o usuário poder trocar de equipe livremente)
    where_eq_list, params_eq_list = _build_filters(
        meta, data_inicio, data_fim, equipe="", status_filtro="todos", busca="",
        ignorar_status=True, incluir_vistorias=True
    )

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # 1. KPIs Gerais
            cur.execute(
                f"""
                SELECT
                    COUNT(*) AS total_os,
                    COUNT(*) FILTER (WHERE {STATUS_CONCLUIDO_SQL}) AS concluidas,
                    COUNT(*) FILTER (WHERE {STATUS_NAO_CONCLUIDO_SQL}) AS nao_concluidas,
                    COUNT(*) FILTER (WHERE {STATUS_CANCELADO_SQL}) AS canceladas,
                    COUNT(*) FILTER (WHERE {STATUS_SUSPENSO_SQL}) AS suspensas,
                    COUNT(*) FILTER (WHERE {STATUS_PENDENTE_SQL}) AS pendentes,
                    COUNT(*) FILTER (WHERE NOT ({STATUS_CONCLUIDO_SQL}) AND NOT ({STATUS_NAO_CONCLUIDO_SQL})) AS outras,
                    COUNT(*) FILTER (WHERE ({STATUS_CONCLUIDO_SQL}) AND {val_sql} <= 0) AS concluidas_sem_valor,
                    COALESCE(SUM({val_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS valor_bm_concluido,
                    COALESCE(SUM({val_sql}) FILTER (WHERE {STATUS_NAO_CONCLUIDO_SQL}), 0) AS valor_nao_concluido,
                    COALESCE(SUM({val_sql}), 0) AS valor_total_geral,
                    COALESCE(SUM({metr_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS metragem_concluida,
                    COUNT(DISTINCT {eq_sql}) AS equipes_ativas,
                    COUNT(DISTINCT t.data) AS dias_ativos
                FROM {from_sql}
                WHERE {where_base};
                """,
                params_base,
            )
            resumo_raw = dict(cur.fetchone() or {})
            total_os = int(resumo_raw.get("total_os") or 0)
            concluidas = int(resumo_raw.get("concluidas") or 0)
            valor_bm = float(resumo_raw.get("valor_bm_concluido") or 0)
            taxa_conc = round((concluidas / total_os) * 100.0, 1) if total_os > 0 else 0.0
            ticket_medio = round(valor_bm / concluidas, 2) if concluidas > 0 else 0.0

            resumo = {
                "total_os": total_os,
                "concluidas": concluidas,
                "nao_concluidas": int(resumo_raw.get("nao_concluidas") or 0),
                "canceladas": int(resumo_raw.get("canceladas") or 0),
                "suspensas": int(resumo_raw.get("suspensas") or 0),
                "pendentes": int(resumo_raw.get("pendentes") or 0),
                "outras": int(resumo_raw.get("outras") or 0),
                "concluidas_sem_valor": int(resumo_raw.get("concluidas_sem_valor") or 0),
                "taxa_conclusao": taxa_conc,
                "valor_bm_concluido": valor_bm,
                "valor_nao_concluido": float(resumo_raw.get("valor_nao_concluido") or 0),
                "valor_total_geral": float(resumo_raw.get("valor_total_geral") or 0),
                "ticket_medio": ticket_medio,
                "metragem_concluida": float(resumo_raw.get("metragem_concluida") or 0),
                "equipes_ativas": int(resumo_raw.get("equipes_ativas") or 0),
                "dias_ativos": int(resumo_raw.get("dias_ativos") or 0),
            }

            # 2. Agrupamento Temporal (Dia / Semana / Ciclo 16-15)
            if agr == "dia":
                periodo_ini_sql = "t.data"
                periodo_fim_sql = "t.data"
            elif agr == "semana":
                periodo_ini_sql = "DATE_TRUNC('week', t.data)::date"
                periodo_fim_sql = "(DATE_TRUNC('week', t.data)::date + INTERVAL '6 days')::date"
            else:
                periodo_ini_sql = (
                    "CASE WHEN EXTRACT(DAY FROM t.data) >= 16 "
                    "THEN make_date(EXTRACT(YEAR FROM t.data)::int, EXTRACT(MONTH FROM t.data)::int, 16) "
                    "ELSE (make_date(EXTRACT(YEAR FROM t.data)::int, EXTRACT(MONTH FROM t.data)::int, 1) "
                    "- INTERVAL '1 month' + INTERVAL '15 days')::date END"
                )
                periodo_fim_sql = f"(({periodo_ini_sql}) + INTERVAL '1 month' - INTERVAL '1 day')::date"

            cur.execute(
                f"""
                SELECT
                    {periodo_ini_sql} AS periodo_ini,
                    {periodo_fim_sql} AS periodo_fim,
                    COUNT(*) AS total_os,
                    COUNT(*) FILTER (WHERE {STATUS_CONCLUIDO_SQL}) AS concluidas,
                    COUNT(*) FILTER (WHERE {STATUS_NAO_CONCLUIDO_SQL}) AS nao_concluidas,
                    COUNT(*) FILTER (WHERE NOT ({STATUS_CONCLUIDO_SQL}) AND NOT ({STATUS_NAO_CONCLUIDO_SQL})) AS outras,
                    COALESCE(SUM({val_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS valor_bm,
                    COALESCE(SUM({val_sql}) FILTER (WHERE {STATUS_NAO_CONCLUIDO_SQL}), 0) AS valor_nao_concluido,
                    COALESCE(SUM({metr_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS metragem_bm,
                    COUNT(DISTINCT {eq_sql}) AS equipes_ativas
                FROM {from_sql}
                WHERE {where_base}
                GROUP BY 1, 2
                ORDER BY 1 DESC
                LIMIT 120;
                """,
                params_base,
            )
            por_periodo = []
            for r in cur.fetchall():
                p_ini: date = r["periodo_ini"]
                p_fim: date = r["periodo_fim"]
                tot = int(r["total_os"] or 0)
                conc = int(r["concluidas"] or 0)
                if agr == "dia":
                    dias_sem = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
                    label = f"{p_ini.strftime('%d/%m/%Y')} ({dias_sem[p_ini.weekday()]})"
                elif agr == "semana":
                    iso_w = p_ini.isocalendar()[1]
                    label = f"Sem {iso_w:02d} ({p_ini.strftime('%d/%m')} a {p_fim.strftime('%d/%m/%Y')})"
                else:
                    label = f"Ciclo {p_fim.strftime('%m/%Y')} ({p_ini.strftime('%d/%m')} a {p_fim.strftime('%d/%m')})"

                por_periodo.append(
                    {
                        "label": label,
                        "data_ini": p_ini.isoformat(),
                        "data_fim": p_fim.isoformat(),
                        "total_os": tot,
                        "concluidas": conc,
                        "nao_concluidas": int(r["nao_concluidas"] or 0),
                        "outras": int(r["outras"] or 0),
                        "taxa_conclusao": round((conc / tot) * 100.0, 1) if tot > 0 else 0.0,
                        "valor_bm": float(r["valor_bm"] or 0),
                        "valor_nao_concluido": float(r["valor_nao_concluido"] or 0),
                        "metragem_bm": float(r["metragem_bm"] or 0),
                        "equipes_ativas": int(r["equipes_ativas"] or 0),
                    }
                )

            # 3. Agrupamento por Equipe
            cur.execute(
                f"""
                SELECT
                    {eq_sql} AS equipe,
                    COUNT(*) AS total_os,
                    COUNT(*) FILTER (WHERE {STATUS_CONCLUIDO_SQL}) AS concluidas,
                    COUNT(*) FILTER (WHERE {STATUS_NAO_CONCLUIDO_SQL}) AS nao_concluidas,
                    COUNT(*) FILTER (WHERE {STATUS_CANCELADO_SQL}) AS canceladas,
                    COUNT(*) FILTER (WHERE {STATUS_SUSPENSO_SQL}) AS suspensas,
                    COUNT(*) FILTER (WHERE {STATUS_PENDENTE_SQL}) AS pendentes,
                    COUNT(*) FILTER (WHERE NOT ({STATUS_CONCLUIDO_SQL}) AND NOT ({STATUS_NAO_CONCLUIDO_SQL})) AS outras,
                    COALESCE(SUM({val_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS valor_bm,
                    COALESCE(SUM({val_sql}) FILTER (WHERE {STATUS_NAO_CONCLUIDO_SQL}), 0) AS valor_nao_concluido,
                    COALESCE(SUM({metr_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS metragem_bm,
                    COUNT(DISTINCT t.data) AS dias_ativos
                FROM {from_sql}
                WHERE {where_base}
                GROUP BY 1
                ORDER BY valor_bm DESC, concluidas DESC, equipe ASC;
                """,
                params_base,
            )
            por_equipe = []
            for r in cur.fetchall():
                tot = int(r["total_os"] or 0)
                conc = int(r["concluidas"] or 0)
                dias = int(r["dias_ativos"] or 0)
                por_equipe.append(
                    {
                        "equipe": r["equipe"],
                        "total_os": tot,
                        "concluidas": conc,
                        "nao_concluidas": int(r["nao_concluidas"] or 0),
                        "canceladas": int(r["canceladas"] or 0),
                        "suspensas": int(r["suspensas"] or 0),
                        "pendentes": int(r["pendentes"] or 0),
                        "outras": int(r["outras"] or 0),
                        "taxa_conclusao": round((conc / tot) * 100.0, 1) if tot > 0 else 0.0,
                        "valor_bm": float(r["valor_bm"] or 0),
                        "valor_nao_concluido": float(r["valor_nao_concluido"] or 0),
                        "metragem_bm": float(r["metragem_bm"] or 0),
                        "dias_ativos": dias,
                        "media_dia": round(conc / dias, 1) if dias > 0 else 0.0,
                    }
                )

            # 4. Resumo BM por Serviço / Habilidade
            cur.execute(
                f"""
                SELECT
                    {srv_sql} AS servico_raw,
                    COUNT(*) AS total_os,
                    COUNT(*) FILTER (WHERE {STATUS_CONCLUIDO_SQL}) AS concluidas,
                    COUNT(*) FILTER (WHERE {STATUS_NAO_CONCLUIDO_SQL}) AS nao_concluidas,
                    COALESCE(AVG(NULLIF({val_sql}, 0)) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS valor_unitario,
                    COALESCE(SUM({val_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS valor_bm,
                    COALESCE(SUM({metr_sql}) FILTER (WHERE {STATUS_CONCLUIDO_SQL}), 0) AS metragem_bm
                FROM {from_sql}
                WHERE {where_base}
                GROUP BY 1
                ORDER BY valor_bm DESC, concluidas DESC;
                """,
                params_base,
            )
            bm_agrupado: Dict[str, Dict[str, Any]] = {}
            for r in cur.fetchall():
                nome_limpo = limpar_nome_servico(r["servico_raw"])
                entry = bm_agrupado.get(nome_limpo)
                v_bm = float(r["valor_bm"] or 0)
                if not entry:
                    bm_agrupado[nome_limpo] = {
                        "servico": nome_limpo,
                        "total_os": int(r["total_os"] or 0),
                        "concluidas": int(r["concluidas"] or 0),
                        "nao_concluidas": int(r["nao_concluidas"] or 0),
                        "valor_bm": v_bm,
                        "metragem_bm": float(r["metragem_bm"] or 0),
                    }
                else:
                    entry["total_os"] += int(r["total_os"] or 0)
                    entry["concluidas"] += int(r["concluidas"] or 0)
                    entry["nao_concluidas"] += int(r["nao_concluidas"] or 0)
                    entry["valor_bm"] += v_bm
                    entry["metragem_bm"] += float(r["metragem_bm"] or 0)

            bm_servicos = sorted(bm_agrupado.values(), key=lambda x: (x["valor_bm"], x["concluidas"]), reverse=True)
            for item in bm_servicos:
                denom = item["metragem_bm"] if (meta["tem_metragem"] and item["metragem_bm"] > 0) else item["concluidas"]
                item["valor_unitario"] = round(item["valor_bm"] / denom, 2) if denom > 0 else 0.0
                item["pct_bm"] = round((item["valor_bm"] / valor_bm) * 100.0, 1) if valor_bm > 0 else 0.0

            # 5. Equipes disponíveis no período para o dropdown
            cur.execute(
                f"""
                SELECT DISTINCT {eq_sql} AS equipe
                FROM {from_sql}
                WHERE {where_eq_list}
                ORDER BY 1 ASC;
                """,
                params_eq_list,
            )
            equipes_disponiveis = [r["equipe"] for r in cur.fetchall() if r.get("equipe")]

            # 6. Contagem e Lista Paginada de OS
            cur.execute(f"SELECT COUNT(*) AS cnt FROM {from_sql} WHERE {where_os};", params_os)
            total_os_filtradas = int((cur.fetchone() or {}).get("cnt") or 0)

            tipo_srv_col = "COALESCE(t.tipo_servico, '') AS tipo_servico" if meta["tem_tipo_servico"] else "'' AS tipo_servico"
            end_cols = (
                "COALESCE(t.endereco, '') AS endereco, COALESCE(t.bairro, '') AS bairro, COALESCE(t.cidade, '') AS cidade"
                if meta["tem_endereco"]
                else "'' AS endereco, '' AS bairro, '' AS cidade"
            )
            horario_col = "COALESCE(t.inicio_fim, '') AS inicio_fim" if meta["tem_inicio_fim"] else "'' AS inicio_fim"
            if meta["tem_inicio_fim"] and meta["fim_eh_time"]:
                prazo_ok_sql = (
                    "CASE WHEN t.prazo_cliente IS NOT NULL AND t.fim IS NOT NULL "
                    "THEN ((t.data + t.fim) <= t.prazo_cliente) ELSE NULL END AS no_prazo"
                )
            elif meta["tem_inicio_fim"]:
                prazo_ok_sql = (
                    "CASE WHEN t.prazo_cliente IS NOT NULL AND t.fim IS NOT NULL "
                    "THEN (t.fim <= t.prazo_cliente) ELSE NULL END AS no_prazo"
                )
            else:
                prazo_ok_sql = "NULL::boolean AS no_prazo"

            cur.execute(
                f"""
                SELECT
                    t.id,
                    t.data,
                    to_char(t.data, 'DD/MM/YYYY') AS data_fmt,
                    COALESCE(t.ordem_servico, '') AS ordem_servico,
                    COALESCE(t.cdc_matricula::text, '') AS cdc_matricula,
                    {eq_sql} AS equipe,
                    COALESCE(t.status_atividade, '') AS status_atividade,
                    CASE
                        WHEN {STATUS_CONCLUIDO_SQL} THEN 'CONCLUIDA'
                        WHEN {STATUS_NAO_CONCLUIDO_SQL} THEN 'NAO_CONCLUIDA'
                        WHEN {STATUS_CANCELADO_SQL} THEN 'CANCELADA'
                        WHEN {STATUS_SUSPENSO_SQL} THEN 'SUSPENSA'
                        ELSE 'PENDENTE'
                    END AS status_grupo,
                    COALESCE(t.habilidade_trabalho, '') AS habilidade_trabalho,
                    {tipo_srv_col},
                    {end_cols},
                    {horario_col},
                    to_char(t.prazo_cliente, 'DD/MM/YYYY HH24:MI') AS prazo_fmt,
                    {prazo_ok_sql},
                    {val_sql} AS valor_servico,
                    {metr_sql} AS metragem
                FROM {from_sql}
                WHERE {where_os}
                ORDER BY t.data DESC, t.id DESC
                LIMIT %s OFFSET %s;
                """,
                params_os + [por_pagina, offset],
            )
            ordens = []
            for r in cur.fetchall():
                item = dict(r)
                item["servico_limpo"] = limpar_nome_servico(item.get("habilidade_trabalho") or item.get("tipo_servico") or "")
                item["valor_servico"] = float(item.get("valor_servico") or 0)
                item["metragem"] = float(item.get("metragem") or 0)
                ordens.append(item)

    total_paginas = max(1, (total_os_filtradas + por_pagina - 1) // por_pagina)
    return {
        "contrato": {
            "codigo": meta["codigo"],
            "titulo": meta["titulo"],
            "tabela": meta["tabela"],
            "tem_metragem": meta["tem_metragem"],
        },
        "filtros": {
            "data_inicio": data_inicio.isoformat() if data_inicio else "",
            "data_fim": data_fim.isoformat() if data_fim else "",
            "agrupamento": agr,
            "equipe": equipe,
            "status": status_filtro,
            "busca": busca,
            "incluir_vistorias": bool(incluir_vistorias),
        },
        "resumo": resumo,
        "por_periodo": por_periodo,
        "por_equipe": por_equipe,
        "bm_servicos": bm_servicos,
        "equipes_disponiveis": equipes_disponiveis,
        "paginacao": {
            "pagina": pagina,
            "por_pagina": por_pagina,
            "total_itens": total_os_filtradas,
            "total_paginas": total_paginas,
        },
        "ordens_servico": ordens,
    }


def exportar_csv_auditoria_contrato(
    contrato: str,
    tipo_export: str = "os",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    agrupamento: str = "dia",
    equipe: str = "",
    status_filtro: str = "todos",
    busca: str = "",
    incluir_vistorias: Optional[bool] = None,
) -> Tuple[bytes, str]:
    """Gera CSV PT-BR (delimitador ';' + BOM) das OS filtradas, BM por Serviço, Equipes ou Período."""
    if contrato not in AUDITORIA_CONTRATO_META:
        raise ValueError(f"Contrato inválido: {contrato}")

    meta = AUDITORIA_CONTRATO_META[contrato]
    if incluir_vistorias is None:
        incluir_vistorias = not bool(meta.get("excluir_vistoria_padrao", False))
    hoje_slug = get_agora_brt().strftime("%Y%m%d")
    tipo_norm = (tipo_export or "os").strip().lower()

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")

    if tipo_norm in ("bm", "equipes", "periodo"):
        dados = obter_auditoria_contrato(
            contrato=contrato,
            data_inicio=data_inicio,
            data_fim=data_fim,
            agrupamento=agrupamento,
            equipe=equipe,
            status_filtro=status_filtro,
            busca=busca,
            pagina=1,
            por_pagina=10,
            incluir_vistorias=incluir_vistorias,
        )
        if tipo_norm == "bm":
            writer.writerow(["Servico", "Total OS", "Concluidas (BM)", "Nao Concluidas", "Valor Unitario (R$)", "Valor BM (R$)", "% BM"])
            for r in dados["bm_servicos"]:
                writer.writerow([
                    r["servico"],
                    r["total_os"],
                    r["concluidas"],
                    r["nao_concluidas"],
                    f"{r['valor_unitario']:.2f}".replace(".", ","),
                    f"{r['valor_bm']:.2f}".replace(".", ","),
                    f"{r['pct_bm']:.1f}%".replace(".", ","),
                ])
            fname = f"bm_{meta['slug']}_{hoje_slug}.csv"
        elif tipo_norm == "equipes":
            writer.writerow(["Equipe", "Dias Ativos", "Total OS", "Concluidas", "Nao Concluidas", "Outras", "Taxa Conclusao (%)", "Media Concl/Dia", "Valor BM (R$)", "Valor Nao Concluido (R$)"])
            for r in dados["por_equipe"]:
                writer.writerow([
                    r["equipe"],
                    r["dias_ativos"],
                    r["total_os"],
                    r["concluidas"],
                    r["nao_concluidas"],
                    r["outras"],
                    f"{r['taxa_conclusao']:.1f}%".replace(".", ","),
                    f"{r['media_dia']:.1f}".replace(".", ","),
                    f"{r['valor_bm']:.2f}".replace(".", ","),
                    f"{r['valor_nao_concluido']:.2f}".replace(".", ","),
                ])
            fname = f"equipes_{meta['slug']}_{hoje_slug}.csv"
        else:
            writer.writerow(["Periodo", "Data Inicio", "Data Fim", "Equipes Ativas", "Total OS", "Concluidas", "Nao Concluidas", "Outras", "Taxa Conclusao (%)", "Valor BM (R$)"])
            for r in dados["por_periodo"]:
                writer.writerow([
                    r["label"],
                    r["data_ini"],
                    r["data_fim"],
                    r["equipes_ativas"],
                    r["total_os"],
                    r["concluidas"],
                    r["nao_concluidas"],
                    r["outras"],
                    f"{r['taxa_conclusao']:.1f}%".replace(".", ","),
                    f"{r['valor_bm']:.2f}".replace(".", ","),
                ])
            fname = f"periodo_{agrupamento}_{meta['slug']}_{hoje_slug}.csv"
        return buf.getvalue().encode("utf-8-sig"), fname

    # Exportação completa de OS filtradas (limite de segurança: 50.000 linhas)
    if data_inicio is None and data_fim is None:
        data_inicio, data_fim = calcular_ciclo_atual()

    where_os, params_os = _build_filters(
        meta, data_inicio, data_fim, equipe=equipe, status_filtro=status_filtro, busca=busca,
        ignorar_status=False, incluir_vistorias=incluir_vistorias
    )
    from_sql = _build_from_clause(meta)
    eq_sql = meta["equipe_sql"]
    val_sql = meta["valor_sql"]
    metr_sql = "COALESCE(t.metragem, 0)" if meta["tem_metragem"] else "0::numeric"
    end_cols = (
        "COALESCE(t.endereco, '') AS endereco, COALESCE(t.bairro, '') AS bairro, COALESCE(t.cidade, '') AS cidade"
        if meta["tem_endereco"]
        else "'' AS endereco, '' AS bairro, '' AS cidade"
    )
    horario_col = "COALESCE(t.inicio_fim, '') AS inicio_fim" if meta["tem_inicio_fim"] else "'' AS inicio_fim"

    writer.writerow([
        "Data", "Ordem de Servico", "CDC/Matricula", "Equipe", "Status",
        "Servico / Habilidade", "Bairro", "Cidade", "Endereco", "Horario", "Prazo Cliente", "Valor (R$)"
    ] + (["Metragem (m2)"] if meta["tem_metragem"] else []))

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT
                    to_char(t.data, 'DD/MM/YYYY') AS data_fmt,
                    COALESCE(t.ordem_servico, '') AS ordem_servico,
                    COALESCE(t.cdc_matricula::text, '') AS cdc_matricula,
                    {eq_sql} AS equipe,
                    COALESCE(t.status_atividade, '') AS status_atividade,
                    COALESCE(t.habilidade_trabalho, '') AS habilidade_trabalho,
                    {end_cols},
                    {horario_col},
                    to_char(t.prazo_cliente, 'DD/MM/YYYY HH24:MI') AS prazo_fmt,
                    {val_sql} AS valor_servico,
                    {metr_sql} AS metragem
                FROM {from_sql}
                WHERE {where_os}
                ORDER BY t.data DESC, t.id DESC
                LIMIT 50000;
                """,
                params_os,
            )
            for r in cur.fetchall():
                row_vals = [
                    r["data_fmt"],
                    r["ordem_servico"],
                    r["cdc_matricula"],
                    r["equipe"],
                    r["status_atividade"],
                    limpar_nome_servico(r["habilidade_trabalho"]),
                    r["bairro"],
                    r["cidade"],
                    r["endereco"],
                    r["inicio_fim"],
                    r["prazo_fmt"] or "",
                    f"{float(r['valor_servico'] or 0):.2f}".replace(".", ","),
                ]
                if meta["tem_metragem"]:
                    row_vals.append(f"{float(r['metragem'] or 0):.2f}".replace(".", ","))
                writer.writerow(row_vals)

    return buf.getvalue().encode("utf-8-sig"), f"os_{meta['slug']}_{hoje_slug}.csv"


def render_barra_contratos_html(user: Dict[str, Any], contrato_ativo: str = "") -> str:
    """Renderiza pílulas de navegação rápida entre os contratos permitidos ao usuário."""
    acessiveis = WebAuthService.contratos_acessiveis(user)
    if not acessiveis:
        return ""

    color_styles = {
        "sky": (
            "bg-sky-500/25 text-sky-200 border-sky-400/60 shadow-sm shadow-sky-900/40",
            "bg-slate-800/80 hover:bg-sky-500/15 text-slate-300 hover:text-sky-200 border-slate-700 hover:border-sky-500/40",
        ),
        "cyan": (
            "bg-cyan-500/25 text-cyan-200 border-cyan-400/60 shadow-sm shadow-cyan-900/40",
            "bg-slate-800/80 hover:bg-cyan-500/15 text-slate-300 hover:text-cyan-200 border-slate-700 hover:border-cyan-500/40",
        ),
        "emerald": (
            "bg-emerald-500/25 text-emerald-200 border-emerald-400/60 shadow-sm shadow-emerald-900/40",
            "bg-slate-800/80 hover:bg-emerald-500/15 text-slate-300 hover:text-emerald-200 border-slate-700 hover:border-emerald-500/40",
        ),
        "amber": (
            "bg-amber-500/25 text-amber-200 border-amber-400/60 shadow-sm shadow-amber-900/40",
            "bg-slate-800/80 hover:bg-amber-500/15 text-slate-300 hover:text-amber-200 border-slate-700 hover:border-amber-500/40",
        ),
    }

    links = []
    for cfg in CONTRATOS_CONFIG:
        cod = cfg["codigo"]
        if cod not in acessiveis:
            continue
        ativo_cls, normal_cls = color_styles.get(cfg["cor"], color_styles["sky"])
        cls = ativo_cls if cod == contrato_ativo else normal_cls
        links.append(
            f'<a href="{cfg["rota"]}" class="px-2.5 py-1 rounded-lg border text-[11px] font-semibold transition '
            f'inline-flex items-center gap-1.5 {cls}">'
            f'<i class="fa-solid {cfg["icone"]} text-[10px]"></i>'
            f'<span>{html.escape(cfg["nome_curto"])}</span>'
            f'</a>'
        )
    if not links:
        return ""
    return (
        '<div class="border-t border-slate-800/80 bg-slate-950/60">'
        '<div class="w-full max-w-[1600px] mx-auto px-6 sm:px-10 py-2 flex flex-wrap items-center gap-2">'
        '<span class="text-[10px] font-semibold uppercase tracking-wider text-slate-500 mr-1">'
        '<i class="fa-solid fa-layer-group mr-1"></i>Contratos:</span>'
        + "".join(links)
        + "</div></div>"
    )


def render_html_sem_acesso(user: Dict[str, Any], contrato_negado: str = "") -> str:
    """Página amigável quando um usuário tenta acessar um contrato não liberado para ele."""
    nome = html.escape(user.get("nome") or user.get("username") or "Usuário")
    barra = render_barra_contratos_html(user, "")
    contrato_nome = CONTRATOS_MAP.get(contrato_negado, {}).get("nome", contrato_negado or "este contrato")
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Acesso Restrito | RPA BRK</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen flex flex-col">
    {barra}
    <div class="flex-1 flex items-center justify-center p-6">
        <div class="max-w-md w-full rounded-2xl bg-slate-900/85 border border-slate-800 p-8 text-center shadow-2xl space-y-4">
            <div class="w-14 h-14 mx-auto rounded-2xl bg-rose-500/15 border border-rose-500/30 flex items-center justify-center text-rose-400 text-2xl">
                <i class="fa-solid fa-lock"></i>
            </div>
            <h1 class="text-lg font-bold text-white">Acesso não liberado</h1>
            <p class="text-xs text-slate-400 leading-relaxed">
                Olá <strong class="text-white">{nome}</strong>, seu usuário não possui permissão para o contrato
                <strong class="text-rose-300">{html.escape(contrato_nome)}</strong>.
                Solicite ao administrador a liberação da flag de contrato.
            </p>
            <div class="pt-2 flex items-center justify-center gap-2">
                <a href="/logout" class="px-4 py-2 rounded-lg bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 border border-rose-500/30 text-xs font-semibold transition">
                    <i class="fa-solid fa-right-from-bracket mr-1.5"></i>Trocar de conta
                </a>
            </div>
        </div>
    </div>
</body>
</html>"""


def render_html_auditoria_contrato(contrato: str, user: Dict[str, Any]) -> str:
    """Renderiza a página dedicada de Auditoria & BM para Fiscalização, Hidrômetro ou Pav. Operacional."""
    if contrato not in AUDITORIA_CONTRATO_META:
        raise ValueError(f"Contrato desconhecido: {contrato}")

    meta = AUDITORIA_CONTRATO_META[contrato]
    is_admin = (user.get("cargo") == "admin")
    nome = html.escape(user.get("nome") or user.get("username") or "Usuário")

    cor = meta["cor"]
    cor_badge_cls = {
        "sky": "bg-sky-500/20 text-sky-300 border-sky-500/30",
        "cyan": "bg-cyan-500/20 text-cyan-300 border-cyan-500/30",
        "emerald": "bg-emerald-500/20 text-emerald-300 border-emerald-500/30",
    }.get(cor, "bg-blue-500/20 text-blue-300 border-blue-500/30")

    cor_logo_cls = {
        "sky": "bg-sky-500/20 border-sky-500/30 text-sky-400 hover:bg-sky-500/30",
        "cyan": "bg-cyan-500/20 border-cyan-500/30 text-cyan-400 hover:bg-cyan-500/30",
        "emerald": "bg-emerald-500/20 border-emerald-500/30 text-emerald-400 hover:bg-emerald-500/30",
    }.get(cor, "bg-blue-500/20 border-blue-500/30 text-blue-400")

    if is_admin:
        logo_html = (
            f'<a href="/" class="w-9 h-9 rounded-xl border flex items-center justify-center font-bold transition {cor_logo_cls}" '
            f'title="Voltar ao Painel Principal"><i class="fa-solid {meta["icone"]} text-base"></i></a>'
        )
        btn_voltar = (
            '<a href="/" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 '
            'hover:text-white border border-slate-700 text-xs font-medium transition flex items-center gap-1.5">'
            '<i class="fa-solid fa-arrow-left text-xs"></i>Painel Admin</a>'
        )
        cargo_pill = '<span class="px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-300 text-[10px] font-bold uppercase">Admin</span>'
        cargo_icon = '<i class="fa-solid fa-user-shield text-indigo-400"></i>'
    else:
        logo_html = (
            f'<div class="w-9 h-9 rounded-xl border flex items-center justify-center font-bold {cor_logo_cls}">'
            f'<i class="fa-solid {meta["icone"]} text-base"></i></div>'
        )
        btn_voltar = ""
        cargo_pill = '<span class="px-1.5 py-0.5 rounded bg-sky-500/20 text-sky-300 text-[10px] font-bold uppercase">Analista</span>'
        cargo_icon = '<i class="fa-solid fa-user-check text-sky-400"></i>'

    user_badge = (
        f'<span class="hidden md:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800/90 '
        f'border border-slate-700 text-[11px] text-slate-300">'
        f'{cargo_icon}<strong class="text-white">{nome}</strong>{cargo_pill}</span>'
        f'<a href="/logout" class="px-3 py-1.5 rounded-lg bg-rose-500/10 hover:bg-rose-500/20 text-rose-300 '
        f'border border-rose-500/30 text-xs font-medium transition flex items-center gap-1.5" title="Sair da conta">'
        f'<i class="fa-solid fa-right-from-bracket text-xs"></i><span>Sair</span></a>'
    )

    barra_contratos = render_barra_contratos_html(user, contrato_ativo=contrato)
    ciclo_ini, ciclo_fim = calcular_ciclo_atual()
    hoje_iso = get_agora_brt().date().isoformat()
    api_base = f"/api/auditoria/{meta['slug']}"

    incluir_vistorias_padrao = not bool(meta.get("excluir_vistoria_padrao", False))

    return (
        HTML_AUDITORIA_CONTRATO
        .replace("{{TITULO}}", html.escape(meta["titulo"]))
        .replace("{{SUBTITULO}}", html.escape(meta["subtitulo"]))
        .replace("{{TABELA}}", html.escape(meta.get("tabela_exibicao") or meta["tabela"]))
        .replace("{{BADGE_TEXTO}}", html.escape(meta["badge"]))
        .replace("{{BADGE_CLS}}", cor_badge_cls)
        .replace("{{LOGO_HTML}}", logo_html)
        .replace("{{BTN_VOLTAR}}", btn_voltar)
        .replace("{{USER_BADGE}}", user_badge)
        .replace("{{BARRA_CONTRATOS}}", barra_contratos)
        .replace("{{API_BASE}}", api_base)
        .replace("{{CONTRATO_CODIGO}}", meta["codigo"])
        .replace("{{TEM_METRAGEM_JS}}", "true" if meta["tem_metragem"] else "false")
        .replace("{{INCLUIR_VISTORIAS_CHECKED}}", "checked" if incluir_vistorias_padrao else "")
        .replace("{{CICLO_INI}}", ciclo_ini.isoformat())
        .replace("{{CICLO_FIM}}", ciclo_fim.isoformat())
        .replace("{{HOJE_ISO}}", hoje_iso)
    )


HTML_AUDITORIA_CONTRATO = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{{TITULO}} | RPA BRK</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap');
        body { font-family: 'Inter', sans-serif; }
        .font-mono { font-family: 'JetBrains Mono', monospace; }
        .glass-card {
            background: rgba(15, 23, 42, 0.78);
            backdrop-filter: blur(12px);
            border: 1px solid rgba(255, 255, 255, 0.08);
        }
        ::-webkit-scrollbar { width: 8px; height: 8px; }
        ::-webkit-scrollbar-track { background: #0f172a; }
        ::-webkit-scrollbar-thumb { background: #334155; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: #475569; }
    </style>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen pb-10">

    <!-- Top Navigation Bar -->
    <header class="border-b border-slate-800 bg-slate-900/90 sticky top-0 z-40 backdrop-blur-md">
        <div class="w-full max-w-[1600px] mx-auto px-6 sm:px-10 py-3 flex flex-wrap items-center justify-between gap-3">
            <div class="flex items-center gap-2.5">
                {{LOGO_HTML}}
                <div>
                    <div class="flex items-center gap-2">
                        <h1 class="text-base font-bold tracking-tight text-white">{{TITULO}}</h1>
                        <span class="px-2 py-0.5 text-[11px] font-semibold rounded-full border {{BADGE_CLS}}">{{BADGE_TEXTO}}</span>
                    </div>
                    <p class="text-[11px] text-slate-400">{{SUBTITULO}} • <code class="text-slate-300">{{TABELA}}</code></p>
                </div>
            </div>

            <div class="flex flex-wrap items-center gap-2">
                {{BTN_VOLTAR}}
                <button onclick="exportarCSV('bm')" class="px-3 py-1.5 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/35 text-indigo-200 border border-indigo-500/40 text-xs font-semibold transition flex items-center gap-1.5" title="Exportar resumo do BM em CSV">
                    <i class="fa-solid fa-file-invoice-dollar text-xs"></i>
                    Exportar BM
                </button>
                <button onclick="exportarCSV('os')" class="px-3 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 text-emerald-300 border border-emerald-500/30 text-xs font-semibold transition flex items-center gap-1.5" title="Exportar todas as OS filtradas em CSV">
                    <i class="fa-solid fa-file-csv text-xs"></i>
                    Exportar OS
                </button>
                <button onclick="carregarAuditoria(1)" class="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold transition flex items-center gap-1.5 shadow-md shadow-blue-900/30">
                    <i class="fa-solid fa-rotate text-xs" id="btn-refresh-icon"></i>
                    Atualizar
                </button>
                {{USER_BADGE}}
            </div>
        </div>
        {{BARRA_CONTRATOS}}
    </header>

    <main class="w-full max-w-[1600px] mx-auto px-6 sm:px-10 pt-5 space-y-4">

        <!-- KPIs Principais (2 linhas de 3 cards) -->
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3">
            <div class="glass-card rounded-xl px-4 py-3 border border-slate-800/90">
                <div class="flex items-center justify-between mb-1">
                    <span class="text-[10px] font-semibold uppercase tracking-wider text-blue-300">Total de OS</span>
                    <i class="fa-solid fa-clipboard-list text-blue-400 text-xs"></i>
                </div>
                <div class="text-xl font-black text-white font-mono" id="kpi-total-os">0</div>
                <div class="text-[11px] text-slate-400 mt-0.5" id="kpi-dias-equipes">0 equipes • 0 dias</div>
            </div>

            <div class="glass-card rounded-xl px-4 py-3 border border-emerald-500/25 bg-gradient-to-br from-emerald-950/25 to-slate-900/60">
                <div class="flex items-center justify-between mb-1">
                    <span class="text-[10px] font-semibold uppercase tracking-wider text-emerald-300">Concluídas</span>
                    <i class="fa-solid fa-circle-check text-emerald-400 text-xs"></i>
                </div>
                <div class="flex items-baseline gap-2">
                    <span class="text-xl font-black text-emerald-300 font-mono" id="kpi-concluidas">0</span>
                    <span class="text-xs font-bold text-emerald-400" id="kpi-taxa">0%</span>
                </div>
                <div class="w-full h-1.5 bg-slate-800 rounded-full overflow-hidden mt-1.5">
                    <div id="kpi-barra-taxa" class="h-full bg-emerald-400 transition-all duration-500" style="width:0%"></div>
                </div>
            </div>

            <div class="glass-card rounded-xl px-4 py-3 border border-rose-500/25 bg-gradient-to-br from-rose-950/25 to-slate-900/60">
                <div class="flex items-center justify-between mb-1">
                    <span class="text-[10px] font-semibold uppercase tracking-wider text-rose-300">Não Concluídas</span>
                    <i class="fa-solid fa-circle-xmark text-rose-400 text-xs"></i>
                </div>
                <div class="text-xl font-black text-rose-300 font-mono" id="kpi-nao-concluidas">0</div>
                <div class="text-[11px] text-slate-400 mt-0.5 truncate" id="kpi-outras-detalhe">Canc: 0 • Susp: 0 • Pend: 0</div>
            </div>

            <div class="glass-card rounded-xl px-4 py-3 border border-indigo-500/30 bg-gradient-to-br from-indigo-950/30 to-slate-900/60">
                <div class="flex items-center justify-between mb-1">
                    <span class="text-[10px] font-semibold uppercase tracking-wider text-indigo-300">BM Concluído</span>
                    <i class="fa-solid fa-coins text-indigo-400 text-xs"></i>
                </div>
                <div class="text-xl font-black text-indigo-200 font-mono" id="kpi-valor-bm">R$ 0,00</div>
                <div class="text-[11px] text-slate-400 mt-0.5" id="kpi-ticket">Ticket médio: R$ 0,00</div>
            </div>

            <div class="glass-card rounded-xl px-4 py-3 border border-amber-500/25 bg-gradient-to-br from-amber-950/20 to-slate-900/60">
                <div class="flex items-center justify-between mb-1">
                    <span class="text-[10px] font-semibold uppercase tracking-wider text-amber-300">Valor Não Concl.</span>
                    <i class="fa-solid fa-scale-unbalanced text-amber-400 text-xs"></i>
                </div>
                <div class="text-xl font-black text-amber-300 font-mono" id="kpi-valor-nao-conc">R$ 0,00</div>
                <div class="text-[11px] text-slate-400 mt-0.5" id="kpi-sem-valor">0 concluídas sem valor</div>
            </div>

            <div class="glass-card rounded-xl px-4 py-3 border border-slate-800/90">
                <div class="flex items-center justify-between mb-1">
                    <span class="text-[10px] font-semibold uppercase tracking-wider text-cyan-300" id="kpi-extra-lbl">Média / Equipe</span>
                    <i class="fa-solid fa-users text-cyan-400 text-xs"></i>
                </div>
                <div class="text-xl font-black text-white font-mono" id="kpi-extra-val">0</div>
                <div class="text-[11px] text-slate-400 mt-0.5" id="kpi-extra-sub">OS concluídas por equipe</div>
            </div>
        </div>

        <!-- Barra de Filtros -->
        <section class="glass-card rounded-2xl p-4 space-y-3">
            <!-- Atalhos de Período + Agrupamento Dia/Semana/Ciclo -->
            <div class="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-800/80">
                <div class="flex flex-wrap items-center gap-1.5">
                    <span class="text-[11px] font-semibold text-slate-400 mr-1"><i class="fa-regular fa-calendar mr-1"></i>Período:</span>
                    <button onclick="aplicarPeriodo('hoje')" data-preset="hoje" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">Hoje</button>
                    <button onclick="aplicarPeriodo('ontem')" data-preset="ontem" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">Ontem</button>
                    <button onclick="aplicarPeriodo('semana')" data-preset="semana" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">Semana Atual</button>
                    <button onclick="aplicarPeriodo('7d')" data-preset="7d" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">7 dias</button>
                    <button onclick="aplicarPeriodo('ciclo_atual')" data-preset="ciclo_atual" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-blue-600/30 text-blue-200 border border-blue-500/60 transition">Ciclo Atual (16–15)</button>
                    <button onclick="aplicarPeriodo('ciclo_anterior')" data-preset="ciclo_anterior" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">Ciclo Anterior</button>
                    <button onclick="aplicarPeriodo('30d')" data-preset="30d" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">30 dias</button>
                    <button onclick="aplicarPeriodo('todos')" data-preset="todos" class="btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">Todos os Ciclos</button>
                </div>

                <div class="flex flex-wrap items-center gap-2">
                    <label class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl bg-slate-950/90 border border-slate-800 text-[11px] font-semibold text-slate-300 cursor-pointer hover:border-slate-700" title="Quando desmarcado, segue a regra do BM oficial excluindo habilidades com VISTORIA">
                        <input type="checkbox" id="f-incluir-vistorias" {{INCLUIR_VISTORIAS_CHECKED}} onchange="carregarAuditoria(1)" class="accent-blue-500">
                        <span>Incluir Vistorias</span>
                    </label>
                    <div class="flex items-center gap-1 bg-slate-950/90 p-1 rounded-xl border border-slate-800">
                        <span class="text-[10px] font-semibold uppercase text-slate-500 px-2">Agrupar:</span>
                        <button onclick="setAgrupamento('dia')" id="agr-dia" class="px-3 py-1 rounded-lg text-xs font-semibold transition bg-blue-600 text-white">Por Dia</button>
                        <button onclick="setAgrupamento('semana')" id="agr-semana" class="px-3 py-1 rounded-lg text-xs font-semibold transition text-slate-400 hover:text-white">Por Semana</button>
                        <button onclick="setAgrupamento('ciclo')" id="agr-ciclo" class="px-3 py-1 rounded-lg text-xs font-semibold transition text-slate-400 hover:text-white">Por Ciclo</button>
                    </div>
                </div>
            </div>

            <!-- Campos de Filtro -->
            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-2.5 text-xs">
                <div>
                    <label class="block text-[10px] font-semibold uppercase text-slate-400 mb-1">Data Início</label>
                    <input type="date" id="f-data-ini" value="{{CICLO_INI}}" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white font-mono focus:outline-none focus:border-blue-500">
                </div>
                <div>
                    <label class="block text-[10px] font-semibold uppercase text-slate-400 mb-1">Data Fim</label>
                    <input type="date" id="f-data-fim" value="{{CICLO_FIM}}" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white font-mono focus:outline-none focus:border-blue-500">
                </div>
                <div>
                    <label class="block text-[10px] font-semibold uppercase text-slate-400 mb-1">Equipe</label>
                    <select id="f-equipe" onchange="carregarAuditoria(1)" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white focus:outline-none focus:border-blue-500">
                        <option value="">Todas as Equipes</option>
                    </select>
                </div>
                <div>
                    <label class="block text-[10px] font-semibold uppercase text-slate-400 mb-1">Status (Lista OS)</label>
                    <select id="f-status" onchange="carregarAuditoria(1)" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white focus:outline-none focus:border-blue-500">
                        <option value="todos">Todos os Status</option>
                        <option value="concluidas">Somente Concluídas</option>
                        <option value="nao_concluidas">Somente Não Concluídas</option>
                        <option value="exceto_concluidas">Todas Não Concluídas (+ Canc/Susp/Pend)</option>
                        <option value="outras">Outras (Canc / Susp / Pend)</option>
                        <option value="sem_valor">Concluídas sem Valor (Alerta BM)</option>
                    </select>
                </div>
                <div class="sm:col-span-2 flex items-end gap-2">
                    <div class="flex-1">
                        <label class="block text-[10px] font-semibold uppercase text-slate-400 mb-1">Busca (OS, CDC, Equipe, Bairro, Serviço)</label>
                        <input type="text" id="f-busca" placeholder="Ex: 23-853..., RMM02..., Tabuleiro..." onkeydown="if(event.key==='Enter') carregarAuditoria(1)" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-1.5 text-white placeholder-slate-500 focus:outline-none focus:border-blue-500">
                    </div>
                    <button onclick="carregarAuditoria(1)" class="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-semibold transition flex items-center gap-1.5 h-[34px]">
                        <i class="fa-solid fa-magnifying-glass text-[11px]"></i> Filtrar
                    </button>
                    <button onclick="limparFiltros()" class="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition h-[34px]" title="Limpar filtro de equipe/status/busca">
                        <i class="fa-solid fa-eraser text-xs"></i>
                    </button>
                </div>
            </div>
            <div id="chip-filtro-ativo" class="hidden flex flex-wrap items-center gap-2 pt-1 text-[11px]"></div>
        </section>

        <!-- Abas de Visualização -->
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
            <div class="flex flex-wrap items-center gap-1.5">
                <button onclick="mudarAba('periodo')" id="tab-btn-periodo" class="tab-btn px-4 py-2 rounded-xl text-xs font-bold transition bg-blue-600 text-white shadow-md shadow-blue-900/30">
                    <i class="fa-solid fa-calendar-days mr-1.5"></i>Por Período (<span id="lbl-aba-agr">Dia</span>)
                </button>
                <button onclick="mudarAba('equipe')" id="tab-btn-equipe" class="tab-btn px-4 py-2 rounded-xl text-xs font-bold transition bg-slate-900 text-slate-300 hover:text-white border border-slate-800">
                    <i class="fa-solid fa-users-gear mr-1.5"></i>Por Equipe (<span id="cnt-aba-equipe">0</span>)
                </button>
                <button onclick="mudarAba('bm')" id="tab-btn-bm" class="tab-btn px-4 py-2 rounded-xl text-xs font-bold transition bg-slate-900 text-slate-300 hover:text-white border border-slate-800">
                    <i class="fa-solid fa-file-invoice-dollar mr-1.5"></i>Resumo BM (<span id="cnt-aba-bm">0</span>)
                </button>
                <button onclick="mudarAba('os')" id="tab-btn-os" class="tab-btn px-4 py-2 rounded-xl text-xs font-bold transition bg-slate-900 text-slate-300 hover:text-white border border-slate-800">
                    <i class="fa-solid fa-list-check mr-1.5"></i>Ordens de Serviço (<span id="cnt-aba-os">0</span>)
                </button>
            </div>
            <div class="text-[11px] text-slate-400" id="status-atualizacao">Carregando dados...</div>
        </div>

        <!-- ABA 1: POR PERÍODO (DIA / SEMANA / CICLO) -->
        <section id="pane-periodo" class="glass-card rounded-2xl overflow-hidden">
            <div class="px-5 py-3.5 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h2 class="text-sm font-bold text-white flex items-center gap-2">
                        <i class="fa-solid fa-chart-column text-blue-400"></i>
                        <span>Desempenho e BM agrupados <span id="titulo-agr-periodo">por Dia</span></span>
                    </h2>
                    <p class="text-[11px] text-slate-400">Clique em qualquer linha para abrir as OS daquele período específico</p>
                </div>
                <button onclick="exportarCSV('periodo')" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] font-semibold">
                    <i class="fa-solid fa-download mr-1"></i>CSV Períodos
                </button>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-left text-xs text-slate-300">
                    <thead class="bg-slate-950/90 text-slate-400 uppercase tracking-wider text-[10px] border-b border-slate-800">
                        <tr>
                            <th class="py-3 px-4">Período</th>
                            <th class="py-3 px-3 text-center">Equipes</th>
                            <th class="py-3 px-3 text-right">Total OS</th>
                            <th class="py-3 px-3 text-right text-emerald-400">Concluídas</th>
                            <th class="py-3 px-3 text-right text-rose-400">Não Concl.</th>
                            <th class="py-3 px-3 text-right text-slate-400">Outras</th>
                            <th class="py-3 px-4 w-44">Taxa Conclusão</th>
                            <th class="py-3 px-4 text-right text-indigo-300">Valor BM (R$)</th>
                            <th class="py-3 px-4 text-right">Ação</th>
                        </tr>
                    </thead>
                    <tbody id="tbody-periodo" class="divide-y divide-slate-800/70">
                        <tr><td colspan="9" class="py-8 text-center text-slate-500">Carregando...</td></tr>
                    </tbody>
                </table>
            </div>
        </section>

        <!-- ABA 2: POR EQUIPE -->
        <section id="pane-equipe" class="hidden glass-card rounded-2xl overflow-hidden">
            <div class="px-5 py-3.5 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h2 class="text-sm font-bold text-white flex items-center gap-2">
                        <i class="fa-solid fa-users text-cyan-400"></i>
                        <span>Produção e BM por Equipe</span>
                    </h2>
                    <p class="text-[11px] text-slate-400">Clique em uma equipe para ver sua evolução por Dia, Semana ou Ciclo e suas OS</p>
                </div>
                <button onclick="exportarCSV('equipes')" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px] font-semibold">
                    <i class="fa-solid fa-download mr-1"></i>CSV Equipes
                </button>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-left text-xs text-slate-300">
                    <thead class="bg-slate-950/90 text-slate-400 uppercase tracking-wider text-[10px] border-b border-slate-800">
                        <tr>
                            <th class="py-3 px-4">Equipe</th>
                            <th class="py-3 px-3 text-center">Dias</th>
                            <th class="py-3 px-3 text-right">Total OS</th>
                            <th class="py-3 px-3 text-right text-emerald-400">Concluídas</th>
                            <th class="py-3 px-3 text-right text-rose-400">Não Concl.</th>
                            <th class="py-3 px-3 text-right">Outras</th>
                            <th class="py-3 px-3 text-right">Média/Dia</th>
                            <th class="py-3 px-4 w-40">Taxa Conclusão</th>
                            <th class="py-3 px-4 text-right text-indigo-300">BM Concluído</th>
                            <th class="py-3 px-4 text-right text-amber-300">Não Concl. (R$)</th>
                            <th class="py-3 px-3 text-right">Detalhar</th>
                        </tr>
                    </thead>
                    <tbody id="tbody-equipe" class="divide-y divide-slate-800/70">
                        <tr><td colspan="11" class="py-8 text-center text-slate-500">Carregando...</td></tr>
                    </tbody>
                </table>
            </div>
        </section>

        <!-- ABA 3: RESUMO BM POR SERVIÇO -->
        <section id="pane-bm" class="hidden glass-card rounded-2xl overflow-hidden">
            <div class="px-5 py-3.5 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h2 class="text-sm font-bold text-white flex items-center gap-2">
                        <i class="fa-solid fa-file-invoice-dollar text-indigo-400"></i>
                        <span>Boletim de Medição (BM) por Serviço</span>
                    </h2>
                    <p class="text-[11px] text-slate-400">Somatório financeiro considerando OS válidas com status Concluído no período filtrado</p>
                </div>
                <button onclick="exportarCSV('bm')" class="px-2.5 py-1 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/35 text-indigo-200 border border-indigo-500/40 text-[11px] font-semibold">
                    <i class="fa-solid fa-download mr-1"></i>Exportar BM (CSV)
                </button>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-left text-xs text-slate-300">
                    <thead class="bg-slate-950/90 text-slate-400 uppercase tracking-wider text-[10px] border-b border-slate-800">
                        <tr>
                            <th class="py-3 px-4">Serviço / Habilidade</th>
                            <th class="py-3 px-3 text-right">Total OS</th>
                            <th class="py-3 px-3 text-right text-emerald-400">Concluídas (BM)</th>
                            <th class="py-3 px-3 text-right text-rose-400">Não Concl.</th>
                            <th class="py-3 px-4 text-right">Valor Unit. Médio</th>
                            <th class="py-3 px-4 text-right text-indigo-300">Valor BM (R$)</th>
                            <th class="py-3 px-4 w-36">% do BM</th>
                        </tr>
                    </thead>
                    <tbody id="tbody-bm" class="divide-y divide-slate-800/70">
                        <tr><td colspan="7" class="py-8 text-center text-slate-500">Carregando...</td></tr>
                    </tbody>
                    <tfoot id="tfoot-bm" class="bg-slate-950/90 border-t-2 border-slate-700 font-bold text-white"></tfoot>
                </table>
            </div>
        </section>

        <!-- ABA 4: LISTA DE ORDENS DE SERVIÇO -->
        <section id="pane-os" class="hidden glass-card rounded-2xl overflow-hidden">
            <div class="px-5 py-3.5 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h2 class="text-sm font-bold text-white flex items-center gap-2">
                        <i class="fa-solid fa-list-check text-emerald-400"></i>
                        <span>Ordens de Serviço Detalhadas</span>
                    </h2>
                    <p class="text-[11px] text-slate-400" id="info-paginacao-os">Exibindo 0 registros</p>
                </div>
                <div class="flex items-center gap-2">
                    <button onclick="mudarPagina(-1)" id="btn-prev-page" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 border border-slate-700 text-xs">
                        <i class="fa-solid fa-chevron-left"></i>
                    </button>
                    <span class="text-xs font-mono text-slate-300" id="lbl-pagina">1 / 1</span>
                    <button onclick="mudarPagina(1)" id="btn-next-page" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 border border-slate-700 text-xs">
                        <i class="fa-solid fa-chevron-right"></i>
                    </button>
                </div>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-left text-xs text-slate-300">
                    <thead class="bg-slate-950/90 text-slate-400 uppercase tracking-wider text-[10px] border-b border-slate-800">
                        <tr>
                            <th class="py-3 px-3">Data</th>
                            <th class="py-3 px-3">Nº OS</th>
                            <th class="py-3 px-3">CDC</th>
                            <th class="py-3 px-3">Equipe</th>
                            <th class="py-3 px-3">Status</th>
                            <th class="py-3 px-3">Serviço / Habilidade</th>
                            <th class="py-3 px-3">Bairro / Cidade</th>
                            <th class="py-3 px-3">Horário / Prazo</th>
                            <th class="py-3 px-3 text-right">Valor (R$)</th>
                        </tr>
                    </thead>
                    <tbody id="tbody-os" class="divide-y divide-slate-800/70">
                        <tr><td colspan="9" class="py-8 text-center text-slate-500">Carregando...</td></tr>
                    </tbody>
                </table>
            </div>
        </section>
    </main>

    <script>
        const API_BASE = "{{API_BASE}}";
        const TEM_METRAGEM = {{TEM_METRAGEM_JS}};
        const HOJE_ISO = "{{HOJE_ISO}}";

        let estado = {
            agrupamento: "dia",
            aba: "periodo",
            pagina: 1,
            totalPaginas: 1,
            presetAtivo: "ciclo_atual",
            ultimoPayload: null,
        };

        function esc(s) {
            return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        }

        function fmtBRL(v) {
            return Number(v || 0).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
        }

        function fmtInt(v) {
            return Number(v || 0).toLocaleString('pt-BR');
        }

        function fmtISO(d) {
            const y = d.getFullYear();
            const m = String(d.getMonth() + 1).padStart(2, '0');
            const day = String(d.getDate()).padStart(2, '0');
            return `${y}-${m}-${day}`;
        }

        function parseLocalDate(iso) {
            const [y, m, d] = iso.split('-').map(Number);
            return new Date(y, m - 1, d);
        }

        function aplicarPeriodo(preset) {
            estado.presetAtivo = preset;
            const hoje = parseLocalDate(HOJE_ISO);
            let ini = new Date(hoje);
            let fim = new Date(hoje);

            if (preset === 'hoje') {
                // hoje..hoje
            } else if (preset === 'ontem') {
                ini.setDate(ini.getDate() - 1);
                fim = new Date(ini);
            } else if (preset === 'semana') {
                const dow = (hoje.getDay() + 6) % 7; // Seg = 0
                ini.setDate(hoje.getDate() - dow);
                fim = new Date(ini);
                fim.setDate(ini.getDate() + 6);
            } else if (preset === '7d') {
                ini.setDate(hoje.getDate() - 6);
            } else if (preset === '30d') {
                ini.setDate(hoje.getDate() - 29);
            } else if (preset === 'ciclo_atual') {
                if (hoje.getDate() >= 16) {
                    ini = new Date(hoje.getFullYear(), hoje.getMonth(), 16);
                    fim = new Date(hoje.getFullYear(), hoje.getMonth() + 1, 15);
                } else {
                    ini = new Date(hoje.getFullYear(), hoje.getMonth() - 1, 16);
                    fim = new Date(hoje.getFullYear(), hoje.getMonth(), 15);
                }
            } else if (preset === 'ciclo_anterior') {
                if (hoje.getDate() >= 16) {
                    ini = new Date(hoje.getFullYear(), hoje.getMonth() - 1, 16);
                    fim = new Date(hoje.getFullYear(), hoje.getMonth(), 15);
                } else {
                    ini = new Date(hoje.getFullYear(), hoje.getMonth() - 2, 16);
                    fim = new Date(hoje.getFullYear(), hoje.getMonth() - 1, 15);
                }
            } else if (preset === 'todos') {
                document.getElementById('f-data-ini').value = '2020-01-01';
                document.getElementById('f-data-fim').value = fmtISO(new Date(hoje.getFullYear() + 1, 11, 31));
                destacarPreset(preset);
                if (estado.agrupamento === 'dia') setAgrupamento('ciclo', false);
                carregarAuditoria(1);
                return;
            }

            document.getElementById('f-data-ini').value = fmtISO(ini);
            document.getElementById('f-data-fim').value = fmtISO(fim);
            destacarPreset(preset);
            carregarAuditoria(1);
        }

        function destacarPreset(preset) {
            document.querySelectorAll('.btn-preset').forEach(btn => {
                const ativo = btn.getAttribute('data-preset') === preset;
                btn.className = ativo
                    ? 'btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-blue-600/30 text-blue-200 border border-blue-500/60 transition'
                    : 'btn-preset px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition';
            });
        }

        function setAgrupamento(agr, recarregar = true) {
            estado.agrupamento = agr;
            ['dia', 'semana', 'ciclo'].forEach(k => {
                const el = document.getElementById(`agr-${k}`);
                el.className = (k === agr)
                    ? 'px-3 py-1 rounded-lg text-xs font-semibold transition bg-blue-600 text-white'
                    : 'px-3 py-1 rounded-lg text-xs font-semibold transition text-slate-400 hover:text-white';
            });
            const labels = { dia: 'Dia', semana: 'Semana', ciclo: 'Ciclo' };
            document.getElementById('lbl-aba-agr').textContent = labels[agr] || 'Dia';
            document.getElementById('titulo-agr-periodo').textContent = `por ${labels[agr] || 'Dia'}`;
            if (recarregar) carregarAuditoria(1);
        }

        function mudarAba(aba) {
            estado.aba = aba;
            ['periodo', 'equipe', 'bm', 'os'].forEach(k => {
                document.getElementById(`pane-${k}`).classList.toggle('hidden', k !== aba);
                const btn = document.getElementById(`tab-btn-${k}`);
                btn.className = (k === aba)
                    ? 'tab-btn px-4 py-2 rounded-xl text-xs font-bold transition bg-blue-600 text-white shadow-md shadow-blue-900/30'
                    : 'tab-btn px-4 py-2 rounded-xl text-xs font-bold transition bg-slate-900 text-slate-300 hover:text-white border border-slate-800';
            });
        }

        function limparFiltros() {
            document.getElementById('f-equipe').value = '';
            document.getElementById('f-status').value = 'todos';
            document.getElementById('f-busca').value = '';
            carregarAuditoria(1);
        }

        function filtrarPorPeriodoEspecifico(ini, fim) {
            document.getElementById('f-data-ini').value = ini;
            document.getElementById('f-data-fim').value = fim;
            destacarPreset('');
            mudarAba('os');
            carregarAuditoria(1);
        }

        function filtrarPorEquipe(eq, abrirAba = 'periodo') {
            document.getElementById('f-equipe').value = eq;
            mudarAba(abrirAba);
            carregarAuditoria(1);
        }

        function montarQueryParams(pagina = 1) {
            const p = new URLSearchParams();
            const di = document.getElementById('f-data-ini').value;
            const df = document.getElementById('f-data-fim').value;
            const eq = document.getElementById('f-equipe').value;
            const st = document.getElementById('f-status').value;
            const b = document.getElementById('f-busca').value.trim();
            const incVist = document.getElementById('f-incluir-vistorias').checked;
            if (di) p.set('data_inicio', di);
            if (df) p.set('data_fim', df);
            p.set('agrupamento', estado.agrupamento);
            p.set('incluir_vistorias', incVist ? '1' : '0');
            if (eq) p.set('equipe', eq);
            if (st) p.set('status', st);
            if (b) p.set('busca', b);
            p.set('pagina', String(pagina));
            p.set('por_pagina', '50');
            return p;
        }

        function exportarCSV(tipo) {
            const p = montarQueryParams(1);
            p.set('tipo', tipo || 'os');
            window.location.href = `${API_BASE}/csv?${p.toString()}`;
        }

        function mudarPagina(delta) {
            const nova = estado.pagina + delta;
            if (nova < 1 || nova > estado.totalPaginas) return;
            carregarAuditoria(nova);
        }

        function renderBarraTaxa(taxa) {
            const pct = Math.min(100, Math.max(0, Number(taxa || 0)));
            const cor = pct >= 80 ? 'bg-emerald-400' : (pct >= 60 ? 'bg-amber-400' : 'bg-rose-400');
            return `
                <div class="flex items-center gap-2">
                    <div class="flex-1 h-2 bg-slate-800 rounded-full overflow-hidden">
                        <div class="h-full ${cor} rounded-full" style="width:${pct}%"></div>
                    </div>
                    <span class="font-mono text-[11px] font-bold w-11 text-right">${pct.toFixed(1)}%</span>
                </div>`;
        }

        function renderBadgeStatus(grupo, raw) {
            if (grupo === 'CONCLUIDA') return `<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40">${esc(raw || 'concluído')}</span>`;
            if (grupo === 'NAO_CONCLUIDA') return `<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-rose-500/20 text-rose-300 border border-rose-500/40">${esc(raw || 'não concluído')}</span>`;
            if (grupo === 'CANCELADA') return `<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-slate-700/70 text-slate-300 border border-slate-600">${esc(raw || 'cancelado')}</span>`;
            if (grupo === 'SUSPENSA') return `<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-500/20 text-amber-300 border border-amber-500/40">${esc(raw || 'suspenso')}</span>`;
            return `<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-sky-500/20 text-sky-300 border border-sky-500/40">${esc(raw || 'pendente')}</span>`;
        }

        function atualizarChipsFiltro() {
            const box = document.getElementById('chip-filtro-ativo');
            const eq = document.getElementById('f-equipe').value;
            const st = document.getElementById('f-status').value;
            const b = document.getElementById('f-busca').value.trim();
            const chips = [];
            if (eq) chips.push(`<span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-cyan-500/15 text-cyan-200 border border-cyan-500/30">Equipe: <strong>${esc(eq)}</strong> <button onclick="document.getElementById('f-equipe').value='';carregarAuditoria(1)" class="hover:text-white">&times;</button></span>`);
            if (st && st !== 'todos') chips.push(`<span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-amber-500/15 text-amber-200 border border-amber-500/30">Status: <strong>${esc(st)}</strong> <button onclick="document.getElementById('f-status').value='todos';carregarAuditoria(1)" class="hover:text-white">&times;</button></span>`);
            if (b) chips.push(`<span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-indigo-500/15 text-indigo-200 border border-indigo-500/30">Busca: <strong>${esc(b)}</strong> <button onclick="document.getElementById('f-busca').value='';carregarAuditoria(1)" class="hover:text-white">&times;</button></span>`);
            if (chips.length) {
                box.innerHTML = '<span class="text-slate-500">Filtros ativos:</span>' + chips.join('');
                box.classList.remove('hidden');
            } else {
                box.classList.add('hidden');
            }
        }

        async function carregarAuditoria(pagina = 1) {
            estado.pagina = pagina;
            const icon = document.getElementById('btn-refresh-icon');
            icon.classList.add('fa-spin');
            atualizarChipsFiltro();

            try {
                const qs = montarQueryParams(pagina).toString();
                const res = await fetch(`${API_BASE}?${qs}`);
                if (res.status === 401) { window.location.href = '/login'; return; }
                if (res.status === 403) { window.location.reload(); return; }
                const data = await res.json();
                if (!res.ok) throw new Error(data.erro || 'Erro ao carregar dados');

                estado.ultimoPayload = data;
                renderDados(data);
            } catch (e) {
                document.getElementById('status-atualizacao').textContent = `Erro: ${e.message}`;
                document.getElementById('tbody-periodo').innerHTML = `<tr><td colspan="9" class="py-8 text-center text-rose-400">${esc(e.message)}</td></tr>`;
            } finally {
                icon.classList.remove('fa-spin');
            }
        }

        function renderDados(data) {
            const r = data.resumo || {};
            document.getElementById('kpi-total-os').textContent = fmtInt(r.total_os);
            document.getElementById('kpi-dias-equipes').textContent = `${fmtInt(r.equipes_ativas)} equipe(s) • ${fmtInt(r.dias_ativos)} dia(s)`;
            document.getElementById('kpi-concluidas').textContent = fmtInt(r.concluidas);
            document.getElementById('kpi-taxa').textContent = `${Number(r.taxa_conclusao || 0).toFixed(1)}%`;
            document.getElementById('kpi-barra-taxa').style.width = `${Math.min(100, Number(r.taxa_conclusao || 0))}%`;
            document.getElementById('kpi-nao-concluidas').textContent = fmtInt(r.nao_concluidas);
            document.getElementById('kpi-outras-detalhe').textContent = `Canc: ${fmtInt(r.canceladas)} • Susp: ${fmtInt(r.suspensas)} • Pend: ${fmtInt(r.pendentes)}`;
            document.getElementById('kpi-valor-bm').textContent = fmtBRL(r.valor_bm_concluido);
            document.getElementById('kpi-ticket').textContent = `Ticket médio: ${fmtBRL(r.ticket_medio)}`;
            document.getElementById('kpi-valor-nao-conc').textContent = fmtBRL(r.valor_nao_concluido);
            document.getElementById('kpi-sem-valor').innerHTML = r.concluidas_sem_valor > 0
                ? `<span class="text-rose-300 font-semibold">${fmtInt(r.concluidas_sem_valor)} concluída(s) sem valor</span>`
                : 'Todas as concluídas precificadas';

            if (TEM_METRAGEM) {
                document.getElementById('kpi-extra-lbl').textContent = 'Metragem BM';
                document.getElementById('kpi-extra-val').textContent = `${Number(r.metragem_concluida || 0).toLocaleString('pt-BR', {minimumFractionDigits:2, maximumFractionDigits:2})} m²`;
                document.getElementById('kpi-extra-sub').textContent = 'Área total concluída no período';
            } else {
                const mediaEq = r.equipes_ativas > 0 ? (r.concluidas / r.equipes_ativas).toFixed(1) : '0.0';
                document.getElementById('kpi-extra-val').textContent = mediaEq;
                document.getElementById('kpi-extra-sub').textContent = `OS concluídas / equipe (${fmtInt(r.equipes_ativas)} ativas)`;
            }

            // Atualiza dropdown de equipes preservando seleção atual
            const selEq = document.getElementById('f-equipe');
            const eqAtual = selEq.value;
            const eqs = data.equipes_disponiveis || [];
            selEq.innerHTML = '<option value="">Todas as Equipes (' + eqs.length + ')</option>' +
                eqs.map(e => `<option value="${esc(e)}" ${e === eqAtual ? 'selected' : ''}>${esc(e)}</option>`).join('');

            // Contadores abas
            const periodos = data.por_periodo || [];
            const equipes = data.por_equipe || [];
            const bms = data.bm_servicos || [];
            const pag = data.paginacao || {};
            document.getElementById('cnt-aba-equipe').textContent = fmtInt(equipes.length);
            document.getElementById('cnt-aba-bm').textContent = fmtInt(bms.length);
            document.getElementById('cnt-aba-os').textContent = fmtInt(pag.total_itens || 0);
            document.getElementById('status-atualizacao').textContent = `Atualizado às ${new Date().toLocaleTimeString('pt-BR')}`;

            // Render Tabela Período
            const tbPer = document.getElementById('tbody-periodo');
            if (!periodos.length) {
                tbPer.innerHTML = '<tr><td colspan="9" class="py-8 text-center text-slate-500">Nenhum dado encontrado no período selecionado.</td></tr>';
            } else {
                tbPer.innerHTML = periodos.map(p => `
                    <tr class="hover:bg-slate-800/45 transition cursor-pointer" onclick="filtrarPorPeriodoEspecifico('${esc(p.data_ini)}', '${esc(p.data_fim)}')">
                        <td class="py-2.5 px-4 font-semibold text-white whitespace-nowrap">${esc(p.label)}</td>
                        <td class="py-2.5 px-3 text-center font-mono text-slate-300">${fmtInt(p.equipes_ativas)}</td>
                        <td class="py-2.5 px-3 text-right font-mono font-semibold text-white">${fmtInt(p.total_os)}</td>
                        <td class="py-2.5 px-3 text-right font-mono font-bold text-emerald-300">${fmtInt(p.concluidas)}</td>
                        <td class="py-2.5 px-3 text-right font-mono font-semibold text-rose-300">${fmtInt(p.nao_concluidas)}</td>
                        <td class="py-2.5 px-3 text-right font-mono text-slate-400">${fmtInt(p.outras)}</td>
                        <td class="py-2.5 px-4">${renderBarraTaxa(p.taxa_conclusao)}</td>
                        <td class="py-2.5 px-4 text-right font-mono font-bold text-indigo-200">${fmtBRL(p.valor_bm)}</td>
                        <td class="py-2.5 px-4 text-right">
                            <span class="px-2 py-1 rounded-lg bg-slate-800 text-blue-300 border border-slate-700 text-[11px] font-semibold">Ver OS &rarr;</span>
                        </td>
                    </tr>`).join('');
            }

            // Render Tabela Equipes
            const tbEq = document.getElementById('tbody-equipe');
            if (!equipes.length) {
                tbEq.innerHTML = '<tr><td colspan="11" class="py-8 text-center text-slate-500">Nenhuma equipe com atividades neste filtro.</td></tr>';
            } else {
                tbEq.innerHTML = equipes.map(e => `
                    <tr class="hover:bg-slate-800/45 transition">
                        <td class="py-2.5 px-4 font-mono font-bold text-white whitespace-nowrap">${esc(e.equipe)}</td>
                        <td class="py-2.5 px-3 text-center font-mono text-slate-400">${fmtInt(e.dias_ativos)}</td>
                        <td class="py-2.5 px-3 text-right font-mono font-semibold text-white">${fmtInt(e.total_os)}</td>
                        <td class="py-2.5 px-3 text-right font-mono font-bold text-emerald-300">${fmtInt(e.concluidas)}</td>
                        <td class="py-2.5 px-3 text-right font-mono font-semibold text-rose-300">${fmtInt(e.nao_concluidas)}</td>
                        <td class="py-2.5 px-3 text-right font-mono text-slate-400" title="Canc: ${e.canceladas} | Susp: ${e.suspensas} | Pend: ${e.pendentes}">${fmtInt(e.outras)}</td>
                        <td class="py-2.5 px-3 text-right font-mono text-cyan-300">${Number(e.media_dia || 0).toFixed(1)}</td>
                        <td class="py-2.5 px-4">${renderBarraTaxa(e.taxa_conclusao)}</td>
                        <td class="py-2.5 px-4 text-right font-mono font-bold text-indigo-200">${fmtBRL(e.valor_bm)}</td>
                        <td class="py-2.5 px-4 text-right font-mono text-amber-300">${fmtBRL(e.valor_nao_concluido)}</td>
                        <td class="py-2.5 px-3 text-right whitespace-nowrap">
                            <button onclick="filtrarPorEquipe('${esc(e.equipe)}', 'periodo')" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-blue-600/30 text-blue-300 border border-slate-700 text-[10px] font-semibold mr-1" title="Ver por Dia/Semana/Ciclo">Períodos</button>
                            <button onclick="filtrarPorEquipe('${esc(e.equipe)}', 'os')" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-emerald-600/30 text-emerald-300 border border-slate-700 text-[10px] font-semibold" title="Ver lista de OS">OS</button>
                        </td>
                    </tr>`).join('');
            }

            // Render Tabela BM
            const tbBm = document.getElementById('tbody-bm');
            const tfBm = document.getElementById('tfoot-bm');
            if (!bms.length) {
                tbBm.innerHTML = '<tr><td colspan="7" class="py-8 text-center text-slate-500">Nenhum serviço encontrado para composição do BM.</td></tr>';
                tfBm.innerHTML = '';
            } else {
                tbBm.innerHTML = bms.map(b => `
                    <tr class="hover:bg-slate-800/45 transition">
                        <td class="py-2.5 px-4 font-semibold text-white">${esc(b.servico)}</td>
                        <td class="py-2.5 px-3 text-right font-mono text-slate-300">${fmtInt(b.total_os)}</td>
                        <td class="py-2.5 px-3 text-right font-mono font-bold text-emerald-300">${fmtInt(b.concluidas)}</td>
                        <td class="py-2.5 px-3 text-right font-mono text-rose-300">${fmtInt(b.nao_concluidas)}</td>
                        <td class="py-2.5 px-4 text-right font-mono text-slate-300">${fmtBRL(b.valor_unitario)}</td>
                        <td class="py-2.5 px-4 text-right font-mono font-bold text-indigo-200">${fmtBRL(b.valor_bm)}</td>
                        <td class="py-2.5 px-4">
                            <div class="flex items-center gap-2">
                                <div class="flex-1 h-2 bg-slate-800 rounded-full overflow-hidden">
                                    <div class="h-full bg-indigo-400 rounded-full" style="width:${Math.min(100, b.pct_bm || 0)}%"></div>
                                </div>
                                <span class="font-mono text-[11px] w-11 text-right">${Number(b.pct_bm || 0).toFixed(1)}%</span>
                            </div>
                        </td>
                    </tr>`).join('');
                tfBm.innerHTML = `
                    <tr>
                        <td class="py-3 px-4 uppercase tracking-wider text-xs">Total Geral BM</td>
                        <td class="py-3 px-3 text-right font-mono">${fmtInt(r.total_os)}</td>
                        <td class="py-3 px-3 text-right font-mono text-emerald-300">${fmtInt(r.concluidas)}</td>
                        <td class="py-3 px-3 text-right font-mono text-rose-300">${fmtInt(r.nao_concluidas)}</td>
                        <td class="py-3 px-4 text-right font-mono text-slate-400">${fmtBRL(r.ticket_medio)}</td>
                        <td class="py-3 px-4 text-right font-mono text-indigo-200 text-sm">${fmtBRL(r.valor_bm_concluido)}</td>
                        <td class="py-3 px-4 text-right font-mono">100,0%</td>
                    </tr>`;
            }

            // Render Tabela OS
            const ordens = data.ordens_servico || [];
            estado.pagina = pag.pagina || 1;
            estado.totalPaginas = pag.total_paginas || 1;
            document.getElementById('lbl-pagina').textContent = `${estado.pagina} / ${estado.totalPaginas}`;
            document.getElementById('btn-prev-page').disabled = estado.pagina <= 1;
            document.getElementById('btn-next-page').disabled = estado.pagina >= estado.totalPaginas;
            document.getElementById('info-paginacao-os').textContent = `Exibindo ${ordens.length} de ${fmtInt(pag.total_itens || 0)} OS filtrada(s)`;

            const tbOs = document.getElementById('tbody-os');
            if (!ordens.length) {
                tbOs.innerHTML = '<tr><td colspan="9" class="py-8 text-center text-slate-500">Nenhuma OS encontrada com os filtros atuais.</td></tr>';
            } else {
                tbOs.innerHTML = ordens.map(o => {
                    const local = [o.bairro, o.cidade].filter(Boolean).join(' • ') || '-';
                    let prazoBadge = '';
                    if (o.no_prazo === true) prazoBadge = '<span class="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px] font-semibold">No prazo</span>';
                    else if (o.no_prazo === false) prazoBadge = '<span class="px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-300 text-[10px] font-semibold">Atrasada</span>';
                    const valCls = (o.status_grupo === 'CONCLUIDA' && o.valor_servico <= 0) ? 'text-rose-400 font-bold' : (o.status_grupo === 'CONCLUIDA' ? 'text-emerald-300 font-bold' : 'text-slate-400');
                    return `
                        <tr class="hover:bg-slate-800/45 transition">
                            <td class="py-2 px-3 font-mono text-slate-300 whitespace-nowrap">${esc(o.data_fmt)}</td>
                            <td class="py-2 px-3 font-mono font-bold text-white whitespace-nowrap">${esc(o.ordem_servico)}</td>
                            <td class="py-2 px-3 font-mono text-slate-400 whitespace-nowrap">${esc(o.cdc_matricula || '-')}</td>
                            <td class="py-2 px-3 font-mono text-cyan-300 whitespace-nowrap">${esc(o.equipe)}</td>
                            <td class="py-2 px-3 whitespace-nowrap">${renderBadgeStatus(o.status_grupo, o.status_atividade)}</td>
                            <td class="py-2 px-3 max-w-xs truncate" title="${esc(o.habilidade_trabalho)}">${esc(o.servico_limpo)}</td>
                            <td class="py-2 px-3 max-w-[180px] truncate text-slate-400" title="${esc(o.endereco)}">${esc(local)}</td>
                            <td class="py-2 px-3 whitespace-nowrap text-[11px] text-slate-400">
                                <div>${esc(o.inicio_fim || '-')} ${prazoBadge}</div>
                                ${o.prazo_fmt ? `<div class="text-[10px] text-slate-500">Prazo: ${esc(o.prazo_fmt)}</div>` : ''}
                            </td>
                            <td class="py-2 px-3 text-right font-mono whitespace-nowrap ${valCls}">${fmtBRL(o.valor_servico)}</td>
                        </tr>`;
                }).join('');
            }
        }

        document.addEventListener('DOMContentLoaded', () => {
            carregarAuditoria(1);
        });
    </script>
</body>
</html>
"""
