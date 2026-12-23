import logging
import os
import re
import socket
import socketserver
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

import paramiko
import psycopg2

from src.config import (
    CLOUD_DB_HOST,
    CLOUD_DB_NAME,
    CLOUD_DB_PASSWORD,
    CLOUD_DB_PORT,
    CLOUD_DB_SCHEMA,
    CLOUD_DB_USER,
    CLOUD_SSH_HOST,
    CLOUD_SSH_KEY_PATH,
    CLOUD_SSH_PASSWORD,
    CLOUD_SSH_PORT,
    CLOUD_SSH_USER,
)
from src.database import get_db_connection

logger = logging.getLogger("CloudSync")

CLOUD_SYNC_TABLES: Sequence[str] = (
    "brk_fiscalizacao",
    "brk_fisca_secundaria",
    "brk_hidrometro",
    "brk_pav_comer",
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _ident(name: str) -> str:
    if not _IDENT_RE.match(name or ""):
        raise ValueError(f"Identificador SQL inválido: {name!r}")
    return f'"{name}"'


class _ForwardServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class _SSHTunnel:
    """Túnel SSH local em Python puro (Paramiko) para encaminhar tráfego ao PostgreSQL remoto."""

    def __init__(
        self,
        ssh_host: str,
        ssh_port: int,
        ssh_user: str,
        ssh_password: str,
        ssh_key_path: str,
        remote_host: str,
        remote_port: int,
    ):
        self.ssh_host = ssh_host
        self.ssh_port = int(ssh_port)
        self.ssh_user = ssh_user
        self.ssh_password = ssh_password
        self.ssh_key_path = ssh_key_path
        self.remote_host = remote_host
        self.remote_port = int(remote_port)

        self._client: Optional[paramiko.SSHClient] = None
        self._server: Optional[_ForwardServer] = None
        self._thread: Optional[threading.Thread] = None
        self.local_port: int = 0

    def __enter__(self) -> "_SSHTunnel":
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        connect_kwargs: Dict[str, Any] = {
            "hostname": self.ssh_host,
            "port": self.ssh_port,
            "username": self.ssh_user,
            "timeout": 15,
            "banner_timeout": 15,
            "auth_timeout": 15,
            "look_for_keys": False,
            "allow_agent": False,
        }
        if self.ssh_key_path and os.path.isfile(self.ssh_key_path):
            connect_kwargs["key_filename"] = self.ssh_key_path
            if self.ssh_password:
                connect_kwargs["password"] = self.ssh_password
        else:
            connect_kwargs["password"] = self.ssh_password

        client.connect(**connect_kwargs)
        transport = client.get_transport()
        if transport is None:
            client.close()
            raise RuntimeError("Não foi possível inicializar transporte SSH.")
        transport.set_keepalive(15)
        self._client = client

        remote_host = self.remote_host
        remote_port = self.remote_port

        class _ForwardHandler(socketserver.BaseRequestHandler):
            def handle(self):
                chan = None
                try:
                    chan = transport.open_channel(
                        "direct-tcpip",
                        (remote_host, remote_port),
                        self.request.getpeername(),
                        window_size=4 * 1024 * 1024,
                        max_packet_size=32768,
                    )
                except Exception as exc:
                    logger.warning(f"Falha ao abrir canal SSH para {remote_host}:{remote_port}: {exc}")
                    return

                if chan is None:
                    return

                sock = self.request
                stop_event = threading.Event()
                last_activity = [time.monotonic()]
                max_idle = 180.0

                try:
                    sock.settimeout(10.0)
                    chan.settimeout(10.0)

                    def _pump(src, dst, shutdown_dst_write):
                        try:
                            while not stop_event.is_set():
                                try:
                                    data = src.recv(16384)
                                except socket.timeout:
                                    if (
                                        stop_event.is_set()
                                        or not transport.is_active()
                                        or chan.closed
                                        or (time.monotonic() - last_activity[0]) > max_idle
                                    ):
                                        stop_event.set()
                                        break
                                    continue
                                if not data:
                                    try:
                                        shutdown_dst_write()
                                    except Exception:
                                        pass
                                    break
                                dst.sendall(data)
                                last_activity[0] = time.monotonic()
                        except Exception:
                            stop_event.set()

                    t_up = threading.Thread(
                        target=_pump,
                        args=(sock, chan, chan.shutdown_write),
                        daemon=True,
                    )
                    t_down = threading.Thread(
                        target=_pump,
                        args=(chan, sock, lambda: sock.shutdown(socket.SHUT_WR)),
                        daemon=True,
                    )
                    t_up.start()
                    t_down.start()
                    t_up.join()
                    t_down.join()
                except Exception:
                    stop_event.set()
                finally:
                    stop_event.set()
                    try:
                        chan.close()
                    except Exception:
                        pass
                    try:
                        sock.close()
                    except Exception:
                        pass

        server = _ForwardServer(("127.0.0.1", 0), _ForwardHandler)
        self._server = server
        self.local_port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self._thread = thread
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._server is not None:
            try:
                self._server.shutdown()
            except Exception:
                pass
            try:
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


class CloudSyncService:
    """Espelho completo transacional (Umbrel -> PostgreSQL Nuvem) via túnel SSH."""

    @staticmethod
    def is_configured() -> bool:
        has_ssh_auth = bool(CLOUD_SSH_PASSWORD or (CLOUD_SSH_KEY_PATH and os.path.isfile(CLOUD_SSH_KEY_PATH)))
        return all([
            bool(CLOUD_SSH_HOST),
            bool(CLOUD_SSH_USER),
            has_ssh_auth,
            bool(CLOUD_DB_NAME),
            bool(CLOUD_DB_USER),
            bool(CLOUD_DB_PASSWORD),
        ])

    @staticmethod
    def _obter_colunas_gravaveis(cur, schema: str, table: str) -> List[str]:
        cur.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = %s
              AND table_name = %s
              AND is_generated = 'NEVER'
            ORDER BY ordinal_position;
            """,
            (schema, table),
        )
        return [row[0] for row in cur.fetchall()]

    @classmethod
    def sincronizar_tudo(
        cls,
        tabelas: Optional[Sequence[str]] = None,
        max_tentativas: int = 2,
    ) -> Dict[str, Any]:
        inicio = time.time()
        alvo_tabelas = tuple(tabelas or CLOUD_SYNC_TABLES)

        if not cls.is_configured():
            msg = "Sync Nuvem não configurado no .env."
            logger.warning(msg)
            return {
                "sucesso": False,
                "duracao_segundos": 0.0,
                "total_linhas": 0,
                "tabelas": {},
                "mensagem": msg,
            }

        tentativas = max(1, int(max_tentativas))
        ultimo_res: Dict[str, Any] = {}
        for tentativa in range(1, tentativas + 1):
            if tentativa > 1:
                logger.info(f"[SYNC-NUVEM] Tentativa {tentativa}/{tentativas} em 5s...")
                time.sleep(5)
            res = cls._executar_sincronizacao(alvo_tabelas=alvo_tabelas, inicio=inicio)
            if res.get("sucesso"):
                return res
            ultimo_res = res
        return ultimo_res

    @classmethod
    def _executar_sincronizacao(
        cls,
        alvo_tabelas: Sequence[str],
        inicio: float,
    ) -> Dict[str, Any]:
        schema_dst = CLOUD_DB_SCHEMA or "brk"
        schema_dst_q = _ident(schema_dst)
        detalhes: Dict[str, Dict[str, Any]] = {}
        total_linhas = 0

        logger.info(
            f"[SYNC-NUVEM] Iniciando espelho completo de {len(alvo_tabelas)} tabela(s) "
            f"-> {CLOUD_DB_NAME}.{schema_dst} via SSH {CLOUD_SSH_HOST}:{CLOUD_SSH_PORT}"
        )

        dst_conn = None
        try:
            with _SSHTunnel(
                ssh_host=CLOUD_SSH_HOST,
                ssh_port=CLOUD_SSH_PORT,
                ssh_user=CLOUD_SSH_USER,
                ssh_password=CLOUD_SSH_PASSWORD,
                ssh_key_path=CLOUD_SSH_KEY_PATH,
                remote_host=CLOUD_DB_HOST,
                remote_port=CLOUD_DB_PORT,
            ) as tunnel:
                dst_conn = psycopg2.connect(
                    host="127.0.0.1",
                    port=tunnel.local_port,
                    dbname=CLOUD_DB_NAME,
                    user=CLOUD_DB_USER,
                    password=CLOUD_DB_PASSWORD,
                    connect_timeout=15,
                    keepalives=1,
                    keepalives_idle=15,
                    keepalives_interval=5,
                    keepalives_count=3,
                    options="-c client_encoding=UTF8 -c lock_timeout=30000 -c statement_timeout=180000 -c idle_in_transaction_session_timeout=60000",
                )

                with get_db_connection() as src_conn:
                    for tabela in alvo_tabelas:
                        t_ini = time.time()
                        tabela_q = _ident(tabela)
                        fq_src = f'"public".{tabela_q}'
                        fq_dst = f"{schema_dst_q}.{tabela_q}"

                        with src_conn.cursor() as src_cur, dst_conn.cursor() as dst_cur:
                            cols_src = cls._obter_colunas_gravaveis(src_cur, "public", tabela)
                            cols_dst = cls._obter_colunas_gravaveis(dst_cur, schema_dst, tabela)

                        if not cols_src:
                            raise RuntimeError(f"Tabela de origem {fq_src} não encontrada ou sem colunas graváveis.")
                        if not cols_dst:
                            raise RuntimeError(f"Tabela de destino {fq_dst} não encontrada ou sem colunas graváveis.")

                        src_set = set(cols_src)
                        colunas = [c for c in cols_dst if c in src_set]
                        if not colunas:
                            raise RuntimeError(f"Nenhuma coluna compatível em comum para {tabela}.")

                        cols_sql = ", ".join(_ident(c) for c in colunas)

                        with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024, mode="w+b") as buf:
                            with src_conn.cursor() as src_cur:
                                src_cur.execute(f"SELECT COUNT(*) FROM {fq_src};")
                                linhas_origem = int(src_cur.fetchone()[0] or 0)
                                src_cur.copy_expert(
                                    f"COPY (SELECT {cols_sql} FROM {fq_src}) TO STDOUT WITH (FORMAT csv)",
                                    buf,
                                    size=16384,
                                )
                            src_conn.commit()
                            tamanho_bytes = buf.tell()
                            buf.seek(0)

                            # Transação atômica no destino: se falhar ou divergir contagem, faz rollback
                            with dst_conn:
                                with dst_conn.cursor() as dst_cur:
                                    dst_cur.execute(f"TRUNCATE TABLE {fq_dst};")
                                    dst_cur.copy_expert(
                                        f"COPY {fq_dst} ({cols_sql}) FROM STDIN WITH (FORMAT csv)",
                                        buf,
                                        size=16384,
                                    )
                                    if "id" in colunas:
                                        dst_cur.execute("SELECT pg_get_serial_sequence(%s, 'id');", (fq_dst,))
                                        seq_row = dst_cur.fetchone()
                                        if seq_row and seq_row[0]:
                                            dst_cur.execute(
                                                f"""
                                                SELECT setval(
                                                    %s,
                                                    COALESCE((SELECT MAX(id) FROM {fq_dst}), 1),
                                                    (SELECT MAX(id) IS NOT NULL FROM {fq_dst})
                                                );
                                                """,
                                                (seq_row[0],),
                                            )
                                    dst_cur.execute(f"SELECT COUNT(*) FROM {fq_dst};")
                                    linhas_destino = int(dst_cur.fetchone()[0] or 0)
                                    if linhas_destino != linhas_origem:
                                        raise RuntimeError(
                                            f"Paridade divergente em {fq_dst}: "
                                            f"origem={linhas_origem} vs destino={linhas_destino}"
                                        )

                        # ANALYZE best-effort após commit
                        try:
                            with dst_conn.cursor() as dst_cur:
                                dst_cur.execute(f"ANALYZE {fq_dst};")
                            dst_conn.commit()
                        except Exception as an_err:
                            try:
                                dst_conn.rollback()
                            except Exception:
                                pass
                            logger.warning(f"[SYNC-NUVEM] Aviso no ANALYZE de {fq_dst}: {an_err}")

                        dur_t = round(time.time() - t_ini, 2)
                        total_linhas += linhas_destino
                        detalhes[tabela] = {
                            "sucesso": True,
                            "linhas_origem": linhas_origem,
                            "linhas_destino": linhas_destino,
                            "colunas": len(colunas),
                            "bytes_csv": tamanho_bytes,
                            "duracao_segundos": dur_t,
                        }
                        logger.info(
                            f"[SYNC-NUVEM] {fq_dst}: {linhas_destino} linha(s) sincronizada(s) "
                            f"({len(colunas)} colunas, {tamanho_bytes / 1024:.1f} kB) em {dur_t}s."
                        )

            dur_total = round(time.time() - inicio, 2)
            resumo_tabs = ", ".join(f"{t}={d['linhas_destino']}" for t, d in detalhes.items())
            msg = f"Sync Nuvem OK: {total_linhas} linhas em {dur_total}s ({resumo_tabs})."
            logger.info(f"[SYNC-NUVEM] {msg}")
            return {
                "sucesso": True,
                "duracao_segundos": dur_total,
                "total_linhas": total_linhas,
                "tabelas": detalhes,
                "mensagem": msg,
            }
        except Exception as exc:
            dur_total = round(time.time() - inicio, 2)
            msg = f"Erro no Sync Nuvem após {dur_total}s: {exc}"
            logger.error(f"[SYNC-NUVEM] {msg}", exc_info=True)
            return {
                "sucesso": False,
                "duracao_segundos": dur_total,
                "total_linhas": total_linhas,
                "tabelas": detalhes,
                "mensagem": msg,
            }
        finally:
            if dst_conn is not None:
                try:
                    dst_conn.close()
                except Exception:
                    pass
