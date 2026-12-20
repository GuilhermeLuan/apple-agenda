"""Testes de contrato/HTTP da v1 com Apple simulada (sem rede real)."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from agenda import tokens
from agenda.aliases import calendar_id_de_href
from agenda.caldav import (
    AppleIndisponivel,
    AppleNaoEncontrado,
    CalendarioRemoto,
    ConfirmacaoPendente,
    CredencialAppleInvalida,
    PrecondicaoFalhou,
    RecursoBaixado,
    RecursoRemoto,
)
from agenda.config import Settings
from agenda.server import build_router, create_server
from agenda.storage.db import connect, init_db

FIXTURES = Path(__file__).resolve().parent / "fixtures"
H_PESSOAL = "/calendarios/pessoal/"
H_TRABALHO = "/calendarios/trabalho/"
H_FACULDADE = "/calendarios/faculdade/"
H_ESTUDOS = "/calendarios/estudos/"
H_LEMBRETES = "/calendarios/lembretes/"

TODOS_ESCOPOS = (
    "events:pessoal:read",
    "events:pessoal:create",
    "events:pessoal:update",
    "events:trabalho:read",
    "events:faculdade:read",
    "events:estudos:read",
    "reminders:lembretes:read",
    "reminders:lembretes:create",
    "reminders:lembretes:update",
)


def fixture(nome: str) -> bytes:
    return (FIXTURES / f"{nome}.ics").read_bytes()


def ics_evento(
    uid: str,
    *,
    inicio: str = "20261215T170000Z",
    fim: str = "20261215T180000Z",
    titulo: str = "Evento",
    rrule: str | None = None,
    extracao: str = "",
) -> bytes:
    linhas = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//teste//v1//PT-BR",
        "BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20261201T120000Z",
        f"DTSTART:{inicio}", f"DTEND:{fim}", f"SUMMARY:{titulo}",
    ]
    if rrule:
        linhas.append(f"RRULE:{rrule}")
    if extracao:
        linhas.append(extracao)
    linhas += ["END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(linhas).encode("utf-8")


def ics_lembrete(
    uid: str,
    *,
    titulo: str = "Pagar conta",
    due: str | None = None,
    status: str = "NEEDS-ACTION",
    priority: int = 5,
    notes: str | None = None,
    extracao: str = "",
) -> bytes:
    linhas = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//teste//v1//PT-BR",
        "BEGIN:VTODO", f"UID:{uid}", "DTSTAMP:20261201T120000Z",
        f"SUMMARY:{titulo}", f"STATUS:{status}", f"PRIORITY:{priority}",
    ]
    if due:
        linhas.append(f"DUE:{due}")
    if notes:
        linhas.append(f"DESCRIPTION:{notes}")
    if extracao:
        linhas.append(extracao)
    linhas += ["END:VTODO", "END:VCALENDAR", ""]
    return "\r\n".join(linhas).encode("utf-8")


class FakeCalDAV:
    def __init__(self) -> None:
        self.calendars = [
            CalendarioRemoto(H_PESSOAL, "Pessoal", "calendar", "#1E90FF", False),
            CalendarioRemoto(H_TRABALHO, "Trabalho", "calendar", "#FF0000", False),
            CalendarioRemoto(H_FACULDADE, "Faculdade", "calendar", "#00AA00", False),
            CalendarioRemoto(H_ESTUDOS, "Estudos", "calendar", "#AA00AA", False),
            CalendarioRemoto(H_LEMBRETES, "Lembretes", "reminders", None, False),
        ]
        self.recursos: dict[str, dict[str, tuple[str, bytes]]] = {
            c.href: {} for c in self.calendars
        }
        self.contador = 0
        self.puts = 0
        self.deletes = 0
        self.erro_calendarios = None
        self.erro_put = None
        self.erro_delete = None
        self.erro_multiget = None
        self.puts_ligados = False

    def propfind_calendarios(self, settings, conn):
        if self.erro_calendarios is not None:
            raise self.erro_calendarios
        return list(self.calendars)

    def propfind_recursos(self, settings, conn, calendar_href):
        if calendar_href not in self.recursos:
            raise AppleIndisponivel()
        return [
            RecursoRemoto(href=href, etag=etag)
            for href, (etag, _raw) in self.recursos[calendar_href].items()
        ]

    def multiget(self, settings, conn, calendar_href, hrefs):
        if self.erro_multiget is not None:
            raise self.erro_multiget
        itens = self.recursos.get(calendar_href, {})
        saida = []
        for href in hrefs:
            if href in itens:
                etag, raw = itens[href]
                saida.append(RecursoBaixado(href=href, etag=etag, raw=raw))
        return saida

    def put_recurso(self, settings, conn, href, corpo, *, etag=None, if_none_match=False, **kw):
        if self.erro_put is not None:
            raise self.erro_put
        calendario = next((h for h in self.recursos if href.startswith(h)), None)
        if calendario is None:
            raise AppleNaoEncontrado()
        existente = self.recursos[calendario].get(href)
        if if_none_match and existente is not None:
            raise PrecondicaoFalhou()
        if etag is not None:
            if existente is None:
                raise AppleNaoEncontrado()
            if existente[0] != etag:
                raise PrecondicaoFalhou()
        self.contador += 1
        self.puts += 1
        novo_etag = f'"etag-{self.contador}"'
        self.recursos[calendario][href] = (novo_etag, bytes(corpo))
        return novo_etag

    def delete_recurso(self, settings, conn, href, *, etag=None, **kw):
        if self.erro_delete is not None:
            raise self.erro_delete
        calendario = next((h for h in self.recursos if href.startswith(h)), None)
        if calendario is None:
            return False
        existente = self.recursos[calendario].get(href)
        if existente is None:
            return False
        if etag is not None and existente[0] != etag:
            raise PrecondicaoFalhou()
        del self.recursos[calendario][href]
        self.deletes += 1
        return True

    def seed(self, calendar_href: str, nome: str, raw: bytes, etag: str | None = None) -> str:
        href = calendar_href + nome
        if etag is None:
            self.contador += 1
            etag = f'"etag-{self.contador}"'
        self.recursos[calendar_href][href] = (etag, raw)
        return href


@dataclass
class Resposta:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def json(self):
        return json.loads(self.body.decode("utf-8")) if self.body else None


class V1Base(unittest.TestCase):
    token_padrao = True
    allow_delete = False
    aliases = None

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="agenda-v1-")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        extras = {}
        if self.aliases is not None:
            extras["aliases"] = dict(self.aliases)
        self.settings = Settings(
            env="dev",
            host="127.0.0.1",
            port=0,
            db_path=base / "agenda.db",
            logs_dir=base / "logs",
            apple_username="teste@exemplo.com",
            apple_app_password="senha-canario-v1",
            fuso_padrao="America/Sao_Paulo",
            janela_max_dias=90,
            allow_delete=self.allow_delete,
            log_level="DEBUG",
            **extras,
        )
        self.conn = connect(self.settings.db_path)
        init_db(self.conn)
        self.addCleanup(self.conn.close)

        self.apple = FakeCalDAV()
        for nome in (
            "propfind_calendarios",
            "propfind_recursos",
            "multiget",
            "put_recurso",
            "delete_recurso",
        ):
            patcher = mock.patch(
                f"agenda.caldav.{nome}", getattr(self.apple, nome)
            )
            patcher.start()
            self.addCleanup(patcher.stop)

        self.router = build_router(self.settings)
        self.servidor = create_server(self.settings, self.router)
        self.porta = self.servidor.server_address[1]
        self.thread = threading.Thread(
            target=self.servidor.serve_forever, daemon=True
        )
        self.thread.start()
        self.addCleanup(self._parar)

        self.token = self.emitir("teste", TODOS_ESCOPOS) if self.token_padrao else None

    def _parar(self) -> None:
        self.servidor.shutdown()
        self.servidor.server_close()
        self.thread.join(timeout=5)

    def emitir(self, agente: str, escopos, *, operador: bool = False) -> str:
        return tokens.emitir(self.conn, agente, escopos, operador=operador).token

    def req(
        self,
        metodo: str,
        caminho: str,
        *,
        token: str | None | object = ...,
        json_body=None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        params: dict | None = None,
    ) -> Resposta:
        if params:
            caminho = f"{caminho}?{urlencode(params)}"
        cabecalhos = dict(headers or {})
        if token is ...:
            token = self.token
        if token is not None and not any(k.lower() == "authorization" for k in cabecalhos):
            cabecalhos["Authorization"] = f"Bearer {token}"
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            cabecalhos.setdefault("Content-Type", "application/json")
        if body is not None:
            cabecalhos.setdefault("Content-Length", str(len(body)))
        conexao = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=10)
        try:
            conexao.request(metodo, caminho, body=body, headers=cabecalhos)
            resposta = conexao.getresponse()
            dados = resposta.read()
            return Resposta(
                status=resposta.status,
                headers={k.lower(): v for k, v in resposta.getheaders()},
                body=dados,
            )
        finally:
            conexao.close()

    def assert_ok(self, r: Resposta, status: int = 200):
        self.assertEqual(r.status, status, r.body.decode("utf-8", "replace"))
        corpo = r.json
        self.assertTrue(corpo["ok"], corpo)
        self.assertIn("request_id", corpo)
        return corpo.get("data")

    def assert_erro(self, r: Resposta, codigo: str, status: int):
        self.assertEqual(r.status, status, r.body.decode("utf-8", "replace"))
        corpo = r.json
        self.assertFalse(corpo["ok"], corpo)
        self.assertEqual(corpo["error"]["code"], codigo, corpo)
        self.assertIn("request_id", corpo)
        return corpo["error"]

    def calendarios_do_banco(self) -> dict[str, str]:
        return {
            linha["nome"]: linha["calendar_id"]
            for linha in self.conn.execute("SELECT nome, calendar_id FROM calendars")
        }

    def semear_calendarios(self) -> dict[str, str]:
        r = self.req("GET", "/v1/calendars")
        self.assertEqual(r.status, 200, r.body)
        return self.calendarios_do_banco()


class SaudeAuthTest(V1Base):
    def test_health_sem_token_401_com_envelope(self) -> None:
        r = self.req("GET", "/v1/health", token=None)
        self.assert_erro(r, "TOKEN_AUSENTE", 401)

    def test_health_token_invalido_401(self) -> None:
        r = self.req("GET", "/v1/health", token="oaa_v1_" + "x" * 43)
        self.assert_erro(r, "TOKEN_INVALIDO", 401)

    def test_health_token_valido_200(self) -> None:
        r = self.req("GET", "/v1/health")
        data = self.assert_ok(r)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["checks"]["database"]["status"], "ok")

    def test_health_nao_chama_apple_e_reflete_estado(self) -> None:
        from agenda.handlers import health as health_mod

        health_mod.definir_estado(self.settings, {
            "apple_credential": {"status": "error", "message": "Credencial recusada pela Apple"},
            "caldav": {"status": "error", "message": "Sem conexão com o shard"},
        })
        with mock.patch.object(self.apple, "propfind_calendarios", side_effect=AssertionError("não pode chamar")):
            r = self.req("GET", "/v1/health")
        data = self.assert_ok(r)
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["checks"]["apple_credential"]["message"], "Credencial recusada pela Apple")
        self.assertNotIn("senha-canario", json.dumps(data))

    def test_revogado_e_expirado_401(self) -> None:
        emitido = tokens.emitir(self.conn, "x", ("events:pessoal:read",))
        self.assertTrue(tokens.revogar(self.conn, emitido.token_id))
        r = self.req("GET", "/v1/health", token=emitido.token)
        self.assert_erro(r, "TOKEN_INVALIDO", 401)


class CalendariosTest(V1Base):
    def test_calendarios_filtrados_por_escopo(self) -> None:
        token = self.emitir("so-pessoal", ("events:pessoal:read",))
        r = self.req("GET", "/v1/calendars", token=token)
        data = self.assert_ok(r)
        self.assertEqual([i["name"] for i in data["items"]], ["Pessoal"])
        item = data["items"][0]
        self.assertEqual(set(item), {"id", "name", "type", "color", "read_only"})
        self.assertEqual(item["id"], calendar_id_de_href(H_PESSOAL))
        self.assertEqual(item["type"], "calendar")
        self.assertFalse(item["read_only"])

    def test_lembretes_no_calendarios(self) -> None:
        token = self.emitir("lembretes", ("reminders:lembretes:read",))
        data = self.assert_ok(self.req("GET", "/v1/calendars", token=token))
        self.assertEqual([i["name"] for i in data["items"]], ["Lembretes"])
        self.assertEqual(data["items"][0]["type"], "reminders")

    def test_sem_read_403(self) -> None:
        token = self.emitir("so-create", ("events:pessoal:create",))
        r = self.req("GET", "/v1/calendars", token=token)
        self.assert_erro(r, "ESCOPO_INSUFICIENTE", 403)

    def test_apple_fora_503_sem_lista_parcial(self) -> None:
        self.apple.erro_calendarios = AppleIndisponivel()
        r = self.req("GET", "/v1/calendars")
        self.assert_erro(r, "APPLE_INDISPONIVEL", 503)
        self.assertNotIn("items", r.json)

    def test_calendario_outro_alias_nao_aparece(self) -> None:
        token = self.emitir("so-trabalho", ("events:trabalho:read",))
        data = self.assert_ok(self.req("GET", "/v1/calendars", token=token))
        self.assertEqual([i["name"] for i in data["items"]], ["Trabalho"])


class EventosLeituraTest(V1Base):
    def setUp(self) -> None:
        super().setUp()
        self.apple.seed(H_PESSOAL, "unico.ics", ics_evento(
            "evt-unico", titulo="Reunião de arquitetura",
            inicio="20261215T170000Z", fim="20261215T180000Z",
            extracao="LOCATION:Sala 2\r\nDESCRIPTION:Levar o contrato da API.",
        ), etag='"etag-abc123"')

    def test_lista_campos_do_contrato(self) -> None:
        data = self.assert_ok(self.req(
            "GET", "/v1/events", params={"from": "2026-12-11", "to": "2026-12-17"}
        ))
        self.assertEqual(data["window"], {
            "from": "2026-12-11", "to": "2026-12-17",
            "timezone": "America/Sao_Paulo",
        })
        self.assertEqual(data["count"], 1)
        item = data["items"][0]
        self.assertEqual(item["title"], "Reunião de arquitetura")
        self.assertEqual(item["start"], "2026-12-15T17:00:00Z")
        self.assertEqual(item["end"], "2026-12-15T18:00:00Z")
        self.assertEqual(item["start_local"], "2026-12-15T14:00:00-03:00")
        self.assertEqual(item["end_local"], "2026-12-15T15:00:00-03:00")
        self.assertEqual(item["location"], "Sala 2")
        self.assertEqual(item["notes"], "Levar o contrato da API.")
        self.assertEqual(item["status"], "confirmed")
        self.assertIsNone(item["recurrence"])
        self.assertEqual(item["revision"], '"etag-abc123"')
        self.assertTrue(item["id"].startswith("evt_"))

    def test_serie_com_exdate_e_override(self) -> None:
        self.apple.seed(H_PESSOAL, "serie.ics", fixture("serie_semanal_com_exdate"))
        self.apple.seed(H_PESSOAL, "override.ics", fixture("serie_semanal_com_override"))
        data = self.assert_ok(self.req(
            "GET", "/v1/events", params={"from": "2026-02-01", "to": "2026-03-31"}
        ))
        com_recorrencia = [i for i in data["items"] if i["recurrence"]]
        self.assertEqual(len(com_recorrencia), 5 + 4)
        self.assertTrue(all("_" in i["id"] for i in com_recorrencia))

    def test_ocorrencia_cancelada_fica_fora_da_lista(self) -> None:
        self.apple.recursos[H_PESSOAL].clear()
        self.apple.seed(H_PESSOAL, "serie.ics", fixture("serie_semanal_com_ocorrencia_cancelada"))
        data = self.assert_ok(self.req(
            "GET", "/v1/events", params={"from": "2026-04-06", "to": "2026-04-20"}
        ))
        self.assertEqual(
            [i["start"] for i in data["items"]],
            ["2026-04-06T14:00:00Z", "2026-04-20T14:00:00Z"],
        )

    def test_dia_inteiro_sem_hora(self) -> None:
        self.apple.recursos[H_PESSOAL].clear()
        self.apple.seed(H_PESSOAL, "feriado.ics", fixture("dia_inteiro"))
        data = self.assert_ok(self.req(
            "GET", "/v1/events", params={"from": "2026-03-09", "to": "2026-03-11"}
        ))
        item = data["items"][0]
        self.assertTrue(item["all_day"])
        self.assertEqual(item["start"], "2026-03-10")
        self.assertEqual(item["end"], "2026-03-11")

    def test_tz_muda_local_nao_utc(self) -> None:
        data = self.assert_ok(self.req(
            "GET", "/v1/events",
            params={"from": "2026-12-15", "to": "2026-12-15", "tz": "America/New_York"},
        ))
        item = data["items"][0]
        self.assertEqual(item["start"], "2026-12-15T17:00:00Z")
        self.assertEqual(item["start_local"], "2026-12-15T12:00:00-05:00")
        self.assertEqual(data["window"]["timezone"], "America/New_York")

    def test_barra_de_filtros_e_erros(self) -> None:
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-01-01", "to": "2026-06-01"}
        ), "JANELA_EXCEDIDA", 400)
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-06-01", "to": "2026-06-02",
                                          "tz": "Marte/Olympus"}
        ), "FUSO_INVALIDO", 422)
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"to": "2026-06-02"}
        ), "PARAMETROS_OBRIGATORIOS", 400)
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-06-02", "to": "2026-06-01"}
        ), "REQUISICAO_INVALIDA", 400)
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-6-1", "to": "2026-06-02"}
        ), "REQUISICAO_INVALIDA", 400)
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-06-01", "to": "2026-06-02",
                                          "limit": "10"}
        ), "REQUISICAO_INVALIDA", 400)

    def test_rrule_fora_do_subconjunto_422_com_items(self) -> None:
        self.apple.seed(H_PESSOAL, "ruim.ics", ics_evento(
            "ruim", inicio="20261201T120000Z", fim="20261201T130000Z",
            rrule="FREQ=DAILY;BYMONTH=12",
        ))
        err = self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-12-01", "to": "2026-12-10"}
        ), "RRULE_NAO_SUPORTADA", 422)
        self.assertEqual(len(err["details"]["items"]), 1)
        self.assertIn("event_id", err["details"]["items"][0])
        self.assertEqual(err["details"]["items"][0]["rule"], "FREQ=DAILY;BYMONTH=12")

    def test_calendar_id_filtra_e_erros_de_escopo(self) -> None:
        self.apple.seed(H_TRABALHO, "t.ics", ics_evento(
            "evt-trabalho", inicio="20261215T190000Z", fim="20261215T200000Z",
            titulo="Trabalho",
        ))
        calendarios = self.semear_calendarios()
        traballho_id = calendarios["Trabalho"]
        token = self.emitir("so-pessoal", ("events:pessoal:read",))
        self.assert_erro(self.req(
            "GET", "/v1/events", token=token,
            params={"from": "2026-12-15", "to": "2026-12-15", "calendar_id": traballho_id},
        ), "ESCOPO_INSUFICIENTE", 403)
        self.assert_erro(self.req(
            "GET", "/v1/events",
            params={"from": "2026-12-15", "to": "2026-12-15", "calendar_id": "cal_naoexiste"},
        ), "CALENDARIO_NAO_ENCONTRADO", 404)
        data = self.assert_ok(self.req(
            "GET", "/v1/events",
            params={"from": "2026-12-15", "to": "2026-12-15", "calendar_id": traballho_id},
        ))
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["items"][0]["calendar_id"], traballho_id)

    def test_recurso_ilegivel_e_override_orfao_nao_derrubam(self) -> None:
        self.apple.seed(H_PESSOAL, "ruim.ics", b"isto nao e um ics")
        self.apple.seed(
            H_PESSOAL, "orfao.ics",
            ics_evento("orfao-1", inicio="20261215T170000Z", fim="20261215T180000Z",
                       extracao="RECURRENCE-ID:20261215T170000Z"),
        )
        data = self.assert_ok(self.req(
            "GET", "/v1/events", params={"from": "2026-12-15", "to": "2026-12-15"}
        ))
        self.assertEqual(data["count"], 1)

    def test_get_evento_por_id_ocorrencia_e_cancelada(self) -> None:
        self.apple.recursos[H_PESSOAL].clear()
        raw = fixture("serie_semanal_com_ocorrencia_cancelada")
        self.apple.seed(H_PESSOAL, "serie.ics", raw)
        data = self.assert_ok(self.req(
            "GET", "/v1/events", params={"from": "2026-04-06", "to": "2026-04-20"}
        ))
        primeiro = data["items"][0]
        mestre = self.assert_ok(self.req(
            "GET", f"/v1/events/{primeiro['recurrence']['series_id']}"
        ))
        self.assertTrue(mestre["recurrence"]["rule"].startswith("FREQ=WEEKLY"))
        self.assertEqual(mestre["id"], primeiro["recurrence"]["series_id"])
        oc = self.assert_ok(self.req("GET", f"/v1/events/{primeiro['id']}"))
        self.assertEqual(oc["id"], primeiro["id"])
        cancelada = self.assert_ok(self.req(
            "GET", f"/v1/events/{primeiro['recurrence']['series_id']}_20260413T140000Z"
        ))
        self.assertEqual(cancelada["status"], "cancelled")
        self.assert_erro(self.req(
            "GET", "/v1/events/evt_000000000000000000000000"
        ), "EVENTO_NAO_ENCONTRADO", 404)
        self.assert_erro(self.req(
            "GET", "/v1/events/nao-e-evt"
        ), "VALIDACAO_FALHOU", 400)

    def test_evento_de_outro_calendario_404(self) -> None:
        self.apple.recursos[H_PESSOAL].clear()
        self.apple.seed(H_TRABALHO, "t.ics", ics_evento(
            "evt-t", inicio="20261215T190000Z", fim="20261215T200000Z"
        ))
        token = self.emitir("so-pessoal", ("events:pessoal:read",))
        data = self.assert_ok(self.req(
            "GET", "/v1/events", token=token,
            params={"from": "2026-12-15", "to": "2026-12-15"},
        ))
        self.assertEqual(data["count"], 0)
        # id do evento do Trabalho não é visível para token de Pessoal: 404
        self.apple.seed(H_TRABALHO, "t2.ics", ics_evento(
            "evt-t2", inicio="20261215T190000Z", fim="20261215T200000Z"
        ))
        # token com leitura em trabalho para descobrir id, depois token de pessoal
        token_trab = self.emitir("so-trab", ("events:trabalho:read",))
        dados_trab = self.assert_ok(self.req(
            "GET", "/v1/events", token=token_trab,
            params={"from": "2026-12-15", "to": "2026-12-15"},
        ))
        alvo = dados_trab["items"][0]["id"]
        self.assert_erro(self.req("GET", f"/v1/events/{alvo}", token=token),
                         "EVENTO_NAO_ENCONTRADO", 404)


class EventosEscritaTest(V1Base):
    def setUp(self) -> None:
        super().setUp()
        self.cals = self.semear_calendarios()
        self.cal_pessoal = self.cals["Pessoal"]

    def corpo_evento(self, **mudanca):
        base = {
            "calendar_id": self.cal_pessoal,
            "title": "Reunião de arquitetura",
            "start": "2026-12-15T14:00:00-03:00",
            "end": "2026-12-15T15:00:00-03:00",
            "timezone": "America/Sao_Paulo",
            "all_day": False,
            "location": "Sala 2",
            "notes": "Levar o contrato da API.",
            "recurrence": {"rule": "FREQ=WEEKLY;BYDAY=TU;COUNT=4"},
        }
        base.update(mudanca)
        return base

    def test_criar_evento_201_com_id_local_replay_e_audit(self) -> None:
        chave = str(uuid.uuid4())
        r = self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        )
        data = self.assert_ok(r, 201)
        self.assertEqual(r.headers.get("location"), f"/v1/events/{data['id']}")
        self.assertEqual(data["title"], "Reunião de arquitetura")
        self.assertEqual(data["start"], "2026-12-15T17:00:00Z")
        self.assertEqual(data["end"], "2026-12-15T18:00:00Z")
        self.assertEqual(data["recurrence"]["rule"], "FREQ=WEEKLY;BYDAY=TU;COUNT=4")
        self.assertEqual(data["recurrence"]["occurrence_id"], None)
        self.assertTrue(data["revision"].startswith('"etag-'))
        self.assertEqual(self.apple.puts, 1)

        # leitura de volta pela API
        lido = self.assert_ok(self.req("GET", f"/v1/events/{data['id']}"))
        self.assertEqual(lido["title"], data["title"])
        self.assertEqual(lido["notes"], "Levar o contrato da API.")

        # replay idempotente
        r2 = self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        )
        data2 = self.assert_ok(r2, 201)
        self.assertEqual(data2["id"], data["id"])
        self.assertEqual(r2.headers.get("idempotent-replay"), "true")
        self.assertEqual(self.apple.puts, 1)

        # conflito de corpo
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(title="Outro"),
            headers={"Idempotency-Key": chave},
        ), "IDEMPOTENCIA_CONFLITANTE", 409)

        # auditoria antes/depois
        linhas = list(self.conn.execute(
            "SELECT * FROM audit_log WHERE categoria='escrita' ORDER BY audit_id"
        ))
        self.assertEqual(len(linhas), 1)
        linha = linhas[0]
        self.assertEqual(linha["acao"], "event.create")
        self.assertEqual(linha["resultado"], "success")
        self.assertEqual(linha["http_status"], 201)
        self.assertEqual(linha["agente"], "teste")
        self.assertIsNone(linha["antes"])
        self.assertIn("Reunião de arquitetura", linha["depois"])

    def test_criar_dia_inteiro_sem_hora(self) -> None:
        r = self.req(
            "POST", "/v1/events",
            json_body=self.corpo_evento(
                title="Feriado", start="2026-12-17", end="2026-12-18",
                all_day=True, location=None, notes=None, recurrence=None,
            ),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        data = self.assert_ok(r, 201)
        self.assertTrue(data["all_day"])
        self.assertEqual(data["start"], "2026-12-17")
        self.assertEqual(data["end"], "2026-12-18")
        self.assertIsNone(data["location"])
        self.assertIsNone(data["recurrence"])

    def test_validacoes_e_idempotency_key(self) -> None:
        base = self.corpo_evento()
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body={k: v for k, v in base.items() if k != "title"},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "PARAMETROS_OBRIGATORIOS", 400)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=base,
        ), "IDEMPOTENCY_KEY_AUSENTE", 400)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=base,
            headers={"Idempotency-Key": "curta"},
        ), "VALIDACAO_FALHOU", 400)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(end="2026-12-15T13:00:00-03:00"),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "VALIDACAO_FALHOU", 400)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(recurrence={"rule": "FREQ=DAILY;BYMONTH=12"}),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "RRULE_NAO_SUPORTADA", 422)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(recurrence={"rule": "FREQ=DAILY", "rdate": "x"}),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "VALIDACAO_FALHOU", 400)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(timezone="Marte/Olympus"),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "FUSO_INVALIDO", 422)
        self.assertEqual(self.apple.puts, 0)

    def test_sem_escopo_de_criacao_403_e_nada_escrito(self) -> None:
        token = self.emitir("leitura", ("events:pessoal:read",))
        r = self.req(
            "POST", "/v1/events", token=token, json_body=self.corpo_evento(),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        self.assert_erro(r, "ESCOPO_INSUFICIENTE", 403)
        self.assertEqual(self.apple.puts, 0)

    def test_calendario_fora_do_escopo_403(self) -> None:
        token = self.emitir("so-criar-pessoal", ("events:pessoal:create",))
        outro = self.cals["Trabalho"]
        r = self.req(
            "POST", "/v1/events", token=token,
            json_body=self.corpo_evento(calendar_id=outro),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        self.assert_erro(r, "ESCOPO_INSUFICIENTE", 403)
        self.assertEqual(self.apple.puts, 0)

    def test_put_ambiguo_503_pendente_replay_e_audit_unknown(self) -> None:
        self.apple.erro_put = ConfirmacaoPendente()
        chave = str(uuid.uuid4())
        r = self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        )
        erro = self.assert_erro(r, "CONFIRMACAO_PENDENTE", 503)
        self.assertIn("id", erro["details"])
        self.assertIn("uid", erro["details"])
        linha = self.conn.execute(
            "SELECT resultado, erro_codigo FROM audit_log WHERE categoria='escrita'"
        ).fetchone()
        self.assertEqual(linha["resultado"], "unknown")
        self.assertEqual(linha["erro_codigo"], "CONFIRMACAO_PENDENTE")
        r2 = self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        )
        self.assert_erro(r2, "CONFIRMACAO_PENDENTE", 503)
        self.assertEqual(r2.headers.get("idempotent-replay"), "true")

    def test_put_apple_indisponivel_libera_chave(self) -> None:
        self.apple.erro_put = AppleIndisponivel()
        chave = str(uuid.uuid4())
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        ), "APPLE_INDISPONIVEL", 503)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0], 0
        )
        self.apple.erro_put = None
        data = self.assert_ok(self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        ), 201)
        self.assertTrue(data["id"].startswith("evt_"))

    def test_colisao_uid_412_terminal(self) -> None:
        self.apple.erro_put = PrecondicaoFalhou()
        chave = str(uuid.uuid4())
        r = self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        )
        self.assert_erro(r, "PRECONDICAO_FALHOU", 412)
        r2 = self.req(
            "POST", "/v1/events", json_body=self.corpo_evento(),
            headers={"Idempotency-Key": chave},
        )
        self.assert_erro(r2, "PRECONDICAO_FALHOU", 412)
        self.assertEqual(r2.headers.get("idempotent-replay"), "true")

    def test_limite_de_escrita_429(self) -> None:
        # burst 5: a 6ª escrita em rajada recebe 429 com Retry-After
        ultima = None
        for _ in range(6):
            ultima = self.req(
                "POST", "/v1/events", json_body=self.corpo_evento(),
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
        self.assert_erro(ultima, "LIMITE_REQUISICOES", 429)
        self.assertIn("retry-after", ultima.headers)
        self.assertEqual(ultima.headers.get("x-ratelimit-remaining"), "0")


class LembretesTest(V1Base):
    def setUp(self) -> None:
        super().setUp()
        self.cals = self.semear_calendarios()
        self.list_id = self.cals["Lembretes"]

    def test_listar_pendentes_ordenados_sem_data_por_ultimo(self) -> None:
        self.apple.seed(H_LEMBRETES, "a.ics", ics_lembrete(
            "rem-1", titulo="Sem data", due=None
        ))
        self.apple.seed(H_LEMBRETES, "b.ics", ics_lembrete(
            "rem-2", titulo="Hoje", due="20261212T210000Z", notes="nota"
        ))
        self.apple.seed(H_LEMBRETES, "c.ics", ics_lembrete(
            "rem-3", titulo="Amanhã", due="20261213T120000Z"
        ))
        self.apple.seed(H_LEMBRETES, "d.ics", ics_lembrete(
            "rem-4", titulo="Feito", status="COMPLETED",
            extracao="COMPLETED:20261211T120000Z",
        ))
        r = self.req("GET", "/v1/reminders", params={"limit": "2"})
        data = self.assert_ok(r)
        self.assertEqual(r.json["meta"], {"total": 3, "has_more": True})
        self.assertEqual(data["count"], 2)
        self.assertEqual([i["title"] for i in data["items"]], ["Hoje", "Amanhã"])
        item = data["items"][0]
        self.assertEqual(item["id"][:4], "rem_")
        self.assertEqual(item["due"], "2026-12-12T21:00:00Z")
        self.assertEqual(item["due_local"], "2026-12-12T18:00:00-03:00")
        self.assertEqual(item["notes"], "nota")
        self.assertEqual(item["priority"], 5)
        self.assertFalse(item["completed"])
        self.assertIsNone(item["completed_at"])
        self.assertEqual(item["list_id"], self.list_id)

    def test_listar_sem_data_fica_por_ultimo(self) -> None:
        self.apple.seed(H_LEMBRETES, "sem.ics", ics_lembrete("sem", titulo="Sem"))
        self.apple.seed(H_LEMBRETES, "com.ics", ics_lembrete(
            "com", titulo="Com", due="20261212T210000Z"
        ))
        data = self.assert_ok(self.req("GET", "/v1/reminders"))
        self.assertEqual([i["title"] for i in data["items"]], ["Com", "Sem"])
        self.assertIsNone(data["items"][1]["due"])
        self.assertIsNone(data["items"][1]["due_local"])

    def test_list_id_e_escopo(self) -> None:
        token = self.emitir("s-em-lembrete", ("events:pessoal:read",))
        self.assert_erro(self.req("GET", "/v1/reminders", token=token),
                         "ESCOPO_INSUFICIENTE", 403)
        self.assert_erro(self.req(
            "GET", "/v1/reminders", params={"list_id": "cal_naoexiste"}
        ), "CALENDARIO_NAO_ENCONTRADO", 404)
        self.assert_erro(self.req(
            "GET", "/v1/reminders", params={"list_id": self.cals["Pessoal"]}
        ), "CALENDARIO_NAO_ENCONTRADO", 404)

    def corpo_lembrete(self, **mudanca):
        base = {
            "list_id": self.list_id,
            "title": "Pagar conta de luz",
            "due": "2026-12-12T18:00:00-03:00",
            "notes": "Valor: R$ 180,00",
            "priority": 5,
        }
        base.update(mudanca)
        return base

    def test_criar_lembrete_com_replay_e_audit(self) -> None:
        chave = str(uuid.uuid4())
        r = self.req(
            "POST", "/v1/reminders", json_body=self.corpo_lembrete(),
            headers={"Idempotency-Key": chave},
        )
        data = self.assert_ok(r, 201)
        self.assertEqual(r.headers.get("location"), f"/v1/reminders/{data['id']}")
        self.assertEqual(data["due"], "2026-12-12T21:00:00Z")
        self.assertEqual(data["due_local"], "2026-12-12T18:00:00-03:00")
        self.assertEqual(data["notes"], "Valor: R$ 180,00")
        self.assertEqual(data["priority"], 5)
        self.assertFalse(data["completed"])
        self.assertEqual(self.apple.puts, 1)

        r2 = self.req(
            "POST", "/v1/reminders", json_body=self.corpo_lembrete(),
            headers={"Idempotency-Key": chave},
        )
        data2 = self.assert_ok(r2, 201)
        self.assertEqual(data2["id"], data["id"])
        self.assertEqual(r2.headers.get("idempotent-replay"), "true")
        self.assertEqual(self.apple.puts, 1)

        lidos = self.assert_ok(self.req("GET", "/v1/reminders"))
        self.assertEqual(lidos["count"], 1)
        self.assertEqual(lidos["items"][0]["id"], data["id"])

        linha = self.conn.execute(
            "SELECT * FROM audit_log WHERE acao='reminder.create'"
        ).fetchone()
        self.assertEqual(linha["resultado"], "success")
        self.assertEqual(linha["http_status"], 201)

    def test_criar_validacoes(self) -> None:
        base = self.corpo_lembrete()
        self.assert_erro(self.req(
            "POST", "/v1/reminders", json_body={k: v for k, v in base.items() if k != "title"},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "PARAMETROS_OBRIGATORIOS", 400)
        self.assert_erro(self.req(
            "POST", "/v1/reminders", json_body=self.corpo_lembrete(due="2026-12-12T18:00:00"),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "FUSO_INVALIDO", 422)
        self.assert_erro(self.req(
            "POST", "/v1/reminders", json_body=self.corpo_lembrete(priority=10),
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "VALIDACAO_FALHOU", 400)
        token = self.emitir("leitura", ("reminders:lembretes:read",))
        self.assert_erro(self.req(
            "POST", "/v1/reminders", token=token, json_body=base,
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "ESCOPO_INSUFICIENTE", 403)
        self.assertEqual(self.apple.puts, 0)

    def test_complete_idempotente_e_audit(self) -> None:
        self.apple.seed(H_LEMBRETES, "x.ics", ics_lembrete(
            "rem-1", titulo="Pagar", due="20261212T210000Z"
        ))
        lista = self.assert_ok(self.req("GET", "/v1/reminders"))
        rid = lista["items"][0]["id"]
        r = self.req("POST", f"/v1/reminders/{rid}/complete", json_body={})
        data = self.assert_ok(r)
        self.assertTrue(data["completed"])
        self.assertIsNotNone(data["completed_at"])
        self.assertEqual(r.json["meta"], {"already_completed": False})
        self.assertEqual(self.apple.puts, 1)

        r2 = self.req("POST", f"/v1/reminders/{rid}/complete", json_body={})
        data2 = self.assert_ok(r2)
        self.assertEqual(data2["completed_at"], data["completed_at"])
        self.assertEqual(r2.json["meta"], {"already_completed": True})
        self.assertEqual(self.apple.puts, 1)

        depois = self.assert_ok(self.req("GET", "/v1/reminders"))
        self.assertEqual(depois["count"], 0)
        linhas = list(self.conn.execute(
            "SELECT * FROM audit_log WHERE acao='reminder.complete'"
        ))
        self.assertEqual(len(linhas), 1)
        self.assertEqual(linhas[0]["resultado"], "success")
        self.assertIsNotNone(linhas[0]["antes"])
        self.assertIsNotNone(linhas[0]["depois"])

    def test_complete_erros_de_corpo_e_404(self) -> None:
        self.apple.seed(H_LEMBRETES, "x.ics", ics_lembrete("rem-1"))
        rid = self.assert_ok(self.req("GET", "/v1/reminders"))["items"][0]["id"]
        self.assert_erro(self.req(
            "POST", f"/v1/reminders/{rid}/complete", json_body={"x": 1}
        ), "VALIDACAO_FALHOU", 400)
        r = self.req(
            "POST", f"/v1/reminders/{rid}/complete", body=b"{}",
            headers={"Content-Type": "text/plain"},
        )
        self.assert_erro(r, "TIPO_CONTEUDO_INVALIDO", 415)
        self.assert_erro(self.req(
            "POST", "/v1/reminders/rem_000000000000000000000000/complete", json_body={}
        ), "LEMBRETE_NAO_ENCONTRADO", 404)
        token = self.emitir("leitura", ("reminders:lembretes:read",))
        self.assert_erro(self.req(
            "POST", f"/v1/reminders/{rid}/complete", token=token, json_body={}
        ), "ESCOPO_INSUFICIENTE", 403)


class AuditoriaHttpTest(V1Base):
    def setUp(self) -> None:
        super().setUp()
        self.cals = self.semear_calendarios()
        self.operador = self.emitir("operador", ("audit:read",), operador=True)

    def _criar_evento(self, titulo: str = "Evento auditado") -> int:
        r = self.req(
            "POST", "/v1/events",
            json_body={
                "calendar_id": self.cals["Pessoal"],
                "title": titulo,
                "start": "2026-12-15T14:00:00-03:00",
                "end": "2026-12-15T15:00:00-03:00",
                "notes": "NOTA-SECRETA-NAO-DEVOLVER",
            },
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        self.assert_ok(r, 201)
        return r.json["data"]["id"]

    def test_audit_sem_escopo_403_e_post_405(self) -> None:
        self.assert_erro(self.req("GET", "/v1/audit", token=self.token),
                         "ESCOPO_INSUFICIENTE", 403)
        self.assert_erro(self.req("GET", "/v1/audit", token=None),
                         "TOKEN_AUSENTE", 401)
        self.assert_erro(self.req("POST", "/v1/audit", token=self.operador, json_body={}),
                         "METODO_NAO_PERMITIDO", 405)

    def test_consultar_sem_notas_e_com_filtros(self) -> None:
        self._criar_evento("Primeiro")
        self._criar_evento("Segundo")
        r = self.req("GET", "/v1/audit", token=self.operador,
                     params={"from": "2026-12-01T00:00:00Z",
                             "to": "2027-01-01T00:00:00Z"})
        data = self.assert_ok(r)
        self.assertEqual(len(data["items"]), 2)
        self.assertFalse(data["has_more"])
        self.assertIsNone(data["next_cursor"])
        self.assertNotIn("NOTA-SECRETA", r.body.decode())
        item = data["items"][0]
        self.assertEqual(item["action"], "event.create")
        self.assertEqual(item["agent"], "teste")
        self.assertEqual(item["result"], "success")
        self.assertEqual(item["target"]["alias"], "pessoal")
        self.assertEqual(item["target"]["type"], "event")
        self.assertEqual(item["summary_after"]["title"] in ("Primeiro", "Segundo"), True)
        self.assertNotIn("notes", item["summary_after"])
        data_filtrado = self.assert_ok(self.req(
            "GET", "/v1/audit", token=self.operador,
            params={"from": "2026-12-01T00:00:00Z", "to": "2027-01-01T00:00:00Z",
                    "agent": "teste", "action": "event.create"},
        ))
        self.assertEqual(len(data_filtrado["items"]), 2)

    def test_cursor_nao_repete_nem_pula(self) -> None:
        for i in range(3):
            self._criar_evento(f"E{i}")
        params = {"from": "2026-12-01T00:00:00Z", "to": "2027-01-01T00:00:00Z", "limit": "2"}
        p1 = self.assert_ok(self.req("GET", "/v1/audit", token=self.operador, params=params))
        self.assertTrue(p1["has_more"])
        self.assertIsNotNone(p1["next_cursor"])
        p2 = self.assert_ok(self.req("GET", "/v1/audit", token=self.operador,
                                     params={**params, "cursor": p1["next_cursor"]}))
        self.assertEqual(len(p2["items"]), 1)
        self.assertFalse(p2["has_more"])
        ids = [i["id"] for i in p1["items"] + p2["items"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids, sorted(ids, reverse=True))
        # cursor com filtro diferente falha
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "GET", "/v1/audit", token=self.operador,
            params={**params, "agent": "outro", "cursor": p1["next_cursor"]},
        ), "REQUISICAO_INVALIDA", 400)

    def test_limites_e_janela(self) -> None:
        for params in (
            {"from": "2026-01-01T00:00:00Z", "to": "2026-06-01T00:00:00Z"},
            {"limit": "101"},
            {"action": "event.foo"},
            {"cursor": "abc"},
        ):
            self.servidor.limiter.reset()
            self.assert_erro(self.req(
                "GET", "/v1/audit", token=self.operador, params=params
            ), "JANELA_EXCEDIDA" if "from" in params else "REQUISICAO_INVALIDA",
                400 if "from" in params else 400)


if __name__ == "__main__":
    unittest.main()
