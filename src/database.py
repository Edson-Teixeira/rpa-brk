import re
import logging
from decimal import Decimal, InvalidOperation
from datetime import datetime, date, time as dt_time, timedelta
from pathlib import Path
from typing import List, Dict, Optional, Any, Set
from contextlib import contextmanager

import psycopg2
from psycopg2.extras import execute_values, RealDictCursor

from src.config import DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME, PRINTS_PAV_DIR, get_agora_brt

logger = logging.getLogger(__name__)


@contextmanager
def get_db_connection():
    """Context manager para conexão segura com o PostgreSQL."""
    conn = psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        dbname=DB_NAME,
        connect_timeout=5,
    )
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


class DataParser:
    """Funções especializadas e rigorosas para conversão de datas e formatos do OFSC/BRK."""

    @staticmethod
    def parse_date(val: Any) -> Optional[date]:
        """Converte strings de data (ex: '17/11/26', '18/11/2026', '2026-11-18') em date."""
        if not val or str(val).strip().lower() in ("", "nan", "none", "null"):
            return None
        if isinstance(val, date) and not isinstance(val, datetime):
            return val
        if isinstance(val, datetime):
            return val.date()

        val_str = str(val).strip().split()[0]
        # Padrões mais comuns do sistema BRK
        formatos = ["%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d-%m-%y"]
        for fmt in formatos:
            try:
                return datetime.strptime(val_str, fmt).date()
            except ValueError:
                pass

        for fmt in ["%d/%m", "%d-%m"]:
            try:
                d = datetime.strptime(val_str, fmt).date()
                return d.replace(year=get_agora_brt().year)
            except ValueError:
                pass

        return None

    @staticmethod
    def parse_time(val: Any) -> Optional[dt_time]:
        """Converte strings de horário ('09:36', '09:36:00') em dt_time."""
        if not val or str(val).strip().lower() in ("", "nan", "none", "null"):
            return None
        if isinstance(val, dt_time):
            return val

        val_str = str(val).strip()
        for fmt in ["%H:%M:%S", "%H:%M"]:
            try:
                return datetime.strptime(val_str, fmt).time()
            except ValueError:
                pass
        return None

    @staticmethod
    def parse_timestamp(val: Any, ref_date: Optional[date] = None) -> Optional[datetime]:
        """
        Converte strings de timestamp ('28/12/2026 10:43:05', '17/11/26 10:43') em datetime.
        Se for apenas horário ('10:43') e ref_date for informada, combina data + hora.
        """
        if not val or str(val).strip().lower() in ("", "nan", "none", "null"):
            return None
        if isinstance(val, datetime):
            return val

        val_str = str(val).strip()

        # Caso seja apenas horário e temos data de referência (ex: inicio/fim em brk_hidrometro)
        for tfmt in ["%H:%M:%S", "%H:%M"]:
            try:
                t = datetime.strptime(val_str, tfmt).time()
                base_d = ref_date if ref_date else date.today()
                return datetime.combine(base_d, t)
            except ValueError:
                pass

        formatos = [
            "%d/%m/%Y %H:%M:%S",
            "%d/%m/%y %H:%M:%S",
            "%d/%m/%Y %H:%M",
            "%d/%m/%y %H:%M",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%d/%m/%Y",
            "%d/%m/%y",
            "%Y-%m-%d",
        ]
        for fmt in formatos:
            try:
                return datetime.strptime(val_str, fmt)
            except ValueError:
                pass

        return None

    @staticmethod
    def parse_interval(val: Any) -> Optional[str]:
        """Normaliza intervalos como '00:02' ou '01:12' para string de intervalo '00:02:00'."""
        if not val or str(val).strip().lower() in ("", "nan", "none", "null"):
            return None
        val_str = str(val).strip()
        partes = val_str.split(":")
        if len(partes) == 2:
            try:
                h, m = int(partes[0]), int(partes[1])
                return f"{h:02d}:{m:02d}:00"
            except ValueError:
                return None
        elif len(partes) == 3:
            return val_str
        return None

    @staticmethod
    def parse_bigint(val: Any) -> Optional[int]:
        """Extrai apenas dígitos e converte para bigint inteiro."""
        if not val or str(val).strip().lower() in ("", "nan", "none", "null"):
            return None
        digits = re.sub(r"[^\d]", "", str(val))
        return int(digits) if digits else None

    @staticmethod
    def parse_decimal(val: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
        """Converte strings numéricas ('1,65', '0.42', Decimal) em Decimal."""
        if val is None or str(val).strip().lower() in ("", "nan", "none", "null"):
            return default
        if isinstance(val, Decimal):
            return val
        try:
            limpo = str(val).strip().replace(",", ".")
            return Decimal(limpo)
        except (InvalidOperation, ValueError):
            return default


class DatabaseService:
    """Serviço para inserção e persistência idempotente nos contratos do banco PostgreSQL."""

    # Valores unitários (R$/m²) vigentes na tabela brk_pav_comer
    VALORES_PAVIMENTO_COMERCIAL = {
        "PASSEIO": Decimal("122.81"),
        "MURETA": Decimal("109.85"),
        "PARALELO": Decimal("88.73"),
        "ASFALTO": Decimal("122.80"),
        "VISTORIA": Decimal("0.00"),
    }

    @classmethod
    def obter_valor_pavimento(cls, habilidade: str) -> Decimal:
        """Retorna o valor unitário (R$/m²) correspondente à habilidade de trabalho."""
        hab = (habilidade or "").upper()
        if "VISTORIA" in hab or "RETRABALHO" in hab:
            return cls.VALORES_PAVIMENTO_COMERCIAL["VISTORIA"]
        if "MURETA" in hab:
            return cls.VALORES_PAVIMENTO_COMERCIAL["MURETA"]
        if "PARALELO" in hab:
            return cls.VALORES_PAVIMENTO_COMERCIAL["PARALELO"]
        if "ASFALTO" in hab:
            return cls.VALORES_PAVIMENTO_COMERCIAL["ASFALTO"]
        if "PASSEIO" in hab:
            return cls.VALORES_PAVIMENTO_COMERCIAL["PASSEIO"]
        return Decimal("0.00")

    @staticmethod
    def limpar_habilidade_fiscalizacao(habilidade: str) -> str:
        """Remove código numérico inicial e sufixo '(1/100)' da habilidade de trabalho."""
        if not habilidade:
            return ""
        texto = str(habilidade).strip()
        texto = re.sub(r"^\d+", "", texto)
        texto = re.sub(r"\(\d+/\d+\)$", "", texto)
        return texto.strip()

    @staticmethod
    def classificar_tipo_servico_fiscalizacao(habilidade: str) -> Optional[str]:
        """Classifica a categoria resumida (tipo_servico) a partir da habilidade de trabalho."""
        if not habilidade or not str(habilidade).strip():
            return None
        hab = str(habilidade).upper()
        if "FISCALIZA" in hab or "VISTORIA" in hab:
            return "Fiscalização"
        if "REGULARIZA" in hab or "PADRONIZA" in hab:
            return "Regularização"
        if "HIDRÔMETRO" in hab or "HIDROMETRO" in hab:
            return "Hidrômetro"
        if "SUSPENS" in hab or "CORTE" in hab:
            return "Corte"
        if "RELIGA" in hab:
            return "Religação"
        if "RECOMPOSI" in hab:
            return "Recomposição"
        return "Outros"

    @classmethod
    def salvar_fiscalizacao(cls, rows: List[Dict[str, Any]], data_alvo: Optional[date] = None) -> int:
        """
        Salva uma lista de registros na tabela brk_fiscalizacao.
        Realiza limpeza prévia idempotente da data (substituir_data),
        preenche tipo_servico e valor_servico via brk_fisca_valores
        e marca valido = FALSE para registros internos sem ordem_servico.
        """
        if not rows:
            logger.warning("Nenhum registro para salvar em brk_fiscalizacao.")
            return 0

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                # Carrega tabela de valores de fiscalização para precificação automática
                cur.execute("SELECT tipo_servico, valor_servico FROM brk_fisca_valores;")
                valores_map = {
                    str(ts).strip().upper(): val
                    for ts, val in cur.fetchall()
                    if ts
                }

                # Normaliza registros
                records = []
                datas_processadas = set()

                for r in rows:
                    # Obtém a data do registro
                    row_date = DataParser.parse_date(r.get("Data")) or data_alvo
                    if row_date:
                        datas_processadas.add(row_date)

                    recurso = r.get("Recurso") or r.get("Nome da Equipe") or ""
                    cdc = DataParser.parse_bigint(r.get("CDC/Matricula"))
                    os_num = str(r.get("Ordem de Serviço") or "").strip()
                    prazo = DataParser.parse_timestamp(r.get("Prazo Cliente"), ref_date=row_date)
                    status = str(r.get("Status da Atividade") or "").strip()
                    nome = str(r.get("Nome") or "").strip()
                    endereco = str(r.get("Endereço") or "").strip()
                    bairro = str(r.get("Bairro") or "").strip()
                    cidade = str(r.get("Cidade") or "").strip()
                    estado = str(r.get("Estado") or "").strip()
                    cep = str(r.get("CEP/Código Postal") or "").strip()
                    telefone = str(r.get("Telefone") or "").strip()
                    telefone_celular = str(r.get("Telefone Celular") or "").strip()
                    email = str(r.get("E-mail") or "").strip()
                    intervalo_tempo = str(r.get("Intervalo de Tempo") or "").strip()
                    janela_servico = str(r.get("Janela de Serviço") or "").strip()
                    inicio = DataParser.parse_time(r.get("Início"))
                    fim = DataParser.parse_time(r.get("Fim"))
                    inicio_fim = str(r.get("Início - Fim") or "").strip()
                    inicio_sla = DataParser.parse_timestamp(r.get("Início do SLA"), ref_date=row_date)
                    fim_sla = DataParser.parse_timestamp(r.get("Fim do SLA"), ref_date=row_date)
                    duracao = DataParser.parse_interval(r.get("Duração"))
                    tempo_desloc = DataParser.parse_interval(r.get("Tempo de Deslocamento"))
                    tipo_atividade = str(r.get("Tipo de Atividade") or "").strip()
                    habilidade = cls.normalizar_habilidade_trabalho(
                        r.get("Habilidade de Trabalho") or r.get("HABILIDADE DE TRABALHO") or ""
                    )
                    area_trabalho = str(r.get("Área de Trabalho") or "").strip()
                    nome_equipe = str(r.get("Nome da Equipe") or "").strip()

                    valido = bool(os_num)
                    if valido:
                        tipo_servico = cls.classificar_tipo_servico_fiscalizacao(habilidade)
                        hab_limpa = cls.limpar_habilidade_fiscalizacao(habilidade).upper()
                        valor_servico = valores_map.get(hab_limpa) if hab_limpa else None
                    else:
                        tipo_servico = None
                        valor_servico = None

                    record = (
                        recurso, row_date, cdc, os_num, prazo, status, nome, endereco,
                        bairro, cidade, estado, cep, telefone, telefone_celular, email,
                        intervalo_tempo, janela_servico, inicio, fim, inicio_fim,
                        inicio_sla, fim_sla, duracao, tempo_desloc, tipo_atividade,
                        habilidade, tipo_servico, valor_servico, area_trabalho,
                        nome_equipe, valido, get_agora_brt()
                    )
                    records.append(record)

                # 1. Limpeza idempotente das datas envolvidas
                for d in datas_processadas:
                    logger.info(f"Limpando registros anteriores de brk_fiscalizacao para data: {d}...")
                    cur.execute("DELETE FROM brk_fiscalizacao WHERE data = %s;", (d,))

                # 2. Inserção em lote
                insert_sql = """
                    INSERT INTO brk_fiscalizacao (
                        recurso, data, cdc_matricula, ordem_servico, prazo_cliente, status_atividade,
                        nome, endereco, bairro, cidade, estado, cep_codigo_postal, telefone,
                        telefone_celular, email, intervalo_tempo, janela_servico, inicio, fim,
                        inicio_fim, inicio_sla, fim_sla, duracao, tempo_deslocamento,
                        tipo_atividade, habilidade_trabalho, tipo_servico, valor_servico,
                        area_trabalho, nome_equipe, valido, atualizado_em
                    ) VALUES %s
                """
                logger.info(f"Inserindo {len(records)} registros em brk_fiscalizacao...")
                execute_values(cur, insert_sql, records, page_size=500)

        logger.info(f"Sucesso! {len(records)} registros gravados em brk_fiscalizacao.")
        return len(records)

    @staticmethod
    def normalizar_habilidade_trabalho(habilidade: str) -> str:
        """
        Remove duplicações separadas por vírgula na habilidade de trabalho,
        preservando a ordem original e mantendo vírgulas decimais (ex: '1,5 M³/H').
        """
        texto = str(habilidade or "").strip()
        if "," not in texto:
            return texto
        partes = [p.strip() for p in re.split(r"(?<!\d),|,(?!\d)", texto) if p.strip()]
        if len(partes) <= 1:
            return texto
        unicas = []
        vistos = set()
        for parte in partes:
            chave = re.sub(r"\s+", " ", parte).upper()
            if chave not in vistos:
                vistos.add(chave)
                unicas.append(parte)
        return ", ".join(unicas)

    @classmethod
    def salvar_hidrometro(cls, rows: List[Dict[str, Any]], data_alvo: Optional[date] = None) -> int:
        """
        Salva uma lista de registros na tabela brk_hidrometro.
        Realiza limpeza prévia idempotente da data (substituir_data),
        normaliza habilidade_trabalho duplicada por vírgula,
        preenche valor_servico via brk_hidro_valores e marca valido = FALSE
        para registros internos sem ordem_servico.
        Atenção: 'inicio' e 'fim' são timestamps combinados com a data do registro.
        """
        if not rows:
            logger.warning("Nenhum registro para salvar em brk_hidrometro.")
            return 0

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                # Carrega tabela de valores de hidrômetro para precificação automática
                cur.execute("SELECT tipo_servico, valor_servico FROM brk_hidro_valores;")
                valores_map = {
                    str(ts).strip().upper(): val
                    for ts, val in cur.fetchall()
                    if ts
                }

                records = []
                datas_processadas = set()

                for r in rows:
                    row_date = DataParser.parse_date(r.get("Data")) or data_alvo
                    if row_date:
                        datas_processadas.add(row_date)

                    recurso = r.get("Recurso") or r.get("Nome da Equipe") or ""
                    cdc = str(r.get("CDC/Matricula") or "").strip()
                    os_num = str(r.get("Ordem de Serviço") or "").strip()
                    prazo = DataParser.parse_timestamp(r.get("Prazo Cliente"), ref_date=row_date)
                    status = str(r.get("Status da Atividade") or "").strip()
                    nome = str(r.get("Nome") or "").strip()
                    endereco = str(r.get("Endereço") or "").strip()
                    bairro = str(r.get("Bairro") or "").strip()
                    cidade = str(r.get("Cidade") or "").strip()
                    estado = str(r.get("Estado") or "").strip()
                    cep = str(r.get("CEP/Código Postal") or "").strip()
                    telefone = str(r.get("Telefone") or "").strip()
                    telefone_celular = str(r.get("Telefone Celular") or "").strip()
                    email = str(r.get("E-mail") or "").strip()
                    intervalo_tempo = str(r.get("Intervalo de Tempo") or "").strip()
                    janela_servico = str(r.get("Janela de Serviço") or "").strip()

                    # ATENÇÃO: inicio e fim em brk_hidrometro são TIMESTAMP combinados com a data!
                    inicio = DataParser.parse_timestamp(r.get("Início"), ref_date=row_date)
                    fim = DataParser.parse_timestamp(r.get("Fim"), ref_date=row_date)

                    inicio_fim = str(r.get("Início - Fim") or "").strip()
                    inicio_sla = DataParser.parse_timestamp(r.get("Início do SLA"), ref_date=row_date)
                    fim_sla = DataParser.parse_timestamp(r.get("Fim do SLA"), ref_date=row_date)
                    duracao = DataParser.parse_interval(r.get("Duração"))
                    tempo_desloc = DataParser.parse_interval(r.get("Tempo de Deslocamento"))
                    tipo_atividade = str(r.get("Tipo de Atividade") or "").strip()
                    habilidade = cls.normalizar_habilidade_trabalho(
                        r.get("Habilidade de Trabalho") or r.get("HABILIDADE DE TRABALHO") or ""
                    )
                    area_trabalho = str(r.get("Área de Trabalho") or "").strip()
                    nome_equipe = str(r.get("Nome da Equipe") or "").strip()

                    valido = bool(os_num)
                    if valido:
                        hab_limpa = cls.limpar_habilidade_fiscalizacao(habilidade).upper()
                        valor_servico = valores_map.get(hab_limpa) if hab_limpa else None
                    else:
                        valor_servico = None

                    record = (
                        recurso, row_date, cdc, os_num, prazo, status, nome, endereco,
                        bairro, cidade, estado, cep, telefone, telefone_celular, email,
                        intervalo_tempo, janela_servico, inicio, fim, inicio_fim,
                        inicio_sla, fim_sla, duracao, tempo_desloc, tipo_atividade,
                        habilidade, area_trabalho, nome_equipe, valor_servico, valido,
                        get_agora_brt()
                    )
                    records.append(record)

                # 1. Limpeza idempotente das datas envolvidas
                for d in datas_processadas:
                    logger.info(f"Limpando registros anteriores de brk_hidrometro para data: {d}...")
                    cur.execute("DELETE FROM brk_hidrometro WHERE data = %s;", (d,))

                # 2. Inserção em lote
                insert_sql = """
                    INSERT INTO brk_hidrometro (
                        recurso, data, cdc_matricula, ordem_servico, prazo_cliente, status_atividade,
                        nome, endereco, bairro, cidade, estado, cep_codigo_postal, telefone,
                        telefone_celular, email, intervalo_tempo, janela_servico, inicio, fim,
                        inicio_fim, inicio_sla, fim_sla, duracao, tempo_deslocamento,
                        tipo_atividade, habilidade_trabalho, area_trabalho, nome_equipe,
                        valor_servico, valido, criado_em
                    ) VALUES %s
                """
                logger.info(f"Inserindo {len(records)} registros em brk_hidrometro...")
                execute_values(cur, insert_sql, records, page_size=500)

        logger.info(f"Sucesso! {len(records)} registros gravados em brk_hidrometro.")
        return len(records)

    @classmethod
    def salvar_pavimento_comercial(cls, rows: List[Dict[str, Any]], data_alvo: Optional[date] = None) -> int:
        """
        Salva registros de Pavimento Comercial na tabela brk_pav_comer.
        Realiza limpeza prévia idempotente da data (DELETE + INSERT em lote).
        Filtra blocos internos sem Ordem de Serviço (ex: Almoço, ATIVIDADES GERAL).
        """
        if not rows:
            logger.warning("Nenhum registro para salvar em brk_pav_comer.")
            return 0

        records = []
        datas_processadas = set()

        for r in rows:
            os_num = str(r.get("Ordem de Serviço") or "").strip()
            if not os_num:
                continue

            row_date = DataParser.parse_date(r.get("Data")) or data_alvo
            if row_date:
                datas_processadas.add(row_date)

            recurso = str(r.get("Recurso") or r.get("Nome da Equipe") or "").strip()
            cdc = str(r.get("CDC/Matricula") or "").strip()
            status = str(r.get("Status da Atividade") or "").strip()
            inicio_fim = str(r.get("Início - Fim") or "").strip()
            habilidade = str(r.get("Habilidade de Trabalho") or "").strip()

            status_lower = status.lower()
            if status_lower in ("concluído", "concluido"):
                metragem = DataParser.parse_decimal(r.get("Metragem"), default=Decimal("0.0000"))
            else:
                metragem = Decimal("0.0000")

            valor = cls.obter_valor_pavimento(habilidade)
            observacao = r.get("Observação") or r.get("observacao") or None

            record = (
                recurso,
                row_date,
                cdc,
                os_num,
                status,
                inicio_fim,
                habilidade,
                metragem,
                valor,
                observacao,
                get_agora_brt(),
            )
            records.append(record)

        if not records:
            logger.warning("Nenhuma OS válida para salvar em brk_pav_comer.")
            return 0

        cls.garantir_tabela_revisoes_pavimento()

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                # 0. Identifica registros já validados (validado = TRUE) nas datas envolvidas
                #    para NÃO apagá-los nem sobrescrevê-los!
                validados_mantidos = set()
                if datas_processadas:
                    cur.execute(
                        """
                        SELECT data, ordem_servico,
                               CASE WHEN LOWER(COALESCE(status_atividade, '')) IN ('concluído', 'concluido', '') THEN TRUE ELSE FALSE END as eh_concluido
                        FROM brk_pav_comer
                        WHERE data = ANY(%s)
                          AND COALESCE(validado, FALSE) = TRUE;
                        """,
                        (list(datas_processadas),),
                    )
                    for d_val, os_val, concl_val in cur.fetchall():
                        validados_mantidos.add((d_val, (os_val or "").strip(), bool(concl_val)))

                # 1. Consulta revisões salvas em rpa_pav_revisoes (caso a data ainda não tenha a linha validada)
                revisoes_map = {}
                os_list = list({rec[3] for rec in records if rec[3]})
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

                # 2. Monta lista final para inserção, pulando linhas que já serão mantidas intactas (validado=TRUE)
                records_to_insert = []
                pulados_validados = 0
                aplicados_revisao = 0
                for rec in records:
                    row_d = rec[1]
                    os_num_rec = rec[3]
                    status_rec = (rec[4] or "").strip().lower()
                    eh_concl = status_rec in ("concluído", "concluido", "")

                    if (row_d, os_num_rec, eh_concl) in validados_mantidos:
                        pulados_validados += 1
                        continue

                    flag_validado = False
                    if eh_concl and os_num_rec in revisoes_map:
                        st_rev, m_corr, m_orig = revisoes_map[os_num_rec]
                        metr_preservada = m_corr if (st_rev == "CORRIGIDO" and m_corr is not None) else (m_corr if m_corr is not None else m_orig)
                        if metr_preservada is not None:
                            rec = rec[:7] + (Decimal(str(metr_preservada)),) + rec[8:]
                        flag_validado = True
                        aplicados_revisao += 1

                    records_to_insert.append(rec + (flag_validado,))

                if pulados_validados:
                    logger.info(
                        f"Mantendo {pulados_validados} registro(s) com validado=TRUE intactos em brk_pav_comer."
                    )
                if aplicados_revisao:
                    logger.info(
                        f"Aplicadas {aplicados_revisao} validação(ões)/correção(ões) protegida(s) via rpa_pav_revisoes."
                    )

                # 3. Limpeza idempotente APENAS das linhas NÃO validadas nas datas envolvidas
                for d in datas_processadas:
                    logger.info(f"Limpando registros não validados de brk_pav_comer para data: {d}...")
                    cur.execute(
                        "DELETE FROM brk_pav_comer WHERE data = %s AND COALESCE(validado, FALSE) = FALSE;",
                        (d,),
                    )

                # 4. Inserção em lote (coluna 'total' é GENERATED ALWAYS AS (metragem * valor))
                if records_to_insert:
                    insert_sql = """
                        INSERT INTO brk_pav_comer (
                            recurso, data, cdc_matricula, ordem_servico, status_atividade,
                            inicio_fim, habilidade_trabalho, metragem, valor,
                            observacao, atualizado_em, validado
                        ) VALUES %s
                    """
                    logger.info(f"Inserindo {len(records_to_insert)} registros em brk_pav_comer...")
                    execute_values(cur, insert_sql, records_to_insert, page_size=500)

        total_final = len(records_to_insert) + pulados_validados
        logger.info(
            f"Sucesso! {len(records_to_insert)} inseridos + {pulados_validados} validados preservados em brk_pav_comer."
        )
        try:
            removidos = cls.limpar_prints_validados()
            if removidos:
                logger.info(f"Limpeza automática: {removidos} print(s) de OSs já validadas removido(s).")
        except Exception as e:
            logger.warning(f"Falha na limpeza automática de prints: {e}")
        return total_final

    @staticmethod
    def sanitizar_os_print(ordem_servico: str) -> str:
        """Sanitiza o número da OS para uso seguro como nome de arquivo PNG."""
        return re.sub(r"[^A-Za-z0-9_-]", "", (ordem_servico or "").strip())

    @classmethod
    def caminho_print_pavimento(cls, ordem_servico: str) -> Optional[Path]:
        """Retorna o caminho completo do print PNG de uma OS (ou None se OS inválida)."""
        slug = cls.sanitizar_os_print(ordem_servico)
        if not slug:
            return None
        PRINTS_PAV_DIR.mkdir(parents=True, exist_ok=True)
        caminho = (PRINTS_PAV_DIR / f"{slug}.png").resolve()
        if caminho.parent != PRINTS_PAV_DIR.resolve():
            return None
        return caminho

    @classmethod
    def existe_print_pavimento(cls, ordem_servico: str) -> bool:
        """Indica se existe print salvo em disco para a OS informada."""
        caminho = cls.caminho_print_pavimento(ordem_servico)
        return bool(caminho and caminho.is_file())

    @classmethod
    def remover_print_pavimento(cls, ordem_servico: str) -> bool:
        """Remove o print PNG da OS se existir."""
        caminho = cls.caminho_print_pavimento(ordem_servico)
        if caminho and caminho.is_file():
            try:
                caminho.unlink()
                return True
            except Exception as e:
                logger.warning(f"Não foi possível remover print da OS {ordem_servico}: {e}")
        return False

    @classmethod
    def obter_os_validadas_pavimento(cls, ordem_servicos: List[str]) -> Set[str]:
        """
        Retorna o conjunto de OSs (dentre as informadas) que já possuem validação
        no banco (brk_pav_comer.validado = TRUE ou rpa_pav_revisoes APROVADO/CORRIGIDO).
        """
        limpas = list({(o or "").strip() for o in ordem_servicos if (o or "").strip()})
        if not limpas:
            return set()

        cls.garantir_tabela_revisoes_pavimento()
        validadas: Set[str] = set()
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT DISTINCT ordem_servico
                    FROM brk_pav_comer
                    WHERE ordem_servico = ANY(%s)
                      AND COALESCE(validado, FALSE) = TRUE
                    UNION
                    SELECT DISTINCT ordem_servico
                    FROM rpa_pav_revisoes
                    WHERE ordem_servico = ANY(%s)
                      AND status_revisao IN ('APROVADO', 'CORRIGIDO');
                    """,
                    (limpas, limpas),
                )
                for (os_val,) in cur.fetchall():
                    if os_val:
                        validadas.add(os_val.strip())
        return validadas

    @classmethod
    def limpar_prints_validados(cls) -> int:
        """
        Varre a pasta de prints e apaga imagens de OSs que já estão validadas no banco,
        mantendo em disco apenas os prints de OSs ainda pendentes de validação.
        """
        if not PRINTS_PAV_DIR.exists():
            return 0

        arquivos = list(PRINTS_PAV_DIR.glob("*.png"))
        if not arquivos:
            return 0

        slug_para_arquivo = {p.stem: p for p in arquivos}
        slugs = list(slug_para_arquivo.keys())

        cls.garantir_tabela_revisoes_pavimento()
        validadas_slugs: Set[str] = set()
        pendentes_slugs: Set[str] = set()

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        p.ordem_servico,
                        BOOL_OR(COALESCE(p.validado, FALSE) OR COALESCE(r.status_revisao, 'PENDENTE') IN ('APROVADO', 'CORRIGIDO')) AS tem_validado,
                        BOOL_OR(NOT (COALESCE(p.validado, FALSE) OR COALESCE(r.status_revisao, 'PENDENTE') IN ('APROVADO', 'CORRIGIDO'))) AS tem_pendente
                    FROM brk_pav_comer p
                    LEFT JOIN rpa_pav_revisoes r ON r.ordem_servico = p.ordem_servico
                    WHERE p.ordem_servico = ANY(%s)
                      AND (LOWER(COALESCE(p.status_atividade, '')) IN ('concluído', 'concluido') OR COALESCE(p.status_atividade, '') = '')
                    GROUP BY p.ordem_servico;
                    """,
                    (slugs,),
                )
                for os_val, tem_val, tem_pend in cur.fetchall():
                    slug = cls.sanitizar_os_print(os_val)
                    if tem_val and not tem_pend:
                        validadas_slugs.add(slug)
                    elif tem_pend:
                        pendentes_slugs.add(slug)

                # Também verifica revisões salvas diretamente em rpa_pav_revisoes
                cur.execute(
                    """
                    SELECT ordem_servico
                    FROM rpa_pav_revisoes
                    WHERE ordem_servico = ANY(%s)
                      AND status_revisao IN ('APROVADO', 'CORRIGIDO');
                    """,
                    (slugs,),
                )
                for (os_val,) in cur.fetchall():
                    slug = cls.sanitizar_os_print(os_val)
                    if slug not in pendentes_slugs:
                        validadas_slugs.add(slug)

        removidos = 0
        for slug in validadas_slugs:
            arq = slug_para_arquivo.get(slug)
            if arq and arq.is_file():
                try:
                    arq.unlink()
                    removidos += 1
                except Exception as e:
                    logger.warning(f"Erro ao remover print validado {arq.name}: {e}")
        return removidos

    _schema_pav_garantido = False

    @classmethod
    def garantir_tabela_revisoes_pavimento(cls):
        """Garante (uma única vez e sem DDL desnecessário) a coluna 'validado' e a tabela rpa_pav_revisoes."""
        if cls._schema_pav_garantido:
            return
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'brk_pav_comer'
                      AND column_name = 'validado';
                    """
                )
                if not cur.fetchone():
                    cur.execute(
                        """
                        ALTER TABLE brk_pav_comer
                        ADD COLUMN IF NOT EXISTS validado BOOLEAN NOT NULL DEFAULT FALSE;
                        """
                    )

                cur.execute("SELECT to_regclass('public.rpa_pav_revisoes');")
                if not cur.fetchone()[0]:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS rpa_pav_revisoes (
                            ordem_servico VARCHAR(64) PRIMARY KEY,
                            status_revisao VARCHAR(20) NOT NULL,
                            metragem_original NUMERIC(12,4),
                            metragem_corrigida NUMERIC(12,4),
                            observacao TEXT,
                            atualizado_em TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
                        );
                        """
                    )
        cls._schema_pav_garantido = True

    @classmethod
    def contar_anomalias_pavimento_recentes(
        cls,
        dias: int = 30,
        limite_passeio: float = 2.0,
        limite_mureta: float = 1.0,
    ) -> int:
        """Conta quantas OS de pavimento fora do padrão estão pendentes de revisão nos últimos N dias."""
        try:
            cls.garantir_tabela_revisoes_pavimento()
            data_corte = get_agora_brt().date() - timedelta(days=dias)
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT COUNT(*)
                        FROM brk_pav_comer p
                        LEFT JOIN rpa_pav_revisoes r ON r.ordem_servico = p.ordem_servico
                        WHERE p.data >= %s
                          AND COALESCE(p.validado, FALSE) = FALSE
                          AND COALESCE(r.status_revisao, 'PENDENTE') = 'PENDENTE'
                          AND UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%VISTORIA%%'
                          AND UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%RETRABALHO%%'
                          AND (
                              (UPPER(COALESCE(p.habilidade_trabalho, '')) LIKE '%%MURETA%%' AND p.metragem >= %s)
                              OR (UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%MURETA%%' AND p.metragem >= %s)
                              OR (
                                  LOWER(COALESCE(p.status_atividade, '')) IN ('concluído', 'concluido')
                                  AND COALESCE(p.metragem, 0) = 0
                              )
                          );
                        """,
                        (data_corte, limite_mureta, limite_passeio),
                    )
                    return int(cur.fetchone()[0] or 0)
        except Exception as e:
            logger.error(f"Erro ao contar anomalias de pavimento: {e}")
            return 0

    @classmethod
    def obter_anomalias_pavimento(
        cls,
        data_inicio: Optional[date] = None,
        data_fim: Optional[date] = None,
        limite_passeio: float = 0.0,
        limite_mureta: float = 0.0,
        incluir_zeradas: bool = True,
        incluir_muito_baixas: bool = False,
        incluir_revisadas: bool = False,
        apenas_com_print: bool = False,
        apenas_concluidas: bool = True,
        busca: str = "",
        limite_linhas: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Retorna registros de brk_pav_comer com metragem fora do padrão (muito alta,
        acima do limite por tipo de serviço, concluída zerada ou muito baixa),
        junto com KPIs e médias de referência do período.
        """
        cls.garantir_tabela_revisoes_pavimento()
        try:
            cls.limpar_prints_validados()
        except Exception as e:
            logger.warning(f"Erro ao sincronizar limpeza de prints: {e}")
        hoje = get_agora_brt().date()
        if data_inicio is None and data_fim is None:
            data_inicio = hoje - timedelta(days=30)
            data_fim = hoje

        where_date = []
        date_params: List[Any] = []
        if data_inicio:
            where_date.append("p.data >= %s")
            date_params.append(data_inicio)
        if data_fim:
            where_date.append("p.data <= %s")
            date_params.append(data_fim)
        date_clause = " AND ".join(where_date) if where_date else "1=1"
        status_concluido_sql = (
            "LOWER(TRIM(COALESCE(p.status_atividade, ''))) IN ('concluído', 'concluido', 'complete')"
        )
        escopo_auditoria = (
            "UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%VISTORIA%%' "
            "AND UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%RETRABALHO%%'"
        )
        if apenas_concluidas:
            escopo_auditoria += f" AND {status_concluido_sql}"
        where_escopo = f"{date_clause} AND {escopo_auditoria}"

        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # 1. Referência estatística do período selecionado (mesmo escopo da auditoria: sem vistoria/retrabalho)
                cur.execute(
                    f"""
                    SELECT
                        COUNT(*) as total_os_periodo,
                        COALESCE(SUM(p.total), 0) as valor_total_periodo,
                        COALESCE(SUM(p.metragem), 0) as metragem_total_periodo,
                        COALESCE(MAX(p.metragem), 0) as maior_metragem,
                        COUNT(*) FILTER (
                            WHERE COALESCE(p.validado, FALSE) = TRUE
                               OR COALESCE(r.status_revisao, 'PENDENTE') IN ('APROVADO', 'CORRIGIDO')
                        ) as total_revisadas,
                        COALESCE(SUM(p.total) FILTER (
                            WHERE COALESCE(p.validado, FALSE) = TRUE
                               OR COALESCE(r.status_revisao, 'PENDENTE') IN ('APROVADO', 'CORRIGIDO')
                        ), 0) as valor_aprovado,
                        COALESCE(SUM(p.metragem) FILTER (
                            WHERE COALESCE(p.validado, FALSE) = TRUE
                               OR COALESCE(r.status_revisao, 'PENDENTE') IN ('APROVADO', 'CORRIGIDO')
                        ), 0) as metragem_aprovada
                    FROM brk_pav_comer p
                    LEFT JOIN rpa_pav_revisoes r ON r.ordem_servico = p.ordem_servico
                    WHERE {where_escopo};
                    """,
                    date_params,
                )
                stats_periodo = dict(cur.fetchone() or {})

                cur.execute(
                    f"""
                    SELECT p.ordem_servico, p.recurso, p.metragem, to_char(p.data, 'DD/MM/YYYY') as data_fmt
                    FROM brk_pav_comer p
                    WHERE {where_escopo}
                    ORDER BY p.metragem DESC NULLS LAST, p.data DESC
                    LIMIT 1;
                    """,
                    date_params,
                )
                top_row = cur.fetchone()

                # Médias por tipo de pavimento (histórico recente/período)
                cur.execute(
                    f"""
                    SELECT
                        CASE
                            WHEN UPPER(COALESCE(p.habilidade_trabalho, '')) LIKE '%%MURETA%%' THEN 'MURETA'
                            WHEN UPPER(COALESCE(p.habilidade_trabalho, '')) LIKE '%%PASSEIO%%' THEN 'PASSEIO'
                            WHEN UPPER(COALESCE(p.habilidade_trabalho, '')) LIKE '%%ASFALTO%%' THEN 'ASFALTO'
                            WHEN UPPER(COALESCE(p.habilidade_trabalho, '')) LIKE '%%PARALELO%%' THEN 'PARALELO'
                            ELSE 'OUTROS'
                        END as tipo,
                        COUNT(*) as qtd,
                        ROUND(AVG(p.metragem)::numeric, 2) as media,
                        ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY p.metragem)::numeric, 2) as mediana,
                        ROUND(MAX(p.metragem)::numeric, 2) as maximo
                    FROM brk_pav_comer p
                    WHERE {date_clause} AND p.metragem > 0
                    GROUP BY 1
                    ORDER BY qtd DESC;
                    """,
                    date_params,
                )
                medias_tipo = [dict(r) for r in cur.fetchall()]

                # 2. Busca registros fora do padrão
                condicoes_anomalia = [
                    "(UPPER(COALESCE(p.habilidade_trabalho, '')) LIKE '%%MURETA%%' AND COALESCE(p.metragem, 0) >= %s)",
                    "(UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%MURETA%%' AND COALESCE(p.metragem, 0) >= %s)",
                ]
                anom_params: List[Any] = [limite_mureta, limite_passeio]

                if incluir_zeradas:
                    condicoes_anomalia.append(
                        f"({status_concluido_sql} AND COALESCE(p.metragem, 0) = 0)"
                    )
                if incluir_muito_baixas:
                    condicoes_anomalia.append(
                        "(UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%MURETA%%' AND p.metragem > 0 AND p.metragem < 0.05)"
                    )

                filtros_extra = [
                    "UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%VISTORIA%%'",
                    "UPPER(COALESCE(p.habilidade_trabalho, '')) NOT LIKE '%%RETRABALHO%%'",
                ]
                if apenas_concluidas:
                    filtros_extra.append(status_concluido_sql)
                if not incluir_zeradas:
                    filtros_extra.append(f"NOT ({status_concluido_sql} AND COALESCE(p.metragem, 0) = 0)")
                filtros_extra.append(f"({' OR '.join(condicoes_anomalia)})")
                query_params: List[Any] = list(date_params) + anom_params

                if not incluir_revisadas:
                    filtros_extra.append("COALESCE(p.validado, FALSE) = FALSE AND COALESCE(r.status_revisao, 'PENDENTE') = 'PENDENTE'")
                else:
                    # Também traz registros que já foram validados/corrigidos no período mesmo que a metragem agora esteja normal
                    filtros_extra[-1] = f"(({filtros_extra[-1]}) OR COALESCE(p.validado, FALSE) = TRUE OR r.status_revisao IN ('APROVADO', 'CORRIGIDO'))"

                if busca and busca.strip():
                    termo = f"%{busca.strip()}%"
                    filtros_extra.append(
                        "(p.ordem_servico ILIKE %s OR p.recurso ILIKE %s OR COALESCE(p.cdc_matricula, '') ILIKE %s OR COALESCE(p.habilidade_trabalho, '') ILIKE %s)"
                    )
                    query_params.extend([termo, termo, termo, termo])

                where_full = f"{date_clause} AND " + " AND ".join(filtros_extra)

                limit_clause = "LIMIT %s" if (limite_linhas is not None and int(limite_linhas) > 0) else ""
                sql_params = query_params + ([int(limite_linhas)] if limit_clause else [])

                cur.execute(
                    f"""
                    SELECT
                        p.id,
                        p.data,
                        to_char(p.data, 'DD/MM/YYYY') as data_formatada,
                        p.recurso,
                        p.cdc_matricula,
                        p.ordem_servico,
                        COALESCE(p.status_atividade, '') as status_atividade,
                        COALESCE(p.inicio_fim, '') as inicio_fim,
                        COALESCE(p.habilidade_trabalho, '') as habilidade_trabalho,
                        COALESCE(p.metragem, 0) as metragem,
                        COALESCE(p.valor, 0) as valor,
                        COALESCE(p.total, 0) as total,
                        COALESCE(p.observacao, '') as observacao,
                        (COALESCE(p.validado, FALSE) OR COALESCE(r.status_revisao, 'PENDENTE') IN ('APROVADO', 'CORRIGIDO')) as validado,
                        CASE
                            WHEN r.status_revisao IS NOT NULL THEN r.status_revisao
                            WHEN COALESCE(p.validado, FALSE) = TRUE THEN 'APROVADO'
                            ELSE 'PENDENTE'
                        END as status_revisao,
                        r.metragem_original,
                        r.metragem_corrigida,
                        COALESCE(r.observacao, '') as observacao_revisao,
                        to_char(r.atualizado_em, 'DD/MM/YYYY HH24:MI') as revisado_em_fmt
                    FROM brk_pav_comer p
                    LEFT JOIN rpa_pav_revisoes r ON r.ordem_servico = p.ordem_servico
                    WHERE {where_full}
                    ORDER BY
                        CASE WHEN (COALESCE(p.validado, FALSE) OR COALESCE(r.status_revisao, 'PENDENTE') IN ('APROVADO', 'CORRIGIDO')) THEN 1 ELSE 0 END,
                        p.metragem DESC,
                        p.data DESC
                    {limit_clause};
                    """,
                    sql_params,
                )
                rows_raw = cur.fetchall()

        registros = []
        criticos = 0
        altos = 0
        zeradas = 0
        muito_baixas = 0
        total_com_print = 0
        valor_risco = Decimal("0.00")
        metragem_risco = Decimal("0.0000")

        for r in rows_raw:
            item = dict(r)
            tem_print = (not bool(item.get("validado"))) and cls.existe_print_pavimento(
                item.get("ordem_servico", "")
            )
            if tem_print:
                total_com_print += 1
            if apenas_com_print and not tem_print:
                continue

            hab_up = (item["habilidade_trabalho"] or "").upper()
            if "MURETA" in hab_up:
                tipo = "MURETA"
                lim_critico = Decimal("10.0")
                lim_alto = Decimal(str(limite_mureta))
            elif "ASFALTO" in hab_up:
                tipo = "ASFALTO"
                lim_critico = Decimal("20.0")
                lim_alto = Decimal(str(limite_passeio))
            elif "PARALELO" in hab_up:
                tipo = "PARALELO"
                lim_critico = Decimal("20.0")
                lim_alto = Decimal(str(limite_passeio))
            elif "PASSEIO" in hab_up:
                tipo = "PASSEIO"
                lim_critico = Decimal("20.0")
                lim_alto = Decimal(str(limite_passeio))
            else:
                tipo = "OUTROS"
                lim_critico = Decimal("20.0")
                lim_alto = Decimal(str(limite_passeio))

            metr = Decimal(str(item["metragem"] or 0))
            st_lower = (item["status_atividade"] or "").strip().lower()
            st_rev = item["status_revisao"]

            if metr >= lim_critico:
                nivel = "CRITICO"
                motivo = f"Metragem crítica (>= {lim_critico:g} m²) — provável erro de digitação/cm"
                if st_rev == "PENDENTE":
                    criticos += 1
            elif st_lower in ("concluído", "concluido", "complete") and metr == 0:
                nivel = "ZERADA"
                motivo = "OS concluída com metragem zerada (0 m²)"
                if st_rev == "PENDENTE":
                    zeradas += 1
            elif metr >= lim_alto:
                nivel = "ALTO"
                motivo = f"Acima do padrão de {tipo.title()} (>= {lim_alto:g} m²)"
                if st_rev == "PENDENTE":
                    altos += 1
            elif tipo != "MURETA" and Decimal("0") < metr < Decimal("0.05"):
                nivel = "MUITO_BAIXA"
                motivo = "Metragem muito baixa (< 0,05 m²) — verificar vírgula"
                if st_rev == "PENDENTE":
                    muito_baixas += 1
            else:
                nivel = "REVISADO"
                motivo = "Registro já revisado/corrigido no período"

            if st_rev == "PENDENTE":
                valor_risco += Decimal(str(item["total"] or 0))
                metragem_risco += metr

            item["tipo_pavimento"] = tipo
            item["nivel_alerta"] = nivel
            item["motivo_alerta"] = motivo
            item["tem_print"] = tem_print
            registros.append(item)

        return {
            "filtros": {
                "data_inicio": data_inicio.isoformat() if data_inicio else "",
                "data_fim": data_fim.isoformat() if data_fim else "",
                "limite_passeio": limite_passeio,
                "limite_mureta": limite_mureta,
                "incluir_zeradas": incluir_zeradas,
                "incluir_muito_baixas": incluir_muito_baixas,
                "incluir_revisadas": incluir_revisadas,
                "apenas_com_print": apenas_com_print,
                "apenas_concluidas": apenas_concluidas,
                "busca": busca,
            },
            "resumo": {
                "total_alertas_pendentes": criticos + altos + zeradas + muito_baixas,
                "total_com_print": total_com_print,
                "criticos": criticos,
                "altos": altos,
                "zeradas": zeradas,
                "muito_baixas": muito_baixas,
                "valor_total_periodo": float(stats_periodo.get("valor_total_periodo") or 0),
                "valor_risco": float(valor_risco),
                "valor_aprovado": float(stats_periodo.get("valor_aprovado") or 0),
                "metragem_total_periodo": float(stats_periodo.get("metragem_total_periodo") or 0),
                "metragem_risco": float(metragem_risco),
                "metragem_aprovada": float(stats_periodo.get("metragem_aprovada") or 0),
                "total_os_periodo": int(stats_periodo.get("total_os_periodo") or 0),
                "total_revisadas": int(stats_periodo.get("total_revisadas") or 0),
                "maior_metragem": float(top_row["metragem"]) if top_row else 0.0,
                "maior_os": top_row["ordem_servico"] if top_row else "-",
                "maior_equipe": top_row["recurso"] if top_row else "-",
                "maior_data": top_row["data_fmt"] if top_row else "-",
            },
            "medias_tipo": medias_tipo,
            "registros": registros,
        }

    @classmethod
    def salvar_revisao_pavimento(
        cls,
        ordem_servico: str,
        status_revisao: str,
        metragem_corrigida: Optional[Any] = None,
        observacao: str = "",
        registro_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Registra aprovação ou correção manual de metragem em rpa_pav_revisoes
        e, quando CORRIGIDO, atualiza imediatamente brk_pav_comer.
        """
        cls.garantir_tabela_revisoes_pavimento()
        os_num = (ordem_servico or "").strip()
        status_norm = (status_revisao or "").strip().upper()
        if not os_num:
            raise ValueError("Ordem de Serviço é obrigatória.")
        if status_norm not in ("APROVADO", "CORRIGIDO", "PENDENTE"):
            raise ValueError("Status de revisão inválido. Use APROVADO, CORRIGIDO ou PENDENTE.")

        metr_dec = None
        if status_norm == "CORRIGIDO":
            metr_dec = DataParser.parse_decimal(metragem_corrigida)
            if metr_dec is None or metr_dec < 0:
                raise ValueError("Metragem corrigida inválida.")

        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                if status_norm == "PENDENTE":
                    cur.execute("DELETE FROM rpa_pav_revisoes WHERE ordem_servico = %s;", (os_num,))
                    if registro_id:
                        cur.execute(
                            "UPDATE brk_pav_comer SET validado = FALSE, atualizado_em = %s WHERE id = %s AND ordem_servico = %s;",
                            (get_agora_brt(), registro_id, os_num),
                        )
                    else:
                        cur.execute(
                            "UPDATE brk_pav_comer SET validado = FALSE, atualizado_em = %s WHERE ordem_servico = %s;",
                            (get_agora_brt(), os_num),
                        )
                    return {"sucesso": True, "mensagem": f"OS {os_num} reaberta como pendente (validado = FALSE)."}

                # Busca metragem atual para registrar histórico original
                if registro_id:
                    cur.execute(
                        "SELECT id, metragem FROM brk_pav_comer WHERE id = %s AND ordem_servico = %s;",
                        (registro_id, os_num),
                    )
                else:
                    cur.execute(
                        "SELECT id, metragem FROM brk_pav_comer WHERE ordem_servico = %s ORDER BY metragem DESC LIMIT 1;",
                        (os_num,),
                    )
                atual = cur.fetchone()
                metr_orig = atual["metragem"] if atual else None
                metr_salva = metr_dec if status_norm == "CORRIGIDO" else metr_orig

                cur.execute(
                    """
                    INSERT INTO rpa_pav_revisoes (
                        ordem_servico, status_revisao, metragem_original, metragem_corrigida, observacao, atualizado_em
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (ordem_servico) DO UPDATE SET
                        status_revisao = EXCLUDED.status_revisao,
                        metragem_original = COALESCE(rpa_pav_revisoes.metragem_original, EXCLUDED.metragem_original),
                        metragem_corrigida = EXCLUDED.metragem_corrigida,
                        observacao = EXCLUDED.observacao,
                        atualizado_em = EXCLUDED.atualizado_em;
                    """,
                    (os_num, status_norm, metr_orig, metr_salva, (observacao or "").strip(), get_agora_brt()),
                )

                linhas_atualizadas = 0
                novo_total = None
                if status_norm == "CORRIGIDO" and metr_dec is not None:
                    if registro_id:
                        cur.execute(
                            """
                            UPDATE brk_pav_comer
                            SET metragem = %s, validado = TRUE, atualizado_em = %s
                            WHERE id = %s AND ordem_servico = %s
                            RETURNING total;
                            """,
                            (metr_dec, get_agora_brt(), registro_id, os_num),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE brk_pav_comer
                            SET metragem = %s, validado = TRUE, atualizado_em = %s
                            WHERE ordem_servico = %s
                              AND (LOWER(COALESCE(status_atividade, '')) IN ('concluído', 'concluido') OR COALESCE(status_atividade, '') = '')
                            RETURNING total;
                            """,
                            (metr_dec, get_agora_brt(), os_num),
                        )
                    ret = cur.fetchall()
                    linhas_atualizadas = len(ret)
                    if ret:
                        novo_total = float(ret[0]["total"])
                elif status_norm == "APROVADO":
                    if registro_id:
                        cur.execute(
                            """
                            UPDATE brk_pav_comer
                            SET validado = TRUE, atualizado_em = %s
                            WHERE id = %s AND ordem_servico = %s;
                            """,
                            (get_agora_brt(), registro_id, os_num),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE brk_pav_comer
                            SET validado = TRUE, atualizado_em = %s
                            WHERE ordem_servico = %s
                              AND (LOWER(COALESCE(status_atividade, '')) IN ('concluído', 'concluido') OR COALESCE(status_atividade, '') = '');
                            """,
                            (get_agora_brt(), os_num),
                        )
                    linhas_atualizadas = cur.rowcount

        cls.remover_print_pavimento(os_num)

        if status_norm == "CORRIGIDO":
            return {
                "sucesso": True,
                "mensagem": f"OS {os_num} corrigida para {metr_dec:.2f} m² e marcada como Validada (protegida contra sobrescrita).",
                "linhas_atualizadas": linhas_atualizadas,
                "novo_total": novo_total,
            }
        return {
            "sucesso": True,
            "mensagem": f"OS {os_num} marcada como Validada / OK (protegida contra sobrescrita).",
            "linhas_atualizadas": linhas_atualizadas,
        }

    @classmethod
    def registrar_execucao(
        cls,
        data_alvo: date,
        modulo: str,
        status: str,
        fiscalizacao_linhas: int,
        hidrometria_linhas: int,
        correcoes_linhas: int,
        detalhes_correcoes: list,
        duracao_segundos: float,
        origem: str = "agendado",
        mensagem: str = "",
        pavimento_comercial_linhas: int = 0
    ):
        """Registra a auditoria da execução na tabela rpa_execucoes_log."""
        try:
            import json
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO rpa_execucoes_log (
                            data_execucao, data_alvo, modulo, status, fiscalizacao_linhas,
                            hidrometria_linhas, pavimento_comercial_linhas, correcoes_linhas,
                            detalhes_correcoes, duracao_segundos, origem, mensagem
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """, (
                        get_agora_brt(), data_alvo, modulo, status, fiscalizacao_linhas,
                        hidrometria_linhas, pavimento_comercial_linhas, correcoes_linhas,
                        json.dumps(detalhes_correcoes or []), duracao_segundos, origem, mensagem
                    ))
        except Exception as e:
            logger.error(f"Erro ao registrar execução em rpa_execucoes_log: {e}")

    @classmethod
    def obter_resumo_dashboard(cls) -> Dict[str, Any]:
        """Recupera histórico e contadores para exibição no Dashboard Web."""
        try:
            with get_db_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("""
                        SELECT id,
                               to_char(data_execucao, 'DD/MM/YYYY HH24:MI:SS') as execucao_formatada,
                               to_char(data_alvo, 'DD/MM/YYYY') as data_alvo_formatada,
                               data_execucao, data_alvo, modulo, status, fiscalizacao_linhas,
                               hidrometria_linhas,
                               COALESCE(pavimento_comercial_linhas, 0) as pavimento_comercial_linhas,
                               correcoes_linhas, detalhes_correcoes,
                               round(duracao_segundos::numeric, 1) as duracao, origem, mensagem
                        FROM rpa_execucoes_log
                        ORDER BY data_execucao DESC LIMIT 30;
                    """)
                    historico = cur.fetchall()

                    cur.execute("""
                        SELECT
                            COALESCE(SUM(fiscalizacao_linhas), 0) as total_fiscalizacao,
                            COALESCE(SUM(hidrometria_linhas), 0) as total_hidrometria,
                            COALESCE(SUM(COALESCE(pavimento_comercial_linhas, 0)), 0) as total_pavimento_comercial,
                            COALESCE(SUM(correcoes_linhas), 0) as total_correcoes,
                            COUNT(*) as total_execucoes
                        FROM rpa_execucoes_log;
                    """)
                    totais = cur.fetchone()

                    cur.execute("SELECT count(*) as total FROM brk_fiscalizacao;")
                    total_banco_fisc = cur.fetchone()["total"]
                    cur.execute("SELECT count(*) as total FROM brk_hidrometro;")
                    total_banco_hidro = cur.fetchone()["total"]
                    cur.execute("SELECT count(*) as total FROM brk_pav_comer;")
                    total_banco_pav = cur.fetchone()["total"]

            anomalias_pav = cls.contar_anomalias_pavimento_recentes(dias=30)
            return {
                "historico": [dict(r) for r in historico],
                "totais": dict(totais) if totais else {},
                "banco_atual": {
                    "fiscalizacao": total_banco_fisc,
                    "hidrometria": total_banco_hidro,
                    "pavimento_comercial": total_banco_pav
                },
                "anomalias_pavimento_recentes": anomalias_pav,
            }
        except Exception as e:
            logger.error(f"Erro ao obter resumo para o dashboard: {e}")
            return {
                "historico": [],
                "totais": {},
                "banco_atual": {"fiscalizacao": 0, "hidrometria": 0, "pavimento_comercial": 0},
                "anomalias_pavimento_recentes": 0,
            }

