from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from webdriver_manager.firefox import GeckoDriverManager
from selenium.webdriver.firefox.service import Service as FirefoxService

from src.config import BROWSER_TYPE, HEADLESS, DOWNLOAD_DIR, BROWSER_ZOOM


def get_driver(headless: bool = None):
    """
    Inicializa e retorna uma instância do WebDriver (Chrome ou Firefox)
    configurada de acordo com o .env e compatível com Linux e Windows.
    """
    is_headless = HEADLESS if headless is None else headless

    if BROWSER_TYPE == "firefox":
        options = FirefoxOptions()
        if is_headless:
            options.add_argument("--headless")
        
        # Configura diretório de download no Firefox
        options.set_preference("browser.download.folderList", 2)
        options.set_preference("browser.download.dir", str(DOWNLOAD_DIR))
        options.set_preference(
            "browser.helperApps.neverAsk.saveToDisk",
            "application/pdf, application/vnd.ms-excel, image/jpeg, image/png",
        )
        options.set_preference("pdfjs.disabled", True)
        
        driver = webdriver.Firefox(
            options=options,
            service=FirefoxService(GeckoDriverManager().install())
        )
    else:
        # Default: Chrome
        options = ChromeOptions()
        if is_headless:
            options.add_argument("--headless=new")
        else:
            # Mantém o navegador aberto mesmo após o script terminar se não for chamado driver.quit()
            options.add_experimental_option("detach", True)
            options.add_argument("--start-maximized")

        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--disable-software-rasterizer")
        options.add_argument("--disable-extensions")
        options.add_argument("--disable-background-networking")
        options.add_argument("--disable-site-isolation-trials")
        options.add_argument("--window-size=1920,1080")
        
        # Configura diretório de download no Chrome
        prefs = {
            "download.default_directory": str(DOWNLOAD_DIR),
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
            "safebrowsing.enabled": True,
        }
        options.add_experimental_option("prefs", prefs)
        
        driver = webdriver.Chrome(options=options)

    if not is_headless:
        try:
            driver.maximize_window()
        except Exception:
            pass

    driver.set_page_load_timeout(60)
    return driver


def apply_zoom(driver, zoom_percent: int = BROWSER_ZOOM):
    """Aplica o zoom desejado via JavaScript."""
    driver.execute_script(f"document.body.style.zoom='{zoom_percent}%'")
