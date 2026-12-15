import os
import sys
import time
import logging
import argparse
from datetime import datetime, date, timedelta

from src.config import FUSO_BRT, get_agora_brt, brt_converter
from main import run

logging.Formatter.converter = staticmethod(brt_converter)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [SCHEDULER] %(message)s"
)
logger = logging.getLogger("Scheduler-BRK")

# Horários configurados (Horário local de Brasília / máquina)
HORARIOS_PARCIAIS = [
    (9, 0),
    (10, 0),
    (11, 0),
    (12, 0),
    (13, 0),
    (14, 0),
    (15, 0),
    (16, 0),
    (17, 0),
    (18, 0),
]
HORARIO_DEFINITIVA = (1, 0)


def executar_parcial(modulo: str = "all") -> bool:
    """
    Executa a coleta parcial do dia corrente (HOJE).
    Substitui (dropa e reinsere) os dados do dia corrente nas tabelas.
    """
    hoje_str = get_agora_brt().date().strftime("%d/%m/%Y")
    logger.info("=" * 60)
    logger.info(f"DISPARANDO ROTINA PARCIAL | Data Alvo: {hoje_str} (HOJE)")
    logger.info("=" * 60)
    return run(data_str="hoje", modulo=modulo, origem="parcial")


def executar_definitiva(modulo: str = "all") -> bool:
    """
    Executa a coleta definitiva do dia anterior (ONTEM).
    Substitui (dropa e reinsere) os dados do dia anterior nas tabelas.
    """
    ontem = get_agora_brt().date() - timedelta(days=1)
    ontem_str = ontem.strftime("%d/%m/%Y")
    logger.info("=" * 60)
    logger.info(f"DISPARANDO ROTINA DEFINITIVA | Data Alvo: {ontem_str} (ONTEM)")
    logger.info("=" * 60)
    return run(data_str="ontem", modulo=modulo, origem="definitiva")


def modo_daemon(modulo: str = "all"):
    """
    Loop contínuo que monitora o relógio e dispara as rotinas nos horários exatos:
    - 09:00 às 18:00 (a cada 1h): Parcial de Hoje
    - 01:00: Definitiva de Ontem
    """
    logger.info("Iniciando serviço scheduler BRK em segundo plano...")
    logger.info(f"Horários das Parciais (HOJE): {', '.join([f'{h:02d}:{m:02d}' for h, m in HORARIOS_PARCIAIS])}")
    logger.info(f"Horário da Definitiva (ONTEM): {HORARIO_DEFINITIVA[0]:02d}:{HORARIO_DEFINITIVA[1]:02d}")

    ultimo_disparo = None

    while True:
        agora = get_agora_brt()
        chave_minuto = (agora.year, agora.month, agora.day, agora.hour, agora.minute)

        # Evita disparar duas vezes dentro do mesmo minuto
        if chave_minuto != ultimo_disparo:
            # 1. Checa se é horário de Definitiva (01:00)
            if (agora.hour, agora.minute) == HORARIO_DEFINITIVA:
                logger.info("Horário da Definitiva atingido (01:00)!")
                ultimo_disparo = chave_minuto
                try:
                    executar_definitiva(modulo=modulo)
                except Exception as e:
                    logger.error(f"Erro ao executar rotina definitiva: {e}", exc_info=True)

            # 2. Checa se é horário de Parcial (09:00 às 18:00)
            elif (agora.hour, agora.minute) in HORARIOS_PARCIAIS:
                logger.info(f"Horário de Parcial atingido ({agora.hour:02d}:{agora.minute:02d})!")
                ultimo_disparo = chave_minuto
                try:
                    executar_parcial(modulo=modulo)
                except Exception as e:
                    logger.error(f"Erro ao executar rotina parcial: {e}", exc_info=True)

        time.sleep(15)  # Checa a cada 15 segundos


def main():
    parser = argparse.ArgumentParser(description="Scheduler de Rotinas BRK (Parciais e Definitiva)")
    parser.add_argument(
        "--modo",
        choices=["daemon", "parcial", "definitiva"],
        default="daemon",
        help="Modo de operação: 'daemon' (fica rodando nos horários), 'parcial' (roda parcial de hoje agora), 'definitiva' (roda definitiva de ontem agora)."
    )
    parser.add_argument(
        "--modulo",
        choices=["all", "fiscalizacao", "hidrometria", "pavimento_comercial"],
        default="all",
        help="Módulo alvo (padrão: all)"
    )
    args = parser.parse_args()

    if args.modo == "parcial":
        sucesso = executar_parcial(modulo=args.modulo)
        sys.exit(0 if sucesso else 1)
    elif args.modo == "definitiva":
        sucesso = executar_definitiva(modulo=args.modulo)
        sys.exit(0 if sucesso else 1)
    else:
        modo_daemon(modulo=args.modulo)


if __name__ == "__main__":
    main()
