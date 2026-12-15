import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from dotenv import load_dotenv

# Fuso horário de Brasília (UTC-3) para consistência no Docker e host
FUSO_BRT = timezone(timedelta(hours=-3))

def get_agora_brt() -> datetime:
    """Retorna data e hora atual no Horário de Brasília (UTC-3)."""
    return datetime.now(FUSO_BRT).replace(tzinfo=None)

def brt_converter(secs=None):
    """Converte timestamp para struct_time no Fuso de Brasília (UTC-3) para o logging do Python."""
    if secs is None:
        secs = time.time()
    return datetime.fromtimestamp(secs, tz=FUSO_BRT).timetuple()

# Carrega variáveis de ambiente do .env
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Configurações do Sistema BRK
BRK_URL = os.getenv("BRK_URL", "https://brkambiental.fs.ocs.oraclecloud.com/")
BRK_USER = os.getenv("BRK_USER", "")
BRK_PASSWORD = os.getenv("BRK_PASSWORD", "")

# Configurações do Navegador
BROWSER_TYPE = os.getenv("BROWSER_TYPE", "chrome").lower()
HEADLESS = os.getenv("HEADLESS", "false").lower() in ("true", "1", "yes")
BROWSER_ZOOM = int(os.getenv("BROWSER_ZOOM", "50"))

# Diretórios (multiplataforma, baseados na raiz do projeto)
DOWNLOAD_DIR = BASE_DIR / os.getenv("DOWNLOAD_DIR", "downloads")
OUTPUT_DIR = BASE_DIR / os.getenv("OUTPUT_DIR", "output")
TEMPLATE_DIR = BASE_DIR / os.getenv("TEMPLATE_DIR", "templates")
PRINTS_PAV_DIR = OUTPUT_DIR / "prints_metragem"

# Configurações do Banco PostgreSQL
DB_HOST = os.getenv("DB_HOST", "192.168.1.102")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_USER = os.getenv("DB_USER", "admin")
DB_PASSWORD = os.getenv("DB_PASSWORD", "secretpassword")
DB_NAME = os.getenv("DB_NAME", "cifra")

# Garante que as pastas existam
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
PRINTS_PAV_DIR.mkdir(parents=True, exist_ok=True)
