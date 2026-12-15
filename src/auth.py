import time
import logging
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException, WebDriverException

from src.config import BASE_DIR, BRK_URL, BRK_USER, BRK_PASSWORD, brt_converter
from src.browser import apply_zoom

logging.Formatter.converter = staticmethod(brt_converter)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


class AuthService:
    def __init__(self, driver):
        self.driver = driver
        self.wait = WebDriverWait(driver, 30)
        self.post_login_wait = WebDriverWait(driver, 75)
        self._autenticado = False

    def _console_carregado(self, d=None) -> bool:
        """Verifica se o Console de Alocação (barra de data, busca e árvore de recursos) carregou."""
        drv = d or self.driver
        try:
            title = (drv.title or "").strip()
            url = drv.current_url or ""
            tem_titulo_console = (
                "Console de Alocação" in title
                or "Dispatch Console" in title
                or "mobility" in url
            )
            tem_data_visivel = any(
                el.is_displayed()
                for el in drv.find_elements(By.CSS_SELECTOR, "button.toolbar-date-picker-button")
            )
            if not tem_data_visivel:
                return False

            tem_busca_arvore = any(
                el.is_displayed() and el.is_enabled()
                for el in drv.find_elements(
                    By.XPATH, "//input[@placeholder='Nome ou ID' or @title='Nome ou ID']"
                )
            )
            if not tem_busca_arvore:
                return False

            tem_itens_arvore = any(
                el.is_displayed()
                for el in drv.find_elements(
                    By.XPATH,
                    "//*[@role='treeitem'] | //*[contains(@class, 'edt-root')]//button[contains(@class, 'edt-label')]",
                )
            )
            if not tem_itens_arvore:
                return False

            if tem_titulo_console:
                return True
            # Fallback: caso o título esteja em outro idioma, exige botões visíveis além de data + árvore
            if len([b for b in drv.find_elements(By.TAG_NAME, "button") if b.is_displayed()]) > 20:
                return True
        except Exception:
            pass
        return False

    def _obter_notificacao_login(self) -> str:
        """Retorna o texto do alerta exibido na tela de login (#notification-message-block), se houver."""
        try:
            elems = self.driver.find_elements(By.ID, "notification-message-block")
            for el in elems:
                txt = (el.text or "").strip()
                if txt:
                    return txt
        except Exception:
            pass
        return ""

    def _delsession_visivel(self) -> bool:
        """Verifica se o checkbox de conflito de sessão (#delsession) está visível."""
        try:
            dels = self.driver.find_elements(By.ID, "delsession")
            if dels and any(el.is_displayed() for el in dels):
                return True
            alerta = self.driver.find_elements(
                By.XPATH,
                "//*[contains(text(), 'sessões excedido') or contains(text(), 'Excluir a sessão') "
                "or contains(text(), 'Maximum number of sessions') or contains(text(), 'Delete the oldest')]",
            )
            return bool(dels and alerta)
        except Exception:
            return False

    def _marcar_delsession(self) -> bool:
        """Marca o checkbox #delsession e confirma que input.checked == True."""
        dels = self.driver.find_elements(By.ID, "delsession")
        if not dels:
            return False

        checkbox = dels[0]
        if self.driver.execute_script("return Boolean(arguments[0].checked);", checkbox):
            return True

        # Tentativa 1: clicar no label associado (dispara handler nativo do Oracle JET)
        lbls = self.driver.find_elements(By.XPATH, "//label[@for='delsession']")
        if lbls:
            self.driver.execute_script("arguments[0].click();", lbls[0])
            time.sleep(0.5)

        if self.driver.execute_script("return Boolean(arguments[0].checked);", checkbox):
            return True

        # Tentativa 2: clicar diretamente no input checkbox
        self.driver.execute_script("arguments[0].click();", checkbox)
        time.sleep(0.5)

        if self.driver.execute_script("return Boolean(arguments[0].checked);", checkbox):
            return True

        # Tentativa 3: forçar propriedade checked e disparar eventos
        self.driver.execute_script(
            """
            const cb = arguments[0];
            cb.checked = true;
            cb.dispatchEvent(new Event('input', { bubbles: true }));
            cb.dispatchEvent(new Event('change', { bubbles: true }));
            """,
            checkbox,
        )
        time.sleep(0.5)
        return bool(self.driver.execute_script("return Boolean(arguments[0].checked);", checkbox))

    def _preencher_senha_e_habilitar_botao(self, pwd: str):
        """Preenche o campo #password e aguarda o botão #sign-in sair do estado disabled."""
        pwd_field = self.wait.until(EC.visibility_of_element_located((By.ID, "password")))
        pwd_field.clear()
        pwd_field.send_keys(pwd)

        # Garante que o evento 'input' disparou (necessário para o Oracle JET habilitar #sign-in)
        try:
            WebDriverWait(self.driver, 6).until(
                lambda d: not d.execute_script(
                    "const b = document.getElementById('sign-in'); return !b || b.disabled;"
                )
            )
        except TimeoutException:
            logging.warning("Botão #sign-in continuou desabilitado após send_keys; disparando evento 'input'...")
            self.driver.execute_script(
                """
                const p = document.getElementById('password');
                if (p) {
                    p.value = arguments[0];
                    p.dispatchEvent(new Event('input', { bubbles: true }));
                    p.dispatchEvent(new Event('change', { bubbles: true }));
                }
                """,
                pwd,
            )
            time.sleep(0.5)

        btn = self.driver.find_element(By.ID, "sign-in")
        if self.driver.execute_script("return Boolean(arguments[0].disabled);", btn):
            logging.warning("Botão #sign-in ainda desabilitado; removendo atributo disabled antes do clique.")
            self.driver.execute_script("arguments[0].disabled = false;", btn)

        try:
            btn.click()
        except Exception:
            self.driver.execute_script("arguments[0].click();", btn)

        # Aguarda o formulário anterior sair do DOM (navegação iniciada) para evitar ler a tela antiga em servidores lentos
        try:
            WebDriverWait(self.driver, 25).until(EC.staleness_of(btn))
        except TimeoutException:
            logging.warning("Elemento #sign-in não ficou stale após submit (pode ter havido validação client-side ou lentidão).")

    def _log_diagnostico_falha(self, contexto: str = "login"):
        """Registra URL, título, mensagens da página e salva screenshot em logs/erro_login.png."""
        try:
            url = self.driver.current_url
            title = self.driver.title
            notif = self._obter_notificacao_login()
            body_preview = (
                self.driver.execute_script("return document.body ? document.body.innerText : '';") or ""
            ).strip().replace("\n", " | ")[:300]
            del_info = self.driver.execute_script(
                """
                const cb = document.getElementById('delsession');
                const btn = document.getElementById('sign-in');
                return {
                    delsession_presente: Boolean(cb),
                    delsession_checked: cb ? Boolean(cb.checked) : null,
                    signin_disabled: btn ? Boolean(btn.disabled) : null,
                    botoes: document.querySelectorAll('button').length
                };
                """
            )
            logging.error(
                f"[DIAGNÓSTICO {contexto.upper()}] URL={url} | Título={title!r} | "
                f"Alerta={notif!r} | Estado={del_info} | Texto={body_preview!r}"
            )
            log_dir = BASE_DIR / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            screenshot_path = log_dir / "erro_login.png"
            self.driver.save_screenshot(str(screenshot_path))
            logging.error(f"Screenshot de erro salvo em: {screenshot_path}")
        except Exception as diag_err:
            logging.warning(f"Não foi possível coletar diagnóstico completo do navegador: {diag_err}")

    def login(self, username: str = None, password: str = None) -> bool:
        """
        Realiza o login no portal Oracle Field Service da BRK.
        Trata automaticamente conflitos de sessão ('delsession') com validação de estado,
        tolerância a lentidão do SPA e diagnóstico detalhado em caso de falha.
        """
        self._autenticado = False
        user = username or BRK_USER
        pwd = password or BRK_PASSWORD

        if not user or not pwd:
            raise ValueError("Usuário ou senha não informados no .env ou como parâmetros.")

        logging.info(f"Navegando para o portal BRK: {BRK_URL}")
        self.driver.get(BRK_URL)
        apply_zoom(self.driver)

        try:
            # 1. Localiza campos de login por ID
            logging.info("Aguardando formulário de login...")
            user_input = self.wait.until(EC.visibility_of_element_located((By.ID, "username")))
            user_input.clear()
            user_input.send_keys(user)

            logging.info("Enviando credenciais...")
            self._preencher_senha_e_habilitar_botao(pwd)

            # 2. Trata conflito de sessão ('delsession') em até 3 tentativas
            max_tentativas_sessao = 3
            for tentativa in range(1, max_tentativas_sessao + 1):
                # Aguarda resposta após o submit (console, delsession ou mensagem de erro)
                try:
                    WebDriverWait(self.driver, 20).until(
                        lambda d: self._console_carregado(d)
                        or self._delsession_visivel()
                        or bool(self._obter_notificacao_login())
                    )
                except TimeoutException:
                    # Pode estar na tela intermediária 'Carregando' — segue para a espera principal
                    break

                if self._console_carregado():
                    break

                if self._delsession_visivel():
                    logging.warning(
                        f"Conflito de sessão detectado ('delsession' - tentativa {tentativa}/{max_tentativas_sessao}). "
                        "Marcando checkbox e reenviando senha..."
                    )
                    marcado = self._marcar_delsession()
                    logging.info(f"Estado do checkbox 'delsession' após clique: checked={marcado}")
                    if not marcado:
                        logging.error("Não foi possível marcar o checkbox 'delsession'.")
                        self._log_diagnostico_falha("delsession")
                        return False

                    time.sleep(0.5)
                    self._preencher_senha_e_habilitar_botao(pwd)
                    continue

                notif = self._obter_notificacao_login()
                if notif:
                    logging.error(f"Portal BRK retornou alerta de autenticação: {notif}")
                    self._log_diagnostico_falha("alerta_portal")
                    return False

            # 3. Aguarda confirmação de carregamento do console (com timeout estendido de 75s)
            logging.info("Aguardando carregamento da interface interna...")
            self.post_login_wait.until(lambda d: self._console_carregado(d))
            time.sleep(2)  # Aguarda estabilização final da árvore de recursos no Oracle JET

            self._autenticado = True
            logging.info(f"Login efetuado com sucesso! Título: {self.driver.title}")
            return True

        except TimeoutException:
            logging.error("Tempo limite excedido durante o processo de login.")
            self._log_diagnostico_falha("timeout_login")
            return False
        except Exception as e:
            logging.error(f"Erro inesperado no processo de login: {e}")
            self._log_diagnostico_falha("erro_login")
            return False

    def logout(self) -> bool:
        """
        Realiza logout formal no Oracle Field Service para liberar a sessão no servidor
        e evitar conflitos recorrentes de 'delsession'.
        """
        if not self._autenticado:
            return False
        try:
            logging.info("Encerrando sessão no portal BRK (logout)...")
            menu_btns = self.driver.find_elements(By.CSS_SELECTOR, "button.user-menu")
            if menu_btns:
                btn = next((b for b in menu_btns if b.is_displayed()), menu_btns[0])
                try:
                    btn.click()
                except Exception:
                    self.driver.execute_script("arguments[0].click();", btn)
                time.sleep(1)

            logout_links = self.driver.find_elements(By.CSS_SELECTOR, "a.user-menu-item.logout")
            if logout_links:
                link = next((l for l in logout_links if l.is_displayed()), logout_links[0])
                try:
                    link.click()
                except Exception:
                    self.driver.execute_script("arguments[0].click();", link)
                try:
                    WebDriverWait(self.driver, 10).until(
                        EC.presence_of_element_located((By.ID, "username"))
                    )
                except TimeoutException:
                    time.sleep(2)
                self._autenticado = False
                logging.info("Logout efetuado com sucesso no portal BRK.")
                return True

            logging.warning("Botão de logout não encontrado na tela atual.")
            return False
        except (WebDriverException, NoSuchElementException, Exception) as e:
            logging.warning(f"Não foi possível realizar logout formal (ignorado): {e}")
            return False
