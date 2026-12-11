"""Testes da sincronização incremental por etag (03 §5.2 e 06 §9)."""

from __future__ import annotations

import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from agenda import sync
from agenda.caldav import RecursoBaixado, RecursoRemoto
from agenda.config import Settings
from agenda.errors import CALENDARIO_NAO_ENCONTRADO, NotFound
from agenda.sync import sincronizar
from agenda.storage.db import connect, init_db
from agenda.storage.repo import CalendarsRepo, ResourcesRepo

HREF = "/calendarios/pessoal/"
CAL_ID = "cal_abcdef123456"


def ics(uid: str, *, inicio: str = "20260310T120000Z", rrule: str | None = None,
        extra: str = "") -> bytes:
    linhas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//teste//sync//PT-BR",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTART:{inicio}",
        "SUMMARY:Evento de teste",
    ]
    if rrule:
        linhas.append(f"RRULE:{rrule}")
    if extra:
        linhas.append(extra)
    linhas += ["END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(linhas).encode("utf-8")


def serie_com_override(uid: str) -> bytes:
    linhas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//teste//sync//PT-BR",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "DTSTART:20260406T110000Z",
        "RRULE:FREQ=WEEKLY;COUNT=3",
        "SUMMARY:Serie",
        "END:VEVENT",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "RECURRENCE-ID:20260413T110000Z",
        "DTSTART:20260413T150000Z",
        "STATUS:CANCELLED",
        "SUMMARY:Ocorrencia cancelada",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ]
    return "\r\n".join(linhas).encode("utf-8")


class ClienteFalso:
    """Substitui só as duas chamadas de rede; o resto do sync é o código real."""

    def __init__(self) -> None:
        self.remotos: list[RecursoRemoto] = []
        self.corpos: dict[str, bytes] = {}
        self.chamadas_multiget: list[list[str]] = []
        self.chamadas_propfind: int = 0

    def propfind(self, settings, conn, calendar_href):
        self.chamadas_propfind += 1
        return list(self.remotos)

    def multiget(self, settings, conn, calendar_href, hrefs):
        self.chamadas_multiget.append(list(hrefs))
        por_etag = {r.href: r.etag for r in self.remotos}
        return [
            RecursoBaixado(href=href, etag=por_etag.get(href), raw=self.corpos[href])
            for href in hrefs
            if href in self.corpos
        ]

    def publicar(self, href: str, etag: str, corpo: bytes) -> None:
        self.remotos = [r for r in self.remotos if r.href != href]
        self.remotos.append(RecursoRemoto(href=href, etag=etag))
        self.corpos[href] = corpo

    def remover(self, href: str) -> None:
        self.remotos = [r for r in self.remotos if r.href != href]
        self.corpos.pop(href, None)

    def zerar_contadores(self) -> None:
        self.chamadas_multiget.clear()
        self.chamadas_propfind = 0


class SyncTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory(prefix="agenda-sync-")
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.conn = connect(self.dir / "agenda.db")
        init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.settings = Settings(
            db_path=self.dir / "agenda.db",
            logs_dir=self.dir / "logs",
            apple_username="teste@exemplo.com",
            apple_app_password="senha-falsa-de-teste",
        )
        CalendarsRepo.upsert_calendar(
            self.conn,
            calendar_id=CAL_ID,
            href=HREF,
            nome="Pessoal",
            tipo="calendar",
        )
        self.cliente = ClienteFalso()
        for alvo, substituto in (
            ("agenda.caldav.propfind_recursos", self.cliente.propfind),
            ("agenda.caldav.multiget", self.cliente.multiget),
        ):
            patcher = mock.patch(alvo, substituto)
            patcher.start()
            self.addCleanup(patcher.stop)

    def semear(self, itens: dict[str, tuple[str, bytes]]) -> None:
        ResourcesRepo.upsert_muitos(
            self.conn,
            [
                {
                    "calendar_id": CAL_ID,
                    "href": href,
                    "kind": "VEVENT",
                    "raw_ics": corpo,
                    "etag": etag,
                }
                for href, (etag, corpo) in itens.items()
            ],
        )

    def linhas(self) -> dict[str, dict]:
        return {
            linha["href"]: dict(linha)
            for linha in ResourcesRepo.list_resources(self.conn, CAL_ID)
        }

    # 1 -------------------------------------------------------------------
    def test_segundo_sync_sem_mudanca_nao_baixa_nada(self) -> None:
        self.cliente.publicar(HREF + "a.ics", '"e1"', ics("a-1"))
        self.cliente.publicar(HREF + "b.ics", '"e2"', ics("b-1"))
        self.cliente.publicar(HREF + "c.ics", '"e3"', ics("c-1"))

        primeiro = sincronizar(self.conn, self.settings, HREF)
        self.assertEqual((primeiro.novos, primeiro.atualizados), (3, 0))
        self.assertEqual(len(self.cliente.chamadas_multiget), 1)

        self.cliente.zerar_contadores()
        segundo = sincronizar(self.conn, self.settings, HREF)
        self.assertEqual(self.cliente.chamadas_multiget, [])
        self.assertEqual(segundo.inalterados, 3)
        self.assertEqual((segundo.novos, segundo.atualizados, segundo.removidos), (0, 0, 0))

    # 2 -------------------------------------------------------------------
    def test_etag_novo_baixa_so_um(self) -> None:
        self.cliente.publicar(HREF + "a.ics", '"e1"', ics("a-1"))
        self.cliente.publicar(HREF + "b.ics", '"e2"', ics("b-1"))
        self.cliente.publicar(HREF + "c.ics", '"e3"', ics("c-1"))
        sincronizar(self.conn, self.settings, HREF)

        self.cliente.zerar_contadores()
        self.cliente.publicar(HREF + "b.ics", '"e2-novo"', ics("b-1", inicio="20260311T120000Z"))
        resultado = sincronizar(self.conn, self.settings, HREF)

        self.assertEqual(self.cliente.chamadas_multiget, [[HREF + "b.ics"]])
        self.assertEqual((resultado.atualizados, resultado.inalterados), (1, 2))
        self.assertEqual(self.linhas()[HREF + "b.ics"]["etag"], '"e2-novo"')

    # 3 -------------------------------------------------------------------
    def test_recurso_apagado_sai_do_banco(self) -> None:
        for sufixo in ("a", "b", "c"):
            self.cliente.publicar(HREF + f"{sufixo}.ics", f'"e{sufixo}"', ics(f"{sufixo}-1"))
        sincronizar(self.conn, self.settings, HREF)
        self.assertEqual(len(self.linhas()), 3)

        self.cliente.remover(HREF + "b.ics")
        resultado = sincronizar(self.conn, self.settings, HREF)

        self.assertEqual(resultado.removidos, 1)
        self.assertNotIn(HREF + "b.ics", self.linhas())
        self.assertEqual(len(self.linhas()), 2)

    def test_calendario_fora_do_banco_e_404(self) -> None:
        with self.assertRaises(NotFound) as erro:
            sincronizar(self.conn, self.settings, "/calendarios/inexistente/")
        self.assertEqual(erro.exception.status, 404)
        self.assertEqual(erro.exception.code, CALENDARIO_NAO_ENCONTRADO)

    # 4 -------------------------------------------------------------------
    def test_ics_invalido_nao_derruba_o_lote(self) -> None:
        for indice in range(10):
            href = HREF + f"e{indice}.ics"
            corpo = ics(f"uid-{indice}") if indice != 5 else b"isto nao e um ics"
            self.cliente.publicar(href, f'"e{indice}"', corpo)

        resultado = sincronizar(self.conn, self.settings, HREF)

        self.assertEqual(resultado.novos, 10)
        self.assertEqual(resultado.recursos_com_erro, 1)
        self.assertEqual(len(self.linhas()), 10)
        ruim = self.linhas()[HREF + "e5.ics"]
        self.assertIsNone(ruim["uid"])
        self.assertEqual(ruim["etag"], '"e5"')
        self.assertEqual(ruim["raw_ics"], b"isto nao e um ics")
        # O recurso existe no banco: a rota por id encontra e responde 422.
        self.assertTrue(ruim["resource_id"].startswith("evt_"))

    def test_multiget_sem_corpo_conta_erro_e_preserva_o_antigo(self) -> None:
        self.cliente.publicar(HREF + "a.ics", '"e1"', ics("a-1"))
        sincronizar(self.conn, self.settings, HREF)
        antes = self.linhas()[HREF + "a.ics"]["raw_ics"]

        self.cliente.publicar(HREF + "a.ics", '"e2"', ics("a-2"))
        self.cliente.corpos.pop(HREF + "a.ics")
        resultado = sincronizar(self.conn, self.settings, HREF)

        self.assertEqual(resultado.recursos_com_erro, 1)
        self.assertEqual(resultado.atualizados, 0)
        self.assertEqual(self.linhas()[HREF + "a.ics"]["raw_ics"], antes)
        self.assertEqual(self.linhas()[HREF + "a.ics"]["etag"], '"e1"')

    # 5 -------------------------------------------------------------------
    def test_override_recalcula_eh_recorrente(self) -> None:
        href = HREF + "serie.ics"
        self.cliente.publicar(href, '"e1"', ics("serie-1", rrule="FREQ=WEEKLY;COUNT=3"))
        sincronizar(self.conn, self.settings, HREF)
        self.assertEqual(self.linhas()[href]["eh_recorrente"], 1)

        # Ganhou um override: um recurso, dois VEVENTs.
        self.cliente.publicar(href, '"e2"', serie_com_override("serie-1"))
        resultado = sincronizar(self.conn, self.settings, HREF)
        linha = self.linhas()[href]
        self.assertEqual(resultado.atualizados, 1)
        self.assertEqual(linha["eh_recorrente"], 1)
        self.assertEqual(linha["raw_ics"].count(b"BEGIN:VEVENT"), 2)

        # Voltou a ter um VEVENT só: eh_recorrente recalculado, sem duplicar.
        self.cliente.publicar(href, '"e3"', ics("serie-1"))
        sincronizar(self.conn, self.settings, HREF)
        self.assertEqual(self.linhas()[href]["eh_recorrente"], 0)
        self.assertEqual(len([h for h in self.linhas() if h == href]), 1)

    # 6 -------------------------------------------------------------------
    def test_forcar_baixa_tudo_sem_duplicar(self) -> None:
        for sufixo in ("a", "b", "c"):
            self.cliente.publicar(HREF + f"{sufixo}.ics", f'"e{sufixo}"', ics(f"{sufixo}-1"))
        sincronizar(self.conn, self.settings, HREF)

        self.cliente.zerar_contadores()
        resultado = sincronizar(self.conn, self.settings, HREF, forcar=True)

        self.assertEqual(len(self.cliente.chamadas_multiget), 1)
        self.assertEqual(len(self.cliente.chamadas_multiget[0]), 3)
        self.assertEqual(resultado.atualizados, 3)
        self.assertEqual(resultado.inalterados, 0)
        self.assertEqual(len(self.linhas()), 3)

    # 7 -------------------------------------------------------------------
    def test_volume_mil_recursos(self) -> None:
        total = 1000
        corpos = {HREF + f"v{indice}.ics": ics(f"uid-{indice}") for indice in range(total)}
        for href, corpo in corpos.items():
            self.cliente.publicar(href, f'"etag-{href[-12:]}"', corpo)

        primeira = sincronizar(self.conn, self.settings, HREF)
        self.assertEqual(primeira.novos, total)
        self.assertEqual(ResourcesRepo.contar(self.conn, CAL_ID), total)

        self.cliente.zerar_contadores()
        inicio = time.monotonic()
        segunda = sincronizar(self.conn, self.settings, HREF)
        decorrido = time.monotonic() - inicio

        self.assertEqual(segunda.inalterados, total)
        self.assertEqual(self.cliente.chamadas_multiget, [])
        self.assertLess(decorrido, 1.5, f"segunda passada levou {decorrido:.3f}s")
        # Regista os números para o relatório do Líder.
        print(
            f"\nvolume: primeira={primeira.duracao_ms:.1f}ms "
            f"segunda={segunda.duracao_ms:.1f}ms (looping {decorrido * 1000:.1f}ms)"
        )

    # 8 -------------------------------------------------------------------
    def test_banco_sem_etag_baixa_de_novo(self) -> None:
        href = HREF + "a.ics"
        self.semear({href: (None, ics("a-1"))})  # type: ignore[dict-item]
        self.cliente.publicar(href, '"e1"', ics("a-1"))

        resultado = sincronizar(self.conn, self.settings, HREF)

        self.assertEqual(resultado.atualizados, 1)
        self.assertEqual(self.cliente.chamadas_multiget, [[href]])
        self.assertEqual(self.linhas()[href]["etag"], '"e1"')

    def test_calendario_de_lembretes_nao_conta_erro_de_parse(self) -> None:
        CalendarsRepo.upsert_calendar(
            self.conn,
            calendar_id="cal_reminders0001",
            href="/calendarios/lembretes/",
            nome="Lembretes",
            tipo="reminders",
        )
        corpo = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTODO\r\nUID:t-1\r\nSUMMARY:Tarefa\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
        self.cliente.publicar("/calendarios/lembretes/t.ics", '"t1"', corpo)

        resultado = sincronizar(self.conn, self.settings, "/calendarios/lembretes/")

        self.assertEqual(resultado.novos, 1)
        self.assertEqual(resultado.recursos_com_erro, 0)
        linha = dict(ResourcesRepo.list_resources(self.conn, "cal_reminders0001")[0])
        self.assertEqual(linha["kind"], "VTODO")
        self.assertIsNone(linha["uid"])  # parse de VTODO é da INI-15


if __name__ == "__main__":
    unittest.main()
