"""Parser e gerador de VEVENT (iCalendar / RFC 5545).

Preserva o componente original: `gerar_evento(parse_evento(raw))` mantém UID,
RRULE, EXDATE, RECURRENCE-ID, X-* e qualquer propriedade que o módulo não
conhece, porque só reescreve os campos que realmente mudaram.
"""

from __future__ import annotations

from copy import deepcopy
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
    sequence: int = 0
    etag: str | None = None
    raw: bytes = b""


def parse_eventos(
    raw: bytes,
    *,
    fuso: str | tzinfo | None = FUSO_PADRAO,
) -> list[EventoICS]:
    """Todos os VEVENT do recurso: mestre + overrides. Nunca descarta componente.

    Um recurso CalDAV pode ter vários VEVENT; a ordem é a do arquivo.
    `fuso` interpreta DTSTART flutuante (sem TZID e sem Z).
    """
    bruto, cal = _carregar(raw)
    componentes = list(cal.walk("VEVENT"))
    if not componentes:
        raise ValidationError(VALIDACAO_FALHOU, message="iCalendar sem VEVENT.")
    return [
        replace(_extrair(ve, cal, fuso), raw=bruto, etag=None)
        for ve in componentes
    ]


def parse_evento(raw: bytes, *, fuso: str | tzinfo | None = FUSO_PADRAO) -> EventoICS:
    """Atalho para recurso de um VEVENT só; com mais de um exige `parse_eventos`."""
    eventos = parse_eventos(raw, fuso=fuso)
    if len(eventos) > 1:
        raise ValidationError(
            VALIDACAO_FALHOU,
            message=(
                f"Este recurso tem {len(eventos)} VEVENTs (mestre e overrides); "
                "use parse_eventos para não perder componente."
            ),
        )
    return eventos[0]


def _carregar(raw: bytes) -> tuple[bytes, Calendar]:
    if not isinstance(raw, (bytes, bytearray)) or not bytes(raw).strip():
        raise ValidationError(VALIDACAO_FALHOU, message="Conteúdo iCalendar vazio.")
    bruto = bytes(raw)
    try:
        return bruto, Calendar.from_ical(bruto)
    except Exception as exc:
        raise ValidationError(
            REQUISICAO_INVALIDA,
            message="Conteúdo iCalendar inválido.",
        ) from exc


def gerar_evento(
    evento: EventoICS,
    *,
    fuso: str | tzinfo | None = FUSO_PADRAO,
    agora: datetime | None = None,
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
        if not list(cal.walk("VEVENT")):
            ve = Event()
            cal.add_component(ve)
            atual = None
        else:
            ve = _vevent_do_evento(cal, evento, fuso)
            atual = _extrair(ve, cal, fuso)
        _aplicar(ve, atual, evento, fuso, agora=agora)
        return cal.to_ical()

    cal = Calendar()
    cal.add("PRODID", PRODID)
    cal.add("VERSION", "2.0")
    ve = Event()
    ve.add("DTSTAMP", (agora or datetime.now(UTC)).astimezone(UTC))
    ve.add("UID", evento.uid)
    _aplicar(ve, None, evento, fuso, agora=agora)
    cal.add_component(ve)
    return cal.to_ical()


def _mesmo_instante(a: date | datetime, b: date | datetime) -> bool:
    if isinstance(a, datetime) and isinstance(b, datetime):
        return a.astimezone(UTC) == b.astimezone(UTC)
    if isinstance(a, datetime) or isinstance(b, datetime):
        return False
    return a == b


def propriedades_do_componente(
    raw: bytes,
    *,
    uid: str,
    recurrence_id: date | datetime | None = None,
    nomes: Iterable[str],
    fuso: str | tzinfo | None = FUSO_PADRAO,
) -> set[str]:
    """Nomes de `nomes` presentes no VEVENT do UID/RECURRENCE-ID pedido."""
    _, cal = _carregar(raw)
    alvos = {str(nome).upper() for nome in nomes}
    for ve in cal.walk("VEVENT"):
        try:
            atual = _extrair(ve, cal, fuso)
        except AppError:
            continue
        if atual.uid != uid:
            continue
        if recurrence_id is None:
            if atual.recurrence_id is not None:
                continue
        elif atual.recurrence_id is None or not _mesmo_instante(
            atual.recurrence_id, recurrence_id
        ):
            continue
        return {
            nome for nome in alvos if ve.get(nome) is not None
        }
    return set()


def adicionar_override(
    raw: bytes,
    mestre: EventoICS,
    override: EventoICS,
    *,
    fuso: str | tzinfo | None = FUSO_PADRAO,
    agora: datetime | None = None,
) -> bytes:
    """Acrescenta um VEVENT override (RECURRENCE-ID) preservando mestre e demais."""
    if override.recurrence_id is None:
        raise ValueError("override exige recurrence_id")
    if override.rrule:
        raise ValueError("override não pode ter RRULE")
    _, cal = _carregar(raw)
    ve_mestre = _vevent_do_evento(cal, mestre, fuso)
    ve = deepcopy(ve_mestre)
    for nome in (
        "RRULE", "EXDATE", "RDATE", "RECURRENCE-ID", "DTSTART", "DTEND",
        "DURATION", "SEQUENCE", "LAST-MODIFIED", "STATUS", "SUMMARY",
        "LOCATION", "DESCRIPTION", "DTSTAMP",
    ):
        ve.pop(nome, None)
    _aplicar(ve, None, override, fuso, agora=agora)
    ve.add("DTSTAMP", (agora or datetime.now(UTC)).astimezone(UTC))
    cal.add_component(ve)
    return cal.to_ical()


def excluir_ocorrencia(
    raw: bytes,
    mestre: EventoICS,
    recurrence_id: date | datetime,
    *,
    fuso: str | tzinfo | None = FUSO_PADRAO,
    agora: datetime | None = None,
) -> bytes:
    """Remove a ocorrência de uma série: tira override e adiciona EXDATE no mestre.

    Mantém mestre, EXDATEs existentes e os demais overrides. Sobe `SEQUENCE`
    do mestre e atualiza `LAST-MODIFIED` porque o conteúdo da série mudou.
    """
    _, cal = _carregar(raw)
    for ve in list(cal.walk("VEVENT")):
        try:
            atual = _extrair(ve, cal, fuso)
        except AppError:
            continue
        if (
            atual.uid == mestre.uid
            and atual.recurrence_id is not None
            and _mesmo_instante(atual.recurrence_id, recurrence_id)
        ):
            cal.subcomponents.remove(ve)

    ve_mestre = _vevent_do_evento(cal, mestre, fuso)
    atual_mestre = _extrair(ve_mestre, cal, fuso)
    exdates = list(atual_mestre.exdates)
    if not any(_mesmo_instante(existente, recurrence_id) for existente in exdates):
        exdates.append(recurrence_id)
    novo_mestre = replace(atual_mestre, exdates=tuple(exdates))
    _aplicar(ve_mestre, atual_mestre, novo_mestre, fuso, agora=agora)
    return cal.to_ical()


# --- leitura -------------------------------------------------------------
def _vevent_do_evento(cal: Calendar, evento: EventoICS, fuso) -> Event:
    """Acha o VEVENT correspondente (UID + RECURRENCE-ID) num recurso com vários."""
    candidatos = list(cal.walk("VEVENT"))
    if len(candidatos) == 1:
        return candidatos[0]
    for ve in candidatos:
        try:
            atual = _extrair(ve, cal, fuso)
        except AppError:
            continue
        if atual.uid == evento.uid and atual.recurrence_id == evento.recurrence_id:
            return ve
    raise ValidationError(
        VALIDACAO_FALHOU,
        message="VEVENT correspondente ao evento não encontrado no recurso.",
    )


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
            raise RecorrenciaNaoSuportada(details={"forma": "THISANDFUTURE"})
        recurrence_id = _converter_valor(prop_rec.dt, prop_rec, cal, fuso)
        if isinstance(recurrence_id, datetime):
            recurrence_id = recurrence_id.astimezone(UTC)

    if ve.get("RDATE") is not None:
        # 04-contrato-api.md §5: RDATE não é suportado nesta versão.
        raise RecorrenciaNaoSuportada(details={"forma": "RDATE"})

    rrule = None
    prop_rrule = ve.get("RRULE")
    if prop_rrule is not None:
        rrule = prop_rrule.to_ical().decode("utf-8").strip() or None

    status = None
    if ve.get("STATUS") is not None:
        status = str(ve.get("STATUS")).strip().upper() or None

    sequence = 0
    if ve.get("SEQUENCE") is not None:
        try:
            sequence = int(ve.get("SEQUENCE"))
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                VALIDACAO_FALHOU, message="SEQUENCE inválida no iCalendar."
            ) from exc
        if sequence < 0:
            raise ValidationError(
                VALIDACAO_FALHOU, message="SEQUENCE inválida no iCalendar."
            )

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
        sequence=sequence,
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
def _aplicar(
    ve: Event,
    atual: EventoICS | None,
    novo: EventoICS,
    fuso,
    *,
    agora: datetime | None = None,
) -> None:
    def mudou(campo: str) -> bool:
        return atual is None or getattr(atual, campo) != getattr(novo, campo)

    def definir(nome: str, valor) -> None:
        ve.pop(nome, None)
        if valor is not None:
            ve.add(nome, valor)

    conteudo_mudou = atual is not None and _mudou_conteudo(atual, novo)
    sequencia = _sequencia_final(atual, novo)
    if atual is None or sequencia != atual.sequence:
        definir("SEQUENCE", sequencia)
    if conteudo_mudou:
        definir("LAST-MODIFIED", (agora or datetime.now(UTC)).astimezone(UTC))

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
    inicio_mudou = mudou("inicio_utc") or mudou("dia_inteiro") or mudou("flutuante")
    fim_mudou = mudou("fim_utc") or mudou("dia_inteiro") or mudou("flutuante")
    if inicio_mudou:
        definir("DTSTART", _valor_data(novo.inicio_utc, novo, fuso))
    tem_duracao = ve.get("DURATION") is not None and ve.get("DTEND") is None
    if fim_mudou or (inicio_mudou and tem_duracao):
        if _manter_duracao(ve, novo):
            # RFC 5545: DTEND e DURATION nunca no mesmo VEVENT.
            definir("DURATION", _duracao(novo))
            ve.pop("DTEND", None)
        else:
            fim = _valor_data(novo.fim_utc, novo, fuso)
            if novo.dia_inteiro or novo.fim_utc != novo.inicio_utc or "DTEND" in ve:
                definir("DTEND", fim)
            ve.pop("DURATION", None)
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


_CAMPOS_DE_CONTEUDO = (
    "titulo",
    "local",
    "nota",
    "inicio_utc",
    "fim_utc",
    "dia_inteiro",
    "flutuante",
    "rrule",
    "exdates",
    "recurrence_id",
    "status",
)


def _mudou_conteudo(atual: EventoICS, novo: EventoICS) -> bool:
    return any(
        getattr(atual, campo) != getattr(novo, campo) for campo in _CAMPOS_DE_CONTEUDO
    )


def _sequencia_final(atual: EventoICS | None, novo: EventoICS) -> int:
    """Sobe `SEQUENCE` só com mudança de conteúdo (S09); criação começa em 0."""
    if atual is None:
        return max(novo.sequence, 0)
    if _mudou_conteudo(atual, novo):
        return max(novo.sequence, atual.sequence + 1)
    return novo.sequence


def _duracao(evento: EventoICS) -> timedelta | None:
    """Diferença positiva entre fim e início, ou None quando não dá para usar."""
    if evento.dia_inteiro:
        return None
    if not isinstance(evento.inicio_utc, datetime) or not isinstance(
        evento.fim_utc, datetime
    ):
        return None
    delta = evento.fim_utc - evento.inicio_utc
    return delta if delta > timedelta(0) else None


def _manter_duracao(ve: Event, novo: EventoICS) -> bool:
    """Mantém a forma do original: quem veio com DURATION continua com DURATION."""
    return (
        ve.get("DURATION") is not None
        and ve.get("DTEND") is None
        and _duracao(novo) is not None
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
