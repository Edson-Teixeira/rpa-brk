import sys
import os
import csv
import time
import argparse
import logging
from datetime import datetime, timedelta, date

from src.config import CLOUD_SYNC_ENABLED, FUSO_BRT, get_agora_brt, brt_converter
from src.cloud_sync import CloudSyncService
from src.database import DatabaseService, DataParser

logging.Formatter.converter = staticmethod(brt_converter)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("RPA-BRK")


def run(data_str: str = None, modulo: str = "all", origem: str = "agendado") -> bool:
    # Se nenhuma data informada, usa D-1 (ontem)
    hoje = get_agora_brt()
    if not data_str:
        ontem = hoje - timedelta(days=1)
        data_alvo_date = ontem.date()
    else:
        val_lower = str(data_str).strip().lower()
        if val_lower in ("hoje", "today", "d0", "d-0"):
            data_alvo_date = hoje.date()
        elif val_lower in ("ontem", "yesterday", "d1", "d-1"):
            data_alvo_date = (hoje - timedelta(days=1)).date()
        else:
            parsed = DataParser.parse_date(data_str)
            if parsed:
                data_alvo_date = parsed
            else:
                try:
                    data_alvo_date = date(hoje.year, hoje.month, int(data_str))
                except Exception:
                    data_alvo_date = date.today()

    tempo_inicio = time.time()
    logger.info("=" * 60)
    logger.info(f"INICIANDO PIPELINE BRK | Data Alvo: {data_alvo_date} | Módulo: {modulo} | Origem: {origem}")
    logger.info("=" * 60)

    if modulo == "sync":
        res_sync = CloudSyncService.sincronizar_tudo()
        tabs = res_sync.get("tabelas", {})
        DatabaseService.registrar_execucao(
            data_alvo=hoje.date(),
            modulo="sync",
            status="SUCESSO" if res_sync.get("sucesso") else "FALHA",
            fiscalizacao_linhas=int(tabs.get("brk_fiscalizacao", {}).get("linhas_destino", 0)),
            hidrometria_linhas=int(tabs.get("brk_hidrometro", {}).get("linhas_destino", 0)),
            pavimento_comercial_linhas=int(tabs.get("brk_pav_comer", {}).get("linhas_destino", 0)),
            correcoes_linhas=0,
            detalhes_correcoes=[],
            duracao_segundos=time.time() - tempo_inicio,
            origem=origem,
            mensagem=res_sync.get("mensagem", ""),
        )
        return bool(res_sync.get("sucesso"))

    from src.browser import get_driver
    from src.auth import AuthService
    from src.modules.fiscalizacao import FiscalizacaoModule
    from src.modules.hidrometria import HidrometriaModule
    from src.modules.pavimento_comercial import PavimentoComercialModule

    driver = None
    auth = None
    resultados = {}

    try:
        driver = get_driver()
        auth = AuthService(driver)

        # 1. Autenticação no Oracle Field Service
        if not auth.login():
            logger.error("Falha irrecuperável na autenticação.")
            DatabaseService.registrar_execucao(
                data_alvo=data_alvo_date,
                modulo=modulo,
                status="FALHA",
                fiscalizacao_linhas=0,
                hidrometria_linhas=0,
                correcoes_linhas=0,
                detalhes_correcoes=[],
                duracao_segundos=time.time() - tempo_inicio,
                origem=origem,
                mensagem="Falha na autenticação do portal BRK."
            )
            return False

        # 2. Módulo de Fiscalização
        if modulo in ("all", "fiscalizacao"):
            logger.info("\n--- [1/3] PROCESSANDO FISCALIZAÇÃO ---")
            fisc = FiscalizacaoModule(driver)
            csv_fisc = fisc.exportar_base(dia_alvo=data_alvo_date, nome_base="FISCALIZAÇÃO TERCEIROS - BASE ETA")
            if csv_fisc and os.path.exists(csv_fisc):
                res_enriq_fisc = HidrometriaModule.verificar_e_atualizar_csv(csv_fisc, driver=driver)
                rows_fisc = res_enriq_fisc.get("rows")
                if not rows_fisc:
                    with open(csv_fisc, mode="r", encoding="utf-8-sig", errors="replace") as f:
                        rows_fisc = list(csv.DictReader(f))
                total_salvo = DatabaseService.salvar_fiscalizacao(rows_fisc, data_alvo=data_alvo_date)
                resultados["fiscalizacao"] = {
                    "arquivo": csv_fisc,
                    "total_exportado": len(rows_fisc),
                    "sem_habilidade_inicial": res_enriq_fisc.get("sem_habilidade", 0),
                    "preenchidos": res_enriq_fisc.get("preenchidos", 0),
                    "detalhes": res_enriq_fisc.get("detalhes", []),
                    "total_banco": total_salvo
                }
            else:
                logger.error("Falha na exportação de Fiscalização.")
                resultados["fiscalizacao"] = {"erro": "Falha na exportação", "total_banco": 0}

        # 3. Módulo de Hidrometria
        if modulo in ("all", "hidrometria"):
            logger.info("\n--- [2/3] PROCESSANDO HIDROMETRIA ---")
            hidro = HidrometriaModule(driver)
            csv_hidro = hidro.exportar_base(dia_alvo=data_alvo_date, nome_base="HIDROMETRIA - BASE ETA")
            if csv_hidro and os.path.exists(csv_hidro):
                res_enriquecimento = HidrometriaModule.verificar_e_atualizar_csv(csv_hidro, driver=driver)
                rows_hidro = res_enriquecimento.get("rows")
                if not rows_hidro:
                    with open(csv_hidro, mode="r", encoding="utf-8-sig", errors="replace") as f:
                        rows_hidro = list(csv.DictReader(f))
                
                total_salvo = DatabaseService.salvar_hidrometro(rows_hidro, data_alvo=data_alvo_date)
                resultados["hidrometria"] = {
                    "arquivo": csv_hidro,
                    "total_exportado": len(rows_hidro),
                    "sem_habilidade_inicial": res_enriquecimento.get("sem_habilidade", 0),
                    "preenchidos": res_enriquecimento.get("preenchidos", 0),
                    "detalhes": res_enriquecimento.get("detalhes", []),
                    "total_banco": total_salvo
                }
            else:
                logger.error("Falha na exportação de Hidrometria.")
                resultados["hidrometria"] = {"erro": "Falha na exportação", "total_banco": 0}

        # 4. Módulo de Pavimento Comercial
        if modulo in ("all", "pavimento_comercial"):
            logger.info("\n--- [3/3] PROCESSANDO PAVIMENTO COMERCIAL ---")
            pav = PavimentoComercialModule(driver)
            csv_pav = pav.exportar_base(dia_alvo=data_alvo_date)
            if csv_pav and os.path.exists(csv_pav):
                res_pav = pav.enriquecer_csv_com_metragem(csv_pav, data_alvo=data_alvo_date)
                rows_pav = res_pav.get("rows") or []
                total_salvo_pav = DatabaseService.salvar_pavimento_comercial(rows_pav, data_alvo=data_alvo_date)
                resultados["pavimento_comercial"] = {
                    "arquivo_download": res_pav.get("arquivo_download"),
                    "arquivo_saida": res_pav.get("arquivo_saida"),
                    "total_exportado": res_pav.get("total", 0),
                    "concluidas": res_pav.get("concluidas", 0),
                    "metragens_coletadas": res_pav.get("coletadas", 0),
                    "falhas": res_pav.get("falhas", 0),
                    "total_banco": total_salvo_pav,
                }
            else:
                logger.error("Falha na exportação de Pavimento Comercial.")
                resultados["pavimento_comercial"] = {"erro": "Falha na exportação", "total_banco": 0}

        modulos_com_erro = [
            k for k, v in resultados.items() if isinstance(v, dict) and v.get("erro")
        ]
        modulos_executados = list(resultados.keys())
        if not modulos_com_erro:
            status_final = "SUCESSO"
            mensagem_final = "Pipeline concluído com sucesso."
        elif len(modulos_com_erro) < len(modulos_executados):
            status_final = "PARCIAL"
            mensagem_final = f"Falha parcial na exportação: {', '.join(modulos_com_erro)}."
        else:
            status_final = "FALHA"
            mensagem_final = f"Falha na exportação de todos os módulos: {', '.join(modulos_com_erro)}."

        logger.info("=" * 60)
        if status_final == "SUCESSO":
            logger.info("PIPELINE CONCLUÍDO COM SUCESSO!")
        else:
            logger.warning(f"PIPELINE FINALIZADO COM STATUS {status_final}: {mensagem_final}")
        for k, v in resultados.items():
            logger.info(f"[{k.upper()}]: {v}")
        logger.info("=" * 60)

        # Libera sessão BRK e fecha navegador antes de sincronizar com a nuvem
        if auth:
            try:
                auth.logout()
            except Exception:
                pass
            auth = None
        if driver:
            try:
                driver.quit()
                logger.info("Navegador finalizado com sucesso.")
            except Exception:
                pass
            driver = None

        # Etapa final: Sincronização com PostgreSQL na nuvem (via túnel SSH)
        if CLOUD_SYNC_ENABLED and CloudSyncService.is_configured() and status_final in ("SUCESSO", "PARCIAL"):
            logger.info("\n--- [ETAPA FINAL] SINCRONIZANDO BASES COM A NUVEM ---")
            try:
                res_sync = CloudSyncService.sincronizar_tudo()
                if res_sync.get("sucesso"):
                    mensagem_final += f" | Sync Nuvem: OK ({res_sync.get('total_linhas', 0)} linhas em {res_sync.get('duracao_segundos', 0)}s)"
                else:
                    logger.warning(f"Falha no Sync Nuvem (coleta local preservada): {res_sync.get('mensagem')}")
                    mensagem_final += f" | Sync Nuvem: FALHA ({res_sync.get('mensagem')})"
            except Exception as sync_err:
                logger.error(f"Erro inesperado no Sync Nuvem (coleta local preservada): {sync_err}", exc_info=True)
                mensagem_final += f" | Sync Nuvem: FALHA ({sync_err})"

        # Auditoria e histórico no banco de dados
        duracao = time.time() - tempo_inicio
        linhas_fisc = resultados.get("fiscalizacao", {}).get("total_banco", 0)
        linhas_hidro = resultados.get("hidrometria", {}).get("total_banco", 0)
        linhas_pav = resultados.get("pavimento_comercial", {}).get("total_banco", 0)
        preenchidos_fisc = resultados.get("fiscalizacao", {}).get("preenchidos", 0)
        preenchidos_hidro = resultados.get("hidrometria", {}).get("preenchidos", 0)
        preenchidos = preenchidos_fisc + preenchidos_hidro
        detalhes = (
            resultados.get("fiscalizacao", {}).get("detalhes", [])
            + resultados.get("hidrometria", {}).get("detalhes", [])
        )

        DatabaseService.registrar_execucao(
            data_alvo=data_alvo_date,
            modulo=modulo,
            status=status_final,
            fiscalizacao_linhas=linhas_fisc,
            hidrometria_linhas=linhas_hidro,
            pavimento_comercial_linhas=linhas_pav,
            correcoes_linhas=preenchidos,
            detalhes_correcoes=detalhes,
            duracao_segundos=duracao,
            origem=origem,
            mensagem=mensagem_final
        )
        return status_final == "SUCESSO"

    except Exception as e:
        logger.error(f"Erro inesperado durante a execução: {e}", exc_info=True)
        duracao = time.time() - tempo_inicio
        linhas_fisc = resultados.get("fiscalizacao", {}).get("total_banco", 0)
        linhas_hidro = resultados.get("hidrometria", {}).get("total_banco", 0)
        linhas_pav = resultados.get("pavimento_comercial", {}).get("total_banco", 0)
        preenchidos = (
            resultados.get("fiscalizacao", {}).get("preenchidos", 0)
            + resultados.get("hidrometria", {}).get("preenchidos", 0)
        )
        detalhes = (
            resultados.get("fiscalizacao", {}).get("detalhes", [])
            + resultados.get("hidrometria", {}).get("detalhes", [])
        )
        DatabaseService.registrar_execucao(
            data_alvo=data_alvo_date,
            modulo=modulo,
            status="FALHA",
            fiscalizacao_linhas=linhas_fisc,
            hidrometria_linhas=linhas_hidro,
            pavimento_comercial_linhas=linhas_pav,
            correcoes_linhas=preenchidos,
            detalhes_correcoes=detalhes,
            duracao_segundos=duracao,
            origem=origem,
            mensagem=str(e)
        )
        return False
    finally:
        if auth:
            try:
                auth.logout()
            except Exception:
                pass
        if driver:
            try:
                driver.quit()
                logger.info("Navegador finalizado com sucesso.")
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(description="Automação BRK - Fiscalização, Hidrometria e Pavimento Comercial")
    parser.add_argument("--data", "-d", help="Dia ou data alvo (ex: hoje, ontem, 19, 19/11, 2026-11-19). Padrão: D-1", default=None)
    parser.add_argument("--modulo", "-m", choices=["all", "fiscalizacao", "hidrometria", "pavimento_comercial", "sync"], default="all", help="Módulo a executar")
    parser.add_argument("--origem", "-o", default="agendado", help="Origem/tipo da execução (ex: parcial, definitiva, manual)")
    args = parser.parse_args()

    sucesso = run(data_str=args.data, modulo=args.modulo, origem=args.origem)
    sys.exit(0 if sucesso else 1)


if __name__ == "__main__":
    main()
