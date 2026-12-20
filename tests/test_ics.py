"""Testes do parser/gerador ICS: casos escritos à mão e ida e volta."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar, Event, vRecur

from agenda.errors import RECORRENCIA_NAO_SUPORTADA, VALIDACAO_FALHOU, ValidationError
from agenda.ics import (
    EventoICS,
    RecorrenciaNaoSuportada,
    adicionar_override,
    excluir_ocorrencia,
    gerar_evento,
    parse_evento,
    parse_eventos,
)
from agenda.timezones import FusoInvalido, para_fuso, para_utc, resolver_fuso

UTC = timezone.utc


def _ics(*linhas: str) -> bytes:
    return ("\r\n".join(linhas) + "\r\n").encode("utf-8")


SIMPLES = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//simples//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-simples-1",
    "DTSTAMP:20261201T120000Z",
    "DTSTART;TZID=America/Sao_Paulo:20261211T090000",
    "DTEND;TZID=America/Sao_Paulo:20261211T103000",
    "SUMMARY:Reunião de planejamento da equipe de plataforma e ",
    " infraestrutura",
    "DESCRIPTION:Primeira linha\\nSegunda linha com acentuação",
    "LOCATION:Sala 3",
    "END:VEVENT",
    "END:VCALENDAR",
)

DIA_INTEIRO = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//dia-inteiro//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-dia-inteiro-1",
    "DTSTART;VALUE=DATE:20261220",
    "DTEND;VALUE=DATE:20261222",
    "SUMMARY:Férias de fim de ano",
    "END:VEVENT",
    "END:VCALENDAR",
)

LISBOA = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//lisboa//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-lisboa-1",
    "DTSTART;TZID=Europe/Lisbon:20260701T090000",
    "DTEND;TZID=Europe/Lisbon:20260701T100000",
    "SUMMARY:Chamada com Lisboa",
    "END:VEVENT",
    "END:VCALENDAR",
)

TZID_DESCONHECIDO_COM_VTIMEZONE = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//vtimezone//PT-BR",
    "BEGIN:VTIMEZONE",
    "TZID:Custom/Zone",
    "BEGIN:STANDARD",
    "DTSTART:19700101T000000",
    "TZOFFSETFROM:+0300",
    "TZOFFSETTO:+0300",
    "TZNAME:CST",
    "END:STANDARD",
    "END:VTIMEZONE",
    "BEGIN:VEVENT",
    "UID:evt-custom-1",
    "DTSTART;TZID=Custom/Zone:20260310T090000",
    "DTEND;TZID=Custom/Zone:20260310T100000",
    "SUMMARY:Fuso que só existe no bloco",
    "END:VEVENT",
    "END:VCALENDAR",
)

TZID_DESCONHECIDO_SEM_VTIMEZONE = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//sem-fuso//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-marte-1",
    "DTSTART;TZID=Mars/Olympus:20260310T090000",
    "SUMMARY:Fuso marciano",
    "END:VEVENT",
    "END:VCALENDAR",
)

DST_BURACO = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//dst//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-dst-1",
    "DTSTART;TZID=America/New_York:20260308T023000",
    "DTEND;TZID=America/New_York:20260308T033000",
    "SUMMARY:Hora que não existe",
    "END:VEVENT",
    "END:VCALENDAR",
)

DST_AMBIGUO = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//dst-ambiguo//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-dst-2",
    "DTSTART;TZID=America/New_York:20261101T013000",
    "SUMMARY:Hora que existe duas vezes",
    "END:VEVENT",
    "END:VCALENDAR",
)

FLUTUANTE = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//flutuante//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-flutuante-1",
    "DTSTART:20261211T090000",
    "DTEND:20261211T100000",
    "SUMMARY:Sem fuso no arquivo",
    "END:VEVENT",
    "END:VCALENDAR",
)

RECORRENCIA_COM_RANGE = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//range//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-range-1",
    "DTSTART;TZID=America/Sao_Paulo:20261218T090000",
    "RECURRENCE-ID;TZID=America/Sao_Paulo;RANGE=THISANDFUTURE:20261218T090000",
    "SUMMARY:Ocorrência que muda a série",
    "END:VEVENT",
    "END:VCALENDAR",
)


def _calendario_gerado(
    *,
    com_recurrence_id: bool = False,
) -> bytes:
    """Fixture gerada pelo próprio icalendar (não escrita à mão)."""
    evento = Event()
    evento.add("UID", "evt-serie-1")
    evento.add("DTSTART", datetime(2026, 7, 1, 9, tzinfo=ZoneInfo("Europe/Berlin")))
    evento.add("DTEND", datetime(2026, 7, 1, 10, tzinfo=ZoneInfo("Europe/Berlin")))
    if com_recurrence_id:
        evento.add(
            "RECURRENCE-ID",
            datetime(2026, 7, 8, 9, tzinfo=ZoneInfo("Europe/Berlin")),
        )
    else:
        evento.add("RRULE", vRecur.from_ical("FREQ=WEEKLY;COUNT=5;BYDAY=WE"))
        evento.add("EXDATE", datetime(2026, 7, 15, 9, tzinfo=ZoneInfo("Europe/Berlin")))
    evento.add("X-CUSTOM", "valor-preservado")
    evento.add("X-OUTRO", "42")
    calendario = Calendar()
    calendario.add("PRODID", "-//teste//gerado//PT-BR")
    calendario.add("VERSION", "2.0")
    calendario.add_component(evento)
    return calendario.to_ical()


# --- leitura -------------------------------------------------------------
def test_simples_converte_para_utc_e_desdobra_linha():
    evento = parse_evento(SIMPLES)
    assert evento.uid == "evt-simples-1"
    assert evento.inicio_utc == datetime(2026, 12, 11, 12, tzinfo=UTC)
    assert evento.fim_utc == datetime(2026, 12, 11, 13, 30, tzinfo=UTC)
    assert evento.dia_inteiro is False
    assert evento.flutuante is False
    assert evento.titulo == (
        "Reunião de planejamento da equipe de plataforma e infraestrutura"
    )
    assert evento.nota == "Primeira linha\nSegunda linha com acentuação"
    assert evento.local == "Sala 3"
    assert evento.raw == SIMPLES


def test_dia_inteiro_fim_exclusivo_sem_hora():
    evento = parse_evento(DIA_INTEIRO)
    assert evento.dia_inteiro is True
    assert evento.inicio_utc == date(2026, 12, 20)
    assert evento.fim_utc == date(2026, 12, 22)
    gerado = gerar_evento(evento)
    assert b"DTSTART;VALUE=DATE:20261220" in gerado
    assert b"DTEND;VALUE=DATE:20261222" in gerado
    assert b"T000000" not in gerado
    assert parse_evento(gerado).dia_inteiro is True


def test_fuso_europeu():
    evento = parse_evento(LISBOA)
    assert evento.inicio_utc == datetime(2026, 7, 1, 8, tzinfo=UTC)


def test_tzid_desconhecido_usa_offset_do_vtimezone():
    evento = parse_evento(TZID_DESCONHECIDO_COM_VTIMEZONE)
    assert evento.inicio_utc == datetime(2026, 3, 10, 6, tzinfo=UTC)
    assert evento.fim_utc == datetime(2026, 3, 10, 7, tzinfo=UTC)


def test_tzid_desconhecido_sem_vtimezone_422():
    with pytest.raises(FusoInvalido) as erro:
        parse_evento(TZID_DESCONHECIDO_SEM_VTIMEZONE)
    assert erro.value.status == 422


def test_dst_buraco_desloca_para_frente():
    evento = parse_evento(DST_BURACO)
    assert evento.inicio_utc == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)


def test_dst_ambiguo_usa_primeira_ocorrencia():
    evento = parse_evento(DST_AMBIGUO)
    assert evento.inicio_utc == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)


def test_flutuante_usa_fuso_da_requisicao_e_marca_flag():
    evento = parse_evento(FLUTUANTE, fuso="America/Sao_Paulo")
    assert evento.flutuante is True
    assert evento.inicio_utc == datetime(2026, 12, 11, 12, tzinfo=UTC)
    # Em dezembro Lisboa está em WET (+00:00): 09:00 local é 09:00Z.
    outro = parse_evento(FLUTUANTE, fuso="Europe/Lisbon")
    assert outro.inicio_utc == datetime(2026, 12, 11, 9, tzinfo=UTC)


def test_rrule_exdate_e_x_preservados_na_ida_e_volta():
    original = _calendario_gerado()
    evento = parse_evento(original)
    assert evento.rrule == "FREQ=WEEKLY;COUNT=5;BYDAY=WE"
    assert len(evento.exdates) == 1
    assert evento.exdates[0] == datetime(2026, 7, 15, 7, tzinfo=UTC)

    gerado = gerar_evento(evento)
    assert b"X-CUSTOM:valor-preservado" in gerado
    assert b"X-OUTRO:42" in gerado

    devolta = parse_evento(gerado)
    assert devolta.uid == evento.uid
    assert devolta.rrule == evento.rrule
    assert devolta.exdates == evento.exdates
    assert devolta.inicio_utc == evento.inicio_utc
    assert devolta.fim_utc == evento.fim_utc
    assert b"X-CUSTOM:valor-preservado" in gerar_evento(devolta)


def test_recurrence_id_preservado_na_ida_e_volta():
    evento = parse_evento(_calendario_gerado(com_recurrence_id=True))
    assert evento.recurrence_id == datetime(2026, 7, 8, 7, tzinfo=UTC)
    devolta = parse_evento(gerar_evento(evento))
    assert devolta.recurrence_id == evento.recurrence_id


def test_rdate_e_recusado():
    bruto = _ics(
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//teste//rdate//PT-BR",
        "BEGIN:VEVENT",
        "UID:evt-rdate-1",
        "DTSTART;TZID=America/Sao_Paulo:20261211T090000",
        "RRULE:FREQ=WEEKLY;COUNT=3",
        "RDATE;TZID=America/Sao_Paulo:20261220T140000",
        "SUMMARY:Datas avulsas",
        "END:VEVENT",
        "END:VCALENDAR",
    )
    with pytest.raises(RecorrenciaNaoSuportada) as erro:
        parse_evento(bruto)
    assert erro.value.status == 422
    assert erro.value.code == RECORRENCIA_NAO_SUPORTADA


def test_flutuante_ida_e_volta_continua_flutuante():
    evento = parse_evento(FLUTUANTE, fuso="America/Sao_Paulo")
    gerado = gerar_evento(evento, fuso="America/Sao_Paulo")
    assert b"DTSTART:20261211T090000" in gerado
    assert b"TZID" not in gerado
    devolta = parse_evento(gerado, fuso="America/Sao_Paulo")
    assert devolta.flutuante is True
    assert devolta.inicio_utc == evento.inicio_utc


def test_recurrence_id_com_range_e_recusado():
    with pytest.raises(RecorrenciaNaoSuportada) as erro:
        parse_evento(RECORRENCIA_COM_RANGE)
    assert erro.value.status == 422
    assert erro.value.code == RECORRENCIA_NAO_SUPORTADA


def test_alterar_titulo_preserva_o_resto():
    evento = parse_evento(_calendario_gerado())
    alterado = replace(evento, titulo="Título novo")
    devolta = parse_evento(gerar_evento(alterado))
    assert devolta.titulo == "Título novo"
    assert devolta.uid == evento.uid
    assert devolta.rrule == evento.rrule
    assert devolta.exdates == evento.exdates
    assert b"X-CUSTOM:valor-preservado" in gerar_evento(alterado)


def test_gerar_evento_novo_e_reler():
    novo = EventoICS(
        uid="evt-novo-1",
        inicio_utc=datetime(2027, 1, 5, 15, tzinfo=UTC),
        fim_utc=datetime(2027, 1, 5, 16, tzinfo=UTC),
        titulo="Criado do zero",
        local="Escritório",
        nota="Linha 1\nLinha 2",
    )
    gerado = gerar_evento(novo)
    devolta = parse_evento(gerado)
    assert devolta.uid == "evt-novo-1"
    assert devolta.titulo == "Criado do zero"
    assert devolta.nota == "Linha 1\nLinha 2"
    assert devolta.inicio_utc == novo.inicio_utc
    assert devolta.fim_utc == novo.fim_utc


def test_gerar_evento_aceita_data_do_ics():
    evento = parse_evento(DIA_INTEIRO)
    assert isinstance(gerar_evento(evento), bytes)
    assert evento.fim_utc > evento.inicio_utc


def test_ics_vazio_e_invalido():
    with pytest.raises(ValidationError) as erro:
        parse_evento(b"")
    assert erro.value.code == VALIDACAO_FALHOU
    with pytest.raises(ValidationError):
        parse_evento(b"isto nao e um ics")


def test_nada_de_data_ingenua_saindo_do_modulo():
    for bruto in (SIMPLES, DIA_INTEIRO, LISBOA, TZID_DESCONHECIDO_COM_VTIMEZONE,
                  DST_BURACO, DST_AMBIGUO, FLUTUANTE, _calendario_gerado(),
                  _calendario_gerado(com_recurrence_id=True)):
        evento = parse_evento(bruto)
        for campo in (evento.inicio_utc, evento.fim_utc):
            if isinstance(campo, datetime):
                assert campo.tzinfo is not None, bruto[:40]
            else:
                assert evento.dia_inteiro, bruto[:40]
        for exdate in evento.exdates:
            if isinstance(exdate, datetime):
                assert exdate.tzinfo is not None, bruto[:40]
        if isinstance(evento.recurrence_id, datetime):
            assert evento.recurrence_id.tzinfo is not None, bruto[:40]


def test_exdate_de_dia_inteiro_continua_data():
    bruto = _ics(
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//teste//exdate-dia//PT-BR",
        "BEGIN:VEVENT",
        "UID:evt-exdate-dia",
        "DTSTART;VALUE=DATE:20261220",
        "DTEND;VALUE=DATE:20261221",
        "RRULE:FREQ=DAILY;COUNT=3",
        "EXDATE;VALUE=DATE:20261221",
        "SUMMARY:Feriado",
        "END:VEVENT",
        "END:VCALENDAR",
    )
    evento = parse_evento(bruto)
    assert evento.exdates == (date(2026, 12, 21),)
    devolta = parse_evento(gerar_evento(evento))
    assert devolta.exdates == (date(2026, 12, 21),)


# --- fixtures do QA (INI-6): usar o material real, não inventar ----------
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _fixture(nome: str) -> bytes:
    return (FIXTURES / nome).read_bytes()


def test_fixture_tzid_sao_paulo_vira_utc():
    evento = parse_evento(_fixture("simples_com_tzid_sao_paulo.ics"))
    assert evento.uid == "qa-fixture-simples-tzid-0001"
    assert evento.inicio_utc == datetime(2026, 3, 10, 12, tzinfo=UTC)
    assert evento.fim_utc == datetime(2026, 3, 10, 13, tzinfo=UTC)
    assert evento.titulo == "Reunião de teste"
    assert evento.local == "Sala de teste"
    assert isinstance(evento.inicio_utc, datetime)
    assert evento.inicio_utc.tzinfo is not None


def test_fixture_dia_inteiro_volta_como_date_sem_hora():
    evento = parse_evento(_fixture("dia_inteiro.ics"))
    assert evento.dia_inteiro is True
    assert evento.inicio_utc == date(2026, 3, 10)
    assert evento.fim_utc == date(2026, 3, 11)
    assert isinstance(evento.inicio_utc, date)
    assert not isinstance(evento.inicio_utc, datetime)
    assert isinstance(evento.fim_utc, date)
    assert not isinstance(evento.fim_utc, datetime)
    gerado = gerar_evento(evento)
    assert b"DTSTART;VALUE=DATE:20260310" in gerado
    assert b"T000000" not in gerado
    assert parse_evento(gerado).inicio_utc == date(2026, 3, 10)


def test_fixture_escaping_de_titulo_e_local():
    evento = parse_evento(_fixture("titulo_com_escaping.ics"))
    assert evento.titulo == "Reunião de teste, pauta; revisão \\ final"
    assert evento.local == "Sala de teste, prédio B; 2º andar"
    assert "virgula, ponto e virgula; e barra invertida \\" in evento.nota


def test_fixture_descricao_com_quebra_de_linha():
    evento = parse_evento(_fixture("descricao_com_quebra_de_linha.ics"))
    assert evento.nota == "Primeira linha.\nSegunda linha.\nTerceira linha."


def test_fixture_vtimezone_berlim():
    evento = parse_evento(_fixture("vtimezone_europa_berlim.ics"))
    assert evento.inicio_utc == datetime(2026, 7, 15, 7, tzinfo=UTC)


def test_fixture_dst_europeu_mantem_0900_local():
    bruto = _fixture("serie_semanal_europa_atravessa_dst.ics")
    evento = parse_evento(bruto)
    # 23/03/2026 ainda é CET (+01:00): 09:00 local = 08:00Z.
    assert evento.inicio_utc == datetime(2026, 3, 23, 8, tzinfo=UTC)

    fuso = resolver_fuso("Europe/Berlin", Calendar.from_ical(bruto))
    antes = datetime(2026, 3, 23, 9)
    depois = datetime(2026, 4, 13, 9)
    # Hora local continua 09:00; o offset muda de +01:00 para +02:00.
    assert para_utc(antes, fuso) == datetime(2026, 3, 23, 8, tzinfo=UTC)
    assert para_utc(depois, fuso) == datetime(2026, 4, 13, 7, tzinfo=UTC)
    assert para_fuso(para_utc(antes, fuso), fuso).hour == 9
    assert para_fuso(para_utc(depois, fuso), fuso).hour == 9


def test_fixture_mensal_dia_31_preserva_regra():
    evento = parse_evento(_fixture("mensal_dia_31.ics"))
    # O icalendar reordena as partes da RRULE (COUNT antes de BYMONTHDAY):
    # comparamos a regra pela semântica, não pelo texto original.
    assert vRecur.from_ical(evento.rrule) == vRecur.from_ical(
        "FREQ=MONTHLY;BYMONTHDAY=31;COUNT=6"
    )
    assert "FREQ=MONTHLY" in evento.rrule
    assert "BYMONTHDAY=31" in evento.rrule
    devolta = parse_evento(gerar_evento(evento))
    assert devolta.rrule == evento.rrule
    assert devolta.inicio_utc == evento.inicio_utc


def test_fixture_override_tem_recurrence_id_e_horario_novo():
    bruto = _fixture("serie_semanal_com_override.ics")
    mestre, override = parse_eventos(bruto)
    assert len(parse_eventos(bruto)) == 2
    assert mestre.recurrence_id is None
    assert mestre.rrule == "FREQ=WEEKLY;COUNT=4"
    assert override.recurrence_id == datetime(2026, 3, 16, 13, tzinfo=UTC)
    assert override.inicio_utc == datetime(2026, 3, 16, 18, tzinfo=UTC)
    assert override.titulo == "Reunião de teste remarcada"
    devolta = parse_eventos(gerar_evento(override))
    assert devolta[1].recurrence_id == override.recurrence_id
    assert devolta[1].inicio_utc == override.inicio_utc
    assert devolta[0].rrule == mestre.rrule


def test_fixture_recurso_com_dois_vevents_nao_perde_override():
    bruto = _fixture("serie_semanal_com_ocorrencia_cancelada.ics")
    eventos = parse_eventos(bruto)
    assert len(eventos) == 2
    mestre, cancelada = eventos
    assert mestre.status is None
    assert mestre.recurrence_id is None
    assert cancelada.uid == mestre.uid
    assert cancelada.recurrence_id == datetime(2026, 4, 13, 14, tzinfo=UTC)
    assert cancelada.status == "CANCELLED"

    gerado = gerar_evento(cancelada)
    assert gerado.count(b"BEGIN:VEVENT") == 2
    assert b"STATUS:CANCELLED" in gerado
    novamente = parse_eventos(gerado)
    assert len(novamente) == 2
    assert novamente[1].status == "CANCELLED"
    assert novamente[1].recurrence_id == cancelada.recurrence_id


def test_parse_evento_recusa_recurso_com_varios_vevents():
    with pytest.raises(ValidationError) as erro:
        parse_evento(_fixture("serie_semanal_com_ocorrencia_cancelada.ics"))
    assert erro.value.status == 400
    assert "parse_eventos" in erro.value.message


# --- INI-10: fix de escrita (DURATION x DTEND e SEQUENCE) -----------------
COM_DURACAO = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//duracao//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-duration-1",
    "DTSTAMP:20261201T120000Z",
    "DTSTART:20261211T140000Z",
    "DURATION:PT1H",
    "SUMMARY:Evento com duracao",
    "END:VEVENT",
    "END:VCALENDAR",
)


def test_duracao_e_mantida_ao_mudar_o_inicio_sem_dtend():
    evento = parse_evento(COM_DURACAO)
    assert evento.fim_utc - evento.inicio_utc == timedelta(hours=1)

    movido = replace(
        evento,
        inicio_utc=evento.inicio_utc + timedelta(hours=2),
        fim_utc=evento.fim_utc + timedelta(hours=2),
    )
    saida = gerar_evento(movido)

    assert b"DTEND" not in saida
    assert b"DURATION:PT1H" in saida
    devolta = parse_evento(saida)
    assert devolta.inicio_utc == movido.inicio_utc
    assert devolta.fim_utc - devolta.inicio_utc == timedelta(hours=1)


def test_duracao_e_recalculada_quando_o_fim_muda():
    evento = parse_evento(COM_DURACAO)
    esticado = replace(evento, fim_utc=evento.fim_utc + timedelta(hours=2))
    saida = gerar_evento(esticado)

    assert b"DTEND" not in saida
    assert b"DURATION:PT3H" in saida
    assert parse_evento(saida).fim_utc - esticado.inicio_utc == timedelta(hours=3)


def test_quem_veio_com_dtend_continua_com_dtend_e_sem_duration():
    evento = parse_evento(SIMPLES)
    saida = gerar_evento(replace(evento, inicio_utc=evento.inicio_utc + timedelta(hours=1),
                                 fim_utc=evento.fim_utc + timedelta(hours=1)))
    assert b"DTEND" in saida
    assert b"DURATION" not in saida


COM_SEQUENCE = _ics(
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//teste//sequence//PT-BR",
    "BEGIN:VEVENT",
    "UID:evt-sequence-1",
    "DTSTAMP:20261201T120000Z",
    "DTSTART:20261211T140000Z",
    "DTEND:20261211T150000Z",
    "SEQUENCE:1",
    "SUMMARY:Original",
    "END:VEVENT",
    "END:VCALENDAR",
)


def test_sequence_sobe_com_mudanca_de_conteudo():
    evento = parse_evento(COM_SEQUENCE)
    assert evento.sequence == 1

    saida = gerar_evento(replace(evento, titulo="Titulo novo"))
    assert b"SEQUENCE:2" in saida
    assert parse_evento(saida).sequence == 2


def test_sequence_nao_sobe_sem_mudanca_de_conteudo():
    evento = parse_evento(COM_SEQUENCE)
    sem_mudanca = gerar_evento(evento)
    assert b"SEQUENCE:1" in sem_mudanca
    assert parse_evento(sem_mudanca).sequence == 1

    # etag/raw nao sao conteudo do evento: nao disparam SEQUENCE novo.
    so_metadado = gerar_evento(replace(evento, etag='"abc"', raw=b""))
    assert parse_evento(so_metadado).sequence == 1


def test_evento_novo_nasce_com_sequence_zero():
    novo = EventoICS(
        uid="evt-novo-seq-0",
        inicio_utc=datetime(2027, 2, 1, 12, tzinfo=UTC),
        fim_utc=datetime(2027, 2, 1, 13, tzinfo=UTC),
        titulo="Novo",
    )
    saida = gerar_evento(novo)
    assert b"SEQUENCE:0" in saida
    assert parse_evento(saida).sequence == 0


def test_texto_com_carga_fica_texto_e_nao_cria_componente():
    titulo = "Reuniao\r\nATTENDEE:mailto:atacante@example.com; , \\ BEGIN:VEVENT"
    nota = "linha 1\r\nBEGIN:VEVENT\r\nUID:injetado\r\n; , \\"
    novo = EventoICS(
        uid="evt-injecao-1",
        inicio_utc=datetime(2027, 3, 1, 12, tzinfo=UTC),
        fim_utc=datetime(2027, 3, 1, 13, tzinfo=UTC),
        titulo=titulo,
        nota=nota,
    )

    saida = gerar_evento(novo)
    componentes = list(Calendar.from_ical(saida).walk("VEVENT"))
    assert len(componentes) == 1
    assert "ATTENDEE" not in componentes[0]
    assert str(componentes[0]["UID"]) == "evt-injecao-1"

    devolta = parse_evento(saida)
    assert devolta.titulo == titulo.replace("\r\n", "\n")
    assert devolta.nota == nota.replace("\r\n", "\n")


# --- v1.1: edição preserva sequência/data e helpers de override/exclusão ---
def test_ultima_modificacao_e_gravada_quando_conteudo_muda():
    evento = parse_evento(COM_SEQUENCE)
    agora = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    saida = gerar_evento(replace(evento, titulo="Novo"), agora=agora)
    ve = list(Calendar.from_ical(saida).walk("VEVENT"))[0]
    self_lm = ve.get("LAST-MODIFIED")
    assert self_lm is not None
    assert self_lm.dt.astimezone(UTC) == agora
    assert int(ve.get("SEQUENCE")) == 2


def test_adicionar_override_preserva_mestre_e_x_custom():
    bruto = _fixture("serie_semanal_com_override.ics")
    eventos = parse_eventos(bruto)
    mestre = eventos[0]
    alvo = datetime(2026, 3, 9, 13, tzinfo=UTC)
    novo = EventoICS(
        uid=mestre.uid,
        inicio_utc=datetime(2026, 3, 9, 18, tzinfo=UTC),
        fim_utc=datetime(2026, 3, 9, 19, tzinfo=UTC),
        titulo="Remarcada",
        status="CONFIRMED",
        recurrence_id=alvo,
        raw=bruto,
    )
    gerado = adicionar_override(bruto, mestre, novo)
    lidos = parse_eventos(gerado)
    assert len(lidos) == 3
    assert lidos[0].rrule == mestre.rrule
    assert lidos[1].recurrence_id == eventos[1].recurrence_id
    assert lidos[2].recurrence_id == alvo
    assert lidos[2].inicio_utc == novo.inicio_utc
    assert lidos[2].titulo == "Remarcada"


def test_excluir_ocorrencia_adiciona_exdate_e_remove_override():
    bruto = _fixture("serie_semanal_com_override.ics")
    mestre = parse_eventos(bruto)[0]
    alvo_override = datetime(2026, 3, 16, 13, tzinfo=UTC)
    gerado = excluir_ocorrencia(bruto, mestre, alvo_override)
    lidos = parse_eventos(gerado)
    assert len(lidos) == 1
    assert lidos[0].recurrence_id is None
    assert alvo_override in lidos[0].exdates
    ve = list(Calendar.from_ical(gerado).walk("VEVENT"))[0]
    assert int(ve.get("SEQUENCE")) == 1
