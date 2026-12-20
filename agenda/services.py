"""Serviços comuns dos handlers: calendários, cache, idempotência e audit."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from agenda import caldav
from agenda.aliases import (
    ALIASES,
    alias_do_calendario,
    calendar_id_de_href,
    recurso_do_alias,
    token_tem_escopo,
)
from agenda.caldav import ConfirmacaoPendente, RecursoBaixado
from agenda.errors import (
    APPLE_INDISPONIVEL,
    BANCO_INDISPONIVEL,
    CALENDARIO_NAO_ENCONTRADO,
    CONFIRMACAO_PENDENTE,
    CREDENCIAL_APPLE_INVALIDA,
    IDEMPOTENCIA_CONFLITANTE,
    IDEMPOTENCIA_EM_VOO,
    SERVICO_SOBRECARGA,
    LIMITE_REQUISICOES,
    AppError,
    NotFound,
)
from agenda.ratelimit import LIMITES
from agenda.router import RequestContext
from agenda.storage.repo import (
    AuditRepo,
    CalendarsRepo,
    IdempotencyRepo,
    ResourcesRepo,
    agora_utc,
    de_ts,
    transacao,
)
from agenda.sync import sincronizar

log = logging.getLogger("agenda.services")
log.addHandler(logging.NullHandler())

UTC = timezone.utc
CACHE_TTL_S = 300

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

_NAO_ENVIADO = object()

_CHAVES_LIVRES = {
    APPLE_INDISPONIVEL,
    CREDENCIAL_APPLE_INVALIDA,
    SERVICO_SOBRECARGA,
    BANCO_INDISPONIVEL,
}


def _lock_calendario(calendar_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(calendar_id)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[calendar_id] = lock
        return lock


# --- calendários ---------------------------------------------------------
def sincronizar_calendarios(
    conn: sqlite3.Connection, settings
) -> list[sqlite3.Row]:
    """Busca todos os calendários/listas da Apple e faz upsert atômico."""
    remotos = caldav.propfind_calendarios(settings, conn)
    with transacao(conn):
        for remoto in remotos:
            cid = calendar_id_de_href(remoto.href)
            existente = CalendarsRepo.get_calendar(conn, cid)
            # Calendário novo ainda não teve os recursos baixados: marca como
            # vencido para a primeira listagem sincronizar de verdade.
            sincronizado = (
                existente["sincronizado_em"]
                if existente is not None
                else "1970-01-01T00:00:00Z"
            )
            CalendarsRepo.upsert_calendar(
                conn,
                calendar_id=cid,
                href=remoto.href,
                nome=remoto.nome,
                tipo=remoto.tipo,
                cor=remoto.cor,
                somente_leitura=bool(remoto.read_only),
                sincronizado_em=sincronizado,
            )
    return CalendarsRepo.list_completos(conn)


def garantir_calendarios(
    conn: sqlite3.Connection, settings, *, forcar: bool = False
) -> list[sqlite3.Row]:
    existentes = CalendarsRepo.list_completos(conn)
    if forcar or not existentes:
        return sincronizar_calendarios(conn, settings)
    return existentes


def resolver_calendario(
    conn: sqlite3.Connection,
    settings,
    calendar_id: str,
    tipo: str,
) -> sqlite3.Row:
    garantir_calendarios(conn, settings)
    linha = CalendarsRepo.get_calendar(conn, calendar_id)
    if linha is None or linha["tipo"] != tipo:
        raise NotFound(CALENDARIO_NAO_ENCONTRADO, details={"id": calendar_id})
    return linha


def alias_ou_none(
    linha: sqlite3.Row, aliases: dict[str, str] | None = None
) -> str | None:
    return alias_do_calendario(linha, aliases)


def calendarios_permitidos(
    conn: sqlite3.Connection,
    settings,
    ctx: RequestContext,
    recurso: str,
    acao: str = "read",
) -> list[tuple[sqlite3.Row, str]]:
    linhas = garantir_calendarios(conn, settings)
    saida: list[tuple[sqlite3.Row, str]] = []
    for tipo in ("calendar", "reminders"):
        if tipo == "reminders" and recurso != "reminders":
            continue
        if tipo == "calendar" and recurso != "events":
            continue
        for linha in linhas:
            if linha["tipo"] != tipo:
                continue
            alias = alias_do_calendario(linha, settings.aliases)
            if alias is None:
                continue
            if recurso_do_alias(alias) != recurso:
                continue
            if token_tem_escopo(ctx.token, f"{recurso}:{alias}:{acao}"):
                saida.append((linha, alias))
    return saida


def linha_fresca(linha: sqlite3.Row) -> bool:
    carimbo = linha["sincronizado_em"] if "sincronizado_em" in linha.keys() else None
    if not carimbo:
        return False
    try:
        quando = de_ts(str(carimbo))
    except (TypeError, ValueError):
        return False
    return (datetime.now(UTC) - quando).total_seconds() < CACHE_TTL_S


def atualizar_carimbo_calendario(
    conn: sqlite3.Connection, linha: sqlite3.Row, quando: str | None = None
) -> None:
    CalendarsRepo.upsert_calendar(
        conn,
        calendar_id=linha["calendar_id"],
        href=linha["href"],
        nome=linha["nome"],
        tipo=linha["tipo"],
        cor=linha["cor"],
        somente_leitura=bool(linha["somente_leitura"]),
        sincronizado_em=quando or agora_utc(),
    )


def garantir_cache_calendario(
    conn: sqlite3.Connection, settings, linha: sqlite3.Row
) -> None:
    if linha_fresca(linha):
        return
    with _lock_calendario(linha["calendar_id"]):
        atual = CalendarsRepo.get_calendar(conn, linha["calendar_id"])
        if atual is not None and linha_fresca(atual):
            return
        sincronizar(conn, settings, linha["href"])
        atualizar_carimbo_calendario(conn, linha)


def reler_recurso(
    settings,
    conn: sqlite3.Connection,
    calendar_href: str,
    href: str,
    *,
    recurso_id: str | None = None,
    uid: str | None = None,
) -> RecursoBaixado:
    """Leitura de conferência depois do PUT; falhou, vira 503 pendente."""
    try:
        baixados = caldav.multiget(settings, conn, calendar_href, [href])
    except AppError as exc:
        raise ConfirmacaoPendente(
            details={"id": recurso_id, "uid": uid}
        ) from exc
    for item in baixados:
        if item.href == href and item.raw:
            return item
    raise ConfirmacaoPendente(details={"id": recurso_id, "uid": uid})


def gravar_cache_escrita(
    conn: sqlite3.Connection,
    calendario: sqlite3.Row,
    *,
    href: str,
    kind: str,
    raw: bytes,
    uid: str,
    etag: str | None,
) -> str:
    """Atualiza o cache com o recurso recém-escrito e devolve o resource_id."""
    rid = ResourcesRepo.upsert_resource(
        conn,
        calendar_id=calendario["calendar_id"],
        href=href,
        kind=kind,
        raw_ics=raw,
        uid=uid,
        etag=etag,
    )
    atualizar_carimbo_calendario(conn, calendario)
    return rid


def href_novo(calendar_href: str, uid: str) -> str:
    base = calendar_href if calendar_href.endswith("/") else calendar_href + "/"
    return base + uid + ".ics"


# --- idempotência --------------------------------------------------------
def iniciar_idempotencia(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    chave: str,
    rota: str,
    body_hash: str,
) -> tuple[int, Any] | None:
    """Reserva a chave; devolve (status, data) em replay ou None se livre."""
    if ctx.token is None:
        raise AppError("TOKEN_INVALIDO")
    reserva = IdempotencyRepo.reservar(
        conn,
        chave=chave,
        token_id=ctx.token.token_id,
        rota=rota,
        body_hash=body_hash,
    )
    if reserva.estado == "conflitante":
        raise AppError(IDEMPOTENCIA_CONFLITANTE)
    if reserva.estado == "em_voo":
        raise AppError(IDEMPOTENCIA_EM_VOO)
    if reserva.estado == "replay":
        return _resolver_replay(ctx, reserva)
    return None


def _resolver_replay(ctx: RequestContext, reserva) -> tuple[int, Any]:
    bruto = reserva.resposta_json
    if not bruto:
        exc = AppError(CONFIRMACAO_PENDENTE)
        exc.headers["Idempotent-Replay"] = "true"
        raise exc
    try:
        corpo = json.loads(bruto)
    except (TypeError, ValueError):
        exc = AppError(CONFIRMACAO_PENDENTE)
        exc.headers["Idempotent-Replay"] = "true"
        raise exc
    if isinstance(corpo, dict) and corpo.get("ok") is False:
        erro = corpo.get("error") or {}
        exc = AppError(
            str(erro.get("code") or CONFIRMACAO_PENDENTE),
            details=erro.get("details"),
            message=erro.get("message"),
        )
        exc.headers["Idempotent-Replay"] = "true"
        raise exc
    ctx.response_headers["Idempotent-Replay"] = "true"
    if isinstance(corpo, dict):
        if corpo.get("meta") is not None:
            ctx.response_meta = corpo["meta"]
        return int(corpo.get("status") or reserva.status or 200), corpo.get("data")
    return int(reserva.status or 200), corpo


def concluir_sucesso_idempotencia(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    chave: str,
    rota: str,
    status: int,
    data: Any,
    meta: dict | None = None,
) -> None:
    IdempotencyRepo.concluir(
        conn,
        chave=chave,
        token_id=ctx.token.token_id if ctx.token else "",
        rota=rota,
        status=status,
        resposta_json={"status": status, "data": data, "meta": meta},
    )


def concluir_erro_idempotencia(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    chave: str,
    rota: str,
    exc: AppError,
) -> None:
    erro: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.details is not None:
        erro["details"] = exc.details
    corpo = {"ok": False, "status": exc.status, "error": erro}
    IdempotencyRepo.concluir(
        conn,
        chave=chave,
        token_id=ctx.token.token_id if ctx.token else "",
        rota=rota,
        status=exc.status,
        resposta_json=corpo,
    )


def liberar_idempotencia(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    chave: str,
    rota: str,
) -> None:
    if ctx.token is None:
        return
    IdempotencyRepo.liberar(
        conn, chave=chave, token_id=ctx.token.token_id, rota=rota
    )


def rodar_idempotente(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    chave: str,
    rota: str,
    body_hash: str,
    operacao: Callable[[], tuple[int, Any]],
) -> tuple[int, Any]:
    replay = iniciar_idempotencia(conn, ctx, chave=chave, rota=rota, body_hash=body_hash)
    if replay is not None:
        return replay
    try:
        status, data = operacao()
    except AppError as exc:
        if exc.code in _CHAVES_LIVRES:
            liberar_idempotencia(conn, ctx, chave=chave, rota=rota)
        else:
            concluir_erro_idempotencia(conn, ctx, chave=chave, rota=rota, exc=exc)
        raise
    concluir_sucesso_idempotencia(
        conn, ctx, chave=chave, rota=rota, status=status, data=data, meta=ctx.response_meta
    )
    return status, data


# --- auditoria -----------------------------------------------------------
def abrir_auditoria_escrita(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    acao: str,
    recurso_tipo: str,
    recurso_id: str | None = None,
    calendar_id: str | None = None,
    alias: str | None = None,
    uid: str | None = None,
    antes: Any = None,
    depois: Any = None,
    idempotency_key: str | None = None,
) -> int:
    token = ctx.token
    return AuditRepo.registrar_pending(
        conn,
        categoria="escrita",
        acao=acao,
        request_id=ctx.request_id,
        token_id=token.token_id if token else None,
        agente=token.agente if token else None,
        recurso_tipo=recurso_tipo,
        recurso_id=recurso_id,
        calendar_id=calendar_id,
        alias=alias,
        uid=uid,
        antes=antes,
        depois=depois,
        resultado="pending",
        idempotency_key=idempotency_key,
    )


def fechar_auditoria(
    conn: sqlite3.Connection,
    audit_id: int,
    *,
    resultado: str,
    http_status: int | None = None,
    etag: str | None | object = _NAO_ENVIADO,
    erro_codigo: str | None | object = _NAO_ENVIADO,
    apple_status: int | None | object = _NAO_ENVIADO,
    duracao_ms: int | None | object = _NAO_ENVIADO,
    depois: Any = _NAO_ENVIADO,
) -> None:
    opcionais: dict[str, Any] = {}
    if etag is not _NAO_ENVIADO:
        opcionais["etag"] = etag
    if erro_codigo is not _NAO_ENVIADO:
        opcionais["erro_codigo"] = erro_codigo
    if apple_status is not _NAO_ENVIADO:
        opcionais["apple_status"] = apple_status
    if duracao_ms is not _NAO_ENVIADO:
        opcionais["duracao_ms"] = duracao_ms
    if depois is not _NAO_ENVIADO:
        opcionais["depois"] = depois
    try:
        AuditRepo.fechar_resultado(
            conn,
            audit_id,
            resultado=resultado,
            http_status=http_status,
            **opcionais,
        )
    except sqlite3.Error:
        log.exception("falha ao fechar auditoria audit_id=%s", audit_id)


def registrar_leitura(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    acao: str,
    resultado: str,
    http_status: int,
    detalhe: str | None = None,
) -> None:
    try:
        AuditRepo.registrar_pending(
            conn,
            categoria="leitura",
            acao=acao,
            request_id=ctx.request_id,
            token_id=ctx.token.token_id if ctx.token else None,
            agente=ctx.token.agente if ctx.token else None,
            resultado=resultado,
            http_status=http_status,
            erro_codigo=detalhe,
        )
    except sqlite3.Error:
        log.debug("leitura não auditada", exc_info=False)


def registrar_falha_auth(
    conn: sqlite3.Connection, request_id: str, motivo: str, http_status: int = 401
) -> None:
    try:
        AuditRepo.registrar_pending(
            conn,
            categoria="autenticacao",
            acao="auth.falha",
            request_id=request_id,
            resultado="failed",
            http_status=http_status,
            erro_codigo=motivo,
        )
    except sqlite3.Error:
        log.debug("falha de autenticação não auditada", exc_info=False)


def duracao_ms_desde(inicio: float) -> int:
    return max(0, int((time.monotonic() - inicio) * 1000))


def snapshot_evento(row: dict[str, Any]) -> dict[str, Any]:
    """Snapshot restrito guardado no audit (inclui nota; API filtra no F11)."""
    return {
        "title": row.get("title"),
        "start": row.get("start"),
        "end": row.get("end"),
        "all_day": row.get("all_day"),
        "location": row.get("location"),
        "notes": row.get("notes"),
        "status": row.get("status"),
        "recurrence": row.get("recurrence"),
        "uid": row.get("uid"),
        "calendar_id": row.get("calendar_id"),
    }


def snapshot_lembrete(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": row.get("title"),
        "start": row.get("due"),
        "end": None,
        "due": row.get("due"),
        "completed": row.get("completed"),
        "completed_at": row.get("completed_at"),
        "notes": row.get("notes"),
        "priority": row.get("priority"),
        "uid": row.get("uid"),
        "list_id": row.get("list_id"),
    }


def consumir_limite(ctx: RequestContext, categoria: str) -> None:
    """Aplica o token bucket no limiter do servidor, ou num global de fallback."""
    from agenda.errors import RateLimited

    por_minuto, burst = LIMITES[categoria]
    limiter = ctx.limiter
    if limiter is None:
        global _FALLBACK_LIMITER
        try:
            _FALLBACK_LIMITER
        except NameError:
            from agenda.ratelimit import RateLimiter

            _FALLBACK_LIMITER = RateLimiter()
        limiter = _FALLBACK_LIMITER
    chave = ctx.token.token_id if ctx.token is not None else "anon"
    permitido, retry, restantes = limiter.consumir(
        chave, categoria, por_minuto=por_minuto, burst=burst
    )
    if not permitido:
        exc = RateLimited(LIMITE_REQUISICOES)
        exc.headers["Retry-After"] = str(retry)
        exc.headers["X-RateLimit-Remaining"] = "0"
        raise exc
    ctx.response_headers["X-RateLimit-Remaining"] = str(max(0, restantes))
