import time
import os
import re
import logging
from typing import Optional, Any
from datetime import datetime, date
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    StaleElementReferenceException,
)

from src.config import DOWNLOAD_DIR, get_agora_brt
from src.database import DataParser

logger = logging.getLogger(__name__)


class FiscalizacaoModule:
    """Módulo responsável pelas operações de Fiscalização no Oracle Field Service."""

    def __init__(self, driver):
        self.driver = driver
        self.wait = WebDriverWait(driver, 20)

    def obter_data_atual_console(self) -> str:
        """Lê o texto da data exibida no botão central da barra de navegação."""
        btns = self.driver.find_elements(By.CSS_SELECTOR, "button.toolbar-date-picker-button")
        for b in btns:
            try:
                if b.is_displayed():
                    txt = (b.text or "").strip()
                    if txt:
                        return txt
            except StaleElementReferenceException:
                continue
        return ""

    @staticmethod
    def parse_console_date(text: str) -> Optional[date]:
        """Extrai date da string exibida na barra superior (ex: '2026/11/22 Domingo', '22/11/2026')."""
        if not text:
            return None
        raw = text.strip().split()[0]
        partes = [int(p) for p in raw.split("/") if p.isdigit()]
        if len(partes) == 3:
            if partes[0] > 1000:  # YYYY/MM/DD
                return date(partes[0], partes[1], partes[2])
            else:  # DD/MM/YYYY
                y = partes[2] + 2000 if partes[2] < 100 else partes[2]
                return date(y, partes[1], partes[0])
        return None

    def ajustar_data(self, data_alvo: Any) -> bool:
        """
        Navega pelos dias retrocedendo ou avançando até atingir a data alvo exata (ex: '27/10', date(2026, 10, 27)).
        """
        target_date = None
        if isinstance(data_alvo, date) and not isinstance(data_alvo, datetime):
            target_date = data_alvo
        elif isinstance(data_alvo, datetime):
            target_date = data_alvo.date()
        else:
            val_str = str(data_alvo).strip()
            if re.match(r"^\d{1,2}/\d{1,2}$", val_str):
                d, m = [int(x) for x in val_str.split("/")]
                target_date = date(get_agora_brt().year, m, d)
            elif val_str.isdigit():
                target_date = date(get_agora_brt().year, get_agora_brt().month, int(val_str))
            else:
                target_date = DataParser.parse_date(val_str)

        if not target_date:
            logger.error(f"Data alvo inválida: {data_alvo}")
            return False

        logger.info(f"Ajustando data do console para a data alvo: {target_date.strftime('%d/%m/%Y')}...")

        for tentativa in range(80):
            data_texto = self.obter_data_atual_console()
            if not data_texto:
                logger.info("Aguardando carregamento da barra de data...")
                time.sleep(2)
                continue

            current_date = self.parse_console_date(data_texto)
            if not current_date:
                logger.warning(f"Não foi possível interpretar a data: '{data_texto}'")
                time.sleep(1)
                continue

            if current_date == target_date:
                logger.info(f"Data desejada atingida com sucesso: '{data_texto}' ({current_date})")
                time.sleep(1)
                return True

            if tentativa % 5 == 0:
                logger.info(f"Navegando... Atual: {current_date} -> Alvo: {target_date}")

            # Decide se vai para trás ou para frente
            try:
                if current_date < target_date:
                    btns = self.driver.find_elements(By.XPATH, "//button[@title='Próximo' or @aria-label='Próximo']")
                    btn = next((b for b in btns if b.is_displayed()), None)
                    if not btn:
                        logger.error("Botão 'Próximo' não encontrado.")
                        return False
                    btn.click()
                else:
                    btns = self.driver.find_elements(By.XPATH, "//button[@title='Anterior' or @aria-label='Anterior']")
                    btn = next((b for b in btns if b.is_displayed()), None)
                    if not btn:
                        logger.error("Botão 'Anterior' não encontrado.")
                        return False
                    btn.click()
            except StaleElementReferenceException:
                logger.warning("Elemento da barra de data ficou stale durante navegação; tentando novamente...")
                time.sleep(0.8)
                continue

            time.sleep(1.2)

        logger.warning(f"Não foi possível atingir a data {target_date} dentro do limite de tentativas.")
        return False

    def fechar_overlays(self):
        """Fecha menus ou overlays abertos (ex: app-menu-overlay) que possam interceptar cliques."""
        overlays = self.driver.find_elements(By.CSS_SELECTOR, ".app-menu-overlay")
        if any(o.is_displayed() for o in overlays):
            try:
                self.driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
                time.sleep(0.5)
            except Exception:
                pass
            overlays = self.driver.find_elements(By.CSS_SELECTOR, ".app-menu-overlay")
            for o in overlays:
                if o.is_displayed():
                    try:
                        self.driver.execute_script("arguments[0].click();", o)
                        time.sleep(0.5)
                    except Exception:
                        pass

    def alternar_para_exibicao_tempo(self) -> bool:
        """Garante visualização em 'Exibição de Tempo' (onde Ações -> Exportar está sempre disponível)."""
        self.fechar_overlays()
        btns = self.driver.find_elements(
            By.XPATH, "//button[@title='Exibição de Tempo' or @aria-label='Exibição de Tempo']"
        )
        for b in btns:
            if b.is_displayed():
                cls = b.get_attribute("class") or ""
                if "radio-selected" in cls:
                    return True
                logger.info("Alternando visualização para Exibição de Tempo antes de exportar...")
                try:
                    b.click()
                except Exception:
                    self.driver.execute_script("arguments[0].click();", b)
                time.sleep(2)
                return True
        return False

    def _aguardar_arvore_pronta(self, timeout: int = 20) -> bool:
        """Aguarda o campo de busca e ao menos um item da árvore de recursos estarem visíveis."""
        fim = time.time() + timeout
        while time.time() < fim:
            try:
                search_inputs = self.driver.find_elements(
                    By.XPATH, "//input[@placeholder='Nome ou ID' or @title='Nome ou ID']"
                )
                tem_busca = any(el.is_displayed() and el.is_enabled() for el in search_inputs)
                if tem_busca:
                    tree_items = self.driver.find_elements(
                        By.XPATH,
                        "//*[@role='treeitem'] | //*[contains(@class, 'edt-root')]//button[contains(@class, 'edt-label')]",
                    )
                    if any(el.is_displayed() for el in tree_items):
                        return True
            except StaleElementReferenceException:
                pass
            time.sleep(0.4)
        logger.warning("Timeout aguardando árvore de recursos ficar pronta.")
        return False

    def _buscar_item_arvore(self, nome_base: str):
        """Procura um elemento visível correspondente a nome_base na árvore de recursos."""
        xpath_candidates = [
            f"//*[@role='tree']//*[contains(text(), '{nome_base}')]",
            f"//*[@role='treeitem']//*[contains(text(), '{nome_base}')]",
            f"//*[@role='treeitem' and contains(., '{nome_base}')]",
            f"//*[contains(@class, 'edt-root')]//button[contains(@class, 'edt-label') and contains(., '{nome_base}')]",
            f"//*[contains(@class, 'edt-root')]//*[contains(text(), '{nome_base}')]",
            f"//button[contains(., '{nome_base}')]",
            f"//span[contains(text(), '{nome_base}')]",
        ]
        for xp in xpath_candidates:
            elems = self.driver.find_elements(By.XPATH, xp)
            for el in elems:
                try:
                    if el.is_displayed():
                        return el
                except StaleElementReferenceException:
                    continue
        return None

    def selecionar_equipe_ou_base(
        self,
        nome_base: str = "FISCALIZAÇÃO TERCEIROS - BASE ETA",
        tentativas: int = 3,
    ) -> bool:
        """
        Localiza e seleciona uma base/equipe na árvore de recursos à esquerda.
        Utiliza o campo de busca 'Nome ou ID' com espera ativa e retry contra
        carregamento assíncrono e StaleElementReferenceException.
        """
        logger.info(f"Localizando base/equipe: '{nome_base}'...")

        for tentativa in range(1, tentativas + 1):
            self.fechar_overlays()
            self._aguardar_arvore_pronta(timeout=15)

            # 1. Preenche o campo de busca da árvore de recursos
            search_inputs = self.driver.find_elements(
                By.XPATH, "//input[@placeholder='Nome ou ID' or @title='Nome ou ID']"
            )
            search_box = None
            for inp in search_inputs:
                try:
                    if inp.is_displayed() and inp.is_enabled():
                        search_box = inp
                        break
                except StaleElementReferenceException:
                    continue

            if search_box:
                try:
                    try:
                        search_box.click()
                    except (ElementClickInterceptedException, Exception):
                        self.fechar_overlays()
                        self.driver.execute_script("arguments[0].focus(); arguments[0].click();", search_box)
                    search_box.send_keys(Keys.CONTROL + "a")
                    search_box.send_keys(Keys.BACKSPACE)
                    time.sleep(0.4)
                    search_box.send_keys(nome_base)
                    search_box.send_keys(Keys.ENTER)
                except StaleElementReferenceException:
                    logger.warning(f"Campo de busca ficou stale na tentativa {tentativa}/{tentativas}.")
                    time.sleep(1.5)
                    continue
                except Exception as e:
                    logger.warning(f"Erro ao preencher busca da árvore (tentativa {tentativa}/{tentativas}): {e}")
                    time.sleep(1.5)
                    continue

            # 2. Aguarda ativamente (até 8s) o item filtrado aparecer na árvore
            target_item = None
            fim_busca = time.time() + 8.0
            time.sleep(1.0)
            while time.time() < fim_busca:
                target_item = self._buscar_item_arvore(nome_base)
                if target_item:
                    break
                time.sleep(0.4)

            if not target_item:
                if tentativa < tentativas:
                    logger.warning(
                        f"Item '{nome_base}' não encontrado na tentativa {tentativa}/{tentativas}. "
                        "Aguardando árvore estabilizar para tentar novamente..."
                    )
                    time.sleep(2.5)
                    continue
                logger.error(f"Não foi possível localizar o item '{nome_base}' na árvore de recursos.")
                return False

            # 3. Seleciona o item (re-localizando em caso de StaleElementReferenceException)
            logger.info(f"Selecionando '{nome_base}'...")
            try:
                self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", target_item)
                time.sleep(0.6)
                # Re-busca imediatamente antes do clique para evitar elemento stale após re-render
                fresh_item = self._buscar_item_arvore(nome_base) or target_item
                try:
                    fresh_item.click()
                except StaleElementReferenceException:
                    raise
                except Exception:
                    self.driver.execute_script("arguments[0].click();", fresh_item)

                time.sleep(2)
                return True
            except StaleElementReferenceException:
                logger.warning(
                    f"Elemento '{nome_base}' ficou stale ao clicar (tentativa {tentativa}/{tentativas}). "
                    "Tentando novamente..."
                )
                time.sleep(1.5)
                continue
            except Exception as e:
                logger.warning(
                    f"Erro ao clicar em '{nome_base}' (tentativa {tentativa}/{tentativas}): {e}"
                )
                time.sleep(1.5)
                continue

        logger.error(f"Não foi possível localizar/selecionar o item '{nome_base}' na árvore de recursos.")
        return False

    def exportar_base(self, dia_alvo: str = "18", nome_base: str = "FISCALIZAÇÃO TERCEIROS - BASE ETA") -> Optional[str]:
        """
        Navega até a data desejada, seleciona a base de fiscalização e exporta o CSV.
        """
        logger.info(f"Iniciando exportação da base '{nome_base}' para o dia {dia_alvo}...")
        if not self.ajustar_data(dia_alvo):
            logger.error("Falha ao ajustar data.")
            return None

        if not self.selecionar_equipe_ou_base(nome_base):
            logger.error(f"Falha ao selecionar base '{nome_base}'.")
            return None

        time.sleep(3)
        return self.exportar_atividades()

    def exportar_atividades(self, timeout_seconds: int = 30) -> Optional[str]:
        """
        Clica no menu 'Ações' -> 'Exportar' e aguarda o download do arquivo CSV.
        Retorna o caminho do arquivo baixado ou None se falhar.
        """
        self.alternar_para_exibicao_tempo()
        logger.info("Abrindo menu 'Ações'...")

        acoes_candidates = [
            "//button[contains(., 'Ações') or contains(., 'Acoes')]",
            "//*[@role='button' and (contains(., 'Ações') or contains(., 'Acoes'))]",
            "//button[contains(@title, 'Ações')]",
        ]
        export_candidates = [
            "//*[contains(text(), 'Exportar') and not(./*)]",
            "//button[contains(., 'Exportar')]",
            "//*[@role='menuitem' and contains(., 'Exportar')]",
            "//li[contains(., 'Exportar')]",
            "//a[contains(., 'Exportar')]",
        ]

        exportar_item = None
        for tentativa_menu in range(1, 4):
            self.fechar_overlays()
            acoes_btn = None
            for xp in acoes_candidates:
                elems = self.driver.find_elements(By.XPATH, xp)
                for el in elems:
                    try:
                        if el.is_displayed():
                            acoes_btn = el
                            break
                    except StaleElementReferenceException:
                        continue
                if acoes_btn:
                    break

            if not acoes_btn:
                if tentativa_menu < 3:
                    time.sleep(1.5)
                    continue
                logger.error("Botão 'Ações' não encontrado.")
                return None

            try:
                acoes_btn.click()
            except Exception:
                self.driver.execute_script("arguments[0].click();", acoes_btn)

            logger.info("Localizando opção 'Exportar'...")
            fim_menu = time.time() + 4.0
            while time.time() < fim_menu:
                for xp in export_candidates:
                    elems = self.driver.find_elements(By.XPATH, xp)
                    for el in elems:
                        try:
                            if el.is_displayed():
                                exportar_item = el
                                break
                        except StaleElementReferenceException:
                            continue
                    if exportar_item:
                        break
                if exportar_item:
                    break
                time.sleep(0.3)

            if exportar_item:
                break

            logger.warning(f"Opção 'Exportar' não apareceu no menu Ações (tentativa {tentativa_menu}/3).")
            self.fechar_overlays()
            time.sleep(1.5)

        if not exportar_item:
            logger.error("Opção 'Exportar' não encontrada no menu Ações.")
            self.fechar_overlays()
            return None

        arquivos_antes = set(os.listdir(DOWNLOAD_DIR))

        logger.info("Clicando em 'Exportar'...")
        try:
            exportar_item.click()
        except Exception:
            self.driver.execute_script("arguments[0].click();", exportar_item)

        logger.info(f"Aguardando download em {DOWNLOAD_DIR}...")
        for _ in range(timeout_seconds):
            time.sleep(1)
            arquivos_agora = set(os.listdir(DOWNLOAD_DIR))
            novos = arquivos_agora - arquivos_antes
            concluidos = [f for f in novos if not f.endswith(".crdownload") and not f.endswith(".tmp") and not f.endswith(".part")]
            if concluidos:
                caminho = os.path.join(DOWNLOAD_DIR, concluidos[0])
                logger.info(f"Arquivo exportado com sucesso: {concluidos[0]} ({os.path.getsize(caminho)} bytes)")
                return caminho

        logger.warning("Tempo limite para download expirou.")
        return None
