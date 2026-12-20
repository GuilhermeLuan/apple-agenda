"""Rotas de lembretes (VTODO): GET, POST e POST /{id}/complete."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from datetime import date, datetime, time as _time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from agenda import caldav
from agenda.aliases import (
    alias_do_calendario,
    exigir_escopo,
    token_tem_escopo,
)
from agenda.caldav import AppleNaoEncontrado, ConfirmacaoPendente, PrecondicaoFalhou
from agenda.errors import (
    CALENDARIO_NAO_ENCONTRADO,
    ERRO_INTERNO,
    FUSO_INVALIDO,
    LEMBRETE_NAO_ENCONTRADO,
    PARAMETROS_OBRIGATORIOS,
    PRECONDICAO_FALHOU,
    REQUISICAO_INVALIDA,
    RESULTADO_MUITO_GRANDE,
    VALIDACAO_FALHOU,
    AppError,
    Forbidden,
    NotFound,
    ValidationError,
)
from agenda.lembretes import (
    LembreteICS,
    concluir_lembrete_bytes,
    gerar_lembrete,
    parse_lembrete,
    parse_lembretes,
)
from agenda.router import RequestContext
from agenda.services import (
    abrir_auditoria_escrita,
    calendarios_permitidos,
    duracao_ms_desde,
    fechar_auditoria,
    garantir_cache_calendario,
    gravar_cache_escrita,
    href_novo,
    reler_recurso,
    resolver_calendario,
    rodar_idempotente,
    snapshot_lembrete,
)
from agenda.storage.db import connect
from agenda.storage.repo import (
    CalendarsRepo,
    ResourcesRepo,
    resource_id,
)
from agenda.timezones import UTC
from agenda.validacao import (
    corpo_canonico_hash,
    exigir_objeto,
    invalido,
    ler_json_corpo,
    parse_data_hora,
    query_permitida,
    validar_chaves,
    validar_idempotency_key,
    validar_notas,
    validar_prioridade,
    validar_titulo,
    validar_tz,
)

log = logging.getLogger("agenda.reminders")
log.addHandler(logging.NullHandler())

MAX_BYTES = 1024 * 1024
SCOPES_READ = ("reminders:lembretes:read",)
SCOPES_CREATE = ("reminders:lembretes:create",)
SCOPES_UPDATE = ("reminders:lembretes:update",)


def registrar(router) -> None:
    router.add("GET", "/v1/reminders", listar, scopes=SCOPES_READ)
    router.add("POST", "/v1/reminders", criar, scopes=SCOPES_CREATE)
    router.add(
        "POST",
        "/v1/reminders/{id}/complete",
        concluir,
        scopes=SCOPES_UPDATE,
    )


def _serial_utc(valor: date | datetime) -> str:
    if isinstance(valor, datetime):
        return valor.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return valor.isoformat()


def _serial_local(valor: date | datetime, fuso: ZoneInfo) -> str:
    if isinstance(valor, datetime):
        return valor.astimezone(fuso).isoformat()
    return valor.isoformat()


def _item_lembrete(
    lembrete: LembreteICS,
    recurso_id: str,
    recurso: sqlite3.Row,
    list_id: str,
    fuso: ZoneInfo,
    *,
    etag: str | None = None,
) -> dict[str, Any]:
    due = lembrete.due_utc
    return {
        "id": recurso_id,
        "uid": lembrete.uid,
        "list_id": list_id,
        "title": lembrete.titulo,
        "due": _serial_utc(due) if due is not None else None,
        "due_local": _serial_local(due, fuso) if due is not None else None,
        "completed": bool(lembrete.completed),
        "completed_at": (
            _serial_utc(lembrete.completed_at)
            if lembrete.completed and lembrete.completed_at is not None
            else None
        ),
        "notes": lembrete.nota if lembrete.nota else None,
        "priority": int(lembrete.prioridade),
        "revision": recurso["etag"] if etag is None else etag,
    }


# --- GET /v1/reminders ---------------------------------------------------
def listar(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    q = query_permitida(ctx, ("list_id", "tz", "limit"))
    tz_nome, fuso = validar_tz(q.get("tz"), ctx.settings.fuso_padrao)
    limite = 100
    if q.get("limit") is not None:
        bruto = str(q["limit"])
        if not bruto.isdigit() or not 1 <= int(bruto) <= 500:
            raise invalido("limit", "deve ser inteiro de 1 a 500")
        limite = int(bruto)

    conn = connect(ctx.settings.db_path)
    try:
        list_id = q.get("list_id")
        if list_id is not None:
            linha = resolver_calendario(conn, ctx.settings, list_id, "reminders")
            alias = alias_do_calendario(linha, ctx.settings.aliases)
            if alias is None:
                raise NotFound(CALENDARIO_NAO_ENCONTRADO, details={"id": list_id})
            exigir_escopo(ctx, "reminders", alias, "read")
            selecionados = [(linha, alias)]
        else:
            selecionados = calendarios_permitidos(conn, ctx.settings, ctx, "reminders", "read")

        itens: list[tuple[tuple, dict[str, Any]]] = []
        for linha, _alias in selecionados:
            garantir_cache_calendario(conn, ctx.settings, linha)
            atual = CalendarsRepo.get_calendar(conn, linha["calendar_id"]) or linha
            for recurso in ResourcesRepo.list_resources(conn, linha["calendar_id"]):
                if recurso["kind"] != "VTODO":
                    continue
                try:
                    lembretes = parse_lembretes(bytes(recurso["raw_ics"]), fuso=fuso)
                except AppError:
                    log.warning("VTODO ilegivel id=%s", recurso["resource_id"])
                    continue
                for lembrete in lembretes:
                    if lembrete.completed:
                        continue
                    item = _item_lembrete(
                        lembrete, recurso["resource_id"], recurso,
                        atual["calendar_id"], fuso,
                    )
                    due = lembrete.due_utc
                    if due is None:
                        chave = (1, datetime.min.replace(tzinfo=UTC))
                    elif isinstance(due, datetime):
                        chave = (0, due.astimezone(UTC))
                    else:
                        chave = (0, datetime.combine(due, _time.min, tzinfo=UTC))
                    itens.append((chave, item))
    finally:
        conn.close()

    itens.sort(key=lambda par: (par[0], par[1]["id"]))
    total = len(itens)
    pagina = [item for _chave, item in itens[:limite]]
    data = {"items": pagina, "count": len(pagina)}
    ctx.response_meta = {"total": total, "has_more": total > limite}
    if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise AppError(RESULTADO_MUITO_GRANDE)
    return 200, data


# --- POST /v1/reminders --------------------------------------------------
def criar(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    chave = validar_idempotency_key(ctx.headers.get("idempotency-key"))
    dados = exigir_objeto(ler_json_corpo(ctx))
    body_hash = corpo_canonico_hash(dados)
    conn = connect(ctx.settings.db_path)
    try:
        return rodar_idempotente(
            conn,
            ctx,
            chave=chave,
            rota="/v1/reminders",
            body_hash=body_hash,
            operacao=lambda: _criar_operacao(conn, ctx, dados, chave),
        )
    finally:
        conn.close()


def _criar_operacao(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    dados: dict[str, Any],
    chave: str,
) -> tuple[int, Any]:
    validar_chaves(
        dados,
        permitidas=("list_id", "title", "due", "notes", "priority"),
        obrigatorias=("title",),
    )
    titulo = validar_titulo(dados.get("title"), "title")
    notas = validar_notas(dados.get("notes"), "notes")
    prioridade = (
        validar_prioridade(dados.get("priority"), "priority")
        if "priority" in dados and dados.get("priority") is not None
        else 0
    )
    due: datetime | None = None
    if dados.get("due") is not None:
        valor, dia_inteiro = parse_data_hora(dados.get("due"), "due", aceitar_data=False)
        if not isinstance(valor, datetime) or dia_inteiro:
            raise AppError(FUSO_INVALIDO)
        due = valor

    list_id = dados.get("list_id")
    if list_id is not None:
        if not isinstance(list_id, str) or not list_id:
            raise invalido("list_id", "deve ser texto")
        calendario = resolver_calendario(conn, ctx.settings, list_id, "reminders")
    else:
        from agenda.services import garantir_calendarios

        linhas = [
            linha for linha in garantir_calendarios(conn, ctx.settings)
            if linha["tipo"] == "reminders" and alias_do_calendario(linha, ctx.settings.aliases) is not None
        ]
        if len(linhas) != 1:
            raise AppError(PARAMETROS_OBRIGATORIOS, details={"campos": ["list_id"]})
        calendario = linhas[0]

    alias = alias_do_calendario(calendario, ctx.settings.aliases)
    if alias is None:
        raise NotFound(CALENDARIO_NAO_ENCONTRADO, details={"id": calendario["calendar_id"]})
    exigir_escopo(ctx, "reminders", alias, "create")

    uid = str(uuid.uuid4()).upper()
    href = href_novo(calendario["href"], uid)
    rid = resource_id(href, "VTODO")
    fuso_padrao = ZoneInfo(ctx.settings.fuso_padrao)
    lembrete = LembreteICS(
        uid=uid,
        titulo=titulo,
        due_utc=due,
        completed=False,
        completed_at=None,
        nota=notas,
        prioridade=prioridade,
    )
    gerado = gerar_lembrete(lembrete, fuso=fuso_padrao)
    _conferir_lembrete(parse_lembrete(gerado, fuso=fuso_padrao), lembrete)

    inicio_relogio = time.monotonic()
    previsto = {
        "title": titulo,
        "start": _serial_utc(due) if due is not None else None,
        "end": None,
        "due": _serial_utc(due) if due is not None else None,
        "completed": False,
        "completed_at": None,
        "notes": notas or None,
        "priority": prioridade,
        "uid": uid,
        "list_id": calendario["calendar_id"],
    }
    audit_id = abrir_auditoria_escrita(
        conn,
        ctx,
        acao="reminder.create",
        recurso_tipo="reminder",
        recurso_id=rid,
        calendar_id=calendario["calendar_id"],
        alias=alias,
        uid=uid,
        antes=None,
        depois=previsto,
        idempotency_key=chave,
    )

    try:
        etag_put = caldav.put_recurso(
            ctx.settings, conn, href, gerado, if_none_match=True
        )
    except AppleNaoEncontrado:
        fechar_auditoria(
            conn, audit_id, resultado="failed", http_status=404,
            erro_codigo=CALENDARIO_NAO_ENCONTRADO,
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise NotFound(
            CALENDARIO_NAO_ENCONTRADO, details={"id": calendario["calendar_id"]}
        ) from None
    except PrecondicaoFalhou:
        fechar_auditoria(
            conn, audit_id, resultado="failed", http_status=412,
            erro_codigo=PRECONDICAO_FALHOU,
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise AppError(PRECONDICAO_FALHOU, details={"motivo": "uid"}) from None
    except ConfirmacaoPendente as exc:
        fechar_auditoria(
            conn, audit_id, resultado="unknown", http_status=503,
            erro_codigo="CONFIRMACAO_PENDENTE",
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise ConfirmacaoPendente(details={"id": rid, "uid": uid}) from exc
    except AppError as exc:
        fechar_auditoria(
            conn, audit_id, resultado="failed", http_status=exc.status,
            erro_codigo=exc.code,
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise
    except Exception as exc:
        log.exception("falha inesperada no PUT de lembrete request_id=%s", ctx.request_id)
        fechar_auditoria(
            conn, audit_id, resultado="unknown", http_status=503,
            erro_codigo="CONFIRMACAO_PENDENTE",
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise ConfirmacaoPendente(details={"id": rid, "uid": uid}) from exc

    try:
        baixado = reler_recurso(
            ctx.settings, conn, calendario["href"], href,
            recurso_id=rid, uid=uid,
        )
    except ConfirmacaoPendente:
        fechar_auditoria(
            conn, audit_id, resultado="unknown", http_status=503,
            erro_codigo="CONFIRMACAO_PENDENTE",
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise

    try:
        lido = parse_lembrete(baixado.raw, fuso=fuso_padrao)
        _conferir_lembrete(lido, lembrete)
    except Exception as exc:
        fechar_auditoria(
            conn, audit_id, resultado="unknown", http_status=503,
            erro_codigo="CONFIRMACAO_PENDENTE",
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise ConfirmacaoPendente(details={"id": rid, "uid": uid}) from exc

    etag_final = baixado.etag or etag_put
    rid = gravar_cache_escrita(
        conn,
        calendario,
        href=href,
        kind="VTODO",
        raw=baixado.raw,
        uid=uid,
        etag=etag_final,
    )
    recurso_cache = ResourcesRepo.get_resource_por_id(conn, rid)
    item = _item_lembrete(
        lido, rid, recurso_cache, calendario["calendar_id"], fuso_padrao,
        etag=etag_final,
    )
    fechar_auditoria(
        conn, audit_id, resultado="success", http_status=201,
        etag=etag_final, duracao_ms=duracao_ms_desde(inicio_relogio),
        depois=snapshot_lembrete(item),
    )
    ctx.response_headers["Location"] = f"/v1/reminders/{rid}"
    return 201, item


def _conferir_lembrete(lido: LembreteICS, esperado: LembreteICS) -> None:
    def normal(valor):
        if isinstance(valor, datetime):
            return valor.astimezone(UTC)
        return valor

    if (
        lido.uid != esperado.uid
        or lido.titulo != esperado.titulo
        or normal(lido.due_utc) != normal(esperado.due_utc)
        or lido.nota != esperado.nota
        or int(lido.prioridade) != int(esperado.prioridade)
    ):
        raise ValueError("campos divergentes no lembrete")


# --- POST /v1/reminders/{id}/complete ------------------------------------
def concluir(
    ctx: RequestContext, params: dict[str, str]
) -> tuple[int, Any]:
    corpo = ler_json_corpo(ctx, obrigatorio=False)
    if corpo is None:
        corpo = {}
    if not isinstance(corpo, dict) or corpo:
        raise ValidationError(
            VALIDACAO_FALHOU,
            details={"campos": [{"campo": "corpo", "motivo": "deve ser objeto vazio"}]},
        )
    pedido = params.get("id", "")
    if (
        not pedido.startswith("rem_")
        or "/" in pedido
        or "\\" in pedido
        or any(ord(c) < 32 for c in pedido)
    ):
        raise NotFound(LEMBRETE_NAO_ENCONTRADO, details={"id": pedido})

    fuso = ZoneInfo(ctx.settings.fuso_padrao)
    conn = connect(ctx.settings.db_path)
    try:
        selecionados = calendarios_permitidos(
            conn, ctx.settings, ctx, "reminders", "update"
        )
        recurso = ResourcesRepo.get_resource_por_id(conn, pedido)
        if recurso is None or recurso["kind"] != "VTODO":
            for linha, _alias in selecionados:
                garantir_cache_calendario(conn, ctx.settings, linha)
            recurso = ResourcesRepo.get_resource_por_id(conn, pedido)
        if recurso is None or recurso["kind"] != "VTODO":
            raise NotFound(LEMBRETE_NAO_ENCONTRADO, details={"id": pedido})
        calendario = CalendarsRepo.get_calendar(conn, recurso["calendar_id"])
        alias = alias_do_calendario(calendario, ctx.settings.aliases) if calendario is not None else None
        if calendario is None or alias is None:
            raise NotFound(LEMBRETE_NAO_ENCONTRADO, details={"id": pedido})
        if not token_tem_escopo(ctx.token, f"reminders:{alias}:update"):
            raise NotFound(LEMBRETE_NAO_ENCONTRADO, details={"id": pedido})
        exigir_escopo(ctx, "reminders", alias, "update")

        try:
            lembrete = parse_lembrete(bytes(recurso["raw_ics"]), fuso=fuso)
        except AppError:
            raise ValidationError(VALIDACAO_FALHOU) from None

        if lembrete.completed:
            item = _item_lembrete(
                lembrete, recurso["resource_id"], recurso,
                calendario["calendar_id"], fuso,
            )
            ctx.response_meta = {"already_completed": True}
            return 200, item

        inicio_relogio = time.monotonic()
        antes = _item_lembrete(
            lembrete, recurso["resource_id"], recurso,
            calendario["calendar_id"], fuso,
        )
        agora = datetime.now(UTC).replace(microsecond=0)
        novo_raw = concluir_lembrete_bytes(
            bytes(recurso["raw_ics"]), agora=agora, fuso=fuso
        )
        conferido = parse_lembrete(novo_raw, fuso=fuso)
        if not conferido.completed or conferido.completed_at is None:
            raise AppError(ERRO_INTERNO)

        audit_id = abrir_auditoria_escrita(
            conn,
            ctx,
            acao="reminder.complete",
            recurso_tipo="reminder",
            recurso_id=recurso["resource_id"],
            calendar_id=calendario["calendar_id"],
            alias=alias,
            uid=lembrete.uid,
            antes=snapshot_lembrete(antes),
            depois=None,
            idempotency_key=None,
        )
        try:
            etag_put = caldav.put_recurso(
                ctx.settings,
                conn,
                recurso["href"],
                novo_raw,
                etag=recurso["etag"],
            )
        except AppleNaoEncontrado:
            fechar_auditoria(
                conn, audit_id, resultado="failed", http_status=404,
                erro_codigo=LEMBRETE_NAO_ENCONTRADO,
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise NotFound(LEMBRETE_NAO_ENCONTRADO, details={"id": pedido}) from None
        except PrecondicaoFalhou:
            fechar_auditoria(
                conn, audit_id, resultado="failed", http_status=412,
                erro_codigo=PRECONDICAO_FALHOU,
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise AppError(PRECONDICAO_FALHOU, details={"motivo": "etag"}) from None
        except ConfirmacaoPendente as exc:
            fechar_auditoria(
                conn, audit_id, resultado="unknown", http_status=503,
                erro_codigo="CONFIRMACAO_PENDENTE",
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise ConfirmacaoPendente(
                details={"id": recurso["resource_id"], "uid": lembrete.uid}
            ) from exc
        except AppError as exc:
            fechar_auditoria(
                conn, audit_id, resultado="failed", http_status=exc.status,
                erro_codigo=exc.code,
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise
        except Exception as exc:
            log.exception("falha inesperada no PUT de conclusão request_id=%s", ctx.request_id)
            fechar_auditoria(
                conn, audit_id, resultado="unknown", http_status=503,
                erro_codigo="CONFIRMACAO_PENDENTE",
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise ConfirmacaoPendente(
                details={"id": recurso["resource_id"], "uid": lembrete.uid}
            ) from exc

        try:
            baixado = reler_recurso(
                ctx.settings, conn, calendario["href"], recurso["href"],
                recurso_id=recurso["resource_id"], uid=lembrete.uid,
            )
            lido = parse_lembrete(baixado.raw, fuso=fuso)
            if not lido.completed or lido.completed_at is None:
                raise ValueError("leitura de volta não concluiu")
            if lido.completed_at.astimezone(UTC) != agora.astimezone(UTC):
                raise ValueError("completed_at divergente")
        except ConfirmacaoPendente:
            fechar_auditoria(
                conn, audit_id, resultado="unknown", http_status=503,
                erro_codigo="CONFIRMACAO_PENDENTE",
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise
        except Exception as exc:
            fechar_auditoria(
                conn, audit_id, resultado="unknown", http_status=503,
                erro_codigo="CONFIRMACAO_PENDENTE",
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise ConfirmacaoPendente(
                details={"id": recurso["resource_id"], "uid": lembrete.uid}
            ) from exc

        etag_final = baixado.etag or etag_put
        rid = gravar_cache_escrita(
            conn,
            calendario,
            href=recurso["href"],
            kind="VTODO",
            raw=baixado.raw,
            uid=lembrete.uid,
            etag=etag_final,
        )
        recurso_cache = ResourcesRepo.get_resource_por_id(conn, rid)
        item = _item_lembrete(
            lido, rid, recurso_cache, calendario["calendar_id"], fuso,
            etag=etag_final,
        )
        fechar_auditoria(
            conn, audit_id, resultado="success", http_status=200,
            etag=etag_final, duracao_ms=duracao_ms_desde(inicio_relogio),
            depois=snapshot_lembrete(item),
        )
        ctx.response_meta = {"already_completed": False}
        return 200, item
    finally:
        conn.close()
