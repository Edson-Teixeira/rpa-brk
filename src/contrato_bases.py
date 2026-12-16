import csv
import io
import logging
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font, PatternFill
import pandas as pd
from psycopg2.extras import RealDictCursor, execute_values

from src.auditoria_contratos import (
    exportar_csv_auditoria_contrato,
    obter_auditoria_contrato,
)
from src.config import get_agora_brt
from src.database import DataParser, DatabaseService, get_db_connection
from src.pavimento_importer import (
    garantir_tabela_log_importacoes,
    gerar_modelo_pavimento_csv,
    gerar_modelo_pavimento_xlsx,
    import_pavimento_file,
)

logger = logging.getLogger(__name__)

CONTRATO_BASE_META: Dict[str, Dict[str, Any]] = {
    "fiscalizacao": {
        "codigo": "fiscalizacao",
        "slug": "fiscalizacao",
        "nome": "Fiscalização",
        "tabela": "brk_fiscalizacao",
        "colunas_modelo": [
            "Data", "Ordem de Serviço", "CDC/Matricula", "Recurso", "Nome da Equipe",
            "Status da Atividade", "Habilidade de Trabalho", "Tipo de Atividade",
            "Endereço", "Bairro", "Cidade", "Início - Fim", "Valor Serviço",
        ],
        "exemplo_modelo": [
            "15/11/2026", "23-8500001", "123456", "FISC-EQ-01", "FISC-EQ-01",
            "Concluído", "101VISTORIA LIGACAO CLANDESTINA(1/100)", "Fiscalização",
            "Rua Exemplo, 100", "Centro", "Maceió", "08:30 - 09:15", "185,00",
        ],
    },
    "hidrometro": {
        "codigo": "hidrometro",
        "slug": "hidrometro",
        "nome": "Hidrômetro",
        "tabela": "brk_hidrometro",
        "colunas_modelo": [
            "Data", "Ordem de Serviço", "CDC/Matricula", "Recurso", "Nome da Equipe",
            "Status da Atividade", "Habilidade de Trabalho", "Tipo de Atividade",
            "Endereço", "Bairro", "Cidade", "Início - Fim", "Valor Serviço",
        ],
        "exemplo_modelo": [
            "15/11/2026", "23-9000001", "654321", "HIDRO-EQ-02", "HIDRO-EQ-02",
            "Concluído", "205TROCA PREVENTIVA HIDROMETRO 3/4(1/100)", "Hidrometria",
            "Av. Central, 250", "Pajuçara", "Maceió", "09:00 - 09:40", "170,50",
        ],
    },
    "pavimento_operacional": {
        "codigo": "pavimento_operacional",
        "slug": "pavimento-operacional",
        "nome": "Pavimento Operacional",
        "tabela": "brk_pav_opera",
        "colunas_modelo": [
            "Data", "Ordem de Serviço", "CDC/Matricula", "Recurso",
            "Status da Atividade", "Habilidade de Trabalho",
            "Metragem", "Valor", "Total",
        ],
        "exemplo_modelo": [
            "15/11/2026", "23-7700001", "112233", "PAV-OP-01",
            "Concluído", "RECOMPOSICAO ASFALTICA CBUQ",
            "3,50", "320,00", "1120,00",
        ],
    },
    "pavimento_comercial": {
        "codigo": "pavimento_comercial",
        "slug": "pavimento-comercial",
        "nome": "Pavimento Comercial",
        "tabela": "brk_pav_comer",
    },
}

SLUG_TO_BASE_COD = {
    "fiscalizacao": "fiscalizacao",
    "hidrometro": "hidrometro",
    "pavimento-operacional": "pavimento_operacional",
    "pavimento-comercial": "pavimento_comercial",
    "pavimento": "pavimento_comercial",
}


def _norm_col(name: str) -> str:
    s = str(name or "").strip().lower()
    s = unicodedata.normalize("NFKD", s).encode("ASCII", "ignore").decode("utf-8")
    s = re.sub(r"[^a-z0-9_]+", "_", s)
    return re.sub(r"_+", "_", s).strip("_")


def _ler_planilha_bytes(content: bytes, filename: str) -> pd.DataFrame:
    fname_low = (filename or "").lower()
    if fname_low.endswith((".xlsx", ".xls")):
        return pd.read_excel(io.BytesIO(content), dtype=str).fillna("")

    for enc in ("utf-8-sig", "utf-8", "latin1", "cp1252"):
        try:
            text = content.decode(enc)
            sample = text[:4096]
            sep = ";" if sample.count(";") >= sample.count(",") else ","
            df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False)
            if len(df.columns) >= 2:
                return df.fillna("")
        except Exception:
            continue
    raise ValueError("Não foi possível ler o arquivo. Use .xlsx ou .csv válido.")


def _pick(row_norm: Dict[str, Any], aliases: List[str], default: str = "") -> str:
    for a in aliases:
        if a in row_norm and str(row_norm[a]).strip() != "":
            return str(row_norm[a]).strip()
    return default


def _registrar_log(
    tabela_destino: str,
    usuario_id: Optional[int],
    usuario_nome: str,
    nome_arquivo: str,
    total_linhas: int,
    linhas_substituidas: int,
    linhas_preservadas: int,
    data_referencia: Optional[date],
    acao: str,
    status: str,
    mensagem: str,
):
    try:
        garantir_tabela_log_importacoes()
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO rpa_pav_importacoes_log (
                        usuario_id, usuario_nome, tabela_destino, nome_arquivo,
                        total_linhas, linhas_substituidas, linhas_preservadas,
                        data_referencia, acao, status, mensagem, criado_em
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        usuario_id,
                        usuario_nome or "Sistema",
                        tabela_destino,
                        (nome_arquivo or "")[:255],
                        total_linhas,
                        linhas_substituidas,
                        linhas_preservadas,
                        data_referencia,
                        acao,
                        status,
                        mensagem,
                        get_agora_brt(),
                    ),
                )
    except Exception as e:
        logger.warning(f"Falha ao gravar log de importação ({tabela_destino}): {e}")


def listar_importacoes_contrato(contrato_cod: str, limite: int = 20) -> List[Dict[str, Any]]:
    meta = CONTRATO_BASE_META[contrato_cod]
    garantir_tabela_log_importacoes()
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    id,
                    usuario_nome,
                    tabela_destino,
                    nome_arquivo,
                    total_linhas,
                    linhas_substituidas,
                    linhas_preservadas,
                    to_char(data_referencia, 'DD/MM/YYYY') AS data_referencia_fmt,
                    acao,
                    status,
                    mensagem,
                    to_char(criado_em, 'DD/MM/YYYY HH24:MI') AS criado_em_fmt
                FROM rpa_pav_importacoes_log
                WHERE tabela_destino = %s
                ORDER BY criado_em DESC
                LIMIT %s;
                """,
                (meta["tabela"], limite),
            )
            return [dict(r) for r in cur.fetchall()]


def _gerar_xlsx_bytes(headers: List[str], rows: List[List[Any]], sheet_name: str = "Base") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]

    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    for r in rows:
        ws.append(r)

    for col in ws.columns:
        max_len = 12
        col_letter = col[0].column_letter
        for cell in col[:200]:
            val = str(cell.value or "")
            if len(val) > max_len:
                max_len = min(len(val), 42)
        ws.column_dimensions[col_letter].width = max_len + 3

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _gerar_csv_bytes(headers: List[str], rows: List[List[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(headers)
    for r in rows:
        out = []
        for v in r:
            if isinstance(v, (float, Decimal)):
                out.append(f"{float(v):.2f}".replace(".", ","))
            elif v is None:
                out.append("")
            else:
                out.append(str(v))
        writer.writerow(out)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def gerar_modelo_contrato(contrato_cod: str, formato: str = "xlsx") -> Tuple[bytes, str, str]:
    fmt = (formato or "xlsx").strip().lower()
    if contrato_cod == "pavimento_comercial":
        if fmt == "csv":
            return gerar_modelo_pavimento_csv(), "text/csv; charset=utf-8", "modelo_pavimento_comercial.csv"
        return (
            gerar_modelo_pavimento_xlsx(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "modelo_pavimento_comercial.xlsx",
        )

    meta = CONTRATO_BASE_META[contrato_cod]
    headers = meta["colunas_modelo"]
    rows = [meta["exemplo_modelo"]]
    slug = meta["slug"].replace("-", "_")
    if fmt == "csv":
        return _gerar_csv_bytes(headers, rows), "text/csv; charset=utf-8", f"modelo_{slug}.csv"
    return (
        _gerar_xlsx_bytes(headers, rows, sheet_name=meta["nome"]),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        f"modelo_{slug}.xlsx",
    )


def exportar_base_contrato(
    contrato_cod: str,
    formato: str = "xlsx",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    equipe: str = "",
    busca: str = "",
) -> Tuple[bytes, str, str]:
    fmt = (formato or "xlsx").strip().lower()
    hoje_slug = get_agora_brt().strftime("%Y%m%d_%H%M")

    where_parts = ["1=1"]
    params: List[Any] = []
    if data_inicio:
        where_parts.append("data >= %s")
        params.append(data_inicio)
    if data_fim:
        where_parts.append("data <= %s")
        params.append(data_fim)

    if contrato_cod == "fiscalizacao":
        if equipe:
            where_parts.append("(COALESCE(nome_equipe, '') = %s OR COALESCE(recurso, '') = %s)")
            params.extend([equipe, equipe])
        if busca.strip():
            like = f"%{busca.strip()}%"
            where_parts.append("(ordem_servico ILIKE %s OR recurso ILIKE %s OR COALESCE(nome_equipe,'') ILIKE %s OR COALESCE(habilidade_trabalho,'') ILIKE %s OR COALESCE(bairro,'') ILIKE %s)")
            params.extend([like, like, like, like, like])
        headers = [
            "Data", "Ordem de Serviço", "CDC/Matricula", "Recurso", "Nome da Equipe",
            "Status da Atividade", "Habilidade de Trabalho", "Tipo Serviço",
            "Endereço", "Bairro", "Cidade", "Início - Fim", "Valor Serviço",
        ]
        sql = f"""
            SELECT
                to_char(data, 'DD/MM/YYYY') AS data_fmt,
                COALESCE(ordem_servico, ''), COALESCE(cdc_matricula::text, ''),
                COALESCE(recurso, ''), COALESCE(nome_equipe, ''),
                COALESCE(status_atividade, ''), COALESCE(habilidade_trabalho, ''),
                COALESCE(tipo_servico, ''), COALESCE(endereco, ''),
                COALESCE(bairro, ''), COALESCE(cidade, ''),
                COALESCE(inicio_fim, ''), COALESCE(valor_servico, 0)
            FROM brk_fiscalizacao
            WHERE {' AND '.join(where_parts)}
            ORDER BY data DESC, id DESC
            LIMIT 50000;
        """
    elif contrato_cod == "hidrometro":
        if equipe:
            where_parts.append("(COALESCE(nome_equipe, '') = %s OR COALESCE(recurso, '') = %s)")
            params.extend([equipe, equipe])
        if busca.strip():
            like = f"%{busca.strip()}%"
            where_parts.append("(ordem_servico ILIKE %s OR recurso ILIKE %s OR COALESCE(nome_equipe,'') ILIKE %s OR COALESCE(habilidade_trabalho,'') ILIKE %s OR COALESCE(bairro,'') ILIKE %s)")
            params.extend([like, like, like, like, like])
        headers = [
            "Data", "Ordem de Serviço", "CDC/Matricula", "Recurso", "Nome da Equipe",
            "Status da Atividade", "Habilidade de Trabalho", "Tipo de Atividade",
            "Endereço", "Bairro", "Cidade", "Início - Fim", "Valor Serviço",
        ]
        sql = f"""
            SELECT
                to_char(data, 'DD/MM/YYYY') AS data_fmt,
                COALESCE(ordem_servico, ''), COALESCE(cdc_matricula::text, ''),
                COALESCE(recurso, ''), COALESCE(nome_equipe, ''),
                COALESCE(status_atividade, ''), COALESCE(habilidade_trabalho, ''),
                COALESCE(tipo_atividade, ''), COALESCE(endereco, ''),
                COALESCE(bairro, ''), COALESCE(cidade, ''),
                COALESCE(inicio_fim, ''), COALESCE(valor_servico, 0)
            FROM brk_hidrometro
            WHERE {' AND '.join(where_parts)}
            ORDER BY data DESC, id DESC
            LIMIT 50000;
        """
    elif contrato_cod == "pavimento_operacional":
        if equipe:
            where_parts.append("COALESCE(recurso, '') = %s")
            params.append(equipe)
        if busca.strip():
            like = f"%{busca.strip()}%"
            where_parts.append("(ordem_servico ILIKE %s OR recurso ILIKE %s OR COALESCE(habilidade_trabalho,'') ILIKE %s)")
            params.extend([like, like, like])
        headers = [
            "Data", "Ordem de Serviço", "CDC/Matricula", "Recurso",
            "Status da Atividade", "Habilidade de Trabalho",
            "Metragem", "Valor", "Total",
        ]
        sql = f"""
            SELECT
                to_char(data, 'DD/MM/YYYY') AS data_fmt,
                COALESCE(ordem_servico, ''), COALESCE(cdc_matricula::text, ''),
                COALESCE(recurso, ''), COALESCE(status_atividade, ''),
                COALESCE(habilidade_trabalho, ''),
                COALESCE(metragem, 0), COALESCE(valor, 0), COALESCE(total, 0)
            FROM brk_pav_opera
            WHERE {' AND '.join(where_parts)}
            ORDER BY data DESC, id DESC
            LIMIT 50000;
        """
    elif contrato_cod == "pavimento_comercial":
        if busca.strip():
            like = f"%{busca.strip()}%"
            where_parts.append("(ordem_servico ILIKE %s OR recurso ILIKE %s OR COALESCE(cdc_matricula,'') ILIKE %s OR COALESCE(habilidade_trabalho,'') ILIKE %s)")
            params.extend([like, like, like, like])
        headers = [
            "Data", "Ordem de Serviço", "CDC/Matricula", "Recurso",
            "Status da Atividade", "Início - Fim", "Habilidade de Trabalho",
            "Metragem", "Valor", "Total", "Validado", "Observação",
        ]
        sql = f"""
            SELECT
                to_char(data, 'DD/MM/YYYY') AS data_fmt,
                COALESCE(ordem_servico, ''), COALESCE(cdc_matricula::text, ''),
                COALESCE(recurso, ''), COALESCE(status_atividade, ''),
                COALESCE(inicio_fim, ''), COALESCE(habilidade_trabalho, ''),
                COALESCE(metragem, 0), COALESCE(valor, 0), COALESCE(total, 0),
                CASE WHEN COALESCE(validado, FALSE) THEN 'Sim' ELSE 'Não' END,
                COALESCE(observacao, '')
            FROM brk_pav_comer
            WHERE {' AND '.join(where_parts)}
            ORDER BY data DESC, id DESC
            LIMIT 50000;
        """
    else:
        raise ValueError(f"Contrato inválido: {contrato_cod}")

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [
                [float(v) if isinstance(v, Decimal) else v for v in r]
                for r in cur.fetchall()
            ]

    meta = CONTRATO_BASE_META[contrato_cod]
    slug = meta["slug"].replace("-", "_")
    if fmt == "csv":
        return _gerar_csv_bytes(headers, rows), "text/csv; charset=utf-8", f"base_{slug}_{hoje_slug}.csv"
    return (
        _gerar_xlsx_bytes(headers, rows, sheet_name=meta["nome"]),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        f"base_{slug}_{hoje_slug}.xlsx",
    )


def importar_base_contrato(
    contrato_cod: str,
    content: bytes,
    filename: str,
    usuario_id: Optional[int],
    usuario_nome: str,
    action: str = "substituir_data",
    date_format: str = "auto",
) -> Dict[str, Any]:
    if contrato_cod == "pavimento_comercial":
        return import_pavimento_file(
            content=content,
            filename=filename,
            usuario_id=usuario_id,
            usuario_nome=usuario_nome,
            action=action,
            date_format=date_format,
        )

    meta = CONTRATO_BASE_META[contrato_cod]
    tabela = meta["tabela"]
    df = _ler_planilha_bytes(content, filename)
    if df.empty:
        return {"success": False, "message": "Arquivo vazio."}

    norm_rows = [{_norm_col(k): v for k, v in rec.items()} for rec in df.to_dict(orient="records")]
    datas_set = set()
    parsed_items = []

    for r in norm_rows:
        dt_raw = _pick(r, ["data", "data_da_atividade", "data_atividade", "data_execucao", "dt_atividade", "dia"])
        dt = DataParser.parse_date(dt_raw)
        os_num = _pick(r, ["ordem_de_servico", "ordem_servico", "os", "num_os", "no_os"])
        recurso = _pick(r, ["recurso", "equipe", "nome_da_equipe", "nome_equipe"])
        if not dt and not os_num:
            continue
        if not dt:
            continue
        datas_set.add(dt)
        parsed_items.append((dt, os_num, recurso, r))

    if not parsed_items:
        msg = "Nenhuma linha válida encontrada (verifique as colunas 'Data' e 'Ordem de Serviço')."
        _registrar_log(tabela, usuario_id, usuario_nome, filename, 0, 0, 0, None, action, "erro", msg)
        return {"success": False, "message": msg}

    datas_ordenadas = sorted(datas_set)
    datas_fmt = [d.strftime("%d/%m/%Y") for d in datas_ordenadas]
    agora = get_agora_brt()
    substituidas = 0
    preservadas = 0

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            # Se somente_novos, carrega OS existentes nas datas
            os_existentes = set()
            if action == "somente_novos":
                cur.execute(
                    f"SELECT data, ordem_servico FROM {tabela} WHERE data = ANY(%s);",
                    (datas_ordenadas,),
                )
                os_existentes = {(row[0], str(row[1] or "").strip()) for row in cur.fetchall()}

            if contrato_cod == "fiscalizacao":
                cur.execute("SELECT tipo_servico, valor_servico FROM brk_fisca_valores;")
                valores_map = {str(ts).strip().upper(): val for ts, val in cur.fetchall() if ts}
                records = []
                for dt, os_num, recurso, r in parsed_items:
                    if action == "somente_novos" and (dt, os_num) in os_existentes:
                        preservadas += 1
                        continue
                    hab = DatabaseService.normalizar_habilidade_trabalho(
                        _pick(r, ["habilidade_de_trabalho", "habilidade_trabalho", "habilidade", "servico"])
                    )
                    valido = bool(os_num)
                    val_explicit = DataParser.parse_decimal(_pick(r, ["valor_servico", "valor", "valor_unitario"]))
                    if valido:
                        tipo_srv = _pick(r, ["tipo_servico"]) or DatabaseService.classificar_tipo_servico_fiscalizacao(hab)
                        hab_limpa = DatabaseService.limpar_habilidade_fiscalizacao(hab).upper()
                        val_srv = val_explicit if (val_explicit is not None and val_explicit > 0) else valores_map.get(hab_limpa)
                    else:
                        tipo_srv = None
                        val_srv = None

                    records.append((
                        recurso,
                        dt,
                        DataParser.parse_bigint(_pick(r, ["cdc_matricula", "cdc", "matricula"])),
                        os_num,
                        DataParser.parse_timestamp(_pick(r, ["prazo_cliente", "prazo_do_cliente"]), ref_date=dt),
                        _pick(r, ["status_da_atividade", "status_atividade", "status"]),
                        _pick(r, ["nome"]),
                        _pick(r, ["endereco"]),
                        _pick(r, ["bairro"]),
                        _pick(r, ["cidade"]),
                        _pick(r, ["estado"]),
                        _pick(r, ["cep_codigo_postal", "cep"]),
                        _pick(r, ["telefone"]),
                        _pick(r, ["telefone_celular", "celular"]),
                        _pick(r, ["email", "e_mail"]),
                        _pick(r, ["intervalo_tempo"]),
                        _pick(r, ["janela_servico"]),
                        DataParser.parse_time(_pick(r, ["inicio"])),
                        DataParser.parse_time(_pick(r, ["fim"])),
                        _pick(r, ["inicio_fim"]),
                        DataParser.parse_timestamp(_pick(r, ["inicio_sla", "inicio_do_sla"]), ref_date=dt),
                        DataParser.parse_timestamp(_pick(r, ["fim_sla", "fim_do_sla"]), ref_date=dt),
                        DataParser.parse_interval(_pick(r, ["duracao"])),
                        DataParser.parse_interval(_pick(r, ["tempo_deslocamento", "tempo_de_deslocamento"])),
                        _pick(r, ["tipo_de_atividade", "tipo_atividade"]),
                        hab,
                        tipo_srv,
                        val_srv,
                        _pick(r, ["area_de_trabalho", "area_trabalho"]),
                        _pick(r, ["nome_da_equipe", "nome_equipe"]) or recurso,
                        valido,
                        agora,
                    ))

                if action != "somente_novos":
                    cur.execute("DELETE FROM brk_fiscalizacao WHERE data = ANY(%s);", (datas_ordenadas,))
                    substituidas = cur.rowcount or 0
                if records:
                    execute_values(
                        cur,
                        """
                        INSERT INTO brk_fiscalizacao (
                            recurso, data, cdc_matricula, ordem_servico, prazo_cliente, status_atividade,
                            nome, endereco, bairro, cidade, estado, cep_codigo_postal, telefone,
                            telefone_celular, email, intervalo_tempo, janela_servico, inicio, fim,
                            inicio_fim, inicio_sla, fim_sla, duracao, tempo_deslocamento,
                            tipo_atividade, habilidade_trabalho, tipo_servico, valor_servico,
                            area_trabalho, nome_equipe, valido, atualizado_em
                        ) VALUES %s
                        """,
                        records,
                        page_size=500,
                    )
                inseridos = len(records)

            elif contrato_cod == "hidrometro":
                cur.execute("SELECT tipo_servico, valor_servico FROM brk_hidro_valores;")
                valores_map = {str(ts).strip().upper(): val for ts, val in cur.fetchall() if ts}
                records = []
                for dt, os_num, recurso, r in parsed_items:
                    if action == "somente_novos" and (dt, os_num) in os_existentes:
                        preservadas += 1
                        continue
                    hab = DatabaseService.normalizar_habilidade_trabalho(
                        _pick(r, ["habilidade_de_trabalho", "habilidade_trabalho", "habilidade", "servico"])
                    )
                    valido = bool(os_num)
                    val_explicit = DataParser.parse_decimal(_pick(r, ["valor_servico", "valor", "valor_unitario"]))
                    if valido:
                        hab_limpa = DatabaseService.limpar_habilidade_fiscalizacao(hab).upper()
                        val_srv = val_explicit if (val_explicit is not None and val_explicit > 0) else valores_map.get(hab_limpa)
                    else:
                        val_srv = None

                    records.append((
                        recurso,
                        dt,
                        _pick(r, ["cdc_matricula", "cdc", "matricula"]),
                        os_num,
                        DataParser.parse_timestamp(_pick(r, ["prazo_cliente", "prazo_do_cliente"]), ref_date=dt),
                        _pick(r, ["status_da_atividade", "status_atividade", "status"]),
                        _pick(r, ["nome"]),
                        _pick(r, ["endereco"]),
                        _pick(r, ["bairro"]),
                        _pick(r, ["cidade"]),
                        _pick(r, ["estado"]),
                        _pick(r, ["cep_codigo_postal", "cep"]),
                        _pick(r, ["telefone"]),
                        _pick(r, ["telefone_celular", "celular"]),
                        _pick(r, ["email", "e_mail"]),
                        _pick(r, ["intervalo_tempo"]),
                        _pick(r, ["janela_servico"]),
                        DataParser.parse_timestamp(_pick(r, ["inicio"]), ref_date=dt),
                        DataParser.parse_timestamp(_pick(r, ["fim"]), ref_date=dt),
                        _pick(r, ["inicio_fim"]),
                        DataParser.parse_timestamp(_pick(r, ["inicio_sla", "inicio_do_sla"]), ref_date=dt),
                        DataParser.parse_timestamp(_pick(r, ["fim_sla", "fim_do_sla"]), ref_date=dt),
                        DataParser.parse_interval(_pick(r, ["duracao"])),
                        DataParser.parse_interval(_pick(r, ["tempo_deslocamento", "tempo_de_deslocamento"])),
                        _pick(r, ["tipo_de_atividade", "tipo_atividade"]),
                        hab,
                        _pick(r, ["area_de_trabalho", "area_trabalho"]),
                        _pick(r, ["nome_da_equipe", "nome_equipe"]) or recurso,
                        val_srv,
                        valido,
                        agora,
                    ))

                if action != "somente_novos":
                    cur.execute("DELETE FROM brk_hidrometro WHERE data = ANY(%s);", (datas_ordenadas,))
                    substituidas = cur.rowcount or 0
                if records:
                    execute_values(
                        cur,
                        """
                        INSERT INTO brk_hidrometro (
                            recurso, data, cdc_matricula, ordem_servico, prazo_cliente, status_atividade,
                            nome, endereco, bairro, cidade, estado, cep_codigo_postal, telefone,
                            telefone_celular, email, intervalo_tempo, janela_servico, inicio, fim,
                            inicio_fim, inicio_sla, fim_sla, duracao, tempo_deslocamento,
                            tipo_atividade, habilidade_trabalho, area_trabalho, nome_equipe,
                            valor_servico, valido, criado_em
                        ) VALUES %s
                        """,
                        records,
                        page_size=500,
                    )
                inseridos = len(records)

            elif contrato_cod == "pavimento_operacional":
                records = []
                for dt, os_num, recurso, r in parsed_items:
                    if action == "somente_novos" and (dt, os_num) in os_existentes:
                        preservadas += 1
                        continue
                    metr = DataParser.parse_decimal(_pick(r, ["metragem", "metragem_m2", "area", "m2"])) or Decimal("0")
                    val = DataParser.parse_decimal(_pick(r, ["valor", "valor_unitario", "valor_m2"])) or Decimal("0")
                    tot = DataParser.parse_decimal(_pick(r, ["total", "valor_total", "subtotal"]))
                    if tot is None:
                        tot = (metr * val).quantize(Decimal("0.01"))
                    records.append((
                        recurso,
                        dt,
                        _pick(r, ["cdc_matricula", "cdc", "matricula"]),
                        os_num,
                        DataParser.parse_timestamp(_pick(r, ["prazo_cliente", "prazo_do_cliente"]), ref_date=dt),
                        _pick(r, ["status_da_atividade", "status_atividade", "status"]),
                        _pick(r, ["habilidade_de_trabalho", "habilidade_trabalho", "habilidade", "servico"]),
                        metr,
                        val,
                        tot,
                        agora,
                    ))

                if action != "somente_novos":
                    cur.execute("DELETE FROM brk_pav_opera WHERE data = ANY(%s);", (datas_ordenadas,))
                    substituidas = cur.rowcount or 0
                if records:
                    execute_values(
                        cur,
                        """
                        INSERT INTO brk_pav_opera (
                            recurso, data, cdc_matricula, ordem_servico, prazo_cliente,
                            status_atividade, habilidade_trabalho, metragem, valor, total, atualizado_em
                        ) VALUES %s
                        """,
                        records,
                        page_size=500,
                    )
                inseridos = len(records)
            else:
                raise ValueError(f"Contrato não suportado: {contrato_cod}")

    msg = f"{inseridos} registro(s) importado(s) em {meta['nome']}"
    if datas_fmt:
        preview_datas = ", ".join(datas_fmt[:5]) + (f" (+{len(datas_fmt) - 5})" if len(datas_fmt) > 5 else "")
        msg += f" | Datas: {preview_datas}"
    if substituidas > 0:
        msg += f" | {substituidas} substituído(s)"
    if preservadas > 0:
        msg += f" | {preservadas} existente(s) preservado(s)"

    _registrar_log(
        tabela,
        usuario_id,
        usuario_nome,
        filename,
        inseridos,
        substituidas,
        preservadas,
        datas_ordenadas[0] if datas_ordenadas else None,
        action,
        "sucesso",
        msg,
    )
    return {
        "success": True,
        "total_lines": inseridos,
        "rows_replaced": substituidas,
        "rows_preserved": preservadas,
        "unique_dates": datas_fmt,
        "message": msg,
    }


def exportar_aba_auditoria_xlsx(
    contrato_cod: str,
    tipo_export: str = "periodo",
    data_inicio: Optional[date] = None,
    data_fim: Optional[date] = None,
    agrupamento: str = "dia",
    equipe: str = "",
    status_filtro: str = "todos",
    busca: str = "",
    incluir_vistorias: Optional[bool] = None,
) -> Tuple[bytes, str]:
    """
    Exporta em Excel (.xlsx) APENAS a tabela da aba selecionada:
    - 'periodo': Por Período (Dia / Semana / Ciclo)
    - 'equipes': Por Equipe
    - 'bm': Resumo BM por Serviço
    - 'os': Ordens de Serviço filtradas (todas, até 50.000)
    """
    tipo_norm = (tipo_export or "periodo").strip().lower()
    hoje_slug = get_agora_brt().strftime("%Y%m%d_%H%M")

    wb = openpyxl.Workbook()
    ws = wb.active
    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    bold_font = Font(bold=True, size=10)

    def _finish(has_total_row: bool, filename: str) -> Tuple[bytes, str]:
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
        if has_total_row and ws.max_row >= 2:
            for cell in ws[ws.max_row]:
                cell.fill = total_fill
                cell.font = bold_font
        for col in ws.columns:
            max_len = 12
            col_letter = col[0].column_letter
            for cell in col[:300]:
                val = str(cell.value or "")
                if len(val) > max_len:
                    max_len = min(len(val), 48)
            ws.column_dimensions[col_letter].width = max_len + 3
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue(), filename

    if tipo_norm == "os":
        csv_bytes, _ = exportar_csv_auditoria_contrato(
            contrato=contrato_cod,
            tipo_export="os",
            data_inicio=data_inicio,
            data_fim=data_fim,
            agrupamento=agrupamento,
            equipe=equipe,
            status_filtro=status_filtro,
            busca=busca,
            incluir_vistorias=incluir_vistorias,
        )
        ws.title = "Ordens de Serviço"
        reader = csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig")), delimiter=";")
        for idx, row in enumerate(reader):
            if idx == 0:
                ws.append(row)
            else:
                parsed_row: List[Any] = []
                for c_idx, val in enumerate(row):
                    if c_idx >= 11 and val:
                        try:
                            parsed_row.append(float(val.replace(",", ".")))
                            continue
                        except Exception:
                            pass
                    parsed_row.append(val)
                ws.append(parsed_row)
        return _finish(False, f"os_{contrato_cod}_{hoje_slug}.xlsx")

    dados = obter_auditoria_contrato(
        contrato=contrato_cod,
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
    r = dados["resumo"]
    tem_metr = bool(dados["contrato"].get("tem_metragem"))

    if tipo_norm == "bm":
        ws.title = "Resumo BM"
        headers = ["Serviço / Habilidade", "Total OS", "Concluídas", "Valor Unit. (R$)"]
        if tem_metr:
            headers.append("Metragem (m²)")
        headers.extend(["% BM", "Subtotal BM (R$)"])
        ws.append(headers)
        for item in dados["bm_servicos"]:
            row = [item["servico"], item["total_os"], item["concluidas"], round(item["valor_unitario"], 2)]
            if tem_metr:
                row.append(round(item["metragem_bm"], 2))
            row.extend([item["pct_bm"], round(item["valor_bm"], 2)])
            ws.append(row)
        tot = ["TOTAL CONSOLIDADO", r["total_os"], r["concluidas"], ""]
        if tem_metr:
            tot.append(round(r["metragem_concluida"], 2))
        tot.extend([100.0, round(r["valor_bm_concluido"], 2)])
        ws.append(tot)
        return _finish(True, f"resumo_bm_{contrato_cod}_{hoje_slug}.xlsx")

    if tipo_norm == "equipes":
        ws.title = "Por Equipe"
        headers = ["Equipe", "Dias Ativos", "Total OS", "Concluídas", "Não Concl.", "Média/Dia", "Taxa (%)"]
        if tem_metr:
            headers.append("Metragem (m²)")
        headers.append("BM Concluído (R$)")
        ws.append(headers)
        for item in dados["por_equipe"]:
            row = [
                item["equipe"], item["dias_ativos"], item["total_os"], item["concluidas"],
                item["nao_concluidas"] + item["outras"], item["media_dia"], item["taxa_conclusao"],
            ]
            if tem_metr:
                row.append(round(item["metragem_bm"], 2))
            row.append(round(item["valor_bm"], 2))
            ws.append(row)
        tot = ["TOTAL", r["dias_ativos"], r["total_os"], r["concluidas"], r["nao_concluidas"] + r["outras"], "", r["taxa_conclusao"]]
        if tem_metr:
            tot.append(round(r["metragem_concluida"], 2))
        tot.append(round(r["valor_bm_concluido"], 2))
        ws.append(tot)
        return _finish(True, f"por_equipe_{contrato_cod}_{hoje_slug}.xlsx")

    # Default: periodo
    ws.title = "Por Período"
    headers = ["Período", "Equipes", "Total OS", "Concluídas", "Não Concl.", "Outras", "Taxa (%)"]
    if tem_metr:
        headers.append("Metragem (m²)")
    headers.append("BM Concluído (R$)")
    ws.append(headers)
    for item in dados["por_periodo"]:
        row = [
            item["label"], item["equipes_ativas"], item["total_os"], item["concluidas"],
            item["nao_concluidas"], item["outras"], item["taxa_conclusao"],
        ]
        if tem_metr:
            row.append(round(item["metragem_bm"], 2))
        row.append(round(item["valor_bm"], 2))
        ws.append(row)
    tot = ["TOTAL", r["equipes_ativas"], r["total_os"], r["concluidas"], r["nao_concluidas"], r["outras"], r["taxa_conclusao"]]
    if tem_metr:
        tot.append(round(r["metragem_concluida"], 2))
    tot.append(round(r["valor_bm_concluido"], 2))
    ws.append(tot)
    return _finish(True, f"por_periodo_{agrupamento}_{contrato_cod}_{hoje_slug}.xlsx")
