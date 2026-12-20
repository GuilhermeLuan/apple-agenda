"""Rotas de eventos: GET /v1/events, GET /v1/events/{id} e POST /v1/events."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import uuid
from dataclasses import replace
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
from agenda.config import ALIASES_EVENTOS
from agenda.errors import (
    CALENDARIO_NAO_ENCONTRADO,
    CONFIRMACAO_OBRIGATORIA,
    ERRO_INTERNO,
    ESCOPO_INSUFICIENTE,
    ESCOPO_OCORRENCIA_OBRIGATORIO,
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
    EdicaoBloqueada,
    Forbidden,
    NotFound,
    PrecondicaoNecessaria,
    ValidationError,
)
from agenda.handlers.calendars import SCOPES as SCOPES_READ
from agenda.ics import (
    EventoICS,
    adicionar_override,
    excluir_ocorrencia,
    gerar_evento,
    parse_eventos,
    propriedades_do_componente,
)
from agenda.recurrence import (
    Ocorrencia,
    RruleNaoSuportada,
    expandir,
    validar_rrule,
)
from agenda.router import RequestContext
from agenda.services import (
    abrir_auditoria_escrita,
    atualizar_carimbo_calendario,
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

SCOPES_CREATE = tuple(f"events:{alias}:create" for alias in ALIASES_EVENTOS)
SCOPES_UPDATE = tuple(f"events:{alias}:update" for alias in ALIASES_EVENTOS)
SCOPES_DELETE = tuple(f"events:{alias}:delete" for alias in ALIASES_EVENTOS)


def registrar(router) -> None:
    router.add("GET", "/v1/events", listar, scopes=SCOPES_READ)
    router.add("GET", "/v1/events/{id}", obter, scopes=SCOPES_READ)
    router.add("POST", "/v1/events", criar, scopes=SCOPES_CREATE)
    router.add("PATCH", "/v1/events/{id}", atualizar, scopes=SCOPES_UPDATE)
    router.add("DELETE", "/v1/events/{id}", apagar, scopes=SCOPES_DELETE)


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
            alias = alias_do_calendario(linha, ctx.settings.aliases)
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
def _validar_id_evento(pedido: str) -> tuple[str, date | datetime | None]:
    if not pedido or "/" in pedido or "\\" in pedido or any(ord(c) < 32 for c in pedido):
        raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
    if not pedido.startswith("evt_"):
        raise ValidationError(
            VALIDACAO_FALHOU,
            details={"campos": [{"campo": "id", "motivo": "formato inválido"}]},
        )
    mestre_id = pedido
    alvo: date | datetime | None = None
    if len(pedido) > 28 and pedido[28] == "_":
        sufixo = pedido[29:]
        if not _SUFIXO.match(sufixo):
            raise ValidationError(
                VALIDACAO_FALHOU,
                details={"campos": [{"campo": "id", "motivo": "formato inválido"}]},
            )
        mestre_id = pedido[:28]
        alvo = _ler_sufixo(sufixo)
    return mestre_id, alvo


def obter(ctx: RequestContext, params: dict[str, str]) -> tuple[int, Any]:
    q = query_permitida(ctx, ("tz",))
    tz_nome, fuso = validar_tz(q.get("tz"), ctx.settings.fuso_padrao)
    pedido = params.get("id", "")
    mestre_id, alvo = _validar_id_evento(pedido)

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
        alias = (
            alias_do_calendario(calendario, ctx.settings.aliases)
            if calendario is not None
            else None
        )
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

        if alvo is not None:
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
    alias = alias_do_calendario(calendario, ctx.settings.aliases)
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


# --- PATCH /v1/events/{id} (F5) e DELETE /v1/events/{id} (F6) -------------
_CAMPOS_PATCH = (
    "title",
    "start",
    "end",
    "timezone",
    "all_day",
    "location",
    "notes",
    "recurrence",
)
_IMUTAVEIS_PATCH = ("uid", "calendar_id")
_PROPS_BLOQUEIO = ("ATTENDEE", "ORGANIZER", "ATTACH")


def _if_match_obrigatorio(ctx: RequestContext) -> str:
    valor = ctx.headers.get("if-match")
    if valor is None or not str(valor).strip():
        raise PrecondicaoNecessaria()
    return str(valor).strip()


def _verificar_if_match(recurso: sqlite3.Row, if_match: str) -> None:
    etag = recurso["etag"]
    if etag is None or if_match != str(etag):
        raise AppError(PRECONDICAO_FALHOU, details={"motivo": "etag"})


def _carregar_recurso_evento(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    pedido: str,
    acao: str,
) -> tuple[str, date | datetime | None, sqlite3.Row, sqlite3.Row, str, list[EventoICS]]:
    mestre_id, alvo = _validar_id_evento(pedido)
    selecionados = calendarios_permitidos(conn, ctx.settings, ctx, "events", acao)
    recurso = ResourcesRepo.get_resource_por_id(conn, mestre_id)
    if recurso is None or recurso["kind"] != "VEVENT":
        for linha, _alias in selecionados:
            garantir_cache_calendario(conn, ctx.settings, linha)
        recurso = ResourcesRepo.get_resource_por_id(conn, mestre_id)
    if recurso is None or recurso["kind"] != "VEVENT":
        raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
    calendario = CalendarsRepo.get_calendar(conn, recurso["calendar_id"])
    alias = (
        alias_do_calendario(calendario, ctx.settings.aliases)
        if calendario is not None
        else None
    )
    if (
        calendario is None
        or alias is None
        or not token_tem_escopo(ctx.token, f"events:{alias}:{acao}")
    ):
        raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
    fuso = ZoneInfo(ctx.settings.fuso_padrao)
    try:
        eventos = parse_eventos(bytes(recurso["raw_ics"]), fuso=fuso)
    except AppError as exc:
        if exc.code == RECORRENCIA_NAO_SUPORTADA:
            raise
        raise ValidationError(VALIDACAO_FALHOU) from exc
    return mestre_id, alvo, recurso, calendario, alias, eventos


def _validar_scope_escrita(
    alvo: date | datetime | None,
    mestre: EventoICS,
    scope: str | None,
    pedido: str,
) -> str:
    if scope is not None and scope not in ("occurrence", "series"):
        raise invalido("scope", "use occurrence ou series")
    if not mestre.rrule:
        if alvo is not None:
            raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
        if scope is not None:
            raise invalido("scope", "não se aplica a evento não recorrente")
        return "single"
    if scope is None:
        raise AppError(ESCOPO_OCORRENCIA_OBRIGATORIO)
    if scope == "series":
        if alvo is not None:
            raise invalido("scope", "series exige o id do mestre")
        return "series"
    if alvo is None:
        raise invalido("scope", "occurrence exige o id da ocorrência")
    return "occurrence"


def _override_para(
    eventos: list[EventoICS], alvo: date | datetime
) -> EventoICS | None:
    return next(
        (
            e
            for e in eventos
            if e.recurrence_id is not None and _mesmo_valor(e.recurrence_id, alvo)
        ),
        None,
    )


def _buscar_ocorrencia_expandida(
    eventos: list[EventoICS],
    mestre: EventoICS,
    recurso: sqlite3.Row,
    alvo: date | datetime,
    pedido: str,
) -> Ocorrencia:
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
            details={
                "items": [{"event_id": recurso["resource_id"], "rule": regra}]
            },
        ) from None
    for oc in ocs:
        if oc.recurrence_id is not None and _mesmo_valor(oc.recurrence_id, alvo):
            return oc
    raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})


def _item_override(
    override: EventoICS,
    alvo: date | datetime,
    recurso: sqlite3.Row,
    calendario: sqlite3.Row,
    mestre: EventoICS,
    tz_nome: str,
    fuso: ZoneInfo,
) -> dict[str, Any]:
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
    return _item_ocorrencia(oc, recurso, calendario, mestre, tz_nome, fuso)


def _evento_de_ocorrencia(
    oc: Ocorrencia,
    mestre: EventoICS,
    alvo: date | datetime,
    raw: bytes,
) -> EventoICS:
    inicio = oc.inicio.astimezone(UTC) if isinstance(oc.inicio, datetime) else oc.inicio
    fim = oc.fim.astimezone(UTC) if isinstance(oc.fim, datetime) else oc.fim
    return replace(
        mestre,
        inicio_utc=inicio,
        fim_utc=fim,
        dia_inteiro=oc.dia_inteiro,
        flutuante=mestre.flutuante,
        titulo=oc.titulo,
        local=oc.local,
        nota=oc.nota,
        status=(oc.status or "confirmed").upper(),
        rrule=None,
        exdates=(),
        recurrence_id=alvo,
        sequence=0,
        raw=raw,
    )


def _exigir_sem_bloqueio(
    raw: bytes,
    uid: str,
    recurrencias: list[date | datetime | None],
    fuso: ZoneInfo,
) -> None:
    encontradas: set[str] = set()
    for recurrence_id in recurrencias:
        encontradas |= propriedades_do_componente(
            raw,
            uid=uid,
            recurrence_id=recurrence_id,
            nomes=_PROPS_BLOQUEIO,
            fuso=fuso,
        )
    if encontradas & {"ATTENDEE", "ORGANIZER"}:
        raise EdicaoBloqueada("convidados")
    if "ATTACH" in encontradas:
        raise EdicaoBloqueada("propriedade")


def _chave_rid(valor: date | datetime) -> str:
    if isinstance(valor, datetime):
        return "dt:" + valor.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return "d:" + valor.isoformat()


def _validar_chaves_patch(dados: dict[str, Any]) -> None:
    imutaveis = [campo for campo in _IMUTAVEIS_PATCH if campo in dados]
    if imutaveis:
        raise ValidationError(
            VALIDACAO_FALHOU,
            details={
                "campos": [
                    {"campo": campo, "motivo": "campo imutável"} for campo in imutaveis
                ]
            },
        )
    validar_chaves(dados, permitidas=_CAMPOS_PATCH)


def _guardar_pendente(
    conn: sqlite3.Connection,
    audit_id: int,
    pedido: str,
    uid: str,
    inicio_relogio: float,
    exc: Exception,
) -> ConfirmacaoPendente:
    fechar_auditoria(
        conn,
        audit_id,
        resultado="unknown",
        http_status=503,
        erro_codigo="CONFIRMACAO_PENDENTE",
        duracao_ms=duracao_ms_desde(inicio_relogio),
    )
    return ConfirmacaoPendente(details={"id": pedido, "uid": uid})


def _put_auditado(
    conn: sqlite3.Connection,
    ctx: RequestContext,
    *,
    audit_id: int,
    href: str,
    gerado: bytes,
    if_match: str,
    pedido: str,
    uid: str,
    inicio_relogio: float,
) -> str | None:
    try:
        return caldav.put_recurso(
            ctx.settings, conn, href, gerado, etag=if_match
        )
    except AppleNaoEncontrado:
        fechar_auditoria(
            conn,
            audit_id,
            resultado="failed",
            http_status=404,
            erro_codigo=EVENTO_NAO_ENCONTRADO,
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido}) from None
    except PrecondicaoFalhou:
        fechar_auditoria(
            conn,
            audit_id,
            resultado="failed",
            http_status=412,
            erro_codigo=PRECONDICAO_FALHOU,
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise AppError(PRECONDICAO_FALHOU, details={"motivo": "etag"}) from None
    except ConfirmacaoPendente as exc:
        raise _guardar_pendente(
            conn, audit_id, pedido, uid, inicio_relogio, exc
        ) from exc
    except AppError as exc:
        fechar_auditoria(
            conn,
            audit_id,
            resultado="failed",
            http_status=exc.status,
            erro_codigo=exc.code,
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise
    except Exception as exc:
        log.exception("falha inesperada no PUT de evento request_id=%s", ctx.request_id)
        raise _guardar_pendente(
            conn, audit_id, pedido, uid, inicio_relogio, exc
        ) from exc


def _reler_auditado(
    ctx: RequestContext,
    conn: sqlite3.Connection,
    *,
    audit_id: int,
    calendar_href: str,
    href: str,
    recurso_id: str,
    uid: str,
    pedido: str,
    inicio_relogio: float,
):
    try:
        return reler_recurso(
            ctx.settings,
            conn,
            calendar_href,
            href,
            recurso_id=recurso_id,
            uid=uid,
        )
    except ConfirmacaoPendente as exc:
        fechar_auditoria(
            conn,
            audit_id,
            resultado="unknown",
            http_status=503,
            erro_codigo="CONFIRMACAO_PENDENTE",
            duracao_ms=duracao_ms_desde(inicio_relogio),
        )
        raise ConfirmacaoPendente(details={"id": pedido, "uid": uid}) from exc


def atualizar(ctx: RequestContext, params: dict[str, str]) -> tuple[int, Any]:
    q = query_permitida(ctx, ("scope",))
    scope = q.get("scope")
    if scope is not None and scope not in ("occurrence", "series"):
        raise invalido("scope", "use occurrence ou series")
    pedido = params.get("id", "")
    if_match = _if_match_obrigatorio(ctx)
    dados = exigir_objeto(ler_json_corpo(ctx))
    _validar_chaves_patch(dados)
    if not dados:
        raise invalido("corpo", "informe ao menos um campo")

    conn = connect(ctx.settings.db_path)
    try:
        (
            mestre_id,
            alvo,
            recurso,
            calendario,
            alias,
            eventos,
        ) = _carregar_recurso_evento(conn, ctx, pedido, "update")
        _verificar_if_match(recurso, if_match)
        exigir_escopo(ctx, "events", alias, "update")

        mestre = next((e for e in eventos if e.recurrence_id is None), None)
        if mestre is None:
            raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
        modo = _validar_scope_escrita(alvo, mestre, scope, pedido)
        tz_nome, fuso = validar_tz(dados.get("timezone"), ctx.settings.fuso_padrao)

        overrides = [e for e in eventos if e.recurrence_id is not None]
        target_override: EventoICS | None = None
        if modo == "occurrence":
            assert alvo is not None
            target_override = _override_para(eventos, alvo)
            if target_override is not None:
                base_evento = target_override
                item_antes = _item_override(
                    target_override, alvo, recurso, calendario, mestre, tz_nome, fuso
                )
            else:
                oc = _buscar_ocorrencia_expandida(
                    eventos, mestre, recurso, alvo, pedido
                )
                base_evento = _evento_de_ocorrencia(
                    oc, mestre, alvo, bytes(recurso["raw_ics"])
                )
                item_antes = _item_ocorrencia(
                    oc, recurso, calendario, mestre, tz_nome, fuso
                )
        else:
            base_evento = mestre
            item_antes = _item_mestre(mestre, recurso, calendario, tz_nome, fuso)

        if set(dados) == {"timezone"}:
            # `timezone` só muda a apresentação; não há escrita na Apple.
            return 200, item_antes

        titulo = (
            validar_titulo(dados.get("title"), "title")
            if "title" in dados
            else base_evento.titulo
        )
        local = (
            validar_local(dados.get("location"), "location")
            if "location" in dados
            else base_evento.local
        )
        notas = (
            validar_notas(dados.get("notes"), "notes")
            if "notes" in dados
            else base_evento.nota
        )
        dia_inteiro_base = bool(base_evento.dia_inteiro)
        if "all_day" in dados:
            dia_inteiro = validar_bool(dados.get("all_day"), "all_day")
            if dia_inteiro != dia_inteiro_base and (
                "start" not in dados or "end" not in dados
            ):
                raise invalido("all_day", "exige start e end ao mudar o tipo")
        else:
            dia_inteiro = dia_inteiro_base

        if dia_inteiro:
            if "start" in dados:
                bruto_inicio = dados.get("start")
                if not isinstance(bruto_inicio, str) or not _DATA.match(bruto_inicio):
                    raise invalido("start", "dia inteiro exige YYYY-MM-DD")
                inicio_novo: date | datetime = parse_data(bruto_inicio, "start")
            else:
                if not isinstance(base_evento.inicio_utc, date) or isinstance(
                    base_evento.inicio_utc, datetime
                ):
                    raise invalido("start", "dia inteiro exige YYYY-MM-DD")
                inicio_novo = base_evento.inicio_utc
            if "end" in dados:
                bruto_fim = dados.get("end")
                if not isinstance(bruto_fim, str) or not _DATA.match(bruto_fim):
                    raise invalido("end", "dia inteiro exige YYYY-MM-DD")
                fim_novo: date | datetime = parse_data(bruto_fim, "end")
            else:
                if not isinstance(base_evento.fim_utc, date) or isinstance(
                    base_evento.fim_utc, datetime
                ):
                    raise invalido("end", "dia inteiro exige YYYY-MM-DD")
                fim_novo = base_evento.fim_utc
            if fim_novo <= inicio_novo:
                raise invalido("end", "deve ser depois de start")
            if not isinstance(fim_novo, date) or not isinstance(inicio_novo, date):
                raise invalido("end", "deve ser depois de start")
            if (fim_novo - inicio_novo).days > 366:
                raise invalido("end", "duração máxima de 366 dias")
        else:
            if "start" in dados:
                inicio_novo, _ = parse_data_hora(
                    dados.get("start"), "start", aceitar_data=False
                )
            else:
                inicio_novo = base_evento.inicio_utc
            if "end" in dados:
                fim_novo, _ = parse_data_hora(
                    dados.get("end"), "end", aceitar_data=False
                )
            else:
                fim_novo = base_evento.fim_utc
            if not isinstance(inicio_novo, datetime) or not isinstance(fim_novo, datetime):
                raise invalido("end", "deve ser depois de start")
            if fim_novo <= inicio_novo:
                raise invalido("end", "deve ser depois de start")
            if fim_novo - inicio_novo > timedelta(days=366):
                raise invalido("end", "duração máxima de 366 dias")

        novo_rrule = base_evento.rrule if modo != "occurrence" else None
        rrule_override: str | None = None
        if "recurrence" in dados:
            if modo == "occurrence":
                raise invalido("recurrence", "só pode ser alterado na série")
            rec = dados.get("recurrence")
            if rec is None:
                if mestre.rrule and overrides:
                    raise EdicaoBloqueada("serie")
                novo_rrule = None
            else:
                novo_rrule = _validar_recorrencia_criacao(rec, inicio_novo)
                rrule_override = novo_rrule

        novas_recorrencias: list[date | datetime | None] = [None]
        if target_override is not None:
            novas_recorrencias.append(target_override.recurrence_id)
        _exigir_sem_bloqueio(
            bytes(recurso["raw_ics"]), mestre.uid, novas_recorrencias, fuso
        )
        if modo == "series":
            for override in overrides:
                _exigir_sem_bloqueio(
                    bytes(recurso["raw_ics"]),
                    mestre.uid,
                    [override.recurrence_id],
                    fuso,
                )

        novo_evento = replace(
            base_evento,
            inicio_utc=inicio_novo,
            fim_utc=fim_novo,
            dia_inteiro=dia_inteiro,
            titulo=titulo,
            local=local,
            nota=notas,
            rrule=None if modo == "occurrence" else novo_rrule,
            exdates=() if modo == "occurrence" else base_evento.exdates,
        )
        agora = datetime.now(UTC).replace(microsecond=0)
        if modo == "occurrence":
            if target_override is not None:
                gerado = gerar_evento(novo_evento, fuso=fuso, agora=agora)
            else:
                gerado = adicionar_override(
                    bytes(recurso["raw_ics"]),
                    mestre,
                    novo_evento,
                    fuso=fuso,
                    agora=agora,
                )
        else:
            gerado = gerar_evento(novo_evento, fuso=fuso, agora=agora)

        ids_antes = {_chave_rid(o.recurrence_id) for o in overrides}
        try:
            eventos_gerados = parse_eventos(gerado, fuso=fuso)
            mestre_gerado = next(
                e for e in eventos_gerados if e.recurrence_id is None
            )
            ids_depois = {
                _chave_rid(e.recurrence_id)
                for e in eventos_gerados
                if e.recurrence_id is not None
            }
            if modo == "occurrence":
                alvo_gerado = next(
                    e
                    for e in eventos_gerados
                    if e.recurrence_id is not None
                    and _mesmo_valor(e.recurrence_id, alvo)
                )
                _conferir_evento(
                    alvo_gerado,
                    mestre.uid,
                    titulo,
                    inicio_novo,
                    fim_novo,
                    dia_inteiro,
                    None,
                    local,
                    notas,
                )
                esperados = ids_antes - (
                    {_chave_rid(alvo)} if target_override is not None else set()
                )
                if not esperados <= ids_depois:
                    raise ValueError("overrides existentes foram alterados")
            else:
                _conferir_evento(
                    mestre_gerado,
                    mestre.uid,
                    titulo,
                    inicio_novo,
                    fim_novo,
                    dia_inteiro,
                    novo_rrule,
                    local,
                    notas,
                )
                if ids_antes != ids_depois:
                    raise ValueError("overrides existentes foram alterados")
        except Exception as exc:
            log.error("parse-back do PATCH falhou: %s", type(exc).__name__)
            raise AppError(ERRO_INTERNO) from exc

        inicio_relogio = time.monotonic()
        audit_id = abrir_auditoria_escrita(
            conn,
            ctx,
            acao="event.update",
            recurso_tipo="event",
            recurso_id=pedido,
            calendar_id=calendario["calendar_id"],
            alias=alias,
            uid=mestre.uid,
            antes=snapshot_evento(item_antes),
            depois=None,
            idempotency_key=None,
        )

        etag_put = _put_auditado(
            conn,
            ctx,
            audit_id=audit_id,
            href=recurso["href"],
            gerado=gerado,
            if_match=if_match,
            pedido=pedido,
            uid=mestre.uid,
            inicio_relogio=inicio_relogio,
        )
        baixado = _reler_auditado(
            ctx,
            conn,
            audit_id=audit_id,
            calendar_href=calendario["href"],
            href=recurso["href"],
            recurso_id=mestre_id,
            uid=mestre.uid,
            pedido=pedido,
            inicio_relogio=inicio_relogio,
        )

        try:
            eventos_lidos = parse_eventos(baixado.raw, fuso=fuso)
            mestre_lido = next(e for e in eventos_lidos if e.recurrence_id is None)
            ids_lidos = {
                _chave_rid(e.recurrence_id)
                for e in eventos_lidos
                if e.recurrence_id is not None
            }
            if modo == "occurrence":
                alvo_lido = next(
                    e
                    for e in eventos_lidos
                    if e.recurrence_id is not None
                    and _mesmo_valor(e.recurrence_id, alvo)
                )
                _conferir_evento(
                    alvo_lido,
                    mestre.uid,
                    titulo,
                    inicio_novo,
                    fim_novo,
                    dia_inteiro,
                    None,
                    local,
                    notas,
                )
                esperados = ids_antes - (
                    {_chave_rid(alvo)} if target_override is not None else set()
                )
                if not esperados <= ids_lidos:
                    raise ValueError("overrides divergentes na leitura")
            else:
                _conferir_evento(
                    mestre_lido,
                    mestre.uid,
                    titulo,
                    inicio_novo,
                    fim_novo,
                    dia_inteiro,
                    novo_rrule,
                    local,
                    notas,
                )
                if ids_antes != ids_lidos:
                    raise ValueError("overrides divergentes na leitura")
        except Exception as exc:
            log.error("leitura de volta do PATCH divergente: %s", type(exc).__name__)
            raise _guardar_pendente(
                conn, audit_id, pedido, mestre.uid, inicio_relogio, exc
            ) from exc

        etag_final = baixado.etag or etag_put
        rid_cache = gravar_cache_escrita(
            conn,
            calendario,
            href=recurso["href"],
            kind="VEVENT",
            raw=baixado.raw,
            uid=mestre.uid,
            etag=etag_final,
        )
        recurso_cache = ResourcesRepo.get_resource_por_id(conn, rid_cache)
        atualizado = (
            recurso_cache["sincronizado_em"] if recurso_cache is not None else agora_utc()
        )
        if modo == "occurrence":
            assert alvo is not None
            alvo_lido = next(
                e
                for e in eventos_lidos
                if e.recurrence_id is not None
                and _mesmo_valor(e.recurrence_id, alvo)
            )
            item_depois = _item_override(
                alvo_lido,
                alvo,
                recurso_cache,
                calendario,
                mestre_lido,
                tz_nome,
                fuso,
            )
        else:
            item_depois = _item_mestre_conferido(
                mestre_lido,
                rid_cache,
                calendario,
                tz_nome,
                fuso,
                etag_final,
                atualizado,
                rrule_original=rrule_override,
            )
        fechar_auditoria(
            conn,
            audit_id,
            resultado="success",
            http_status=200,
            etag=etag_final,
            duracao_ms=duracao_ms_desde(inicio_relogio),
            depois=snapshot_evento(item_depois),
        )
        return 200, item_depois
    finally:
        conn.close()


def apagar(ctx: RequestContext, params: dict[str, str]) -> tuple[int, Any]:
    if not ctx.settings.allow_delete:
        raise Forbidden(ESCOPO_INSUFICIENTE)
    q = query_permitida(ctx, ("scope",))
    scope = q.get("scope")
    if scope is not None and scope not in ("occurrence", "series"):
        raise invalido("scope", "use occurrence ou series")
    pedido = params.get("id", "")
    if_match = _if_match_obrigatorio(ctx)
    corpo = ler_json_corpo(ctx, obrigatorio=False)
    dados = {} if corpo is None else exigir_objeto(corpo)
    validar_chaves(dados, permitidas=("confirm_uid",))

    conn = connect(ctx.settings.db_path)
    try:
        (
            mestre_id,
            alvo,
            recurso,
            calendario,
            alias,
            eventos,
        ) = _carregar_recurso_evento(conn, ctx, pedido, "delete")
        if not token_tem_escopo(ctx.token, f"events:{alias}:read"):
            raise Forbidden(ESCOPO_INSUFICIENTE)
        exigir_escopo(ctx, "events", alias, "delete")
        _verificar_if_match(recurso, if_match)

        mestre = next((e for e in eventos if e.recurrence_id is None), None)
        if mestre is None:
            raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})
        modo = _validar_scope_escrita(alvo, mestre, scope, pedido)

        confirm = dados.get("confirm_uid")
        if not isinstance(confirm, str) or not confirm:
            raise AppError(
                CONFIRMACAO_OBRIGATORIA,
                details={"campo": "confirm_uid", "motivo": "ausente"},
            )
        if confirm != mestre.uid:
            raise AppError(
                CONFIRMACAO_OBRIGATORIA,
                details={"campo": "confirm_uid", "motivo": "diferente"},
            )

        tz_nome = ctx.settings.fuso_padrao
        fuso = ZoneInfo(tz_nome)
        overrides = [e for e in eventos if e.recurrence_id is not None]

        if modo == "occurrence":
            assert alvo is not None
            target_override = _override_para(eventos, alvo)
            if target_override is not None:
                item_antes = _item_override(
                    target_override, alvo, recurso, calendario, mestre, tz_nome, fuso
                )
            else:
                oc = _buscar_ocorrencia_expandida(
                    eventos, mestre, recurso, alvo, pedido
                )
                item_antes = _item_ocorrencia(
                    oc, recurso, calendario, mestre, tz_nome, fuso
                )
            recurrencias_bloqueio: list[date | datetime | None] = [None]
            if target_override is not None:
                recurrencias_bloqueio.append(target_override.recurrence_id)
            _exigir_sem_bloqueio(
                bytes(recurso["raw_ics"]), mestre.uid, recurrencias_bloqueio, fuso
            )
            agora = datetime.now(UTC).replace(microsecond=0)
            gerado = excluir_ocorrencia(
                bytes(recurso["raw_ics"]), mestre, alvo, fuso=fuso, agora=agora
            )
            try:
                eventos_gerados = parse_eventos(gerado, fuso=fuso)
                ainda_override = any(
                    e.recurrence_id is not None and _mesmo_valor(e.recurrence_id, alvo)
                    for e in eventos_gerados
                )
                if ainda_override:
                    raise ValueError("override da ocorrência continuou no recurso")
                ids_antes = {_chave_rid(o.recurrence_id) for o in overrides}
                ids_depois = {
                    _chave_rid(e.recurrence_id)
                    for e in eventos_gerados
                    if e.recurrence_id is not None
                }
                esperados = ids_antes - (
                    {_chave_rid(alvo)} if target_override is not None else set()
                )
                if not esperados <= ids_depois:
                    raise ValueError("outros overrides foram apagados")
            except Exception as exc:
                log.error("parse-back do DELETE de ocorrência falhou: %s", type(exc).__name__)
                raise AppError(ERRO_INTERNO) from exc

            inicio_relogio = time.monotonic()
            audit_id = abrir_auditoria_escrita(
                conn,
                ctx,
                acao="event.delete",
                recurso_tipo="event",
                recurso_id=pedido,
                calendar_id=calendario["calendar_id"],
                alias=alias,
                uid=mestre.uid,
                antes=snapshot_evento(item_antes),
                depois=None,
                idempotency_key=None,
            )
            etag_put = _put_auditado(
                conn,
                ctx,
                audit_id=audit_id,
                href=recurso["href"],
                gerado=gerado,
                if_match=if_match,
                pedido=pedido,
                uid=mestre.uid,
                inicio_relogio=inicio_relogio,
            )
            baixado = _reler_auditado(
                ctx,
                conn,
                audit_id=audit_id,
                calendar_href=calendario["href"],
                href=recurso["href"],
                recurso_id=mestre_id,
                uid=mestre.uid,
                pedido=pedido,
                inicio_relogio=inicio_relogio,
            )
            try:
                eventos_lidos = parse_eventos(baixado.raw, fuso=fuso)
                if any(
                    e.recurrence_id is not None and _mesmo_valor(e.recurrence_id, alvo)
                    for e in eventos_lidos
                ):
                    raise ValueError("ocorrência ainda presente na leitura")
                ids_lidos = {
                    _chave_rid(e.recurrence_id)
                    for e in eventos_lidos
                    if e.recurrence_id is not None
                }
                esperados = ids_antes - (
                    {_chave_rid(alvo)} if target_override is not None else set()
                )
                if not esperados <= ids_lidos:
                    raise ValueError("overrides divergentes na leitura")
            except Exception as exc:
                log.error("leitura de volta do DELETE divergente: %s", type(exc).__name__)
                raise _guardar_pendente(
                    conn, audit_id, pedido, mestre.uid, inicio_relogio, exc
                ) from exc

            etag_final = baixado.etag or etag_put
            gravar_cache_escrita(
                conn,
                calendario,
                href=recurso["href"],
                kind="VEVENT",
                raw=baixado.raw,
                uid=mestre.uid,
                etag=etag_final,
            )
            fechar_auditoria(
                conn,
                audit_id,
                resultado="success",
                http_status=200,
                etag=etag_final,
                duracao_ms=duracao_ms_desde(inicio_relogio),
                depois=None,
            )
            return 200, {"deleted": item_antes, "overrides": []}

        item_antes = _item_mestre(mestre, recurso, calendario, tz_nome, fuso)
        overrides_itens = [
            _item_override(
                o,
                o.recurrence_id,
                recurso,
                calendario,
                mestre,
                tz_nome,
                fuso,
            )
            for o in overrides
        ]
        if modo == "single":
            overrides_itens = []
        recurrencias_bloqueio = [None]
        if modo == "series":
            recurrencias_bloqueio.extend(o.recurrence_id for o in overrides)
        _exigir_sem_bloqueio(
            bytes(recurso["raw_ics"]), mestre.uid, recurrencias_bloqueio, fuso
        )

        inicio_relogio = time.monotonic()
        snapshot_antes = snapshot_evento(item_antes)
        if modo == "series" and overrides_itens:
            snapshot_antes["overrides"] = [
                snapshot_evento(o) for o in overrides_itens
            ]
        audit_id = abrir_auditoria_escrita(
            conn,
            ctx,
            acao="event.delete",
            recurso_tipo="event",
            recurso_id=pedido,
            calendar_id=calendario["calendar_id"],
            alias=alias,
            uid=mestre.uid,
            antes=snapshot_antes,
            depois=None,
            idempotency_key=None,
        )
        try:
            removido = caldav.delete_recurso(
                ctx.settings, conn, recurso["href"], etag=if_match
            )
        except PrecondicaoFalhou:
            fechar_auditoria(
                conn,
                audit_id,
                resultado="failed",
                http_status=412,
                erro_codigo=PRECONDICAO_FALHOU,
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise AppError(PRECONDICAO_FALHOU, details={"motivo": "etag"}) from None
        except ConfirmacaoPendente as exc:
            raise _guardar_pendente(
                conn, audit_id, pedido, mestre.uid, inicio_relogio, exc
            ) from exc
        except AppError as exc:
            fechar_auditoria(
                conn,
                audit_id,
                resultado="failed",
                http_status=exc.status,
                erro_codigo=exc.code,
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise
        except Exception as exc:
            log.exception("falha inesperada no DELETE de evento request_id=%s", ctx.request_id)
            raise _guardar_pendente(
                conn, audit_id, pedido, mestre.uid, inicio_relogio, exc
            ) from exc

        if not removido:
            ResourcesRepo.delete_resource_por_href(
                conn, calendario["calendar_id"], recurso["href"]
            )
            atualizar_carimbo_calendario(conn, calendario)
            fechar_auditoria(
                conn,
                audit_id,
                resultado="failed",
                http_status=404,
                erro_codigo=EVENTO_NAO_ENCONTRADO,
                duracao_ms=duracao_ms_desde(inicio_relogio),
            )
            raise NotFound(EVENTO_NAO_ENCONTRADO, details={"id": pedido})

        ResourcesRepo.delete_resource_por_href(
            conn, calendario["calendar_id"], recurso["href"]
        )
        atualizar_carimbo_calendario(conn, calendario)
        fechar_auditoria(
            conn,
            audit_id,
            resultado="success",
            http_status=200,
            etag=if_match,
            duracao_ms=duracao_ms_desde(inicio_relogio),
            depois=None,
        )
        return 200, {"deleted": item_antes, "overrides": overrides_itens}
    finally:
        conn.close()
