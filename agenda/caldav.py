"""Cliente CalDAV da Apple: descoberta de shard, PROPFIND, multiget, PUT e DELETE.

Regras de `docs/03-arquitetura.md` §5.1, §5.2 e §5.8 e `docs/02-seguranca.md`
§4 e §7:

- nunca envia `time-range` (a Apple devolve 400 com `calendar-query`);
- leitura: 2 tentativas após a primeira (0,5 s e 1,5 s, com jitter);
  PUT/DELETE: zero retry;
- redirect só para domínio da Apple, no máximo 3 saltos, `Authorization`
  recriado só no host validado; proxy de ambiente ignorado; TLS verificado;
- 401/403 -> 503 CREDENCIAL_APPLE_INVALIDA; demais 4xx/5xx -> 503
  APPLE_INDISPONIVEL; corpo da Apple nunca é ecoado.

O `href` que sai daqui é sempre **caminho absoluto** (`/123/calendars/x/`),
sem host. O shard fica separado no `shard_cache`: o id (`cal_`/`evt_`) é hash
do href canônico e não pode mudar quando a Apple troca o shard.
"""

from __future__ import annotations

import base64
import ipaddress
import random
import re
import socket
import ssl
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, HTTPSConnection
from typing import Any, Iterable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import (
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)
from xml.etree import ElementTree as ET

from agenda.config import Settings
from agenda.storage.repo import ShardRepo
from agenda.errors import (
    APPLE_INDISPONIVEL,
    CONFIRMACAO_PENDENTE,
    CREDENCIAL_APPLE_INVALIDA,
    PRECONDICAO_FALHOU,
    SERVICO_SOBRECARGA,
    AppError,
)

DAV = "DAV:"
CALDAV = "urn:ietf:params:xml:ns:caldav"
CS = "http://calendarserver.org/ns/"
NS = {"d": DAV, "c": CALDAV, "cs": CS}

APPLE_WELL_KNOWN = "https://caldav.icloud.com/.well-known/caldav"
HOST_APPLE = re.compile(r"^(caldav\.icloud\.com|p[0-9]{1,3}-caldav\.icloud\.com)$")
TTL_SHARD = timedelta(hours=24)
TIMEOUT_CONEXAO = 5.0
TIMEOUT_OPERACAO = 20.0
MAX_REDIRECTS = 3
BACKOFF_LEITURA = (0.5, 1.5)

_SEM_PROXY = ProxyHandler({})

PROP_CALENDARIOS = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"'
    ' xmlns:cs="http://calendarserver.org/ns/">'
    "<d:prop>"
    "<d:displayname/>"
    "<d:resourcetype/>"
    "<c:supported-calendar-component-set/>"
    "<d:current-user-privilege-set/>"
    "<cs:calendar-color/>"
    "</d:prop></d:propfind>"
).encode("utf-8")

PROP_RECURSOS = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
).encode("utf-8")

PROP_PRINCIPAL = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>'
).encode("utf-8")

PROP_HOME = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
    "<d:prop><c:calendar-home-set/></d:prop></d:propfind>"
).encode("utf-8")


class AppleIndisponivel(AppError):
    """503 APPLE_INDISPONIVEL (AppError puro seria 500)."""

    status = 503
    code = APPLE_INDISPONIVEL


class CredencialAppleInvalida(AppError):
    """503 CREDENCIAL_APPLE_INVALIDA."""

    status = 503
    code = CREDENCIAL_APPLE_INVALIDA


class ConfirmacaoPendente(AppError):
    """503 CONFIRMACAO_PENDENTE: PUT/DELETE pode ter sido aplicado."""

    status = 503
    code = CONFIRMACAO_PENDENTE


class PrecondicaoFalhou(AppError):
    """412 PRECONDICAO_FALHOU (If-Match vencido ou If-None-Match que colidiu)."""

    status = 412
    code = PRECONDICAO_FALHOU


class ServicoSobrecarga(AppError):
    """503 SERVICO_SOBRECARGA: fila cheia ou circuito aberto."""

    status = 503
    code = SERVICO_SOBRECARGA


class AppleNaoEncontrado(Exception):
    """404 da Apple num PUT: o alvo não existe."""


# Proteção de concorrência e circuito por host (02 §7.2, §7.3, 03 §5.9).
_MAX_CONCORRENTES = 2
_MAX_FILA = 20
_SEMAFORO = threading.BoundedSemaphore(_MAX_CONCORRENTES)
_FILA_LOCK = threading.Lock()
_FILA_ESPERA = 0
_CIRCUITO_LOCK = threading.Lock()
_CIRCUITO: dict[str, dict] = {}


def reset_protecao() -> None:
    """Só para testes: zera fila e circuitos em memória."""
    global _FILA_ESPERA
    with _FILA_LOCK:
        _FILA_ESPERA = 0
    with _CIRCUITO_LOCK:
        _CIRCUITO.clear()


def _circuito_aberto(chave: str) -> int:
    agora = time.monotonic()
    with _CIRCUITO_LOCK:
        estado = _CIRCUITO.get(chave)
        if not estado:
            return 0
        aberto_ate = estado.get("aberto_ate", 0.0)
        if aberto_ate > agora:
            return max(1, int(aberto_ate - agora + 0.999))
        if aberto_ate:
            estado["aberto_ate"] = 0.0  # meio-aberto: deixa a sondagem passar
            estado["falhas"].clear()
    return 0


def _circuito_registrar(chave: str, falhou: bool) -> None:
    agora = time.monotonic()
    with _CIRCUITO_LOCK:
        estado = _CIRCUITO.setdefault(chave, {"falhas": deque(), "aberto_ate": 0.0})
        if not falhou:
            estado["falhas"].clear()
            estado["aberto_ate"] = 0.0
            return
        falhas = estado["falhas"]
        falhas.append(agora)
        while falhas and agora - falhas[0] > 60.0:
            falhas.popleft()
        if len(falhas) >= 5:
            estado["aberto_ate"] = agora + 60.0


@dataclass(frozen=True)
class CalendarioRemoto:
    href: str
    nome: str
    tipo: str  # "calendar" | "reminders"
    cor: str | None = None
    read_only: bool = False


@dataclass(frozen=True)
class RecursoRemoto:
    href: str
    etag: str | None


@dataclass(frozen=True)
class RecursoBaixado:
    href: str
    etag: str | None
    raw: bytes


@dataclass(frozen=True)
class _Resposta:
    status: int
    headers: dict[str, str]
    corpo: bytes
    url: str


class _FalhaHTTP(Exception):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"HTTP {status}")


# --- descoberta ----------------------------------------------------------
def descobrir_shard(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    base: str | None = None,
    timeouts: tuple[float, float] | None = None,
) -> str:
    """Host do shard, do cache de 24h, do well-known ou do principal. `conn` guarda o cache.

    A Apple passou a responder 400 em `/.well-known/caldav`; nesse caso o
    shard vem do host do `calendar-home-set` devolvido pelo PROPFIND
    autenticado no principal.
    """
    em_cache = _shard_ler(conn)
    if em_cache:
        return em_cache

    raiz = _raiz(base)
    try:
        resposta = _pedir(
            "GET",
            raiz + "/.well-known/caldav",
            settings=settings,
            base=base,
            timeouts=timeouts,
        )
        host = urlsplit(resposta.url).hostname or ""
    except AppleIndisponivel as exc:
        status_apple = (exc.details or {}).get("status_apple")
        if status_apple not in (400, 404, 405):
            raise
        host = _shard_por_propfind(
            settings, raiz, base=base, timeouts=timeouts
        )
    if not _host_permitido(host, base):
        raise AppleIndisponivel(details={"motivo": "host fora da Apple"})
    _shard_gravar(conn, host)
    return host


def _shard_por_propfind(
    settings: Settings,
    raiz: str,
    *,
    base: str | None,
    timeouts: tuple[float, float] | None,
) -> str:
    """Descobre o host do shard pelo `calendar-home-set` autenticado."""
    resposta = _pedir(
        "PROPFIND",
        raiz + "/",
        settings=settings,
        base=base,
        corpo=PROP_PRINCIPAL,
        cabecalhos={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        timeouts=timeouts,
    )
    principal = _primeiro_href(resposta.corpo, "d:current-user-principal") or "/"
    resposta = _pedir(
        "PROPFIND",
        _url(raiz, principal),
        settings=settings,
        base=base,
        corpo=PROP_HOME,
        cabecalhos={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        timeouts=timeouts,
    )
    home = _primeiro_href(resposta.corpo, "c:calendar-home-set")
    if not home:
        raise AppleIndisponivel(details={"motivo": "calendar-home-set ausente"})
    return urlsplit(home).hostname or urlsplit(raiz).hostname or ""


def _shard_ler(conn: sqlite3.Connection) -> str | None:
    """Host do shard, se o cache ainda vale (TTL de 24h)."""
    return ShardRepo.get_host_valido(conn, ttl=TTL_SHARD)


def _shard_gravar(conn: sqlite3.Connection, host: str) -> None:
    """Grava o host descoberto, substituindo a linha única do shard."""
    ShardRepo.renovar_shard(conn, host)


def _parse_data(texto: Any) -> datetime:
    valor = datetime.strptime(str(texto), "%Y-%m-%dT%H:%M:%SZ")
    return valor.replace(tzinfo=timezone.utc)


# --- leitura do CalDAV ---------------------------------------------------
def propfind_calendarios(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    base: str | None = None,
    timeouts: tuple[float, float] | None = None,
) -> list[CalendarioRemoto]:
    """Calendar home do principal e seus calendários/listas, com Depth: 1."""
    raiz, home = _base_e_home(settings, conn, base=base, timeouts=timeouts)
    resposta = _pedir(
        "PROPFIND",
        _url(raiz, home),
        settings=settings,
        base=base,
        corpo=PROP_CALENDARIOS,
        cabecalhos={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
        timeouts=timeouts,
    )
    return _ler_calendarios(resposta.corpo)


def propfind_recursos(
    settings: Settings,
    conn: sqlite3.Connection,
    calendar_href: str,
    *,
    base: str | None = None,
    timeouts: tuple[float, float] | None = None,
) -> list[RecursoRemoto]:
    """hrefs e etags do calendário. Sem `time-range`, de propósito."""
    raiz = _raiz_shard(settings, conn, base=base, timeouts=timeouts)
    resposta = _pedir(
        "PROPFIND",
        _url(raiz, calendar_href),
        settings=settings,
        base=base,
        corpo=PROP_RECURSOS,
        cabecalhos={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
        timeouts=timeouts,
    )
    return _ler_recursos(resposta.corpo)


def multiget(
    settings: Settings,
    conn: sqlite3.Connection,
    calendar_href: str,
    hrefs: Sequence[str],
    *,
    base: str | None = None,
    timeouts: tuple[float, float] | None = None,
) -> list[RecursoBaixado]:
    """REPORT `calendar-multiget` com os hrefs pedidos. Sem filtro de data."""
    if not hrefs:
        return []
    raiz = _raiz_shard(settings, conn, base=base, timeouts=timeouts)
    corpo = _corpo_multiget(hrefs)
    resposta = _pedir(
        "REPORT",
        _url(raiz, calendar_href),
        settings=settings,
        base=base,
        corpo=corpo,
        cabecalhos={
            "Depth": "1",
            "Content-Type": "application/xml; charset=utf-8",
        },
        timeouts=timeouts,
    )
    return _ler_multiget(resposta.corpo)


# --- escrita -------------------------------------------------------------
def put_recurso(
    settings: Settings,
    conn: sqlite3.Connection,
    href: str,
    corpo: bytes,
    *,
    etag: str | None = None,
    if_none_match: bool = False,
    base: str | None = None,
    timeouts: tuple[float, float] | None = None,
) -> str | None:
    """PUT de um `.ics`. Zero retry: a Apple pode ter aceitado antes do erro."""
    raiz = _raiz_shard(settings, conn, base=base, timeouts=timeouts)
    cabecalhos = {"Content-Type": "text/calendar; charset=utf-8"}
    if etag:
        cabecalhos["If-Match"] = etag
    if if_none_match:
        cabecalhos["If-None-Match"] = "*"
    resposta = _pedir(
        "PUT",
        _url(raiz, href),
        settings=settings,
        base=base,
        corpo=corpo,
        cabecalhos=cabecalhos,
        leitura=False,
        timeouts=timeouts,
    )
    return resposta.headers.get("etag")


def delete_recurso(
    settings: Settings,
    conn: sqlite3.Connection,
    href: str,
    *,
    etag: str | None = None,
    base: str | None = None,
    timeouts: tuple[float, float] | None = None,
) -> bool:
    """DELETE de um `.ics`. Zero retry. False quando a Apple já não tinha o recurso."""
    raiz = _raiz_shard(settings, conn, base=base, timeouts=timeouts)
    cabecalhos: dict[str, str] = {}
    if etag:
        cabecalhos["If-Match"] = etag

    url = _url(raiz, href)
    try:
        _pedir(
            "DELETE",
            url,
            settings=settings,
            base=base,
            cabecalhos=cabecalhos,
            leitura=False,
            timeouts=timeouts,
            aceitar_404=True,
        )
    except _NaoEncontrado:
        return False
    return True


class _NaoEncontrado(Exception):
    pass


# --- HTTP ----------------------------------------------------------------
def _pedir(
    metodo: str,
    url: str,
    *,
    settings: Settings,
    base: str | None,
    corpo: bytes | None = None,
    cabecalhos: dict[str, str] | None = None,
    leitura: bool = True,
    timeouts: tuple[float, float] | None = None,
    aceitar_404: bool = False,
) -> _Resposta:
    """Uma operação com a política de retry da 03 §5.8 e limites de 02 §7.2."""
    global _FILA_ESPERA
    esperas = (0.0,) + BACKOFF_LEITURA if leitura else (0.0,)
    ultimo_erro: Exception | None = None
    chave_circuito = urlsplit(url).netloc
    retry_circuito = _circuito_aberto(chave_circuito)
    if retry_circuito:
        erro = ServicoSobrecarga()
        erro.headers = {"Retry-After": str(retry_circuito)}
        raise erro

    with _FILA_LOCK:
        if _FILA_ESPERA >= _MAX_FILA:
            erro = ServicoSobrecarga()
            erro.headers = {"Retry-After": "1"}
            raise erro
        _FILA_ESPERA += 1
    adquirido = False
    try:
        adquirido = _SEMAFORO.acquire(timeout=30.0)
        if not adquirido:
            erro = ServicoSobrecarga()
            erro.headers = {"Retry-After": "1"}
            raise erro
        for indice, espera in enumerate(esperas):
            if espera:
                _pausa(espera * (1 + random.uniform(0, 0.2)))
            try:
                resposta = _uma_requisicao(
                    metodo,
                    url,
                    settings=settings,
                    base=base,
                    corpo=corpo,
                    cabecalhos=cabecalhos,
                    timeouts=timeouts,
                )
                _circuito_registrar(chave_circuito, falhou=False)
                return resposta
            except _FalhaHTTP as falha:
                if falha.status >= 500:
                    _circuito_registrar(chave_circuito, falhou=True)
                if aceitar_404 and falha.status == 404:
                    raise _NaoEncontrado() from falha
                if not leitura:
                    if falha.status == 412:
                        raise PrecondicaoFalhou() from None
                    if falha.status == 404:
                        raise AppleNaoEncontrado() from None
                    if falha.status in (401, 403):
                        raise CredencialAppleInvalida() from None
                    if falha.status == 429:
                        raise AppleIndisponivel() from None
                    if falha.status >= 500:
                        raise ConfirmacaoPendente() from None
                    raise ConfirmacaoPendente() from None
                if leitura and falha.status >= 500 and indice < len(esperas) - 1:
                    ultimo_erro = falha
                    continue
                raise _erro_apple(falha.status) from None
            except (TimeoutError, socket.timeout) as erro:
                _circuito_registrar(chave_circuito, falhou=True)
                ultimo_erro = erro
                if not leitura:
                    raise ConfirmacaoPendente() from None
                if indice < len(esperas) - 1:
                    continue
                break
            except (ConnectionResetError, BrokenPipeError) as erro:
                _circuito_registrar(chave_circuito, falhou=True)
                ultimo_erro = erro
                if not leitura:
                    raise ConfirmacaoPendente() from None
                if indice < len(esperas) - 1:
                    continue
                break
            except URLError as erro:
                _circuito_registrar(chave_circuito, falhou=True)
                ultimo_erro = erro
                razao = getattr(erro, "reason", None)
                if isinstance(razao, (TimeoutError, socket.timeout)):
                    if not leitura:
                        raise ConfirmacaoPendente() from None
                elif not leitura:
                    # DNS/TLS/conexão recusada antes de enviar o corpo.
                    raise AppleIndisponivel() from None
                if indice < len(esperas) - 1:
                    continue
                break
    finally:
        if adquirido:
            _SEMAFORO.release()
        with _FILA_LOCK:
            _FILA_ESPERA = max(0, _FILA_ESPERA - 1)

    if not leitura:
        raise AppleIndisponivel() from ultimo_erro
    raise _erro_apple(None) from ultimo_erro


def _uma_requisicao(
    metodo: str,
    url: str,
    *,
    settings: Settings,
    base: str | None,
    corpo: bytes | None,
    cabecalhos: dict[str, str] | None,
    timeouts: tuple[float, float] | None,
) -> _Resposta:
    timeouts = timeouts or (TIMEOUT_CONEXAO, TIMEOUT_OPERACAO)
    abertura = _abridor(*timeouts)
    cabecalhos = dict(cabecalhos or {})
    cabecalhos.setdefault("User-Agent", "apple-agenda/1.0")
    atual = url

    for salto in range(MAX_REDIRECTS + 1):
        _validar_destino(atual, base)
        pedido = Request(atual, data=corpo, method=metodo)
        pedido.add_header("Authorization", _basic(settings))
        for nome, valor in cabecalhos.items():
            pedido.add_header(nome, valor)
        try:
            with abertura.open(pedido, timeout=timeouts[1]) as resposta:
                return _Resposta(
                    status=resposta.status,
                    headers={k.lower(): v for k, v in resposta.headers.items()},
                    corpo=resposta.read() or b"",
                    url=resposta.geturl(),
                )
        except HTTPError as erro:
            if erro.code in (301, 302, 303, 307, 308):
                if salto >= MAX_REDIRECTS:
                    raise AppleIndisponivel(details={"motivo": "redirects demais"}) from None
                destino = erro.headers.get("Location") or ""
                if not destino:
                    raise AppleIndisponivel(details={"motivo": "redirect sem Location"}) from None
                atual = urljoin(atual, destino)
                continue  # Authorization recriado só após _validar_destino
            raise _FalhaHTTP(erro.code) from None
        except (TimeoutError, socket.timeout) as erro:
            raise TimeoutError("tempo de operacao esgotado") from erro

    raise AppleIndisponivel(details={"motivo": "redirects demais"})


class _RedirectControlado(HTTPRedirectHandler):
    """Redirect controlado por nós: o urllib não segue sozinho."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


class _ConexaoHTTP(HTTPConnection):
    def __init__(self, *args: Any, connect_timeout: float = 5.0,
                 read_timeout: float = 20.0, **kw: Any) -> None:
        kw.pop("timeout", None)
        super().__init__(*args, timeout=read_timeout, **kw)
        self._connect_timeout = connect_timeout

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self.host, self.port), self._connect_timeout, self.source_address
        )
        if self._tunnel_host:
            self._tunnel()
        self.sock.settimeout(self.timeout)


class _ConexaoHTTPS(HTTPSConnection):
    def __init__(self, *args: Any, connect_timeout: float = 5.0,
                 read_timeout: float = 20.0, context: Any = None, **kw: Any) -> None:
        kw.pop("timeout", None)
        super().__init__(*args, timeout=read_timeout, context=context, **kw)
        self._connect_timeout = connect_timeout

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self.host, self.port), self._connect_timeout, self.source_address
        )
        if self._tunnel_host:
            self._tunnel()
        contexto = self._context or ssl.create_default_context()
        self.sock = contexto.wrap_socket(self.sock, server_hostname=self.host)
        self.sock.settimeout(self.timeout)


class _HandlerHTTP(HTTPHandler):
    def __init__(self, connect_timeout: float, read_timeout: float) -> None:
        super().__init__()
        self._ct = connect_timeout
        self._rt = read_timeout

    def http_open(self, req):
        def criar(*args, **kw):
            kw.pop("timeout", None)
            return _ConexaoHTTP(*args, connect_timeout=self._ct, read_timeout=self._rt, **kw)

        return self.do_open(criar, req)


class _HandlerHTTPS(HTTPSHandler):
    def __init__(self, connect_timeout: float, read_timeout: float) -> None:
        super().__init__(context=ssl.create_default_context())
        self._ct = connect_timeout
        self._rt = read_timeout

    def https_open(self, req):
        def criar(*args, **kw):
            kw.pop("timeout", None)
            kw["context"] = self._context
            return _ConexaoHTTPS(
                *args, connect_timeout=self._ct, read_timeout=self._rt, **kw
            )

        return self.do_open(criar, req)


def _abridor(connect_timeout: float, read_timeout: float):
    return build_opener(
        _SEM_PROXY,
        _RedirectControlado(),
        _HandlerHTTP(connect_timeout, read_timeout),
        _HandlerHTTPS(connect_timeout, read_timeout),
    )


def _basic(settings: Settings) -> str:
    par = f"{settings.apple_username}:{settings.apple_app_password}".encode("utf-8")
    return "Basic " + base64.b64encode(par).decode("ascii")


def _pausa(segundos: float) -> None:
    """Pausa do backoff; os testes trocam para não esperar."""
    time.sleep(segundos)


def _erro_apple(status: int | None) -> AppError:
    if status in (401, 403):
        return CredencialAppleInvalida()
    detalhes = {"status_apple": status} if status else None
    return AppleIndisponivel(details=detalhes)


def _validar_destino(url: str, base: str | None) -> None:
    partes = urlsplit(url)
    if base is not None:
        alvo = urlsplit(base)
        if (partes.scheme, partes.hostname, partes.port) != (
            alvo.scheme,
            alvo.hostname,
            alvo.port,
        ):
            raise AppleIndisponivel(details={"motivo": "destino fora do servidor de teste"})
        return
    if partes.scheme != "https":
        raise AppleIndisponivel(details={"motivo": "esquema nao https"})
    if (partes.port or 443) != 443:
        raise AppleIndisponivel(details={"motivo": "porta nao 443"})
    host = partes.hostname or ""
    if not HOST_APPLE.match(host):
        raise AppleIndisponivel(details={"motivo": "host fora da Apple"})
    if partes.username or partes.password:
        raise AppleIndisponivel(details={"motivo": "userinfo na URL"})
    _exigir_ip_publico(host)


def _exigir_ip_publico(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError as erro:
        raise AppleIndisponivel(details={"motivo": "DNS falhou"}) from erro
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise AppleIndisponivel(details={"motivo": "IP nao publico"})


def _host_permitido(host: str, base: str | None) -> bool:
    if base is not None:
        return host == (urlsplit(base).hostname or "")
    return bool(HOST_APPLE.match(host))


# --- URLs e caminhos -----------------------------------------------------
def _raiz(base: str | None) -> str:
    return (base or "https://caldav.icloud.com").rstrip("/")


def _raiz_shard(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    base: str | None,
    timeouts: tuple[float, float] | None,
) -> str:
    if base:
        return _raiz(base)
    return "https://" + descobrir_shard(settings, conn, timeouts=timeouts)


def _url(raiz: str, href: str) -> str:
    """Monta a URL de requisição a partir da raiz atual e de um href/caminho."""
    partes = urlsplit(href)
    caminho = partes.path or "/"
    if not caminho.startswith("/"):
        caminho = "/" + caminho
    return raiz.rstrip("/") + _caminho_canonico(caminho)


def _caminho_canonico(href: str) -> str:
    """Caminho absoluto, sem host: é o que fica estável quando o shard muda."""
    partes = urlsplit(href)
    caminho = partes.path or "/"
    if not caminho.startswith("/"):
        caminho = "/" + caminho
    if any(segmento in (".", "..") for segmento in caminho.split("/")):
        raise AppleIndisponivel(details={"motivo": "href com parent"})
    return quote(caminho, safe="/:@!$&'()*+,;=~%-._")


def _base_e_home(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    base: str | None,
    timeouts: tuple[float, float] | None,
) -> tuple[str, str]:
    raiz = _raiz_shard(settings, conn, base=base, timeouts=timeouts)
    principal = _principal(settings, raiz, base=base, timeouts=timeouts)
    home = _home(settings, raiz, principal, base=base, timeouts=timeouts)
    return raiz, home


def _principal(
    settings: Settings,
    raiz: str,
    *,
    base: str | None,
    timeouts: tuple[float, float] | None,
) -> str:
    resposta = _pedir(
        "PROPFIND",
        raiz + "/",
        settings=settings,
        base=base,
        corpo=PROP_PRINCIPAL,
        cabecalhos={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        timeouts=timeouts,
    )
    href = _primeiro_href(resposta.corpo, "d:current-user-principal")
    return href or "/"


def _home(
    settings: Settings,
    raiz: str,
    principal: str,
    *,
    base: str | None,
    timeouts: tuple[float, float] | None,
) -> str:
    resposta = _pedir(
        "PROPFIND",
        _url(raiz, principal),
        settings=settings,
        base=base,
        corpo=PROP_HOME,
        cabecalhos={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        timeouts=timeouts,
    )
    href = _primeiro_href(resposta.corpo, "c:calendar-home-set")
    if not href:
        raise AppleIndisponivel(details={"motivo": "calendar-home-set ausente"})
    return _caminho_canonico(href)


# --- XML -----------------------------------------------------------------
def _corpo_multiget(hrefs: Iterable[str]) -> bytes:
    from xml.sax.saxutils import escape

    itens = "".join(f"<d:href>{escape(_caminho_canonico(h))}</d:href>" for h in hrefs)
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<c:calendar-multiget xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        "<d:prop><d:getetag/><c:calendar-data/></d:prop>"
        f"{itens}</c:calendar-multiget>"
    ).encode("utf-8")


def _xml(corpo: bytes) -> ET.Element:
    if len(corpo) > 5 * 1024 * 1024:
        raise AppleIndisponivel(details={"motivo": "XML grande demais"})
    maiusculo = corpo.upper()
    if b"<!DOCTYPE" in maiusculo or b"<!ENTITY" in maiusculo:
        raise AppleIndisponivel(details={"motivo": "XML com DOCTYPE/ENTITY"})
    try:
        return ET.fromstring(corpo)
    except ET.ParseError as erro:
        raise AppleIndisponivel(details={"motivo": "XML invalido"}) from erro


def _primeiro_href(corpo: bytes, tag: str) -> str | None:
    raiz = _xml(corpo)
    for elemento in raiz.iter():
        if elemento.tag == f"{{{DAV}}}current-user-principal" and tag.endswith(
            "current-user-principal"
        ):
            href = elemento.find("d:href", NS)
            if href is not None and href.text:
                return href.text.strip()
        if elemento.tag == f"{{{CALDAV}}}calendar-home-set" and tag.endswith(
            "calendar-home-set"
        ):
            href = elemento.find("d:href", NS)
            if href is not None and href.text:
                return href.text.strip()
    return None


def _respostas(raiz: ET.Element) -> list[ET.Element]:
    return raiz.findall("d:response", NS)


def _ler_calendarios(corpo: bytes) -> list[CalendarioRemoto]:
    itens: list[CalendarioRemoto] = []
    for resposta in _respostas(_xml(corpo)):
        href = resposta.findtext("d:href", default="", namespaces=NS)
        prop = resposta.find("d:propstat/d:prop", NS)
        if prop is None or not href:
            continue
        tipo_no = prop.find("d:resourcetype", NS)
        if tipo_no is None or tipo_no.find("c:calendar", NS) is None:
            continue  # coleção que não é calendário
        componentes = {
            comp.get("name", "").upper()
            for comp in prop.findall("c:supported-calendar-component-set/c:comp", NS)
        }
        tipo = "reminders" if componentes and "VTODO" in componentes and "VEVENT" not in componentes else "calendar"
        nome = (prop.findtext("d:displayname", default="", namespaces=NS) or "").strip()
        cor = _cor(prop.findtext("cs:calendar-color", default=None, namespaces=NS))
        privilegios = {
            no.tag.rsplit("}", 1)[-1]
            for no in prop.findall("d:current-user-privilege-set/d:privilege/*", NS)
        }
        read_only = bool(privilegios) and not ({"write", "write-content"} & privilegios)
        itens.append(
            CalendarioRemoto(
                href=_caminho_canonico(href),
                nome=nome,
                tipo=tipo,
                cor=cor,
                read_only=read_only,
            )
        )
    return itens


def _cor(valor: str | None) -> str | None:
    """Apple manda #RRGGBBAA; o contrato expõe #RRGGBB."""
    if not valor:
        return None
    texto = valor.strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{8}", texto):
        return texto[:7].upper()
    return texto


def _ler_recursos(corpo: bytes) -> list[RecursoRemoto]:
    itens: list[RecursoRemoto] = []
    for resposta in _respostas(_xml(corpo)):
        href = resposta.findtext("d:href", default="", namespaces=NS)
        if not href or href.endswith("/"):
            continue  # a Apple devolve a própria coleção do calendário no Depth: 1
        etag = resposta.findtext("d:propstat/d:prop/d:getetag", default=None, namespaces=NS)
        itens.append(RecursoRemoto(href=_caminho_canonico(href), etag=etag))
    return itens


def _ler_multiget(corpo: bytes) -> list[RecursoBaixado]:
    itens: list[RecursoBaixado] = []
    for resposta in _respostas(_xml(corpo)):
        href = resposta.findtext("d:href", default="", namespaces=NS)
        if not href:
            continue
        etag = resposta.findtext("d:propstat/d:prop/d:getetag", default=None, namespaces=NS)
        dados = resposta.findtext("d:propstat/d:prop/c:calendar-data", default=None, namespaces=NS)
        itens.append(
            RecursoBaixado(
                href=_caminho_canonico(href),
                etag=etag,
                raw=(dados or "").encode("utf-8"),
            )
        )
    return itens
