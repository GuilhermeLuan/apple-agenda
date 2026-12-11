"""Contrato executável da expansão de recorrência (INI-15).

Escrito antes da INI-16. A interface assumida é a menor possível:

    from agenda.ics import parse_eventos
    from agenda.recurrence import expandir

    ocorrencias = expandir(eventos, inicio, fim)

- `eventos`: `list[EventoICS]` devolvida por `parse_eventos` (mestre + overrides).
- `inicio`/`fim`: datetimes com fuso (UTC nos testes); janela **[inicio, fim)**.
- Retorno: lista ordenada de ocorrências, cada uma com `.inicio` (datetime UTC,
  ou `date` em dia inteiro), `.fim`, `.titulo`, `.status` (minúsculo),
  `.recurrence_id` e `.dia_inteiro`.
- Regra fora do ADR-004 levanta `AppError` 422 `RRULE_NAO_SUPORTADA`.

As expectativas são listas escritas à mão, nunca expandidas pela mesma
biblioteca que a implementação usa. Enquanto a INI-16 não chega, os casos
dependentes de `agenda.recurrence` ficam `xfail(strict=True)`: a suíte passa
hoje e vira obrigação quando a expansão existir.

Dois pontos do pedido conflitam com o contrato congelado e estão registrados
no relatório, não codificados como teste:

1. Ocorrência `STATUS:CANCELLED`: a INI-15 pede que apareça como cancelada; a
   INI-16 diz que `RECURRENCE-ID` com `CANCELLED` **remove**. Fica um teste
   `skip` até a decisão.
2. Série sem fim: novo `04 §4.3` diz que a consulta **nunca trunca**, para na
   janela e devolve 422 `RESULTADO_MUITO_GRANDE` acima de 1.000 ocorrências.
   Não existe `resultado_truncado`; o caso 11 testa o limite real da janela.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from agenda.ics import parse_eventos

FIXTURES = Path(__file__).resolve().parent / "fixtures"
UTC = timezone.utc
SP = ZoneInfo("America/Sao_Paulo")
BERLIM = ZoneInfo("Europe/Berlin")

xfail_ini16 = pytest.mark.xfail(strict=True, reason="INI-16 não implementada")


def eventos(nome: str):
    return parse_eventos((FIXTURES / nome).read_bytes())


def expandir_fixture(nome: str, inicio: datetime, fim: datetime):
    from agenda.recurrence import expandir

    return expandir(eventos(nome), inicio, fim)


def locais(ocorrencias, fuso=SP):
    return [ocorrencia.inicio.astimezone(fuso) for ocorrencia in ocorrencias]


class RecorrenciaTestCase(unittest.TestCase):
    """Casos de contrato; cada um falha de propósito até a INI-16."""

    @xfail_ini16
    def test_semanal_byday_mo_we_fr_tres_semanas(self) -> None:
        ocs = expandir_fixture(
            "semanal_byday_mo_we_fr.ics",
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 3, 1, tzinfo=UTC),
        )
        esperado = [
            datetime(2026, 2, 2, 14, 0, tzinfo=SP),
            datetime(2026, 2, 4, 14, 0, tzinfo=SP),
            datetime(2026, 2, 6, 14, 0, tzinfo=SP),
            datetime(2026, 2, 9, 14, 0, tzinfo=SP),
            datetime(2026, 2, 11, 14, 0, tzinfo=SP),
            datetime(2026, 2, 13, 14, 0, tzinfo=SP),
            datetime(2026, 2, 16, 14, 0, tzinfo=SP),
            datetime(2026, 2, 18, 14, 0, tzinfo=SP),
            datetime(2026, 2, 20, 14, 0, tzinfo=SP),
        ]
        self.assertEqual(locais(ocs), esperado)

    @xfail_ini16
    def test_mensal_dia_31_pula_mes_sem_dia_31(self) -> None:
        ocs = expandir_fixture(
            "mensal_dia_31.ics",
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 11, 1, tzinfo=UTC),
        )
        datas = [ocorrencia.inicio.astimezone(SP) for ocorrencia in ocs]
        self.assertEqual(
            datas,
            [
                datetime(2026, 1, 31, 9, 0, tzinfo=SP),
                datetime(2026, 3, 31, 9, 0, tzinfo=SP),
                datetime(2026, 5, 31, 9, 0, tzinfo=SP),
                datetime(2026, 7, 31, 9, 0, tzinfo=SP),
                datetime(2026, 8, 31, 9, 0, tzinfo=SP),
                datetime(2026, 10, 31, 9, 0, tzinfo=SP),
            ],
        )
        self.assertTrue(all(dia.day == 31 for dia in datas))
        self.assertNotIn(2, [dia.month for dia in datas])

    @xfail_ini16
    def test_anual_29_fevereiro_so_ano_bissexto(self) -> None:
        ocs = expandir_fixture(
            "anual_29_fevereiro.ics",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2033, 1, 1, tzinfo=UTC),
        )
        datas = [ocorrencia.inicio.astimezone(SP).date() for ocorrencia in ocs]
        self.assertEqual(
            datas,
            [
                datetime(2024, 2, 29).date(),
                datetime(2028, 2, 29).date(),
                datetime(2032, 2, 29).date(),
            ],
        )

    @xfail_ini16
    def test_count_inclui_a_primeira_ocorrencia(self) -> None:
        ocs = expandir_fixture(
            "diario_10_ocorrencias.ics",
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 2, 11, tzinfo=UTC),
        )
        esperado = [
            datetime(2026, 2, dia, 8, 0, tzinfo=SP) for dia in range(1, 11)
        ]
        self.assertEqual(locais(ocs), esperado)

    @xfail_ini16
    def test_until_e_inclusivo(self) -> None:
        """RFC 5545 §3.3.10: UNTIL limita de forma inclusiva.

        O UNTIL do fixture é 20260205T120000Z, exatamente 09:00 em São Paulo:
        a ocorrência do dia 5 entra (5 no total, não 4).
        """
        ocs = expandir_fixture(
            "diario_until_inclusivo.ics",
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 2, 10, tzinfo=UTC),
        )
        esperado = [
            datetime(2026, 2, dia, 9, 0, tzinfo=SP) for dia in range(1, 6)
        ]
        self.assertEqual(locais(ocs), esperado)

    @xfail_ini16
    def test_until_com_z_compara_em_utc_num_evento_de_outro_fuso(self) -> None:
        """UNTIL 20260406T070000Z é 09:00 em Berlim (CEST) no dia 6; entra."""
        ocs = expandir_fixture(
            "semanal_until_utc_outro_fuso.ics",
            datetime(2026, 3, 20, tzinfo=UTC),
            datetime(2026, 4, 10, tzinfo=UTC),
        )
        self.assertEqual(
            locais(ocs, BERLIM),
            [
                datetime(2026, 3, 23, 9, 0, tzinfo=BERLIM),
                datetime(2026, 3, 30, 9, 0, tzinfo=BERLIM),
                datetime(2026, 4, 6, 9, 0, tzinfo=BERLIM),
            ],
        )
        self.assertEqual(
            [ocorrencia.inicio.astimezone(UTC) for ocorrencia in ocs],
            [
                datetime(2026, 3, 23, 8, 0, tzinfo=UTC),
                datetime(2026, 3, 30, 7, 0, tzinfo=UTC),
                datetime(2026, 4, 6, 7, 0, tzinfo=UTC),
            ],
        )

    @xfail_ini16
    def test_exdate_remove_ocorrencia_do_meio(self) -> None:
        ocs = expandir_fixture(
            "serie_semanal_com_exdate.ics",
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 4, 1, tzinfo=UTC),
        )
        datas = [ocorrencia.inicio.astimezone(SP) for ocorrencia in ocs]
        self.assertEqual(
            datas,
            [
                datetime(2026, 2, 3, 19, 0, tzinfo=SP),
                datetime(2026, 2, 10, 19, 0, tzinfo=SP),
                datetime(2026, 2, 24, 19, 0, tzinfo=SP),
                datetime(2026, 3, 3, 19, 0, tzinfo=SP),
                datetime(2026, 3, 10, 19, 0, tzinfo=SP),
            ],
        )
        self.assertNotIn(datetime(2026, 2, 17).date(), [d.date() for d in datas])

    @xfail_ini16
    def test_override_muda_hora_e_titulo_de_uma_ocorrencia(self) -> None:
        ocs = expandir_fixture(
            "serie_semanal_com_override.ics",
            datetime(2026, 3, 1, tzinfo=UTC),
            datetime(2026, 4, 1, tzinfo=UTC),
        )
        obtido = [
            (ocorrencia.inicio.astimezone(SP), ocorrencia.titulo)
            for ocorrencia in ocs
        ]
        self.assertEqual(
            obtido,
            [
                (datetime(2026, 3, 2, 10, 0, tzinfo=SP), "Reunião de teste"),
                (datetime(2026, 3, 9, 10, 0, tzinfo=SP), "Reunião de teste"),
                (datetime(2026, 3, 16, 15, 0, tzinfo=SP), "Reunião de teste remarcada"),
                (datetime(2026, 3, 23, 10, 0, tzinfo=SP), "Reunião de teste"),
            ],
        )

    @unittest.skip(
        "Conflito de contrato: INI-15 pede ocorrência CANCELLED visível; "
        "INI-16 diz que RECURRENCE-ID com CANCELLED remove. Decisão pendente."
    )
    def test_override_cancelado_aparece_ou_e_removido(self) -> None:
        """Não codificar uma das duas expectativas antes da decisão do Líder."""

    @xfail_ini16
    def test_dst_mantem_hora_local_e_muda_offset(self) -> None:
        ocs = expandir_fixture(
            "serie_semanal_europa_atravessa_dst.ics",
            datetime(2026, 3, 20, tzinfo=UTC),
            datetime(2026, 4, 20, tzinfo=UTC),
        )
        self.assertEqual(
            [ocorrencia.inicio.astimezone(BERLIM) for ocorrencia in ocs],
            [
                datetime(2026, 3, 23, 9, 0, tzinfo=BERLIM),
                datetime(2026, 3, 30, 9, 0, tzinfo=BERLIM),
                datetime(2026, 4, 6, 9, 0, tzinfo=BERLIM),
                datetime(2026, 4, 13, 9, 0, tzinfo=BERLIM),
            ],
        )
        self.assertEqual(
            [ocorrencia.inicio.utcoffset() for ocorrencia in ocs],
            [
                timedelta(hours=1),
                timedelta(hours=2),
                timedelta(hours=2),
                timedelta(hours=2),
            ],
        )

    @xfail_ini16
    def test_interval_2_com_byday(self) -> None:
        ocs = expandir_fixture(
            "semanal_intervalo_2_byday.ics",
            datetime(2026, 2, 1, tzinfo=UTC),
            datetime(2026, 4, 1, tzinfo=UTC),
        )
        esperado = [
            datetime(2026, 2, 2, 14, 0, tzinfo=SP),
            datetime(2026, 2, 4, 14, 0, tzinfo=SP),
            datetime(2026, 2, 16, 14, 0, tzinfo=SP),
            datetime(2026, 2, 18, 14, 0, tzinfo=SP),
            datetime(2026, 3, 2, 14, 0, tzinfo=SP),
            datetime(2026, 3, 4, 14, 0, tzinfo=SP),
        ]
        self.assertEqual(locais(ocs), esperado)

    @xfail_ini16
    def test_serie_sem_fim_para_na_janela_de_90_dias(self) -> None:
        """04 §4.3: a janela limita a expansão e a resposta nunca trunca.

        Não existe campo `resultado_truncado`; 90 ocorrências diárias cabem no
        teto de 1.000 e a última é 31/03/2026, véspera do `fim` exclusivo.
        """
        ocs = expandir_fixture(
            "diario_sem_fim.ics",
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 4, 1, tzinfo=UTC),
        )
        self.assertEqual(len(ocs), 90)
        self.assertEqual(
            ocs[0].inicio.astimezone(SP),
            datetime(2026, 1, 1, 8, 0, tzinfo=SP),
        )
        self.assertEqual(
            ocs[-1].inicio.astimezone(SP),
            datetime(2026, 3, 31, 8, 0, tzinfo=SP),
        )
        self.assertEqual(
            [ocorrencia.inicio.astimezone(SP).date() for ocorrencia in ocs],
            sorted({ocorrencia.inicio.astimezone(SP).date() for ocorrencia in ocs}),
        )

    @xfail_ini16
    def test_bysetpos_fora_do_adr_004_e_recusado_com_422(self) -> None:
        from agenda.errors import AppError
        from agenda.recurrence import expandir

        regra = "FREQ=MONTHLY;COUNT=3;BYDAY=MO;BYSETPOS=1"
        with self.assertRaises(AppError) as capturado:
            expandir(
                eventos("regra_bysetpos.ics"),
                datetime(2026, 2, 1, tzinfo=UTC),
                datetime(2026, 6, 1, tzinfo=UTC),
            )
        erro = capturado.exception
        self.assertEqual(erro.status, 422)
        self.assertEqual(erro.code, "RRULE_NAO_SUPORTADA")
        detalhes = erro.details or {}
        self.assertEqual(detalhes.get("rule"), regra)
        self.assertEqual(
            detalhes.get("event_id") or detalhes.get("uid"),
            "qa-fixture-bysetpos-0017",
        )
