"""Testes do GET /v1/events (04 §4.3) sem rede: banco migrado e CalDAV falso.

O cliente CalDAV de verdade é exercitado em `tests/test_caldav.py`; aqui as duas
chamadas de rede (`propfind_recursos`, `multiget`) são substituídas por um dublê,
porque `agenda.sync` não recebe o `base=` de teste.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from agenda import sync as sync_mod
from agenda.caldav import RecursoBaixado, RecursoRemoto
from agenda.config import Settings
from agenda.errors import (
    CALENDARIO_NAO_ENCONTRADO,
    FUSO_INVALIDO,
    JANELA_EXCEDIDA,
    REQUISICAO_INVALIDA,
    RESULTADO_MUITO_GRANDE,
    RRULE_NAO_SUPORTADA,
)
from agenda.handlers import events
from agenda.router import RequestContext, Router
from agenda.storage.db import connect, init_db
from agenda.storage.repo import CalendarsRepo, ResourcesRepo, agora_utc

HREF = "/calendarios/pessoal/"
CAL_ID = "cal_aaaaaaaabbbb"
OUTRO_ID = "cal_ccccccccdddd"

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _fixture(nome: str) -> bytes:
    return (FIXTURES / f"{nome}.ics").read_bytes()


def _ics(uid: str, *, inicio: str, fim: str | None = None, titulo: str = "Evento",
         rrule: str | None = None, extra: str = "", dtend: bool = True,
         status: str | None = None) -> bytes:
    linhas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//teste//eventos//PT-BR",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "DTSTAMP:20261201T120000Z",
        f"DTSTART:{inicio}",
    ]
    if fim and dtend:
        linhas.append(f"DTEND:{fim}")
    if rrule:
        linhas.append(f"RRULE:{rrule}")
    if status:
        linhas.append(f"STATUS:{status}")
    linhas.append(f"SUMMARY:{titulo}")
    if extra:
        linhas.append(extra)
    linhas += ["END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(linhas).encode("utf-8")


class EventosTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory(prefix="agenda-eventos-")
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.db_path = self.dir / "agenda.db"
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.settings = Settings(
            db_path=self.db_path,
            logs_dir=self.dir / "logs",
            apple_username="teste@exemplo.com",
            apple_app_password="senha-falsa-de-teste",
            janela_max_dias=90,
        )
        self.calendario(CAL_ID, HREF, "Pessoal")
        self.calendario(OUTRO_ID, "/calendarios/trabalho/", "Trabalho")

    def calendario(self, calendar_id: str, href: str, nome: str,
                   tipo: str = "calendar", sincronizado_em: str | None = None) -> None:
        CalendarsRepo.upsert_calendar(
            self.conn,
            calendar_id=calendar_id,
            href=href,
            nome=nome,
            tipo=tipo,
            sincronizado_em=sincronizado_em or agora_utc(),
        )

    def adicionar(self, href: str, raw: bytes, *, calendar_id: str = CAL_ID,
                  etag: str = '"etag-1"') -> str:
        return ResourcesRepo.upsert_resource(
            self.conn,
            calendar_id=calendar_id,
            href=href,
            kind="VEVENT",
            raw_ics=raw,
            etag=etag,
        )

    def chamar(self, consulta: dict | None = None, token=None):
        query = {chave: [valor] for chave, valor in (consulta or {}).items()}
        ctx = RequestContext(
            method="GET",
            path="/v1/events",
            query=query,
            headers={},
            body=b"",
            request_id="req_teste",
            token=token,
            settings=self.settings,
        )
        return events.listar(ctx, {})

    def erro(self, consulta: dict, codigo: str):
        with self.assertRaises(Exception) as capturado:
            self.chamar(consulta)
        erro = capturado.exception
        self.assertEqual(getattr(erro, "code", None), codigo)
        return erro

    # --- janela e campos -------------------------------------------------
    def test_janela_simples_devolve_os_campos_do_contrato(self) -> None:
        raw = _ics(
            "evt-unico", inicio="20261215T170000Z", fim="20261215T180000Z",
            titulo="Reunião de arquitetura",
        )
        rid = self.adicionar(HREF + "unico.ics", raw, etag='"etag-abc123"')

        status, data = self.chamar({"from": "2026-12-11", "to": "2026-12-17"})

        self.assertEqual(status, 200)
        self.assertEqual(
            data["window"],
            {"from": "2026-12-11", "to": "2026-12-17", "timezone": "America/Sao_Paulo"},
        )
        self.assertEqual(data["count"], 1)
        item = data["items"][0]
        self.assertEqual(item["id"], rid)
        self.assertEqual(item["calendar_id"], CAL_ID)
        self.assertEqual(item["title"], "Reunião de arquitetura")
        self.assertEqual(item["start"], "2026-12-15T17:00:00Z")
        self.assertEqual(item["end"], "2026-12-15T18:00:00Z")
        self.assertEqual(item["start_local"], "2026-12-15T14:00:00-03:00")
        self.assertEqual(item["end_local"], "2026-12-15T15:00:00-03:00")
        self.assertEqual(item["timezone"], "America/Sao_Paulo")
        self.assertFalse(item["all_day"])
        self.assertEqual(item["status"], "confirmed")
        self.assertIsNone(item["recurrence"])
        self.assertEqual(item["revision"], '"etag-abc123"')
        self.assertIn("updated_at", item)
        self.assertNotIn("meta", data)  # 04 §4.3: count/items, sem paginação

    def test_dia_inteiro_sem_hora(self) -> None:
        self.adicionar(HREF + "feriado.ics", _fixture("dia_inteiro"))

        _, data = self.chamar({"from": "2026-03-09", "to": "2026-03-11"})

        item = data["items"][0]
        self.assertTrue(item["all_day"])
        self.assertEqual(item["start"], "2026-03-10")
        self.assertEqual(item["end"], "2026-03-11")  # fim exclusivo
        self.assertEqual(item["start_local"], "2026-03-10")
        self.assertEqual(item["end_local"], "2026-03-11")

    def test_serie_semanal_com_exdate(self) -> None:
        rid = self.adicionar(HREF + "serie.ics", _fixture("serie_semanal_com_exdate"))

        _, data = self.chamar({"from": "2026-02-01", "to": "2026-03-31"})

        self.assertEqual(data["count"], 5)  # COUNT=6 menos o EXDATE de 17/02
        inicios = [item["start"] for item in data["items"]]
        self.assertEqual(inicios, [
            "2026-02-03T22:00:00Z",
            "2026-02-10T22:00:00Z",
            "2026-02-24T22:00:00Z",
            "2026-03-03T22:00:00Z",
            "2026-03-10T22:00:00Z",
        ])
        self.assertEqual(len({item["id"] for item in data["items"]}), 5)
        primeiro = data["items"][0]
        self.assertEqual(primeiro["id"], f"{rid}_20260203T220000Z")
        self.assertEqual(primeiro["recurrence"]["series_id"], rid)
        self.assertEqual(primeiro["recurrence"]["occurrence_id"], "2026-02-03T22:00:00Z")
        self.assertTrue(primeiro["recurrence"]["rule"].startswith("FREQ=WEEKLY"))

    def test_override_com_hora_trocada_substitui_a_ocorrencia(self) -> None:
        rid = self.adicionar(HREF + "serie.ics", _fixture("serie_semanal_com_override"))

        _, data = self.chamar({"from": "2026-03-16", "to": "2026-03-16"})

        self.assertEqual(data["count"], 1)
        item = data["items"][0]
        self.assertEqual(item["title"], "Reunião de teste remarcada")
        self.assertEqual(item["start"], "2026-03-16T18:00:00Z")  # 15:00 -03:00
        self.assertEqual(item["recurrence"]["occurrence_id"], "2026-03-16T13:00:00Z")
        self.assertEqual(item["id"], f"{rid}_20260316T130000Z")

    def test_ocorrencia_cancelada_fica_fora_da_lista(self) -> None:
        raw = _fixture("serie_semanal_com_ocorrencia_cancelada")
        self.adicionar(HREF + "serie.ics", raw)

        _, data = self.chamar({"from": "2026-04-06", "to": "2026-04-20"})

        self.assertEqual(
            [item["start"] for item in data["items"]],
            ["2026-04-06T14:00:00Z", "2026-04-20T14:00:00Z"],
        )
        # Ela continua no recurso: a rota por id ainda a encontra (04 §4.3).
        self.assertEqual(raw.count(b"STATUS:CANCELLED"), 1)

    def test_mestre_cancelado_sai_inteiro_da_lista(self) -> None:
        raw = _ics("evt-cancelada", inicio="20260406T140000Z",
                   fim="20260406T150000Z", status="CANCELLED")
        self.adicionar(HREF + "cancelada.ics", raw)

        _, data = self.chamar({"from": "2026-04-01", "to": "2026-04-30"})

        self.assertEqual(data["count"], 0)

    def test_tz_diferente_muda_o_local_e_nao_o_utc(self) -> None:
        self.adicionar(HREF + "unico.ics",
                       _ics("evt-unico", inicio="20261215T170000Z", fim="20261215T180000Z"))

        _, data = self.chamar(
            {"from": "2026-12-15", "to": "2026-12-15", "tz": "America/New_York"}
        )

        item = data["items"][0]
        self.assertEqual(data["window"]["timezone"], "America/New_York")
        self.assertEqual(item["start"], "2026-12-15T17:00:00Z")
        self.assertEqual(item["start_local"], "2026-12-15T12:00:00-05:00")
        self.assertEqual(item["timezone"], "America/New_York")

    def test_calendar_id_filtra_e_recusa_inexistente_e_lembretes(self) -> None:
        self.adicionar(HREF + "pessoal.ics",
                       _ics("evt-p", inicio="20261215T170000Z", fim="20261215T180000Z"))
        self.adicionar("/calendarios/trabalho/trab.ics",
                       _ics("evt-t", inicio="20261215T190000Z", fim="20261215T200000Z"),
                       calendar_id=OUTRO_ID)
        self.calendario("cal_eeeeeeeeffff", "/calendarios/lembretes/", "Lembretes",
                        tipo="reminders")

        _, data = self.chamar({"from": "2026-12-15", "to": "2026-12-15",
                               "calendar_id": OUTRO_ID})
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["items"][0]["calendar_id"], OUTRO_ID)

        for alvo in ("cal_naoexiste0000", "cal_eeeeeeeeffff"):
            self.erro({"from": "2026-12-15", "to": "2026-12-15",
                       "calendar_id": alvo}, CALENDARIO_NAO_ENCONTRADO)

    # --- parâmetros ------------------------------------------------------
    def test_janela_maior_que_o_limite(self) -> None:
        erro = self.erro({"from": "2026-01-01", "to": "2026-06-01"}, JANELA_EXCEDIDA)
        self.assertEqual(erro.status, 400)
        self.assertEqual(erro.details["dias"], 152)

    def test_from_depois_de_to_e_faltando(self) -> None:
        self.erro({"from": "2026-06-02", "to": "2026-06-01"}, REQUISICAO_INVALIDA)
        self.erro({"to": "2026-06-01"}, REQUISICAO_INVALIDA)
        self.erro({"from": "2026-06-01"}, REQUISICAO_INVALIDA)

    def test_formato_de_data_e_parametro_desconhecido(self) -> None:
        self.erro({"from": "2026-6-1", "to": "2026-06-02"}, REQUISICAO_INVALIDA)
        self.erro({"from": "2026-06-01", "to": "2026-06-02", "limit": "10"},
                  REQUISICAO_INVALIDA)

    def test_tz_invalido(self) -> None:
        erro = self.erro({"from": "2026-06-01", "to": "2026-06-02",
                          "tz": "Marte/Olympus"}, FUSO_INVALIDO)
        self.assertEqual(erro.status, 422)

    # --- recorrência e limites ------------------------------------------
    def test_rrule_fora_do_subconjunto_falha_a_consulta_inteira(self) -> None:
        self.adicionar(HREF + "ruim.ics", _ics(
            "evt-ruim", inicio="20261201T120000Z", fim="20261201T130000Z",
            rrule="FREQ=DAILY;BYMONTH=12",
        ))
        self.adicionar(HREF + "bom.ics",
                       _ics("evt-bom", inicio="20261202T120000Z",
                            fim="20261202T130000Z"))

        erro = self.erro({"from": "2026-12-01", "to": "2026-12-10"},
                         RRULE_NAO_SUPORTADA)

        self.assertEqual(erro.status, 422)
        self.assertEqual(len(erro.details["items"]), 1)
        self.assertEqual(erro.details["items"][0]["rule"], "FREQ=DAILY;BYMONTH=12")

    def test_rrule_ruim_fora_da_janela_nao_derruba(self) -> None:
        self.adicionar(HREF + "ruim.ics", _ics(
            "evt-ruim", inicio="20261201T120000Z", fim="20261201T130000Z",
            rrule="FREQ=DAILY;BYMONTH=12",
        ))

        _, data = self.chamar({"from": "2026-06-01", "to": "2026-06-10"})

        self.assertEqual(data["count"], 0)

    def test_resultado_muito_grande(self) -> None:
        for indice in range(12):
            self.adicionar(HREF + f"s{indice}.ics", _ics(
                f"evt-serie-{indice}", inicio="20260101T120000Z",
                fim="20260101T130000Z", rrule="FREQ=DAILY;COUNT=200",
            ))

        erro = self.erro({"from": "2026-01-01", "to": "2026-03-31"},
                         RESULTADO_MUITO_GRANDE)

        self.assertEqual(erro.status, 422)
        self.assertGreater(erro.details["count"], 1000)

    def test_teto_de_um_mib(self) -> None:
        self.adicionar(HREF + "unico.ics",
                       _ics("evt-unico", inicio="20261215T170000Z",
                            fim="20261215T180000Z"))
        with mock.patch.object(events, "MAX_BYTES", 200):
            self.erro({"from": "2026-12-15", "to": "2026-12-15"},
                      RESULTADO_MUITO_GRANDE)

    # --- cache -----------------------------------------------------------
    def test_cache_quente_nao_chama_a_apple(self) -> None:
        self.adicionar(HREF + "unico.ics",
                       _ics("evt-unico", inicio="20261215T170000Z",
                            fim="20261215T180000Z"))
        # Cache vencido: uma sincronização por requisição fria.
        CalendarsRepo.upsert_calendar(
            self.conn, calendar_id=CAL_ID, href=HREF, nome="Pessoal",
            tipo="calendar", sincronizado_em="2020-01-01T00:00:00Z",
        )
        with mock.patch.object(events, "sincronizar") as falso:
            self.chamar({"from": "2026-12-15", "to": "2026-12-15",
                         "calendar_id": CAL_ID})
            self.assertEqual(falso.call_count, 1)

            self.chamar({"from": "2026-12-15", "to": "2026-12-15",
                         "calendar_id": CAL_ID})
            self.assertEqual(falso.call_count, 1)  # quente: zero chamada nova

    def test_recurso_ilegivel_nao_derruba_a_lista(self) -> None:
        self.adicionar(HREF + "bom.ics",
                       _ics("evt-bom", inicio="20261215T170000Z",
                            fim="20261215T180000Z"))
        self.adicionar(HREF + "ruim.ics", b"isto nao e um ics")

        _, data = self.chamar({"from": "2026-12-15", "to": "2026-12-15"})

        self.assertEqual(data["count"], 1)

    def test_override_orfao_e_ignorado(self) -> None:
        orfao = b"\r\n".join([
            b"BEGIN:VCALENDAR", b"VERSION:2.0", b"PRODID:-//teste//orfao//PT-BR",
            b"BEGIN:VEVENT", b"UID:orfao-1", b"DTSTART:20261215T170000Z",
            b"RECURRENCE-ID:20261215T170000Z", b"SUMMARY:Orfao", b"END:VEVENT",
            b"END:VCALENDAR", b"",
        ])
        self.adicionar(HREF + "orfao.ics", orfao)

        _, data = self.chamar({"from": "2026-12-15", "to": "2026-12-15"})

        self.assertEqual(data["count"], 0)

    # --- rota ------------------------------------------------------------
    def test_rota_declara_escopo_de_leitura(self) -> None:
        router = Router()
        events.registrar(router)
        rota, _ = router.match("GET", "/v1/events")
        self.assertEqual(rota.scopes, events.SCOPES)
        self.assertEqual(rota.handler, events.listar)
        self.assertTrue(all(escopo.endswith(":read") for escopo in rota.scopes))


class SyncRealComDubleTest(unittest.TestCase):
    """Uma passada real de `agenda.sync` com as duas chamadas de rede dubladas."""

    def test_calendario_vazio_sincroniza_e_lista(self) -> None:
        tmp = TemporaryDirectory(prefix="agenda-eventos-sync-")
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "agenda.db"
        conn = connect(db_path)
        self.addCleanup(conn.close)
        init_db(conn)
        settings = Settings(
            db_path=db_path,
            logs_dir=Path(tmp.name) / "logs",
            apple_username="teste@exemplo.com",
            apple_app_password="senha-falsa-de-teste",
        )
        CalendarsRepo.upsert_calendar(
            conn, calendar_id=CAL_ID, href=HREF, nome="Pessoal", tipo="calendar",
            sincronizado_em="2020-01-01T00:00:00Z",
        )
        corpo = _ics("evt-sync", inicio="20261215T170000Z", fim="20261215T180000Z")
        remoto = [RecursoRemoto(href=HREF + "sync.ics", etag='"e1"')]

        with mock.patch.object(sync_mod.caldav, "propfind_recursos",
                               lambda *a, **k: remoto), \
                mock.patch.object(sync_mod.caldav, "multiget",
                                  lambda *a, **k: [RecursoBaixado(
                                      href=HREF + "sync.ics", etag='"e1"', raw=corpo)]):
            ctx = RequestContext(
                method="GET", path="/v1/events",
                query={"from": ["2026-12-15"], "to": ["2026-12-15"]},
                headers={}, body=b"", request_id="req_sync", token=None,
                settings=settings,
            )
            status, data = events.listar(ctx, {})

        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["items"][0]["revision"], '"e1"')
        self.assertEqual(ResourcesRepo.contar(conn, CAL_ID), 1)


if __name__ == "__main__":
    unittest.main()


class RotaHTTPTest(unittest.TestCase):
    """Uma requisição HTTP de verdade: prova a rota registrada e o envelope."""

    def setUp(self) -> None:
        import http.client
        import threading
        from http.server import ThreadingHTTPServer  # noqa: F401

        from agenda.server import build_router, create_server

        self.tmp = TemporaryDirectory(prefix="agenda-eventos-http-")
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.db_path = self.dir / "agenda.db"
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.settings = Settings(
            db_path=self.db_path,
            logs_dir=self.dir / "logs",
            apple_username="teste@exemplo.com",
            apple_app_password="senha-falsa-de-teste",
        )
        CalendarsRepo.upsert_calendar(
            self.conn, calendar_id=CAL_ID, href=HREF, nome="Pessoal",
            tipo="calendar", sincronizado_em=agora_utc(),
        )
        ResourcesRepo.upsert_resource(
            self.conn, calendar_id=CAL_ID, href=HREF + "unico.ics", kind="VEVENT",
            raw_ics=_ics("evt-unico", inicio="20261215T170000Z",
                         fim="20261215T180000Z"),
            etag='"e1"',
        )
        self.servidor = create_server(self.settings, build_router(self.settings))
        self.porta = self.servidor.server_address[1]
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.addCleanup(self._parar)
        self.http = http.client

    def _parar(self) -> None:
        self.servidor.shutdown()
        self.servidor.server_close()

    def _get(self, caminho: str):
        con = self.http.HTTPConnection("127.0.0.1", self.porta, timeout=5)
        try:
            con.request("GET", caminho, headers={"X-API-Version": "1"})
            resposta = con.getresponse()
            return resposta.status, resposta.read()
        finally:
            con.close()

    def test_get_events_devolve_envelope(self) -> None:
        import json

        status, corpo = self._get("/v1/events?from=2026-12-15&to=2026-12-15")
        self.assertEqual(status, 200, corpo)
        dados = json.loads(corpo)
        self.assertTrue(dados["ok"])
        self.assertEqual(dados["data"]["count"], 1)
        self.assertIn("request_id", dados)

    def test_janela_excedida_vira_envelope_de_erro(self) -> None:
        import json

        status, corpo = self._get("/v1/events?from=2026-01-01&to=2026-06-01")
        self.assertEqual(status, 400, corpo)
        erro = json.loads(corpo)["error"]
        self.assertEqual(erro["code"], "JANELA_EXCEDIDA")
