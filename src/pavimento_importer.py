import io
import logging
import os
import re
import unicodedata
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd
from psycopg2.extras import RealDictCursor, execute_values

from src.config import get_agora_brt
from src.database import DatabaseService, get_db_connection

logger = logging.getLogger(__name__)

TARGET_TABLE = "brk_pav_comer"
_TABELA_LOG_GARANTIDA = False

MONTH_NAMES_PT = {
    1: "Janeiro", 2: "Fevereiro", 3: "Março", 4: "Abril",
    5: "Maio", 6: "Junho", 7: "Julho", 8: "Agosto",
    9: "Setembro", 10: "Outubro", 11: "Novembro", 12: "Dezembro",
}

MONTH_SHORT_PT = {
    1: "Jan", 2: "Fev", 3: "Mar", 4: "Abr",
    5: "Mai", 6: "Jun", 7: "Jul", 8: "Ago",
    9: "Set", 10: "Out", 11: "Nov", 12: "Dez",
}

_SLASH_DATE_RE = re.compile(
    r"^\s*(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{2,4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?\s*$"
)

SYNONYMS = {
    "data": [
        "data", "data_da_atividade", "data_atividade", "data_de_execucao",
        "data_execucao", "data_de_atendimento", "data_atendimento",
        "dt_execucao", "dt_atendimento", "dt_atividade", "data_do_servico",
        "data_servico", "dt_servico", "data_exec", "data_ref", "data_referencia",
        "dia",
    ],
    "ordem_servico": ["ordem_de_servico", "os", "ordem", "ordem_servico", "no_os", "num_os"],
    "recurso": ["recurso", "nome_da_equipe", "nome_equipe", "equipe"],
    "status_atividade": ["status_da_atividade", "status", "status_atividade"],
    "cdc_matricula": ["cdc", "matricula", "conta", "cdc_matricula", "cdc_ou_matricula"],
    "prazo_cliente": ["prazo_do_cliente", "prazo", "prazo_cliente"],
    "inicio_fim": ["inicio_fim", "inicio___fim", "horario"],
    "habilidade_trabalho": ["habilidade_de_trabalho", "habilidade", "habilidade_trabalho", "servico", "tipo_servico"],
    "metragem": ["metragem", "metragem_m2", "area", "area_m2", "m2"],
    "valor": ["valor", "valor_unitario", "valor_unit", "valor_m2", "preco_unitario"],
    "observacao": ["observacao", "observacoes", "obs"],
}

REQUIRED_COLUMNS = ["ordem_servico", "data", "recurso"]

COLUMN_DISPLAY_NAMES = {
    "ordem_servico": "Ordem de Serviço (OS)",
    "data": "Data",
    "recurso": "Recurso / Nome da Equipe",
    "cdc_matricula": "CDC/Matrícula",
    "status_atividade": "Status da Atividade",
    "habilidade_trabalho": "Habilidade de Trabalho",
    "metragem": "Metragem",
    "valor": "Valor",
}


def format_date_br_extenso(d: date) -> str:
    """Formata uma data como '03/11/2026 (03 de Novembro de 2026)' para eliminar ambiguidade."""
    if not isinstance(d, date):
        return str(d)
    mes_nome = MONTH_NAMES_PT.get(d.month, "")
    return f"{d.strftime('%d/%m/%Y')} ({d.day:02d} de {mes_nome} de {d.year})"


def can_swap_day_month(d: date) -> bool:
    """Retorna True se a data é ambígua (dia <= 12, mês <= 12 e dia != mês)."""
    return isinstance(d, date) and 1 <= d.day <= 12 and 1 <= d.month <= 12 and d.day != d.month


def swap_day_month(d: date) -> date:
    """Inverte dia e mês quando ambos são <= 12 (ex: 2026-03-11 <-> 2026-11-03)."""
    if isinstance(d, date) and 1 <= d.day <= 12 and 1 <= d.month <= 12:
        return date(d.year, d.day, d.month)
    return d


def normalize_column_name(name: str) -> str:
    """Normaliza o nome da coluna para padrão snake_case sem acentos."""
    name = str(name).strip().lower()
    name = unicodedata.normalize("NFKD", name).encode("ASCII", "ignore").decode("utf-8")
    name = re.sub(r"[^a-z0-9_]+", "_", name)
    name = re.sub(r"_+", "_", name).strip("_")
    return name


def garantir_tabela_log_importacoes():
    """Garante existência da tabela de histórico de importações de pavimento."""
    global _TABELA_LOG_GARANTIDA
    if _TABELA_LOG_GARANTIDA:
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS rpa_pav_importacoes_log (
                    id SERIAL PRIMARY KEY,
                    usuario_id INT,
                    usuario_nome VARCHAR(100),
                    tabela_destino VARCHAR(100) NOT NULL DEFAULT 'brk_pav_comer',
                    nome_arquivo VARCHAR(255) NOT NULL,
                    total_linhas INT DEFAULT 0,
                    linhas_substituidas INT DEFAULT 0,
                    linhas_preservadas INT DEFAULT 0,
                    data_referencia DATE,
                    acao VARCHAR(40) DEFAULT 'substituir_data',
                    status VARCHAR(30) DEFAULT 'sucesso',
                    mensagem TEXT,
                    criado_em TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_rpa_pav_imp_log_criado ON rpa_pav_importacoes_log(criado_em DESC);"
            )
    _TABELA_LOG_GARANTIDA = True


def _registrar_log_importacao(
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
                        TARGET_TABLE,
                        nome_arquivo,
                        int(total_linhas),
                        int(linhas_substituidas),
                        int(linhas_preservadas),
                        data_referencia,
                        acao,
                        status,
                        mensagem,
                        get_agora_brt(),
                    ),
                )
    except Exception as e:
        logger.warning(f"Falha ao gravar log de importação de pavimento: {e}")


def listar_historico_importacoes(limite: int = 20) -> List[Dict[str, Any]]:
    """Lista últimas importações manuais realizadas em brk_pav_comer."""
    garantir_tabela_log_importacoes()
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    id, usuario_id, COALESCE(usuario_nome, 'Sistema') as usuario_nome,
                    tabela_destino, nome_arquivo, total_linhas,
                    linhas_substituidas, linhas_preservadas,
                    to_char(data_referencia, 'DD/MM/YYYY') as data_referencia_fmt,
                    acao, status, mensagem,
                    to_char(criado_em, 'DD/MM/YYYY HH24:MI') as criado_em_fmt
                FROM rpa_pav_importacoes_log
                ORDER BY criado_em DESC, id DESC
                LIMIT %s;
                """,
                (int(limite),),
            )
            return [dict(r) for r in cur.fetchall()]


def get_table_column_types(table_name: str = TARGET_TABLE) -> Dict[str, str]:
    """Retorna {coluna: data_type} da tabela no PostgreSQL ignorando colunas GENERATED."""
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT column_name, data_type, is_generated
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s;
                """,
                (table_name,),
            )
            rows = cur.fetchall()
    return {r["column_name"]: r["data_type"] for r in rows if r.get("is_generated") != "ALWAYS"}


def parse_date_value(val: Any, date_format: str = "dmy") -> Optional[date]:
    """Converte múltiplos formatos de data (DD/MM/AA, MM/DD/AA, ISO, serial Excel) para date."""
    if pd.isnull(val) or val == "" or str(val).strip().lower() in ("nan", "none", "null", "nat"):
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return swap_day_month(val) if date_format == "swap" else val
    if isinstance(val, datetime):
        d = val.date()
        return swap_day_month(d) if date_format == "swap" else d

    # Número serial de data do Excel
    try:
        num = float(val)
        if 25000 <= num <= 90000:
            d = pd.to_datetime(num, unit="D", origin="1899-12-30").date()
            return swap_day_month(d) if date_format == "swap" else d
    except (ValueError, TypeError):
        pass

    val_str = str(val).strip()

    dmy_formats = [
        "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y",
        "%d/%m/%Y %H:%M:%S", "%d/%m/%y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%y %H:%M",
    ]
    mdy_formats = [
        "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y",
        "%m/%d/%Y %H:%M:%S", "%m/%d/%y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%y %H:%M",
    ]
    iso_formats = [
        "%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    ]

    if date_format in ("mdy", "swap"):
        known_formats = iso_formats + mdy_formats + dmy_formats
        dayfirst_flag = False
    else:
        known_formats = dmy_formats + iso_formats + mdy_formats
        dayfirst_flag = True

    for fmt in known_formats:
        try:
            d = datetime.strptime(val_str, fmt).date()
            if date_format == "swap" and fmt in iso_formats:
                d = swap_day_month(d)
            return d
        except ValueError:
            pass

    try:
        dt = pd.to_datetime(val_str, format="mixed", errors="coerce", dayfirst=dayfirst_flag)
        if pd.notnull(dt):
            d = dt.date()
            return swap_day_month(d) if date_format == "swap" else d
    except Exception:
        pass

    return None


def parse_timestamp_value(val: Any, date_format: str = "dmy", ref_date: Optional[date] = None) -> Optional[datetime]:
    """Converte valores para timestamp (datetime) com alta compatibilidade."""
    if pd.isnull(val) or val == "" or str(val).strip().lower() in ("nan", "none", "null", "nat"):
        return None
    if isinstance(val, datetime):
        if date_format == "swap" and 1 <= val.day <= 12 and 1 <= val.month <= 12 and val.day != val.month:
            return val.replace(month=val.day, day=val.month)
        return val
    val_str = str(val).strip()

    for tfmt in ("%H:%M:%S", "%H:%M"):
        try:
            t_obj = datetime.strptime(val_str, tfmt).time()
            base_d = ref_date if isinstance(ref_date, date) else get_agora_brt().date()
            return datetime.combine(base_d, t_obj)
        except ValueError:
            pass

    has_4digit_year = bool(re.match(r"^\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{4}\b", val_str))
    dmy_formats = ["%d/%m/%Y %H:%M:%S", "%d/%m/%y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%y %H:%M"]
    mdy_formats = ["%m/%d/%Y %H:%M:%S", "%m/%d/%y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%y %H:%M"]
    iso_formats = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"]

    if date_format in ("mdy", "swap") and not has_4digit_year:
        known_formats = iso_formats + mdy_formats + dmy_formats
        dayfirst_flag = False
    else:
        known_formats = dmy_formats + iso_formats + mdy_formats
        dayfirst_flag = True

    for fmt in known_formats:
        try:
            return datetime.strptime(val_str, fmt)
        except ValueError:
            pass

    try:
        dt = pd.to_datetime(val_str, format="mixed", errors="coerce", dayfirst=dayfirst_flag)
        if pd.notnull(dt):
            return dt.to_pydatetime()
    except Exception:
        pass
    return None


def parse_time_value(val: Any) -> Optional[time]:
    if pd.isnull(val) or val == "" or str(val).strip().lower() in ("nan", "none", "null", "nat"):
        return None
    if isinstance(val, time):
        return val
    if isinstance(val, datetime):
        return val.time()
    val_str = str(val).strip()
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(val_str, fmt).time()
        except ValueError:
            pass
    return None


def parse_numeric_value(val: Any) -> Optional[float]:
    if pd.isnull(val) or val == "" or str(val).strip().lower() in ("nan", "none", "null"):
        return None
    try:
        s = str(val).strip().replace("R$", "").replace("m²", "").replace("m2", "").strip()
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".")
        elif "," in s:
            s = s.replace(",", ".")
        return float(s)
    except Exception:
        return None


def parse_int_value(val: Any) -> Optional[int]:
    if pd.isnull(val) or val == "" or str(val).strip().lower() in ("nan", "none", "null"):
        return None
    try:
        return int(float(str(val).strip().replace(",", ".")))
    except Exception:
        return None


def parse_str_value(val: Any) -> Optional[str]:
    if pd.isnull(val) or val == "" or str(val).strip().lower() in ("nan", "none", "null"):
        return None
    s = str(val).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s


def _extract_filename_date_clue(filename: str) -> Optional[date]:
    if not filename:
        return None
    base = os.path.splitext(os.path.basename(filename))[0].lower()
    m = re.search(r"(?<!\d)(\d{2})[_\-\.](\d{2})[_\-\.](20\d{2}|\d{2})(?!\d)", base)
    if m:
        d_p, m_p, y_p = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y_p < 100:
            y_p += 2000
        if 1 <= d_p <= 31 and 1 <= m_p <= 12:
            try:
                return date(y_p, m_p, d_p)
            except ValueError:
                pass
    return None


def detect_dataframe_date_position(df: pd.DataFrame, date_col: str = "data", filename: str = "") -> Dict[str, Any]:
    """Verificador inteligente de posição de data (DD/MM vs MM/DD), padrão Atlas."""
    dmy_main = 0
    mdy_main = 0
    ambiguous_raw_count = 0
    main_pairs = []
    unambiguous_months: Counter = Counter()

    if date_col in df.columns:
        for val in df[date_col].dropna():
            if isinstance(val, (datetime, date)):
                d_obj = val.date() if isinstance(val, datetime) else val
                if d_obj.day > 12:
                    unambiguous_months[(d_obj.year, d_obj.month)] += 1
                elif can_swap_day_month(d_obj):
                    ambiguous_raw_count += 1
                continue
            s = str(val).strip()
            m = _SLASH_DATE_RE.match(s)
            if m:
                p1, p2, p3 = int(m.group(1)), int(m.group(2)), int(m.group(3))
                yr = p3 + 2000 if p3 < 100 else p3
                if p1 > 12 and 1 <= p2 <= 12:
                    dmy_main += 1
                    unambiguous_months[(yr, p2)] += 1
                elif p2 > 12 and 1 <= p1 <= 12:
                    mdy_main += 1
                    unambiguous_months[(yr, p1)] += 1
                elif 1 <= p1 <= 12 and 1 <= p2 <= 12:
                    if p1 != p2:
                        ambiguous_raw_count += 1
                    main_pairs.append((p1, p2, yr))

    aux_dmy = 0
    aux_mdy = 0
    aux_cols = [
        c for c in df.columns
        if c != date_col and any(k in c for k in ("sla", "data", "dt_")) and "prazo" not in c
    ]
    for col in aux_cols:
        is_start_col = "inicio" in col
        for val in df[col].dropna().head(300):
            if isinstance(val, (datetime, date)):
                d_obj = val.date() if isinstance(val, datetime) else val
                if is_start_col and d_obj.day > 12:
                    unambiguous_months[(d_obj.year, d_obj.month)] += 1
                continue
            s = str(val).strip()
            m = _SLASH_DATE_RE.match(s)
            if m:
                p1, p2, p3 = int(m.group(1)), int(m.group(2)), int(m.group(3))
                yr = p3 + 2000 if p3 < 100 else p3
                if p1 > 12 and 1 <= p2 <= 12:
                    aux_dmy += 1
                    if is_start_col:
                        unambiguous_months[(yr, p2)] += 1
                elif p2 > 12 and 1 <= p1 <= 12:
                    aux_mdy += 1
                    if is_start_col:
                        unambiguous_months[(yr, p1)] += 1

    if aux_dmy == 0 and aux_mdy == 0 and "fim_sla" in df.columns and "prazo_cliente" in df.columns:
        for fs, pc in zip(df["fim_sla"].head(100), df["prazo_cliente"].head(100)):
            if pd.isnull(fs) or pd.isnull(pc):
                continue
            m_fs = _SLASH_DATE_RE.match(str(fs).strip())
            m_pc = _SLASH_DATE_RE.match(str(pc).strip())
            if m_fs and m_pc:
                f1, f2 = int(m_fs.group(1)), int(m_fs.group(2))
                c1, c2 = int(m_pc.group(1)), int(m_pc.group(2))
                if f1 != f2:
                    if f1 == c2 and f2 == c1:
                        aux_mdy += 1
                    elif f1 == c1 and f2 == c2:
                        aux_dmy += 1

    detected_format = "dmy"
    reason = "Padrão brasileiro DD/MM/AAAA confirmado."
    auto_corrected = False

    if mdy_main > dmy_main:
        detected_format = "mdy"
        auto_corrected = True
        reason = "Detectado formato MM/DD/AAAA (mês na 1ª posição) na coluna Data; convertido automaticamente para DD/MM/AAAA."
    elif dmy_main > 0:
        detected_format = "dmy"
        reason = "Padrão brasileiro DD/MM/AAAA confirmado por datas com dia > 12 no arquivo."
    elif aux_mdy > aux_dmy:
        detected_format = "mdy"
        auto_corrected = True
        reason = "Detectado formato MM/DD/AAAA pelas colunas de SLA/Prazo do arquivo; convertido automaticamente para DD/MM/AAAA."
    elif main_pairs:
        unique_p1 = set(p[0] for p in main_pairs)
        unique_p2 = set(p[1] for p in main_pairs)
        if len(unique_p1) == 1 and len(unique_p2) >= 2:
            detected_format = "mdy"
            auto_corrected = True
            reason = "Detectado mês fixo na 1ª posição (MM/DD/AAAA) na sequência de datas; convertido para DD/MM/AAAA."

    dominant_ym = unambiguous_months.most_common(1)[0][0] if unambiguous_months else None
    filename_date = _extract_filename_date_clue(filename)

    return {
        "detected_format": detected_format,
        "auto_corrected": auto_corrected,
        "has_ambiguous": ambiguous_raw_count > 0,
        "dominant_ym": dominant_ym,
        "filename_date": filename_date,
        "aux_dmy": aux_dmy,
        "aux_mdy": aux_mdy,
        "dmy_main": dmy_main,
        "mdy_main": mdy_main,
        "reason": reason,
    }


def verify_and_parse_date_column(
    df: pd.DataFrame,
    date_col: str = "data",
    filename: str = "",
    date_format: str = "auto",
) -> Tuple[pd.Series, Dict[str, Any]]:
    """Executa o Verificador de Posição de Data sobre a coluna principal."""
    info = detect_dataframe_date_position(df, date_col=date_col, filename=filename)
    if date_col not in df.columns:
        return pd.Series(dtype=object), info

    if date_format in ("dmy", "mdy", "swap"):
        effective_fmt = date_format
        series = df[date_col].apply(lambda v: parse_date_value(v, date_format=effective_fmt))
        if date_format == "dmy":
            info["reason"] = "Modo fixado pelo usuário: Dia/Mês/Ano (DD/MM/AAAA)."
        elif date_format == "mdy":
            info["reason"] = "Modo fixado pelo usuário: Mês/Dia/Ano (MM/DD/AAAA)."
            info["auto_corrected"] = True
        elif date_format == "swap":
            info["reason"] = "Modo fixado pelo usuário: Inversão Dia ↔ Mês aplicada."
            info["auto_corrected"] = True
        info["applied_format"] = effective_fmt
        return series, info

    effective_fmt = info["detected_format"]
    series = df[date_col].apply(lambda v: parse_date_value(v, date_format=effective_fmt))

    valid_dates = [d for d in series if isinstance(d, date)]
    if valid_dates:
        dominant_ym = info.get("dominant_ym")
        filename_date = info.get("filename_date")
        today = get_agora_brt().date()

        swapped_count = 0
        new_values = []
        raw_values = list(df[date_col])
        string_dmy_confirmed = (info["dmy_main"] > info["mdy_main"]) or (info["aux_dmy"] > info["aux_mdy"])
        string_mdy_confirmed = (info["mdy_main"] > info["dmy_main"]) or (info["aux_mdy"] > info["aux_dmy"])

        for idx, d in enumerate(series):
            if not isinstance(d, date) or not can_swap_day_month(d):
                new_values.append(d)
                continue

            raw_val = raw_values[idx] if idx < len(raw_values) else None
            is_excel_date_obj = isinstance(raw_val, (datetime, date))
            d_swap = swap_day_month(d)
            should_swap = False

            if not is_excel_date_obj and (string_dmy_confirmed or string_mdy_confirmed):
                should_swap = False
            elif is_excel_date_obj and dominant_ym:
                dom_y, dom_m = dominant_ym
                if (d.year, d.month) != (dom_y, dom_m) and (d_swap.year, d_swap.month) == (dom_y, dom_m):
                    should_swap = True
                    info["reason"] = (
                        f"Inversão Dia/Mês do Excel corrigida automaticamente ({d.strftime('%d/%m/%Y')} → {d_swap.strftime('%d/%m/%Y')}) "
                        f"com base no mês operacional ({MONTH_SHORT_PT.get(dom_m, dom_m)}/{dom_y})."
                    )
            elif filename_date:
                if d == filename_date:
                    should_swap = False
                elif d_swap == filename_date:
                    should_swap = True
                    info["reason"] = (
                        f"Inversão de data corrigida automaticamente ({d.strftime('%d/%m/%Y')} → {d_swap.strftime('%d/%m/%Y')}) conforme nome do arquivo."
                    )
            elif not string_dmy_confirmed and not string_mdy_confirmed:
                dist_normal = abs((today - d).days)
                dist_swap = abs((today - d_swap).days)
                if (d > today + timedelta(days=7) and d_swap <= today) or (dist_normal > 45 and dist_swap <= 31):
                    should_swap = True
                    info["reason"] = (
                        f"Inversão Dia/Mês detectada e corrigida ({d.strftime('%d/%m/%Y')} → {d_swap.strftime('%d/%m/%Y')}: "
                        f"{d_swap.day:02d} de {MONTH_NAMES_PT.get(d_swap.month)})."
                    )

            if should_swap:
                new_values.append(d_swap)
                swapped_count += 1
            else:
                new_values.append(d)

        if swapped_count > 0:
            series = pd.Series(new_values, index=series.index)
            info["auto_corrected"] = True
            info["applied_format"] = "auto_swap"
        else:
            info["applied_format"] = effective_fmt
    else:
        info["applied_format"] = effective_fmt

    return series, info


def read_uploaded_bytes(content: bytes, filename: str) -> pd.DataFrame:
    """Lê bytes de arquivo CSV/TSV ou Excel (.xlsx/.xls) com detecção automática resiliente (padrão Atlas)."""
    ext = os.path.splitext(filename or "")[1].lower()
    df = None

    if ext in (".xlsx", ".xls"):
        try:
            df = pd.read_excel(io.BytesIO(content))
        except Exception:
            df = None

    if df is None:
        encodings = ["utf-8-sig", "utf-8", "latin-1", "cp1252"]
        separators = ["\t", ";", ",", "|"]
        max_cols = 0
        best_enc = None
        best_sep = None

        for enc in encodings:
            for sep in separators:
                try:
                    sample = pd.read_csv(io.BytesIO(content), sep=sep, encoding=enc, nrows=5)
                    cols_count = len(sample.columns)
                    if cols_count > max_cols:
                        max_cols = cols_count
                        best_enc = enc
                        best_sep = sep
                except Exception:
                    continue
            if max_cols > 1 and best_enc in ("utf-8-sig", "utf-8"):
                break

        if best_enc and best_sep and max_cols > 1:
            try:
                df = pd.read_csv(io.BytesIO(content), sep=best_sep, encoding=best_enc)
            except Exception:
                pass

        if df is None:
            for enc in encodings:
                try:
                    df = pd.read_csv(io.BytesIO(content), sep=None, engine="python", encoding=enc)
                    break
                except Exception:
                    continue

    if df is None:
        try:
            df = pd.read_excel(io.BytesIO(content))
        except Exception:
            pass

    if df is None:
        raise ValueError("Não foi possível ler o arquivo. Verifique a codificação e o formato (CSV ou Excel).")
    return df


def map_dataframe_columns(df: pd.DataFrame, db_cols: Set[str]) -> pd.DataFrame:
    """Normaliza e mapeia sinônimos das colunas para o schema de brk_pav_comer."""
    df.columns = [normalize_column_name(c) for c in df.columns]
    # Remove colunas duplicadas preservando a primeira ocorrência não vazia
    if df.columns.duplicated().any():
        df = df.loc[:, ~df.columns.duplicated()].copy()

    renames = {}
    used_targets = set(c for c in df.columns if c in db_cols)

    for col in df.columns:
        if col in db_cols:
            continue
        found = False
        for target_db_col, aliases in SYNONYMS.items():
            if target_db_col in db_cols and target_db_col not in used_targets and col in aliases:
                renames[col] = target_db_col
                used_targets.add(target_db_col)
                found = True
                break
        if found:
            continue

        stripped = re.sub(r"_(de|da|do|dos|das)_", "_", col)
        if stripped in db_cols and stripped not in used_targets:
            renames[col] = stripped
            used_targets.add(stripped)
            continue

        col_clean = col.replace("_", "")
        for target_db_col in db_cols:
            if target_db_col not in used_targets and col_clean == target_db_col.replace("_", ""):
                renames[col] = target_db_col
                used_targets.add(target_db_col)
                break

    if renames:
        df = df.rename(columns=renames)
    return df


def validate_file_columns(present_cols: Set[str], db_cols: Set[str]) -> Tuple[bool, str]:
    """Valida se o arquivo possui as colunas obrigatórias da Base Pav. Comercial."""
    missing = [c for c in REQUIRED_COLUMNS if c not in present_cols]
    if missing:
        missing_labels = [COLUMN_DISPLAY_NAMES.get(c, c) for c in missing]
        return False, (
            "O arquivo enviado não possui o padrão de colunas esperado para a Base Pav. Comercial (brk_pav_comer). "
            f"Colunas obrigatórias ausentes: {', '.join(missing_labels)}. Verifique se selecionou o arquivo correto."
        )
    matched = [c for c in present_cols if c in db_cols and c != "id"]
    if len(matched) < 2:
        return False, "Nenhuma estrutura compatível com brk_pav_comer foi reconhecida no arquivo."
    return True, ""


def inspect_file_dates(content: bytes, filename: str, date_format: str = "auto") -> Dict[str, Any]:
    """Inspeciona arquivo antes da importação definitiva para o Verificador de Posição de Data."""
    try:
        df = read_uploaded_bytes(content, filename)
        if df.empty:
            return {"filename": filename, "valid": False, "error": "O arquivo está vazio.", "total_lines": 0, "dates": []}

        col_types = get_table_column_types(TARGET_TABLE)
        db_cols = set(col_types.keys()) if col_types else (set(REQUIRED_COLUMNS) | {"data", "habilidade_trabalho", "metragem"})
        df = map_dataframe_columns(df, db_cols)

        is_valid, validation_msg = validate_file_columns(set(df.columns), db_cols)
        if not is_valid:
            return {"filename": filename, "valid": False, "error": validation_msg, "total_lines": 0, "dates": []}

        sample_raw = []
        if "data" in df.columns:
            for v in df["data"].dropna().head(20):
                s = v.strftime("%d/%m/%Y") if isinstance(v, (datetime, date)) else str(v).strip()
                if s and s not in sample_raw:
                    sample_raw.append(s)
                if len(sample_raw) >= 3:
                    break

        series, info = verify_and_parse_date_column(df, date_col="data", filename=filename, date_format=date_format)

        # Filtra linhas operacionais válidas (com Ordem de Serviço preenchida, descartando ATIVIDADES GERAL / totais)
        if "ordem_servico" in df.columns:
            os_series = df["ordem_servico"].apply(parse_str_value)
            valid_mask = os_series.notnull() & (os_series.astype(str).str.strip() != "")
        else:
            valid_mask = pd.Series([True] * len(df))

        total_lines = int(valid_mask.sum())
        date_counts = Counter(d for d in series[valid_mask] if isinstance(d, date))
        dates_list = []
        has_ambiguous_date = False

        for d, count in sorted(date_counts.items()):
            amb = can_swap_day_month(d)
            if amb:
                has_ambiguous_date = True
            d_swap = swap_day_month(d) if amb else None
            dates_list.append({
                "iso": d.isoformat(),
                "br": d.strftime("%d/%m/%Y"),
                "extenso": f"{d.day:02d} de {MONTH_NAMES_PT.get(d.month, '')} de {d.year}",
                "full_label": format_date_br_extenso(d),
                "count": count,
                "ambiguous": amb,
                "swapped_br": d_swap.strftime("%d/%m/%Y") if d_swap else None,
                "swapped_extenso": (
                    f"{d_swap.day:02d} de {MONTH_NAMES_PT.get(d_swap.month, '')} de {d_swap.year}"
                    if d_swap else None
                ),
            })

        return {
            "filename": filename,
            "valid": True,
            "total_lines": total_lines,
            "detected_format": info.get("detected_format", "dmy"),
            "applied_format": info.get("applied_format", "dmy"),
            "auto_corrected": bool(info.get("auto_corrected")),
            "has_ambiguous": has_ambiguous_date or bool(info.get("has_ambiguous")),
            "reason": info.get("reason", ""),
            "sample_raw": sample_raw,
            "dates": dates_list,
        }
    except Exception as e:
        return {
            "filename": filename,
            "valid": False,
            "error": str(e),
            "total_lines": 0,
            "dates": [],
        }


def import_pavimento_file(
    content: bytes,
    filename: str,
    usuario_id: Optional[int],
    usuario_nome: str,
    action: str = "substituir_data",
    date_format: str = "auto",
) -> Dict[str, Any]:
    """
    Importa um arquivo CSV/Excel para brk_pav_comer seguindo o esquema do Projeto Atlas:
    - Leitura resiliente CSV/Excel + mapeamento de sinônimos + validação estrita de colunas
    - Verificador de Posição de Data (auto / dmy / mdy / swap)
    - Preenchimento automático de valor unitário via DatabaseService.obter_valor_pavimento quando ausente
    - Modo 'substituir_data' preserva registros com validado = TRUE e reaplica rpa_pav_revisoes
    - Log de auditoria em rpa_pav_importacoes_log
    """
    action_norm = action if action in ("substituir_data", "append") else "substituir_data"
    fmt_norm = date_format if date_format in ("auto", "dmy", "mdy", "swap") else "auto"

    try:
        DatabaseService.garantir_tabela_revisoes_pavimento()
        garantir_tabela_log_importacoes()

        df = read_uploaded_bytes(content, filename)
        if df.empty:
            msg = "O arquivo enviado está vazio."
            _registrar_log_importacao(usuario_id, usuario_nome, filename, 0, 0, 0, None, action_norm, "erro", msg)
            return {"success": False, "message": msg, "total_lines": 0}

        col_types = get_table_column_types(TARGET_TABLE)
        if not col_types:
            msg = f"Tabela de destino '{TARGET_TABLE}' não encontrada no banco."
            _registrar_log_importacao(usuario_id, usuario_nome, filename, 0, 0, 0, None, action_norm, "erro", msg)
            return {"success": False, "message": msg, "total_lines": 0}

        db_cols = set(col_types.keys())
        df = map_dataframe_columns(df, db_cols)

        is_valid, validation_msg = validate_file_columns(set(df.columns), db_cols)
        if not is_valid:
            _registrar_log_importacao(usuario_id, usuario_nome, filename, 0, 0, 0, None, action_norm, "erro", validation_msg)
            return {"success": False, "message": validation_msg, "total_lines": 0}

        # Verificador de posição de data antes de descartar colunas auxiliares (SLA/Prazo)
        verified_date_series, date_check_info = verify_and_parse_date_column(
            df, date_col="data", filename=filename, date_format=fmt_norm
        )
        ts_fmt = (
            "mdy"
            if date_check_info.get("detected_format") == "mdy" or fmt_norm == "mdy"
            else ("swap" if fmt_norm == "swap" else "dmy")
        )

        # Colunas presentes que serão importadas (sempre excluindo id, validado e atualizado_em pois controlamos abaixo)
        matched_cols = [c for c in df.columns if c in db_cols and c not in ("id", "validado", "atualizado_em")]
        df_work = df[matched_cols].copy()

        ref_date_for_ts = None
        if not verified_date_series.empty:
            valid_ref = [d for d in verified_date_series if isinstance(d, date)]
            if valid_ref:
                ref_date_for_ts = valid_ref[0]

        for col in matched_cols:
            dtype = col_types.get(col, "").lower()
            if dtype == "date":
                if col == "data" and not verified_date_series.empty:
                    df_work[col] = verified_date_series
                else:
                    df_work[col] = df_work[col].apply(lambda v: parse_date_value(v, date_format=ts_fmt))
            elif "timestamp" in dtype:
                df_work[col] = df_work[col].apply(lambda v: parse_timestamp_value(v, date_format=ts_fmt, ref_date=ref_date_for_ts))
            elif "time" in dtype and "timestamp" not in dtype:
                df_work[col] = df_work[col].apply(parse_time_value)
            elif any(t in dtype for t in ("numeric", "decimal", "double", "real", "float")):
                df_work[col] = df_work[col].apply(parse_numeric_value)
            elif "int" in dtype:
                df_work[col] = df_work[col].apply(parse_int_value)
            elif "char" in dtype or "text" in dtype:
                df_work[col] = df_work[col].apply(parse_str_value)

        df_work = df_work.astype(object).where(pd.notnull(df_work), None)

        # Descarta linhas sem Ordem de Serviço (ex: Almoço, ATIVIDADES GERAL, linha de totais)
        df_work = df_work[df_work["ordem_servico"].apply(lambda v: bool(v and str(v).strip()))].copy()
        if df_work.empty:
            msg = "Nenhuma linha com Ordem de Serviço válida encontrada no arquivo."
            _registrar_log_importacao(usuario_id, usuario_nome, filename, 0, 0, 0, None, action_norm, "erro", msg)
            return {"success": False, "message": msg, "total_lines": 0}

        # Garante metragem padrão 0.0000 quando ausente/vazia
        if "metragem" in db_cols:
            if "metragem" not in df_work.columns:
                df_work["metragem"] = 0.0
                matched_cols.append("metragem")
            else:
                df_work["metragem"] = df_work["metragem"].apply(lambda v: 0.0 if v is None else float(v))

        # Auto-preenche valor unitário via DatabaseService.obter_valor_pavimento se coluna ausente ou nula
        if "valor" in db_cols:
            if "valor" not in df_work.columns:
                matched_cols.append("valor")
                if "habilidade_trabalho" in df_work.columns:
                    df_work["valor"] = df_work["habilidade_trabalho"].apply(
                        lambda h: float(DatabaseService.obter_valor_pavimento(h or ""))
                    )
                else:
                    df_work["valor"] = 0.0
            else:
                if "habilidade_trabalho" in df_work.columns:
                    df_work["valor"] = [
                        float(v) if v is not None else float(DatabaseService.obter_valor_pavimento(h or ""))
                        for v, h in zip(df_work["valor"], df_work["habilidade_trabalho"])
                    ]
                else:
                    df_work["valor"] = df_work["valor"].apply(lambda v: 0.0 if v is None else float(v))

        unique_dates = sorted(set(d for d in df_work["data"] if isinstance(d, date)))
        reference_date = unique_dates[0] if unique_dates else None

        insert_cols = list(matched_cols)
        if "atualizado_em" in db_cols:
            insert_cols.append("atualizado_em")
        if "validado" in db_cols:
            insert_cols.append("validado")

        agora = get_agora_brt()
        linhas_removidas = 0
        pulados_validados = 0
        aplicados_revisao = 0

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                validados_mantidos = set()
                revisoes_map = {}

                if action_norm == "substituir_data" and unique_dates:
                    cur.execute(
                        """
                        SELECT data, ordem_servico,
                               CASE WHEN LOWER(COALESCE(status_atividade, '')) IN ('concluído', 'concluido', '') THEN TRUE ELSE FALSE END as eh_concluido
                        FROM brk_pav_comer
                        WHERE data = ANY(%s)
                          AND COALESCE(validado, FALSE) = TRUE;
                        """,
                        (unique_dates,),
                    )
                    for d_val, os_val, concl_val in cur.fetchall():
                        validados_mantidos.add((d_val, (os_val or "").strip(), bool(concl_val)))

                os_list = list({str(v).strip() for v in df_work["ordem_servico"] if v})
                if os_list:
                    cur.execute(
                        """
                        SELECT ordem_servico, status_revisao, metragem_corrigida, metragem_original
                        FROM rpa_pav_revisoes
                        WHERE status_revisao IN ('CORRIGIDO', 'APROVADO')
                          AND ordem_servico = ANY(%s);
                        """,
                        (os_list,),
                    )
                    for os_rev, st_rev, m_corr, m_orig in cur.fetchall():
                        revisoes_map[os_rev] = (st_rev, m_corr, m_orig)

                records_to_insert = []
                for _, row in df_work.iterrows():
                    row_d = row.get("data")
                    os_num = str(row.get("ordem_servico") or "").strip()
                    st_act = str(row.get("status_atividade") or "").strip().lower()
                    eh_concl = st_act in ("concluído", "concluido", "")

                    if action_norm == "substituir_data" and (row_d, os_num, eh_concl) in validados_mantidos:
                        pulados_validados += 1
                        continue

                    flag_validado = False
                    metr_override = None
                    if eh_concl and os_num in revisoes_map:
                        st_rev, m_corr, m_orig = revisoes_map[os_num]
                        metr_pres = (
                            m_corr if (st_rev == "CORRIGIDO" and m_corr is not None)
                            else (m_corr if m_corr is not None else m_orig)
                        )
                        if metr_pres is not None:
                            metr_override = float(Decimal(str(metr_pres)))
                        flag_validado = True
                        aplicados_revisao += 1

                    rec_vals = []
                    for col in matched_cols:
                        if col == "metragem" and metr_override is not None:
                            rec_vals.append(metr_override)
                        else:
                            rec_vals.append(row.get(col))
                    if "atualizado_em" in db_cols:
                        rec_vals.append(agora)
                    if "validado" in db_cols:
                        rec_vals.append(flag_validado)
                    records_to_insert.append(tuple(rec_vals))

                if action_norm == "substituir_data" and unique_dates:
                    cur.execute(
                        "DELETE FROM brk_pav_comer WHERE data = ANY(%s) AND COALESCE(validado, FALSE) = FALSE;",
                        (unique_dates,),
                    )
                    linhas_removidas = cur.rowcount

                if records_to_insert:
                    cols_str = ", ".join(insert_cols)
                    insert_sql = f"INSERT INTO {TARGET_TABLE} ({cols_str}) VALUES %s"
                    execute_values(cur, insert_sql, records_to_insert, page_size=1000)

        try:
            DatabaseService.limpar_prints_validados()
        except Exception:
            pass

        total_inseridas = len(records_to_insert)
        datas_extenso_str = ", ".join(format_date_br_extenso(d) for d in unique_dates) if unique_dates else ""
        msg = f"Arquivo '{filename}' importado com sucesso ({total_inseridas} linha(s) inserida(s))."
        if datas_extenso_str:
            msg += f" Data(s): {datas_extenso_str}."
        if date_check_info.get("auto_corrected"):
            msg += f" [{date_check_info.get('reason')}]"
        if linhas_removidas > 0:
            datas_str = ", ".join(d.strftime("%d/%m/%Y") for d in unique_dates)
            msg += f" {linhas_removidas} registro(s) anterior(es) não validado(s) de {datas_str} substituído(s)."
        if pulados_validados > 0:
            msg += f" {pulados_validados} registro(s) já validado(s) preservado(s) intacto(s)."
        if aplicados_revisao > 0:
            msg += f" {aplicados_revisao} revisão(ões) protegida(s) reaplicada(s)."

        _registrar_log_importacao(
            usuario_id=usuario_id,
            usuario_nome=usuario_nome,
            nome_arquivo=filename,
            total_linhas=total_inseridas,
            linhas_substituidas=linhas_removidas,
            linhas_preservadas=pulados_validados,
            data_referencia=reference_date,
            acao=action_norm,
            status="sucesso",
            mensagem=msg,
        )

        return {
            "success": True,
            "message": msg,
            "total_lines": total_inseridas,
            "rows_replaced": linhas_removidas,
            "rows_preserved": pulados_validados,
            "revisions_reapplied": aplicados_revisao,
            "date_reference": reference_date.isoformat() if reference_date else None,
            "unique_dates": [d.strftime("%d/%m/%Y") for d in unique_dates],
            "date_check_info": {
                "detected_format": date_check_info.get("detected_format"),
                "applied_format": date_check_info.get("applied_format"),
                "auto_corrected": bool(date_check_info.get("auto_corrected")),
                "reason": date_check_info.get("reason"),
            },
        }
    except Exception as e:
        logger.exception(f"Erro na importação de pavimento '{filename}':")
        raw_msg = str(e)
        if "violates not-null constraint" in raw_msg:
            col_match = re.search(r'column "([^"]+)"', raw_msg)
            col_info = f" (coluna obrigatória: '{col_match.group(1)}')" if col_match else ""
            user_msg = f"O arquivo contém registros sem preenchimento de campos obrigatórios{col_info}."
        elif "duplicate key value" in raw_msg or "UniqueViolation" in raw_msg:
            user_msg = "O arquivo contém registros duplicados que conflitam com a base existente."
        elif "connection" in raw_msg.lower() or "timeout" in raw_msg.lower():
            user_msg = "Falha de comunicação temporária com o banco de dados. Tente novamente."
        elif "syntax for type" in raw_msg:
            user_msg = "O arquivo possui formatos incompatíveis de data, hora ou número em algumas linhas."
        else:
            user_msg = f"Erro ao processar o arquivo: {raw_msg[:180]}"

        _registrar_log_importacao(
            usuario_id=usuario_id,
            usuario_nome=usuario_nome,
            nome_arquivo=filename,
            total_linhas=0,
            linhas_substituidas=0,
            linhas_preservadas=0,
            data_referencia=None,
            acao=action_norm,
            status="erro",
            mensagem=user_msg,
        )
        return {"success": False, "message": user_msg, "total_lines": 0}


TEMPLATE_COLUMNS_SPEC = [
    ("data", "Obrigatória", "DATE (DD/MM/AAAA)", "Data da execução da OS. Ex: 15/12/2026 (texto DD/MM/AAAA evita inversão no Excel)."),
    ("recurso", "Obrigatória", "TEXTO", "Código da equipe / recurso. Ex: RMM02PSG076T (também aceita 'Nome da Equipe')."),
    ("cdc_matricula", "Opcional", "TEXTO", "CDC / Matrícula do imóvel. Mantenha formatado como texto para o Excel não virar data."),
    ("ordem_servico", "Obrigatória", "TEXTO", "Número da Ordem de Serviço (OS). Ex: 23-8573074. Linhas sem OS são ignoradas."),
    ("status_atividade", "Opcional", "TEXTO", "Status da atividade. Ex: Concluído, Não concluído, Cancelado."),
    ("inicio_fim", "Opcional", "TEXTO", "Horário de início e fim. Ex: 08:15 - 09:40."),
    ("habilidade_trabalho", "Recomendada", "TEXTO", "Tipo de serviço/pavimento. Ex: RECOMPOSIÇÃO PASSEIO, MURETA, PARALELO, ASFALTO."),
    ("metragem", "Recomendada", "NÚMERO (m²)", "Metragem executada em m² (aceita vírgula ou ponto). Ex: 1,50 ou 1.50."),
    ("valor", "Opcional (Auto)", "NÚMERO (R$/m²)", "Valor unitário em R$/m². Se deixar em branco, é preenchido automaticamente pela habilidade (Passeio 122,81 | Mureta 109,85 | Paralelo 88,73 | Asfalto 122,80)."),
    ("observacao", "Opcional", "TEXTO", "Observação operacional da OS (opcional)."),
]


def _get_template_sample_rows() -> List[List[Any]]:
    hoje_str = get_agora_brt().strftime("%d/%m/%Y")
    return [
        [hoje_str, "RMM02PSG076T", "123456", "23-0000001", "Concluído", "08:15 - 09:30", "RECOMPOSIÇÃO PASSEIO", 1.50, 122.81, "Exemplo - substitua ou apague esta linha antes de importar"],
        [hoje_str, "RMM02PSG079T", "654321", "23-0000002", "Concluído", "10:00 - 11:10", "RECOMPOSIÇÃO MURETA", 1.00, 109.85, "Exemplo - valor pode ficar em branco para preenchimento automático"],
    ]


def gerar_modelo_pavimento_xlsx() -> bytes:
    """Gera planilha Excel (.xlsx) modelo compatível 100% com brk_pav_comer e o importador Atlas."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "Base_Modelo"

    headers = [c[0] for c in TEMPLATE_COLUMNS_SPEC]
    required_set = set(REQUIRED_COLUMNS)

    header_fill_req = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_fill_opt = PatternFill(start_color="334155", end_color="334155", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    sample_font = Font(name="Calibri", size=10, color="1E293B")
    thin_side = Side(style="thin", color="CBD5E1")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.append(headers)
    ws.row_dimensions[1].height = 24
    for col_idx, col_name in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill_req if col_name in required_set else header_fill_opt
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = cell_border

    text_cols = {1, 2, 3, 4, 5, 6, 7, 10}
    num_cols = {8, 9}

    for row_idx, row_vals in enumerate(_get_template_sample_rows(), start=2):
        ws.append(row_vals)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.font = sample_font
            cell.border = cell_border
            if col_idx in text_cols:
                cell.number_format = "@"
            elif col_idx in num_cols:
                cell.number_format = "0.00"
                cell.alignment = Alignment(horizontal="right")

    # Formata mais 100 linhas vazias com tipo texto nas colunas de data/CDC/OS para evitar corrupção pelo Excel
    for row_idx in range(4, 104):
        for col_idx in (1, 3, 4):
            ws.cell(row=row_idx, column=col_idx).number_format = "@"

    widths = [14, 18, 16, 18, 18, 16, 28, 13, 13, 44]
    for col_idx, w in enumerate(widths, start=1):
        col_letter = ws.cell(row=1, column=col_idx).column_letter
        ws.column_dimensions[col_letter].width = w
    ws.freeze_panes = "A2"

    # Aba 2: Instruções de preenchimento
    ws_info = wb.create_sheet(title="Instrucoes")
    ws_info.append(["Coluna", "Obrigatoriedade", "Formato Aceito no Banco", "Descrição / Regras"])
    ws_info.row_dimensions[1].height = 22
    for col_idx in range(1, 5):
        c = ws_info.cell(row=1, column=col_idx)
        c.font = header_font
        c.fill = header_fill_req
        c.alignment = Alignment(horizontal="center", vertical="center")

    for spec in TEMPLATE_COLUMNS_SPEC:
        ws_info.append(list(spec))
    ws_info.append(["", "", "", ""])
    ws_info.append(["IMPORTANTE", "-", "Colunas automáticas", "Não inclua as colunas 'id', 'total', 'validado' nem 'atualizado_em' — são calculadas automaticamente pelo PostgreSQL (total = metragem × valor)."])
    ws_info.append(["DICA", "-", "Linhas de exemplo", "Substitua ou remova as 2 linhas de exemplo na aba 'Base_Modelo' antes de importar sua base real."])

    for col_idx, w in enumerate([22, 16, 22, 78], start=1):
        col_letter = ws_info.cell(row=1, column=col_idx).column_letter
        ws_info.column_dimensions[col_letter].width = w
    ws_info.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def gerar_modelo_pavimento_csv() -> bytes:
    """Gera arquivo CSV (UTF-8 com BOM, separador ';') modelo compatível com brk_pav_comer."""
    headers = [c[0] for c in TEMPLATE_COLUMNS_SPEC]
    lines = [";".join(headers)]
    for row in _get_template_sample_rows():
        formatted = []
        for idx, val in enumerate(row):
            if idx in (7, 8) and isinstance(val, (int, float)):
                s = f"{val:.2f}".replace(".", ",")
            else:
                s = str(val or "")
            s = s.replace('"', '""')
            formatted.append(f'"{s}"')
        lines.append(";".join(formatted))
    return ("\ufeff" + "\n".join(lines) + "\n").encode("utf-8")
