"""Parser e gerador de VEVENT (iCalendar / RFC 5545).

Preserva o componente original: `gerar_evento(parse_evento(raw))` mantém UID,
RRULE, EXDATE, RECURRENCE-ID, X-* e qualquer propriedade que o módulo não
conhece, porque só reescreve os campos que realmente mudaram.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Iterable

from icalendar import Calendar, Event
from icalendar.prop import vDDDTypes, vRecur

from agenda.errors import (
    RECORRENCIA_NAO_SUPORTADA,
    REQUISICAO_INVALIDA,
    VALIDACAO_FALHOU,
    AppError,
    ValidationError,
)
from agenda.timezones import (
    FUSO_PADRAO,
    UTC,
    localizar,
    como_tz,
    mais_um_dia,
    resolver_fuso,
)

PRODID = "-//OpenBot//apple-agenda//PT-BR"
_PRODUTO = "apple-agenda"


class RecorrenciaNaoSuportada(AppError):
    """422 RECORRENCIA_NAO_SUPORTADA (RDATE/RECURRENCE-ID com RANGE)."""

    status = 422
    code = RECORRENCIA_NAO_SUPORTADA


@dataclass(frozen=True)
class EventoICS:
    uid: str
    inicio_utc: datetime | date
    fim_utc: datetime | date
    dia_inteiro: bool = False
    flutuante: bool = False
    titulo: str = ""
    local: str = ""
    nota: str = ""
    rrule: str | None = None
    exdates: tuple[date | datetime, ...] = ()
    recurrence_id: date | datetime | None = None
    status: str | None = None
    etag: str | None = None
    raw: bytes = b""


def parse_evento(raw: bytes, *, fuso: str | tzinfo | None = FUSO_PADRAO) -> EventoICS:
    """Lê o primeiro VEVENT de um .ics e devolve tudo normalizado em UTC.

    `fuso` interpreta DTSTART flutuante (sem TZID e sem Z).
    """
    if not isinstance(raw, (bytes, bytearray)) or not bytes(raw).strip():
        raise ValidationError(VALIDACAO_FALHOU, message="Conteúdo iCalendar vazio.")
    bruto = bytes(raw)
    try:
        cal = Calendar.from_ical(bruto)
    except Exception as exc:
        raise ValidationError(
            REQUISICAO_INVALIDA,
            message="Conteúdo iCalendar inválido.",
        ) from exc
    ve = _primeiro_vevent(cal)
    if ve is None:
        raise ValidationError(VALIDACAO_FALHOU, message="iCalendar sem VEVENT.")
    evento = _extrair(ve, cal, fuso)
    return replace(evento, raw=bruto, etag=None)


def gerar_evento(
    evento: EventoICS,
    *,
    fuso: str | tzinfo | None = FUSO_PADRAO,
) -> bytes:
    """Serializa o evento preservando o que veio em `raw` e não mudou."""
    if evento.raw:
        try:
            cal = Calendar.from_ical(evento.raw)
        except Exception as exc:
            raise ValidationError(
                REQUISICAO_INVALIDA,
                message="Conteúdo iCalendar inválido.",
            ) from exc
        ve = _primeiro_vevent(cal)
        if ve is None:
            ve = Event()
            cal.add_component(ve)
            atual = None
        else:
            atual = _extrair(ve, cal, fuso)
        _aplicar(ve, atual, evento, fuso)
        return cal.to_ical()

    cal = Calendar()
    cal.add("PRODID", PRODID)
    cal.add("VERSION", "2.0")
    ve = Event()
    ve.add("DTSTAMP", datetime.now(UTC))
    ve.add("UID", evento.uid)
    _aplicar(ve, None, evento, fuso)
    cal.add_component(ve)
    return cal.to_ical()


# --- leitura -------------------------------------------------------------
def _primeiro_vevent(cal: Calendar) -> Event | None:
    for componente in cal.walk("VEVENT"):
        return componente
    return None


def _extrair(ve: Event, cal: Calendar, fuso) -> EventoICS:
    uid = str(ve.get("UID") or "").strip()
    if not uid:
        raise ValidationError(VALIDACAO_FALHOU, message="Evento sem UID.")

    prop_inicio = ve.get("DTSTART")
    if prop_inicio is None:
        raise ValidationError(VALIDACAO_FALHOU, message="Evento sem DTSTART.")
    inicio, dia_inteiro, flutuante = _converter(prop_inicio, cal, fuso)

    prop_fim = ve.get("DTEND")
    if prop_fim is not None:
        fim, _, _ = _converter(prop_fim, cal, fuso)
        if fim < inicio:
            fim = inicio
    elif ve.get("DURATION") is not None:
        duracao = ve["DURATION"].dt
        if not isinstance(duracao, timedelta):
            raise ValidationError(VALIDACAO_FALHOU, message="DURATION inválida.")
        fim = inicio + duracao
    else:
        fim = mais_um_dia(inicio) if dia_inteiro else inicio

    exdates: list[date | datetime] = []
    for prop in _propriedades(ve, "EXDATE"):
        for item in getattr(prop, "dts", []):
            exdates.append(_converter_valor(item.dt, prop, cal, fuso))

    recurrence_id = None
    prop_rec = ve.get("RECURRENCE-ID")
    if prop_rec is not None:
        if "RANGE" in prop_rec.params:
            raise RecorrenciaNaoSuportada(details={"param": "RANGE"})
        recurrence_id = _converter_valor(prop_rec.dt, prop_rec, cal, fuso)
        if isinstance(recurrence_id, datetime):
            recurrence_id = recurrence_id.astimezone(UTC)

    if ve.get("RDATE") is not None:
        # 04-contrato-api.md §5: RDATE não é suportado nesta versão.
        raise RecorrenciaNaoSuportada(details={"propriedade": "RDATE"})

    rrule = None
    prop_rrule = ve.get("RRULE")
    if prop_rrule is not None:
        rrule = prop_rrule.to_ical().decode("utf-8").strip() or None

    status = None
    if ve.get("STATUS") is not None:
        status = str(ve.get("STATUS")).strip().upper() or None

    return EventoICS(
        uid=uid,
        inicio_utc=inicio,
        fim_utc=fim,
        dia_inteiro=dia_inteiro,
        flutuante=flutuante,
        titulo=str(ve.get("SUMMARY") or ""),
        local=str(ve.get("LOCATION") or ""),
        nota=str(ve.get("DESCRIPTION") or ""),
        rrule=rrule,
        exdates=tuple(exdates),
        recurrence_id=recurrence_id,
        status=status,
    )


def _converter(prop, cal: Calendar, fuso) -> tuple[datetime | date, bool, bool]:
    """Devolve (valor, dia_inteiro, flutuante).

    Data pura (VALUE=DATE) volta como `date`, sem hora: é o que o contrato
    entrega em dia inteiro e evita ganhar/perder um dia na conversão.
    """
    valor = prop.dt
    tzid = prop.params.get("TZID") if getattr(prop, "params", None) else None
    if isinstance(valor, datetime):
        convertido = _converter_valor(valor, prop, cal, fuso)
        flutuante = valor.tzinfo is None and not tzid
        return convertido, False, flutuante
    return _converter_valor(valor, prop, cal, fuso), True, False


def _converter_valor(valor, prop, cal: Calendar, fuso) -> date | datetime:
    if isinstance(valor, datetime):
        if valor.tzinfo is not None:
            return valor.astimezone(UTC)
        tzid = prop.params.get("TZID") if getattr(prop, "params", None) else None
        if tzid:
            return localizar(valor, resolver_fuso(tzid, cal)).astimezone(UTC)
        tz = como_tz(fuso) or resolver_fuso(FUSO_PADRAO)
        return localizar(valor, tz).astimezone(UTC)
    if isinstance(valor, date):
        return valor
    raise ValidationError(VALIDACAO_FALHOU, message="Data inválida no iCalendar.")


def _propriedades(ve: Event, nome: str) -> Iterable:
    valor = ve.get(nome)
    if valor is None:
        return []
    if isinstance(valor, list):
        return valor
    return [valor]


# --- escrita -------------------------------------------------------------
def _aplicar(ve: Event, atual: EventoICS | None, novo: EventoICS, fuso) -> None:
    def mudou(campo: str) -> bool:
        return atual is None or getattr(atual, campo) != getattr(novo, campo)

    def definir(nome: str, valor) -> None:
        ve.pop(nome, None)
        if valor is not None:
            ve.add(nome, valor)

    if mudou("uid"):
        definir("UID", novo.uid)
    if mudou("titulo"):
        definir("SUMMARY", novo.titulo or None)
    if mudou("local"):
        definir("LOCATION", novo.local or None)
    if mudou("nota"):
        definir("DESCRIPTION", novo.nota or None)
    if mudou("status"):
        definir("STATUS", novo.status.upper() if novo.status else None)
    if mudou("inicio_utc") or mudou("dia_inteiro") or mudou("flutuante"):
        definir("DTSTART", _valor_data(novo.inicio_utc, novo, fuso))
    if mudou("fim_utc") or mudou("dia_inteiro") or mudou("flutuante"):
        fim = _valor_data(novo.fim_utc, novo, fuso)
        if novo.dia_inteiro or novo.fim_utc != novo.inicio_utc or "DTEND" in ve:
            definir("DTEND", fim)
    if mudou("rrule"):
        definir("RRULE", vRecur.from_ical(novo.rrule) if novo.rrule else None)
    if mudou("exdates"):
        ve.pop("EXDATE", None)
        for valor in novo.exdates:
            ve.add("EXDATE", _valor_data(valor, novo, fuso, exdate=True))
    if mudou("recurrence_id"):
        definir(
            "RECURRENCE-ID",
            None if novo.recurrence_id is None else _valor_data(novo.recurrence_id, novo, fuso),
        )


def _valor_data(valor: date | datetime, evento: EventoICS, fuso, exdate: bool = False):
    """Forma iCalendar do valor: date para dia inteiro, naive para flutuante, UTC fora disso."""
    if isinstance(valor, datetime):
        if evento.dia_inteiro:
            return valor.date()
        if evento.flutuante:
            tz = como_tz(fuso) or resolver_fuso(FUSO_PADRAO)
            return valor.astimezone(tz).replace(tzinfo=None)
        return valor.astimezone(UTC)
    return valor
