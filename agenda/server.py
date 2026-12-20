"""Servidor HTTP: Host, Origin, auth, escopo, limites, envelope e shutdown."""

from __future__ import annotations

import dataclasses
import json
import logging
import signal
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from agenda import envelope, metrics, tokens
from agenda.aliases import rota_autorizada
from agenda.config import Settings, load_settings
from agenda.errors import (
    BANCO_INDISPONIVEL,
    ERRO_INTERNO,
    METODO_NAO_PERMITIDO,
    ORIGEM_PROIBIDA,
    REQUISICAO_INVALIDA,
    RESULTADO_MUITO_GRANDE,
    ROTA_NAO_ENCONTRADA,
    TOKEN_AUSENTE,
    TOKEN_INVALIDO,
    TIPO_CONTEUDO_INVALIDO,
    AppError,
    CabecalhosExcedidos,
    ConfigError,
    HostInvalido,
    MetodoNaoPermitido,
    NotFound,
    OrigemProibida,
    PayloadExcedido,
    RateLimited,
    TipoConteudoInvalido,
    Unauthorized,
    ValidationError,
    mensagem,
)
from agenda.handlers import audit as audit_handler
from agenda.handlers import calendars as calendars_handler
from agenda.handlers import events as events_handler
from agenda.handlers import health as health_handler
from agenda.handlers import reminders as reminders_handler
from agenda.handlers.health import health, verificar_saude
from agenda.log_redaction import RedactionFormatter, registrar_segredo
from agenda.ratelimit import LIMITES, RateLimiter
from agenda.router import RequestContext, Router
from agenda.services import registrar_falha_auth, registrar_leitura
from agenda.storage.db import SchemaError, connect, init_db
from agenda.storage.repo import AuditRepo, IdempotencyRepo, agora_utc

log = logging.getLogger("agenda.server")
log.addHandler(logging.NullHandler())

MAX_CORPO = 64 * 1024
MAX_DESCARTE = 128 * 1024
MAX_CABECALHOS = 50
MAX_BYTES_CABECALHOS = 8 * 1024
MAX_URL = 2 * 1024
MAX_RESPOSTA = 1024 * 1024
ESPERA_ENCERRAMENTO = 10.0
INTERVALO_SAUDE = 5 * 60
_HOST_LOCAL = {"127.0.0.1", "localhost"}
_DETALHES_PERMITIDOS = {
    "PARAMETROS_OBRIGATORIOS",
    "JANELA_EXCEDIDA",
    "CONFIRMACAO_OBRIGATORIA",
    "VALIDACAO_FALHOU",
    "EVENTO_NAO_ENCONTRADO",
    "LEMBRETE_NAO_ENCONTRADO",
    "CALENDARIO_NAO_ENCONTRADO",
    "EDICAO_BLOQUEADA",
    "RRULE_NAO_SUPORTADA",
    "RECORRENCIA_NAO_SUPORTADA",
    "PRECONDICAO_FALHOU",
    "CONFIRMACAO_PENDENTE",
}


class AgendaHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer com contagem de requisições ativas para o shutdown."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, endereco: tuple[str, int], settings: Settings, router: Router) -> None:
        super().__init__(endereco, AgendaHandler)
        self.settings = settings
        self.router = router
        self.limiter = RateLimiter()
        self._lock = threading.Lock()
        self._ativas = 0
        self._vazio = threading.Condition(self._lock)
        self._ultimo_uso: dict[str, float] = {}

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
    timeout = 10
    server: AgendaHTTPServer

    def do_GET(self) -> None:
        self._tratar("GET")

    def do_POST(self) -> None:
        self._tratar("POST")

    def do_HEAD(self) -> None:
        self._tratar("HEAD")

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

    def __getattr__(self, nome: str):
        if nome.startswith("do_"):
            def desconhecido() -> None:
                self._tratar(nome[3:])
            return desconhecido
        raise AttributeError(nome)

    def version_string(self) -> str:
        return self.server_version

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s %s", self.address_string(), fmt % args)

    # --- fluxo ----------------------------------------------------------
    def _tratar(self, metodo: str) -> None:
        request_id = self._request_id()
        self._ctx_atual: RequestContext | None = None
        self.server.entrar()
        headers_resposta: dict[str, str] = {}
        try:
            status, payload, meta, headers_resposta = self._processar(metodo, request_id)
            payload = envelope.ok(payload, request_id, meta)
        except AppError as exc:
            metrics.incrementar(exc.code)
            ctx = getattr(self, "_ctx_atual", None)
            headers_resposta = {}
            if ctx is not None:
                headers_resposta.update(ctx.response_headers)
            headers_resposta.update(getattr(exc, "headers", {}) or {})
            status = exc.status
            detalhes = exc.details if exc.code in _DETALHES_PERMITIDOS else None
            if exc.code == "CONFIRMACAO_PENDENTE" and isinstance(detalhes, dict):
                detalhes = {"id": detalhes.get("id"), "uid": detalhes.get("uid")}
            payload = envelope.fail(exc.code, exc.message, request_id, detalhes)
            if ctx is not None and ctx.method == "GET" and ctx.path != "/v1/health":
                self._auditar_leitura(ctx, status=status, resultado="failed", detalhe=exc.code)
        except sqlite3.Error:
            metrics.incrementar(BANCO_INDISPONIVEL)
            log.exception("banco indisponível request_id=%s", request_id)
            status = 503
            payload = envelope.fail(BANCO_INDISPONIVEL, mensagem(BANCO_INDISPONIVEL), request_id)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            self.server.sair()
            return
        except Exception:
            metrics.incrementar(ERRO_INTERNO)
            log.exception("erro interno request_id=%s", request_id)
            status = 500
            payload = envelope.fail(ERRO_INTERNO, mensagem(ERRO_INTERNO), request_id)
        else:
            pass
        finally:
            self.server.sair()
        try:
            self._enviar_json(status, payload, request_id, headers_resposta)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _processar(
        self, metodo: str, request_id: str
    ) -> tuple[int, Any, dict | None, dict[str, str]]:
        self._validar_host()
        if "Origin" in self.headers:
            raise OrigemProibida()
        if len(self.path) > MAX_URL:
            raise AppError(REQUISICAO_INVALIDA)
        self._validar_cabecalhos()

        alvo = urlsplit(self.path)
        if alvo.scheme or alvo.netloc:
            raise _rota_inexistente()
        caminho = alvo.path or "/"
        if _tem_parent(caminho):
            raise _rota_inexistente()

        corpo = self._ler_corpo(metodo)
        if metodo not in ("GET", "POST", "PATCH", "DELETE"):
            erro = MetodoNaoPermitido()
            erros = self.server.router.metodos(caminho)
            if erros:
                erro.headers["Allow"] = ", ".join(erros)
            raise erro

        headers = {chave.lower(): valor for chave, valor in self.headers.items()}
        achado = self.server.router.match(metodo, caminho)
        if achado is None:
            if self.server.router.has_path(caminho):
                erro = MetodoNaoPermitido()
                permitidos = self.server.router.metodos(caminho)
                if permitidos:
                    erro.headers["Allow"] = ", ".join(permitidos)
                raise erro
            raise _rota_inexistente()
        rota, params = achado

        if metodo in ("POST", "PATCH", "DELETE") and (
            metodo == "POST" or corpo or "content-type" in headers
        ):
            tipo = headers.get("content-type", "")
            if tipo.split(";", 1)[0].strip().lower() != "application/json":
                raise TipoConteudoInvalido()

        ctx = RequestContext(
            method=metodo,
            path=caminho,
            query=parse_qs(alvo.query, keep_blank_values=True),
            headers=headers,
            body=corpo,
            request_id=request_id,
            token=None,
            settings=self.server.settings,
            limiter=self.server.limiter,
        )
        self._ctx_atual = ctx
        ctx = self._autenticar(ctx, request_id)
        self._ctx_atual = ctx

        if not rota_autorizada(ctx.token, rota.scopes):
            from agenda.errors import ESCOPO_INSUFICIENTE, Forbidden

            raise Forbidden(ESCOPO_INSUFICIENTE)

        self._aplicar_rate_limit(ctx, caminho, metodo)

        status, payload = rota.handler(ctx, params)
        meta = ctx.response_meta
        extra_headers = dict(ctx.response_headers)
        if metodo == "GET" and caminho != "/v1/health":
            self._auditar_leitura(ctx, status=int(status), resultado="success")
        return int(status), payload, meta, extra_headers

    def _validar_host(self) -> None:
        porta = self.server.server_address[1]
        permitidos = {f"{nome}:{porta}" for nome in _HOST_LOCAL}
        recebido = (self.headers.get("Host") or "").strip().lower()
        if recebido not in permitidos:
            raise HostInvalido()

    def _validar_cabecalhos(self) -> None:
        itens = list(self.headers.items())
        if len(itens) > MAX_CABECALHOS:
            raise CabecalhosExcedidos()
        total = sum(len(k) + len(v) + 4 for k, v in itens)
        if total > MAX_BYTES_CABECALHOS:
            raise CabecalhosExcedidos()

    def _autenticar(self, ctx: RequestContext, request_id: str) -> RequestContext:
        cabecalho = ctx.headers.get("authorization")
        if not cabecalho:
            self._falha_auth(request_id, TOKEN_AUSENTE)
            raise Unauthorized(TOKEN_AUSENTE)
        if not cabecalho.startswith("Bearer "):
            self._falha_auth(request_id, TOKEN_INVALIDO)
            raise Unauthorized(TOKEN_INVALIDO)
        valor = cabecalho[len("Bearer "):]
        if not valor or " " in valor:
            self._falha_auth(request_id, TOKEN_INVALIDO)
            raise Unauthorized(TOKEN_INVALIDO)
        conn = connect(ctx.settings.db_path)
        try:
            info = tokens.verificar(conn, valor)
            if info is None:
                self._falha_auth(request_id, TOKEN_INVALIDO)
                raise Unauthorized(TOKEN_INVALIDO)
            self._marcar_uso(conn, info.token_id)
        finally:
            conn.close()
        return dataclasses.replace(ctx, token=info)

    def _marcar_uso(self, conn: sqlite3.Connection, token_id: str) -> None:
        agora = time.monotonic()
        with self.server._lock:
            ultimo = self.server._ultimo_uso.get(token_id)
            if ultimo is not None and agora - ultimo < 60.0:
                return
            self.server._ultimo_uso[token_id] = agora
        try:
            conn.execute(
                "UPDATE tokens SET ultimo_uso_em = ? WHERE token_id = ?",
                (agora_utc(), token_id),
            )
        except sqlite3.Error:
            log.debug("ultimo_uso_em não atualizado token_id=%s", token_id)

    def _falha_auth(self, request_id: str, codigo: str) -> None:
        permitido, retry, _ = self.server.limiter.consumir(
            "auth", "auth", por_minuto=LIMITES["auth"][0], burst=LIMITES["auth"][1]
        )
        try:
            conn = connect(self.server.settings.db_path)
            try:
                registrar_falha_auth(conn, request_id, codigo, 429 if not permitido else 401)
            finally:
                conn.close()
        except sqlite3.Error:
            log.debug("falha de autenticação sem banco request_id=%s", request_id)
        if not permitido:
            exc = RateLimited()
            exc.headers["Retry-After"] = str(retry)
            exc.headers["X-RateLimit-Remaining"] = "0"
            raise exc

    def _aplicar_rate_limit(self, ctx: RequestContext, caminho: str, metodo: str) -> None:
        if caminho == "/v1/health":
            categoria = "health"
        elif caminho == "/v1/audit":
            categoria = "audit"
        elif metodo == "DELETE" and caminho.startswith("/v1/events/"):
            categoria = "delete"
        elif metodo == "GET":
            categoria = "read"
        else:
            categoria = "write"
        por_minuto, burst = LIMITES[categoria]
        chave = ctx.token.token_id if ctx.token is not None else "anon"
        permitido, retry, restantes = self.server.limiter.consumir(
            chave, categoria, por_minuto=por_minuto, burst=burst
        )
        if not permitido:
            exc = RateLimited()
            exc.headers["Retry-After"] = str(retry)
            exc.headers["X-RateLimit-Remaining"] = "0"
            raise exc

    def _auditar_leitura(
        self, ctx: RequestContext, *, status: int, resultado: str, detalhe: str | None = None
    ) -> None:
        acoes = {
            "/v1/events": "events.list",
            "/v1/calendar": "calendars.list",
            "/v1/calendars": "calendars.list",
            "/v1/reminders": "reminders.list",
            "/v1/audit": "audit.list",
        }
        acao = acoes.get(ctx.path)
        if acao is None:
            if ctx.path.startswith("/v1/events/"):
                acao = "events.get"
            elif ctx.path.startswith("/v1/reminders"):
                acao = "reminders.list"
            else:
                acao = "read"
        try:
            conn = connect(ctx.settings.db_path)
            try:
                registrar_leitura(
                    conn, ctx, acao=acao, resultado=resultado,
                    http_status=status, detalhe=detalhe,
                )
            finally:
                conn.close()
        except sqlite3.Error:
            log.debug("leitura não auditada request_id=%s", ctx.request_id)

    def _ler_corpo(self, metodo: str) -> bytes:
        if "Transfer-Encoding" in self.headers:
            raise ValidationError(
                REQUISICAO_INVALIDA,
                message="Transfer-Encoding não é aceito; envie Content-Length.",
            )
        bruto = self.headers.get("Content-Length")
        if bruto is None:
            if metodo == "POST":
                raise AppError(REQUISICAO_INVALIDA)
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
        return envelope.new_request_id()

    def _enviar_json(
        self,
        status: int,
        payload: dict,
        request_id: str,
        headers_resposta: dict[str, str] | None = None,
    ) -> None:
        try:
            corpo = _serializar(payload)
        except (TypeError, ValueError):
            log.exception("falha ao serializar a resposta request_id=%s", request_id)
            status = 500
            payload = envelope.fail(ERRO_INTERNO, mensagem(ERRO_INTERNO), request_id)
            corpo = _serializar(payload)
        if status < 400 and len(corpo) > MAX_RESPOSTA:
            status = 422
            payload = envelope.fail(
                RESULTADO_MUITO_GRANDE, mensagem(RESULTADO_MUITO_GRANDE), request_id
            )
            corpo = _serializar(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self.send_header("X-Request-Id", request_id)
        self.send_header("Connection", "close")
        self.close_connection = True
        for nome, valor in (headers_resposta or {}).items():
            if nome.lower() not in {
                "content-type", "content-length", "cache-control",
                "x-content-type-options", "content-security-policy",
                "x-request-id", "connection",
            }:
                self.send_header(nome, valor)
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
    router.add("GET", "/v1/health", health, scopes=())
    calendars_handler.registrar(router)
    events_handler.registrar(router)
    reminders_handler.registrar(router)
    audit_handler.registrar(router)
    return router


def create_server(settings: Settings, router: Router) -> AgendaHTTPServer:
    return AgendaHTTPServer((settings.host, settings.port), settings, router)


def configurar_log(settings: Settings) -> None:
    """Log em arquivo rotativo + stdout, com redaction central de segredo."""
    from logging.handlers import RotatingFileHandler

    registrar_segredo(settings.apple_app_password)
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    destino = settings.logs_dir / "app.log"
    formato = RedactionFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    manipulador = RotatingFileHandler(
        destino,
        maxBytes=10_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    manipulador.setFormatter(formato)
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
        except (ValueError, OSError):
            pass


INTERVALO_PURGA = 24 * 60 * 60


def _purgar_uma_vez(settings: Settings) -> None:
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
    parar = threading.Event()

    def ciclo() -> None:
        _purgar_uma_vez(settings)
        while not parar.wait(INTERVALO_PURGA):
            _purgar_uma_vez(settings)

    threading.Thread(target=ciclo, name="purga", daemon=True).start()
    return parar


def _agendar_saude(settings: Settings) -> threading.Event:
    parar = threading.Event()

    def ciclo() -> None:
        # Pequena espera para o shutdown rápido (testes/boot) não tocar a rede.
        if parar.wait(1.0):
            return
        while not parar.is_set():
            try:
                estado = verificar_saude(settings)
                log.info(
                    "saúde: credencial=%s caldav=%s erros=%s",
                    (estado.get("apple_credential") or {}).get("status"),
                    (estado.get("caldav") or {}).get("status"),
                    metrics.snapshot(),
                )
            except Exception:
                log.exception("ciclo de saúde falhou")
            if parar.wait(INTERVALO_SAUDE):
                break

    threading.Thread(target=ciclo, name="saude", daemon=True).start()
    return parar


def _preparar_banco(settings: Settings) -> None:
    conexao = connect(settings.db_path)
    try:
        versao = init_db(conexao)
        AuditRepo.marcar_orfaos_unknown(conexao)
        orfaos = IdempotencyRepo.marcar_orfaos_failed(conexao)
    finally:
        conexao.close()
    log.info("banco pronto na versao %s", versao)
    if orfaos:
        log.warning("%s reserva(s) de idempotência órfã(s) fechada(s)", orfaos)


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
    parar_saude = _agendar_saude(settings)
    log.info("agenda ouvindo em %s:%s", settings.host, servidor.server_address[1])
    try:
        servidor.serve_forever(poll_interval=0.2)
    finally:
        parar_purga.set()
        parar_saude.set()
        if not servidor.esperar_ocioso(ESPERA_ENCERRAMENTO):
            log.warning("requisições ativas após %.0fs; encerrando mesmo assim", ESPERA_ENCERRAMENTO)
        servidor.server_close()
        log.info("servidor encerrado")
    return 0
