"""Testes do cliente CalDAV contra um servidor HTTP falso local (sem rede real)."""

from __future__ import annotations

import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from agenda.caldav import (
    APPLE_INDISPONIVEL,
    ConfirmacaoPendente,
    CREDENCIAL_APPLE_INVALIDA,
    AppleIndisponivel,
    ConfirmacaoPendente,
    CredencialAppleInvalida,
    delete_recurso,
    descobrir_shard,
    multiget,
    propfind_calendarios,
    propfind_recursos,
    put_recurso,
)
from agenda.config import Settings
from agenda.storage.db import connect, init_db

CALENDARIOS_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"
               xmlns:cs="http://calendarserver.org/ns/">
  <d:response>
    <d:href>/calendarios/</d:href>
    <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat>
  </d:response>
  <d:response>
    <d:href>/calendarios/pessoal/</d:href>
    <d:propstat><d:prop>
      <d:displayname>Pessoal</d:displayname>
      <d:resourcetype><d:collection/><c:calendar/></d:resourcetype>
      <c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>
      <d:current-user-privilege-set><d:privilege><d:write/></d:privilege></d:current-user-privilege-set>
      <cs:calendar-color>#1E90FFFF</cs:calendar-color>
    </d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
  </d:response>
  <d:response>
    <d:href>/calendarios/lembretes/</d:href>
    <d:propstat><d:prop>
      <d:displayname>Lembretes</d:displayname>
      <d:resourcetype><d:collection/><c:calendar/></d:resourcetype>
      <c:supported-calendar-component-set><c:comp name="VTODO"/></c:supported-calendar-component-set>
      <d:current-user-privilege-set><d:privilege><d:write/></d:privilege></d:current-user-privilege-set>
    </d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
  </d:response>
  <d:response>
    <d:href>/calendarios/feriados/</d:href>
    <d:propstat><d:prop>
      <d:displayname>Feriados</d:displayname>
      <d:resourcetype><d:collection/><c:calendar/></d:resourcetype>
      <c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>
      <d:current-user-privilege-set><d:privilege><d:read/></d:privilege></d:current-user-privilege-set>
    </d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
  </d:response>
</d:multistatus>"""

RECURSOS_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:">
  <d:response><d:href>/calendarios/pessoal/</d:href>
    <d:propstat><d:prop><d:getetag>"colecao"</d:getetag></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
  <d:response><d:href>/calendarios/pessoal/a.ics</d:href>
    <d:propstat><d:prop><d:getetag>"e1"</d:getetag></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
  <d:response><d:href>/calendarios/pessoal/b.ics</d:href>
    <d:propstat><d:prop><d:getetag>"e2"</d:getetag></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
</d:multistatus>"""

ICS_A = b"""BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//teste//a//PT-BR\r
BEGIN:VEVENT\r
UID:a-1\r
DTSTART:20260310T120000Z\r
SUMMARY:Evento A\r
END:VEVENT\r
END:VCALENDAR\r
"""

MULTIGET_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:response><d:href>/calendarios/pessoal/a.ics</d:href>
    <d:propstat><d:prop><d:getetag>"e1"</d:getetag>
      <c:calendar-data>""" + ICS_A + b"""</c:calendar-data></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
</d:multistatus>"""

PRINCIPAL_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:"><d:response><d:href>/principal/</d:href>
<d:propstat><d:prop><d:current-user-principal><d:href>/principal/</d:href>
</d:current-user-principal></d:prop></d:propstat></d:response></d:multistatus>"""

HOME_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:response><d:href>/principal/</d:href><d:propstat><d:prop>
<c:calendar-home-set><d:href>/calendarios/</d:href></c:calendar-home-set>
</d:prop></d:propstat></d:response></d:multistatus>"""

SEGREDO_APPLE = b"CORPO-CRU-DA-APPLE-NAO-PODE-VAZAR"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # silêncio no pytest
        pass

    @property
    def estado(self) -> dict:
        return self.server.estado  # type: ignore[attr-defined]

    def _corpo(self) -> bytes:
        tamanho = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(tamanho) if tamanho else b""

    def _responder(self, status: int, corpo: bytes = b"", cabecalhos: dict | None = None) -> None:
        self.send_response(status)
        for nome, valor in (cabecalhos or {}).items():
            self.send_header(nome, valor)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        if self.command != "HEAD" and corpo:
            self.wfile.write(corpo)

    def _redirect(self, destino: str) -> None:
        self._responder(301, b"", {"Location": destino})

    def _registrar(self, corpo: bytes) -> None:
        self.estado["pedidos"].append(
            {
                "metodo": self.command,
                "caminho": self.path,
                "headers": dict(self.headers),
                "corpo": corpo,
            }
        )

    # --- verbos ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        self._registrar(b"")
        if self.estado["redirect_fora"]:
            self._redirect("https://evil.tld/roubo")
            return
        if self.estado.get("well_known_401"):
            self._responder(401, SEGREDO_APPLE)
            return
        if self.path == "/.well-known/caldav":
            if self.estado.get("well_known_400"):
                self._responder(400, b"")
                return
            if self.estado.get("well_known_para_dorme"):
                self._redirect("/dorme")
            else:
                self._redirect("/principal/")
            return
        if self.path == "/principal/":
            self._responder(200, PRINCIPAL_XML)
            return
        if self.path == "/dorme":
            time.sleep(0.6)
            self._responder(200, b"acordou")
            return
        if self.estado.get("well_known_401"):
            self._responder(401, SEGREDO_APPLE)
            return
        self._responder(404, b"nao existe")

    def do_PROPFIND(self) -> None:  # noqa: N802
        corpo = self._corpo()
        self._registrar(corpo)
        if b"current-user-principal" in corpo:
            self._responder(207, PRINCIPAL_XML)
            return
        if b"calendar-home-set" in corpo:
            self._responder(207, HOME_XML)
            return
        if self.path.rstrip("/") == "/calendarios":
            self._responder(207, CALENDARIOS_XML)
            return
        if self.path.startswith("/calendarios/"):
            self._responder(207, RECURSOS_XML)
            return
        self._responder(404, b"nao existe")

    def do_REPORT(self) -> None:  # noqa: N802
        corpo = self._corpo()
        self._registrar(corpo)
        if self.estado.get("forcar_400_report"):
            self._responder(400, SEGREDO_APPLE)
            return
        if b"time-range" in corpo:
            # A Apple recusa com 400; o cliente nunca deve enviar isso.
            self._responder(400, SEGREDO_APPLE)
            return
        self._responder(207, MULTIGET_XML)

    def do_PUT(self) -> None:  # noqa: N802
        corpo = self._corpo()
        self._registrar(corpo)
        if self.path.endswith("/erro.ics"):
            self._responder(500, SEGREDO_APPLE)
            return
        self._responder(201, b"", {"ETag": '"etag-novo"'})

    def do_DELETE(self) -> None:  # noqa: N802
        self._registrar(b"")
        if self.path.endswith("/erro.ics"):
            self._responder(500, SEGREDO_APPLE)
            return
        if self.path.endswith("/sumiu.ics"):
            self._responder(404, SEGREDO_APPLE)
            return
        self._responder(204)


class CalDAVTestCase(unittest.TestCase):
    """Servidor falso + banco migrado; nada de rede real."""

    def setUp(self) -> None:
        self.estado = {"pedidos": [], "redirect_fora": False}
        self.servidor = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.servidor.estado = self.estado  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.servidor.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._encerrar)

        self.tmp = TemporaryDirectory(prefix="agenda-caldav-")
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "agenda.db"
        self.conn = connect(self.db_path)
        init_db(self.conn)
        self.addCleanup(self.conn.close)

        self.base = f"http://127.0.0.1:{self.servidor.server_address[1]}"
        self.settings = Settings(
            env="dev",
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            logs_dir=Path(self.tmp.name) / "logs",
            apple_username="teste@exemplo.com",
            apple_app_password="senha-falsa-de-teste",
            fuso_padrao="America/Sao_Paulo",
            janela_max_dias=90,
            allow_delete=False,
            log_level="INFO",
        )
        pausa = mock.patch("agenda.caldav._pausa", lambda _s: None)
        pausa.start()
        self.addCleanup(pausa.stop)

    def _encerrar(self) -> None:
        self.servidor.shutdown()
        self.servidor.server_close()
        self.thread.join(timeout=5)

    def pedidos(self, metodo: str | None = None) -> list[dict]:
        return [
            p
            for p in self.estado["pedidos"]
            if metodo is None or p["metodo"] == metodo
        ]

    # --- descoberta e cache ---------------------------------------------
    def test_descobrir_shard_grava_cache(self) -> None:
        host = descobrir_shard(self.settings, self.conn, base=self.base)
        self.assertEqual(host, "127.0.0.1")
        linha = self.conn.execute("SELECT host, descoberto_em FROM shard_cache WHERE id = 1").fetchone()
        self.assertEqual(linha[0], "127.0.0.1")
        self.assertRegex(linha[1], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_cache_evita_segunda_descoberta(self) -> None:
        descobrir_shard(self.settings, self.conn, base=self.base)
        descobrir_shard(self.settings, self.conn, base=self.base)
        propfind_recursos(
            self.settings, self.conn, "/calendarios/pessoal/", base=self.base
        )
        descobertas = [p for p in self.pedidos("GET") if p["caminho"].endswith("/.well-known/caldav")]
        self.assertEqual(len(descobertas), 1)

    def test_cache_expirado_descobre_de_novo(self) -> None:
        descobrir_shard(self.settings, self.conn, base=self.base)
        self.conn.execute(
            "UPDATE shard_cache SET descoberto_em = '2020-01-01T00:00:00Z' WHERE id = 1"
        )
        descobrir_shard(self.settings, self.conn, base=self.base)
        descobertas = [p for p in self.pedidos("GET") if p["caminho"].endswith("/.well-known/caldav")]
        self.assertEqual(len(descobertas), 2)

    def test_well_known_400_usa_propfind_do_principal(self) -> None:
        # A Apple real responde 400 em /.well-known/caldav; o shard vem do
        # calendar-home-set do PROPFIND autenticado.
        self.estado["well_known_400"] = True
        host = descobrir_shard(self.settings, self.conn, base=self.base)
        self.assertEqual(host, "127.0.0.1")
        linhas = self.conn.execute("SELECT host FROM shard_cache WHERE id = 1").fetchone()
        self.assertEqual(linhas[0], "127.0.0.1")
        propfinds = [p for p in self.pedidos("PROPFIND")]
        self.assertEqual(len(propfinds), 2)
        self.assertIn(b"current-user-principal", propfinds[0]["corpo"])
        self.assertIn(b"calendar-home-set", propfinds[1]["corpo"])
        self.assertEqual(len(self.pedidos("GET")), 1)

    # --- leitura --------------------------------------------------------
    def test_propfind_calendarios(self) -> None:
        itens = propfind_calendarios(self.settings, self.conn, base=self.base)
        por_nome = {item.nome: item for item in itens}
        self.assertEqual(set(por_nome), {"Pessoal", "Lembretes", "Feriados"})
        self.assertEqual(por_nome["Pessoal"].tipo, "calendar")
        self.assertEqual(por_nome["Pessoal"].cor, "#1E90FF")  # #RRGGBBAA vira #RRGGBB
        self.assertFalse(por_nome["Pessoal"].read_only)
        self.assertEqual(por_nome["Lembretes"].tipo, "reminders")
        self.assertTrue(por_nome["Feriados"].read_only)
        self.assertEqual(por_nome["Pessoal"].href, "/calendarios/pessoal/")
        # href é caminho, nunca URL com host
        for item in itens:
            self.assertTrue(item.href.startswith("/"))
            self.assertNotIn("://", item.href)

    def test_propfind_recursos_com_etag(self) -> None:
        itens = propfind_recursos(
            self.settings, self.conn, "/calendarios/pessoal/", base=self.base
        )
        self.assertEqual(
            [(i.href, i.etag) for i in itens],
            [("/calendarios/pessoal/a.ics", '"e1"'), ("/calendarios/pessoal/b.ics", '"e2"')],
        )
        propfind = self.pedidos("PROPFIND")[-1]
        self.assertEqual(propfind["headers"].get("Depth"), "1")
        self.assertIn("getetag", propfind["corpo"].decode())

    def test_multiget_sem_time_range(self) -> None:
        itens = multiget(
            self.settings,
            self.conn,
            "/calendarios/pessoal/",
            ["/calendarios/pessoal/a.ics"],
            base=self.base,
        )
        self.assertEqual(len(itens), 1)
        self.assertEqual(itens[0].href, "/calendarios/pessoal/a.ics")
        self.assertEqual(itens[0].etag, '"e1"')
        self.assertIn(b"UID:a-1", itens[0].raw)
        for pedido in self.pedidos():
            self.assertNotIn(b"time-range", pedido["corpo"])

    def test_multiget_vazio_nao_chama_a_apple(self) -> None:
        self.assertEqual(
            multiget(self.settings, self.conn, "/calendarios/pessoal/", [], base=self.base), []
        )
        self.assertEqual(self.pedidos(), [])

    def test_autorizacao_basic_e_enviada(self) -> None:
        descobrir_shard(self.settings, self.conn, base=self.base)
        cabecalho = self.pedidos("GET")[0]["headers"].get("Authorization", "")
        self.assertTrue(cabecalho.startswith("Basic "))
        self.assertNotIn("senha-falsa-de-teste", cabecalho)

    # --- erros ----------------------------------------------------------
    def test_401_vira_credencial_invalida_sem_ecoo(self) -> None:
        self.estado["well_known_401"] = True
        with self.assertRaises(CredencialAppleInvalida) as erro:
            descobrir_shard(self.settings, self.conn, base=self.base)
        self.assertEqual(erro.exception.status, 503)
        self.assertEqual(erro.exception.code, CREDENCIAL_APPLE_INVALIDA)
        self.assertNotIn("CORPO-CRU", str(erro.exception))
        self.assertNotIn("CORPO-CRU", repr(erro.exception))

    def test_400_time_range_vira_apple_indisponivel(self) -> None:
        # Prova o mapeamento do 400 e, de quebra, que o cliente não envia time-range.
        self.estado["forcar_400_report"] = True
        with self.assertRaises(AppleIndisponivel) as erro:
            multiget(
                self.settings,
                self.conn,
                "/calendarios/pessoal/",
                ["/calendarios/pessoal/a.ics"],
                base=self.base,
            )
        self.assertEqual(erro.exception.status, 503)
        self.assertEqual(erro.exception.code, APPLE_INDISPONIVEL)
        self.assertNotIn("CORPO-CRU", str(erro.exception))

    def test_timeout_vira_apple_indisponivel(self) -> None:
        self.estado["well_known_para_dorme"] = True
        inicio = time.monotonic()
        with self.assertRaises(AppleIndisponivel) as erro:
            descobrir_shard(
                self.settings, self.conn, base=self.base, timeouts=(0.2, 0.2)
            )
        self.assertEqual(erro.exception.code, APPLE_INDISPONIVEL)
        self.assertLess(time.monotonic() - inicio, 5)

    def test_redirect_para_fora_do_dominio_e_recusado(self) -> None:
        self.estado["redirect_fora"] = True
        with self.assertRaises(AppleIndisponivel) as erro:
            descobrir_shard(self.settings, self.conn, base=self.base)
        self.assertEqual(erro.exception.status, 503)
        self.assertEqual(len(self.pedidos("GET")), 1)

    # --- escrita --------------------------------------------------------
    def test_put_devolve_etag_sem_retry(self) -> None:
        etag = put_recurso(
            self.settings,
            self.conn,
            "/calendarios/pessoal/novo.ics",
            ICS_A,
            base=self.base,
        )
        self.assertEqual(etag, '"etag-novo"')
        self.assertEqual(len(self.pedidos("PUT")), 1)

    def test_put_com_500_nao_repete(self) -> None:
        with self.assertRaises(ConfirmacaoPendente):
            put_recurso(
                self.settings,
                self.conn,
                "/calendarios/pessoal/erro.ics",
                ICS_A,
                base=self.base,
            )
        self.assertEqual(len(self.pedidos("PUT")), 1)

    def test_delete_ok_e_404(self) -> None:
        self.assertTrue(
            delete_recurso(
                self.settings, self.conn, "/calendarios/pessoal/x.ics", base=self.base
            )
        )
        self.assertFalse(
            delete_recurso(
                self.settings, self.conn, "/calendarios/pessoal/sumiu.ics", base=self.base
            )
        )

    def test_delete_com_500_nao_repete(self) -> None:
        with self.assertRaises(ConfirmacaoPendente):
            delete_recurso(
                self.settings, self.conn, "/calendarios/pessoal/erro.ics", base=self.base
            )
        self.assertEqual(len(self.pedidos("DELETE")), 1)

    # --- ambiente -------------------------------------------------------
    def test_proxy_de_ambiente_e_ignorado(self) -> None:
        ambiente = {
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "http_proxy": "http://127.0.0.1:1",
            "https_proxy": "http://127.0.0.1:1",
        }
        with mock.patch.dict("os.environ", ambiente):
            itens = propfind_recursos(
                self.settings, self.conn, "/calendarios/pessoal/", base=self.base
            )
        self.assertEqual(len(itens), 2)


if __name__ == "__main__":
    unittest.main()
