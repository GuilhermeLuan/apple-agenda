"""GET /v1/events — lista de eventos do intervalo, já expandida (04 §4.3).

Fluxo: valida parâmetros, garante o cache do calendário (TTL de 300s, 03 §5.2),
lê os `.ics` do banco, expande a recorrência e devolve `window`/`count`/`items`.

Decisões deste handler:

- ocorrência cancelada (`RECURRENCE-ID` + `STATUS:CANCELLED`) fica **fora** da
  lista; series com mestre cancelado também (03 §5.4, 04 §4.3). O recurso
  continua no banco para a rota por id;
- override substitui a ocorrência base; override órfão é ignorado com aviso;
- RRULE fora do subconjunto do 03 §5.3 falha a consulta inteira com 422 e
  `details.items`, nunca omite evento;
- nada de `time-range` para a Apple: quem sincroniza é `agenda.sync`.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import recurring_ical_events
from icalendar import Calendar

from agenda.errors import (
    CALENDARIO_NAO_ENCONTRADO,
    FUSO_INVALIDO,
    JANELA_EXCEDIDA,
    REQUISICAO_INVALIDA,
    RESULTADO_MUITO_GRANDE,
    RRULE_NAO_SUPORTADA,
    AppError,
    NotFound,
)
from agenda.ics import EventoICS, parse_eventos
from agenda.router import RequestContext
from agenda.storage.db import connect
from agenda.storage.repo import CalendarsRepo, ResourcesRepo, agora_utc, de_ts
from agenda.sync import sincronizar

log = logging.getLogger("agenda.events")
log.addHandler(logging.NullHandler())

UTC = timezone.utc

# Escopo por alias (04 §2); o middleware escolhe o alias do calendário pedido.
SCOPES = (
    "events:pessoal:read",
    "events:trabalho:read",
    "events:faculdade:read",
    "events:estudos:read",
)

CACHE_TTL_S = 300  # 03 §5.2: TTL de leitura, configurável no futuro
MAX_OCORRENCIAS = 1000  # 04 §4.3
MAX_BYTES = 1024 * 1024  # 1 MiB, 04 §4.3

_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class _Janela:
    de: date
    ate: date
    inicio_utc: datetime
    fim_utc: datetime
    tz_nome: str
    fuso: ZoneInfo
_PARAMETROS = ("from", "to", "tz", "calendar_id")


class JanelaExcedida(AppError):
    status = 400
    code = JANELA_EXCEDIDA


class FusoInvalido(AppError):
    status = 422
    code = FUSO_INVALIDO


class RruleNaoSuportada(AppError):
    status = 422
    code = RRULE_NAO_SUPORTADA


class ResultadoMuitoGrande(AppError):
    status = 422
    code = RESULTADO_MUITO_GRANDE


class CalendarioNaoEncontrado(NotFound):
    code = CALENDARIO_NAO_ENCONTRADO


class ParametroInvalido(AppError):
    status = 400
    code = REQUISICAO_INVALIDA


def registrar(router) -> None:
    """Registra a rota no router; chamado pelo `build_router` do servidor."""
    router.add("GET", "/v1/events", listar, scopes=SCOPES)


def listar(ctx: RequestContext, _params: dict[str, str]) -> tuple[int, Any]:
    """Handler da rota; devolve (200, data) já no formato do envelope."""
    from_bruto, to_bruto, tz = _ler_parametros(ctx)
    de = _data(from_bruto, "from")
    ate = _data(to_bruto, "to")
    if de > ate:
        raise ParametroInvalido(
            details={"from": from_bruto, "to": to_bruto},
            message="from precisa ser anterior ou igual a to.",
        )
    dias = (ate - de).days + 1
    limite = ctx.settings.janela_max_dias
    if dias > limite:
        raise JanelaExcedida(
            details={
                "from": de.isoformat(),
                "to": ate.isoformat(),
                "dias": dias,
                "max_dias": limite,
            }
        )

    fuso = _fuso(tz, ctx.settings.fuso_padrao)
    inicio_utc, fim_utc = _janela_utc(de, ate, fuso)
    janela = _Janela(
        de=de,
        ate=ate,
        inicio_utc=inicio_utc,
        fim_utc=fim_utc,
        tz_nome=tz or ctx.settings.fuso_padrao,
        fuso=fuso,
    )

    conn = connect(ctx.settings.db_path)
    try:
        calendarios = _calendarios(conn, ctx)
        _garantir_cache(conn, ctx, calendarios)

        itens: list[dict] = []
        regras_ruins: list[dict] = []
        for calendario in calendarios:
            itens.extend(
                _itens_do_calendario(conn, calendario, janela, regras_ruins)
            )
    finally:
        conn.close()

    if regras_ruins:
        raise RruleNaoSuportada(details={"items": regras_ruins})

    itens.sort(key=_ordem)
    if len(itens) > MAX_OCORRENCIAS:
        raise ResultadoMuitoGrande(
            details={"count": len(itens), "max": MAX_OCORRENCIAS}
        )

    data = {
        "window": {
            "from": de.isoformat(),
            "to": ate.isoformat(),
            "timezone": janela.tz_nome,
        },
        "count": len(itens),
        "items": itens,
    }
    if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise ResultadoMuitoGrande(details={"bytes": MAX_BYTES})
    return 200, data


# --- parâmetros ----------------------------------------------------------
def _ler_parametros(ctx: RequestContext) -> tuple[str, str, str | None]:
    for nome in ctx.query:
        if nome not in _PARAMETROS:
            raise ParametroInvalido(
                details={"parametro": nome, "aceitos": list(_PARAMETROS)},
                message="Parâmetro desconhecido nesta rota.",
            )

    def um(nome: str) -> str | None:
        valores = ctx.query.get(nome)
        if not valores:
            return None
        if len(valores) > 1:
            raise ParametroInvalido(
                details={"parametro": nome}, message="Parâmetro repetido."
            )
        return valores[0]

    from_bruto, to_bruto = um("from"), um("to")
    if not from_bruto or not to_bruto:
        raise ParametroInvalido(
            details={"faltando": [n for n, v in (("from", from_bruto), ("to", to_bruto)) if not v]},
            message="from e to são obrigatórios, no formato YYYY-MM-DD.",
        )
    return from_bruto, to_bruto, um("tz") or None


def _data(texto: str, nome: str) -> date:
    if not _DATA.match(texto):
        raise ParametroInvalido(
            details={"parametro": nome, "valor": texto},
            message="Data deve ser YYYY-MM-DD.",
        )
    try:
        valor = date.fromisoformat(texto)
    except ValueError as exc:
        raise ParametroInvalido(
            details={"parametro": nome, "valor": texto},
            message="Data inválida.",
        ) from exc
    if not 1970 <= valor.year <= 2100:
        raise ParametroInvalido(
            details={"parametro": nome, "valor": texto},
            message="Ano fora da faixa aceita (1970 a 2100).",
        )
    return valor


def _fuso(nome: str | None, padrao: str) -> ZoneInfo:
    escolhido = nome or padrao
    try:
        return ZoneInfo(escolhido)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise FusoInvalido(details={"tz": escolhido}) from exc


def _janela_utc(de: date, ate: date, fuso: ZoneInfo) -> tuple[datetime, datetime]:
    """Início no fuso pedido até o começo do dia seguinte ao `to`, exclusivo."""
    return (
        datetime.combine(de, time.min, tzinfo=fuso).astimezone(UTC),
        datetime.combine(ate + timedelta(days=1), time.min, tzinfo=fuso).astimezone(UTC),
    )


# --- cache ---------------------------------------------------------------
def _calendarios(conn: sqlite3.Connection, ctx: RequestContext) -> list[sqlite3.Row]:
    pedido = (ctx.query.get("calendar_id") or [None])[0]
    if pedido is not None:
        linha = CalendarsRepo.get_calendar(conn, pedido)
        if linha is None or linha["tipo"] != "calendar":
            raise CalendarioNaoEncontrado(details={"calendar_id": pedido})
        return [linha]
    linhas = [
        CalendarsRepo.get_calendar(conn, item["calendar_id"])
        for item in CalendarsRepo.list_calendars(conn, tipo="calendar")
    ]
    return [linha for linha in linhas if linha is not None]


def _garantir_cache(
    conn: sqlite3.Connection, ctx: RequestContext, calendarios: list[sqlite3.Row]
) -> None:
    """Sincroniza só o calendário com TTL vencido; cache quente não chama a Apple."""
    agora = datetime.now(UTC)
    for calendario in calendarios:
        if _fresco(calendario, agora):
            continue
        sincronizar(conn, ctx.settings, calendario["href"])
        # `sincronizar` grava os recursos; carimbar o calendário é do handler.
        CalendarsRepo.upsert_calendar(
            conn,
            calendar_id=calendario["calendar_id"],
            href=calendario["href"],
            nome=calendario["nome"],
            tipo=calendario["tipo"],
            cor=calendario["cor"],
            somente_leitura=bool(calendario["somente_leitura"]),
            sincronizado_em=agora_utc(),
        )


def _fresco(calendario: sqlite3.Row, agora: datetime) -> bool:
    carimbo = calendario["sincronizado_em"]
    if not carimbo:
        return False
    try:
        quando = de_ts(carimbo)
    except (TypeError, ValueError):
        return False
    return (agora - quando).total_seconds() < CACHE_TTL_S


# --- expansão ------------------------------------------------------------
def _itens_do_calendario(
    conn: sqlite3.Connection,
    calendario: sqlite3.Row,
    janela: _Janela,
    regras_ruins: list[dict],
) -> list[dict]:
    itens: list[dict] = []
    for linha in ResourcesRepo.list_resources(conn, calendario["calendar_id"]):
        if linha["kind"] != "VEVENT":
            continue
        bruto = bytes(linha["raw_ics"])
        try:
            eventos = parse_eventos(bruto, fuso=janela.fuso)
        except AppError:
            # Recurso ilegível não derruba a lista; GET por id responde 422 (INI-14).
            log.warning("recurso ilegivel na listagem id=%s", linha["resource_id"])
            continue

        mestre = next((e for e in eventos if e.recurrence_id is None), None)
        if mestre is None:
            log.warning("override orfao ignorado id=%s", linha["resource_id"])
            continue
        if (mestre.status or "").upper() == "CANCELLED":
            continue

        if mestre.rrule:
            ocorrencias = _expandir(bruto, janela, linha, mestre)
        else:
            # Sem RRULE não há o que expandir: evita o custo por recurso.
            ocorrencias = _componentes(bruto)
        do_recurso = [
            item
            for componente in ocorrencias
            if (item := _item(componente, linha, mestre, calendario, janela)) is not None
        ]
        if mestre.rrule and _regra_ruim(mestre.rrule) and do_recurso:
            regras_ruins.append(
                {"event_id": linha["resource_id"], "rule": mestre.rrule}
            )
        itens.extend(do_recurso)
    return itens


def _componentes(bruto: bytes) -> list[Any]:
    try:
        return list(Calendar.from_ical(bruto).walk("VEVENT"))
    except Exception:  # já passou por parse_eventos; defensivo
        return []


def _expandir(
    bruto: bytes,
    janela: _Janela,
    linha: sqlite3.Row,
    mestre: EventoICS,
) -> list[Any]:
    """Ocorrências no intervalo; a biblioteca cuida de RRULE/EXDATE/override."""
    folga = timedelta(days=2)  # dia inteiro não tem hora: pega a borda e filtra
    try:
        calendario = Calendar.from_ical(bruto)
        return list(
            recurring_ical_events.of(calendario).between(
                janela.inicio_utc - folga, janela.fim_utc + folga
            )
        )
    except Exception:  # regra que a biblioteca não representa
        if mestre.rrule:
            log.warning("regra nao expandida id=%s", linha["resource_id"])
        else:
            log.warning("expansao falhou id=%s", linha["resource_id"])
        return []


def _item(
    componente,
    linha: sqlite3.Row,
    mestre: EventoICS,
    calendario: sqlite3.Row,
    janela: _Janela,
) -> dict | None:
    if str(componente.get("STATUS") or "CONFIRMED").upper() == "CANCELLED":
        return None  # 03 §5.4: ocorrência cancelada não é compromisso

    prop_inicio = componente.get("DTSTART")
    if prop_inicio is None:
        return None
    inicio = prop_inicio.dt
    if isinstance(inicio, datetime):
        if inicio.tzinfo is None:
            inicio = inicio.replace(tzinfo=janela.fuso)
        inicio_abs = inicio.astimezone(UTC)
        if not (janela.inicio_utc <= inicio_abs < janela.fim_utc):
            return None
    else:
        if not (janela.de <= inicio <= janela.ate):
            return None
        inicio_abs = inicio

    fim = _fim(componente, inicio, janela.fuso)
    dia_inteiro = mestre.dia_inteiro or not isinstance(inicio, datetime)

    rid_prop = componente.get("RECURRENCE-ID")
    rid = _valor_utc(rid_prop.dt) if rid_prop is not None else None

    identificador = linha["resource_id"]
    recorrencia = None
    if rid is not None and mestre.rrule:
        identificador = f"{identificador}_{_sufixo_id(rid)}"
        recorrencia = {
            "rule": mestre.rrule,
            "series_id": linha["resource_id"],
            "occurrence_id": _iso_utc(rid),
        }

    return {
        "id": identificador,
        "uid": mestre.uid,
        "calendar_id": calendario["calendar_id"],
        "title": str(componente.get("SUMMARY") or ""),
        "start": _serial(inicio_abs),
        "end": _serial(fim),
        "start_local": _local(inicio_abs, janela.tz_nome),
        "end_local": _local(fim, janela.tz_nome),
        "timezone": janela.tz_nome,
        "all_day": dia_inteiro,
        "location": _texto(componente.get("LOCATION")),
        "notes": _texto(componente.get("DESCRIPTION")),
        "status": str(componente.get("STATUS") or "CONFIRMED").lower(),
        "recurrence": recorrencia,
        "revision": linha["etag"],
        "updated_at": linha["sincronizado_em"],
    }


def _fim(componente, inicio: date | datetime, fuso: ZoneInfo) -> date | datetime:
    prop = componente.get("DTEND")
    if prop is not None:
        fim = prop.dt
        if isinstance(fim, datetime) and isinstance(inicio, datetime):
            if fim.tzinfo is None:
                fim = fim.replace(tzinfo=fuso)
            return fim.astimezone(UTC)
        return fim
    duracao = componente.get("DURATION")
    if duracao is not None and isinstance(inicio, datetime):
        delta = duracao.dt
        if isinstance(delta, timedelta):
            return inicio + delta
    if isinstance(inicio, date) and not isinstance(inicio, datetime):
        return inicio + timedelta(days=1)
    return inicio


def _valor_utc(valor: date | datetime) -> date | datetime:
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            return valor.replace(tzinfo=UTC)
        return valor.astimezone(UTC)
    return valor


def _sufixo_id(valor: date | datetime) -> str:
    if isinstance(valor, datetime):
        return valor.strftime("%Y%m%dT%H%M%SZ")
    return valor.strftime("%Y%m%d")


def _iso_utc(valor: date | datetime) -> str:
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%dT%H:%M:%SZ")
    return valor.isoformat()


def _serial(valor: date | datetime) -> str:
    if isinstance(valor, datetime):
        return valor.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return valor.isoformat()


def _local(valor: date | datetime, tz_nome: str) -> str:
    if isinstance(valor, datetime):
        return valor.astimezone(ZoneInfo(tz_nome)).isoformat()
    return valor.isoformat()


def _texto(prop) -> str | None:
    if prop is None:
        return None
    texto = str(prop)
    return texto if texto else None


def _ordem(item: dict) -> tuple[int, str]:
    return (1 if "T" in item["start"] else 0, item["start"])


# --- subconjunto de RRULE (03 §5.3) --------------------------------------
_FREQS = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
_CHAVES = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "WKST"}
_DIAS = {"MO", "TU", "WE", "TH", "FR", "SA", "SU"}


def _regra_ruim(regra: str) -> bool:
    try:
        _validar_rrule(regra)
    except ValueError:
        return True
    return False


def _validar_rrule(regra: str) -> None:
    partes: dict[str, str] = {}
    for pedaco in regra.split(";"):
        if not pedaco:
            continue
        if "=" not in pedaco:
            raise ValueError(f"parte malformada: {pedaco}")
        chave, valor = pedaco.split("=", 1)
        chave = chave.strip().upper()
        if chave in partes:
            raise ValueError(f"chave repetida: {chave}")
        partes[chave] = valor.strip().upper()

    for chave in partes:
        if chave not in _CHAVES:
            raise ValueError(f"nao suportada: {chave}")

    freq = partes.get("FREQ")
    if freq not in _FREQS:
        raise ValueError("FREQ ausente ou fora do subconjunto")

    if "INTERVAL" in partes:
        if not partes["INTERVAL"].isdigit() or int(partes["INTERVAL"]) < 1:
            raise ValueError("INTERVAL invalido")
    if "COUNT" in partes:
        if not partes["COUNT"].isdigit() or int(partes["COUNT"]) < 1:
            raise ValueError("COUNT invalido")
    if "COUNT" in partes and "UNTIL" in partes:
        raise ValueError("COUNT e UNTIL juntos")
    if "UNTIL" in partes and not re.match(r"^\d{8}(T\d{6}Z?)?$", partes["UNTIL"]):
        raise ValueError("UNTIL invalido")
    if "WKST" in partes and partes["WKST"] != "MO":
        raise ValueError("WKST diferente de MO")
    if "BYDAY" in partes:
        if freq not in {"WEEKLY", "DAILY"}:
            raise ValueError("BYDAY fora de WEEKLY/DAILY")
        for dia in partes["BYDAY"].split(","):
            if dia.strip() not in _DIAS:
                raise ValueError(f"BYDAY nao suportado: {dia}")
