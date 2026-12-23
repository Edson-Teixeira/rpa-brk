import sys
import os
import re
import html
import json
import time
import subprocess
import threading
from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
from email.parser import BytesParser
from email.policy import default as email_policy_default
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import urllib.parse
import logging

from src.config import FUSO_BRT, get_agora_brt, brt_converter
from src.database import DatabaseService, DataParser
from src.web_auth import (
    CONTRATOS_CONFIG,
    CONTRATOS_MAP,
    WebAuthService,
    create_session_token,
    build_session_cookie_header,
    build_clear_session_cookie_header,
)
from src.auditoria_contratos import (
    obter_auditoria_contrato,
    exportar_csv_auditoria_contrato,
    render_html_auditoria_contrato,
    render_barra_contratos_html,
    render_html_sem_acesso,
)
from src.pavimento_importer import (
    inspect_file_dates,
    import_pavimento_file,
    listar_historico_importacoes,
    gerar_modelo_pavimento_xlsx,
    gerar_modelo_pavimento_csv,
)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB


def is_safe_next_url(next_url: str) -> bool:
    """Aceita apenas redirecionamentos internos relativos seguros."""
    if not next_url:
        return False
    u = next_url.strip()
    if not u.startswith("/") or u.startswith("//"):
        return False
    if u.startswith("/login") or u.startswith("/logout"):
        return False
    return True


def parse_multipart_form_data(content_type: str, body: bytes):
    """
    Faz parsing de multipart/form-data usando stdlib (email.parser) sem depender do módulo cgi.
    Retorna (fields: dict[str, list[str]], files: list[tuple[field_name, filename, bytes]]).
    """
    if not content_type or "multipart/form-data" not in content_type.lower():
        raise ValueError("Content-Type multipart/form-data obrigatório.")

    raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    msg = BytesParser(policy=email_policy_default).parsebytes(raw_msg)
    if not msg.is_multipart():
        raise ValueError("Corpo multipart inválido.")

    fields = {}
    files = []
    for part in msg.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if payload is None:
            payload = b""
        if filename is not None:
            if filename.strip():
                files.append((name, os.path.basename(filename.strip()), payload))
        else:
            charset = part.get_content_charset() or "utf-8"
            val = payload.decode(charset, errors="replace")
            fields.setdefault(name, []).append(val)

    return fields, files


def render_html_login(error_msg: str = "", username: str = "", next_url: str = "") -> str:
    err_block = ""
    if error_msg:
        err_block = (
            '<div class="rounded-xl border border-rose-500/40 bg-rose-500/15 px-3.5 py-2.5 text-xs text-rose-200 '
            'flex items-center gap-2 mb-4">'
            '<i class="fa-solid fa-circle-exclamation text-rose-400"></i>'
            f'<span>{html.escape(error_msg)}</span>'
            '</div>'
        )
    safe_next = next_url if is_safe_next_url(next_url) else ""
    return (
        HTML_LOGIN
        .replace("{{ERROR_BLOCK}}", err_block)
        .replace("{{USERNAME_VAL}}", html.escape(username or ""))
        .replace("{{NEXT_VAL}}", html.escape(safe_next))
    )


def render_html_dashboard(user: dict) -> str:
    nome = html.escape(user.get("nome") or user.get("username") or "Admin")
    user_controls = (
        f'<span class="hidden xl:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800/90 '
        f'border border-slate-700 text-[11px] text-slate-300">'
        f'<i class="fa-solid fa-user-shield text-indigo-400"></i>'
        f'<strong class="text-white">{nome}</strong>'
        f'<span class="px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-300 text-[10px] font-bold uppercase">Admin</span>'
        f'</span>'
        f'<button onclick="abrirModalUsuarios()" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 '
        f'text-slate-200 border border-slate-700 text-xs font-medium transition flex items-center gap-1.5 shadow-sm" '
        f'title="Gerenciar usuários (Admin / Analista)">'
        f'<i class="fa-solid fa-users-gear text-xs text-indigo-400"></i>'
        f'<span>Usuários</span>'
        f'</button>'
        f'<a href="/logout" class="px-3 py-1.5 rounded-lg bg-rose-500/10 hover:bg-rose-500/20 text-rose-300 '
        f'border border-rose-500/30 text-xs font-medium transition flex items-center gap-1.5" title="Sair da conta">'
        f'<i class="fa-solid fa-right-from-bracket text-xs"></i>'
        f'<span>Sair</span>'
        f'</a>'
    )
    return HTML_DASHBOARD.replace("{{USER_CONTROLS}}", user_controls)


def render_html_auditoria_pavimento(user: dict) -> str:
    is_admin = (user.get("cargo") == "admin")
    nome = html.escape(user.get("nome") or user.get("username") or "Usuário")
    if is_admin:
        logo_open = (
            '<a href="/" class="w-9 h-9 rounded-xl bg-amber-500/20 border border-amber-500/30 '
            'flex items-center justify-center text-amber-400 font-bold hover:bg-amber-500/30 transition" '
            'title="Voltar ao Painel Principal">'
        )
        logo_close = "</a>"
        btn_voltar = (
            '<a href="/" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 '
            'hover:text-white border border-slate-700 text-xs font-medium transition flex items-center gap-1.5">'
            '<i class="fa-solid fa-arrow-left text-xs"></i>'
            'Painel Principal'
            '</a>'
        )
        cargo_pill = '<span class="px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-300 text-[10px] font-bold uppercase">Admin</span>'
        cargo_icon = '<i class="fa-solid fa-user-shield text-indigo-400"></i>'
    else:
        logo_open = (
            '<div class="w-9 h-9 rounded-xl bg-amber-500/20 border border-amber-500/30 '
            'flex items-center justify-center text-amber-400 font-bold">'
        )
        logo_close = "</div>"
        btn_voltar = ""
        cargo_pill = '<span class="px-1.5 py-0.5 rounded bg-sky-500/20 text-sky-300 text-[10px] font-bold uppercase">Analista</span>'
        cargo_icon = '<i class="fa-solid fa-user-check text-sky-400"></i>'

    user_badge = (
        f'<span class="hidden md:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800/90 '
        f'border border-slate-700 text-[11px] text-slate-300">'
        f'{cargo_icon}'
        f'<strong class="text-white">{nome}</strong>'
        f'{cargo_pill}'
        f'</span>'
        f'<a href="/logout" class="px-3 py-1.5 rounded-lg bg-rose-500/10 hover:bg-rose-500/20 text-rose-300 '
        f'border border-rose-500/30 text-xs font-medium transition flex items-center gap-1.5" title="Sair da conta">'
        f'<i class="fa-solid fa-right-from-bracket text-xs"></i>'
        f'<span>Sair</span>'
        f'</a>'
    )

    barra_contratos = render_barra_contratos_html(user, contrato_ativo="pavimento_comercial")

    return (
        HTML_AUDITORIA_PAVIMENTO
        .replace("{{LOGO_OPEN}}", logo_open)
        .replace("{{LOGO_CLOSE}}", logo_close)
        .replace("{{BTN_VOLTAR_PAINEL}}", btn_voltar)
        .replace("{{USER_BADGE_PAV}}", user_badge)
        .replace("{{BARRA_CONTRATOS_PAV}}", barra_contratos)
    )


HTML_LOGIN = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Login | Painel RPA BRK</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap');
        body { font-family: 'Inter', sans-serif; }
        .glass-card {
            background: rgba(15, 23, 42, 0.85);
            backdrop-filter: blur(16px);
            border: 1px solid rgba(255, 255, 255, 0.08);
        }
    </style>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen flex items-center justify-center p-4 relative overflow-hidden">
    <div class="pointer-events-none fixed inset-0">
        <div class="absolute -top-32 -left-32 w-96 h-96 bg-blue-600/15 rounded-full blur-3xl"></div>
        <div class="absolute -bottom-32 -right-32 w-96 h-96 bg-amber-500/10 rounded-full blur-3xl"></div>
    </div>

    <div class="glass-card rounded-2xl w-full max-w-md p-8 shadow-2xl relative z-10">
        <div class="text-center mb-7">
            <div class="w-14 h-14 mx-auto mb-4 rounded-2xl bg-gradient-to-br from-blue-600/25 to-amber-500/20 border border-blue-500/30 flex items-center justify-center text-blue-400 text-2xl shadow-lg">
                <i class="fa-solid fa-shield-halved"></i>
            </div>
            <h1 class="text-xl font-extrabold tracking-tight text-white">Painel RPA BRK</h1>
            <p class="text-xs text-slate-400 mt-1">Acesse com seu usuário e senha corporativos</p>
        </div>

        {{ERROR_BLOCK}}

        <form method="POST" action="/login" class="space-y-4">
            <input type="hidden" name="next" value="{{NEXT_VAL}}">

            <div>
                <label for="username" class="block text-xs font-semibold text-slate-300 mb-1.5">Usuário</label>
                <div class="relative">
                    <i class="fa-solid fa-user text-slate-500 text-xs absolute left-3.5 top-1/2 -translate-y-1/2"></i>
                    <input type="text" id="username" name="username" value="{{USERNAME_VAL}}" placeholder="Ex: admin ou analista" required autofocus
                        class="w-full bg-slate-950/90 border border-slate-700 rounded-xl pl-9 pr-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition">
                </div>
            </div>

            <div>
                <label for="password" class="block text-xs font-semibold text-slate-300 mb-1.5">Senha</label>
                <div class="relative">
                    <i class="fa-solid fa-lock text-slate-500 text-xs absolute left-3.5 top-1/2 -translate-y-1/2"></i>
                    <input type="password" id="password" name="password" placeholder="••••••••" required
                        class="w-full bg-slate-950/90 border border-slate-700 rounded-xl pl-9 pr-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition">
                </div>
            </div>

            <button type="submit" class="w-full mt-2 py-2.5 px-4 rounded-xl bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white text-sm font-semibold transition flex items-center justify-center gap-2 shadow-lg shadow-blue-900/30">
                <span>Entrar no Sistema</span>
                <i class="fa-solid fa-arrow-right text-xs"></i>
            </button>
        </form>

        <div class="mt-6 pt-4 border-t border-slate-800/90 text-center text-[11px] text-slate-500">
            Perfis ativos: <span class="text-indigo-400 font-medium">Admin</span> (acesso completo) &bull;
            <span class="text-sky-400 font-medium">Analista</span> (acesso por contrato liberado)
        </div>
    </div>
</body>
</html>
"""

logging.Formatter.converter = staticmethod(brt_converter)

# Variáveis globais de controle
IS_RUNNING = False
RUNNING_LOCK = threading.Lock()
CURRENT_JOB_INFO = {}

class CustomJSONEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, (datetime, date)):
            return obj.isoformat()
        if isinstance(obj, Decimal):
            return float(obj)
        return super().default(obj)


def calcular_proximo_disparo():
    """Calcula o próximo disparo agendado (Parciais 09h-18h de hoje ou Definitiva 01h de ontem)."""
    agora = get_agora_brt()
    
    # Lista de horários do dia com seus tipos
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
        # Se passou das 18:00, o próximo é 01:00 de amanhã
        amanha = agora + timedelta(days=1)
        proximo = amanha.replace(hour=1, minute=0, second=0, microsecond=0)
        tipo_proximo = "Definitiva (Ontem)"
    
    diff = proximo - agora
    horas = int(diff.total_seconds() // 3600)
    minutos = int((diff.total_seconds() % 3600) // 60)
    
    return {
        "data_hora": proximo.strftime("%d/%m/%Y às %H:%M"),
        "tempo_restante": f"em {horas}h {minutos}min",
        "cron": f"{tipo_proximo} às {proximo.strftime('%H:%M')}"
    }


def executar_rpa_background(data_alvo: str = None, modulo: str = "all", origem: str = "manual"):
    global IS_RUNNING, CURRENT_JOB_INFO
    with RUNNING_LOCK:
        if IS_RUNNING:
            return False, "Já existe uma automação em andamento."
        IS_RUNNING = True
        CURRENT_JOB_INFO = {
            "inicio": get_agora_brt().strftime("%d/%m/%Y %H:%M:%S"),
            "data_alvo": data_alvo or "D-1 (Ontem)",
            "modulo": modulo,
            "origem": origem
        }

    def _worker():
        global IS_RUNNING, CURRENT_JOB_INFO
        try:
            cmd = [sys.executable, "main.py", "--modulo", modulo, "--origem", origem]
            if data_alvo:
                cmd.extend(["--data", str(data_alvo)])

            log_path = os.path.join(os.getcwd(), "logs", "execucao.log")
            os.makedirs(os.path.dirname(log_path), exist_ok=True)

            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"\n\n============================================================\n")
                f.write(f"EXECUÇÃO RPA BRK [{origem.upper()}] | {get_agora_brt().strftime('%d/%m/%Y %H:%M:%S')}\n")
                f.write(f"Alvo: {data_alvo or 'D-1 (Ontem)'} | Módulo: {modulo} | Origem: {origem}\n")
                f.write(f"============================================================\n")
                f.flush()

                proc = subprocess.Popen(
                    cmd,
                    stdout=f,
                    stderr=subprocess.STDOUT
                )
                proc.wait()
        except Exception as e:
            with open("logs/execucao.log", "a", encoding="utf-8") as f:
                f.write(f"\n[ERRO NA EXECUÇÃO {origem.upper()}]: {e}\n")
        finally:
            with RUNNING_LOCK:
                IS_RUNNING = False
                CURRENT_JOB_INFO = {}

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return True, f"Execução ({origem}) iniciada com sucesso em segundo plano!"


def loop_scheduler_background():
    """
    Thread daemon que roda junto com o servidor web, monitorando os horários:
    - 09:00 até 18:00 (a cada 1h): Dispara a PARCIAL de HOJE (D-0).
    - 01:00: Dispara a DEFINITIVA de ONTEM (D-1).
    """
    HORARIOS_PARCIAIS = [
        (9, 0), (10, 0), (11, 0), (12, 0),
        (13, 0), (14, 0), (15, 0), (16, 0),
        (17, 0), (18, 0)
    ]
    HORARIO_DEFINITIVA = (1, 0)

    ultimo_disparo = None
    print("[SCHEDULER EMBUTIDO] Motor de agendamento automático iniciado.")
    print("[SCHEDULER EMBUTIDO] Parciais (Hoje): 09:00 às 18:00 (a cada 1h, Horário de Brasília)")
    print("[SCHEDULER EMBUTIDO] Definitiva (Ontem): 01:00 (Horário de Brasília)")

    while True:
        try:
            agora = get_agora_brt()
            chave_minuto = (agora.year, agora.month, agora.day, agora.hour, agora.minute)

            if chave_minuto != ultimo_disparo:
                # 1. Definitiva (01:00) -> Ontem
                if (agora.hour, agora.minute) == HORARIO_DEFINITIVA:
                    ultimo_disparo = chave_minuto
                    print(f"\n[SCHEDULER] >>> Horário atingido (01:00)! Disparando carga DEFINITIVA de ontem...")
                    executar_rpa_background(data_alvo="ontem", modulo="all", origem="definitiva")

                # 2. Parciais (09:00 às 18:00) -> Hoje
                elif (agora.hour, agora.minute) in HORARIOS_PARCIAIS:
                    ultimo_disparo = chave_minuto
                    print(f"\n[SCHEDULER] >>> Horário atingido ({agora.hour:02d}:{agora.minute:02d})! Disparando carga PARCIAL de hoje...")
                    executar_rpa_background(data_alvo="hoje", modulo="all", origem="parcial")

        except Exception as e:
            print(f"[SCHEDULER] Erro no loop de agendamento: {e}")

        time.sleep(15)


def ler_ultimos_logs(linhas=150):
    log_path = os.path.join(os.getcwd(), "logs", "execucao.log")
    if not os.path.exists(log_path):
        return "Arquivo de log ainda não criado. Execute a automação para visualizar os logs."
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            todas = f.readlines()
            ultimas = [ln.rstrip("\r\n") for ln in todas[-linhas:]]
            ultimas.reverse()
            return "\n".join(ultimas)
    except Exception as e:
        return f"Erro ao ler log: {e}"


HTML_DASHBOARD = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Painel RPA BRK | Monitoramento & Auditoria</title>
    <!-- Tailwind CSS CDN -->
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');
        body { font-family: 'Inter', sans-serif; }
        pre, code { font-family: 'JetBrains Mono', monospace; }
        .glass-card {
            background: rgba(30, 41, 59, 0.7);
            backdrop-filter: blur(12px);
            border: 1px solid rgba(255, 255, 255, 0.08);
        }
        /* Custom scrollbar */
        ::-webkit-scrollbar { width: 8px; height: 8px; }
        ::-webkit-scrollbar-track { background: #0f172a; }
        ::-webkit-scrollbar-thumb { background: #334155; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: #475569; }
    </style>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen pb-16">

    <!-- Top Navigation Bar -->
    <header class="border-b border-slate-800 bg-slate-900/80 sticky top-0 z-40 backdrop-blur-md">
        <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-3.5 flex flex-wrap items-center justify-between gap-4">
            <div class="flex items-center gap-3">
                <div class="w-10 h-10 rounded-xl bg-blue-600/20 border border-blue-500/30 flex items-center justify-center text-blue-400 text-xl font-bold">
                    <i class="fa-solid fa-robot"></i>
                </div>
                <div>
                    <div class="flex items-center gap-2">
                        <h1 class="text-lg font-bold tracking-tight text-white">RPA BRK Ambiental</h1>
                        <span class="px-2 py-0.5 text-xs font-semibold rounded-full bg-blue-500/20 text-blue-400 border border-blue-500/30">Docker Server</span>
                    </div>
                    <p class="text-xs text-slate-400">Extração Diária de Fiscalização, Hidrometria & Pavimento Comercial</p>
                </div>
            </div>

            <div class="flex flex-wrap items-center gap-2.5">
                <span id="badge-timer" class="hidden lg:inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
                    <span class="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>
                    Agendado: Parciais (09h-18h) & Definitiva (01h)
                </span>
                <button onclick="carregarDados()" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white border border-slate-700 text-xs font-medium transition flex items-center gap-1.5 shadow-sm">
                    <i class="fa-solid fa-rotate text-xs" id="btn-refresh-icon"></i>
                    Atualizar
                </button>
                <button onclick="abrirModalExecucao()" class="px-3.5 py-1.5 rounded-lg bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white text-xs font-semibold transition flex items-center gap-1.5 shadow-md shadow-blue-900/30">
                    <i class="fa-solid fa-play text-xs"></i>
                    Executar Agora
                </button>
                {{USER_CONTROLS}}
            </div>
        </div>
        <!-- Barra de Acesso Rápido às Auditorias por Contrato -->
        <div class="border-t border-slate-800/80 bg-slate-950/60">
            <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-2 flex flex-wrap items-center gap-2">
                <span class="text-[10px] font-semibold uppercase tracking-wider text-slate-400 mr-1">
                    <i class="fa-solid fa-shield-halved mr-1 text-blue-400"></i>Auditorias &amp; BM:
                </span>
                <a href="/auditoria-fiscalizacao" class="px-3 py-1.5 rounded-lg bg-sky-500/10 hover:bg-sky-500/20 text-sky-300 border border-sky-500/30 text-xs font-semibold transition flex items-center gap-1.5 shadow-sm">
                    <i class="fa-solid fa-clipboard-check text-sky-400"></i>
                    <span>Fiscalização</span>
                </a>
                <a href="/auditoria-hidrometro" class="px-3 py-1.5 rounded-lg bg-cyan-500/10 hover:bg-cyan-500/20 text-cyan-300 border border-cyan-500/30 text-xs font-semibold transition flex items-center gap-1.5 shadow-sm">
                    <i class="fa-solid fa-gauge-high text-cyan-400"></i>
                    <span>Hidrômetro</span>
                </a>
                <a href="/auditoria-pavimento-operacional" class="px-3 py-1.5 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-300 border border-emerald-500/30 text-xs font-semibold transition flex items-center gap-1.5 shadow-sm">
                    <i class="fa-solid fa-road text-emerald-400"></i>
                    <span>Pav. Operacional</span>
                </a>
                <a href="/auditoria-pavimento" class="px-3 py-1.5 rounded-lg bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 border border-amber-500/30 text-xs font-semibold transition flex items-center gap-1.5 shadow-sm">
                    <i class="fa-solid fa-ruler-combined text-amber-400"></i>
                    <span>Pav. Comercial</span>
                    <span id="badge-pav-anomalias" class="hidden px-1.5 py-0.5 text-[10px] font-bold rounded-full bg-rose-500 text-white">0</span>
                </a>
            </div>
        </div>
    </header>

    <!-- Main Content -->
    <main class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-6 space-y-6">

        <!-- Status Banner (quando executando) -->
        <div id="banner-executando" class="hidden rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-amber-300 flex items-center justify-between animate-pulse">
            <div class="flex items-center gap-3">
                <i class="fa-solid fa-circle-notch fa-spin text-xl text-amber-400"></i>
                <div>
                    <h4 class="font-semibold text-sm">Automação em andamento no servidor!</h4>
                    <p class="text-xs text-amber-400/80" id="info-executando">O robô está conectado ao portal BRK processando relatórios e atualizando o banco.</p>
                </div>
            </div>
            <a href="#logs-section" class="px-3 py-1 bg-amber-500/20 hover:bg-amber-500/30 rounded-lg text-xs font-medium border border-amber-500/30">Ver Log ao Vivo</a>
        </div>

        <!-- 4 KPI Cards -->
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            
            <!-- Próximo Disparo -->
            <div class="glass-card rounded-2xl p-5 relative overflow-hidden">
                <div class="flex items-center justify-between text-slate-400 mb-2">
                    <span class="text-xs font-medium uppercase tracking-wider">Próximo Disparo</span>
                    <div class="w-8 h-8 rounded-lg bg-purple-500/10 text-purple-400 flex items-center justify-center">
                        <i class="fa-regular fa-clock"></i>
                    </div>
                </div>
                <div class="text-xl font-bold text-white tracking-tight" id="kpi-proximo-data">--:--</div>
                <div class="text-xs text-purple-400 mt-1 flex items-center gap-1">
                    <i class="fa-solid fa-hourglass-half text-[10px]"></i>
                    <span id="kpi-proximo-tempo">Calculando...</span>
                </div>
            </div>

            <!-- Último Disparo -->
            <div class="glass-card rounded-2xl p-5 relative overflow-hidden">
                <div class="flex items-center justify-between text-slate-400 mb-2">
                    <span class="text-xs font-medium uppercase tracking-wider">Último Disparo</span>
                    <div class="w-8 h-8 rounded-lg bg-blue-500/10 text-blue-400 flex items-center justify-center">
                        <i class="fa-solid fa-check-double"></i>
                    </div>
                </div>
                <div class="text-xl font-bold text-white tracking-tight" id="kpi-ultimo-data">--/--/----</div>
                <div class="text-xs text-slate-400 mt-1 flex items-center gap-1.5" id="kpi-ultimo-status">
                    <span class="w-2 h-2 rounded-full bg-slate-500"></span>
                    <span>Nenhuma execução</span>
                </div>
            </div>

            <!-- Total de Correções (Destaque Solicitado) -->
            <div class="glass-card rounded-2xl p-5 relative overflow-hidden border-indigo-500/30 bg-gradient-to-br from-indigo-950/40 to-slate-900/60">
                <div class="flex items-center justify-between text-slate-400 mb-2">
                    <span class="text-xs font-medium uppercase tracking-wider text-indigo-300">OSs Corrigidas</span>
                    <div class="w-8 h-8 rounded-lg bg-indigo-500/20 text-indigo-400 flex items-center justify-center">
                        <i class="fa-solid fa-wand-magic-sparkles"></i>
                    </div>
                </div>
                <div class="text-2xl font-black text-indigo-200 tracking-tight" id="kpi-total-correcoes">0</div>
                <div class="text-xs text-indigo-400 mt-1">
                    <span>Habilidades preenchidas pelo robô</span>
                </div>
            </div>

            <!-- Banco de Dados Atual -->
            <div class="glass-card rounded-2xl p-5 relative overflow-hidden">
                <div class="flex items-center justify-between text-slate-400 mb-2">
                    <span class="text-xs font-medium uppercase tracking-wider">Banco de Dados (Cifra)</span>
                    <div class="w-8 h-8 rounded-lg bg-emerald-500/10 text-emerald-400 flex items-center justify-center">
                        <i class="fa-solid fa-database"></i>
                    </div>
                </div>
                <div class="text-xl font-bold text-emerald-400 tracking-tight" id="kpi-total-registros">0 linhas</div>
                <div class="text-xs text-slate-400 mt-1 flex items-center justify-between gap-1">
                    <span id="kpi-sub-fisc">Fisc: 0</span>
                    <span>•</span>
                    <span id="kpi-sub-hidro">Hidro: 0</span>
                    <span>•</span>
                    <span id="kpi-sub-pav">Pav: 0</span>
                </div>
            </div>

        </div>

        <!-- Tabela de Histórico de Disparos -->
        <div class="glass-card rounded-2xl p-5 sm:p-6 space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h3 class="text-base font-semibold text-white flex items-center gap-2">
                        <i class="fa-solid fa-list-check text-blue-400"></i>
                        Histórico de Execuções e Correções
                    </h3>
                    <p class="text-xs text-slate-400">Auditoria detalhada de cada disparo e correções realizadas</p>
                </div>
                <span class="text-xs text-slate-500" id="hist-total-badge">Exibindo registros recentes</span>
            </div>

            <div class="overflow-x-auto rounded-xl border border-slate-800">
                <table class="w-full text-left text-xs text-slate-300">
                    <thead class="bg-slate-900/90 text-slate-400 font-semibold uppercase tracking-wider border-b border-slate-800">
                        <tr>
                            <th class="py-3 px-4">Execução</th>
                            <th class="py-3 px-4">Data Alvo</th>
                            <th class="py-3 px-4 text-center">Fiscalização</th>
                            <th class="py-3 px-4 text-center">Hidrometria</th>
                            <th class="py-3 px-4 text-center">Pav. Comercial</th>
                            <th class="py-3 px-4 text-center">Correções Feitas</th>
                            <th class="py-3 px-4 text-center">Duração</th>
                            <th class="py-3 px-4 text-center">Origem</th>
                            <th class="py-3 px-4 text-center">Status</th>
                        </tr>
                    </thead>
                    <tbody id="tabela-historico" class="divide-y divide-slate-800/60 font-medium">
                        <tr>
                            <td colspan="9" class="py-8 text-center text-slate-500">Carregando dados...</td>
                        </tr>
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Seção de Logs em Tempo Real -->
        <div id="logs-section" class="glass-card rounded-2xl p-5 sm:p-6 space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-3">
                <div class="flex items-center gap-2.5">
                    <div class="w-3 h-3 rounded-full bg-emerald-500 animate-ping"></div>
                    <h3 class="text-base font-semibold text-white flex items-center gap-2">
                        <i class="fa-solid fa-terminal text-slate-400"></i>
                        Logs de Execução (Terminal)
                    </h3>
                </div>
                <div class="flex items-center gap-2">
                    <label class="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer select-none">
                        <input type="checkbox" id="check-autoscroll" checked class="rounded border-slate-700 bg-slate-900 text-blue-600 focus:ring-0">
                        Rolar automaticamente
                    </label>
                    <button onclick="carregarLogs()" class="px-2.5 py-1 rounded-md bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs border border-slate-700 transition">
                        <i class="fa-solid fa-arrows-rotate mr-1"></i> Recarregar Log
                    </button>
                </div>
            </div>

            <div class="relative rounded-xl border border-slate-800 bg-slate-950 p-4 font-mono text-xs overflow-hidden shadow-inner">
                <div id="terminal-content" class="h-80 overflow-y-auto space-y-1 text-slate-300 whitespace-pre-wrap select-text leading-relaxed">
Carregando logs do servidor...
                </div>
            </div>
        </div>

    </main>

    <!-- Modal de Disparo Manual -->
    <div id="modal-executar" class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/80 backdrop-blur-sm hidden">
        <div class="glass-card bg-slate-900 rounded-2xl max-w-md w-full p-6 space-y-5 border border-slate-700 shadow-2xl">
            <div class="flex items-center justify-between border-b border-slate-800 pb-3">
                <h3 class="text-base font-bold text-white flex items-center gap-2">
                    <i class="fa-solid fa-bolt text-amber-400"></i>
                    Disparar Automação Manual
                </h3>
                <button onclick="fecharModalExecucao()" class="text-slate-400 hover:text-white transition">
                    <i class="fa-solid fa-xmark text-lg"></i>
                </button>
            </div>

            <div class="space-y-4 text-xs text-slate-300">
                <p>Selecione a data de referência que deseja baixar e importar para o banco PostgreSQL:</p>
                <div>
                    <label class="block text-slate-400 mb-1 font-medium">Data Alvo (Opcional - deixe vazio para Ontem):</label>
                    <input type="date" id="input-data-alvo" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-blue-500">
                    <p class="text-[11px] text-slate-500 mt-1">Exemplo: escolha um dia específico para reprocessar ou enriquecer.</p>
                </div>

                <div>
                    <label class="block text-slate-400 mb-1 font-medium">Módulo:</label>
                    <select id="select-modulo" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-blue-500">
                        <option value="all">Todos (Fiscalização + Hidrometria + Pavimento Comercial)</option>
                        <option value="fiscalizacao">Apenas Fiscalização</option>
                        <option value="hidrometria">Apenas Hidrometria</option>
                        <option value="pavimento_comercial">Apenas Pavimento Comercial (com Metragens)</option>
                    </select>
                </div>
            </div>

            <div class="flex items-center justify-end gap-2 border-t border-slate-800 pt-4">
                <button onclick="fecharModalExecucao()" class="px-4 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium transition">
                    Cancelar
                </button>
                <button onclick="iniciarExecucaoManual()" id="btn-iniciar-modal" class="px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold transition flex items-center gap-2 shadow-lg shadow-blue-900/40">
                    <i class="fa-solid fa-play"></i> Iniciar Processamento
                </button>
            </div>
        </div>
    </div>

    <!-- Modal Detalhes das Correções -->
    <div id="modal-correcoes" class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/80 backdrop-blur-sm hidden">
        <div class="glass-card bg-slate-900 rounded-2xl max-w-lg w-full p-6 space-y-4 border border-slate-700 shadow-2xl">
            <div class="flex items-center justify-between border-b border-slate-800 pb-3">
                <h3 class="text-base font-bold text-white flex items-center gap-2">
                    <i class="fa-solid fa-wand-magic-sparkles text-indigo-400"></i>
                    Ordens de Serviço Corrigidas
                </h3>
                <button onclick="fecharModalCorrecoes()" class="text-slate-400 hover:text-white transition">
                    <i class="fa-solid fa-xmark text-lg"></i>
                </button>
            </div>

            <div id="conteudo-detalhes-correcoes" class="max-h-80 overflow-y-auto space-y-2 text-xs">
                <!-- Inserido dinamicamente -->
            </div>

            <div class="flex justify-end border-t border-slate-800 pt-3">
                <button onclick="fecharModalCorrecoes()" class="px-4 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium transition">
                    Fechar
                </button>
            </div>
        </div>
    </div>

    <!-- Modal Gestão de Usuários (Admin) -->
    <div id="modal-usuarios" onclick="if (event.target === this) fecharModalUsuarios()" class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/80 backdrop-blur-sm hidden">
        <div class="glass-card bg-slate-900 rounded-2xl max-w-4xl w-full max-h-[90vh] flex flex-col border border-slate-700 shadow-2xl overflow-hidden">
            <div class="flex items-center justify-between px-6 py-4 border-b border-slate-800">
                <div class="flex items-center gap-2.5">
                    <div class="w-8 h-8 rounded-lg bg-indigo-500/20 text-indigo-400 flex items-center justify-center">
                        <i class="fa-solid fa-users-gear"></i>
                    </div>
                    <div>
                        <h3 class="text-base font-bold text-white">Gerenciar Usuários, Cargos &amp; Contratos</h3>
                        <p class="text-[11px] text-slate-400">Admin acessa tudo • Analista acessa apenas os contratos marcados na flag "Contrato"</p>
                    </div>
                </div>
                <button onclick="fecharModalUsuarios()" class="text-slate-400 hover:text-white transition p-1">
                    <i class="fa-solid fa-xmark text-lg"></i>
                </button>
            </div>

            <div class="p-6 overflow-y-auto space-y-5">
                <div id="usr-feedback" class="hidden rounded-xl px-3.5 py-2.5 text-xs"></div>

                <!-- Novo Usuário -->
                <form onsubmit="criarNovoUsuario(event)" class="rounded-xl bg-slate-950/70 border border-slate-800 p-4 space-y-3">
                    <div class="text-xs font-semibold text-slate-200 flex items-center gap-1.5">
                        <i class="fa-solid fa-user-plus text-indigo-400"></i> Novo Usuário
                    </div>
                    <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 text-xs">
                        <input type="text" id="usr-nome" placeholder="Nome completo" required class="bg-slate-900 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white focus:outline-none focus:border-indigo-500">
                        <input type="text" id="usr-username" placeholder="Usuário (login)" required class="bg-slate-900 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white font-mono focus:outline-none focus:border-indigo-500">
                        <input type="password" id="usr-password" placeholder="Senha (mín. 4)" required minlength="4" class="bg-slate-900 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white focus:outline-none focus:border-indigo-500">
                        <select id="usr-cargo" onchange="onCargoNovoUsuarioChange()" class="bg-slate-900 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white focus:outline-none focus:border-indigo-500">
                            <option value="analista">Analista (Por Contrato)</option>
                            <option value="admin">Admin (Completo)</option>
                        </select>
                    </div>
                    <!-- Flag Multi-Contrato -->
                    <div class="pt-1 border-t border-slate-800/80">
                        <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
                            <span class="text-[11px] font-semibold text-slate-300">
                                <i class="fa-solid fa-file-contract text-indigo-400 mr-1"></i>Contratos liberados (pode marcar mais de um):
                            </span>
                            <span id="usr-contratos-hint" class="text-[10px] text-slate-400">Selecione ao menos 1 contrato para Analista</span>
                        </div>
                        <div class="flex flex-wrap gap-2 text-xs">
                            <label class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-900 border border-sky-500/30 text-sky-200 cursor-pointer hover:bg-sky-500/10">
                                <input type="checkbox" name="usr-contratos" value="fiscalizacao" class="accent-sky-500">
                                <span>Fiscalização</span>
                            </label>
                            <label class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-900 border border-cyan-500/30 text-cyan-200 cursor-pointer hover:bg-cyan-500/10">
                                <input type="checkbox" name="usr-contratos" value="hidrometro" class="accent-cyan-500">
                                <span>Hidrômetro</span>
                            </label>
                            <label class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-900 border border-emerald-500/30 text-emerald-200 cursor-pointer hover:bg-emerald-500/10">
                                <input type="checkbox" name="usr-contratos" value="pavimento_operacional" class="accent-emerald-500">
                                <span>Pavimento Operacional</span>
                            </label>
                            <label class="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-900 border border-amber-500/30 text-amber-200 cursor-pointer hover:bg-amber-500/10">
                                <input type="checkbox" name="usr-contratos" value="pavimento_comercial" checked class="accent-amber-500">
                                <span>Pavimento Comercial</span>
                            </label>
                        </div>
                    </div>
                    <div class="flex justify-end">
                        <button type="submit" class="px-3.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold transition flex items-center gap-1.5">
                            <i class="fa-solid fa-plus"></i> Criar Usuário
                        </button>
                    </div>
                </form>

                <!-- Lista de Usuários -->
                <div class="overflow-x-auto rounded-xl border border-slate-800">
                    <table class="w-full text-left text-xs text-slate-300">
                        <thead class="bg-slate-950/90 text-slate-400 uppercase tracking-wider border-b border-slate-800">
                            <tr>
                                <th class="py-2.5 px-3">Nome / Login</th>
                                <th class="py-2.5 px-3">Cargo</th>
                                <th class="py-2.5 px-3">Contratos (Clique p/ ativar/desativar)</th>
                                <th class="py-2.5 px-3">Status</th>
                                <th class="py-2.5 px-3 text-right">Ações</th>
                            </tr>
                        </thead>
                        <tbody id="tbody-usuarios" class="divide-y divide-slate-800/70">
                            <tr><td colspan="5" class="py-6 text-center text-slate-500">Carregando usuários...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
    </div>

    <script>
        let autoRefreshTimer = null;

        function escHtml(s) {
            return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        }

        function mostrarFeedbackUsuarios(msg, ok = true) {
            const el = document.getElementById('usr-feedback');
            if (!el) return;
            el.className = ok
                ? 'rounded-xl px-3.5 py-2.5 text-xs bg-emerald-500/15 border border-emerald-500/30 text-emerald-200'
                : 'rounded-xl px-3.5 py-2.5 text-xs bg-rose-500/15 border border-rose-500/30 text-rose-200';
            el.textContent = msg;
            el.classList.remove('hidden');
        }

        function abrirModalUsuarios() {
            document.getElementById('usr-feedback').classList.add('hidden');
            document.getElementById('modal-usuarios').classList.remove('hidden');
            carregarUsuarios();
        }

        function fecharModalUsuarios() {
            document.getElementById('modal-usuarios').classList.add('hidden');
        }

        const CONTRATOS_META_UI = [
            { codigo: 'fiscalizacao', label: 'Fiscalização', clsOn: 'bg-sky-500/25 text-sky-200 border-sky-400/60', clsOff: 'bg-slate-900 text-slate-500 border-slate-800 hover:border-sky-500/40 hover:text-sky-300' },
            { codigo: 'hidrometro', label: 'Hidrômetro', clsOn: 'bg-cyan-500/25 text-cyan-200 border-cyan-400/60', clsOff: 'bg-slate-900 text-slate-500 border-slate-800 hover:border-cyan-500/40 hover:text-cyan-300' },
            { codigo: 'pavimento_operacional', label: 'Pav. Operac.', clsOn: 'bg-emerald-500/25 text-emerald-200 border-emerald-400/60', clsOff: 'bg-slate-900 text-slate-500 border-slate-800 hover:border-emerald-500/40 hover:text-emerald-300' },
            { codigo: 'pavimento_comercial', label: 'Pav. Comerc.', clsOn: 'bg-amber-500/25 text-amber-200 border-amber-400/60', clsOff: 'bg-slate-900 text-slate-500 border-slate-800 hover:border-amber-500/40 hover:text-amber-300' },
        ];
        let usuariosCache = {};

        function onCargoNovoUsuarioChange() {
            const cargo = document.getElementById('usr-cargo').value;
            const hint = document.getElementById('usr-contratos-hint');
            const cbs = document.querySelectorAll('input[name="usr-contratos"]');
            if (cargo === 'admin') {
                cbs.forEach(cb => { cb.checked = true; });
                hint.textContent = 'Admin tem acesso completo a todos os contratos';
            } else {
                hint.textContent = 'Selecione ao menos 1 contrato para Analista';
            }
        }

        async function carregarUsuarios() {
            const tbody = document.getElementById('tbody-usuarios');
            try {
                const res = await fetch('/api/usuarios');
                if (res.status === 401) { window.location.href = '/login'; return; }
                const data = await res.json();
                if (!res.ok) throw new Error(data.erro || 'Erro ao carregar usuários');
                const lista = data.usuarios || [];
                usuariosCache = {};
                if (!lista.length) {
                    tbody.innerHTML = '<tr><td colspan="5" class="py-6 text-center text-slate-500">Nenhum usuário encontrado.</td></tr>';
                    return;
                }
                tbody.innerHTML = lista.map(u => {
                    usuariosCache[u.id] = u;
                    const cargoBadge = u.cargo === 'admin'
                        ? '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30 uppercase">Admin</span>'
                        : '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-sky-500/20 text-sky-300 border border-sky-500/30 uppercase">Analista</span>';
                    const statusBadge = u.ativo
                        ? '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">Ativo</span>'
                        : '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-500/15 text-rose-300 border border-rose-500/30">Inativo</span>';
                    const proxCargo = u.cargo === 'admin' ? 'analista' : 'admin';
                    const uContratos = Array.isArray(u.contratos) ? u.contratos : [];
                    let contratosHtml = '';
                    if (u.cargo === 'admin') {
                        contratosHtml = '<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-semibold bg-indigo-500/15 text-indigo-200 border border-indigo-500/30"><i class="fa-solid fa-crown text-[9px]"></i>Todos os contratos</span>';
                    } else {
                        contratosHtml = '<div class="flex flex-wrap gap-1">' + CONTRATOS_META_UI.map(c => {
                            const ativo = uContratos.includes(c.codigo);
                            const cls = ativo ? c.clsOn : c.clsOff;
                            const icon = ativo ? '<i class="fa-solid fa-check text-[9px] mr-1"></i>' : '<i class="fa-solid fa-plus text-[8px] mr-1 opacity-60"></i>';
                            return `<button type="button" onclick="toggleContratoUsuario(${u.id}, '${c.codigo}')" class="px-2 py-0.5 rounded-md border text-[10px] font-semibold transition ${cls}" title="${ativo ? 'Clique para remover acesso' : 'Clique para liberar acesso'}">${icon}${c.label}</button>`;
                        }).join('') + '</div>';
                    }
                    return `
                        <tr class="hover:bg-slate-800/40">
                            <td class="py-2.5 px-3">
                                <div class="font-semibold text-white">${escHtml(u.nome)}</div>
                                <div class="text-[11px] font-mono text-slate-400">@${escHtml(u.username)}</div>
                            </td>
                            <td class="py-2.5 px-3">${cargoBadge}</td>
                            <td class="py-2.5 px-3">${contratosHtml}</td>
                            <td class="py-2.5 px-3">${statusBadge}</td>
                            <td class="py-2.5 px-3 text-right whitespace-nowrap">
                                <div class="inline-flex items-center gap-1.5">
                                    <button onclick="alterarCargoUsuario(${u.id}, '${proxCargo}')" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 text-[11px]" title="Mudar cargo para ${proxCargo}">
                                        <i class="fa-solid fa-repeat mr-1"></i>${proxCargo === 'admin' ? 'Admin' : 'Analista'}
                                    </button>
                                    <button onclick="alterarSenhaUsuario(${u.id}, '${escHtml(u.username)}')" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-amber-300 border border-slate-700 text-[11px]" title="Alterar senha">
                                        <i class="fa-solid fa-key"></i>
                                    </button>
                                    <button onclick="toggleAtivoUsuario(${u.id})" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 ${u.ativo ? 'text-rose-300' : 'text-emerald-300'} border border-slate-700 text-[11px]" title="${u.ativo ? 'Desativar' : 'Ativar'}">
                                        <i class="fa-solid ${u.ativo ? 'fa-user-slash' : 'fa-user-check'}"></i>
                                    </button>
                                </div>
                            </td>
                        </tr>`;
                }).join('');
            } catch (e) {
                tbody.innerHTML = `<tr><td colspan="5" class="py-6 text-center text-rose-400">${escHtml(e.message)}</td></tr>`;
            }
        }

        async function toggleContratoUsuario(userId, contratoCodigo) {
            const u = usuariosCache[userId];
            if (!u) return;
            const atuais = Array.isArray(u.contratos) ? [...u.contratos] : [];
            const idx = atuais.indexOf(contratoCodigo);
            if (idx >= 0) atuais.splice(idx, 1);
            else atuais.push(contratoCodigo);
            try {
                const res = await fetch('/api/usuarios/contratos', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ user_id: userId, contratos: atuais }),
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || 'Erro ao atualizar contratos');
                mostrarFeedbackUsuarios(data.mensagem, true);
                carregarUsuarios();
            } catch (e) {
                mostrarFeedbackUsuarios(e.message, false);
            }
        }

        async function criarNovoUsuario(ev) {
            ev.preventDefault();
            try {
                const contratosSel = Array.from(document.querySelectorAll('input[name="usr-contratos"]:checked')).map(cb => cb.value);
                const res = await fetch('/api/usuarios', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        nome: document.getElementById('usr-nome').value,
                        username: document.getElementById('usr-username').value,
                        password: document.getElementById('usr-password').value,
                        cargo: document.getElementById('usr-cargo').value,
                        contratos: contratosSel,
                    }),
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || 'Erro ao criar usuário');
                document.getElementById('usr-nome').value = '';
                document.getElementById('usr-username').value = '';
                document.getElementById('usr-password').value = '';
                mostrarFeedbackUsuarios(data.mensagem, true);
                carregarUsuarios();
            } catch (e) {
                mostrarFeedbackUsuarios(e.message, false);
            }
        }

        async function alterarSenhaUsuario(userId, username) {
            const nova = prompt(`Digite a nova senha para @${username} (mín. 4 caracteres):`);
            if (!nova) return;
            try {
                const res = await fetch('/api/usuarios/senha', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ user_id: userId, nova_senha: nova }),
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || 'Erro ao alterar senha');
                mostrarFeedbackUsuarios(data.mensagem, true);
            } catch (e) {
                mostrarFeedbackUsuarios(e.message, false);
            }
        }

        async function alterarCargoUsuario(userId, novoCargo) {
            try {
                const res = await fetch('/api/usuarios/cargo', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ user_id: userId, cargo: novoCargo }),
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || 'Erro ao alterar cargo');
                mostrarFeedbackUsuarios(data.mensagem, true);
                carregarUsuarios();
            } catch (e) {
                mostrarFeedbackUsuarios(e.message, false);
            }
        }

        async function toggleAtivoUsuario(userId) {
            try {
                const res = await fetch('/api/usuarios/toggle', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ user_id: userId }),
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || 'Erro ao atualizar status');
                mostrarFeedbackUsuarios(data.mensagem, true);
                carregarUsuarios();
            } catch (e) {
                mostrarFeedbackUsuarios(e.message, false);
            }
        }

        function formatarLog(logTexto) {
            return logTexto
                .replace(/([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2},[0-9]+)/g, '<span class="text-slate-500">$1</span>')
                .replace(/\\[INFO\\]/g, '<span class="text-blue-400 font-semibold">[INFO]</span>')
                .replace(/\\[WARNING\\]/g, '<span class="text-amber-400 font-semibold">[WARNING]</span>')
                .replace(/\\[ERROR\\]/g, '<span class="text-rose-400 font-semibold">[ERROR]</span>')
                .replace(/(SUCESSO|gravados com sucesso|concluído com sucesso)/gi, '<span class="text-emerald-400 font-semibold">$1</span>')
                .replace(/(Habilidade composta.*)/g, '<span class="text-indigo-300 font-semibold">$1</span>')
                .replace(/(OS [0-9-]+ -> Metragem: '[^']+')/g, '<span class="text-amber-300 font-semibold">$1</span>');
        }

        async function carregarLogs() {
            try {
                const res = await fetch('/api/logs');
                if (res.status === 401) { window.location.href = '/login'; return; }
                const texto = await res.text();
                const term = document.getElementById('terminal-content');
                term.innerHTML = formatarLog(texto);
                if (document.getElementById('check-autoscroll').checked) {
                    term.scrollTop = term.scrollHeight;
                }
            } catch (e) {
                console.error("Erro ao carregar logs", e);
            }
        }

        async function carregarDados() {
            const icon = document.getElementById('btn-refresh-icon');
            if (icon) icon.classList.add('fa-spin');

            try {
                const res = await fetch('/api/status');
                if (res.status === 401) { window.location.href = '/login'; return; }
                const data = await res.json();

                // Banner Executando
                const banner = document.getElementById('banner-executando');
                if (data.is_running) {
                    banner.classList.remove('hidden');
                    document.getElementById('info-executando').innerText = 
                        `Execução iniciada em ${data.job_info.inicio} para a data alvo: ${data.job_info.data_alvo}.`;
                } else {
                    banner.classList.add('hidden');
                }

                // KPIs
                document.getElementById('kpi-proximo-data').innerText = data.proximo_disparo.data_hora;
                document.getElementById('kpi-proximo-tempo').innerText = `${data.proximo_disparo.tempo_restante} (${data.proximo_disparo.cron})`;
                if (data.proximo_disparo && data.proximo_disparo.cron) {
                    const badge = document.getElementById('badge-timer');
                    if (badge) {
                        badge.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>Próximo: ${data.proximo_disparo.cron}`;
                    }
                }

                if (data.ultimo_disparo) {
                    document.getElementById('kpi-ultimo-data').innerText = data.ultimo_disparo.execucao_formatada;
                    const statusEl = document.getElementById('kpi-ultimo-status');
                    if (data.ultimo_disparo.status === 'SUCESSO') {
                        statusEl.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-400"></span><span class="text-emerald-400 font-medium">Sucesso (${data.ultimo_disparo.duracao}s) - Alvo: ${data.ultimo_disparo.data_alvo_formatada}</span>`;
                    } else if (data.ultimo_disparo.status === 'PARCIAL') {
                        statusEl.innerHTML = `<span class="w-2 h-2 rounded-full bg-amber-400"></span><span class="text-amber-400 font-medium">Parcial (${data.ultimo_disparo.duracao}s) - Alvo: ${data.ultimo_disparo.data_alvo_formatada}</span>`;
                    } else {
                        statusEl.innerHTML = `<span class="w-2 h-2 rounded-full bg-rose-400"></span><span class="text-rose-400 font-medium">Falha - Alvo: ${data.ultimo_disparo.data_alvo_formatada}</span>`;
                    }
                }

                document.getElementById('kpi-total-correcoes').innerText = `${data.totais.total_correcoes || 0}`;
                const totalGeral = (data.banco_atual.fiscalizacao || 0) + (data.banco_atual.hidrometria || 0) + (data.banco_atual.pavimento_comercial || 0);
                document.getElementById('kpi-total-registros').innerText = `${totalGeral.toLocaleString('pt-BR')} linhas`;
                document.getElementById('kpi-sub-fisc').innerText = `Fisc: ${(data.banco_atual.fiscalizacao || 0).toLocaleString('pt-BR')}`;
                document.getElementById('kpi-sub-hidro').innerText = `Hidro: ${(data.banco_atual.hidrometria || 0).toLocaleString('pt-BR')}`;
                document.getElementById('kpi-sub-pav').innerText = `Pav: ${(data.banco_atual.pavimento_comercial || 0).toLocaleString('pt-BR')}`;

                const badgePav = document.getElementById('badge-pav-anomalias');
                const qtdAnom = data.anomalias_pavimento_recentes || 0;
                if (badgePav) {
                    if (qtdAnom > 0) {
                        badgePav.innerText = qtdAnom;
                        badgePav.classList.remove('hidden');
                    } else {
                        badgePav.classList.add('hidden');
                    }
                }

                // Tabela Histórico
                renderTabelaHistorico(data.historico || []);

                // Atualiza Logs
                await carregarLogs();

            } catch (err) {
                console.error("Erro ao carregar dados do dashboard", err);
            } finally {
                if (icon) icon.classList.remove('fa-spin');
            }
        }

        function renderTabelaHistorico(lista) {
            const tbody = document.getElementById('tabela-historico');
            if (!lista.length) {
                tbody.innerHTML = '<tr><td colspan="9" class="py-6 text-center text-slate-500">Nenhuma execução registrada no banco.</td></tr>';
                return;
            }

            let html = '';
            lista.forEach((item, idx) => {
                const msgTitle = (item.mensagem || '').replace(/"/g, '&quot;');
                const statusBadge = item.status === 'SUCESSO'
                    ? `<span title="${msgTitle}" class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">SUCESSO</span>`
                    : item.status === 'PARCIAL'
                    ? `<span title="${msgTitle}" class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-500/10 text-amber-400 border border-amber-500/20">PARCIAL</span>`
                    : `<span title="${msgTitle}" class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-rose-500/10 text-rose-400 border border-rose-500/20">FALHA</span>`;

                let correcoesBadge = '<span class="text-slate-500">0</span>';
                if (item.correcoes_linhas > 0) {
                    const encodedDet = encodeURIComponent(JSON.stringify(item.detalhes_correcoes || []));
                    correcoesBadge = `
                        <button onclick="abrirModalCorrecoes('${encodedDet}', '${item.data_alvo_formatada}')" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30 hover:bg-indigo-500/30 transition">
                            <i class="fa-solid fa-wand-magic-sparkles text-[10px]"></i>
                            ${item.correcoes_linhas} corrigida(s)
                        </button>
                    `;
                }

                let origemBadge = '<span class="text-blue-400"><i class="fa-solid fa-user-gear mr-1 text-blue-500"></i>Manual</span>';
                if (item.origem === 'parcial') {
                    origemBadge = '<span class="text-amber-400 font-medium"><i class="fa-solid fa-bolt mr-1 text-amber-500"></i>Parcial</span>';
                } else if (item.origem === 'definitiva' || item.origem === 'agendado') {
                    origemBadge = '<span class="text-emerald-400 font-medium"><i class="fa-regular fa-clock mr-1 text-emerald-500"></i>Definitiva</span>';
                }

                const pavLinhas = item.pavimento_comercial_linhas || 0;

                html += `
                    <tr class="hover:bg-slate-800/40 transition">
                        <td class="py-3 px-4 font-mono text-slate-200">${item.execucao_formatada}</td>
                        <td class="py-3 px-4 font-bold text-white">${item.data_alvo_formatada}</td>
                        <td class="py-3 px-4 text-center font-mono ${item.fiscalizacao_linhas > 0 ? 'text-blue-300 font-semibold' : 'text-slate-500'}">${item.fiscalizacao_linhas}</td>
                        <td class="py-3 px-4 text-center font-mono ${item.hidrometria_linhas > 0 ? 'text-teal-300 font-semibold' : 'text-slate-500'}">${item.hidrometria_linhas}</td>
                        <td class="py-3 px-4 text-center font-mono ${pavLinhas > 0 ? 'text-amber-300 font-semibold' : 'text-slate-500'}">${pavLinhas}</td>
                        <td class="py-3 px-4 text-center">${correcoesBadge}</td>
                        <td class="py-3 px-4 text-center text-slate-400 font-mono">${item.duracao ? item.duracao + 's' : '-'}</td>
                        <td class="py-3 px-4 text-center text-xs">${origemBadge}</td>
                        <td class="py-3 px-4 text-center">${statusBadge}</td>
                    </tr>
                `;
            });
            tbody.innerHTML = html;
        }

        function abrirModalCorrecoes(detalhesJsonStr, dataAlvo) {
            const detalhes = JSON.parse(decodeURIComponent(detalhesJsonStr));
            const container = document.getElementById('conteudo-detalhes-correcoes');
            
            if (!detalhes || !detalhes.length) {
                container.innerHTML = '<p class="text-slate-400">Nenhum detalhe adicional disponível.</p>';
            } else {
                let html = `<p class="text-slate-400 mb-2">Correções realizadas para a data <strong>${dataAlvo}</strong>:</p>`;
                detalhes.forEach((d, idx) => {
                    html += `
                        <div class="p-3 rounded-xl bg-slate-950 border border-slate-800 space-y-1">
                            <div class="flex items-center justify-between">
                                <span class="font-bold text-white"><i class="fa-solid fa-hashtag text-blue-400 mr-1"></i>OS: ${d.os || 'N/A'}</span>
                                <span class="text-[11px] text-slate-400 bg-slate-800 px-2 py-0.5 rounded">${d.equipe || 'Equipe Geral'}</span>
                            </div>
                            <div class="text-[11px] text-indigo-300 font-mono bg-indigo-950/30 p-1.5 rounded border border-indigo-900/40">
                                <span class="text-slate-400">Habilidade preenchida:</span><br>
                                ${d.habilidade || 'Identificada'}
                            </div>
                        </div>
                    `;
                });
                container.innerHTML = html;
            }
            document.getElementById('modal-correcoes').classList.remove('hidden');
        }

        function fecharModalCorrecoes() {
            document.getElementById('modal-correcoes').classList.add('hidden');
        }

        function abrirModalExecucao() {
            document.getElementById('modal-executar').classList.remove('hidden');
        }

        function fecharModalExecucao() {
            document.getElementById('modal-executar').classList.add('hidden');
        }

        async function iniciarExecucaoManual() {
            const dataAlvo = document.getElementById('input-data-alvo').value;
            const modulo = document.getElementById('select-modulo').value;
            const btn = document.getElementById('btn-iniciar-modal');

            btn.disabled = true;
            btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Iniciando...';

            try {
                const res = await fetch('/api/executar', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ data: dataAlvo, modulo: modulo })
                });
                const resData = await res.json();
                fecharModalExecucao();
                alert(resData.mensagem);
                carregarDados();
            } catch (err) {
                alert('Erro ao disparar execução: ' + err);
            } finally {
                btn.disabled = false;
                btn.innerHTML = '<i class="fa-solid fa-play"></i> Iniciar Processamento';
            }
        }

        // Loop de auto-atualização inteligente
        document.addEventListener('DOMContentLoaded', () => {
            carregarDados();
            // A cada 5 segundos atualiza dados e logs
            setInterval(() => {
                carregarDados();
            }, 6000);
        });
    </script>
</body>
</html>
"""


HTML_AUDITORIA_PAVIMENTO = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Auditoria de Pavimento Comercial | Painel RPA BRK</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap');
        body { font-family: 'Inter', sans-serif; }
        pre, code, .font-mono { font-family: 'JetBrains Mono', monospace; }
        .glass-card {
            background: rgba(30, 41, 59, 0.72);
            backdrop-filter: blur(12px);
            border: 1px solid rgba(255, 255, 255, 0.08);
        }
        ::-webkit-scrollbar { width: 8px; height: 8px; }
        ::-webkit-scrollbar-track { background: #0f172a; }
        ::-webkit-scrollbar-thumb { background: #334155; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: #475569; }
    </style>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen pb-8">

    <!-- Top Navigation Bar -->
    <header class="border-b border-slate-800 bg-slate-900/85 sticky top-0 z-40 backdrop-blur-md">
        <div class="w-full max-w-[1600px] mx-auto px-6 sm:px-10 py-3 flex flex-wrap items-center justify-between gap-3">
            <div class="flex items-center gap-2.5">
                {{LOGO_OPEN}}
                    <i class="fa-solid fa-ruler-combined text-base"></i>
                {{LOGO_CLOSE}}
                <div>
                    <div class="flex items-center gap-2">
                        <h1 class="text-base font-bold tracking-tight text-white">Auditoria de Pavimento Comercial</h1>
                        <span class="px-2 py-0.5 text-[11px] font-semibold rounded-full bg-amber-500/20 text-amber-300 border border-amber-500/30">Metragens Fora do Padrão</span>
                    </div>
                    <p class="text-[11px] text-slate-400">Detecção, conferência, importação e correção protegida em <code class="text-slate-300">brk_pav_comer</code></p>
                </div>
            </div>

            <div class="flex flex-wrap items-center gap-2">
                {{BTN_VOLTAR_PAINEL}}
                <button onclick="abrirModalImportar()" class="px-3 py-1.5 rounded-lg bg-indigo-600/25 hover:bg-indigo-600/40 text-indigo-200 border border-indigo-500/40 text-xs font-semibold transition flex items-center gap-1.5 shadow-sm">
                    <i class="fa-solid fa-file-arrow-up text-xs text-indigo-300"></i>
                    Importar Base
                </button>
                <button onclick="exportarCSV()" title="Exportar todos os registros filtrados (incluindo todas as páginas)" class="px-3 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 text-emerald-300 border border-emerald-500/30 text-xs font-semibold transition flex items-center gap-1.5">
                    <i class="fa-solid fa-file-csv text-xs"></i>
                    Exportar CSV
                </button>
                <button onclick="carregarAnomalias()" class="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold transition flex items-center gap-1.5 shadow-md shadow-blue-900/30">
                    <i class="fa-solid fa-rotate text-xs" id="btn-refresh-icon"></i>
                    Atualizar
                </button>
                {{USER_BADGE_PAV}}
            </div>
        </div>
        {{BARRA_CONTRATOS_PAV}}
    </header>

    <main class="w-full max-w-[1600px] mx-auto px-6 sm:px-10 pt-5 space-y-4">

        <!-- Resumo em 3 Linhas de Cards (OS | Valores | Metragem) -->
        <div class="space-y-2.5">
            <!-- Linha 1: Ordens de Serviço -->
            <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div class="glass-card rounded-xl px-4 py-3 border border-slate-800/90 hover:border-blue-500/30 transition">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-blue-300">OS Totais</span>
                        <div class="w-6 h-6 rounded-md bg-blue-500/15 text-blue-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-clipboard-list"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-white tracking-tight font-mono leading-tight" id="kpi-os-total">0</div>
                    <div class="text-[11px] text-slate-400 mt-1">Total auditável no período (sem vistorias)</div>
                </div>

                <div class="glass-card rounded-xl px-4 py-3 border border-rose-500/25 bg-gradient-to-br from-rose-950/25 to-slate-900/60">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-rose-300">OS em Alerta</span>
                        <div class="w-6 h-6 rounded-md bg-rose-500/20 text-rose-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-triangle-exclamation"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-rose-300 tracking-tight font-mono leading-tight" id="kpi-pendentes">0</div>
                    <div class="text-[11px] text-slate-400 mt-1 flex flex-wrap gap-x-1.5" id="kpi-quebra-niveis">
                        <span class="text-rose-400">0 críticos</span> • <span class="text-amber-400">0 acima</span> • <span class="text-yellow-300">0 zeradas</span>
                    </div>
                </div>

                <div class="glass-card rounded-xl px-4 py-3 border border-emerald-500/20 bg-gradient-to-br from-emerald-950/20 to-slate-900/60">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-emerald-300">OS Aprovadas</span>
                        <div class="w-6 h-6 rounded-md bg-emerald-500/15 text-emerald-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-shield-halved"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-emerald-400 tracking-tight font-mono leading-tight" id="kpi-revisadas">0</div>
                    <div class="text-[11px] text-slate-400 mt-1 truncate" id="kpi-os-aprovadas-detalhe">Validadas / protegidas</div>
                </div>
            </div>

            <!-- Linha 2: Valores (R$) -->
            <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div class="glass-card rounded-xl px-4 py-3 border border-slate-800/90 hover:border-indigo-500/30 transition">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-indigo-300">Valor Total</span>
                        <div class="w-6 h-6 rounded-md bg-indigo-500/15 text-indigo-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-coins"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-white tracking-tight font-mono leading-tight" id="kpi-valor-total">R$ 0,00</div>
                    <div class="text-[11px] text-slate-400 mt-1">Valor acumulado no período</div>
                </div>

                <div class="glass-card rounded-xl px-4 py-3 border border-amber-500/25 bg-gradient-to-br from-amber-950/20 to-slate-900/60">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-amber-300">Valor em Alerta</span>
                        <div class="w-6 h-6 rounded-md bg-amber-500/15 text-amber-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-sack-dollar"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-amber-300 tracking-tight font-mono leading-tight" id="kpi-valor-risco">R$ 0,00</div>
                    <div class="text-[11px] text-slate-400 mt-1" id="kpi-valor-risco-detalhe">0,0% do valor total</div>
                </div>

                <div class="glass-card rounded-xl px-4 py-3 border border-emerald-500/20 bg-gradient-to-br from-emerald-950/20 to-slate-900/60">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-emerald-300">Valor Aprovado</span>
                        <div class="w-6 h-6 rounded-md bg-emerald-500/15 text-emerald-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-circle-check"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-emerald-400 tracking-tight font-mono leading-tight" id="kpi-valor-aprovado">R$ 0,00</div>
                    <div class="text-[11px] text-slate-400 mt-1" id="kpi-valor-aprovado-detalhe">0,0% do valor total</div>
                </div>
            </div>

            <!-- Linha 3: Metragem (m²) -->
            <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div class="glass-card rounded-xl px-4 py-3 border border-slate-800/90 hover:border-purple-500/30 transition">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-purple-300">Metragem Total</span>
                        <div class="w-6 h-6 rounded-md bg-purple-500/15 text-purple-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-ruler-combined"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-white tracking-tight font-mono leading-tight" id="kpi-metragem-total">0,00 m²</div>
                    <div class="text-[11px] text-slate-400 mt-1 truncate" id="kpi-maior-detalhe" title="">Maior OS: -</div>
                </div>

                <div class="glass-card rounded-xl px-4 py-3 border border-amber-500/25 bg-gradient-to-br from-amber-950/20 to-slate-900/60">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-amber-300">Metragem em Alerta</span>
                        <div class="w-6 h-6 rounded-md bg-amber-500/15 text-amber-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-arrow-up-right-dots"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-amber-300 tracking-tight font-mono leading-tight" id="kpi-metragem-risco">0,00 m²</div>
                    <div class="text-[11px] text-slate-400 mt-1" id="kpi-metragem-risco-detalhe">0,0% da metragem total</div>
                </div>

                <div class="glass-card rounded-xl px-4 py-3 border border-emerald-500/20 bg-gradient-to-br from-emerald-950/20 to-slate-900/60">
                    <div class="flex items-center justify-between mb-1">
                        <span class="text-[11px] font-semibold uppercase tracking-wider text-emerald-300">Metragem Aprovada</span>
                        <div class="w-6 h-6 rounded-md bg-emerald-500/15 text-emerald-400 flex items-center justify-center text-[11px]">
                            <i class="fa-solid fa-check-double"></i>
                        </div>
                    </div>
                    <div class="text-xl font-black text-emerald-400 tracking-tight font-mono leading-tight" id="kpi-metragem-aprovada">0,00 m²</div>
                    <div class="text-[11px] text-slate-400 mt-1" id="kpi-metragem-aprovada-detalhe">0,0% da metragem total</div>
                </div>
            </div>
        </div>

        <!-- Filtros e Parâmetros -->
        <div class="glass-card rounded-xl p-3.5 space-y-2.5">
            <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-1.5">
                    <span class="text-xs font-semibold text-slate-400 mr-1"><i class="fa-regular fa-calendar mr-1"></i>Período:</span>
                    <button onclick="aplicarAtalhoPeriodo('hoje')" data-periodo="hoje" class="btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition">Hoje</button>
                    <button onclick="aplicarAtalhoPeriodo('ontem')" data-periodo="ontem" class="btn-periodo px-2.5 py-1 rounded-lg bg-blue-600/30 text-blue-200 text-xs font-semibold border border-blue-500/60 transition">Ontem</button>
                    <button onclick="aplicarAtalhoPeriodo('semana')" data-periodo="semana" class="btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition">Semana Atual</button>
                    <button onclick="aplicarAtalhoPeriodo('7d')" data-periodo="7d" class="btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition">7 dias</button>
                    <button onclick="aplicarAtalhoPeriodo('ciclo_atual')" data-periodo="ciclo_atual" class="btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition">Ciclo Atual (16–15)</button>
                    <button onclick="aplicarAtalhoPeriodo('ciclo_anterior')" data-periodo="ciclo_anterior" class="btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition">Ciclo Anterior</button>
                    <button onclick="aplicarAtalhoPeriodo('30d')" data-periodo="30d" class="btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition">30 dias</button>
                    <button onclick="aplicarAtalhoPeriodo('tudo')" data-periodo="tudo" class="btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition">Todo o Histórico</button>
                </div>
                <div id="barra-medias" class="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                    <!-- Referência de médias -->
                </div>
            </div>

            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 xl:grid-cols-12 gap-2.5 text-xs pt-2 border-t border-slate-800/80 items-end">
                <div class="xl:col-span-2">
                    <label class="block text-[11px] text-slate-400 mb-1">Data Início</label>
                    <input type="date" id="f-data-inicio" onchange="carregarAnomalias()" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white focus:outline-none focus:border-blue-500">
                </div>
                <div class="xl:col-span-2">
                    <label class="block text-[11px] text-slate-400 mb-1">Data Fim</label>
                    <input type="date" id="f-data-fim" onchange="carregarAnomalias()" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white focus:outline-none focus:border-blue-500">
                </div>
                <div class="xl:col-span-2">
                    <label class="block text-[11px] text-slate-400 mb-1">Alerta Passeio/Outros ≥ (m²)</label>
                    <input type="number" step="0.5" min="0" id="f-lim-passeio" value="0" onchange="carregarAnomalias()" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white font-mono focus:outline-none focus:border-amber-500">
                </div>
                <div class="xl:col-span-2">
                    <label class="block text-[11px] text-slate-400 mb-1">Alerta Mureta ≥ (m²)</label>
                    <input type="number" step="0.5" min="0" id="f-lim-mureta" value="0" onchange="carregarAnomalias()" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white font-mono focus:outline-none focus:border-amber-500">
                </div>
                <div class="lg:col-span-2 xl:col-span-3">
                    <label class="block text-[11px] text-slate-400 mb-1">Buscar (OS, Equipe, CDC, Serviço)</label>
                    <input type="text" id="f-busca" placeholder="Ex: 23-8573074 ou RMM02PSG076T" onkeydown="if(event.key==='Enter') carregarAnomalias()" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-1.5 text-white focus:outline-none focus:border-blue-500">
                </div>
                <div class="xl:col-span-1">
                    <button onclick="carregarAnomalias()" class="w-full px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 font-medium transition flex items-center justify-center gap-1.5">
                        <i class="fa-solid fa-magnifying-glass"></i><span>Filtrar</span>
                    </button>
                </div>
            </div>

            <div class="flex flex-wrap items-center gap-4 pt-0.5 text-xs text-slate-300">
                <label class="inline-flex items-center gap-1.5 cursor-pointer select-none">
                    <input type="checkbox" id="f-so-concluidas" checked onchange="carregarAnomalias()" class="rounded border-slate-700 bg-slate-900 text-emerald-500 focus:ring-0">
                    <span>Só concluídas</span>
                </label>
                <label class="inline-flex items-center gap-1.5 cursor-pointer select-none">
                    <input type="checkbox" id="f-zeradas" checked onchange="carregarAnomalias()" class="rounded border-slate-700 bg-slate-900 text-amber-500 focus:ring-0">
                    <span>Incluir concluídas zeradas (= 0 m²)</span>
                </label>
                <label class="inline-flex items-center gap-1.5 cursor-pointer select-none">
                    <input type="checkbox" id="f-baixas" onchange="carregarAnomalias()" class="rounded border-slate-700 bg-slate-900 text-sky-500 focus:ring-0">
                    <span>Incluir muito baixas (&lt; 0,05 m²)</span>
                </label>
                <label class="inline-flex items-center gap-1.5 cursor-pointer select-none">
                    <input type="checkbox" id="f-revisadas" onchange="carregarAnomalias()" class="rounded border-slate-700 bg-slate-900 text-emerald-500 focus:ring-0">
                    <span>Mostrar já aprovadas/corrigidas</span>
                </label>
                <label class="inline-flex items-center gap-1.5 cursor-pointer select-none">
                    <input type="checkbox" id="f-com-print" onchange="carregarAnomalias()" class="rounded border-slate-700 bg-slate-900 text-sky-400 focus:ring-0">
                    <span class="inline-flex items-center gap-1">
                        <i class="fa-regular fa-image text-sky-400"></i>
                        <span>Somente com print</span>
                        <span id="badge-qtd-print" class="text-[11px] font-mono text-sky-300"></span>
                    </span>
                </label>
            </div>
        </div>

        <!-- Tabela de Registros Fora do Padrão -->
        <div id="secao-tabela-anomalias" class="glass-card rounded-xl p-3.5 sm:p-4 space-y-2.5">
            <div class="flex flex-wrap items-center justify-between gap-2.5">
                <div class="flex flex-wrap items-baseline gap-2.5">
                    <h2 class="text-sm font-semibold text-white flex items-center gap-2">
                        <i class="fa-solid fa-list-ul text-amber-400"></i>
                        Registros Fora do Padrão
                    </h2>
                    <span class="text-[11px] text-slate-400" id="label-contagem-tabela">Carregando...</span>
                </div>

                <!-- Ordenação -->
                <div class="flex items-center gap-1.5 text-xs">
                    <span class="text-[11px] text-slate-400 hidden sm:inline"><i class="fa-solid fa-sort mr-1"></i>Ordenar:</span>
                    <select id="f-ordenacao" onchange="aplicarOrdenacao()" class="bg-slate-950 border border-slate-700 rounded-lg px-2.5 py-1 text-xs text-slate-200 focus:outline-none focus:border-blue-500">
                        <option value="metragem_desc" selected>Metragem: Maior → Menor</option>
                        <option value="metragem_asc">Metragem: Menor → Maior</option>
                        <option value="total_desc">Valor: Maior → Menor</option>
                        <option value="total_asc">Valor: Menor → Maior</option>
                        <option value="data_desc">Data: Mais recente → Antiga</option>
                        <option value="data_asc">Data: Mais antiga → Recente</option>
                    </select>
                    <button type="button" id="btn-inverter-ordem" onclick="inverterOrdenacao()" title="Inverter ordem (Maior ↔ Menor)" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 text-xs transition flex items-center gap-1">
                        <i id="icon-inverter-ordem" class="fa-solid fa-arrow-down-wide-short text-amber-400"></i>
                    </button>
                </div>
            </div>

            <!-- Barra de Paginação Superior (exibida quando houver mais de 100 registros) -->
            <div id="paginacao-anomalias-topo" class="hidden flex flex-wrap items-center justify-between gap-3 py-2 border-y border-slate-800/80 text-xs">
                <div class="text-slate-400" id="paginacao-info-topo">-</div>
                <div class="flex flex-wrap items-center gap-1.5" id="paginacao-controles-topo"></div>
            </div>

            <div class="overflow-x-auto rounded-xl border border-slate-800">
                <table class="w-full text-left text-xs text-slate-300">
                    <thead class="bg-slate-900/90 text-slate-400 font-semibold uppercase tracking-wider border-b border-slate-800">
                        <tr>
                            <th class="py-3 px-2.5 cursor-pointer hover:text-white select-none transition" onclick="ordenarPorColuna('data')" title="Clique para ordenar por Data">
                                Data <i id="sort-icon-data" class="fa-solid fa-sort text-[10px] ml-0.5 text-slate-600"></i>
                            </th>
                            <th class="py-3 px-2.5">OS / CDC</th>
                            <th class="py-3 px-2.5">Equipe</th>
                            <th class="py-3 px-2.5">Tipo</th>
                            <th class="py-3 px-2.5">Alerta / Motivo</th>
                            <th class="py-3 px-2.5 text-right cursor-pointer hover:text-white select-none transition" onclick="ordenarPorColuna('metragem')" title="Clique para ordenar por Metragem">
                                Metragem <i id="sort-icon-metragem" class="fa-solid fa-sort-down text-[10px] ml-0.5 text-amber-400"></i>
                            </th>
                            <th class="py-3 px-2.5 text-right cursor-pointer hover:text-white select-none transition" onclick="ordenarPorColuna('total')" title="Clique para ordenar por Valor Total">
                                Valor Total <i id="sort-icon-total" class="fa-solid fa-sort text-[10px] ml-0.5 text-slate-600"></i>
                            </th>
                            <th class="py-3 px-2.5 text-center">Validado</th>
                            <th class="py-3 px-2.5 text-center">Revisão</th>
                            <th class="py-3 px-2.5 text-right">Ações</th>
                        </tr>
                    </thead>
                    <tbody id="tbody-anomalias" class="divide-y divide-slate-800/60">
                        <tr>
                            <td colspan="10" class="py-10 text-center text-slate-500">Carregando registros...</td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <!-- Barra de Paginação (exibida quando houver mais de 100 registros) -->
            <div id="paginacao-anomalias" class="hidden flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-800/80 text-xs">
                <div class="text-slate-400" id="paginacao-info">-</div>
                <div class="flex flex-wrap items-center gap-1.5" id="paginacao-controles"></div>
            </div>
        </div>
    </main>

    <!-- Modal Corrigir Metragem -->
    <div id="modal-corrigir" class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/80 backdrop-blur-sm hidden">
        <div class="glass-card bg-slate-900 rounded-2xl max-w-2xl w-full max-h-[92vh] overflow-y-auto p-6 space-y-5 border border-slate-700 shadow-2xl">
            <div class="flex items-center justify-between border-b border-slate-800 pb-3">
                <h3 class="text-base font-bold text-white flex items-center gap-2">
                    <i class="fa-solid fa-pen-to-square text-amber-400"></i>
                    Corrigir Metragem
                </h3>
                <button onclick="fecharModalCorrigir()" class="text-slate-400 hover:text-white transition">
                    <i class="fa-solid fa-xmark text-lg"></i>
                </button>
            </div>

            <div class="space-y-4 text-xs text-slate-300">
                <div class="p-3 rounded-xl bg-slate-950 border border-slate-800 space-y-1">
                    <div class="flex justify-between">
                        <span class="text-slate-400">OS:</span>
                        <span class="font-mono font-bold text-white" id="m-os">-</span>
                    </div>
                    <div class="flex justify-between">
                        <span class="text-slate-400">Equipe / Data:</span>
                        <span class="text-slate-200" id="m-equipe-data">-</span>
                    </div>
                    <div class="flex justify-between">
                        <span class="text-slate-400">Metragem Atual:</span>
                        <span class="font-mono font-bold text-rose-400" id="m-metragem-atual">-</span>
                    </div>
                    <div class="flex justify-between">
                        <span class="text-slate-400">Valor Unitário:</span>
                        <span class="font-mono text-slate-200" id="m-valor-unit">-</span>
                    </div>
                </div>

                <!-- Preview do Print da OS dentro do modal de correção -->
                <div id="m-print-box" class="hidden space-y-1.5">
                    <div class="flex items-center justify-between">
                        <span class="text-[11px] font-semibold text-sky-300 flex items-center gap-1.5">
                            <i class="fa-regular fa-image"></i> Print do Campo / Observação da OS
                        </span>
                        <a id="m-print-link" href="#" target="_blank" class="text-[11px] text-sky-400 hover:text-sky-300 underline">
                            Abrir em nova aba <i class="fa-solid fa-arrow-up-right-from-square text-[9px] ml-0.5"></i>
                        </a>
                    </div>
                    <div class="rounded-xl overflow-hidden border border-slate-700 bg-slate-950 max-h-72 overflow-y-auto cursor-zoom-in" onclick="abrirPrintDaEdicao()">
                        <img id="m-print-img" src="" alt="Print da OS" class="w-full h-auto block">
                    </div>
                </div>

                <div>
                    <label class="block text-slate-400 mb-1 font-medium">Nova Metragem (m²):</label>
                    <input type="text" id="m-nova-metragem" oninput="atualizarPreviewTotal()" placeholder="Ex: 1.30" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-white font-mono text-sm focus:outline-none focus:border-amber-500">
                    <div class="flex items-center justify-between mt-1.5 text-[11px]">
                        <span class="text-slate-500">Aceita ponto ou vírgula (ex: 1,30)</span>
                        <span class="text-emerald-400 font-semibold font-mono" id="m-preview-total">Novo total: -</span>
                    </div>
                </div>

                <div>
                    <label class="block text-slate-400 mb-1 font-medium">Observação (opcional):</label>
                    <input type="text" id="m-observacao" placeholder="Ex: Técnico digitou 130 cm, confirmado na foto da trena" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-white focus:outline-none focus:border-blue-500">
                </div>

                <div class="p-2.5 rounded-lg bg-emerald-500/10 border border-emerald-500/20 text-[11px] text-emerald-300 flex items-start gap-2">
                    <i class="fa-solid fa-shield-halved mt-0.5"></i>
                    <span>A correção atualiza <code class="text-white">brk_pav_comer</code> imediatamente, remove o print temporário e fica salva em <code class="text-white">rpa_pav_revisoes</code> para não ser sobrescrita.</span>
                </div>
            </div>

            <div class="flex items-center justify-end gap-2 border-t border-slate-800 pt-4">
                <button onclick="fecharModalCorrigir()" class="px-4 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium transition">
                    Cancelar
                </button>
                <button onclick="confirmarCorrecao()" id="btn-salvar-correcao" class="px-4 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-xs font-semibold transition flex items-center gap-1.5 shadow-lg shadow-amber-900/30">
                    <i class="fa-solid fa-check"></i> Salvar Correção
                </button>
            </div>
        </div>
    </div>

    <!-- Modal Visualizar Print da OS -->
    <div id="modal-print" onclick="if (event.target === this) fecharModalPrint()" class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/85 backdrop-blur-sm hidden">
        <div class="glass-card bg-slate-900 rounded-2xl max-w-6xl w-full max-h-[94vh] flex flex-col border border-slate-700 shadow-2xl overflow-hidden">
            <div class="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5 border-b border-slate-800 bg-slate-900/90">
                <div class="flex items-center gap-3">
                    <div class="w-8 h-8 rounded-lg bg-sky-500/15 border border-sky-500/30 flex items-center justify-center text-sky-300">
                        <i class="fa-regular fa-image"></i>
                    </div>
                    <div>
                        <h3 class="text-sm font-bold text-white flex items-center gap-2">
                            Print da OS <span id="p-os" class="font-mono text-sky-300">-</span>
                        </h3>
                        <p id="p-meta" class="text-[11px] text-slate-400">-</p>
                    </div>
                </div>
                <div class="flex items-center gap-2">
                    <a id="p-nova-aba" href="#" target="_blank" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-medium border border-slate-700 transition flex items-center gap-1.5">
                        <i class="fa-solid fa-arrow-up-right-from-square text-[11px]"></i> Nova aba
                    </a>
                    <button id="p-btn-corrigir" onclick="corrigirDoModalPrint()" class="px-3 py-1.5 rounded-lg bg-amber-600/20 hover:bg-amber-600/35 text-amber-300 border border-amber-500/30 text-xs font-semibold transition flex items-center gap-1.5">
                        <i class="fa-solid fa-pen"></i> Corrigir
                    </button>
                    <button id="p-btn-validar" onclick="validarDoModalPrint()" class="px-3 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 border border-emerald-500/30 text-xs font-semibold transition flex items-center gap-1.5">
                        <i class="fa-solid fa-check"></i> Validar OK
                    </button>
                    <button onclick="fecharModalPrint()" class="ml-1 text-slate-400 hover:text-white transition p-1.5">
                        <i class="fa-solid fa-xmark text-lg"></i>
                    </button>
                </div>
            </div>
            <div class="flex-1 overflow-auto bg-slate-950 p-3 flex items-start justify-center">
                <img id="p-img" src="" alt="Print do campo de metragem e observação" class="max-w-full h-auto rounded-lg border border-slate-800 shadow-lg">
            </div>
        </div>
    </div>

    <!-- Modal Importar Base (Esquema Projeto Atlas) -->
    <div id="modal-importar" onclick="if (event.target === this) fecharModalImportar()" class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/85 backdrop-blur-sm hidden">
        <div class="glass-card bg-slate-900 rounded-2xl max-w-3xl w-full max-h-[92vh] flex flex-col border border-slate-700 shadow-2xl overflow-hidden">
            <div class="flex items-center justify-between px-6 py-4 border-b border-slate-800 bg-slate-900/95">
                <div class="flex items-center gap-3">
                    <div class="w-9 h-9 rounded-xl bg-indigo-500/20 border border-indigo-500/30 flex items-center justify-center text-indigo-300">
                        <i class="fa-solid fa-file-arrow-up"></i>
                    </div>
                    <div>
                        <div class="flex items-center gap-2">
                            <h3 class="text-base font-bold text-white">Importar Base Pav. Comercial</h3>
                            <span class="px-2 py-0.5 rounded-md text-[10px] font-mono font-semibold bg-indigo-500/15 text-indigo-300 border border-indigo-500/30">brk_pav_comer</span>
                        </div>
                        <p class="text-[11px] text-slate-400">Padrão Atlas: upload individual ou em lote (.CSV, .XLSX, .XLS) com Verificador de Posição de Data</p>
                    </div>
                </div>
                <button onclick="fecharModalImportar()" class="text-slate-400 hover:text-white transition p-1">
                    <i class="fa-solid fa-xmark text-lg"></i>
                </button>
            </div>

            <div class="p-6 overflow-y-auto space-y-5 text-xs">
                <!-- Barra Base Modelo -->
                <div class="rounded-xl bg-slate-950/80 border border-slate-800 px-4 py-3 flex flex-wrap items-center justify-between gap-3">
                    <div class="flex items-center gap-2.5 min-w-0">
                        <div class="w-8 h-8 rounded-lg bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center text-emerald-400 shrink-0">
                            <i class="fa-solid fa-file-excel"></i>
                        </div>
                        <div>
                            <div class="text-xs font-semibold text-slate-100">Precisa do formato padrão aceito pelo banco?</div>
                            <div class="text-[11px] text-slate-400">Baixe a base modelo já com as colunas exatas de <code class="text-slate-300">brk_pav_comer</code> e exemplos formatados.</div>
                        </div>
                    </div>
                    <div class="flex items-center gap-2 shrink-0">
                        <a href="/api/pavimento/importar/modelo?formato=xlsx" download class="px-3 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 border border-emerald-500/40 text-xs font-semibold transition flex items-center gap-1.5">
                            <i class="fa-solid fa-download text-[11px]"></i>
                            <span>Baixar Base Modelo (.XLSX)</span>
                        </a>
                        <a href="/api/pavimento/importar/modelo?formato=csv" download class="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 hover:text-white border border-slate-700 text-xs font-medium transition flex items-center gap-1" title="Baixar modelo em CSV (separado por ponto e vírgula)">
                            <i class="fa-solid fa-file-csv text-[11px]"></i>
                            <span>.CSV</span>
                        </a>
                    </div>
                </div>

                <!-- Banner de Resultado -->
                <div id="imp-feedback" class="hidden rounded-xl p-3.5 text-xs"></div>

                <!-- Formulário de Upload -->
                <form id="form-importar-pav" onsubmit="enviarImportacaoPav(event)" class="space-y-4">
                    <div id="imp-dropzone" class="rounded-xl border-2 border-dashed border-slate-700 hover:border-indigo-500/70 bg-slate-950/70 p-5 cursor-pointer transition flex items-center gap-4">
                        <input type="file" id="imp-file-input" name="file" accept=".csv,.xlsx,.xls,.txt" multiple class="hidden">
                        <div class="w-11 h-11 rounded-xl bg-indigo-500/15 text-indigo-400 border border-indigo-500/25 flex items-center justify-center shrink-0 text-lg">
                            <i class="fa-solid fa-cloud-arrow-up"></i>
                        </div>
                        <div class="min-w-0 flex-1">
                            <div class="font-bold text-slate-100 text-sm">Clique para selecionar ou arraste 1 ou mais arquivos aqui (Lote)</div>
                            <div class="text-[11px] text-slate-400 mt-0.5">Formatos aceitos: CSV ou Excel (.xlsx, .xls) — Múltiplos arquivos permitidos</div>
                            <div id="imp-file-info" class="text-[11px] text-indigo-300 mt-1.5"></div>
                        </div>
                    </div>

                    <!-- Painel Verificador de Posição de Data (Padrão Atlas) -->
                    <div id="imp-date-verifier" class="hidden rounded-xl bg-slate-950/90 border border-slate-800 p-3.5 space-y-2.5"></div>

                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <div>
                            <label class="block text-slate-400 mb-1 font-medium">Verificador de Posição de Data:</label>
                            <select id="imp-date-format" name="date_format" onchange="verificarDatasImportacao()" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500">
                                <option value="auto" selected>📅 Auto-verificar (DD/MM vs MM/DD)</option>
                                <option value="dmy">📅 Dia/Mês/Ano (DD/MM/AAAA)</option>
                                <option value="mdy">📅 Mês/Dia/Ano (MM/DD/AAAA)</option>
                                <option value="swap">🔄 Inverter Dia ↔ Mês (03/11 ↔ 11/03)</option>
                            </select>
                        </div>
                        <div>
                            <label class="block text-slate-400 mb-1 font-medium">Comportamento ao carregar:</label>
                            <select id="imp-action" name="action" class="w-full bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500">
                                <option value="substituir_data" selected>Substituir mesma data (recomendado)</option>
                                <option value="append">Adicionar ao final (Append)</option>
                            </select>
                        </div>
                    </div>

                    <div class="p-2.5 rounded-lg bg-emerald-500/10 border border-emerald-500/20 text-[11px] text-emerald-300 flex items-start gap-2">
                        <i class="fa-solid fa-shield-halved mt-0.5"></i>
                        <span>No modo <strong>Substituir mesma data</strong>, registros já validados (<code class="text-white">validado = TRUE</code>) e revisões de <code class="text-white">rpa_pav_revisoes</code> são preservados intactos. O valor unitário é preenchido automaticamente pela habilidade caso não conste no arquivo.</span>
                    </div>

                    <div class="flex items-center justify-end gap-2 pt-1">
                        <button type="button" onclick="limparImportacaoPav()" class="px-3.5 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 font-medium transition">
                            Limpar
                        </button>
                        <button type="submit" id="btn-imp-enviar" disabled class="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-45 disabled:cursor-not-allowed text-white font-semibold transition flex items-center gap-2 shadow-lg shadow-indigo-900/30">
                            <i class="fa-solid fa-upload"></i>
                            <span id="btn-imp-label">Carregar Base</span>
                        </button>
                    </div>
                </form>

                <!-- Histórico Recente de Importações -->
                <div class="border-t border-slate-800 pt-4 space-y-2.5">
                    <div class="flex items-center justify-between">
                        <h4 class="text-xs font-bold text-slate-200 flex items-center gap-1.5">
                            <i class="fa-solid fa-clock-rotate-left text-slate-400"></i>
                            Histórico Recente de Importações
                        </h4>
                        <button type="button" onclick="carregarHistoricoImportacoes()" class="text-[11px] text-slate-400 hover:text-white transition">
                            <i class="fa-solid fa-rotate mr-1"></i>Atualizar
                        </button>
                    </div>
                    <div class="overflow-x-auto rounded-xl border border-slate-800 max-h-56 overflow-y-auto">
                        <table class="w-full text-left text-[11px] text-slate-300">
                            <thead class="bg-slate-950/90 text-slate-400 uppercase sticky top-0 border-b border-slate-800">
                                <tr>
                                    <th class="py-2 px-2.5">Data / Hora</th>
                                    <th class="py-2 px-2.5">Usuário</th>
                                    <th class="py-2 px-2.5">Arquivo</th>
                                    <th class="py-2 px-2.5 text-right">Linhas</th>
                                    <th class="py-2 px-2.5">Data Ref.</th>
                                    <th class="py-2 px-2.5">Modo</th>
                                    <th class="py-2 px-2.5">Status</th>
                                </tr>
                            </thead>
                            <tbody id="tbody-imp-historico" class="divide-y divide-slate-800/60">
                                <tr><td colspan="7" class="py-5 text-center text-slate-500">Carregando histórico...</td></tr>
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>
    </div>

    <script>
        let ULTIMOS_REGISTROS = [];
        let ITEM_EDICAO = null;
        let IDX_PRINT = null;
        const ITENS_POR_PAGINA = 100;
        let PAGINA_ATUAL = 1;

        function esc(str) {
            return String(str ?? '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }

        function fmtBRL(v) {
            return Number(v || 0).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
        }

        function fmtNum(v, dec = 2) {
            return Number(v || 0).toLocaleString('pt-BR', { minimumFractionDigits: dec, maximumFractionDigits: dec });
        }

        function toISO(d) {
            const y = d.getFullYear();
            const m = String(d.getMonth() + 1).padStart(2, '0');
            const day = String(d.getDate()).padStart(2, '0');
            return `${y}-${m}-${day}`;
        }

        function aplicarAtalhoPeriodo(tipo) {
            const hoje = new Date();
            let ini = '';
            let fim = toISO(hoje);

            if (tipo === 'hoje') {
                ini = fim;
            } else if (tipo === 'ontem') {
                const d = new Date(hoje);
                d.setDate(d.getDate() - 1);
                ini = toISO(d);
                fim = ini;
            } else if (tipo === 'semana') {
                const dow = (hoje.getDay() + 6) % 7; // Seg = 0
                const dIni = new Date(hoje);
                dIni.setDate(hoje.getDate() - dow);
                const dFim = new Date(dIni);
                dFim.setDate(dIni.getDate() + 6);
                ini = toISO(dIni);
                fim = toISO(dFim);
            } else if (tipo === '7d') {
                const d = new Date(hoje);
                d.setDate(d.getDate() - 6);
                ini = toISO(d);
            } else if (tipo === '30d') {
                const d = new Date(hoje);
                d.setDate(d.getDate() - 29);
                ini = toISO(d);
            } else if (tipo === 'ciclo_atual' || tipo === 'medicao') {
                // Período de medição BRK: dia 16 do mês anterior até dia 15 do mês atual (ou 16 atual a 15 próximo)
                const y = hoje.getFullYear();
                const m = hoje.getMonth();
                if (hoje.getDate() >= 16) {
                    ini = toISO(new Date(y, m, 16));
                    fim = toISO(new Date(y, m + 1, 15));
                } else {
                    ini = toISO(new Date(y, m - 1, 16));
                    fim = toISO(new Date(y, m, 15));
                }
            } else if (tipo === 'ciclo_anterior') {
                const y = hoje.getFullYear();
                const m = hoje.getMonth();
                if (hoje.getDate() >= 16) {
                    ini = toISO(new Date(y, m - 1, 16));
                    fim = toISO(new Date(y, m, 15));
                } else {
                    ini = toISO(new Date(y, m - 2, 16));
                    fim = toISO(new Date(y, m - 1, 15));
                }
            } else if (tipo === 'tudo') {
                ini = '';
                fim = '';
            }

            document.getElementById('f-data-inicio').value = ini;
            document.getElementById('f-data-fim').value = fim;

            document.querySelectorAll('.btn-periodo').forEach(b => {
                const ativo = b.getAttribute('data-periodo') === tipo;
                b.className = ativo
                    ? 'btn-periodo px-2.5 py-1 rounded-lg bg-blue-600/30 text-blue-200 text-xs font-semibold border border-blue-500/60 transition'
                    : 'btn-periodo px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-medium border border-slate-700 transition';
            });

            carregarAnomalias();
        }

        async function carregarAnomalias(manterPagina = false) {
            const icon = document.getElementById('btn-refresh-icon');
            if (icon) icon.classList.add('fa-spin');
            if (!manterPagina) PAGINA_ATUAL = 1;

            try {
                const params = new URLSearchParams();
                const di = document.getElementById('f-data-inicio').value;
                const df = document.getElementById('f-data-fim').value;
                const lpRaw = document.getElementById('f-lim-passeio').value;
                const lmRaw = document.getElementById('f-lim-mureta').value;
                const lp = lpRaw !== '' ? lpRaw : '0';
                const lm = lmRaw !== '' ? lmRaw : '0';
                const soConcluidas = document.getElementById('f-so-concluidas').checked ? '1' : '0';
                const zer = document.getElementById('f-zeradas').checked ? '1' : '0';
                const bai = document.getElementById('f-baixas').checked ? '1' : '0';
                const rev = document.getElementById('f-revisadas').checked ? '1' : '0';
                const comPrint = document.getElementById('f-com-print').checked ? '1' : '0';
                const busca = document.getElementById('f-busca').value.trim();

                if (di) params.set('data_inicio', di);
                if (df) params.set('data_fim', df);
                if (!di && !df) params.set('todos', '1');
                params.set('limite_passeio', lp);
                params.set('limite_mureta', lm);
                params.set('apenas_concluidas', soConcluidas);
                params.set('incluir_zeradas', zer);
                params.set('incluir_muito_baixas', bai);
                params.set('incluir_revisadas', rev);
                params.set('apenas_com_print', comPrint);
                if (busca) params.set('busca', busca);

                const res = await fetch('/api/pavimento/anomalias?' + params.toString());
                if (res.status === 401) { window.location.href = '/login'; return; }
                const data = await res.json();
                if (data.erro) throw new Error(data.erro);

                ULTIMOS_REGISTROS = data.registros || [];
                ordenarRegistrosInPlace();
                const totalPaginas = Math.max(1, Math.ceil(ULTIMOS_REGISTROS.length / ITENS_POR_PAGINA));
                if (PAGINA_ATUAL > totalPaginas) PAGINA_ATUAL = totalPaginas;

                renderKPIs(data.resumo || {});
                renderMedias(data.medias_tipo || []);
                renderTabela(ULTIMOS_REGISTROS);
            } catch (err) {
                console.error(err);
                ocultarPaginacao();
                document.getElementById('tbody-anomalias').innerHTML =
                    `<tr><td colspan="10" class="py-8 text-center text-rose-400">Erro ao carregar auditoria: ${esc(err.message)}</td></tr>`;
            } finally {
                if (icon) icon.classList.remove('fa-spin');
            }
        }

        function fmtPct(parte, total) {
            const p = Number(parte || 0);
            const t = Number(total || 0);
            if (!t) return '0,0%';
            return fmtNum((p / t) * 100, 1) + '%';
        }

        function renderKPIs(r) {
            const totalOS = Number(r.total_os_periodo || 0);
            const totalAlertas = Number(r.total_alertas_pendentes || 0);
            const totalRevisadas = Number(r.total_revisadas || 0);

            const valTotal = Number(r.valor_total_periodo || 0);
            const valRisco = Number(r.valor_risco || 0);
            const valAprov = Number(r.valor_aprovado || 0);

            const metrTotal = Number(r.metragem_total_periodo || 0);
            const metrRisco = Number(r.metragem_risco || 0);
            const metrAprov = Number(r.metragem_aprovada || 0);

            // Linha 1: OS
            document.getElementById('kpi-os-total').innerText = totalOS.toLocaleString('pt-BR');
            document.getElementById('kpi-pendentes').innerText = totalAlertas.toLocaleString('pt-BR');
            document.getElementById('kpi-quebra-niveis').innerHTML =
                `<span class="text-rose-400 font-semibold">${r.criticos || 0} críticos</span> • ` +
                `<span class="text-amber-400 font-semibold">${r.altos || 0} acima</span> • ` +
                `<span class="text-yellow-300">${r.zeradas || 0} zeradas</span>` +
                (r.muito_baixas ? ` • <span class="text-sky-400">${r.muito_baixas} baixas</span>` : '');
            document.getElementById('kpi-revisadas').innerText = totalRevisadas.toLocaleString('pt-BR');
            document.getElementById('kpi-os-aprovadas-detalhe').innerText =
                `${fmtPct(totalRevisadas, totalOS)} do período • protegidas contra reprocessamento`;

            // Linha 2: Valores
            document.getElementById('kpi-valor-total').innerText = fmtBRL(valTotal);
            document.getElementById('kpi-valor-risco').innerText = fmtBRL(valRisco);
            document.getElementById('kpi-valor-risco-detalhe').innerText = `${fmtPct(valRisco, valTotal)} do valor total`;
            document.getElementById('kpi-valor-aprovado').innerText = fmtBRL(valAprov);
            document.getElementById('kpi-valor-aprovado-detalhe').innerText = `${fmtPct(valAprov, valTotal)} do valor total`;

            // Linha 3: Metragem
            document.getElementById('kpi-metragem-total').innerText = `${fmtNum(metrTotal)} m²`;
            const maiorEl = document.getElementById('kpi-maior-detalhe');
            const maiorTxt = r.maior_os && r.maior_os !== '-'
                ? `Maior: ${fmtNum(r.maior_metragem || 0)} m² • OS ${r.maior_os} (${r.maior_data})`
                : 'Nenhum registro no período';
            maiorEl.innerText = maiorTxt;
            maiorEl.title = r.maior_os && r.maior_os !== '-'
                ? `Maior metragem: ${fmtNum(r.maior_metragem || 0)} m² • OS ${r.maior_os} • ${r.maior_equipe} (${r.maior_data})`
                : '';
            document.getElementById('kpi-metragem-risco').innerText = `${fmtNum(metrRisco)} m²`;
            document.getElementById('kpi-metragem-risco-detalhe').innerText = `${fmtPct(metrRisco, metrTotal)} da metragem total`;
            document.getElementById('kpi-metragem-aprovada').innerText = `${fmtNum(metrAprov)} m²`;
            document.getElementById('kpi-metragem-aprovada-detalhe').innerText = `${fmtPct(metrAprov, metrTotal)} da metragem total`;

            const badgePrint = document.getElementById('badge-qtd-print');
            if (badgePrint) {
                const qtdPrint = Number(r.total_com_print || 0);
                badgePrint.innerText = `(${qtdPrint.toLocaleString('pt-BR')})`;
            }
        }

        function renderMedias(lista) {
            const el = document.getElementById('barra-medias');
            if (!lista.length) {
                el.innerHTML = '';
                return;
            }
            el.innerHTML = '<span class="text-slate-500">Referência no período:</span> ' + lista.map(m =>
                `<span class="px-2 py-0.5 rounded-md bg-slate-900 border border-slate-800 text-slate-300 font-mono">` +
                `${esc(m.tipo)}: med ${fmtNum(m.mediana)}m² / méd ${fmtNum(m.media)}m²</span>`
            ).join('');
        }

        function badgeTipo(tipo) {
            const estilos = {
                'PASSEIO': 'bg-blue-500/15 text-blue-300 border-blue-500/30',
                'MURETA': 'bg-purple-500/15 text-purple-300 border-purple-500/30',
                'ASFALTO': 'bg-slate-600/30 text-slate-200 border-slate-500/40',
                'PARALELO': 'bg-teal-500/15 text-teal-300 border-teal-500/30',
            };
            const cls = estilos[tipo] || 'bg-slate-800 text-slate-300 border-slate-700';
            return `<span class="px-2 py-0.5 rounded-md text-[10px] font-bold border ${cls}">${esc(tipo)}</span>`;
        }

        function badgeNivel(nivel) {
            if (nivel === 'CRITICO') return '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-rose-500/20 text-rose-300 border border-rose-500/40"><i class="fa-solid fa-fire mr-1"></i>CRÍTICO</span>';
            if (nivel === 'ALTO') return '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-500/20 text-amber-300 border border-amber-500/40"><i class="fa-solid fa-arrow-up mr-1"></i>ACIMA</span>';
            if (nivel === 'ZERADA') return '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-yellow-500/15 text-yellow-300 border border-yellow-500/30"><i class="fa-solid fa-circle-exclamation mr-1"></i>ZERADA</span>';
            if (nivel === 'MUITO_BAIXA') return '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-sky-500/15 text-sky-300 border border-sky-500/30"><i class="fa-solid fa-arrow-down mr-1"></i>BAIXA</span>';
            return '<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-slate-700/40 text-slate-300 border border-slate-600">REVISADO</span>';
        }

        function badgeValidado(item) {
            if (item.validado) {
                return '<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40" title="Validado no banco (validado = TRUE) — não será sobrescrito pelo robô"><i class="fa-solid fa-lock text-[9px]"></i>Sim</span>';
            }
            return '<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-slate-800/90 text-slate-400 border border-slate-700" title="Ainda não validado — pode ser atualizado pelo robô">Não</span>';
        }

        function badgeRevisao(item) {
            if (item.status_revisao === 'CORRIGIDO') {
                const orig = item.metragem_original != null ? ` (era ${fmtNum(item.metragem_original)} m²)` : '';
                return `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30" title="${esc(item.observacao_revisao || '')}">CORRIGIDO${esc(orig)}</span>`;
            }
            if (item.status_revisao === 'APROVADO') {
                return `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-blue-500/15 text-blue-300 border border-blue-500/30">APROVADO OK</span>`;
            }
            return '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-slate-800 text-slate-400 border border-slate-700">PENDENTE</span>';
        }

        function getModoOrdenacao() {
            return document.getElementById('f-ordenacao')?.value || 'metragem_desc';
        }

        function atualizarIconesOrdenacao() {
            const modo = getModoOrdenacao();
            const [campo, dir] = modo.split('_');
            ['data', 'metragem', 'total'].forEach(c => {
                const icon = document.getElementById(`sort-icon-${c}`);
                if (!icon) return;
                if (c === campo) {
                    icon.className = dir === 'asc'
                        ? 'fa-solid fa-sort-up text-[10px] ml-0.5 text-amber-400'
                        : 'fa-solid fa-sort-down text-[10px] ml-0.5 text-amber-400';
                } else {
                    icon.className = 'fa-solid fa-sort text-[10px] ml-0.5 text-slate-600';
                }
            });
            const invIcon = document.getElementById('icon-inverter-ordem');
            if (invIcon) {
                invIcon.className = dir === 'asc'
                    ? 'fa-solid fa-arrow-up-short-wide text-amber-400'
                    : 'fa-solid fa-arrow-down-wide-short text-amber-400';
            }
        }

        function ordenarRegistrosInPlace() {
            const modo = getModoOrdenacao();
            const [campo, dir] = modo.split('_');
            const mult = dir === 'asc' ? 1 : -1;

            ULTIMOS_REGISTROS.sort((a, b) => {
                let diff = 0;
                if (campo === 'metragem') {
                    diff = Number(a.metragem || 0) - Number(b.metragem || 0);
                } else if (campo === 'total') {
                    diff = Number(a.total || 0) - Number(b.total || 0);
                } else if (campo === 'data') {
                    const da = String(a.data || '');
                    const db = String(b.data || '');
                    diff = da < db ? -1 : (da > db ? 1 : 0);
                }
                if (diff !== 0) return diff * mult;
                // Desempate estável
                const mDiff = Number(b.metragem || 0) - Number(a.metragem || 0);
                if (mDiff !== 0) return mDiff;
                return String(b.data || '').localeCompare(String(a.data || ''));
            });
            atualizarIconesOrdenacao();
        }

        function aplicarOrdenacao() {
            PAGINA_ATUAL = 1;
            ordenarRegistrosInPlace();
            renderTabela(ULTIMOS_REGISTROS);
        }

        function inverterOrdenacao() {
            const sel = document.getElementById('f-ordenacao');
            if (!sel) return;
            const [campo, dir] = (sel.value || 'metragem_desc').split('_');
            sel.value = `${campo}_${dir === 'desc' ? 'asc' : 'desc'}`;
            aplicarOrdenacao();
        }

        function ordenarPorColuna(campo) {
            const sel = document.getElementById('f-ordenacao');
            if (!sel) return;
            const [atualCampo, atualDir] = (sel.value || 'metragem_desc').split('_');
            const novaDir = (atualCampo === campo && atualDir === 'desc') ? 'asc' : 'desc';
            sel.value = `${campo}_${novaDir}`;
            aplicarOrdenacao();
        }

        function ocultarPaginacao() {
            document.getElementById('paginacao-anomalias-topo')?.classList.add('hidden');
            document.getElementById('paginacao-anomalias')?.classList.add('hidden');
        }

        function irParaPagina(pagina, rolarTopo = false) {
            const totalPaginas = Math.max(1, Math.ceil(ULTIMOS_REGISTROS.length / ITENS_POR_PAGINA));
            const alvo = Math.min(Math.max(1, pagina), totalPaginas);
            if (alvo === PAGINA_ATUAL) return;
            PAGINA_ATUAL = alvo;
            renderTabela(ULTIMOS_REGISTROS);
            if (rolarTopo) {
                document.getElementById('secao-tabela-anomalias')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
            }
        }

        function renderPaginacao(totalItens, inicio, fim) {
            const slots = [
                { bar: document.getElementById('paginacao-anomalias-topo'), info: document.getElementById('paginacao-info-topo'), ctrl: document.getElementById('paginacao-controles-topo'), rolar: false },
                { bar: document.getElementById('paginacao-anomalias'), info: document.getElementById('paginacao-info'), ctrl: document.getElementById('paginacao-controles'), rolar: true },
            ];

            if (totalItens <= ITENS_POR_PAGINA) {
                ocultarPaginacao();
                return;
            }

            const totalPaginas = Math.ceil(totalItens / ITENS_POR_PAGINA);
            const infoHtml =
                `Exibindo <strong class="text-white">${(inicio + 1).toLocaleString('pt-BR')}–${fim.toLocaleString('pt-BR')}</strong> ` +
                `de <strong class="text-white">${totalItens.toLocaleString('pt-BR')}</strong> registros ` +
                `<span class="text-slate-500">(Exportar CSV baixa todos os ${totalItens.toLocaleString('pt-BR')})</span>`;

            const btnCls = (disabled, active = false) => {
                if (active) return 'px-2.5 py-1 rounded-lg bg-blue-600 text-white border border-blue-500 font-bold';
                if (disabled) return 'px-2.5 py-1 rounded-lg bg-slate-900 text-slate-600 border border-slate-800 cursor-not-allowed';
                return 'px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition cursor-pointer';
            };

            const paginas = [];
            const delta = 2;
            for (let p = 1; p <= totalPaginas; p++) {
                if (p === 1 || p === totalPaginas || (p >= PAGINA_ATUAL - delta && p <= PAGINA_ATUAL + delta)) {
                    paginas.push(p);
                } else if (paginas[paginas.length - 1] !== '...') {
                    paginas.push('...');
                }
            }

            slots.forEach(({ bar, info, ctrl, rolar }) => {
                if (!bar || !info || !ctrl) return;
                bar.classList.remove('hidden');
                info.innerHTML = infoHtml;

                const rFlag = rolar ? 'true' : 'false';
                let htmlBtns = '';
                htmlBtns += `<button type="button" onclick="irParaPagina(1, ${rFlag})" ${PAGINA_ATUAL === 1 ? 'disabled' : ''} class="${btnCls(PAGINA_ATUAL === 1)}" title="Primeira página">&laquo;</button>`;
                htmlBtns += `<button type="button" onclick="irParaPagina(${PAGINA_ATUAL - 1}, ${rFlag})" ${PAGINA_ATUAL === 1 ? 'disabled' : ''} class="${btnCls(PAGINA_ATUAL === 1)}">Anterior</button>`;

                paginas.forEach(p => {
                    if (p === '...') {
                        htmlBtns += `<span class="px-1.5 text-slate-500">…</span>`;
                    } else {
                        htmlBtns += `<button type="button" onclick="irParaPagina(${p}, ${rFlag})" class="${btnCls(false, p === PAGINA_ATUAL)}">${p}</button>`;
                    }
                });

                htmlBtns += `<button type="button" onclick="irParaPagina(${PAGINA_ATUAL + 1}, ${rFlag})" ${PAGINA_ATUAL === totalPaginas ? 'disabled' : ''} class="${btnCls(PAGINA_ATUAL === totalPaginas)}">Próxima</button>`;
                htmlBtns += `<button type="button" onclick="irParaPagina(${totalPaginas}, ${rFlag})" ${PAGINA_ATUAL === totalPaginas ? 'disabled' : ''} class="${btnCls(PAGINA_ATUAL === totalPaginas)}" title="Última página">&raquo;</button>`;
                ctrl.innerHTML = htmlBtns;
            });
        }

        function renderTabela(lista) {
            const tbody = document.getElementById('tbody-anomalias');
            const total = lista.length;

            if (!total) {
                document.getElementById('label-contagem-tabela').innerText = '0 registro(s) listado(s)';
                ocultarPaginacao();
                tbody.innerHTML = `
                    <tr>
                        <td colspan="10" class="py-12 text-center">
                            <div class="text-emerald-400 text-2xl mb-2"><i class="fa-regular fa-circle-check"></i></div>
                            <div class="text-slate-300 font-semibold">Nenhum registro fora do padrão encontrado!</div>
                            <div class="text-slate-500 text-xs mt-1">Todas as metragens dentro dos limites configurados para este período.</div>
                        </td>
                    </tr>`;
                return;
            }

            const totalPaginas = Math.max(1, Math.ceil(total / ITENS_POR_PAGINA));
            if (PAGINA_ATUAL > totalPaginas) PAGINA_ATUAL = totalPaginas;
            const inicio = (PAGINA_ATUAL - 1) * ITENS_POR_PAGINA;
            const fim = Math.min(inicio + ITENS_POR_PAGINA, total);
            const paginaItens = total > ITENS_POR_PAGINA ? lista.slice(inicio, fim) : lista;

            document.getElementById('label-contagem-tabela').innerText = total > ITENS_POR_PAGINA
                ? `Exibindo ${(inicio + 1).toLocaleString('pt-BR')}–${fim.toLocaleString('pt-BR')} de ${total.toLocaleString('pt-BR')} registro(s) • Página ${PAGINA_ATUAL}/${totalPaginas}`
                : `${total.toLocaleString('pt-BR')} registro(s) listado(s)`;

            tbody.innerHTML = paginaItens.map((item, localIdx) => {
                const idx = inicio + localIdx;
                const metrCls = item.nivel_alerta === 'CRITICO' ? 'text-rose-400 font-black text-sm'
                              : item.nivel_alerta === 'ALTO' ? 'text-amber-300 font-bold'
                              : 'text-slate-200 font-semibold';
                const pendente = !item.validado && item.status_revisao === 'PENDENTE';
                const btnPrint = item.tem_print
                    ? `<button onclick="abrirModalPrint(${idx})" class="px-2.5 py-1 rounded-lg bg-sky-500/15 hover:bg-sky-500/30 text-sky-300 border border-sky-500/30 font-semibold transition" title="Ver print do campo de metragem e observação da OS">
                           <i class="fa-regular fa-image mr-1"></i>Print
                       </button>`
                    : '';
                const acoes = pendente
                    ? `<div class="flex items-center justify-end gap-1.5">
                           ${btnPrint}
                           <button onclick="abrirModalCorrigir(${idx})" class="px-2.5 py-1 rounded-lg bg-amber-600/20 hover:bg-amber-600/35 text-amber-300 border border-amber-500/30 font-semibold transition" title="Corrigir metragem e travar como Validado">
                               <i class="fa-solid fa-pen mr-1"></i>Corrigir
                           </button>
                           <button onclick="aprovarOS(${idx})" class="px-2.5 py-1 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 border border-emerald-500/30 font-semibold transition" title="Validar metragem atual (protege contra sobrescrita)">
                               <i class="fa-solid fa-check mr-1"></i>Validar
                           </button>
                       </div>`
                    : `<div class="flex items-center justify-end gap-1.5">
                           ${btnPrint}
                           <button onclick="abrirModalCorrigir(${idx})" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition" title="Editar metragem">
                               <i class="fa-solid fa-pen"></i>
                           </button>
                           <button onclick="reabrirOS(${idx})" class="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-400 hover:text-white border border-slate-700 transition" title="Remover validação (permitir atualização do robô)">
                               <i class="fa-solid fa-rotate-left"></i>
                           </button>
                       </div>`;

                return `
                    <tr class="hover:bg-slate-800/40 transition ${!pendente ? 'opacity-75' : ''}">
                        <td class="py-2 px-2.5 font-mono text-slate-300 whitespace-nowrap">${esc(item.data_formatada)}</td>
                        <td class="py-2 px-2.5 whitespace-nowrap">
                            <div class="font-mono font-bold text-white">${esc(item.ordem_servico)}</div>
                            <div class="text-[10px] text-slate-500">CDC: ${esc(item.cdc_matricula || '-')}</div>
                        </td>
                        <td class="py-2 px-2.5 font-mono text-slate-300 whitespace-nowrap">${esc(item.recurso)}</td>
                        <td class="py-2 px-2.5 whitespace-nowrap">${badgeTipo(item.tipo_pavimento)}</td>
                        <td class="py-2 px-2.5 min-w-[180px]">
                            <div class="flex items-center gap-1.5 flex-wrap">
                                ${badgeNivel(item.nivel_alerta)}
                                <span class="text-slate-300 text-[11px]">${esc(item.motivo_alerta)}</span>
                            </div>
                            ${item.observacao_revisao ? `<div class="text-[10px] text-emerald-400/90 mt-1"><i class="fa-regular fa-comment mr-1"></i>${esc(item.observacao_revisao)}</div>` : ''}
                        </td>
                        <td class="py-2 px-2.5 text-right font-mono whitespace-nowrap ${metrCls}">${fmtNum(item.metragem)} m²</td>
                        <td class="py-2 px-2.5 text-right font-mono text-slate-200 whitespace-nowrap">${fmtBRL(item.total)}</td>
                        <td class="py-2 px-2.5 text-center whitespace-nowrap">${badgeValidado(item)}</td>
                        <td class="py-2 px-2.5 text-center whitespace-nowrap">${badgeRevisao(item)}</td>
                        <td class="py-2 px-2.5 text-right whitespace-nowrap">${acoes}</td>
                    </tr>`;
            }).join('');

            renderPaginacao(total, inicio, fim);
        }

        function urlPrintOS(osNum) {
            return `/api/pavimento/print?os=${encodeURIComponent(osNum)}&t=${Date.now()}`;
        }

        function abrirModalPrint(idx) {
            const item = ULTIMOS_REGISTROS[idx];
            if (!item || !item.tem_print) return;
            IDX_PRINT = idx;
            const url = urlPrintOS(item.ordem_servico);
            document.getElementById('p-os').innerText = item.ordem_servico;
            document.getElementById('p-meta').innerText =
                `${item.recurso} • ${item.data_formatada} • Metragem atual: ${fmtNum(item.metragem)} m² (${fmtBRL(item.total)})`;
            document.getElementById('p-img').src = url;
            document.getElementById('p-nova-aba').href = url;
            const pendente = !item.validado && item.status_revisao === 'PENDENTE';
            document.getElementById('p-btn-validar').classList.toggle('hidden', !pendente);
            document.getElementById('modal-print').classList.remove('hidden');
        }

        function fecharModalPrint() {
            IDX_PRINT = null;
            document.getElementById('modal-print').classList.add('hidden');
            document.getElementById('p-img').src = '';
        }

        function corrigirDoModalPrint() {
            const idx = IDX_PRINT;
            fecharModalPrint();
            if (idx !== null) abrirModalCorrigir(idx);
        }

        async function validarDoModalPrint() {
            const idx = IDX_PRINT;
            if (idx === null) return;
            fecharModalPrint();
            await aprovarOS(idx);
        }

        function abrirPrintDaEdicao() {
            if (!ITEM_EDICAO || !ITEM_EDICAO.tem_print) return;
            const idx = ULTIMOS_REGISTROS.findIndex(r => r.id === ITEM_EDICAO.id && r.ordem_servico === ITEM_EDICAO.ordem_servico);
            if (idx >= 0) abrirModalPrint(idx);
        }

        function abrirModalCorrigir(idx) {
            ITEM_EDICAO = ULTIMOS_REGISTROS[idx];
            if (!ITEM_EDICAO) return;
            document.getElementById('m-os').innerText = ITEM_EDICAO.ordem_servico;
            document.getElementById('m-equipe-data').innerText = `${ITEM_EDICAO.recurso} • ${ITEM_EDICAO.data_formatada}`;
            document.getElementById('m-metragem-atual').innerText = `${fmtNum(ITEM_EDICAO.metragem)} m² (${fmtBRL(ITEM_EDICAO.total)})`;
            document.getElementById('m-valor-unit').innerText = `${fmtBRL(ITEM_EDICAO.valor)} / m²`;
            document.getElementById('m-nova-metragem').value = Number(ITEM_EDICAO.metragem || 0).toFixed(2);
            document.getElementById('m-observacao').value = ITEM_EDICAO.observacao_revisao || '';

            const printBox = document.getElementById('m-print-box');
            if (ITEM_EDICAO.tem_print) {
                const url = urlPrintOS(ITEM_EDICAO.ordem_servico);
                document.getElementById('m-print-img').src = url;
                document.getElementById('m-print-link').href = url;
                printBox.classList.remove('hidden');
            } else {
                document.getElementById('m-print-img').src = '';
                printBox.classList.add('hidden');
            }

            atualizarPreviewTotal();
            document.getElementById('modal-corrigir').classList.remove('hidden');
            setTimeout(() => document.getElementById('m-nova-metragem').focus(), 50);
        }

        function fecharModalCorrigir() {
            ITEM_EDICAO = null;
            document.getElementById('modal-corrigir').classList.add('hidden');
        }

        function atualizarPreviewTotal() {
            if (!ITEM_EDICAO) return;
            const raw = document.getElementById('m-nova-metragem').value.replace(',', '.').trim();
            const val = parseFloat(raw);
            const el = document.getElementById('m-preview-total');
            if (isNaN(val) || val < 0) {
                el.innerText = 'Novo total: valor inválido';
                el.className = 'text-rose-400 font-semibold font-mono';
            } else {
                const novoTotal = val * Number(ITEM_EDICAO.valor || 0);
                el.innerText = `Novo total: ${fmtBRL(novoTotal)}`;
                el.className = 'text-emerald-400 font-semibold font-mono';
            }
        }

        async function confirmarCorrecao() {
            if (!ITEM_EDICAO) return;
            const novaMetr = document.getElementById('m-nova-metragem').value.replace(',', '.').trim();
            const obs = document.getElementById('m-observacao').value.trim();
            if (!novaMetr || isNaN(parseFloat(novaMetr)) || parseFloat(novaMetr) < 0) {
                alert('Informe uma metragem válida (ex: 1.30).');
                return;
            }
            const btn = document.getElementById('btn-salvar-correcao');
            btn.disabled = true;
            try {
                const res = await fetch('/api/pavimento/revisao', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        registro_id: ITEM_EDICAO.id,
                        ordem_servico: ITEM_EDICAO.ordem_servico,
                        status_revisao: 'CORRIGIDO',
                        metragem_corrigida: novaMetr,
                        observacao: obs
                    })
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || data.mensagem || 'Erro ao salvar');
                fecharModalCorrigir();
                carregarAnomalias(true);
            } catch (e) {
                alert('Erro: ' + e.message);
            } finally {
                btn.disabled = false;
            }
        }

        async function aprovarOS(idx) {
            const item = ULTIMOS_REGISTROS[idx];
            if (!item) return;
            if (!confirm(`Confirmar que a OS ${item.ordem_servico} (${fmtNum(item.metragem)} m² / ${fmtBRL(item.total)}) está CORRETA?`)) return;
            try {
                const res = await fetch('/api/pavimento/revisao', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        registro_id: item.id,
                        ordem_servico: item.ordem_servico,
                        status_revisao: 'APROVADO',
                        observacao: 'Confirmado via painel de auditoria'
                    })
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || 'Erro ao aprovar');
                carregarAnomalias(true);
            } catch (e) {
                alert('Erro: ' + e.message);
            }
        }

        async function reabrirOS(idx) {
            const item = ULTIMOS_REGISTROS[idx];
            if (!item) return;
            try {
                const res = await fetch('/api/pavimento/revisao', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        registro_id: item.id,
                        ordem_servico: item.ordem_servico,
                        status_revisao: 'PENDENTE'
                    })
                });
                const data = await res.json();
                if (!res.ok || !data.sucesso) throw new Error(data.erro || 'Erro ao reabrir');
                carregarAnomalias(true);
            } catch (e) {
                alert('Erro: ' + e.message);
            }
        }

        function exportarCSV() {
            if (!ULTIMOS_REGISTROS.length) {
                alert('Nenhum registro listado para exportar.');
                return;
            }
            const cols = ['Data', 'OS', 'CDC', 'Equipe', 'Tipo', 'Status Atividade', 'Nivel Alerta', 'Motivo', 'Metragem', 'Valor Unitario', 'Total', 'Validado', 'Status Revisao', 'Observacao Revisao'];
            const linhas = [cols.join(';')];
            ULTIMOS_REGISTROS.forEach(r => {
                const vals = [
                    r.data_formatada, r.ordem_servico, r.cdc_matricula || '', r.recurso,
                    r.tipo_pavimento, r.status_atividade, r.nivel_alerta, r.motivo_alerta,
                    String(r.metragem).replace('.', ','), String(r.valor).replace('.', ','),
                    String(r.total).replace('.', ','), r.validado ? 'Sim' : 'Não', r.status_revisao, r.observacao_revisao || ''
                ].map(v => `"${String(v).replace(/"/g, '""')}"`);
                linhas.push(vals.join(';'));
            });
            const blob = new Blob(['\\uFEFF' + linhas.join('\\n')], { type: 'text/csv;charset=utf-8;' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `auditoria_pavimento_${toISO(new Date())}.csv`;
            a.click();
            URL.revokeObjectURL(url);
        }

        // ===================== IMPORTAÇÃO DE BASE (PADRÃO ATLAS) =====================
        let IMP_ARQUIVOS_SELECIONADOS = [];

        function abrirModalImportar() {
            document.getElementById('modal-importar').classList.remove('hidden');
            carregarHistoricoImportacoes();
        }

        function fecharModalImportar() {
            document.getElementById('modal-importar').classList.add('hidden');
        }

        function limparImportacaoPav() {
            IMP_ARQUIVOS_SELECIONADOS = [];
            const inp = document.getElementById('imp-file-input');
            if (inp) inp.value = '';
            document.getElementById('imp-file-info').innerHTML = '';
            const panel = document.getElementById('imp-date-verifier');
            panel.innerHTML = '';
            panel.classList.add('hidden');
            const fb = document.getElementById('imp-feedback');
            fb.classList.add('hidden');
            document.getElementById('btn-imp-enviar').disabled = true;
            document.getElementById('btn-imp-label').textContent = 'Carregar Base';
        }

        function atualizarResumoArquivosImp(files) {
            IMP_ARQUIVOS_SELECIONADOS = Array.from(files || []);
            const infoEl = document.getElementById('imp-file-info');
            const btn = document.getElementById('btn-imp-enviar');
            const lbl = document.getElementById('btn-imp-label');

            if (!IMP_ARQUIVOS_SELECIONADOS.length) {
                infoEl.innerHTML = '';
                btn.disabled = true;
                lbl.textContent = 'Carregar Base';
                document.getElementById('imp-date-verifier').classList.add('hidden');
                return;
            }

            let totalBytes = 0;
            const names = IMP_ARQUIVOS_SELECIONADOS.map(f => { totalBytes += f.size; return esc(f.name); });
            const totalKb = (totalBytes / 1024).toFixed(1);

            if (IMP_ARQUIVOS_SELECIONADOS.length === 1) {
                infoEl.innerHTML = `📄 Arquivo: <strong class="text-white">${names[0]}</strong> (${totalKb} KB)`;
                lbl.textContent = 'Carregar Base';
            } else {
                const preview = names.slice(0, 4).join(', ') + (names.length > 4 ? ` +${names.length - 4} mais` : '');
                infoEl.innerHTML = `📚 Lote com <strong class="text-white">${IMP_ARQUIVOS_SELECIONADOS.length} arquivos</strong> (${totalKb} KB): <span class="text-slate-300">${preview}</span>`;
                lbl.textContent = `Carregar Lote (${IMP_ARQUIVOS_SELECIONADOS.length})`;
            }
            btn.disabled = false;
        }

        async function verificarDatasImportacao() {
            const panel = document.getElementById('imp-date-verifier');
            const dateSelect = document.getElementById('imp-date-format');
            if (!IMP_ARQUIVOS_SELECIONADOS.length) {
                panel.classList.add('hidden');
                return;
            }

            panel.classList.remove('hidden');
            panel.innerHTML = `<div class="text-slate-400 flex items-center gap-2"><i class="fa-solid fa-spinner fa-spin text-indigo-400"></i> Verificando posição das datas (${IMP_ARQUIVOS_SELECIONADOS.length} arquivo${IMP_ARQUIVOS_SELECIONADOS.length > 1 ? 's' : ''})...</div>`;

            const fd = new FormData();
            fd.append('date_format', dateSelect.value || 'auto');
            IMP_ARQUIVOS_SELECIONADOS.forEach(f => fd.append('file', f));

            try {
                const res = await fetch('/api/pavimento/importar/verificar-datas', { method: 'POST', body: fd });
                if (res.status === 401) { window.location.href = '/login'; return; }
                const data = await res.json();
                if (!data.ok || !Array.isArray(data.files)) {
                    panel.innerHTML = `<div class="text-rose-400">⚠️ ${esc(data.error || data.erro || 'Não foi possível verificar as datas.')}</div>`;
                    return;
                }

                let htmlOut = `
                    <div class="flex items-center justify-between border-b border-slate-800 pb-2">
                        <span class="font-bold text-slate-200">🔎 Verificador de Posição de Data</span>
                        <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">${data.files.length} arquivo${data.files.length > 1 ? 's' : ''}</span>
                    </div>
                `;

                data.files.forEach(f => {
                    if (!f.valid) {
                        htmlOut += `
                            <div class="rounded-lg bg-rose-500/10 border border-rose-500/30 p-2.5 space-y-1">
                                <div class="font-bold text-rose-300">❌ ${esc(f.filename)}</div>
                                <div class="text-[11px] text-slate-300">${esc(f.error)}</div>
                            </div>
                        `;
                        return;
                    }

                    const hasAmb = f.dates && f.dates.some(d => d.ambiguous);
                    const boxCls = hasAmb
                        ? 'rounded-lg bg-amber-500/10 border border-amber-500/30 p-2.5 space-y-1.5'
                        : 'rounded-lg bg-slate-900/90 border border-slate-800 p-2.5 space-y-1.5';

                    let datesHtml = '';
                    if (f.dates && f.dates.length) {
                        datesHtml = f.dates.map(d => {
                            let row = `<strong class="text-emerald-400">${esc(d.br)}</strong> <span class="text-slate-200">(${esc(d.extenso)})</span>`;
                            if (d.ambiguous && d.swapped_br) {
                                const nextMode = (dateSelect.value === 'swap') ? 'dmy' : 'swap';
                                row += `
                                    <div class="mt-1 flex items-center justify-between flex-wrap gap-2">
                                        <span class="text-amber-300 text-[11px]">⚠️ Dia e mês ≤ 12 (evite confundir com <strong>${esc(d.swapped_br)}</strong> — ${esc(d.swapped_extenso)})</span>
                                        <button type="button" onclick="trocarModoDataImp('${nextMode}')" class="px-2 py-0.5 rounded bg-amber-500/20 hover:bg-amber-500/35 text-amber-200 border border-amber-500/40 text-[10px] font-semibold transition">
                                            🔄 Trocar para ${esc(d.swapped_br)} (${esc(d.swapped_extenso)})
                                        </button>
                                    </div>`;
                            }
                            return `<div class="text-[11px]">📅 Gravando como: ${row} <span class="text-slate-500">• ${d.count} reg.</span></div>`;
                        }).join('');
                    } else {
                        datesHtml = `<div class="text-amber-300 text-[11px]">⚠️ Nenhuma data válida identificada na coluna de data.</div>`;
                    }

                    const rawInfo = (f.sample_raw && f.sample_raw.length)
                        ? `<div class="text-[10px] text-slate-400">Valor no arquivo: <code class="text-slate-300">${esc(f.sample_raw.join(', '))}</code></div>`
                        : '';
                    const badge = f.auto_corrected
                        ? '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/30">🔄 Posição ajustada</span>'
                        : '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">✓ DD/MM OK</span>';

                    htmlOut += `
                        <div class="${boxCls}">
                            <div class="flex items-center justify-between gap-2 flex-wrap">
                                <strong class="text-slate-100">📄 ${esc(f.filename)} (${f.total_lines} linhas)</strong>
                                ${badge}
                            </div>
                            ${rawInfo}
                            ${datesHtml}
                            <div class="text-[10px] text-slate-400">${esc(f.reason)}</div>
                        </div>
                    `;
                });

                panel.innerHTML = htmlOut;
            } catch (e) {
                panel.innerHTML = `<div class="text-slate-400 text-[11px]">Verificação prévia indisponível; o verificador será executado automaticamente ao enviar.</div>`;
            }
        }

        function trocarModoDataImp(mode) {
            const sel = document.getElementById('imp-date-format');
            if (sel) {
                sel.value = mode;
                verificarDatasImportacao();
            }
        }

        async function enviarImportacaoPav(ev) {
            ev.preventDefault();
            if (!IMP_ARQUIVOS_SELECIONADOS.length) return;

            const btn = document.getElementById('btn-imp-enviar');
            const lbl = document.getElementById('btn-imp-label');
            const fb = document.getElementById('imp-feedback');
            const prevLabel = lbl.textContent;

            btn.disabled = true;
            lbl.textContent = 'Importando...';
            fb.classList.add('hidden');

            const fd = new FormData();
            fd.append('date_format', document.getElementById('imp-date-format').value || 'auto');
            fd.append('action', document.getElementById('imp-action').value || 'substituir_data');
            IMP_ARQUIVOS_SELECIONADOS.forEach(f => fd.append('file', f));

            try {
                const res = await fetch('/api/pavimento/importar', { method: 'POST', body: fd });
                if (res.status === 401) { window.location.href = '/login'; return; }
                const data = await res.json();
                if (!res.ok || !data.ok) {
                    fb.className = 'rounded-xl p-3.5 text-xs bg-rose-500/15 border border-rose-500/35 text-rose-200';
                    fb.innerHTML = `<strong>❌ Erro na importação:</strong> ${esc(data.mensagem || data.erro || 'Falha desconhecida')}`;
                    fb.classList.remove('hidden');
                } else {
                    const hasPartialErr = (data.erros || 0) > 0;
                    fb.className = hasPartialErr
                        ? 'rounded-xl p-3.5 text-xs bg-amber-500/15 border border-amber-500/35 text-amber-200'
                        : 'rounded-xl p-3.5 text-xs bg-emerald-500/15 border border-emerald-500/35 text-emerald-200';
                    fb.innerHTML = `<strong>${hasPartialErr ? '⚠️ Importação concluída com avisos:' : '✅ Importação concluída:'}</strong> ${esc(data.mensagem)}`;
                    fb.classList.remove('hidden');

                    IMP_ARQUIVOS_SELECIONADOS = [];
                    document.getElementById('imp-file-input').value = '';
                    document.getElementById('imp-file-info').innerHTML = '';
                    document.getElementById('imp-date-verifier').classList.add('hidden');
                    lbl.textContent = 'Carregar Base';
                    carregarHistoricoImportacoes();
                    carregarAnomalias();
                    return;
                }
            } catch (e) {
                fb.className = 'rounded-xl p-3.5 text-xs bg-rose-500/15 border border-rose-500/35 text-rose-200';
                fb.innerHTML = `<strong>❌ Falha de comunicação:</strong> ${esc(e.message)}`;
                fb.classList.remove('hidden');
            } finally {
                if (IMP_ARQUIVOS_SELECIONADOS.length) {
                    btn.disabled = false;
                    lbl.textContent = prevLabel;
                }
            }
        }

        async function carregarHistoricoImportacoes() {
            const tbody = document.getElementById('tbody-imp-historico');
            if (!tbody) return;
            try {
                const res = await fetch('/api/pavimento/importacoes');
                if (res.status === 401) { window.location.href = '/login'; return; }
                const data = await res.json();
                const lista = data.historico || [];
                if (!lista.length) {
                    tbody.innerHTML = '<tr><td colspan="7" class="py-5 text-center text-slate-500">Nenhuma importação manual registrada ainda.</td></tr>';
                    return;
                }
                tbody.innerHTML = lista.map(l => {
                    const st = l.status === 'sucesso'
                        ? '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">Sucesso</span>'
                        : `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-500/15 text-rose-300 border border-rose-500/30" title="${esc(l.mensagem || '')}">Erro</span>`;
                    const modo = l.acao === 'substituir_data' ? 'Substituir' : 'Append';
                    return `
                        <tr class="hover:bg-slate-800/40" title="${esc(l.mensagem || '')}">
                            <td class="py-2 px-2.5 font-mono text-slate-400 whitespace-nowrap">${esc(l.criado_em_fmt || '-')}</td>
                            <td class="py-2 px-2.5 text-slate-200 whitespace-nowrap">${esc(l.usuario_nome || 'Sistema')}</td>
                            <td class="py-2 px-2.5 max-w-[190px] truncate text-slate-200">${esc(l.nome_arquivo)}</td>
                            <td class="py-2 px-2.5 text-right font-mono font-bold text-white">${Number(l.total_linhas || 0).toLocaleString('pt-BR')}</td>
                            <td class="py-2 px-2.5 font-mono text-slate-300 whitespace-nowrap">${esc(l.data_referencia_fmt || '-')}</td>
                            <td class="py-2 px-2.5 text-slate-400 whitespace-nowrap">${modo}</td>
                            <td class="py-2 px-2.5 whitespace-nowrap">${st}</td>
                        </tr>`;
                }).join('');
            } catch (e) {
                tbody.innerHTML = `<tr><td colspan="7" class="py-5 text-center text-rose-400">Erro: ${esc(e.message)}</td></tr>`;
            }
        }

        function initImportDropzone() {
            const dz = document.getElementById('imp-dropzone');
            const inp = document.getElementById('imp-file-input');
            if (!dz || !inp) return;

            dz.addEventListener('click', () => inp.click());
            inp.addEventListener('change', () => {
                if (inp.files && inp.files.length) {
                    atualizarResumoArquivosImp(inp.files);
                    verificarDatasImportacao();
                }
            });

            ['dragenter', 'dragover'].forEach(evName => {
                dz.addEventListener(evName, e => {
                    e.preventDefault();
                    e.stopPropagation();
                    dz.classList.add('border-indigo-400', 'bg-indigo-950/30');
                });
            });
            ['dragleave', 'drop'].forEach(evName => {
                dz.addEventListener(evName, e => {
                    e.preventDefault();
                    e.stopPropagation();
                    dz.classList.remove('border-indigo-400', 'bg-indigo-950/30');
                });
            });
            dz.addEventListener('drop', e => {
                const files = e.dataTransfer && e.dataTransfer.files;
                if (files && files.length) {
                    atualizarResumoArquivosImp(files);
                    verificarDatasImportacao();
                }
            });
        }

        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                if (!document.getElementById('modal-print').classList.contains('hidden')) {
                    fecharModalPrint();
                } else if (!document.getElementById('modal-corrigir').classList.contains('hidden')) {
                    fecharModalCorrigir();
                } else if (!document.getElementById('modal-importar').classList.contains('hidden')) {
                    fecharModalImportar();
                }
            }
        });

        document.addEventListener('DOMContentLoaded', () => {
            initImportDropzone();
            aplicarAtalhoPeriodo('ontem');
        });
    </script>
</body>
</html>
"""


class DashboardHTTPHandler(BaseHTTPRequestHandler):

    def _set_headers(self, status=200, content_type="text/html; charset=utf-8", extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, max-age=0")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()

    def _send_redirect(self, location: str, extra_headers=None):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store, max-age=0")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()

    def _send_json(self, status: int, payload: dict, extra_headers=None):
        data_json = json.dumps(payload, cls=CustomJSONEncoder)
        self._set_headers(status, "application/json; charset=utf-8", extra_headers=extra_headers)
        self.wfile.write(data_json.encode("utf-8"))

    def _get_user(self):
        return WebAuthService.obter_usuario_sessao(self.headers)

    def _require_auth_api(self):
        user = self._get_user()
        if not user:
            self._send_json(401, {"erro": "Não autenticado. Faça login novamente."})
            return None
        return user

    def _require_admin_api(self):
        user = self._require_auth_api()
        if not user:
            return None
        if user.get("cargo") != "admin":
            self._send_json(403, {"erro": "Acesso restrito a administradores."})
            return None
        return user

    def _require_contrato_api(self, contrato_codigo: str):
        user = self._require_auth_api()
        if not user:
            return None
        if not WebAuthService.usuario_tem_contrato(user, contrato_codigo):
            nome_c = CONTRATOS_MAP.get(contrato_codigo, {}).get("nome", contrato_codigo)
            self._send_json(403, {"erro": f"Seu usuário não possui permissão para o contrato {nome_c}."})
            return None
        return user

    def _require_contrato_page(self, contrato_codigo: str, current_path: str):
        user = self._get_user()
        if not user:
            self._send_redirect(f"/login?next={urllib.parse.quote(current_path)}")
            return None
        if not WebAuthService.usuario_tem_contrato(user, contrato_codigo):
            self._set_headers(403, "text/html; charset=utf-8")
            self.wfile.write(render_html_sem_acesso(user, contrato_negado=contrato_codigo).encode("utf-8"))
            return None
        return user

    def _resolver_destino_pos_login(self, user: dict, next_url: str = "") -> str:
        if user.get("cargo") == "admin":
            return next_url if is_safe_next_url(next_url) else "/"
        if is_safe_next_url(next_url):
            rota_limpa = urllib.parse.urlparse(next_url).path
            for cfg in CONTRATOS_CONFIG:
                if rota_limpa == cfg["rota"] and WebAuthService.usuario_tem_contrato(user, cfg["codigo"]):
                    return next_url
        return WebAuthService.rota_inicial_usuario(user)

    def _read_body(self, max_bytes: int = MAX_UPLOAD_BYTES) -> bytes:
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except Exception:
            content_length = 0
        if content_length < 0 or content_length > max_bytes:
            raise ValueError(f"Tamanho do envio excede o limite permitido ({max_bytes // (1024 * 1024)} MB).")
        return self.rfile.read(content_length) if content_length > 0 else b""

    def do_OPTIONS(self):
        self._set_headers(204)

    def do_HEAD(self):
        self._set_headers(200)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/login":
            user = self._get_user()
            if user:
                dest = self._resolver_destino_pos_login(user)
                self._send_redirect(dest)
                return
            next_url = qs.get("next", [""])[0]
            self._set_headers(200, "text/html; charset=utf-8")
            self.wfile.write(render_html_login(next_url=next_url).encode("utf-8"))
            return

        if path == "/logout":
            self._send_redirect("/login", extra_headers=[("Set-Cookie", build_clear_session_cookie_header())])
            return

        if path == "/" or path == "/index.html":
            user = self._get_user()
            if not user:
                self._send_redirect("/login")
                return
            if user.get("cargo") == "analista":
                self._send_redirect(WebAuthService.rota_inicial_usuario(user))
                return
            self._set_headers(200, "text/html; charset=utf-8")
            self.wfile.write(render_html_dashboard(user).encode("utf-8"))
            return

        elif path == "/sem-acesso":
            user = self._get_user()
            if not user:
                self._send_redirect("/login")
                return
            self._set_headers(403, "text/html; charset=utf-8")
            self.wfile.write(render_html_sem_acesso(user).encode("utf-8"))
            return

        elif path == "/auditoria-pavimento":
            user = self._require_contrato_page("pavimento_comercial", "/auditoria-pavimento")
            if not user:
                return
            self._set_headers(200, "text/html; charset=utf-8")
            self.wfile.write(render_html_auditoria_pavimento(user).encode("utf-8"))
            return

        elif path in ("/auditoria-fiscalizacao", "/auditoria-hidrometro", "/auditoria-pavimento-operacional"):
            rota_para_contrato = {
                "/auditoria-fiscalizacao": "fiscalizacao",
                "/auditoria-hidrometro": "hidrometro",
                "/auditoria-pavimento-operacional": "pavimento_operacional",
            }
            contrato_cod = rota_para_contrato[path]
            user = self._require_contrato_page(contrato_cod, path)
            if not user:
                return
            self._set_headers(200, "text/html; charset=utf-8")
            self.wfile.write(render_html_auditoria_contrato(contrato_cod, user).encode("utf-8"))
            return

        elif path in (
            "/api/auditoria/fiscalizacao",
            "/api/auditoria/hidrometro",
            "/api/auditoria/pavimento-operacional",
        ):
            slug_map = {
                "/api/auditoria/fiscalizacao": "fiscalizacao",
                "/api/auditoria/hidrometro": "hidrometro",
                "/api/auditoria/pavimento-operacional": "pavimento_operacional",
            }
            contrato_cod = slug_map[path]
            user = self._require_contrato_api(contrato_cod)
            if not user:
                return
            try:
                di_raw = qs.get("data_inicio", [""])[0].strip()
                df_raw = qs.get("data_fim", [""])[0].strip()
                data_inicio = DataParser.parse_date(di_raw) if di_raw else None
                data_fim = DataParser.parse_date(df_raw) if df_raw else None
                agrupamento = (qs.get("agrupamento", ["dia"])[0] or "dia").strip().lower()
                equipe = qs.get("equipe", [""])[0].strip()
                status_filtro = qs.get("status", ["todos"])[0].strip().lower()
                busca = qs.get("busca", [""])[0]
                inc_vist_raw = qs.get("incluir_vistorias", [""])[0].strip().lower()
                incluir_vistorias = (
                    inc_vist_raw in ("1", "true", "yes")
                    if inc_vist_raw != ""
                    else None
                )
                try:
                    pagina = int(qs.get("pagina", ["1"])[0])
                except Exception:
                    pagina = 1
                try:
                    por_pagina = int(qs.get("por_pagina", ["50"])[0])
                except Exception:
                    por_pagina = 50

                dados = obter_auditoria_contrato(
                    contrato=contrato_cod,
                    data_inicio=data_inicio,
                    data_fim=data_fim,
                    agrupamento=agrupamento,
                    equipe=equipe,
                    status_filtro=status_filtro,
                    busca=busca,
                    pagina=pagina,
                    por_pagina=por_pagina,
                    incluir_vistorias=incluir_vistorias,
                )
                self._send_json(200, dados)
            except Exception as e:
                self._send_json(500, {"erro": str(e)})
            return

        elif path in (
            "/api/auditoria/fiscalizacao/csv",
            "/api/auditoria/hidrometro/csv",
            "/api/auditoria/pavimento-operacional/csv",
        ):
            slug_map = {
                "/api/auditoria/fiscalizacao/csv": "fiscalizacao",
                "/api/auditoria/hidrometro/csv": "hidrometro",
                "/api/auditoria/pavimento-operacional/csv": "pavimento_operacional",
            }
            contrato_cod = slug_map[path]
            user = self._require_contrato_api(contrato_cod)
            if not user:
                return
            try:
                di_raw = qs.get("data_inicio", [""])[0].strip()
                df_raw = qs.get("data_fim", [""])[0].strip()
                data_inicio = DataParser.parse_date(di_raw) if di_raw else None
                data_fim = DataParser.parse_date(df_raw) if df_raw else None
                agrupamento = (qs.get("agrupamento", ["dia"])[0] or "dia").strip().lower()
                equipe = qs.get("equipe", [""])[0].strip()
                status_filtro = qs.get("status", ["todos"])[0].strip().lower()
                busca = qs.get("busca", [""])[0]
                tipo_export = qs.get("tipo", ["os"])[0].strip().lower()
                inc_vist_raw = qs.get("incluir_vistorias", [""])[0].strip().lower()
                incluir_vistorias = (
                    inc_vist_raw in ("1", "true", "yes")
                    if inc_vist_raw != ""
                    else None
                )

                payload, fname = exportar_csv_auditoria_contrato(
                    contrato=contrato_cod,
                    tipo_export=tipo_export,
                    data_inicio=data_inicio,
                    data_fim=data_fim,
                    agrupamento=agrupamento,
                    equipe=equipe,
                    status_filtro=status_filtro,
                    busca=busca,
                    incluir_vistorias=incluir_vistorias,
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.end_headers()
                self.wfile.write(payload)
            except Exception as e:
                self._send_json(500, {"erro": str(e)})
            return

        elif path == "/api/me":
            user = self._require_auth_api()
            if not user:
                return
            self._send_json(200, {"usuario": user})
            return

        elif path == "/api/usuarios":
            user = self._require_admin_api()
            if not user:
                return
            try:
                self._send_json(200, {"usuarios": WebAuthService.listar_usuarios()})
            except Exception as e:
                self._send_json(500, {"erro": str(e)})
            return

        elif path == "/api/pavimento/importacoes":
            user = self._require_contrato_api("pavimento_comercial")
            if not user:
                return
            try:
                self._send_json(200, {"historico": listar_historico_importacoes(limite=25)})
            except Exception as e:
                self._send_json(500, {"erro": str(e)})
            return

        elif path == "/api/pavimento/importar/modelo":
            user = self._require_contrato_api("pavimento_comercial")
            if not user:
                return
            formato = (qs.get("formato", ["xlsx"])[0] or "xlsx").strip().lower()
            try:
                if formato == "csv":
                    payload = gerar_modelo_pavimento_csv()
                    ctype = "text/csv; charset=utf-8"
                    fname = "modelo_base_pavimento_comercial.csv"
                else:
                    payload = gerar_modelo_pavimento_xlsx()
                    ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    fname = "modelo_base_pavimento_comercial.xlsx"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.end_headers()
                self.wfile.write(payload)
            except Exception as e:
                self._send_json(500, {"erro": f"Erro ao gerar base modelo: {e}"})
            return

        elif path == "/api/pavimento/print":
            user = self._require_contrato_api("pavimento_comercial")
            if not user:
                return
            os_num = qs.get("os", [""])[0].strip()
            caminho = DatabaseService.caminho_print_pavimento(os_num)
            if caminho and caminho.is_file():
                try:
                    data_bytes = caminho.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(data_bytes)))
                    self.send_header("Cache-Control", "no-store, max-age=0")
                    self.end_headers()
                    self.wfile.write(data_bytes)
                except Exception as e:
                    self._set_headers(500, "text/plain; charset=utf-8")
                    self.wfile.write(f"Erro ao ler print: {e}".encode("utf-8"))
            else:
                self._set_headers(404, "text/plain; charset=utf-8")
                self.wfile.write(b"Print nao encontrado")

        elif path == "/api/pavimento/anomalias":
            user = self._require_contrato_api("pavimento_comercial")
            if not user:
                return
            try:
                todos = (qs.get("todos", ["0"])[0] == "1")
                di_raw = qs.get("data_inicio", [""])[0].strip()
                df_raw = qs.get("data_fim", [""])[0].strip()
                data_inicio = DataParser.parse_date(di_raw) if di_raw else (date(2000, 1, 1) if todos else None)
                data_fim = DataParser.parse_date(df_raw) if df_raw else None

                def _to_float(key, default):
                    try:
                        v = float(qs.get(key, [str(default)])[0].replace(",", "."))
                        return max(0.0, v)
                    except Exception:
                        return default

                limite_passeio = _to_float("limite_passeio", 0.0)
                limite_mureta = _to_float("limite_mureta", 0.0)
                incluir_zeradas = qs.get("incluir_zeradas", ["1"])[0] in ("1", "true", "yes")
                incluir_muito_baixas = qs.get("incluir_muito_baixas", ["0"])[0] in ("1", "true", "yes")
                incluir_revisadas = qs.get("incluir_revisadas", ["0"])[0] in ("1", "true", "yes")
                apenas_com_print = qs.get("apenas_com_print", ["0"])[0] in ("1", "true", "yes")
                apenas_concluidas = qs.get("apenas_concluidas", ["1"])[0] in ("1", "true", "yes")
                busca = qs.get("busca", [""])[0]

                dados = DatabaseService.obter_anomalias_pavimento(
                    data_inicio=data_inicio,
                    data_fim=data_fim,
                    limite_passeio=limite_passeio,
                    limite_mureta=limite_mureta,
                    incluir_zeradas=incluir_zeradas,
                    incluir_muito_baixas=incluir_muito_baixas,
                    incluir_revisadas=incluir_revisadas,
                    apenas_com_print=apenas_com_print,
                    apenas_concluidas=apenas_concluidas,
                    busca=busca,
                )
                self._send_json(200, dados)
            except Exception as e:
                self._send_json(500, {"erro": str(e)})

        elif path == "/api/status":
            user = self._require_admin_api()
            if not user:
                return
            try:
                resumo = DatabaseService.obter_resumo_dashboard()
                proximo = calcular_proximo_disparo()
                historico = resumo.get("historico", [])
                ultimo = historico[0] if historico else None

                payload = {
                    "is_running": IS_RUNNING,
                    "job_info": CURRENT_JOB_INFO,
                    "proximo_disparo": proximo,
                    "ultimo_disparo": ultimo,
                    "totais": resumo.get("totais", {}),
                    "banco_atual": resumo.get("banco_atual", {}),
                    "anomalias_pavimento_recentes": resumo.get("anomalias_pavimento_recentes", 0),
                    "historico": historico
                }
                self._send_json(200, payload)
            except Exception as e:
                self._send_json(500, {"erro": str(e)})

        elif path == "/api/logs":
            user = self._require_admin_api()
            if not user:
                return
            logs = ler_ultimos_logs(linhas=150)
            self._set_headers(200, "text/plain; charset=utf-8")
            self.wfile.write(logs.encode("utf-8"))

        else:
            self._set_headers(404, "text/plain; charset=utf-8")
            self.wfile.write(b"404 Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/login":
            try:
                body_bytes = self._read_body(max_bytes=64 * 1024)
                ctype = (self.headers.get("Content-Type") or "").lower()
                is_json = "application/json" in ctype
                if is_json:
                    data = json.loads(body_bytes.decode("utf-8") or "{}")
                    username = (data.get("username") or "").strip()
                    password = data.get("password") or ""
                    next_url = (data.get("next") or "").strip()
                else:
                    form = urllib.parse.parse_qs(body_bytes.decode("utf-8", errors="replace"))
                    username = (form.get("username", [""])[0] or "").strip()
                    password = form.get("password", [""])[0] or ""
                    next_url = (form.get("next", [""])[0] or "").strip()

                user, erro = WebAuthService.autenticar(username, password)
                if erro or not user:
                    if is_json:
                        self._send_json(401, {"sucesso": False, "erro": erro or "Credenciais inválidas."})
                    else:
                        self._set_headers(401, "text/html; charset=utf-8")
                        self.wfile.write(
                            render_html_login(error_msg=erro or "Credenciais inválidas.", username=username, next_url=next_url).encode("utf-8")
                        )
                    return

                token = create_session_token(user)
                cookie_hdr = ("Set-Cookie", build_session_cookie_header(token))
                dest = self._resolver_destino_pos_login(user, next_url)

                if is_json:
                    self._send_json(200, {"sucesso": True, "redirect": dest, "usuario": user}, extra_headers=[cookie_hdr])
                else:
                    self._send_redirect(dest, extra_headers=[cookie_hdr])
            except Exception as e:
                self._set_headers(500, "text/html; charset=utf-8")
                self.wfile.write(render_html_login(error_msg=f"Erro ao autenticar: {e}").encode("utf-8"))
            return

        if path == "/logout":
            self._send_redirect("/login", extra_headers=[("Set-Cookie", build_clear_session_cookie_header())])
            return

        if path == "/api/executar":
            user = self._require_admin_api()
            if not user:
                return
            try:
                body_bytes = self._read_body(max_bytes=64 * 1024)
                body = json.loads(body_bytes.decode("utf-8") or "{}")
            except Exception:
                body = {}

            data_alvo = body.get("data")
            modulo = body.get("modulo", "all")

            sucesso, msg = executar_rpa_background(data_alvo=data_alvo, modulo=modulo)
            status_code = 200 if sucesso else 400
            self._send_json(status_code, {"sucesso": sucesso, "mensagem": msg})

        elif path == "/api/usuarios":
            user = self._require_admin_api()
            if not user:
                return
            try:
                body = json.loads(self._read_body(max_bytes=64 * 1024).decode("utf-8") or "{}")
                res = WebAuthService.criar_usuario(
                    nome=body.get("nome", ""),
                    username=body.get("username", ""),
                    password=body.get("password", ""),
                    cargo=body.get("cargo", "analista"),
                    contratos=body.get("contratos"),
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"sucesso": False, "erro": str(ve)})
            except Exception as e:
                self._send_json(500, {"sucesso": False, "erro": str(e)})

        elif path == "/api/usuarios/contratos":
            user = self._require_admin_api()
            if not user:
                return
            try:
                body = json.loads(self._read_body(max_bytes=64 * 1024).decode("utf-8") or "{}")
                res = WebAuthService.alterar_contratos(
                    user_id=int(body.get("user_id")),
                    contratos=body.get("contratos", []),
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"sucesso": False, "erro": str(ve)})
            except Exception as e:
                self._send_json(500, {"sucesso": False, "erro": str(e)})

        elif path == "/api/usuarios/senha":
            user = self._require_admin_api()
            if not user:
                return
            try:
                body = json.loads(self._read_body(max_bytes=64 * 1024).decode("utf-8") or "{}")
                res = WebAuthService.alterar_senha(
                    user_id=int(body.get("user_id")),
                    nova_senha=body.get("nova_senha", ""),
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"sucesso": False, "erro": str(ve)})
            except Exception as e:
                self._send_json(500, {"sucesso": False, "erro": str(e)})

        elif path == "/api/usuarios/cargo":
            user = self._require_admin_api()
            if not user:
                return
            try:
                body = json.loads(self._read_body(max_bytes=64 * 1024).decode("utf-8") or "{}")
                res = WebAuthService.alterar_cargo(
                    user_id=int(body.get("user_id")),
                    novo_cargo=body.get("cargo", ""),
                    current_user_id=user["id"],
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"sucesso": False, "erro": str(ve)})
            except Exception as e:
                self._send_json(500, {"sucesso": False, "erro": str(e)})

        elif path == "/api/usuarios/toggle":
            user = self._require_admin_api()
            if not user:
                return
            try:
                body = json.loads(self._read_body(max_bytes=64 * 1024).decode("utf-8") or "{}")
                res = WebAuthService.alternar_ativo(
                    user_id=int(body.get("user_id")),
                    current_user_id=user["id"],
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"sucesso": False, "erro": str(ve)})
            except Exception as e:
                self._send_json(500, {"sucesso": False, "erro": str(e)})

        elif path == "/api/pavimento/importar/verificar-datas":
            user = self._require_contrato_api("pavimento_comercial")
            if not user:
                return
            try:
                body = self._read_body()
                fields, files = parse_multipart_form_data(self.headers.get("Content-Type", ""), body)
                if not files:
                    self._send_json(400, {"ok": False, "error": "Nenhum arquivo enviado."})
                    return
                date_format = (fields.get("date_format", ["auto"])[0] or "auto").strip()
                results = [
                    inspect_file_dates(content=content, filename=fname, date_format=date_format)
                    for _, fname, content in files
                ]
                self._send_json(200, {"ok": True, "date_format": date_format, "files": results})
            except ValueError as ve:
                self._send_json(400, {"ok": False, "error": str(ve)})
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})

        elif path == "/api/pavimento/importar":
            user = self._require_contrato_api("pavimento_comercial")
            if not user:
                return
            try:
                body = self._read_body()
                fields, files = parse_multipart_form_data(self.headers.get("Content-Type", ""), body)
                if not files:
                    self._send_json(400, {"ok": False, "erro": "Nenhum arquivo selecionado."})
                    return
                action = (fields.get("action", ["substituir_data"])[0] or "substituir_data").strip()
                date_format = (fields.get("date_format", ["auto"])[0] or "auto").strip()

                resultados = []
                sucessos = 0
                erros = 0
                total_linhas = 0
                total_substituidas = 0
                total_preservadas = 0
                datas_lote = []
                ajustes_data = 0
                mensagens_erro = []

                for _, fname, content in files:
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
                    if r0.get("success"):
                        self._send_json(200, {
                            "ok": True,
                            "sucessos": 1,
                            "erros": 0,
                            "total_linhas": total_linhas,
                            "total_substituidas": total_substituidas,
                            "total_preservadas": total_preservadas,
                            "datas": datas_lote,
                            "ajustes_data": ajustes_data,
                            "mensagem": r0.get("message"),
                            "resultados": resultados,
                        })
                    else:
                        self._send_json(400, {
                            "ok": False,
                            "sucessos": 0,
                            "erros": 1,
                            "mensagem": r0.get("message"),
                            "resultados": resultados,
                        })
                    return

                partes = []
                if sucessos > 0:
                    msg_ok = f"{sucessos}/{len(files)} arquivo(s) importado(s) ({total_linhas} linhas)"
                    if datas_lote:
                        msg_ok += f" | Datas: {', '.join(datas_lote)}"
                    if total_substituidas > 0:
                        msg_ok += f" | {total_substituidas} substituído(s)"
                    if total_preservadas > 0:
                        msg_ok += f" | {total_preservadas} validado(s) preservado(s)"
                    if ajustes_data > 0:
                        msg_ok += f" | 🔄 Data ajustada em {ajustes_data} arquivo(s)"
                    partes.append(msg_ok)
                if mensagens_erro:
                    partes.append("Falhas: " + " ; ".join(mensagens_erro))

                self._send_json(200 if sucessos > 0 else 400, {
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
                })
            except ValueError as ve:
                self._send_json(400, {"ok": False, "erro": str(ve)})
            except Exception as e:
                self._send_json(500, {"ok": False, "erro": str(e)})

        elif path == "/api/pavimento/revisao":
            user = self._require_contrato_api("pavimento_comercial")
            if not user:
                return
            try:
                body = json.loads(self._read_body(max_bytes=64 * 1024).decode("utf-8") or "{}")
                res = DatabaseService.salvar_revisao_pavimento(
                    ordem_servico=body.get("ordem_servico", ""),
                    status_revisao=body.get("status_revisao", ""),
                    metragem_corrigida=body.get("metragem_corrigida"),
                    observacao=body.get("observacao", ""),
                    registro_id=body.get("registro_id"),
                )
                self._send_json(200, res)
            except ValueError as ve:
                self._send_json(400, {"sucesso": False, "erro": str(ve)})
            except Exception as e:
                self._send_json(500, {"sucesso": False, "erro": str(e)})
        else:
            self._set_headers(404, "text/plain; charset=utf-8")
            self.wfile.write(b"404 Not Found")

    def log_message(self, format, *args):
        # Desativa logs HTTP excessivos no console para não poluir
        return


def main():
    port = int(os.getenv("PORT", "8090"))
    try:
        WebAuthService.garantir_tabela_usuarios()
    except Exception as e:
        print(f"[AUTH] Aviso ao inicializar tabela de usuários no boot: {e}")

    server_address = ("0.0.0.0", port)
    httpd = ThreadingHTTPServer(server_address, DashboardHTTPHandler)
    print(f"=== PAINEL WEB RPA BRK INICIADO NA PORTA {port} ===")
    print(f"Acesse: http://0.0.0.0:{port} ou http://localhost:{port}")

    # Inicia a thread do agendador automático em segundo plano
    scheduler_thread = threading.Thread(target=loop_scheduler_background, daemon=True)
    scheduler_thread.start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor finalizado.")
        httpd.server_close()


if __name__ == "__main__":
    main()
