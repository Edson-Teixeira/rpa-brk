import time
import os
import csv
import logging
from typing import Optional, List, Dict
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from src.config import DOWNLOAD_DIR
from src.database import DatabaseService
from src.modules.fiscalizacao import FiscalizacaoModule

logger = logging.getLogger(__name__)


class HidrometriaModule:
    """Módulo responsável pelas operações da base de Hidrometria."""

    def __init__(self, driver):
        self.driver = driver
        self.wait = WebDriverWait(driver, 20)
        self.base_helper = FiscalizacaoModule(driver)

    def exportar_base(self, dia_alvo: str = "18", nome_base: str = "HIDROMETRIA - BASE ETA") -> Optional[str]:
        """
        Navega até a data desejada, seleciona a base de hidrometria e exporta o CSV.
        """
        logger.info(f"Iniciando exportação da base '{nome_base}' para o dia {dia_alvo}...")
        if not self.base_helper.ajustar_data(dia_alvo):
            logger.error("Falha ao ajustar data.")
            return None

        if not self.base_helper.selecionar_equipe_ou_base(nome_base):
            logger.error(f"Falha ao selecionar base '{nome_base}'.")
            return None

        time.sleep(3)
        return self.base_helper.exportar_atividades()

    def alternar_para_modo_lista(self) -> bool:
        """Clica no botão de exibição em lista na barra de ferramentas superior."""
        logger.info("Alternando visualização para Modo Lista...")
        btns = self.driver.find_elements(By.XPATH, "//button[@title='Exibição em Lista' or @aria-label='Exibição em Lista']")
        for b in btns:
            if b.is_displayed():
                try:
                    b.click()
                except Exception:
                    self.driver.execute_script("arguments[0].click();", b)
                time.sleep(3)
                return True
        logger.warning("Botão 'Exibição em Lista' não localizado ou já selecionado.")
        return False

    def coletar_habilidade_da_os(self, os_numero: str, nome_equipe: str = "") -> Optional[str]:
        """
        Localiza a equipe, abre o modo lista, entra na OS especificada,
        extrai o campo 'Habilidade de Trabalho' (data-label='activity_workskills') e retorna ao console.
        """
        logger.info(f"Buscando Habilidade de Trabalho para a OS: {os_numero} (Equipe: {nome_equipe})...")

        # 1. Seleciona a equipe se informada
        if nome_equipe:
            self.base_helper.selecionar_equipe_ou_base(nome_equipe)
            time.sleep(2)

        # 2. Garante modo lista
        self.alternar_para_modo_lista()
        time.sleep(3)

        # 3. Localiza e clica na OS com espera ativa
        os_limpa = os_numero.strip()
        os_elems = []
        for _ in range(10):
            os_elems = self.driver.find_elements(By.XPATH, f"//*[contains(text(), '{os_limpa}')]")
            if os_elems:
                break
            time.sleep(1)

        if not os_elems:
            logger.warning(f"OS '{os_limpa}' não visível na lista atual.")
            return None

        alvo = None
        for el in os_elems:
            if el.is_displayed():
                alvo = el
                break
        if not alvo:
            alvo = os_elems[0]

        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", alvo)
        time.sleep(1)
        try:
            alvo.click()
        except Exception:
            self.driver.execute_script("arguments[0].click();", alvo)

        time.sleep(4)

        # 4. Extrai o campo data-label='activity_workskills'
        habilidade = ""
        skills_elems = self.driver.find_elements(By.XPATH, "//*[@data-label='activity_workskills']")
        for el in skills_elems:
            txt = el.text.strip()
            if txt:
                habilidade = txt
                logger.info(f"Habilidade encontrada via data-label: '{habilidade}'")
                break

        # Fallback 1: se não preenchido no data-label, tenta container do label
        if not habilidade:
            labels = self.driver.find_elements(By.XPATH, "//label[contains(text(), 'Habilidade de Trabalho')]")
            if labels:
                try:
                    container = labels[0].find_element(By.XPATH, "../..")
                    txt = container.text.replace("Habilidade de Trabalho", "").strip()
                    if txt:
                        habilidade = txt
                except Exception:
                    pass

        # Fallback 2: composição automática através de 'Informação Adicional 1, 2, 3, 7, 8'
        if not habilidade:
            infos = {}
            for campo in ["Tipo de Atividade", "Informação Adicional 1", "Informação Adicional 2", "Informação Adicional 3", "Informação Adicional 7", "Informação Adicional 8", "Rota Leitura"]:
                elems = self.driver.find_elements(By.XPATH, f"//div[contains(@class, 'form-text-field') and .//label[contains(text(), '{campo}')]]")
                for e in elems:
                    val = e.text.replace(campo, "").strip()
                    if val:
                        infos[campo] = val
                        break

            partes = []
            info1 = infos.get("Informação Adicional 1", "")
            info2 = infos.get("Informação Adicional 2", "")
            info3 = infos.get("Informação Adicional 3", "")
            info7 = infos.get("Informação Adicional 7", "")
            info8 = infos.get("Informação Adicional 8", "")

            # Limpa prefixos de metragem ex: 'ACIMA 1.0 M' -> '1.0 M'
            if info8.upper().startswith("ACIMA "):
                info8 = info8[6:].strip()
            elif info8.upper().startswith("ATÉ "):
                info8 = info8[4:].strip()

            for item in [info1, info2, info3, info7, info8]:
                if item:
                    partes.append(item)

            if partes:
                texto_base = " ".join(partes)
                
                # Mapeamento do prefixo de código de serviço BRK
                prefixo = ""
                tipo_atv = infos.get("Tipo de Atividade", "").upper()
                texto_upper = texto_base.upper()
                if "REMANEJAMENTO" in tipo_atv or "REMANEJAMENTO" in info3.upper():
                    prefixo = "19"
                elif "REGULARIZAÇÃO" in tipo_atv or "REGULARIZAÇÃO" in info3.upper():
                    prefixo = "18"
                elif "RECOMPOSIÇÃO" in tipo_atv or "RECOMPOSIÇÃO" in info3.upper():
                    prefixo = "17"
                elif "VISTORIA" in tipo_atv or "VISTORIA" in info3.upper():
                    prefixo = "10"
                elif "SUBSTITUIÇÃO" in tipo_atv or "SUBSTITUIÇÃO" in info3.upper():
                    prefixo = "06"
                elif "FISCALIZAÇÃO" in tipo_atv or "FISCALIZAÇÃO" in info3.upper():
                    prefixo = "04"
                elif "RE - CORTE" in texto_upper or "RECORTE" in texto_upper:
                    prefixo = "03"
                elif "RELIGAÇÃO" in tipo_atv or "RELIGAÇÃO" in info3.upper():
                    prefixo = "02"
                elif "SUSPENSÃO" in tipo_atv or "SUSPENSÃO" in info3.upper():
                    prefixo = "01"

                habilidade = f"{prefixo}{texto_base}(1/100)"
                logger.info(f"Habilidade composta a partir de Informações Adicionais: '{habilidade}'")

        # 5. Retorna ao Console de Alocação
        self.voltar_ao_console()
        return habilidade

    def voltar_ao_console(self):
        """Clica no botão de retorno ao Console de Alocação."""
        voltar_btns = self.driver.find_elements(By.XPATH, "//a[contains(., 'Console de Alocação')] | //button[contains(., 'Console de Alocação')]")
        if voltar_btns:
            for v in voltar_btns:
                if v.is_displayed():
                    try:
                        v.click()
                    except Exception:
                        self.driver.execute_script("arguments[0].click();", v)
                    time.sleep(3)
                    return
        # Fallback navegador
        self.driver.back()
        time.sleep(3)

    @staticmethod
    def verificar_e_atualizar_csv(caminho_csv: str, driver=None) -> Dict:
        """
        Lê o CSV exportado, identifica linhas com 'Habilidade de Trabalho' vazia
        e, se um driver for fornecido, realiza a busca individual para preenchimento.
        """
        logger.info(f"Analisando arquivo CSV: {caminho_csv}")
        with open(caminho_csv, mode="r", encoding="utf-8-sig", errors="replace") as f:
            reader = list(csv.DictReader(f))

        if not reader:
            logger.warning("CSV vazio ou sem dados.")
            return {"total": 0, "vazios": 0, "preenchidos": 0}

        headers = list(reader[0].keys())
        vazios = []
        normalizados = 0
        for idx, row in enumerate(reader):
            hab_original = str(row.get("Habilidade de Trabalho") or "").strip()
            hab = DatabaseService.normalizar_habilidade_trabalho(hab_original)
            if hab != hab_original:
                row["Habilidade de Trabalho"] = hab
                normalizados += 1
            os_num = str(row.get("Ordem de Serviço") or "").strip()
            if not hab and os_num:
                vazios.append((idx, os_num, row.get("Nome da Equipe", "")))

        logger.info(
            f"Total de registros: {len(reader)} | Ordens sem Habilidade de Trabalho: {len(vazios)} "
            f"| Habilidades duplicadas normalizadas: {normalizados}"
        )

        # Se houver ordens vazias e driver disponível, busca cada uma
        correcoes_feitas = []
        if vazios and driver:
            hidro_module = HidrometriaModule(driver)
            for idx, os_num, equipe in vazios:
                hab_coletada = DatabaseService.normalizar_habilidade_trabalho(
                    hidro_module.coletar_habilidade_da_os(os_num, equipe) or ""
                )
                if hab_coletada:
                    reader[idx]["Habilidade de Trabalho"] = hab_coletada
                    correcoes_feitas.append({
                        "os": os_num,
                        "equipe": equipe,
                        "habilidade": hab_coletada
                    })

        if correcoes_feitas or normalizados:
            # Salva o arquivo atualizado
            with open(caminho_csv, mode="w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=headers)
                writer.writeheader()
                writer.writerows(reader)
            logger.info(
                f"CSV atualizado com sucesso! {len(correcoes_feitas)} ordens complementadas, "
                f"{normalizados} habilidades duplicadas normalizadas."
            )

        return {
            "total": len(reader),
            "sem_habilidade": len(vazios),
            "preenchidos": len(correcoes_feitas),
            "detalhes": correcoes_feitas,
            "arquivo": caminho_csv,
            "rows": reader
        }
