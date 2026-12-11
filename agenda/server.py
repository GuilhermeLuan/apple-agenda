"""Servidor HTTP: Host, Origin, limites, envelope e encerramento limpo."""

from __future__ import annotations

import json
import logging
import re
import signal
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from agenda import envelope
from agenda.config import Settings, load_settings
from agenda.errors import (
    ERRO_INTERNO,
    METODO_NAO_PERMITIDO,
    ORIGEM_PROIBIDA,
    REQUISICAO_INVALIDA,
    ROTA_NAO_ENCONTRADA,
    AppError,
    ConfigError,
    HostInvalido,
    MetodoNaoPermitido,
    NotFound,
    OrigemProibida,
    PayloadExcedido,
    ValidationError,
    mensagem,
)
from agenda.handlers import events
from agenda.handlers.health import health
from agenda.router import RequestContext, Router
from agenda.storage.db import SchemaError, connect, init_db

log = logging.getLogger("agenda.server")
log.addHandler(logging.NullHandler())

MAX_CORPO = 64 * 1024
MAX_DESCARTE = 128 * 1024
ESPERA_ENCERRAMENTO = 10.0
_RID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_HOST_LOCAL = {"127.0.0.1", "localhost"}


class AgendaHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer com contagem de requisições ativas para o shutdown."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, endereco: tuple[str, int], settings: Settings, router: Router) -> None:
        super().__init__(endereco, AgendaHandler)
        self.settings = settings
        self.router = router
        self._lock = threading.Lock()
        self._ativas = 0
        self._vazio = threading.Condition(self._lock)

    def entrar(self) -> None:
        with self._lock:
            self._ativas += 1

    def sair(self) -> None:
        with self._lock:
            self._ativas -= 1
            if self._ativas <= 0:
                self._vazio.notify_all()

    def esperar_ocioso(self, timeout: float = ESPERA_ENCERRAMENTO) -> bool:
        limite = threading.TIMEOUT_MAX if timeout is None else timeout
        with self._vazio:
            return self._vazio.wait_for(lambda: self._ativas <= 0, timeout=limite)

    @property
    def ativas(self) -> int:
        with self._lock:
            return self._ativas


class AgendaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "agenda"
    sys_version = ""
    timeout = 10  # segundos: limita leitura lenta e o encerramento
    server: AgendaHTTPServer

    # --- métodos HTTP ---------------------------------------------------
    def do_GET(self) -> None:
        self._tratar("GET")

    def do_HEAD(self) -> None:
        self._tratar("HEAD")

    def do_POST(self) -> None:
        self._tratar("POST")

    def do_PUT(self) -> None:
        self._tratar("PUT")

    def do_PATCH(self) -> None:
        self._tratar("PATCH")

    def do_DELETE(self) -> None:
        self._tratar("DELETE")

    def do_OPTIONS(self) -> None:
        self._tratar("OPTIONS")

    def do_TRACE(self) -> None:
        self._tratar("TRACE")

    def do_CONNECT(self) -> None:
        self._tratar("CONNECT")

    def version_string(self) -> str:
        """Sem versão do Python nem da lib no cabeçalho Server."""
        return self.server_version

    def log_message(self, fmt: str, *args: Any) -> None:
        # Nunca vai para stderr; sem corpo de requisição e sem config.
        log.debug("%s %s", self.address_string(), fmt % args)

    # --- fluxo ----------------------------------------------------------
    def _tratar(self, metodo: str) -> None:
        request_id = self._request_id()
        self.server.entrar()
        try:
            status, payload = self._processar(metodo, request_id)
        except AppError as exc:
            status, payload = exc.status, envelope.fail(
                exc.code,
                exc.message,
                request_id,
                exc.details,
            )
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return
        except Exception:
            log.exception("erro interno request_id=%s", request_id)
            status, payload = 500, envelope.fail(
                ERRO_INTERNO,
                mensagem(ERRO_INTERNO),
                request_id,
            )
        else:
            payload = envelope.ok(payload, request_id)
        finally:
            self.server.sair()
        try:
            self._enviar_json(status, payload, request_id)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _processar(self, metodo: str, request_id: str) -> tuple[int, Any]:
        self._validar_host()
        if "Origin" in self.headers:
            raise OrigemProibida()

        alvo = urlsplit(self.path)
        if alvo.scheme or alvo.netloc:
            raise _rota_inexistente()
        caminho = alvo.path or "/"
        if _tem_parent(caminho):
            raise _rota_inexistente()

        corpo = self._ler_corpo()

        achado = self.server.router.match(metodo, caminho)
        if achado is None:
            if self.server.router.has_path(caminho):
                raise MetodoNaoPermitido()
            raise _rota_inexistente()
        rota, params = achado

        ctx = RequestContext(
            method=metodo,
            path=caminho,
            query=parse_qs(alvo.query, keep_blank_values=True),
            headers={chave.lower(): valor for chave, valor in self.headers.items()},
            body=corpo,
            request_id=request_id,
            token=None,
            settings=self.server.settings,
        )
        status, payload = rota.handler(ctx, params)
        return int(status), payload

    def _validar_host(self) -> None:
        porta = self.server.server_address[1]
        permitidos = {f"{nome}:{porta}" for nome in _HOST_LOCAL}
        recebido = (self.headers.get("Host") or "").strip().lower()
        if recebido not in permitidos:
            raise HostInvalido()

    def _ler_corpo(self) -> bytes:
        if "Transfer-Encoding" in self.headers:
            raise ValidationError(
                REQUISICAO_INVALIDA,
                message="Transfer-Encoding não é aceito; envie Content-Length.",
            )
        bruto = self.headers.get("Content-Length")
        if bruto is None:
            return b""
        if not bruto.isdigit():
            raise ValidationError(REQUISICAO_INVALIDA)
        tamanho = int(bruto)
        if tamanho > MAX_CORPO:
            self._descartar(min(tamanho, MAX_DESCARTE))
            raise PayloadExcedido()
        partes: list[bytes] = []
        restante = tamanho
        while restante > 0:
            pedaco = self.rfile.read(restante)
            if not pedaco:
                raise ValidationError(REQUISICAO_INVALIDA)
            partes.append(pedaco)
            restante -= len(pedaco)
        return b"".join(partes)

    def _descartar(self, tamanho: int) -> None:
        restante = tamanho
        while restante > 0:
            try:
                pedaco = self.rfile.read(min(restante, 8192))
            except OSError:
                return
            if not pedaco:
                return
            restante -= len(pedaco)

    def _request_id(self) -> str:
        recebido = self.headers.get("X-Request-Id")
        if recebido and _RID.match(recebido.strip()):
            return recebido.strip()
        return envelope.new_request_id()

    def _enviar_json(self, status: int, payload: dict, request_id: str) -> None:
        try:
            corpo = _serializar(payload)
        except (TypeError, ValueError):
            # Payload com datetime/Path não pode derrubar a conexão sem envelope.
            log.exception("falha ao serializar a resposta request_id=%s", request_id)
            status = 500
            payload = envelope.fail(ERRO_INTERNO, mensagem(ERRO_INTERNO), request_id)
            corpo = _serializar(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self.send_header("X-Request-Id", request_id)
        if status >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        if self.command != "HEAD" and corpo:
            self.wfile.write(corpo)


def _serializar(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _rota_inexistente() -> AppError:
    return NotFound(ROTA_NAO_ENCONTRADA)


def _tem_parent(caminho: str) -> bool:
    return any(segmento in {".", ".."} for segmento in caminho.split("/"))


def build_router(settings: Settings) -> Router:
    router = Router()
    # Aberto de propósito: o healthcheck do container não tem token (decisão do Líder).
    router.add("GET", "/v1/health", health, scopes=())
    events.registrar(router)
    return router


def create_server(settings: Settings, router: Router) -> AgendaHTTPServer:
    return AgendaHTTPServer((settings.host, settings.port), settings, router)


def configurar_log(settings: Settings) -> None:
    """Log em arquivo rotativo; nunca registra config, senha ou corpo."""
    from logging.handlers import RotatingFileHandler

    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    destino = settings.logs_dir / "app.log"
    formato = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    manipulador = RotatingFileHandler(
        destino,
        maxBytes=10_000_000,  # 10 MB x 5, como docs/03-arquitetura.md §6
        backupCount=5,
        encoding="utf-8",
    )
    manipulador.setFormatter(formato)
    # stdout/stderr: `docker compose logs` precisa mostrar o mesmo log.
    console = logging.StreamHandler()
    console.setFormatter(formato)
    raiz = logging.getLogger("agenda")
    raiz.handlers.clear()
    raiz.addHandler(manipulador)
    raiz.addHandler(console)
    raiz.setLevel(settings.log_level.upper())
    raiz.propagate = False


def _instalar_sinais(servidor: AgendaHTTPServer) -> None:
    def parar(sinal: int, _quadro: Any) -> None:
        log.info("sinal %s recebido; parando de aceitar", sinal)
        threading.Thread(target=servidor.shutdown, daemon=True).start()

    for sinal in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sinal, parar)
        except (ValueError, OSError):  # fora da thread principal (testes)
            pass


INTERVALO_PURGA = 24 * 60 * 60


def _purgar_uma_vez(settings: Settings) -> None:
    """Uma passada de retenção, em conexão própria e isolada.

    Falha aqui não derruba o serviço: banco travado no meio de uma escrita não
    é motivo para parar de servir a agenda. Fica registrado no log e tenta de
    novo no próximo ciclo.
    """
    from agenda.storage.purge import purgar

    try:
        conexao = connect(settings.db_path)
    except sqlite3.Error as exc:
        log.warning("purga não rodou: banco indisponível (%s)", exc)
        return
    try:
        resultado = purgar(conexao)
    except sqlite3.Error as exc:
        log.warning("purga falhou: %s", exc)
        return
    finally:
        conexao.close()
    apagados = sum(resultado.por_categoria.values())
    if apagados or resultado.idempotencia:
        log.info(
            "purga: %s linhas de auditoria, %s de idempotência",
            apagados,
            resultado.idempotencia,
        )


def _agendar_purga(settings: Settings) -> threading.Event:
    """Roda a purga no boot e a cada 24h. Devolve o evento que a interrompe."""
    parar = threading.Event()

    def ciclo() -> None:
        _purgar_uma_vez(settings)
        while not parar.wait(INTERVALO_PURGA):
            _purgar_uma_vez(settings)

    threading.Thread(target=ciclo, name="purga", daemon=True).start()
    return parar


def _preparar_banco(settings: Settings) -> None:
    """Abre (ou cria), migra e fecha o SQLite antes de aceitar requisição."""
    conexao = connect(settings.db_path)
    try:
        versao = init_db(conexao)
    finally:
        conexao.close()
    log.info("banco pronto na versao %s", versao)


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        logging.getLogger("agenda").error("configuração inválida: %s", exc)
        return 2

    configurar_log(settings)
    try:
        _preparar_banco(settings)
    except (SchemaError, sqlite3.Error) as exc:
        log.error("banco recusado no boot: %s", exc)
        return 2

    try:
        servidor = create_server(settings, build_router(settings))
    except OSError as exc:
        log.error("não foi possível abrir o socket: %s", exc)
        return 1

    _instalar_sinais(servidor)
    parar_purga = _agendar_purga(settings)
    log.info("agenda ouvindo em %s:%s", settings.host, servidor.server_address[1])
    try:
        servidor.serve_forever(poll_interval=0.2)
    finally:
        parar_purga.set()
        if not servidor.esperar_ocioso(ESPERA_ENCERRAMENTO):
            log.warning("requisições ativas após %.0fs; encerrando mesmo assim", ESPERA_ENCERRAMENTO)
        servidor.server_close()
        log.info("servidor encerrado")
    return 0
