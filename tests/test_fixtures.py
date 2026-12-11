"""Testes das fixtures `.ics` (INI-6).

Cada fixture só entra se parseia e se a contagem de componentes e de
ocorrências bate com o esperado. É a trava contra fixture podre.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path

import icalendar
import pytest
import recurring_ical_events

FIXTURES = Path(__file__).resolve().parent / "fixtures"
INICIO = datetime(2020, 1, 1, tzinfo=timezone.utc)
FIM = datetime(2035, 1, 1, tzinfo=timezone.utc)

# (arquivo, VEVENTs, VTIMEZONEs, ocorrências na janela)
CASOS = [
    ("simples_com_tzid_sao_paulo.ics", 1, 0, 1),
    ("dia_inteiro.ics", 1, 0, 1),
    ("diario_10_ocorrencias.ics", 1, 0, 10),
    ("semanal_byday_mo_we_fr.ics", 1, 0, 9),
    ("mensal_dia_31.ics", 1, 0, 6),
    ("anual_29_fevereiro.ics", 1, 0, 3),
    ("serie_semanal_com_exdate.ics", 1, 0, 5),
    ("serie_semanal_com_override.ics", 2, 0, 4),
    ("serie_semanal_com_ocorrencia_cancelada.ics", 2, 0, 3),
    ("vtimezone_europa_berlim.ics", 1, 1, 1),
    ("titulo_com_escaping.ics", 1, 0, 1),
    ("descricao_com_quebra_de_linha.ics", 1, 0, 1),
    ("serie_semanal_europa_atravessa_dst.ics", 1, 1, 4),
]


def carregar(nome: str) -> icalendar.Calendar:
    return icalendar.Calendar.from_ical((FIXTURES / nome).read_bytes())


def vevents(cal: icalendar.Calendar) -> list:
    return [c for c in cal.walk() if c.name == "VEVENT"]


def vtimezones(cal: icalendar.Calendar) -> list:
    return [c for c in cal.walk() if c.name == "VTIMEZONE"]


def ocorrencias(cal: icalendar.Calendar) -> list:
    return recurring_ical_events.of(cal).between(INICIO, FIM)


def inicio(ocorrencia) -> datetime | date:
    return ocorrencia.get("DTSTART").dt


@pytest.mark.parametrize(
    "nome, n_eventos, n_fusos, n_ocorrencias",
    CASOS,
    ids=[caso[0] for caso in CASOS],
)
def test_parseia_e_conta(nome, n_eventos, n_fusos, n_ocorrencias):
    cal = carregar(nome)
    assert len(vevents(cal)) == n_eventos
    assert len(vtimezones(cal)) == n_fusos
    assert len(ocorrencias(cal)) == n_ocorrencias


def test_simples_com_tzid_converte_para_utc():
    (oc,) = ocorrencias(carregar("simples_com_tzid_sao_paulo.ics"))
    dt = inicio(oc)
    assert str(oc.get("DTSTART").params["TZID"]) == "America/Sao_Paulo"
    assert dt.utcoffset().total_seconds() == -3 * 3600
    assert dt.astimezone(timezone.utc) == datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)


def test_dia_inteiro_volta_como_date():
    (oc,) = ocorrencias(carregar("dia_inteiro.ics"))
    dt = inicio(oc)
    assert type(dt) is date
    assert dt == date(2026, 3, 10)
    assert oc.get("DTEND").dt == date(2026, 3, 11)


def test_mensal_dia_31_pula_meses_sem_dia_31():
    datas = [inicio(oc) for oc in ocorrencias(carregar("mensal_dia_31.ics"))]
    assert [d.day for d in datas] == [31] * 6
    assert [d.month for d in datas] == [1, 3, 5, 7, 8, 10]
    assert all(d.month != 2 for d in datas)


def test_anual_29_fevereiro_so_em_ano_bissexto():
    datas = [inicio(oc) for oc in ocorrencias(carregar("anual_29_fevereiro.ics"))]
    assert [(d.year, d.month, d.day) for d in datas] == [
        (2024, 2, 29),
        (2028, 2, 29),
        (2032, 2, 29),
    ]


def test_exdate_remove_uma_ocorrencia():
    datas = [inicio(oc).date() for oc in ocorrencias(carregar("serie_semanal_com_exdate.ics"))]
    assert date(2026, 2, 17) not in datas
    assert len(datas) == 5


def test_override_substitui_horario_sem_duplicar():
    ocs = ocorrencias(carregar("serie_semanal_com_override.ics"))
    por_dia = {inicio(oc).date(): oc for oc in ocs}
    assert len(ocs) == 4
    remarcada = por_dia[date(2026, 3, 16)]
    assert remarcada.get("DTSTART").dt.hour == 15
    assert str(remarcada.get("SUMMARY")) == "Reunião de teste remarcada"
    assert [por_dia[date(2026, 3, dia)].get("DTSTART").dt.hour
            for dia in (2, 9, 23)] == [10, 10, 10]


def test_ocorrencia_cancelada_vem_da_biblioteca_e_precisa_de_filtro():
    """A biblioteca mantém a ocorrência com STATUS:CANCELLED; a API deve filtrar."""
    ocs = ocorrencias(carregar("serie_semanal_com_ocorrencia_cancelada.ics"))
    canceladas = [oc for oc in ocs if str(oc.get("STATUS", "")) == "CANCELLED"]
    assert len(ocs) == 3
    assert len(canceladas) == 1
    assert len([oc for oc in ocs if oc not in canceladas]) == 2


def test_vtimezone_europa_converte_para_utc():
    (oc,) = ocorrencias(carregar("vtimezone_europa_berlim.ics"))
    dt = inicio(oc)
    assert str(oc.get("DTSTART").params["TZID"]) == "Europe/Berlin"
    assert dt.utcoffset().total_seconds() == 2 * 3600
    assert dt.astimezone(timezone.utc) == datetime(2026, 7, 15, 7, 0, tzinfo=timezone.utc)


def test_titulo_escapado_decodifica():
    (oc,) = ocorrencias(carregar("titulo_com_escaping.ics"))
    assert str(oc.get("SUMMARY")) == r"Reunião de teste, pauta; revisão \ final"
    assert str(oc.get("LOCATION")) == "Sala de teste, prédio B; 2º andar"


def test_descricao_com_quebra_de_linha():
    (oc,) = ocorrencias(carregar("descricao_com_quebra_de_linha.ics"))
    linhas = str(oc.get("DESCRIPTION")).splitlines()
    assert linhas == ["Primeira linha.", "Segunda linha.", "Terceira linha."]


def test_serie_atravessa_dst_mantendo_hora_local():
    ocs = ocorrencias(carregar("serie_semanal_europa_atravessa_dst.ics"))
    locais = [inicio(oc) for oc in ocs]
    assert [dt.strftime("%H:%M") for dt in locais] == ["09:00"] * 4
    assert [dt.utcoffset().total_seconds() for dt in locais] == [3600, 7200, 7200, 7200]
    assert [dt.astimezone(timezone.utc).hour for dt in locais] == [8, 7, 7, 7]


def test_nenhuma_fixture_tem_dado_pessoal():
    email = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    for arquivo in sorted(FIXTURES.glob("*.ics")):
        texto = arquivo.read_text(encoding="utf-8")
        assert not email.search(texto), f"e-mail na fixture {arquivo.name}"
        assert "BEGIN:VALARM" not in texto, f"alarme inesperado em {arquivo.name}"
        cal = carregar(arquivo.name)
        for evento in vevents(cal):
            assert str(evento.get("UID", "")).startswith("qa-fixture-")
            assert "@" not in str(evento.get("UID", ""))
            assert "teste" in str(evento.get("SUMMARY", "")).lower()
            assert "teste" in str(evento.get("LOCATION", "")).lower() or not evento.get("LOCATION")


def test_readme_documenta_todas_as_fixtures():
    readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
    for arquivo in sorted(FIXTURES.glob("*.ics")):
        assert arquivo.name in readme, f"{arquivo.name} não citada no README"


def test_base_de_teste_importa():
    from tests import base

    assert callable(base.AgendaTestCase.cliente)
    cliente = base.ClienteHTTP("http://127.0.0.1:1", token="x")
    assert isinstance(cliente, base.ClienteHTTP)
