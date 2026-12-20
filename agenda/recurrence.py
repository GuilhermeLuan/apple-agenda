"""Expansão de recorrência do subconjunto da v1 (03 §5.3, §5.4).

Usa `recurring-ical-events` para RRULE/EXDATE/override/DST e valida antes o
subconjunto aceito, para nunca "inventar" data. A visualização de uma
ocorrência cancelada é responsabilidade de quem chama (a listagem omite; a
leitura por id devolve).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import recurring_ical_events
from icalendar import Calendar

from agenda.errors import RECORRENCIA_NAO_SUPORTADA, RRULE_NAO_SUPORTADA, AppError
from agenda.ics import EventoICS
from agenda.timezones import FUSO_PADRAO, UTC, localizar

log = logging.getLogger("agenda.recurrence")
log.addHandler(logging.NullHandler())

MAX_OCORRENCIAS_SERIE = 10_000

_FREQS = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
_CHAVES = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "WKST", "BYMONTHDAY"}
_DIAS = {"MO", "TU", "WE", "TH", "FR", "SA", "SU"}


class RruleNaoSuportada(AppError):
    status = 422
    code = RRULE_NAO_SUPORTADA


class RecorrenciaNaoSuportada(AppError):
    status = 422
    code = RECORRENCIA_NAO_SUPORTADA


@dataclass(frozen=True)
class Ocorrencia:
    inicio: datetime | date
    fim: datetime | date
    titulo: str
    status: str
    recurrence_id: datetime | date | None
    dia_inteiro: bool
    local: str = ""
    nota: str = ""
    flutuante: bool = False
    uid: str = ""
    rrule: str | None = None


def expandir(
    eventos: list[EventoICS],
    inicio: datetime,
    fim: datetime,
) -> list[Ocorrencia]:
    """Ocorrências da série em [inicio, fim), ordenadas por início."""
    if not isinstance(inicio, datetime) or not isinstance(fim, datetime):
        raise ValueError("inicio e fim precisam ser datetime")
    if inicio.tzinfo is None:
        inicio = inicio.replace(tzinfo=UTC)
    if fim.tzinfo is None:
        fim = fim.replace(tzinfo=UTC)
    inicio = inicio.astimezone(UTC)
    fim = fim.astimezone(UTC)

    if not eventos:
        return []
    mestres = [e for e in eventos if e.recurrence_id is None]
    if not mestres:
        log.warning("override orfao ignorado uid=%s", eventos[0].uid)
        return []
    mestre = mestres[0]

    if isinstance(mestre.inicio_utc, datetime):
        if mestre.inicio_utc.astimezone(UTC) >= fim:
            return []
    else:
        inicio_data = datetime.combine(mestre.inicio_utc, time.min, tzinfo=UTC)
        if inicio_data >= fim:
            return []

    if (mestre.status or "").upper() == "CANCELLED":
        return []

    if mestre.rrule:
        validar_rrule(mestre.rrule, mestre)

    if mestre.rrule:
        ocs = _expandir_rrule(mestre, inicio, fim)
    else:
        ocs = _unico(mestre, inicio, fim)

    ocs = [oc for oc in ocs if oc.status != "cancelled"]
    if len(ocs) > MAX_OCORRENCIAS_SERIE:
        raise AppError("RESULTADO_MUITO_GRANDE")
    ocs.sort(key=_chave_ordem)
    return ocs


def _unico(mestre: EventoICS, inicio: datetime, fim: datetime) -> list[Ocorrencia]:
    valor_inicio = mestre.inicio_utc
    if isinstance(valor_inicio, datetime):
        valor_inicio = valor_inicio.astimezone(UTC)
        if not (inicio <= valor_inicio < fim):
            return []
    else:
        if not (inicio <= datetime.combine(valor_inicio, time.min, tzinfo=UTC) < fim):
            return []
    fim_valor = mestre.fim_utc
    if isinstance(fim_valor, datetime):
        fim_valor = fim_valor.astimezone(UTC)
    return [
        Ocorrencia(
            inicio=valor_inicio,
            fim=fim_valor,
            titulo=mestre.titulo,
            status=(mestre.status or "confirmed").lower(),
            recurrence_id=None,
            dia_inteiro=mestre.dia_inteiro,
            local=mestre.local,
            nota=mestre.nota,
            flutuante=mestre.flutuante,
            uid=mestre.uid,
            rrule=mestre.rrule,
        )
    ]


def _expandir_rrule(mestre: EventoICS, inicio: datetime, fim: datetime) -> list[Ocorrencia]:
    if not mestre.raw:
        return []
    try:
        cal = Calendar.from_ical(mestre.raw)
    except Exception as exc:  # já passou por parse_eventos; defensivo
        raise AppError(RECORRENCIA_NAO_SUPORTADA, details={"forma": "RDATE"}) from exc

    folga = timedelta(days=2)
    try:
        componentes = list(
            recurring_ical_events.of(cal).between(inicio - folga, fim + folga)
        )
    except Exception as exc:
        raise RruleNaoSuportada(
            details={"rule": mestre.rrule, "event_id": mestre.uid, "uid": mestre.uid}
        ) from exc

    saida: list[Ocorrencia] = []
    for comp in componentes:
        try:
            oc = _componente_para_ocorrencia(comp, mestre)
        except AppError:
            raise
        except Exception:
            continue
        if oc is None:
            continue
        if not _dentro_da_janela(oc.inicio, inicio, fim):
            continue
        if oc.status == "cancelled":
            continue
        saida.append(oc)
    return saida


def _componente_para_ocorrencia(comp, mestre: EventoICS) -> Ocorrencia | None:
    prop_inicio = comp.get("DTSTART")
    if prop_inicio is None:
        return None
    inicio = _valor_dt(prop_inicio.dt)
    dia_inteiro = isinstance(inicio, date) and not isinstance(inicio, datetime)

    prop_fim = comp.get("DTEND")
    if prop_fim is not None:
        fim = _valor_dt(prop_fim.dt)
    elif comp.get("DURATION") is not None:
        duracao = comp["DURATION"].dt
        if isinstance(duracao, timedelta):
            fim = inicio + duracao
        else:
            fim = inicio
    else:
        fim = inicio + timedelta(days=1) if dia_inteiro else inicio

    rid = None
    prop_rid = comp.get("RECURRENCE-ID")
    if prop_rid is not None:
        rid = _valor_rid(prop_rid.dt)

    status = str(comp.get("STATUS") or "CONFIRMED").strip().lower() or "confirmed"
    return Ocorrencia(
        inicio=inicio,
        fim=fim,
        titulo=str(comp.get("SUMMARY") or ""),
        status=status,
        recurrence_id=rid,
        dia_inteiro=dia_inteiro or mestre.dia_inteiro,
        local=str(comp.get("LOCATION") or ""),
        nota=str(comp.get("DESCRIPTION") or ""),
        flutuante=mestre.flutuante,
        uid=mestre.uid,
        rrule=mestre.rrule,
    )


def _valor_dt(valor: date | datetime) -> date | datetime:
    """Mantém o fuso original do componente (o handler converte ao serializar)."""
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            fuso = ZoneInfo(FUSO_PADRAO)
            return localizar(valor, fuso)
        return valor
    return valor


def _valor_rid(valor: date | datetime) -> date | datetime:
    """RECURRENCE-ID normalizado em UTC, como manda 03 §5.4."""
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            fuso = ZoneInfo(FUSO_PADRAO)
            return localizar(valor, fuso).astimezone(UTC)
        return valor.astimezone(UTC)
    return valor


def _dentro_da_janela(valor: date | datetime, inicio: datetime, fim: datetime) -> bool:
    if isinstance(valor, datetime):
        return inicio <= valor.astimezone(UTC) < fim
    momento = datetime.combine(valor, time.min, tzinfo=UTC)
    return inicio <= momento < fim


def _chave_ordem(oc: Ocorrencia) -> tuple[datetime, str]:
    if isinstance(oc.inicio, datetime):
        return (oc.inicio.astimezone(UTC), "")
    return (datetime.combine(oc.inicio, time.min, tzinfo=UTC), oc.titulo)


def validar_rrule(regra: str, evento: EventoICS) -> None:
    """Valida o subconjunto do ADR-004; levantando 422 com rule e uid."""
    erros = _erros_rrule(regra, evento)
    if erros:
        raise RruleNaoSuportada(
            details={
                "rule": regra,
                "event_id": evento.uid,
                "uid": evento.uid,
            }
        )


def rrule_suportada(regra: str, *, dia_inicio: int | None = None) -> bool:
    class _Fake:
        uid = ""
        inicio_utc = None

    fake = _Fake()
    if dia_inicio is not None:
        fake.inicio_utc = date(2026, 1, dia_inicio)
    return not _erros_rrule(regra, fake)  # type: ignore[arg-type]


def _erros_rrule(regra: str, evento: EventoICS) -> bool:
    if not isinstance(regra, str) or not regra or len(regra) > 512:
        return True
    partes: dict[str, str] = {}
    for pedaco in regra.split(";"):
        if not pedaco or "=" not in pedaco:
            return True
        chave, valor = pedaco.split("=", 1)
        chave = chave.strip().upper()
        valor = valor.strip().upper()
        if not chave or not valor or chave in partes:
            return True
        partes[chave] = valor

    for chave in partes:
        if chave not in _CHAVES:
            return True

    freq = partes.get("FREQ")
    if freq not in _FREQS:
        return True

    if "COUNT" in partes and "UNTIL" in partes:
        return True
    if "INTERVAL" in partes:
        if not partes["INTERVAL"].isdigit() or int(partes["INTERVAL"]) < 1:
            return True
    if "COUNT" in partes:
        if not partes["COUNT"].isdigit() or int(partes["COUNT"]) < 1:
            return True
    if "UNTIL" in partes:
        if not re.match(r"^\d{8}(T\d{6}Z?)?$", partes["UNTIL"]):
            return True
        tentativa = partes["UNTIL"]
        try:
            if "T" in tentativa:
                datetime.strptime(tentativa.rstrip("Z"), "%Y%m%dT%H%M%S")
            else:
                datetime.strptime(tentativa, "%Y%m%d")
        except ValueError:
            return True
    if "WKST" in partes and partes["WKST"] != "MO":
        return True
    if "BYDAY" in partes:
        if freq not in {"WEEKLY", "DAILY"}:
            return True
        for dia in partes["BYDAY"].split(","):
            if dia not in _DIAS:
                return True
    if "BYMONTHDAY" in partes:
        if freq != "MONTHLY":
            return True
        valores = partes["BYMONTHDAY"].split(",")
        if len(valores) != 1 or not valores[0].isdigit():
            return True
        dia_inicio = None
        inicial = getattr(evento, "inicio_utc", None)
        if isinstance(inicial, datetime):
            dia_inicio = inicial.day
        elif isinstance(inicial, date):
            dia_inicio = inicial.day
        if dia_inicio is not None and int(valores[0]) != dia_inicio:
            return True
    return False
