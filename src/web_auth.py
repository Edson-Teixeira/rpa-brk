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

CONTRATOS_CONFIG = [
    {
        "codigo": "fiscalizacao",
        "nome": "Fiscalização",
        "nome_curto": "Fiscalização",
        "rota": "/auditoria-fiscalizacao",
        "cor": "sky",
        "icone": "fa-clipboard-check",
    },
    {
        "codigo": "hidrometro",
        "nome": "Hidrômetro",
        "nome_curto": "Hidrômetro",
        "rota": "/auditoria-hidrometro",
        "cor": "cyan",
        "icone": "fa-gauge-high",
    },
    {
        "codigo": "pavimento_operacional",
        "nome": "Pavimento Operacional",
        "nome_curto": "Pav. Operacional",
        "rota": "/auditoria-pavimento-operacional",
        "cor": "emerald",
        "icone": "fa-road",
    },
    {
        "codigo": "pavimento_comercial",
        "nome": "Pavimento Comercial",
        "nome_curto": "Pav. Comercial",
        "rota": "/auditoria-pavimento",
        "cor": "amber",
        "icone": "fa-ruler-combined",
    },
]
VALID_CONTRATOS = tuple(c["codigo"] for c in CONTRATOS_CONFIG)
CONTRATOS_MAP = {c["codigo"]: c for c in CONTRATOS_CONFIG}

_TABELA_USUARIOS_GARANTIDA = False


def normalizar_contratos(contratos: Any, strict: bool = False) -> List[str]:
    """Normaliza lista/string de códigos de contratos preservando a ordem oficial."""
    if contratos is None:
        return []
    if isinstance(contratos, str):
        brutos = [p.strip().lower() for p in contratos.split(",") if p.strip()]
    elif isinstance(contratos, (list, tuple, set)):
        brutos = [str(p).strip().lower() for p in contratos if str(p).strip()]
    else:
        brutos = []

    if strict:
        invalidos = [c for c in brutos if c not in CONTRATOS_MAP]
        if invalidos:
            raise ValueError(f"Contrato(s) inválido(s): {', '.join(invalidos)}")

    vistos = set(brutos)
    return [c for c in VALID_CONTRATOS if c in vistos]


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
    """Extrai o token de sessão a partir do header Authorization (Bearer) ou Cookie."""
    if not headers:
        return None
    auth_header = headers.get("Authorization") or headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        bearer_token = auth_header[7:].strip()
        if bearer_token:
            return bearer_token
    cookie_header = headers.get("Cookie") or headers.get("cookie")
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
                        contratos TEXT[] NOT NULL DEFAULT ARRAY['pavimento_comercial']::TEXT[],
                        ativo BOOLEAN NOT NULL DEFAULT TRUE,
                        criado_em TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                        atualizado_em TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_rpa_web_usuarios_username ON rpa_web_usuarios(username);"
                )

                # Migração idempotente da coluna 'contratos' para bases já existentes
                cur.execute(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'rpa_web_usuarios'
                      AND column_name = 'contratos';
                    """
                )
                if not cur.fetchone():
                    cur.execute(
                        """
                        ALTER TABLE rpa_web_usuarios
                        ADD COLUMN IF NOT EXISTS contratos TEXT[] NOT NULL
                        DEFAULT ARRAY['pavimento_comercial']::TEXT[];
                        """
                    )
                    cur.execute(
                        """
                        UPDATE rpa_web_usuarios
                        SET contratos = %s
                        WHERE LOWER(cargo) = 'admin';
                        """,
                        (list(VALID_CONTRATOS),),
                    )
                    logger.info("Coluna 'contratos' adicionada em rpa_web_usuarios (admins atualizados com todos os contratos).")

                # Seed inicial apenas se a tabela ainda estiver vazia
                cur.execute("SELECT COUNT(*) FROM rpa_web_usuarios;")
                total = int(cur.fetchone()[0] or 0)
                if total == 0:
                    agora = get_agora_brt()
                    cur.execute(
                        """
                        INSERT INTO rpa_web_usuarios (nome, username, password_hash, cargo, contratos, ativo, criado_em, atualizado_em)
                        VALUES (%s, %s, %s, 'admin', %s, TRUE, %s, %s)
                        ON CONFLICT (username) DO NOTHING;
                        """,
                        ("Administrador", admin_user, hash_password(admin_pass), list(VALID_CONTRATOS), agora, agora),
                    )
                    cur.execute(
                        """
                        INSERT INTO rpa_web_usuarios (nome, username, password_hash, cargo, contratos, ativo, criado_em, atualizado_em)
                        VALUES (%s, %s, %s, 'analista', %s, TRUE, %s, %s)
                        ON CONFLICT (username) DO NOTHING;
                        """,
                        ("Analista Pavimento", analista_user, hash_password(analista_pass), ["pavimento_comercial"], agora, agora),
                    )
                    logger.info(
                        f"Tabela rpa_web_usuarios inicializada com usuários padrão: '{admin_user}' (admin) e '{analista_user}' (analista)."
                    )

        _TABELA_USUARIOS_GARANTIDA = True

    @staticmethod
    def contratos_acessiveis(user: Optional[Dict[str, Any]]) -> List[str]:
        """Retorna os códigos de contratos que o usuário pode acessar (Admin acessa todos)."""
        if not user:
            return []
        if (user.get("cargo") or "").strip().lower() == "admin":
            return list(VALID_CONTRATOS)
        return normalizar_contratos(user.get("contratos"))

    @classmethod
    def usuario_tem_contrato(cls, user: Optional[Dict[str, Any]], contrato_codigo: str) -> bool:
        """Verifica se o usuário possui acesso ao contrato informado."""
        if not user:
            return False
        if (user.get("cargo") or "").strip().lower() == "admin":
            return True
        return (contrato_codigo or "").strip().lower() in cls.contratos_acessiveis(user)

    @classmethod
    def rota_inicial_usuario(cls, user: Optional[Dict[str, Any]]) -> str:
        """Determina a rota inicial ideal após login conforme cargo e contratos atribuídos."""
        if not user:
            return "/login"
        if (user.get("cargo") or "").strip().lower() == "admin":
            return "/"
        acessiveis = cls.contratos_acessiveis(user)
        if acessiveis:
            return CONTRATOS_MAP[acessiveis[0]]["rota"]
        return "/sem-acesso"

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
                    SELECT id, nome, username, password_hash, cargo,
                           COALESCE(contratos, ARRAY[]::TEXT[]) AS contratos, ativo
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
        contratos = list(VALID_CONTRATOS) if cargo == "admin" else normalizar_contratos(row.get("contratos"))

        return {
            "id": int(row["id"]),
            "nome": row["nome"],
            "username": row["username"],
            "cargo": cargo,
            "contratos": contratos,
            "ativo": bool(row["ativo"]),
        }, None

    @classmethod
    def obter_usuario_sessao(cls, headers, fallback_token: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Lê token da requisição (Bearer/Cookie ou fallback), valida assinatura e consulta estado atualizado no banco."""
        token = extract_session_token_from_headers(headers) or ((fallback_token or "").strip() or None)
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
                        SELECT id, nome, username, cargo,
                               COALESCE(contratos, ARRAY[]::TEXT[]) AS contratos, ativo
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
            contratos = list(VALID_CONTRATOS) if cargo == "admin" else normalizar_contratos(row.get("contratos"))
            return {
                "id": int(row["id"]),
                "nome": row["nome"],
                "username": row["username"],
                "cargo": cargo,
                "contratos": contratos,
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
                        id, nome, username, cargo,
                        COALESCE(contratos, ARRAY[]::TEXT[]) AS contratos,
                        ativo,
                        to_char(criado_em, 'DD/MM/YYYY HH24:MI') as criado_em_fmt,
                        to_char(atualizado_em, 'DD/MM/YYYY HH24:MI') as atualizado_em_fmt
                    FROM rpa_web_usuarios
                    ORDER BY CASE WHEN cargo = 'admin' THEN 0 ELSE 1 END, nome ASC;
                    """
                )
                rows = []
                for r in cur.fetchall():
                    item = dict(r)
                    item["contratos"] = normalizar_contratos(item.get("contratos"))
                    rows.append(item)
                return rows

    @classmethod
    def criar_usuario(
        cls,
        nome: str,
        username: str,
        password: str,
        cargo: str,
        contratos: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Cria um novo usuário (cargo 'admin' ou 'analista') com a flag multi-contrato."""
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

        if cargo_c == "admin":
            contratos_c = normalizar_contratos(contratos, strict=True) if contratos else list(VALID_CONTRATOS)
        else:
            contratos_c = normalizar_contratos(contratos, strict=True) if contratos is not None else ["pavimento_comercial"]
            if not contratos_c:
                raise ValueError("Selecione ao menos um contrato para o usuário Analista.")

        pwd_hash = hash_password(password)
        agora = get_agora_brt()
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT id FROM rpa_web_usuarios WHERE LOWER(username) = %s;", (uname_c,))
                if cur.fetchone():
                    raise ValueError(f"O usuário '{uname_c}' já existe.")
                cur.execute(
                    """
                    INSERT INTO rpa_web_usuarios (nome, username, password_hash, cargo, contratos, ativo, criado_em, atualizado_em)
                    VALUES (%s, %s, %s, %s, %s, TRUE, %s, %s)
                    RETURNING id, nome, username, cargo, contratos, ativo;
                    """,
                    (nome_c, uname_c, pwd_hash, cargo_c, contratos_c, agora, agora),
                )
                novo = dict(cur.fetchone())
                novo["contratos"] = normalizar_contratos(novo.get("contratos"))
        return {"sucesso": True, "mensagem": f"Usuário '{nome_c}' (@{uname_c}) criado como {cargo_c}.", "usuario": novo}

    @classmethod
    def alterar_contratos(cls, user_id: int, contratos: List[str]) -> Dict[str, Any]:
        """Atualiza a lista de contratos permitidos para um usuário."""
        cls.garantir_tabela_usuarios()
        contratos_c = normalizar_contratos(contratos, strict=True)
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    UPDATE rpa_web_usuarios
                    SET contratos = %s, atualizado_em = %s
                    WHERE id = %s
                    RETURNING id, nome, username, cargo, contratos;
                    """,
                    (contratos_c, get_agora_brt(), int(user_id)),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError("Usuário não encontrado.")
                atual = dict(row)
                atual["contratos"] = normalizar_contratos(atual.get("contratos"))
        nomes = [CONTRATOS_MAP[c]["nome"] for c in atual["contratos"]]
        resumo = ", ".join(nomes) if nomes else "Nenhum contrato"
        return {
            "sucesso": True,
            "mensagem": f"Contratos de '{atual['nome']}' atualizados: {resumo}.",
            "usuario": atual,
        }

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
