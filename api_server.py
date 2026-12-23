import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src.auditoria_contratos import (
    exportar_csv_auditoria_contrato,
    obter_auditoria_contrato,
)
from src.contrato_bases import (
    SLUG_TO_BASE_COD,
    exportar_aba_auditoria_xlsx,
    exportar_base_contrato,
    gerar_modelo_contrato,
    importar_base_contrato,
    listar_importacoes_contrato,
)
from src.config import CLOUD_SYNC_ENABLED, get_agora_brt
from src.cloud_sync import CloudSyncService
from src.database import DataParser, DatabaseService
from src.pavimento_importer import (
    gerar_modelo_pavimento_csv,
    gerar_modelo_pavimento_xlsx,
    import_pavimento_file,
    inspect_file_dates,
    listar_historico_importacoes,
)
from src.web_auth import (
    CONTRATOS_CONFIG,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    WebAuthService,
    create_session_token,
)

BASE_DIR = Path(__file__).resolve().parent


def _resolve_frontend_dist() -> Path:
    env_dist = os.getenv("FRONTEND_DIST_DIR", "").strip()
    if env_dist:
        env_path = Path(env_dist)
        if (env_path / "index.html").is_file():
            return env_path
    local_dist = BASE_DIR / "frontend" / "dist"
    if (local_dist / "index.html").is_file():
        return local_dist
    fallback = Path("/opt/frontend_dist")
    if (fallback / "index.html").is_file():
        return fallback
    return local_dist


FRONTEND_DIST = _resolve_frontend_dist()
DATA_MINIMA_SISTEMA = date(2026, 4, 16)  # Início do Ciclo 05/2026 (16/04 a 15/05)
_SCHEDULER_STARTED = False


def _clamp_data_inicio(d: Optional[date], default_min: bool = False) -> Optional[date]:
    if d is None:
        return DATA_MINIMA_SISTEMA if default_min else None
    return max(d, DATA_MINIMA_SISTEMA)

RUNNING_LOCK = threading.Lock()
IS_RUNNING = False
CURRENT_JOB_INFO: Dict[str, Any] = {}


def _json_default(obj: Any):
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    raise TypeError(f"Tipo não serializável: {type(obj)}")


def safe_json(data: Any, status_code: int = 200) -> Response:
    payload = json.dumps(data, default=_json_default, ensure_ascii=False)
    return Response(content=payload, status_code=status_code, media_type="application/json; charset=utf-8")


def calcular_proximo_disparo() -> Dict[str, str]:
    agora = get_agora_brt()
    horarios = [
        (1, 0, "Definitiva (Ontem)"),
        (9, 0, "Parcial (Hoje)"),
        (10, 0, "Parcial (Hoje)"),
        (11, 0, "Parcial (Hoje)"),
        (12, 0, "Parcial (Hoje)"),
        (13, 0, "Parcial (Hoje)"),
        (14, 0, "Parcial (Hoje)"),
        (15, 0, "Parcial (Hoje)"),
        (16, 0, "Parcial (Hoje)"),
        (17, 0, "Parcial (Hoje)"),
        (18, 0, "Parcial (Hoje)"),
    ]
    proximo = None
    tipo_proximo = ""
    for h, m, tipo in horarios:
        candidato = agora.replace(hour=h, minute=m, second=0, microsecond=0)
        if candidato > agora:
            proximo = candidato
            tipo_proximo = tipo
            break
    if not proximo:
        amanha = agora + timedelta(days=1)
        proximo = amanha.replace(hour=1, minute=0, second=0, microsecond=0)
        tipo_proximo = "Definitiva (Ontem)"

    diff = proximo - agora
    horas = int(diff.total_seconds() // 3600)
    minutos = int((diff.total_seconds() % 3600) // 60)
    return {
        "data_hora": proximo.strftime("%d/%m/%Y às %H:%M"),
        "tempo_restante": f"em {horas}h {minutos}min",
        "cron": f"{tipo_proximo} às {proximo.strftime('%H:%M')}",
    }


def ler_ultimos_logs(linhas: int = 150) -> str:
    log_path = BASE_DIR / "logs" / "execucao.log"
    if not log_path.exists():
        return "Arquivo de log ainda não criado. Execute a automação para visualizar os logs."
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as f:
            todas = f.readlines()
            ultimas = [ln.rstrip("\r\n") for ln in todas[-linhas:]]
            ultimas.reverse()
            return "\n".join(ultimas)
    except Exception as e:
        return f"Erro ao ler log: {e}"


def executar_rpa_background(data_alvo: Optional[str] = None, modulo: str = "all", origem: str = "manual"):
    global IS_RUNNING, CURRENT_JOB_INFO
    with RUNNING_LOCK:
        if IS_RUNNING:
            return False, "Já existe uma automação em andamento."
        IS_RUNNING = True
        CURRENT_JOB_INFO = {
            "inicio": get_agora_brt().strftime("%d/%m/%Y %H:%M:%S"),
            "data_alvo": data_alvo or "D-1 (Ontem)",
            "modulo": modulo,
            "origem": origem,
        }

    def _worker():
        global IS_RUNNING, CURRENT_JOB_INFO
        timeout_seg = 300 if modulo == "sync" else 1800
        log_path = BASE_DIR / "logs" / "execucao.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            cmd = [sys.executable, str(BASE_DIR / "main.py"), "--modulo", modulo, "--origem", origem]
            if data_alvo:
                cmd.extend(["--data", str(data_alvo)])
            with log_path.open("a", encoding="utf-8") as f:
                f.write("\n\n============================================================\n")
                f.write(f"EXECUÇÃO RPA BRK [{origem.upper()}] | {get_agora_brt().strftime('%d/%m/%Y %H:%M:%S')}\n")
                f.write(f"Alvo: {data_alvo or 'D-1 (Ontem)'} | Módulo: {modulo} | Origem: {origem} | Timeout: {timeout_seg}s\n")
                f.write("============================================================\n")
                f.flush()
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(BASE_DIR),
                    stdout=f,
                    stderr=subprocess.STDOUT,
                    start_new_session=(os.name != "nt"),
                )
                try:
                    proc.wait(timeout=timeout_seg)
                except subprocess.TimeoutExpired:
                    msg_to = f"Timeout excedido ({timeout_seg}s) — processo encerrado automaticamente pelo watchdog."
                    f.write(f"\n[WATCHDOG TIMEOUT] {msg_to}\n")
                    f.flush()
                    try:
                        if os.name != "nt":
                            os.killpg(proc.pid, signal.SIGTERM)
                        else:
                            proc.terminate()
                        proc.wait(timeout=5)
                    except Exception:
                        try:
                            if os.name != "nt":
                                os.killpg(proc.pid, signal.SIGKILL)
                            else:
                                proc.kill()
                        except Exception:
                            pass
                    try:
                        DatabaseService.registrar_execucao(
                            data_alvo=get_agora_brt().date(),
                            modulo=modulo,
                            status="FALHA",
                            fiscalizacao_linhas=0,
                            hidrometria_linhas=0,
                            correcoes_linhas=0,
                            detalhes_correcoes=[],
                            duracao_segundos=float(timeout_seg),
                            origem=origem,
                            mensagem=msg_to,
                        )
                    except Exception as db_err:
                        f.write(f"[WATCHDOG] Falha ao registrar timeout no banco: {db_err}\n")
                        f.flush()
        except Exception as e:
            with log_path.open("a", encoding="utf-8") as f:
                f.write(f"\n[ERRO NA EXECUÇÃO {origem.upper()}]: {e}\n")
        finally:
            with RUNNING_LOCK:
                IS_RUNNING = False
                CURRENT_JOB_INFO = {}

    threading.Thread(target=_worker, daemon=True).start()
    return True, f"Execução ({origem}) iniciada com sucesso em segundo plano!"


def loop_scheduler_background():
    """
    Thread daemon que roda junto com o servidor web em produção:
    - 09:00 até 18:00 (a cada 1h): Dispara a PARCIAL de HOJE (D-0).
    - 01:00: Dispara a DEFINITIVA de ONTEM (D-1).
    """
    horarios_parciais = [
        (9, 0), (10, 0), (11, 0), (12, 0),
        (13, 0), (14, 0), (15, 0), (16, 0),
        (17, 0), (18, 0),
    ]
    horario_definitiva = (1, 0)
    ultimo_disparo = None
    print("[SCHEDULER EMBUTIDO] Motor de agendamento automático iniciado (BRT).")

    while True:
        try:
            agora = get_agora_brt()
            chave_minuto = (agora.year, agora.month, agora.day, agora.hour, agora.minute)
            if chave_minuto != ultimo_disparo:
                if (agora.hour, agora.minute) == horario_definitiva:
                    ultimo_disparo = chave_minuto
                    print("[SCHEDULER] 01:00 BRT -> Disparando coleta DEFINITIVA (ontem)...")
                    executar_rpa_background(data_alvo="ontem", modulo="all", origem="definitiva")
                elif (agora.hour, agora.minute) in horarios_parciais:
                    ultimo_disparo = chave_minuto
                    print(f"[SCHEDULER] {agora.hour:02d}:{agora.minute:02d} BRT -> Disparando coleta PARCIAL (hoje)...")
                    executar_rpa_background(data_alvo="hoje", modulo="all", origem="parcial")
        except Exception as e:
            print(f"[SCHEDULER] Erro no loop de agendamento: {e}")
        time.sleep(15)


app = FastAPI(title="Plataforma RPA & Auditoria BM", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:8090",
        "http://127.0.0.1:8090",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    global _SCHEDULER_STARTED
    try:
        WebAuthService.garantir_tabela_usuarios()
    except Exception as e:
        print(f"[AUTH] Aviso ao inicializar tabela de usuários: {e}")

    enable_sched = (os.getenv("ENABLE_SCHEDULER", "true") or "true").strip().lower() not in ("0", "false", "no")
    if enable_sched and not _SCHEDULER_STARTED:
        _SCHEDULER_STARTED = True
        threading.Thread(target=loop_scheduler_background, daemon=True).start()


@app.get("/health")
def health():
    return {"status": "ok", "frontend_ready": (FRONTEND_DIST / "index.html").is_file()}


# ---------------------------------------------------------------------------
# Auth Dependencies
# ---------------------------------------------------------------------------

def _is_https_request(request: Request) -> bool:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded_proto == "https"


def _allows_query_token(request: Request) -> bool:
    if request.method != "GET":
        return False
    path = request.url.path
    if path in ("/api/pavimento/print", "/api/pavimento/importar/modelo"):
        return True
    if path.startswith("/api/bases/") and path.endswith(("/modelo", "/exportar")):
        return True
    if path.startswith("/api/auditoria/") and path.endswith(("/csv", "/xlsx")):
        return True
    return False


def get_current_user(request: Request) -> Dict[str, Any]:
    fallback_token = request.query_params.get("token") if _allows_query_token(request) else None
    user = WebAuthService.obter_usuario_sessao(request.headers, fallback_token=fallback_token)
    if not user:
        raise HTTPException(status_code=401, detail="Sessão expirada ou não autenticada.")
    return user


def require_admin(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if (user.get("cargo") or "").lower() != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores.")
    return user


def require_contrato(contrato_cod: str):
    def _dep(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
        if not WebAuthService.usuario_tem_contrato(user, contrato_cod):
            raise HTTPException(status_code=403, detail=f"Sem permissão para o contrato {contrato_cod}.")
        return user
    return _dep


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------

class LoginPayload(BaseModel):
    username: str
    password: str
    next: Optional[str] = None


class ExecutarPayload(BaseModel):
    data: Optional[str] = None
    modulo: str = "all"


class CriarUsuarioPayload(BaseModel):
    nome: str
    username: str
    password: str
    cargo: str = "analista"
    contratos: Optional[List[str]] = None


class AlterarContratosPayload(BaseModel):
    user_id: int
    contratos: List[str] = []


class AlterarSenhaPayload(BaseModel):
    user_id: int
    nova_senha: str


class AlterarCargoPayload(BaseModel):
    user_id: int
    cargo: str


class ToggleUsuarioPayload(BaseModel):
    user_id: int


class RevisaoPavimentoPayload(BaseModel):
    ordem_servico: str
    status_revisao: str
    metragem_corrigida: Optional[Any] = None
    observacao: str = ""
    registro_id: Optional[int] = None


# ---------------------------------------------------------------------------
# Auth Endpoints
# ---------------------------------------------------------------------------

@app.post("/api/login")
def api_login(payload: LoginPayload, request: Request):
    user, erro = WebAuthService.autenticar(payload.username, payload.password)
    if erro or not user:
        return JSONResponse(status_code=401, content={"sucesso": False, "erro": erro or "Credenciais inválidas."})

    token = create_session_token(user)
    dest = WebAuthService.rota_inicial_usuario(user)
    if payload.next and payload.next.startswith("/") and not payload.next.startswith("//"):
        dest = payload.next

    resp = JSONResponse(
        status_code=200,
        content={
            "sucesso": True,
            "redirect": dest,
            "token": token,
            "usuario": user,
            "contratos_config": CONTRATOS_CONFIG,
        },
    )
    is_https = _is_https_request(request)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="none" if is_https else "lax",
        secure=is_https,
        path="/",
    )
    return resp


@app.post("/api/logout")
def api_logout(request: Request):
    resp = JSONResponse(status_code=200, content={"sucesso": True})
    is_https = _is_https_request(request)
    resp.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        samesite="none" if is_https else "lax",
        secure=is_https,
    )
    return resp


@app.get("/api/me")
def api_me(user: Dict[str, Any] = Depends(get_current_user)):
    return safe_json({"usuario": user, "contratos_config": CONTRATOS_CONFIG})


# ---------------------------------------------------------------------------
# Admin Dashboard & RPA Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/status")
def api_status(user: Dict[str, Any] = Depends(require_admin)):
    resumo = DatabaseService.obter_resumo_dashboard()
    historico = resumo.get("historico", [])
    return safe_json({
        "is_running": IS_RUNNING,
        "job_info": CURRENT_JOB_INFO,
        "proximo_disparo": calcular_proximo_disparo(),
        "ultimo_disparo": historico[0] if historico else None,
        "totais": resumo.get("totais", {}),
        "banco_atual": resumo.get("banco_atual", {}),
        "anomalias_pavimento_recentes": resumo.get("anomalias_pavimento_recentes", 0),
        "cloud_sync_enabled": CLOUD_SYNC_ENABLED,
        "cloud_sync_configured": CloudSyncService.is_configured(),
        "historico": historico,
    })


@app.get("/api/logs")
def api_logs(linhas: int = Query(150, ge=20, le=1000), user: Dict[str, Any] = Depends(require_admin)):
    return PlainTextResponse(content=ler_ultimos_logs(linhas=linhas), media_type="text/plain; charset=utf-8")


@app.post("/api/executar")
def api_executar(payload: ExecutarPayload, user: Dict[str, Any] = Depends(require_admin)):
    sucesso, msg = executar_rpa_background(data_alvo=payload.data, modulo=payload.modulo)
    return safe_json({"sucesso": sucesso, "mensagem": msg}, status_code=200 if sucesso else 400)


@app.post("/api/sync-nuvem")
def api_sync_nuvem(user: Dict[str, Any] = Depends(require_admin)):
    if not CloudSyncService.is_configured():
        return safe_json(
            {"sucesso": False, "mensagem": "Sincronização com a nuvem não está configurada no arquivo .env."},
            status_code=400,
        )
    sucesso, msg = executar_rpa_background(data_alvo="hoje", modulo="sync", origem="manual")
    return safe_json({"sucesso": sucesso, "mensagem": msg}, status_code=200 if sucesso else 409)


# ---------------------------------------------------------------------------
# Users / RBAC Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/usuarios")
def api_listar_usuarios(user: Dict[str, Any] = Depends(require_admin)):
    return safe_json({"usuarios": WebAuthService.listar_usuarios()})


@app.post("/api/usuarios")
def api_criar_usuario(payload: CriarUsuarioPayload, user: Dict[str, Any] = Depends(require_admin)):
    try:
        res = WebAuthService.criar_usuario(
            nome=payload.nome,
            username=payload.username,
            password=payload.password,
            cargo=payload.cargo,
            contratos=payload.contratos,
        )
        return safe_json(res)
    except ValueError as ve:
        return safe_json({"sucesso": False, "erro": str(ve)}, status_code=400)


@app.post("/api/usuarios/contratos")
def api_alterar_contratos(payload: AlterarContratosPayload, user: Dict[str, Any] = Depends(require_admin)):
    try:
        res = WebAuthService.alterar_contratos(user_id=payload.user_id, contratos=payload.contratos)
        return safe_json(res)
    except ValueError as ve:
        return safe_json({"sucesso": False, "erro": str(ve)}, status_code=400)


@app.post("/api/usuarios/senha")
def api_alterar_senha(payload: AlterarSenhaPayload, user: Dict[str, Any] = Depends(require_admin)):
    try:
        res = WebAuthService.alterar_senha(user_id=payload.user_id, nova_senha=payload.nova_senha)
        return safe_json(res)
    except ValueError as ve:
        return safe_json({"sucesso": False, "erro": str(ve)}, status_code=400)


@app.post("/api/usuarios/cargo")
def api_alterar_cargo(payload: AlterarCargoPayload, user: Dict[str, Any] = Depends(require_admin)):
    try:
        res = WebAuthService.alterar_cargo(
            user_id=payload.user_id,
            novo_cargo=payload.cargo,
            current_user_id=user["id"],
        )
        return safe_json(res)
    except ValueError as ve:
        return safe_json({"sucesso": False, "erro": str(ve)}, status_code=400)


@app.post("/api/usuarios/toggle")
def api_toggle_usuario(payload: ToggleUsuarioPayload, user: Dict[str, Any] = Depends(require_admin)):
    try:
        res = WebAuthService.alternar_ativo(user_id=payload.user_id, current_user_id=user["id"])
        return safe_json(res)
    except ValueError as ve:
        return safe_json({"sucesso": False, "erro": str(ve)}, status_code=400)


# ---------------------------------------------------------------------------
# Auditoria de Contratos (Fiscalização, Hidrômetro, Pavimento Operacional)
# ---------------------------------------------------------------------------

SLUG_TO_CONTRATO = {
    "fiscalizacao": "fiscalizacao",
    "hidrometro": "hidrometro",
    "pavimento-operacional": "pavimento_operacional",
}


@app.get("/api/auditoria/{slug}")
def api_auditoria_contrato(
    slug: str,
    data_inicio: str = "",
    data_fim: str = "",
    agrupamento: str = "dia",
    equipe: str = "",
    status: str = "todos",
    busca: str = "",
    incluir_vistorias: str = "",
    pagina: int = 1,
    por_pagina: int = 50,
    user: Dict[str, Any] = Depends(get_current_user),
):
    contrato_cod = SLUG_TO_CONTRATO.get(slug)
    if not contrato_cod:
        raise HTTPException(status_code=404, detail="Contrato não encontrado.")
    if not WebAuthService.usuario_tem_contrato(user, contrato_cod):
        raise HTTPException(status_code=403, detail="Sem permissão para este contrato.")

    di = _clamp_data_inicio(DataParser.parse_date(data_inicio.strip()) if data_inicio.strip() else None)
    df = DataParser.parse_date(data_fim.strip()) if data_fim.strip() else None
    inc_raw = incluir_vistorias.strip().lower()
    inc_vist = (inc_raw in ("1", "true", "yes")) if inc_raw != "" else None

    dados = obter_auditoria_contrato(
        contrato=contrato_cod,
        data_inicio=di,
        data_fim=df,
        agrupamento=(agrupamento or "dia").strip().lower(),
        equipe=equipe.strip(),
        status_filtro=(status or "todos").strip().lower(),
        busca=busca,
        pagina=max(1, pagina),
        por_pagina=max(10, min(200, por_pagina)),
        incluir_vistorias=inc_vist,
    )
    return safe_json(dados)


@app.get("/api/auditoria/{slug}/csv")
def api_auditoria_contrato_csv(
    slug: str,
    tipo: str = "os",
    data_inicio: str = "",
    data_fim: str = "",
    agrupamento: str = "dia",
    equipe: str = "",
    status: str = "todos",
    busca: str = "",
    incluir_vistorias: str = "",
    user: Dict[str, Any] = Depends(get_current_user),
):
    contrato_cod = SLUG_TO_CONTRATO.get(slug)
    if not contrato_cod:
        raise HTTPException(status_code=404, detail="Contrato não encontrado.")
    if not WebAuthService.usuario_tem_contrato(user, contrato_cod):
        raise HTTPException(status_code=403, detail="Sem permissão para este contrato.")

    di = _clamp_data_inicio(DataParser.parse_date(data_inicio.strip()) if data_inicio.strip() else None)
    df = DataParser.parse_date(data_fim.strip()) if data_fim.strip() else None
    inc_raw = incluir_vistorias.strip().lower()
    inc_vist = (inc_raw in ("1", "true", "yes")) if inc_raw != "" else None

    payload, fname = exportar_csv_auditoria_contrato(
        contrato=contrato_cod,
        tipo_export=(tipo or "os").strip().lower(),
        data_inicio=di,
        data_fim=df,
        agrupamento=(agrupamento or "dia").strip().lower(),
        equipe=equipe.strip(),
        status_filtro=(status or "todos").strip().lower(),
        busca=busca,
        incluir_vistorias=inc_vist,
    )
    return Response(
        content=payload,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store, max-age=0",
        },
    )


@app.get("/api/auditoria/{slug}/xlsx")
def api_auditoria_contrato_aba_xlsx(
    slug: str,
    tipo: str = "periodo",
    data_inicio: str = "",
    data_fim: str = "",
    agrupamento: str = "dia",
    equipe: str = "",
    status: str = "todos",
    busca: str = "",
    incluir_vistorias: str = "",
    user: Dict[str, Any] = Depends(get_current_user),
):
    contrato_cod = SLUG_TO_CONTRATO.get(slug)
    if not contrato_cod:
        raise HTTPException(status_code=404, detail="Contrato não encontrado.")
    if not WebAuthService.usuario_tem_contrato(user, contrato_cod):
        raise HTTPException(status_code=403, detail="Sem permissão para este contrato.")

    di = _clamp_data_inicio(DataParser.parse_date(data_inicio.strip()) if data_inicio.strip() else None)
    df = DataParser.parse_date(data_fim.strip()) if data_fim.strip() else None
    inc_raw = incluir_vistorias.strip().lower()
    inc_vist = (inc_raw in ("1", "true", "yes")) if inc_raw != "" else None

    payload, fname = exportar_aba_auditoria_xlsx(
        contrato_cod=contrato_cod,
        tipo_export=(tipo or "periodo").strip().lower(),
        data_inicio=di,
        data_fim=df,
        agrupamento=(agrupamento or "dia").strip().lower(),
        equipe=equipe.strip(),
        status_filtro=(status or "todos").strip().lower(),
        busca=busca,
        incluir_vistorias=inc_vist,
    )
    return Response(
        content=payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store, max-age=0",
        },
    )


# ---------------------------------------------------------------------------
# Auditoria de Pavimento Comercial
# ---------------------------------------------------------------------------

@app.get("/api/pavimento/anomalias")
def api_pavimento_anomalias(
    todos: str = "0",
    data_inicio: str = "",
    data_fim: str = "",
    limite_passeio: float = 0.0,
    limite_mureta: float = 0.0,
    incluir_zeradas: str = "1",
    incluir_muito_baixas: str = "0",
    incluir_revisadas: str = "0",
    apenas_com_print: str = "0",
    apenas_concluidas: str = "1",
    busca: str = "",
    user: Dict[str, Any] = Depends(require_contrato("pavimento_comercial")),
):
    di_parsed = DataParser.parse_date(data_inicio.strip()) if data_inicio.strip() else (DATA_MINIMA_SISTEMA if todos == "1" else None)
    di = _clamp_data_inicio(di_parsed)
    df = DataParser.parse_date(data_fim.strip()) if data_fim.strip() else None

    dados = DatabaseService.obter_anomalias_pavimento(
        data_inicio=di,
        data_fim=df,
        limite_passeio=max(0.0, limite_passeio),
        limite_mureta=max(0.0, limite_mureta),
        incluir_zeradas=incluir_zeradas.lower() in ("1", "true", "yes"),
        incluir_muito_baixas=incluir_muito_baixas.lower() in ("1", "true", "yes"),
        incluir_revisadas=incluir_revisadas.lower() in ("1", "true", "yes"),
        apenas_com_print=apenas_com_print.lower() in ("1", "true", "yes"),
        apenas_concluidas=apenas_concluidas.lower() in ("1", "true", "yes"),
        busca=busca,
    )
    return safe_json(dados)


@app.get("/api/pavimento/print")
def api_pavimento_print(
    os: str = Query("", alias="os"),
    user: Dict[str, Any] = Depends(require_contrato("pavimento_comercial")),
):
    caminho = DatabaseService.caminho_print_pavimento(os.strip())
    if caminho and caminho.is_file():
        return FileResponse(path=str(caminho), media_type="image/png", headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Print não encontrado.")


@app.post("/api/pavimento/revisao")
def api_pavimento_revisao(
    payload: RevisaoPavimentoPayload,
    user: Dict[str, Any] = Depends(require_contrato("pavimento_comercial")),
):
    try:
        res = DatabaseService.salvar_revisao_pavimento(
            ordem_servico=payload.ordem_servico,
            status_revisao=payload.status_revisao,
            metragem_corrigida=payload.metragem_corrigida,
            observacao=payload.observacao,
            registro_id=payload.registro_id,
        )
        return safe_json(res)
    except ValueError as ve:
        return safe_json({"sucesso": False, "erro": str(ve)}, status_code=400)


@app.get("/api/pavimento/importacoes")
def api_pavimento_importacoes(user: Dict[str, Any] = Depends(require_contrato("pavimento_comercial"))):
    return safe_json({"historico": listar_historico_importacoes(limite=25)})


@app.get("/api/pavimento/importar/modelo")
def api_pavimento_modelo(
    formato: str = "xlsx",
    user: Dict[str, Any] = Depends(require_contrato("pavimento_comercial")),
):
    if formato.strip().lower() == "csv":
        payload = gerar_modelo_pavimento_csv()
        return Response(
            content=payload,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="modelo_base_pavimento_comercial.csv"'},
        )
    payload = gerar_modelo_pavimento_xlsx()
    return Response(
        content=payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="modelo_base_pavimento_comercial.xlsx"'},
    )


@app.post("/api/pavimento/importar/verificar-datas")
async def api_pavimento_verificar_datas(
    files: List[UploadFile] = File(...),
    date_format: str = Form("auto"),
    user: Dict[str, Any] = Depends(require_contrato("pavimento_comercial")),
):
    results = []
    for f in files:
        content = await f.read()
        results.append(inspect_file_dates(content=content, filename=f.filename or "arquivo.xlsx", date_format=date_format))
    return safe_json({"ok": True, "date_format": date_format, "files": results})


@app.post("/api/pavimento/importar")
async def api_pavimento_importar(
    files: List[UploadFile] = File(...),
    action: str = Form("substituir_data"),
    date_format: str = Form("auto"),
    user: Dict[str, Any] = Depends(require_contrato("pavimento_comercial")),
):
    resultados = []
    sucessos = 0
    erros = 0
    total_linhas = 0
    total_substituidas = 0
    total_preservadas = 0
    datas_lote: List[str] = []
    ajustes_data = 0
    mensagens_erro: List[str] = []

    for f in files:
        content = await f.read()
        fname = f.filename or "arquivo.xlsx"
        r = import_pavimento_file(
            content=content,
            filename=fname,
            usuario_id=user["id"],
            usuario_nome=user.get("nome") or user.get("username") or "Usuário",
            action=action,
            date_format=date_format,
        )
        resultados.append({"filename": fname, **r})
        if r.get("success"):
            sucessos += 1
            total_linhas += int(r.get("total_lines") or 0)
            total_substituidas += int(r.get("rows_replaced") or 0)
            total_preservadas += int(r.get("rows_preserved") or 0)
            for dt_str in r.get("unique_dates") or []:
                if dt_str not in datas_lote:
                    datas_lote.append(dt_str)
            if (r.get("date_check_info") or {}).get("auto_corrected"):
                ajustes_data += 1
        else:
            erros += 1
            mensagens_erro.append(f"{fname}: {r.get('message')}")

    if len(files) == 1:
        r0 = resultados[0]
        return safe_json(
            {
                "ok": bool(r0.get("success")),
                "sucessos": sucessos,
                "erros": erros,
                "total_linhas": total_linhas,
                "total_substituidas": total_substituidas,
                "total_preservadas": total_preservadas,
                "datas": datas_lote,
                "ajustes_data": ajustes_data,
                "mensagem": r0.get("message"),
                "resultados": resultados,
            },
            status_code=200 if r0.get("success") else 400,
        )

    partes = []
    if sucessos > 0:
        msg_ok = f"{sucessos}/{len(files)} arquivo(s) importado(s) ({total_linhas} linhas)"
        if datas_lote:
            msg_ok += f" | Datas: {', '.join(datas_lote)}"
        if total_substituidas > 0:
            msg_ok += f" | {total_substituidas} substituído(s)"
        if total_preservadas > 0:
            msg_ok += f" | {total_preservadas} validado(s) preservado(s)"
        partes.append(msg_ok)
    if mensagens_erro:
        partes.append("Falhas: " + " ; ".join(mensagens_erro))

    return safe_json(
        {
            "ok": sucessos > 0,
            "sucessos": sucessos,
            "erros": erros,
            "total_linhas": total_linhas,
            "total_substituidas": total_substituidas,
            "total_preservadas": total_preservadas,
            "datas": datas_lote,
            "ajustes_data": ajustes_data,
            "mensagem": " | ".join(partes),
            "resultados": resultados,
        },
        status_code=200 if sucessos > 0 else 400,
    )


# ---------------------------------------------------------------------------
# Importação & Exportação Unificada de Bases (Todos os 4 Contratos)
# ---------------------------------------------------------------------------

def _resolve_base_contrato(slug: str, user: Dict[str, Any]) -> str:
    cod = SLUG_TO_BASE_COD.get((slug or "").strip().lower())
    if not cod:
        raise HTTPException(status_code=404, detail="Contrato não encontrado.")
    if not WebAuthService.usuario_tem_contrato(user, cod):
        raise HTTPException(status_code=403, detail="Sem permissão para este contrato.")
    return cod


@app.get("/api/bases/{slug}/modelo")
def api_base_modelo(
    slug: str,
    formato: str = "xlsx",
    user: Dict[str, Any] = Depends(get_current_user),
):
    cod = _resolve_base_contrato(slug, user)
    payload, ctype, fname = gerar_modelo_contrato(cod, formato=formato)
    return Response(
        content=payload,
        media_type=ctype,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store, max-age=0",
        },
    )


@app.get("/api/bases/{slug}/exportar")
def api_base_exportar(
    slug: str,
    formato: str = "xlsx",
    data_inicio: str = "",
    data_fim: str = "",
    equipe: str = "",
    busca: str = "",
    user: Dict[str, Any] = Depends(get_current_user),
):
    cod = _resolve_base_contrato(slug, user)
    di = _clamp_data_inicio(DataParser.parse_date(data_inicio.strip()) if data_inicio.strip() else None, default_min=True)
    df = DataParser.parse_date(data_fim.strip()) if data_fim.strip() else None
    payload, ctype, fname = exportar_base_contrato(
        contrato_cod=cod,
        formato=formato,
        data_inicio=di,
        data_fim=df,
        equipe=equipe.strip(),
        busca=busca,
    )
    return Response(
        content=payload,
        media_type=ctype,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store, max-age=0",
        },
    )


@app.get("/api/bases/{slug}/importacoes")
def api_base_importacoes(
    slug: str,
    user: Dict[str, Any] = Depends(get_current_user),
):
    cod = _resolve_base_contrato(slug, user)
    return safe_json({"historico": listar_importacoes_contrato(cod, limite=20)})


@app.post("/api/bases/{slug}/importar")
async def api_base_importar(
    slug: str,
    files: List[UploadFile] = File(...),
    action: str = Form("substituir_data"),
    date_format: str = Form("auto"),
    user: Dict[str, Any] = Depends(get_current_user),
):
    cod = _resolve_base_contrato(slug, user)
    resultados = []
    sucessos = 0
    erros = 0
    total_linhas = 0
    mensagens: List[str] = []

    for f in files:
        content = await f.read()
        fname = f.filename or "arquivo.xlsx"
        try:
            r = importar_base_contrato(
                contrato_cod=cod,
                content=content,
                filename=fname,
                usuario_id=user["id"],
                usuario_nome=user.get("nome") or user.get("username") or "Usuário",
                action=action,
                date_format=date_format,
            )
        except Exception as exc:
            r = {"success": False, "message": str(exc)}

        resultados.append({"filename": fname, **r})
        if r.get("success"):
            sucessos += 1
            total_linhas += int(r.get("total_lines") or 0)
            if r.get("message"):
                mensagens.append(r["message"])
        else:
            erros += 1
            mensagens.append(f"{fname}: {r.get('message') or 'Falha ao importar'}")

    return safe_json(
        {
            "ok": sucessos > 0,
            "sucessos": sucessos,
            "erros": erros,
            "total_linhas": total_linhas,
            "mensagem": " | ".join(mensagens),
            "resultados": resultados,
        },
        status_code=200 if sucessos > 0 else 400,
    )


# ---------------------------------------------------------------------------
# SPA Static Serving (when frontend/dist is built)
# ---------------------------------------------------------------------------

if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Endpoint não encontrado.")
    index_file = FRONTEND_DIST / "index.html"
    if index_file.is_file():
        return FileResponse(str(index_file))
    return JSONResponse(
        status_code=200,
        content={"status": "API FastAPI rodando. Use o Vite em http://localhost:5173 ou rode npm run build em frontend/."},
    )


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", os.getenv("API_PORT", "8090")))
    uvicorn.run("api_server:app", host="0.0.0.0", port=port, reload=False)
