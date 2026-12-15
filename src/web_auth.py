import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from http.cookies import SimpleCookie
from typing import Any, Dict, List, Optional, Tuple

from psycopg2.extras import RealDictCursor

from src.config import DB_PASSWORD, get_agora_brt
from src.database import get_db_connection

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "rpa_brk_session"
SESSION_TTL_SECONDS = int(os.getenv("AUTH_SESSION_TTL", str(24 * 60 * 60)))
VALID_CARGOS = ("admin", "analista")

_TABELA_USUARIOS_GARANTIDA = False


def _get_secret_key() -> bytes:
    """Obtém chave secreta para assinatura HMAC das sessões."""
    secret = (os.getenv("AUTH_SECRET_KEY") or "").strip()
    if secret:
        return secret.encode("utf-8")
    # Fallback determinístico baseado em DB_PASSWORD para evitar invalidar sessões em restart
    seed = f"rpa-brk-web-session::{DB_PASSWORD or 'default-secret'}".encode("utf-8")
    return hashlib.sha256(seed).digest()


def hash_password(password: str, iterations: int = 260000) -> str:
    """Gera hash seguro PBKDF2-HMAC-SHA256 sem dependências externas."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2:sha256:{iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifica senha contra hash PBKDF2-HMAC-SHA256."""
    if not password or not stored_hash:
        return False
    try:
        header, salt, expected_hex = stored_hash.split("$", 2)
        parts = header.split(":")
        if len(parts) != 3 or parts[0] != "pbkdf2" or parts[1] != "sha256":
            return False
        iterations = int(parts[2])
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def create_session_token(user: Dict[str, Any], ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    """Cria token assinado (HMAC-SHA256) contendo user_id, username, cargo e expiração."""
    payload = {
        "uid": int(user["id"]),
        "u": str(user["username"]),
        "c": str(user["cargo"]),
        "exp": int(time.time()) + int(ttl_seconds),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_get_secret_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def parse_session_token(token: str) -> Optional[Dict[str, Any]]:
    """Valida assinatura e expiração do token de sessão."""
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.rsplit(".", 1)
        expected_sig = hmac.new(_get_secret_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None
        padding = "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(b64 + padding).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def extract_session_token_from_headers(headers) -> Optional[str]:
    """Extrai o cookie de sessão a partir dos headers HTTP."""
    cookie_header = headers.get("Cookie") if headers else None
    if not cookie_header:
        return None
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header)
    except Exception:
        return None
    morsel = cookie.get(SESSION_COOKIE_NAME)
    return morsel.value if morsel else None


def build_session_cookie_header(token: str, max_age: int = SESSION_TTL_SECONDS) -> str:
    """Monta valor do header Set-Cookie para login."""
    return (
        f"{SESSION_COOKIE_NAME}={token}; Path=/; Max-Age={int(max_age)}; "
        f"HttpOnly; SameSite=Lax"
    )


def build_clear_session_cookie_header() -> str:
    """Monta valor do header Set-Cookie para logout."""
    return f"{SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"


class WebAuthService:
    """Gestão de usuários, cargos (admin / analista) e autenticação do painel web."""

    @classmethod
    def garantir_tabela_usuarios(cls):
        """Cria tabela rpa_web_usuarios (se não existir) e garante usuários iniciais padrão."""
        global _TABELA_USUARIOS_GARANTIDA
        if _TABELA_USUARIOS_GARANTIDA:
            return

        admin_user = (os.getenv("AUTH_ADMIN_USER") or "admin").strip().lower()
        admin_pass = (os.getenv("AUTH_ADMIN_PASSWORD") or "admin123").strip()
        analista_user = (os.getenv("AUTH_ANALISTA_USER") or "analista").strip().lower()
        analista_pass = (os.getenv("AUTH_ANALISTA_PASSWORD") or "analista123").strip()

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS rpa_web_usuarios (
                        id SERIAL PRIMARY KEY,
                        nome VARCHAR(100) NOT NULL,
                        username VARCHAR(60) UNIQUE NOT NULL,
                        password_hash VARCHAR(255) NOT NULL,
                        cargo VARCHAR(20) NOT NULL DEFAULT 'analista',
                        ativo BOOLEAN NOT NULL DEFAULT TRUE,
                        criado_em TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                        atualizado_em TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_rpa_web_usuarios_username ON rpa_web_usuarios(username);"
                )

                # Seed inicial apenas se a tabela ainda estiver vazia
                cur.execute("SELECT COUNT(*) FROM rpa_web_usuarios;")
                total = int(cur.fetchone()[0] or 0)
                if total == 0:
                    agora = get_agora_brt()
                    cur.execute(
                        """
                        INSERT INTO rpa_web_usuarios (nome, username, password_hash, cargo, ativo, criado_em, atualizado_em)
                        VALUES (%s, %s, %s, 'admin', TRUE, %s, %s)
                        ON CONFLICT (username) DO NOTHING;
                        """,
                        ("Administrador", admin_user, hash_password(admin_pass), agora, agora),
                    )
                    cur.execute(
                        """
                        INSERT INTO rpa_web_usuarios (nome, username, password_hash, cargo, ativo, criado_em, atualizado_em)
                        VALUES (%s, %s, %s, 'analista', TRUE, %s, %s)
                        ON CONFLICT (username) DO NOTHING;
                        """,
                        ("Analista Pavimento", analista_user, hash_password(analista_pass), agora, agora),
                    )
                    logger.info(
                        f"Tabela rpa_web_usuarios inicializada com usuários padrão: '{admin_user}' (admin) e '{analista_user}' (analista)."
                    )

        _TABELA_USUARIOS_GARANTIDA = True

    @classmethod
    def autenticar(cls, username: str, password: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Autentica usuário e retorna (user_dict, erro)."""
        cls.garantir_tabela_usuarios()
        uname = (username or "").strip().lower()
        if not uname or not password:
            return None, "Informe usuário e senha."

        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT id, nome, username, password_hash, cargo, ativo
                    FROM rpa_web_usuarios
                    WHERE LOWER(username) = %s
                    LIMIT 1;
                    """,
                    (uname,),
                )
                row = cur.fetchone()

        if not row:
            return None, "Usuário ou senha incorretos."
        if not row.get("ativo"):
            return None, "Este usuário está desativado. Contate o administrador."
        if not verify_password(password, row.get("password_hash") or ""):
            return None, "Usuário ou senha incorretos."

        cargo = (row.get("cargo") or "analista").strip().lower()
        if cargo not in VALID_CARGOS:
            cargo = "analista"

        return {
            "id": int(row["id"]),
            "nome": row["nome"],
            "username": row["username"],
            "cargo": cargo,
            "ativo": bool(row["ativo"]),
        }, None

    @classmethod
    def obter_usuario_sessao(cls, headers) -> Optional[Dict[str, Any]]:
        """Lê cookie da requisição, valida assinatura e consulta estado atualizado no banco."""
        token = extract_session_token_from_headers(headers)
        if not token:
            return None
        payload = parse_session_token(token)
        if not payload or not payload.get("uid"):
            return None

        cls.garantir_tabela_usuarios()
        try:
            with get_db_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, nome, username, cargo, ativo
                        FROM rpa_web_usuarios
                        WHERE id = %s AND ativo = TRUE
                        LIMIT 1;
                        """,
                        (int(payload["uid"]),),
                    )
                    row = cur.fetchone()
            if not row:
                return None
            cargo = (row.get("cargo") or "analista").strip().lower()
            if cargo not in VALID_CARGOS:
                cargo = "analista"
            return {
                "id": int(row["id"]),
                "nome": row["nome"],
                "username": row["username"],
                "cargo": cargo,
                "ativo": bool(row["ativo"]),
            }
        except Exception as e:
            logger.error(f"Erro ao validar sessão do usuário: {e}")
            return None

    @classmethod
    def listar_usuarios(cls) -> List[Dict[str, Any]]:
        """Lista todos os usuários cadastrados (sem expor password_hash)."""
        cls.garantir_tabela_usuarios()
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT
                        id, nome, username, cargo, ativo,
                        to_char(criado_em, 'DD/MM/YYYY HH24:MI') as criado_em_fmt,
                        to_char(atualizado_em, 'DD/MM/YYYY HH24:MI') as atualizado_em_fmt
                    FROM rpa_web_usuarios
                    ORDER BY CASE WHEN cargo = 'admin' THEN 0 ELSE 1 END, nome ASC;
                    """
                )
                return [dict(r) for r in cur.fetchall()]

    @classmethod
    def criar_usuario(cls, nome: str, username: str, password: str, cargo: str) -> Dict[str, Any]:
        """Cria um novo usuário (cargo 'admin' ou 'analista')."""
        cls.garantir_tabela_usuarios()
        nome_c = (nome or "").strip()
        uname_c = (username or "").strip().lower()
        cargo_c = (cargo or "analista").strip().lower()

        if not nome_c or not uname_c or not password:
            raise ValueError("Nome, usuário e senha são obrigatórios.")
        if len(password) < 4:
            raise ValueError("A senha deve ter no mínimo 4 caracteres.")
        if cargo_c not in VALID_CARGOS:
            raise ValueError("Cargo inválido. Use 'admin' ou 'analista'.")

        pwd_hash = hash_password(password)
        agora = get_agora_brt()
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT id FROM rpa_web_usuarios WHERE LOWER(username) = %s;", (uname_c,))
                if cur.fetchone():
                    raise ValueError(f"O usuário '{uname_c}' já existe.")
                cur.execute(
                    """
                    INSERT INTO rpa_web_usuarios (nome, username, password_hash, cargo, ativo, criado_em, atualizado_em)
                    VALUES (%s, %s, %s, %s, TRUE, %s, %s)
                    RETURNING id, nome, username, cargo, ativo;
                    """,
                    (nome_c, uname_c, pwd_hash, cargo_c, agora, agora),
                )
                novo = dict(cur.fetchone())
        return {"sucesso": True, "mensagem": f"Usuário '{nome_c}' (@{uname_c}) criado como {cargo_c}.", "usuario": novo}

    @classmethod
    def alterar_senha(cls, user_id: int, nova_senha: str) -> Dict[str, Any]:
        """Altera a senha de um usuário."""
        cls.garantir_tabela_usuarios()
        if not nova_senha or len(nova_senha) < 4:
            raise ValueError("A nova senha deve ter no mínimo 4 caracteres.")
        pwd_hash = hash_password(nova_senha)
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    UPDATE rpa_web_usuarios
                    SET password_hash = %s, atualizado_em = %s
                    WHERE id = %s
                    RETURNING id, nome, username;
                    """,
                    (pwd_hash, get_agora_brt(), int(user_id)),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError("Usuário não encontrado.")
        return {"sucesso": True, "mensagem": f"Senha de '{row['nome']}' atualizada com sucesso."}

    @classmethod
    def alterar_cargo(cls, user_id: int, novo_cargo: str, current_user_id: int) -> Dict[str, Any]:
        """Altera o cargo ('admin' ou 'analista') de um usuário."""
        cls.garantir_tabela_usuarios()
        cargo_c = (novo_cargo or "").strip().lower()
        if cargo_c not in VALID_CARGOS:
            raise ValueError("Cargo inválido. Use 'admin' ou 'analista'.")
        if int(user_id) == int(current_user_id) and cargo_c != "admin":
            raise ValueError("Você não pode remover seu próprio cargo de administrador.")
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    UPDATE rpa_web_usuarios
                    SET cargo = %s, atualizado_em = %s
                    WHERE id = %s
                    RETURNING id, nome, username, cargo;
                    """,
                    (cargo_c, get_agora_brt(), int(user_id)),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError("Usuário não encontrado.")
        return {"sucesso": True, "mensagem": f"Cargo de '{row['nome']}' alterado para {cargo_c}."}

    @classmethod
    def alternar_ativo(cls, user_id: int, current_user_id: int) -> Dict[str, Any]:
        """Ativa ou desativa um usuário."""
        cls.garantir_tabela_usuarios()
        if int(user_id) == int(current_user_id):
            raise ValueError("Você não pode desativar seu próprio usuário.")
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    UPDATE rpa_web_usuarios
                    SET ativo = NOT ativo, atualizado_em = %s
                    WHERE id = %s
                    RETURNING id, nome, username, ativo;
                    """,
                    (get_agora_brt(), int(user_id)),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError("Usuário não encontrado.")
        status_str = "ativado" if row["ativo"] else "desativado"
        return {"sucesso": True, "mensagem": f"Usuário '{row['nome']}' foi {status_str}."}
