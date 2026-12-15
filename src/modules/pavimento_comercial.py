import csv
import logging
import os
import re
import time
from collections import OrderedDict
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

from src.browser import apply_zoom
from src.config import OUTPUT_DIR
from src.database import DatabaseService
from src.modules.fiscalizacao import FiscalizacaoModule
from src.modules.hidrometria import HidrometriaModule

logger = logging.getLogger(__name__)


class PavimentoComercialModule:
    """
    Módulo responsável pela extração e enriquecimento da base de
    Pavimento Comercial (COMERCIAL - BASE ETA -> RECOMPOSIÇÃO - BASE ETA)
    no Oracle Field Service.

    Fluxo:
      1. Ajusta a data alvo no console.
      2. Navega até COMERCIAL - BASE ETA -> RECOMPOSIÇÃO - BASE ETA (UNI_023_BASE_ETA_RECOM).
      3. Exporta o CSV base de atividades.
      4. Para cada OS com status 'concluído', abre a atividade, acessa
         'Informações Da Atividade' e coleta a metragem apontada pelo técnico.
      5. Grava a base enriquecida com a coluna 'Metragem'.
    """

    BASE_ID = "UNI_023_BASE_ETA_RECOM"
    BASE_PAI = "COMERCIAL - BASE ETA"
    BASE_NOME = "RECOMPOSIÇÃO - BASE ETA"

    def __init__(self, driver):
        self.driver = driver
        self.wait = WebDriverWait(driver, 20)
        self.base_helper = FiscalizacaoModule(driver)
        self.hidro_helper = HidrometriaModule(driver)

    def selecionar_base_recomposicao(self, tentativas: int = 3) -> bool:
        """
        Seleciona especificamente COMERCIAL - BASE ETA -> RECOMPOSIÇÃO - BASE ETA
        usando o ID único UNI_023_BASE_ETA_RECOM na busca da árvore de recursos
        (com fallback pelo nome da base e retry contra stale elements).
        """
        logger.info(
            f"Selecionando base '{self.BASE_PAI}' -> '{self.BASE_NOME}' ({self.BASE_ID})..."
        )
        for tentativa in range(1, tentativas + 1):
            self.base_helper.fechar_overlays()
            self._aguardar_console_pronto()
            self.base_helper._aguardar_arvore_pronta(timeout=15)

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
                    except Exception:
                        self.base_helper.fechar_overlays()
                        self.driver.execute_script("arguments[0].focus(); arguments[0].click();", search_box)
                    search_box.send_keys(Keys.CONTROL + "a")
                    search_box.send_keys(Keys.BACKSPACE)
                    time.sleep(0.4)
                    search_box.send_keys(self.BASE_ID)
                    search_box.send_keys(Keys.ENTER)
                except Exception as e:
                    logger.warning(f"Erro ao preencher busca por ID '{self.BASE_ID}' (tentativa {tentativa}/{tentativas}): {e}")
                    time.sleep(1.5)
                    continue

                # Aguarda ativamente o item filtrado aparecer
                alvo = None
                fim_busca = time.time() + 8.0
                time.sleep(1.0)
                xpath_base = (
                    f"//button[contains(@class, 'edt-label') and contains(., '{self.BASE_NOME}')]"
                    f" | //*[@role='treeitem']//*[contains(text(), '{self.BASE_NOME}')]"
                )
                while time.time() < fim_busca:
                    candidates = self.driver.find_elements(By.XPATH, xpath_base)
                    for el in candidates:
                        try:
                            if el.is_displayed():
                                alvo = el
                                break
                        except StaleElementReferenceException:
                            continue
                    if alvo:
                        break
                    time.sleep(0.4)

                if alvo:
                    try:
                        self.driver.execute_script(
                            "arguments[0].scrollIntoView({block: 'center'});", alvo
                        )
                        time.sleep(0.5)
                        fresh = next(
                            (e for e in self.driver.find_elements(By.XPATH, xpath_base) if e.is_displayed()),
                            alvo,
                        )
                        try:
                            fresh.click()
                        except StaleElementReferenceException:
                            raise
                        except Exception:
                            self.driver.execute_script("arguments[0].click();", fresh)
                        time.sleep(2)
                        logger.info(f"Base '{self.BASE_NOME}' selecionada com sucesso via ID.")
                        return True
                    except StaleElementReferenceException:
                        logger.warning(
                            f"Elemento '{self.BASE_NOME}' ficou stale ao clicar (tentativa {tentativa}/{tentativas})."
                        )
                        time.sleep(1.5)
                        continue

            if tentativa < tentativas:
                time.sleep(2)

        # Fallback: método padrão por nome
        logger.info("Usando fallback de seleção pelo nome da base...")
        return self.base_helper.selecionar_equipe_ou_base(self.BASE_NOME)

    def exportar_base(self, dia_alvo: Any) -> Optional[str]:
        """
        Navega até a data desejada, seleciona COMERCIAL - BASE ETA -> RECOMPOSIÇÃO - BASE ETA
        e exporta o arquivo CSV.
        """
        logger.info(
            f"Iniciando exportação da base '{self.BASE_NOME}' para a data {dia_alvo}..."
        )
        if not self.base_helper.ajustar_data(dia_alvo):
            logger.error("Falha ao ajustar data no console.")
            return None

        if not self.selecionar_base_recomposicao():
            logger.error(f"Falha ao selecionar base '{self.BASE_NOME}'.")
            return None

        time.sleep(2.5)
        return self.base_helper.exportar_atividades()

    @staticmethod
    def extrair_metragem_texto(texto: str) -> str:
        """
        Extrai o valor numérico da metragem a partir do texto de atributos apontados.
        Trata variações comuns de digitação dos técnicos:
          - '0,64' / '0.64' -> '0.64'
          - '00,45' -> '0.45'
          - ',25' / '.25' -> '0.25'
          - '025' / '035' / '05' / '002' (zero inicial sem vírgula) -> '0.25' / '0.35' / '0.5' / '0.02'
          - '0 25' / '1 50' (espaço no lugar da vírgula) -> '0.25' / '1.50'
          - '130cm' / '80 cm' (unidade explícita em centímetros) -> '1.30' / '0.80'
          - '130' / '145' (inteiro >= 100 sem separador decimal, digitado em cm/sem vírgula) -> '1.30' / '1.45'
        Retorna string normalizada com ponto decimal ou '' se não encontrada.
        """
        if not texto:
            return ""

        padroes = [
            r"qual\s+metragem\s+da\s+recomposi[çc][ãa]o\s*=\s*([0-9]*[.,][0-9]+|[0-9]+(?:\s+[0-9]+)?)\s*(cm\b)?",
            r"metragem[^=,\n]*=\s*([0-9]*[.,][0-9]+|[0-9]+(?:\s+[0-9]+)?)\s*(cm\b)?",
        ]
        for padrao in padroes:
            m = re.search(padrao, texto, flags=re.IGNORECASE)
            if m:
                raw = m.group(1).strip()
                eh_cm = bool(m.group(2))
                # Espaço no lugar de vírgula (ex: '0 25' -> '0.25')
                if re.fullmatch(r"\d+\s+\d+", raw):
                    raw = re.sub(r"\s+", ".", raw)

                valor_str = raw.replace(",", ".")

                if "." in valor_str:
                    inteiro, decimal = valor_str.split(".", 1)
                    inteiro = re.sub(r"^0+(?=\d)", "", inteiro) if inteiro else "0"
                    if not inteiro:
                        inteiro = "0"
                    valor_str = f"{inteiro}.{decimal}"
                elif valor_str.startswith("0") and len(valor_str) > 1:
                    # Zero inicial sem vírgula (ex: '025' -> '0.25', '035' -> '0.35', '002' -> '0.02')
                    if set(valor_str) == {"0"}:
                        valor_str = "0"
                    else:
                        valor_str = f"0.{valor_str[1:]}"
                elif valor_str.isdigit() and int(valor_str) >= 100:
                    # Inteiro >= 100 sem vírgula/ponto (ex: '130' -> 130 cm = '1.30' m)
                    valor_convertido = int(valor_str) / 100.0
                    logger.warning(
                        f"Metragem inteira >= 100 detectada ('{raw}') — normalizando de cm/sem vírgula para '{valor_convertido:.2f}'."
                    )
                    valor_str = f"{valor_convertido:.2f}"
                    eh_cm = False  # já convertido

                try:
                    num = float(valor_str)
                    if eh_cm:
                        num = num / 100.0
                        valor_str = f"{num:.2f}"
                    return valor_str
                except ValueError:
                    return raw
        return ""

    def _aguardar_console_pronto(self, timeout: int = 20) -> bool:
        """
        Aguarda ativamente até o Console de Alocação estar carregado e interativo
        (campo de busca 'Nome ou ID' ou barra de data visíveis e habilitados).
        """
        fim = time.time() + timeout
        while time.time() < fim:
            try:
                search_inputs = self.driver.find_elements(
                    By.XPATH, "//input[@placeholder='Nome ou ID' or @title='Nome ou ID']"
                )
                if any(el.is_displayed() and el.is_enabled() for el in search_inputs):
                    return True
                date_btns = self.driver.find_elements(
                    By.CSS_SELECTOR, "button.toolbar-date-picker-button"
                )
                if any(el.is_displayed() and el.is_enabled() for el in date_btns):
                    # Dá mais um instante para a árvore também aparecer
                    if search_inputs:
                        time.sleep(0.5)
                        return True
            except StaleElementReferenceException:
                pass
            time.sleep(0.4)
        logger.warning("Timeout aguardando Console de Alocação ficar pronto.")
        return False

    def _garantir_equipe_e_lista(self, nome_equipe: str, equipe_atual: Optional[str]) -> bool:
        """
        Garante que a equipe correta está selecionada na árvore e a visualização está em Modo Lista.
        Evita re-selecionar a mesma equipe desnecessariamente entre OSs consecutivas.
        """
        self._aguardar_console_pronto()

        if nome_equipe and nome_equipe != equipe_atual:
            selecionou = False
            for tentativa in range(3):
                self._aguardar_console_pronto()
                if self.base_helper.selecionar_equipe_ou_base(nome_equipe):
                    selecionou = True
                    break
                logger.warning(
                    f"Tentativa {tentativa + 1}/3 de selecionar equipe '{nome_equipe}' falhou. Aguardando..."
                )
                time.sleep(2)
            if not selecionou:
                logger.warning(f"Não foi possível selecionar a equipe '{nome_equipe}'.")
                return False
            time.sleep(1.5)

        self.hidro_helper.alternar_para_modo_lista()
        return True

    def _clicar_os_na_lista(self, os_numero: str, inicio_fim: str = "") -> bool:
        """
        Localiza e clica na OS dentro da exibição em lista.
        Quando a mesma OS aparece mais de uma vez (ex: uma linha 'suspenso' e outra 'concluído'),
        desambigua pela linha com status 'concluído' (e horário 'Início - Fim', se informado).
        """
        os_limpa = os_numero.strip()
        variantes = [os_limpa]
        if "-" in os_limpa:
            variantes.append(os_limpa.replace("-", ""))

        for _ in range(10):
            candidatos = []
            for var in variantes:
                elems = self.driver.find_elements(
                    By.XPATH, f"//*[contains(text(), '{var}')]"
                )
                for idx_el, el in enumerate(elems):
                    try:
                        if not el.is_displayed():
                            continue
                        row_text = self.driver.execute_script(
                            "var r = arguments[0].closest('tr, [role=\"row\"]'); "
                            "return r ? (r.innerText || r.textContent || '') : '';",
                            el,
                        ) or ""
                        row_lower = row_text.lower()
                        # Remove 'não concluído' antes de checar 'concluído'
                        row_sem_nao = row_lower.replace("não concluído", "").replace("nao concluido", "")
                        eh_concluido = ("concluído" in row_sem_nao) or ("concluido" in row_sem_nao)
                        eh_suspenso_ou_cancelado = ("suspenso" in row_lower) or ("cancelado" in row_lower)
                        bate_horario = bool(inicio_fim and inicio_fim.strip() in row_text)

                        score = 0
                        if bate_horario and eh_concluido:
                            score = 4
                        elif bate_horario:
                            score = 3
                        elif eh_concluido and not eh_suspenso_ou_cancelado:
                            score = 2
                        elif not eh_suspenso_ou_cancelado:
                            score = 1

                        candidatos.append((score, idx_el, el, row_text.replace("\n", " | ")[:120]))
                    except StaleElementReferenceException:
                        continue
                if candidatos:
                    break

            if candidatos:
                # Escolhe o candidato de maior score (em empate, o último da lista)
                candidatos.sort(key=lambda item: (item[0], item[1]), reverse=True)
                best_score, _, target, preview = candidatos[0]
                if len(candidatos) > 1:
                    logger.info(
                        f"OS '{os_limpa}' possui {len(candidatos)} ocorrências na lista; "
                        f"selecionando melhor correspondência (score={best_score}): {preview}"
                    )
                try:
                    self.driver.execute_script(
                        "arguments[0].scrollIntoView({block: 'center'});", target
                    )
                    time.sleep(0.3)
                    try:
                        target.click()
                    except Exception:
                        self.driver.execute_script("arguments[0].click();", target)
                    return True
                except StaleElementReferenceException:
                    pass
            time.sleep(0.8)

        logger.warning(f"OS '{os_limpa}' não encontrada na lista visível.")
        return False

    def _clicar_informacoes_da_atividade(self, timeout: int = 15) -> bool:
        """Aguarda e clica no botão/link 'Informações Da Atividade' na tela da OS."""
        xpath_btn = (
            "//a[contains(., 'Informações Da Atividade') or contains(., 'Informações da Atividade')]"
            " | //button[contains(., 'Informações Da Atividade') or contains(., 'Informações da Atividade')]"
        )
        fim = time.time() + timeout
        while time.time() < fim:
            elems = self.driver.find_elements(By.XPATH, xpath_btn)
            for el in elems:
                try:
                    if el.is_displayed():
                        self.driver.execute_script(
                            "arguments[0].scrollIntoView({block: 'center'});", el
                        )
                        time.sleep(0.3)
                        try:
                            el.click()
                        except Exception:
                            self.driver.execute_script("arguments[0].click();", el)
                        return True
                except StaleElementReferenceException:
                    continue
            time.sleep(0.5)

        logger.warning("Botão/link 'Informações Da Atividade' não encontrado.")
        return False

    def _capturar_print_informacoes(self, os_numero: str, elemento_foco=None) -> Optional[str]:
        """
        Captura um print nítido da tela 'Informações Da Atividade' (campo de metragem + observações)
        em output/prints_metragem/<OS>.png para conferência na aba de Auditoria.
        """
        caminho = DatabaseService.caminho_print_pavimento(os_numero)
        if not caminho:
            return None

        try:
            # Ajusta zoom para 90% temporariamente para print nítido abrangendo metragem e observações
            self.driver.execute_script("document.body.style.zoom='90%'")
            alvo = elemento_foco
            if alvo is None:
                elems = self.driver.find_elements(By.XPATH, "//*[@data-label='XA_ATRIBUTOS_ESCOLHA']")
                alvo = next((e for e in elems if e.is_displayed()), None)
            if alvo is not None:
                try:
                    self.driver.execute_script(
                        "arguments[0].scrollIntoView({block: 'center'});", alvo
                    )
                except Exception:
                    pass
            time.sleep(0.25)
            self.driver.save_screenshot(str(caminho))
            return str(caminho)
        except Exception as e:
            logger.warning(f"Não foi possível salvar print da OS {os_numero}: {e}")
            return None
        finally:
            try:
                apply_zoom(self.driver)
            except Exception:
                pass

    def _ler_metragem_da_tela_informacoes(
        self,
        timeout: int = 15,
        os_numero: str = "",
        salvar_print: bool = False,
    ) -> Dict[str, str]:
        """
        Aguarda o carregamento de 'Informações Da Atividade' e extrai:
          - metragem: valor numérico extraído (ex: '0.64')
          - atributos_raw: texto completo de 'Atributos apontados pelo técnico'
          - print_path: caminho do print salvo (quando salvar_print=True)
        """
        fim = time.time() + timeout
        atributos_raw = ""
        elem_foco = None

        while time.time() < fim:
            # 1. Seletor principal pelo data-label oficial do OFSC
            elems = self.driver.find_elements(
                By.XPATH, "//*[@data-label='XA_ATRIBUTOS_ESCOLHA']"
            )
            for el in elems:
                try:
                    if el.is_displayed():
                        elem_foco = el
                        txt = el.text.strip()
                        if txt:
                            atributos_raw = txt
                            break
                except StaleElementReferenceException:
                    continue

            if atributos_raw:
                break

            # 2. Fallback: busca pela label 'Atributos apontados pelo técnico'
            lbls = self.driver.find_elements(
                By.XPATH, "//label[contains(., 'Atributos apontados')]"
            )
            for lbl in lbls:
                try:
                    if not lbl.is_displayed():
                        continue
                    elem_foco = elem_foco or lbl
                    for_id = lbl.get_attribute("for")
                    if for_id:
                        val_elems = self.driver.find_elements(By.ID, for_id)
                        if val_elems and val_elems[0].text.strip():
                            elem_foco = val_elems[0]
                            atributos_raw = val_elems[0].text.strip()
                            break
                except StaleElementReferenceException:
                    continue

            if atributos_raw:
                break

            # 3. Se a tela já carregou ('CONTEXTO DE EXECUÇÃO' visível) mas sem texto após alguns segundos,
            # verifica se qualquer elemento visível contém 'metragem'
            contexto = self.driver.find_elements(
                By.XPATH, "//*[contains(text(), 'CONTEXTO DE EXECUÇÃO') or contains(text(), 'Atributos')]"
            )
            if contexto and (fim - time.time()) < (timeout - 4):
                metr_elems = self.driver.find_elements(
                    By.XPATH, "//*[contains(translate(text(), 'METRAGEM', 'metragem'), 'metragem')]"
                )
                for el in metr_elems:
                    try:
                        if el.is_displayed() and el.text.strip():
                            elem_foco = elem_foco or el
                            atributos_raw = el.text.strip()
                            break
                    except StaleElementReferenceException:
                        continue
                # Se a página carregou e realmente não há atributo apontado, sai sem esperar todo o timeout
                if atributos_raw or (fim - time.time()) < (timeout - 6):
                    break

            time.sleep(0.5)

        print_path = ""
        if salvar_print and os_numero:
            print_path = self._capturar_print_informacoes(os_numero, elem_foco) or ""

        metragem = self.extrair_metragem_texto(atributos_raw)
        return {
            "metragem": metragem,
            "atributos_raw": atributos_raw,
            "print_path": print_path,
        }

    def voltar_ao_console(self):
        """Retorna diretamente ao Console de Alocação após coletar a metragem e aguarda ficar pronto."""
        clicou = False
        voltar_btns = self.driver.find_elements(
            By.XPATH,
            "//a[contains(., 'Console de Alocação')] | //button[contains(., 'Console de Alocação')]",
        )
        for v in voltar_btns:
            try:
                if v.is_displayed():
                    try:
                        v.click()
                    except Exception:
                        self.driver.execute_script("arguments[0].click();", v)
                    clicou = True
                    break
            except StaleElementReferenceException:
                continue

        if not clicou:
            # Fallback: volta duas páginas (Informações Da Atividade -> OS -> Console)
            self.driver.back()
            time.sleep(1.5)
            self.driver.back()

        time.sleep(1.0)
        self._aguardar_console_pronto(timeout=20)

    def coletar_metragem_da_os(
        self,
        os_numero: str,
        nome_equipe: str = "",
        equipe_atual: Optional[str] = None,
        inicio_fim: str = "",
        salvar_print: bool = True,
    ) -> Dict[str, Any]:
        """
        Entra na OS especificada, clica em 'Informações Da Atividade',
        extrai a metragem (e salva print se ainda não validada) e retorna ao Console de Alocação.
        """
        logger.info(f"Coletando metragem da OS {os_numero} (Equipe: {nome_equipe})...")

        self._aguardar_console_pronto(timeout=20)

        # Se continuamos na mesma equipe, aguarda brevemente a OS aparecer na lista atual
        os_visivel = False
        if nome_equipe and nome_equipe == equipe_atual:
            fim_espera = time.time() + 3.0
            while time.time() < fim_espera:
                try:
                    elems = self.driver.find_elements(
                        By.XPATH, f"//*[contains(text(), '{os_numero.strip()}')]"
                    )
                    if any(el.is_displayed() for el in elems):
                        os_visivel = True
                        break
                except StaleElementReferenceException:
                    pass
                time.sleep(0.3)

        if not os_visivel:
            if not self._garantir_equipe_e_lista(nome_equipe, None):
                return {"os": os_numero, "equipe": nome_equipe, "metragem": "", "atributos_raw": "", "sucesso": False}
            time.sleep(1.5)

        if not self._clicar_os_na_lista(os_numero, inicio_fim=inicio_fim):
            # Tenta uma segunda vez re-selecionando a equipe explicitamente
            self._garantir_equipe_e_lista(nome_equipe, None)
            time.sleep(2)
            if not self._clicar_os_na_lista(os_numero, inicio_fim=inicio_fim):
                return {"os": os_numero, "equipe": nome_equipe, "metragem": "", "atributos_raw": "", "sucesso": False}

        if not self._clicar_informacoes_da_atividade():
            self.voltar_ao_console()
            return {"os": os_numero, "equipe": nome_equipe, "metragem": "", "atributos_raw": "", "sucesso": False}

        dados = self._ler_metragem_da_tela_informacoes(
            os_numero=os_numero,
            salvar_print=salvar_print,
        )
        print_info = " | Print salvo" if dados.get("print_path") else ""
        logger.info(
            f"OS {os_numero} -> Metragem: '{dados['metragem']}' | Atributos: '{dados['atributos_raw']}'{print_info}"
        )

        self.voltar_ao_console()
        return {
            "os": os_numero,
            "equipe": nome_equipe,
            "metragem": dados["metragem"],
            "atributos_raw": dados["atributos_raw"],
            "sucesso": bool(dados["metragem"]),
        }

    def enriquecer_csv_com_metragem(
        self,
        caminho_csv: str,
        caminho_saida: Optional[str] = None,
        data_alvo: Optional[date] = None,
    ) -> Dict[str, Any]:
        """
        Lê o CSV exportado da base RECOMPOSIÇÃO - BASE ETA, percorre todas as OSs
        com Status da Atividade == 'concluído' (agrupadas por equipe para máxima agilidade),
        coleta a metragem em 'Informações Da Atividade' e gera a base enriquecida.
        """
        logger.info(f"Analisando CSV de Pavimento Comercial: {caminho_csv}")
        with open(caminho_csv, mode="r", encoding="utf-8-sig", errors="replace") as f:
            rows = list(csv.DictReader(f))

        if not rows:
            logger.warning("CSV vazio ou sem dados.")
            return {"total": 0, "concluidas": 0, "coletadas": 0, "falhas": 0, "rows": []}

        headers = list(rows[0].keys())
        if "Metragem" not in headers:
            headers.append("Metragem")

        # Inicializa a coluna Metragem em todas as linhas
        for r in rows:
            r.setdefault("Metragem", "")

        # Identifica OSs concluídas com número de OS válido e agrupa por equipe
        por_equipe: "OrderedDict[str, List[tuple]]" = OrderedDict()
        for idx, row in enumerate(rows):
            status = (row.get("Status da Atividade") or "").strip().lower()
            os_num = (row.get("Ordem de Serviço") or "").strip()
            equipe = (row.get("Nome da Equipe") or "").strip()
            inicio_fim = (row.get("Início - Fim") or "").strip()
            if status in ("concluído", "concluido") and os_num:
                por_equipe.setdefault(equipe, []).append((idx, os_num, inicio_fim))

        total_concluidas = sum(len(v) for v in por_equipe.values())
        logger.info(
            f"Total de linhas no CSV: {len(rows)} | OSs concluídas para coleta: {total_concluidas} "
            f"em {len(por_equipe)} equipe(s)."
        )

        # Consulta OSs já validadas para não salvar/manter prints desnecessários
        todas_os = [os_num for itens in por_equipe.values() for _, os_num, _ in itens]
        os_validadas = set()
        try:
            os_validadas = DatabaseService.obter_os_validadas_pavimento(todas_os)
            if os_validadas:
                logger.info(f"{len(os_validadas)} OS(s) já validadas no banco — prints serão ignorados/removidos.")
        except Exception as e:
            logger.warning(f"Não foi possível consultar OSs validadas antes dos prints: {e}")

        detalhes: List[Dict[str, Any]] = []
        coletadas = 0
        falhas = 0
        processadas = 0
        equipe_atual = None
        REFRESH_INTERVAL = 15

        for equipe, itens in por_equipe.items():
            logger.info(f"--- Processando equipe '{equipe}' ({len(itens)} OSs concluídas) ---")
            for idx, os_num, inicio_fim in itens:
                # Recarrega o SPA periodicamente para liberar memória acumulada no Chrome e evitar 'tab crashed'
                if processadas > 0 and processadas % REFRESH_INTERVAL == 0:
                    logger.info(
                        f"Recarregando console para liberar memória do navegador "
                        f"({processadas}/{total_concluidas} OSs processadas)..."
                    )
                    try:
                        self.driver.refresh()
                        time.sleep(2)
                        self._aguardar_console_pronto(timeout=30)
                        self.base_helper._aguardar_arvore_pronta(timeout=20)
                        apply_zoom(self.driver)
                        if data_alvo:
                            self.base_helper.ajustar_data(data_alvo)
                        equipe_atual = None
                    except Exception as ref_err:
                        logger.warning(f"Falha ao recarregar console para limpeza de memória: {ref_err}")

                ja_validada = os_num in os_validadas
                if ja_validada:
                    DatabaseService.remover_print_pavimento(os_num)

                res = self.coletar_metragem_da_os(
                    os_numero=os_num,
                    nome_equipe=equipe,
                    equipe_atual=equipe_atual,
                    inicio_fim=inicio_fim,
                    salvar_print=not ja_validada,
                )
                equipe_atual = equipe
                processadas += 1
                if res["metragem"]:
                    rows[idx]["Metragem"] = res["metragem"]
                    coletadas += 1
                else:
                    falhas += 1
                detalhes.append(res)

        # Atualiza o CSV baixado originalmente (delimitador vírgula)
        with open(caminho_csv, mode="w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows)

        # Gera também a base final em output/ (delimitador ';' compatível com Excel PT-BR)
        if not caminho_saida:
            if isinstance(data_alvo, (date, datetime)):
                sufixo = data_alvo.strftime("%d_%m_%Y")
            else:
                sufixo = datetime.now().strftime("%d_%m_%Y")
            caminho_saida = os.path.join(
                str(OUTPUT_DIR), f"pavimento_comercial_{sufixo}.csv"
            )

        os.makedirs(os.path.dirname(caminho_saida), exist_ok=True)
        with open(caminho_saida, mode="w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=headers, delimiter=";")
            writer.writeheader()
            writer.writerows(rows)

        logger.info(
            f"Base de Pavimento Comercial salva em: {caminho_saida} "
            f"(Total: {len(rows)} | Concluídas: {total_concluidas} | Metragens coletadas: {coletadas} | Falhas: {falhas})"
        )

        return {
            "total": len(rows),
            "concluidas": total_concluidas,
            "coletadas": coletadas,
            "falhas": falhas,
            "detalhes": detalhes,
            "arquivo_download": caminho_csv,
            "arquivo_saida": caminho_saida,
            "rows": rows,
        }
