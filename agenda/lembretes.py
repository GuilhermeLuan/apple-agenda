"""VTODO (lembretes): leitura, criação e conclusão com serializador central."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from icalendar import Calendar, Todo

from agenda.errors import REQUISICAO_INVALIDA, VALIDACAO_FALHOU, ValidationError
from agenda.timezones import FUSO_PADRAO, UTC, como_tz, localizar

PRODID = "-//OpenBot//apple-agenda//PT-BR"


@dataclass(frozen=True)
class LembreteICS:
    uid: str
    titulo: str
    due_utc: datetime | date | None = None
    completed: bool = False
    completed_at: datetime | None = None
    nota: str = ""
    prioridade: int = 0
    status: str | None = None
    sequence: int = 0
    raw: bytes = b""


def _carregar(raw: bytes) -> Calendar:
    if not isinstance(raw, (bytes, bytearray)) or not bytes(raw).strip():
        raise ValidationError(VALIDACAO_FALHOU, message="Conteúdo iCalendar vazio.")
    try:
        return Calendar.from_ical(bytes(raw))
    except Exception as exc:
        raise ValidationError(REQUISICAO_INVALIDA, message="Conteúdo iCalendar inválido.") from exc


def parse_lembretes(raw: bytes, *, fuso: str | ZoneInfo | None = FUSO_PADRAO) -> list[LembreteICS]:
    cal = _carregar(raw)
    todos = list(cal.walk("VTODO"))
    if not todos:
        raise ValidationError(VALIDACAO_FALHOU, message="iCalendar sem VTODO.")
    return [_extrair(todo, fuso, bytes(raw)) for todo in todos]


def parse_lembrete(raw: bytes, *, fuso: str | ZoneInfo | None = FUSO_PADRAO) -> LembreteICS:
    return parse_lembretes(raw, fuso=fuso)[0]


def _extrair(todo: Todo, fuso, raw: bytes) -> LembreteICS:
    uid = str(todo.get("UID") or "").strip()
    if not uid:
        raise ValidationError(VALIDACAO_FALHOU, message="Lembrete sem UID.")

    due = None
    prop_due = todo.get("DUE")
    if prop_due is not None:
        due = _converter(prop_due.dt, prop_due, fuso)

    status = str(todo.get("STATUS") or "").strip().upper() or None
    completed_at = None
    prop_completed = todo.get("COMPLETED")
    if prop_completed is not None:
        valor = prop_completed.dt
        if isinstance(valor, datetime):
            if valor.tzinfo is None:
                tz = como_tz(fuso) or ZoneInfo(FUSO_PADRAO)
                valor = localizar(valor, tz)
            completed_at = valor.astimezone(UTC)
    completed = status == "COMPLETED" or completed_at is not None

    prioridade = 0
    if todo.get("PRIORITY") is not None:
        try:
            prioridade = int(todo.get("PRIORITY"))
        except (TypeError, ValueError) as exc:
            raise ValidationError(VALIDACAO_FALHOU, message="PRIORITY inválida.") from exc

    sequence = 0
    if todo.get("SEQUENCE") is not None:
        try:
            sequence = max(0, int(todo.get("SEQUENCE")))
        except (TypeError, ValueError):
            sequence = 0

    return LembreteICS(
        uid=uid,
        titulo=str(todo.get("SUMMARY") or ""),
        due_utc=due,
        completed=completed,
        completed_at=completed_at,
        nota=str(todo.get("DESCRIPTION") or ""),
        prioridade=prioridade,
        status=status,
        sequence=sequence,
        raw=raw,
    )


def _converter(valor: Any, prop: Any, fuso) -> datetime | date | None:
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            tzid = prop.params.get("TZID") if getattr(prop, "params", None) else None
            if tzid:
                try:
                    tz = ZoneInfo(str(tzid))
                except Exception:
                    tz = como_tz(fuso) or ZoneInfo(FUSO_PADRAO)
            else:
                tz = como_tz(fuso) or ZoneInfo(FUSO_PADRAO)
            return localizar(valor, tz).astimezone(UTC)
        return valor.astimezone(UTC)
    if isinstance(valor, date):
        return valor
    return None


def gerar_lembrete(lembrete: LembreteICS, *, fuso: str | ZoneInfo | None = FUSO_PADRAO) -> bytes:
    cal = Calendar()
    cal.add("PRODID", PRODID)
    cal.add("VERSION", "2.0")
    todo = Todo()
    todo.add("UID", lembrete.uid)
    todo.add("DTSTAMP", datetime.now(UTC))
    todo.add("SUMMARY", lembrete.titulo)
    if lembrete.due_utc is not None:
        todo.add("DUE", _normalizar_due(lembrete.due_utc, fuso))
    if lembrete.nota:
        todo.add("DESCRIPTION", lembrete.nota)
    todo.add("PRIORITY", int(lembrete.prioridade))
    todo.add("STATUS", "NEEDS-ACTION")
    if lembrete.sequence:
        todo.add("SEQUENCE", int(lembrete.sequence))
    cal.add_component(todo)
    return cal.to_ical()


def _normalizar_due(valor: datetime | date, fuso) -> datetime | date:
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            tz = como_tz(fuso) or ZoneInfo(FUSO_PADRAO)
            return localizar(valor, tz).astimezone(UTC)
        return valor.astimezone(UTC)
    return valor


def concluir_lembrete_bytes(
    raw: bytes,
    *,
    agora: datetime,
    fuso: str | ZoneInfo | None = FUSO_PADRAO,
) -> bytes:
    """Marca STATUS:COMPLETED e COMPLETED em UTC preservando o restante do VTODO."""
    cal = _carregar(raw)
    todos = list(cal.walk("VTODO"))
    if not todos:
        raise ValidationError(VALIDACAO_FALHOU, message="iCalendar sem VTODO.")
    todo = todos[0]
    todo.pop("STATUS", None)
    todo.add("STATUS", "COMPLETED")
    todo.pop("COMPLETED", None)
    todo.add("COMPLETED", agora.astimezone(UTC))
    try:
        seq = int(todo.get("SEQUENCE") or 0)
    except (TypeError, ValueError):
        seq = 0
    todo.pop("SEQUENCE", None)
    todo.add("SEQUENCE", seq + 1)
    todo.pop("LAST-MODIFIED", None)
    todo.add("LAST-MODIFIED", agora.astimezone(UTC))
    return cal.to_ical()
