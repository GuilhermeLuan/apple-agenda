"""Testes de fuso: IANA, VTIMEZONE, DST (buraco e ambiguidade) e UTC."""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from agenda.errors import FUSO_INVALIDO, VALIDACAO_FALHOU, ValidationError
from agenda.timezones import FusoInvalido, para_fuso, para_utc, resolver_fuso

UTC = timezone.utc

V_TIMEZONE_CUSTOM = (
    "BEGIN:VCALENDAR\r\n"
    "VERSION:2.0\r\n"
    "PRODID:-//teste//fuso//PT-BR\r\n"
    "BEGIN:VTIMEZONE\r\n"
    "TZID:Custom/Zone\r\n"
    "BEGIN:STANDARD\r\n"
    "DTSTART:19700101T000000\r\n"
    "TZOFFSETFROM:+0300\r\n"
    "TZOFFSETTO:+0300\r\n"
    "TZNAME:CST\r\n"
    "END:STANDARD\r\n"
    "END:VTIMEZONE\r\n"
    "BEGIN:VEVENT\r\n"
    "UID:abc-1\r\n"
    "DTSTART;TZID=Custom/Zone:20260310T090000\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def _calendario_custom():
    from icalendar import Calendar

    return Calendar.from_ical(V_TIMEZONE_CUSTOM.encode())


def test_resolver_fuso_iana():
    fuso = resolver_fuso("America/Sao_Paulo")
    self_offset = datetime(2026, 6, 1, tzinfo=fuso).utcoffset()
    assert self_offset is not None
    assert self_offset.total_seconds() == -3 * 3600


def test_resolver_fuso_vazio_devolve_none():
    assert resolver_fuso(None) is None
    assert resolver_fuso("") is None


def test_resolver_fuso_utc():
    assert resolver_fuso("UTC").utcoffset(datetime(2026, 1, 1)) is not None


def test_resolver_fuso_desconhecido_sem_vtimezone_422():
    with pytest.raises(FusoInvalido) as erro:
        resolver_fuso("Mars/Olympus")
    assert erro.value.status == 422
    assert erro.value.code == FUSO_INVALIDO


def test_resolver_fuso_desconhecido_usa_vtimezone():
    fuso = resolver_fuso("Custom/Zone", _calendario_custom())
    assert datetime(2026, 3, 10, 9, tzinfo=fuso).utcoffset().total_seconds() == 3 * 3600


def test_para_utc_de_aware():
    local = datetime(2026, 6, 1, 9, tzinfo=ZoneInfo("America/Sao_Paulo"))
    assert para_utc(local, "America/Sao_Paulo") == datetime(2026, 6, 1, 12, tzinfo=UTC)


def test_para_utc_de_ingenuo_usa_fuso_informado():
    assert para_utc(datetime(2026, 6, 1, 9), "America/Sao_Paulo") == datetime(
        2026, 6, 1, 12, tzinfo=UTC
    )


def test_para_utc_de_data_pura_e_meia_noite_utc():
    assert para_utc(date(2026, 12, 20)) == datetime(2026, 12, 20, tzinfo=UTC)


def test_para_utc_ingenuo_sem_fuso_422():
    with pytest.raises(FusoInvalido) as erro:
        para_utc(datetime(2026, 6, 1, 9), None)
    assert erro.value.code == FUSO_INVALIDO


def test_dst_buraco_desloca_para_frente():
    """02:30 de 2026-03-08 não existe em Nova York; vira 03:30 EDT (07:30Z)."""
    resultado = para_utc(datetime(2026, 3, 8, 2, 30), "America/New_York")
    assert resultado == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    assert para_fuso(resultado, "America/New_York").hour == 3
    assert para_fuso(resultado, "America/New_York").minute == 30


def test_dst_ambiguo_usa_primeira_ocorrencia():
    """01:30 de 2026-11-01 existe duas vezes em Nova York; fold=0 = EDT (-04:00)."""
    resultado = para_utc(datetime(2026, 11, 1, 1, 30), "America/New_York")
    assert resultado == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert resultado.astimezone(ZoneInfo("America/New_York")).utcoffset().total_seconds() == (
        -4 * 3600
    )


def test_para_fuso_devolve_aware_no_fuso_pedido():
    resultado = para_fuso(datetime(2026, 6, 1, 12, tzinfo=UTC), "America/Sao_Paulo", "inicio")
    assert resultado.hour == 9
    assert resultado.tzinfo is not None
    assert resultado.utcoffset().total_seconds() == -3 * 3600


def test_para_fuso_recusa_data_ingenua():
    with pytest.raises(ValidationError) as erro:
        para_fuso(datetime(2026, 6, 1, 12), "America/Sao_Paulo", "inicio")
    assert erro.value.status == 400
    assert erro.value.code == VALIDACAO_FALHOU
    assert "inicio" in erro.value.message


def test_para_fuso_com_fuso_invalido_422():
    with pytest.raises(FusoInvalido):
        para_fuso(datetime(2026, 6, 1, 12, tzinfo=UTC), "Planeta/Errado")
