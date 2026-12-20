"""Rotas de eventos: GET /v1/events, GET /v1/events/{id} e POST /v1/events."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import uuid
from datetime import date, datetime, time as _time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from agenda import caldav
from agenda.aliases import (
    alias_do_calendario,
    exigir_escopo,
    token_tem_escopo,
)
from agenda.caldav import (
    AppleNaoEncontrado,
    ConfirmacaoPendente,
    PrecondicaoFalhou,
)
from agenda.errors import (
    CALENDARIO_NAO_ENCONTRADO,
    ERRO_INTERNO,
    EVENTO_NAO_ENCONTRADO,
    FUSO_INVALIDO,
    JANELA_EXCEDIDA,
    PRECONDICAO_FALHOU,
    RECORRENCIA_NAO_SUPORTADA,
    REQUISICAO_INVALIDA,
    RESULTADO_MUITO_GRANDE,
    RRULE_NAO_SUPORTADA,
    VALIDACAO_FALHOU,
    AppError,
    Forbidden,
    NotFound,
    ValidationError,
)
from agenda.handlers.calendars import SCOPES as SCOPES_READ
from agenda.ics import EventoICS, gerar_evento, parse_eventos
from agenda.recurrence import (
    Ocorrencia,
    RruleNaoSuportada,
    expandir,
    validar_rrule,
)
from agenda.router import RequestContext
from agenda.services import (
    abrir_auditoria_escrita,
    calendarios_permitidos,
    consumir_limite,
    duracao_ms_desde,
    fechar_auditoria,
    garantir_cache_calendario,
    gravar_cache_escrita,
    href_novo,
    reler_recurso,
    resolver_calendario,
    rodar_idempotente,
    snapshot_evento,
)
from agenda.storage.db import connect
from agenda.storage.repo import (
    CalendarsRepo,
    ResourcesRepo,
    agora_utc,
    de_ts,
    resource_id,
    transacao,
)
from agenda.timezones import UTC
from icalendar.prop import vRecur
from agenda.validacao import (
    corpo_canonico_hash,
    exigir_objeto,
    invalido,
    ler_json_corpo,
    parse_data,
    parse_data_hora,
    query_obrigatoria,
    query_permitida,
    validar_bool,
    validar_chaves,
    validar_idempotency_key,
    validar_local,
    validar_notas,
    validar_titulo,
    validar_tz,
)

log = logging.getLogger("agenda.events")
log.addHandler(logging.NullHandler())

MAX_OCORRENCIAS = 1000
MAX_BYTES = 1024 * 1024
_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SUFIXO = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})Z)?$")

SCOPES_CREATE = (
    "events:pessoal:create",
    "events:trabalho:create",
    "events:faculdade:create",
    "events:estudos:create",
)


def registrar(router) -> None:
    router.add("GET", "/v1/events", listar, scopes=SCOPES_READ)
    router.add("GET", "/v1/events/{id}", obter, scopes=SCOPES_READ)
    router.add("POST", "/v1/events", criar, scopes=SCOPES_CREATE)


# --- serialização --------------------------------------------------------
def _sufixo_id(valor: date | datetime) -> str:
    if isinstance(valor, datetime):
        return valor.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return valor.strftime("%Y%m%d")


def _serial_utc(valor: date | datetime) -> str:
    if isinstance(valor, datetime):
        return valor.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return valor.isoformat()


def _serial_local(valor: date | datetime, tz: ZoneInfo) -> str:
    if isinstance(valor, datetime):
        return valor.astimezone(tz).isoformat()
    return valor.isoformat()


def _texto_ou_none(valor: str | None) -> str | None:
    if valor is None:
        return None
    texto = str(valor)
    return texto if texto else None


def _status(valor: str | None) -> str:
    return (valor or "confirmed").strip().lower() or "confirmed"


def _nome_tz_do_valor(valor: datetime | date) -> str | None:
    if not isinstance(valor, datetime) or valor.tzinfo is None:
        return None
    chave = getattr(valor.tzinfo, "key", None)
    if isinstance(chave, str):
        return chave
    return None


def _esta_fresco(linha) -> bool:
    from agenda.services import linha_fresca

    return linha_fresca(linha)


# --- GET /v1/events ------------------------------------------------------
def listar(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    q = query_permitida(ctx, ("from", "to", "tz", "calendar_id"))
    query_obrigatoria(q, ("from", "to"))
    de = parse_data(str(q["from"]), "from")
    ate = parse_data(str(q["to"]), "to")
    if de > ate:
        raise AppError(REQUISICAO_INVALIDA)
    dias = (ate - de).days + 1
    limite = int(ctx.settings.janela_max_dias)
    if dias > limite:
        raise AppError(
            JANELA_EXCEDIDA,
            details={"from": de.isoformat(), "to": ate.isoformat(), "dias": dias},
        )
    if dias > 30:
        consumir_limite(ctx, "heavy")
    tz_nome, fuso = validar_tz(q.get("tz"), ctx.settings.fuso_padrao)
    inicio_utc = datetime.combine(de, _time.min, tzinfo=fuso).astimezone(UTC)
    fim_utc = datetime.combine(ate + timedelta(days=1), _time.min, tzinfo=fuso).astimezone(UTC)

    conn = connect(ctx.settings.db_path)
    try:
        calendar_id = q.get("calendar_id")
        if calendar_id is not None:
            if not isinstance(calendar_id, str) or not calendar_id:
                raise AppError(REQUISICAO_INVALIDA)
            linha = resolver_calendario(conn, ctx.settings, calendar_id, "calendar")
            alias = alias_do_calendario(linha)
            if alias is None:
                raise Forbidden()
            exigir_escopo(ctx, "events", alias, "read")
            selecionados = [(linha, alias)]
        else:
            selecionados = calendarios_permitidos(conn, ctx.settings, ctx, "events", "read")

        itens: list[dict[str, Any]] = []
        regras_ruins: list[dict[str, Any]] = []
        for linha, alias in selecionados:
            garantir_cache_calendario(conn, ctx.settings, linha)
            atual = CalendarsRepo.get_calendar(conn, linha["calendar_id"]) or linha
            for recurso in ResourcesRepo.list_resources(conn, linha["calendar_id"]):
                if recurso["kind"] != "VEVENT":
                    continue
                itens.extend(
                    _itens_do_recurso(
                        recurso,
                        atual,
                        de,
                        ate,
                        inicio_utc,
                        fim_utc,
                        tz_nome,
                        fuso,
                        regras_ruins,
                    )
                )
    finally:
        conn.close()

    if regras_ruins:
        raise AppError(RRULE_NAO_SUPORTADA, details={"items": regras_ruins})

    itens.sort(key=lambda item: item["start"])
    if len(itens) > MAX_OCORRENCIAS:
        raise AppError(RESULTADO_MUITO_GRANDE)
    data = {
        "window": {
            "from": de.isoformat(),
            "to": ate.isoformat(),
            "timezone": tz_nome,
        },
        "count": len(itens),
        "items": itens,
    }
    if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise AppError(RESULTADO_MUITO_GRANDE)
    return 200, data


def _itens_do_recurso(
    recurso: sqlite3.Row,
    calendario: sqlite3.Row,
    de: date,
    ate: date,
    inicio_utc: datetime,
    fim_utc: datetime,
    tz_nome: str,
    fuso: ZoneInfo,
    regras_ruins: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    bruto = bytes(recurso["raw_ics"])
    try:
        eventos = parse_eventos(bruto, fuso=fuso)
    except AppError as exc:
        if exc.code == RECORRENCIA_NAO_SUPORTADA:
            raise
        log.warning("recurso ilegivel id=%s", recurso["resource_id"])
        return []
    mestre = next((e for e in eventos if e.recurrence_id is None), None)
    if mestre is None:
        log.warning("override orfao ignorado id=%s", recurso["resource_id"])
        return []

    janela_ini = inicio_utc - timedelta(days=2)
    janela_fim = fim_utc + timedelta(days=2)
    try:
        ocorrencias = expandir(eventos, janela_ini, janela_fim)
    except RruleNaoSuportada as exc:
        regra = str((exc.details or {}).get("rule") or mestre.rrule or "")
        regras_ruins.append({"event_id": recurso["resource_id"], "rule": regra})
        return []
    except AppError as exc:
        if exc.code == RESULTADO_MUITO_GRANDE:
            raise
        log.warning("expansao falhou id=%s", recurso["resource_id"])
        return []

    saida: list[dict[str, Any]] = []
    for oc in ocorrencias:
        if isinstance(oc.inicio, datetime):
            inst = oc.inicio.astimezone(UTC)
            if not (inicio_utc <= inst < fim_utc):
                continue
        else:
            if not (de <= oc.inicio <= ate):
                continue
        saida.append(
            _item_ocorrencia(oc, recurso, calendario, mestre, tz_nome, fuso)
        )
    return saida


def _item_ocorrencia(
    oc: Ocorrencia,
    recurso: sqlite3.Row,
    calendario: sqlite3.Row,
    mestre: EventoICS,
    tz_nome: str,
    fuso: ZoneInfo,
) -> dict[str, Any]:
    rid = recurso["resource_id"]
    if mestre.rrule and oc.recurrence_id is not None:
        identificador = f"{rid}_{_sufixo_id(oc.recurrence_id)}"
        recorrencia = {
            "rule": mestre.rrule,
            "series_id": rid,
            "occurrence_id": _serial_utc(oc.recurrence_id),
        }
    elif mestre.rrule:
        identificador = rid
        recorrencia = {
            "rule": mestre.rrule,
            "series_id": rid,
            "occurrence_id": None,
        }
    else:
        identificador = rid
        recorrencia = None
    return {
        "id": identificador,
        "uid": mestre.uid,
        "calendar_id": calendario["calendar_id"],
        "title": oc.titulo,
        "start": _serial_utc(oc.inicio),
        "end": _serial_utc(oc.fim),
        "start_local": _serial_local(oc.inicio, fuso),
        "end_local": _serial_local(oc.fim, fuso),
        "timezone": tz_nome,
        "all_day": bool(oc.dia_inteiro),
        "location": _texto_ou_none(oc.local),
        "notes": _texto_ou_none(oc.nota),
        "status": _status(oc.status),
        "recurrence": recorrencia,
        "revision": recurso["etag"],
        "updated_at": recurso["sincronizado_em"],
    }


# --- GET /v1/events/{id} -------------------------------------------------
def obter(ctx: RequestContext, params: dict[str, str]) -> tuple[int, Any]:
    q = query_permitida(ctx, ("tz",))
    tz_nome, fuso = validar_tz(q.get("tz"), ctx.settings.fuso_padrao)
    pedido = params.get("id", "")
    if not pedido or "/" in pedido or "\\" in pedido or any(ord(c) < 32 for c in pedido):
        raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
    if not pedido.startswith("evt_"):
        raise ValidationError(
            VALIDACAO_FALHOU,
            details={"campos": [{"campo": "id", "motivo": "formato inválido"}]},
        )
    mestre_id = pedido
    sufixo = None
    if len(pedido) > 28 and pedido[28] == "_":
        mestre_id = pedido[:28]
        sufixo = pedido[29:]
        if not _SUFIXO.match(sufixo):
            raise ValidationError(
                VALIDACAO_FALHOU,
                details={"campos": [{"campo": "id", "motivo": "formato inválido"}]},
            )

    conn = connect(ctx.settings.db_path)
    try:
        calendarios_permitidos(conn, ctx.settings, ctx, "events", "read")
        recurso = ResourcesRepo.get_resource_por_id(conn, mestre_id)
        if recurso is None or recurso["kind"] != "VEVENT":
            for linha, _alias in calendarios_permitidos(
                conn, ctx.settings, ctx, "events", "read"
            ):
                garantir_cache_calendario(conn, ctx.settings, linha)
            recurso = ResourcesRepo.get_resource_por_id(conn, mestre_id)
        if recurso is None or recurso["kind"] != "VEVENT":
            raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
        calendario = CalendarsRepo.get_calendar(conn, recurso["calendar_id"])
        alias = alias_do_calendario(calendario) if calendario is not None else None
        if (
            calendario is None
            or alias is None
            or not token_tem_escopo(ctx.token, f"events:{alias}:read")
        ):
            raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
        bruto = bytes(recurso["raw_ics"])
        try:
            eventos = parse_eventos(bruto, fuso=fuso)
        except AppError as exc:
            if exc.code == RECORRENCIA_NAO_SUPORTADA:
                raise
            raise ValidationError(VALIDACAO_FALHOU) from exc
        mestre = next((e for e in eventos if e.recurrence_id is None), None)
        if mestre is None:
            raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})

        if sufixo is not None:
            alvo = _ler_sufixo(sufixo)
            return 200, _item_por_ocorrencia(
                eventos, mestre, recurso, calendario, alvo, tz_nome, fuso, pedido
            )
        return 200, _item_mestre(mestre, recurso, calendario, tz_nome, fuso)
    finally:
        conn.close()


def _ler_sufixo(sufixo: str) -> date | datetime:
    m = _SUFIXO.match(sufixo)
    assert m is not None
    ano, mes, dia, hh, mm, ss = m.groups()
    if hh is None:
        return date(int(ano), int(mes), int(dia))
    return datetime(int(ano), int(mes), int(dia), int(hh), int(mm), int(ss), tzinfo=UTC)


def _item_mestre(
    mestre: EventoICS,
    recurso: sqlite3.Row,
    calendario: sqlite3.Row,
    tz_nome: str,
    fuso: ZoneInfo,
) -> dict[str, Any]:
    rid = recurso["resource_id"]
    recorrencia = (
        {"rule": mestre.rrule, "series_id": rid, "occurrence_id": None}
        if mestre.rrule
        else None
    )
    return {
        "id": rid,
        "uid": mestre.uid,
        "calendar_id": calendario["calendar_id"],
        "title": mestre.titulo,
        "start": _serial_utc(mestre.inicio_utc),
        "end": _serial_utc(mestre.fim_utc),
        "start_local": _serial_local(mestre.inicio_utc, fuso),
        "end_local": _serial_local(mestre.fim_utc, fuso),
        "timezone": tz_nome,
        "all_day": bool(mestre.dia_inteiro),
        "location": _texto_ou_none(mestre.local),
        "notes": _texto_ou_none(mestre.nota),
        "status": _status(mestre.status),
        "recurrence": recorrencia,
        "revision": recurso["etag"],
        "updated_at": recurso["sincronizado_em"],
    }


def _item_por_ocorrencia(
    eventos: list[EventoICS],
    mestre: EventoICS,
    recurso: sqlite3.Row,
    calendario: sqlite3.Row,
    alvo: date | datetime,
    tz_nome: str,
    fuso: ZoneInfo,
    pedido: str,
) -> dict[str, Any]:
    override = next(
        (e for e in eventos if e.recurrence_id is not None and _mesmo_valor(e.recurrence_id, alvo)),
        None,
    )
    if override is not None:
        oc = Ocorrencia(
            inicio=override.inicio_utc,
            fim=override.fim_utc,
            titulo=override.titulo,
            status=_status(override.status),
            recurrence_id=alvo,
            dia_inteiro=override.dia_inteiro,
            local=override.local,
            nota=override.nota,
            uid=override.uid,
            rrule=mestre.rrule,
        )
        item = _item_ocorrencia(oc, recurso, calendario, mestre, tz_nome, fuso)
        return item

    if isinstance(alvo, datetime):
        inicio = alvo
        fim = alvo + timedelta(seconds=1)
    else:
        inicio = datetime.combine(alvo, _time.min, tzinfo=UTC)
        fim = inicio + timedelta(days=1)
    try:
        ocs = expandir(eventos, inicio, fim)
    except RruleNaoSuportada as exc:
        regra = str((exc.details or {}).get("rule") or mestre.rrule or "")
        raise AppError(
            RRULE_NAO_SUPORTADA,
            details={"items": [{"event_id": recurso["resource_id"], "rule": regra}]},
        ) from None
    encontrada = None
    for oc in ocs:
        if oc.recurrence_id is not None and _mesmo_valor(oc.recurrence_id, alvo):
            encontrada = oc
            break
    if encontrada is None:
        raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
    return _item_ocorrencia(encontrada, recurso, calendario, mestre, tz_nome, fuso)


def _mesmo_valor(a: date | datetime, b: date | datetime) -> bool:
    if isinstance(a, datetime) and isinstance(b, datetime):
        return a.astimezone(UTC) == b.astimezone(UTC)
    if isinstance(a, datetime) or isinstance(b, datetime):
        return False
    return a == b


# --- POST /v1/events -----------------------------------------------------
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
            rota="/v1/events",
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
        permitidas=(
            "calendar_id",
            "title",
            "start",
            "end",
            "timezone",
            "all_day",
            "location",
            "notes",
            "recurrence",
        ),
        obrigatorias=("calendar_id", "title", "start", "end"),
    )
    calendar_id = dados.get("calendar_id")
    if not isinstance(calendar_id, str) or not calendar_id:
        raise invalido("calendar_id", "deve ser texto")
    titulo = validar_titulo(dados.get("title"), "title")
    all_day = (
        validar_bool(dados.get("all_day"), "all_day") if "all_day" in dados else False
    )
    tz_nome, fuso = validar_tz(dados.get("timezone"), ctx.settings.fuso_padrao)
    local = validar_local(dados.get("location"), "location")
    notas = validar_notas(dados.get("notes"), "notes")

    if all_day:
        if not isinstance(dados.get("start"), str) or not _DATA.match(dados["start"]):
            raise invalido("start", "dia inteiro exige YYYY-MM-DD")
        if not isinstance(dados.get("end"), str) or not _DATA.match(dados["end"]):
            raise invalido("end", "dia inteiro exige YYYY-MM-DD")
        inicio = parse_data(dados["start"], "start")
        fim = parse_data(dados["end"], "end")
        if fim <= inicio:
            raise invalido("end", "deve ser depois de start")
        if (fim - inicio).days > 366:
            raise invalido("end", "duração máxima de 366 dias")
        dia_inteiro = True
    else:
        inicio, _ = parse_data_hora(dados.get("start"), "start", aceitar_data=False)
        fim, _ = parse_data_hora(dados.get("end"), "end", aceitar_data=False)
        if not isinstance(inicio, datetime) or not isinstance(fim, datetime):
            raise invalido("end", "deve ser depois de start")
        if fim <= inicio:
            raise invalido("end", "deve ser depois de start")
        if fim - inicio > timedelta(days=366):
            raise invalido("end", "duração máxima de 366 dias")
        dia_inteiro = False

    rrule = _validar_recorrencia_criacao(dados.get("recurrence"), inicio)
    rrule_original = rrule

    calendario = resolver_calendario(conn, ctx.settings, calendar_id, "calendar")
    alias = alias_do_calendario(calendario)
    if alias is None:
        raise Forbidden()
    exigir_escopo(ctx, "events", alias, "create")

    uid = str(uuid.uuid4()).upper()
    href = href_novo(calendario["href"], uid)
    rid = resource_id(href, "VEVENT")
    evento = EventoICS(
        uid=uid,
        inicio_utc=inicio,
        fim_utc=fim,
        dia_inteiro=dia_inteiro,
        flutuante=False,
        titulo=titulo,
        local=local,
        nota=notas,
        rrule=rrule,
        status="CONFIRMED",
    )
    gerado = gerar_evento(evento, fuso=fuso)
    _parse_back_evento(gerado, uid, titulo, inicio, fim, dia_inteiro, rrule, local, notas, fuso)

    inicio_relogio = time.monotonic()
    snapshot_previsto = {
        "title": titulo,
        "start": _serial_utc(inicio),
        "end": _serial_utc(fim),
        "all_day": dia_inteiro,
        "location": local or None,
        "notes": notas or None,
        "status": "confirmed",
        "recurrence": (
            {"rule": rrule, "series_id": rid, "occurrence_id": None} if rrule else None
        ),
        "uid": uid,
        "calendar_id": calendario["calendar_id"],
    }
    audit_id = abrir_auditoria_escrita(
        conn,
        ctx,
        acao="event.create",
        recurso_tipo="event",
        recurso_id=rid,
        calendar_id=calendario["calendar_id"],
        alias=alias,
        uid=uid,
        antes=None,
        depois=snapshot_previsto,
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
        raise NotFound(CALENDARIO_NAO_ENCONTRADO, details={"id": calendar_id}) from None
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
        pendente = ConfirmacaoPendente(details={"id": rid, "uid": uid})
        raise pendente from exc
    except AppError as exc:
        fechar_auditoria(
            conn, audit_id, resultado="failed", http_status=exc.status,
            erro_codigo=exc.code,
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise
    except Exception as exc:
        log.exception("falha inesperada no PUT de evento request_id=%s", ctx.request_id)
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
        eventos = parse_eventos(baixado.raw, fuso=fuso)
        mestre = next(e for e in eventos if e.recurrence_id is None)
        _conferir_evento(mestre, uid, titulo, inicio, fim, dia_inteiro, rrule, local, notas)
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
        kind="VEVENT",
        raw=baixado.raw,
        uid=uid,
        etag=etag_final,
    )
    linha_cache = ResourcesRepo.get_resource_por_id(conn, rid)
    atualizado = linha_cache["sincronizado_em"] if linha_cache is not None else agora_utc()
    bruto_item = _item_mestre_conferido(
        mestre, rid, calendario, tz_nome, fuso, etag_final, atualizado,
        rrule_original=rrule_original,
    )
    fechar_auditoria(
        conn,
        audit_id,
        resultado="success",
        http_status=201,
        etag=etag_final,
        duracao_ms=duracao_ms_desde(inicio_relogio),
        depois=snapshot_evento(bruto_item),
    )
    ctx.response_headers["Location"] = f"/v1/events/{rid}"
    return 201, bruto_item


def _validar_recorrencia_criacao(rec: Any, inicio: date | datetime) -> str | None:
    if rec is None:
        return None
    if not isinstance(rec, dict):
        raise invalido("recurrence", "deve ser objeto")
    validar_chaves(rec, permitidas=("rule",), obrigatorias=("rule",))
    regra = rec.get("rule")
    if not isinstance(regra, str) or not regra:
        raise invalido("recurrence.rule", "deve ser texto")
    if len(regra) > 512:
        raise invalido("recurrence.rule", "tamanho máximo 512")
    maiuscula = regra.upper()
    if "RDATE" in maiuscula or "RANGE" in maiuscula or "THISANDFUTURE" in maiuscula:
        raise AppError(RECORRENCIA_NAO_SUPORTADA)
    teste = EventoICS(
        uid="",
        inicio_utc=inicio,
        fim_utc=inicio,
        dia_inteiro=not isinstance(inicio, datetime),
        rrule=regra,
    )
    try:
        validar_rrule(regra, teste)
    except RruleNaoSuportada:
        raise AppError(
            RRULE_NAO_SUPORTADA,
            details={"items": [{"event_id": None, "rule": regra}]},
        ) from None
    return regra


def _parse_back_evento(
    gerado: bytes,
    uid: str,
    titulo: str,
    inicio: date | datetime,
    fim: date | datetime,
    dia_inteiro: bool,
    rrule: str | None,
    local: str,
    notas: str,
    fuso: ZoneInfo,
) -> None:
    try:
        eventos = parse_eventos(gerado, fuso=fuso)
        if len(eventos) != 1:
            raise ValueError("mais de um VEVENT")
        _conferir_evento(
            eventos[0], uid, titulo, inicio, fim, dia_inteiro, rrule, local, notas
        )
    except Exception as exc:
        log.error("parse-back do evento falhou: %s", type(exc).__name__)
        raise AppError(ERRO_INTERNO) from exc


def _conferir_evento(
    evento: EventoICS,
    uid: str,
    titulo: str,
    inicio: date | datetime,
    fim: date | datetime,
    dia_inteiro: bool,
    rrule: str | None,
    local: str,
    notas: str,
) -> None:
    def normal(valor):
        if isinstance(valor, datetime):
            return valor.astimezone(UTC)
        return valor

    if (
        evento.uid != uid
        or evento.titulo != titulo
        or normal(evento.inicio_utc) != normal(inicio)
        or normal(evento.fim_utc) != normal(fim)
        or bool(evento.dia_inteiro) != bool(dia_inteiro)
        or not _mesma_rrule(evento.rrule, rrule)
        or evento.local != local
        or evento.nota != notas
    ):
        raise ValueError("campos divergentes no parse-back/leitura de volta")


def _mesma_rrule(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return not a and not b
    try:
        return vRecur.from_ical(a) == vRecur.from_ical(b)
    except Exception:
        return a.upper() == b.upper()


def _item_mestre_conferido(
    mestre: EventoICS,
    rid: str,
    calendario: sqlite3.Row,
    tz_nome: str,
    fuso: ZoneInfo,
    etag: str | None,
    updated_at: str,
    *,
    rrule_original: str | None = None,
) -> dict[str, Any]:
    regra = rrule_original if rrule_original is not None else mestre.rrule
    recorrencia = (
        {"rule": regra, "series_id": rid, "occurrence_id": None}
        if (mestre.rrule or rrule_original)
        else None
    )
    return {
        "id": rid,
        "uid": mestre.uid,
        "calendar_id": calendario["calendar_id"],
        "title": mestre.titulo,
        "start": _serial_utc(mestre.inicio_utc),
        "end": _serial_utc(mestre.fim_utc),
        "start_local": _serial_local(mestre.inicio_utc, fuso),
        "end_local": _serial_local(mestre.fim_utc, fuso),
        "timezone": tz_nome,
        "all_day": bool(mestre.dia_inteiro),
        "location": _texto_ou_none(mestre.local),
        "notes": _texto_ou_none(mestre.nota),
        "status": _status(mestre.status),
        "recurrence": recorrencia,
        "revision": etag,
        "updated_at": updated_at,
    }
