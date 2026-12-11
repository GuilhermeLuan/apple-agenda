"""Testes do servidor: envelope, roteamento, Host, Origin, limite e erro interno."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from agenda.config import Settings
from agenda.errors import ERRO_INTERNO, METODO_NAO_PERMITIDO, ORIGEM_PROIBIDA, ROTA_NAO_ENCONTRADA
from agenda.router import Router
from agenda.server import MAX_CORPO, build_router, create_server


def settings_de_teste(**troca: object) -> Settings:
    base: dict[str, object] = {
        "env": "dev",
        "host": "127.0.0.1",
        "port": 0,
        "db_path": Path(tempfile.mkdtemp(prefix="agenda-teste-")) / "agenda.db",
        "logs_dir": Path(tempfile.mkdtemp(prefix="agenda-log-")),
        "apple_username": "teste@exemplo.com",
        "apple_app_password": "senha-falsa-de-teste",
        "fuso_padrao": "America/Sao_Paulo",
        "janela_max_dias": 90,
        "allow_delete": False,
        "log_level": "INFO",
    }
    base.update(troca)
    return Settings(**base)  # type: ignore[arg-type]


def handler_que_explode(_ctx, _params):
    raise RuntimeError("falha proposital com detalhe interno")


class ServidorTestCase(unittest.TestCase):
    """Sobe um ThreadingHTTPServer real em porta efêmera."""

    rotas_extra: tuple[tuple[str, str, object], ...] = ()

    def setUp(self) -> None:
        self.settings = settings_de_teste()
        self.router = build_router(self.settings)
        for metodo, padrao, handler in self.rotas_extra:
            self.router.add(metodo, padrao, handler, scopes=("read",))  # type: ignore[arg-type]
        self.servidor = create_server(self.settings, self.router)
        self.porta = self.servidor.server_address[1]
        self.thread = threading.Thread(target=self.servidor.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._encerrar)

    def _encerrar(self) -> None:
        self.servidor.shutdown()
        self.servidor.server_close()
        self.thread.join(timeout=5)

    def pedir(
        self,
        metodo: str,
        caminho: str,
        *,
        corpo: bytes | None = None,
        cabecalhos: dict[str, str] | None = None,
    ) -> tuple[int, dict, dict]:
        conexao = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=10)
        try:
            conexao.request(metodo, caminho, body=corpo, headers=cabecalhos or {})
            resposta = conexao.getresponse()
            bruto = resposta.read()
            cabecalhos_resposta = {k.lower(): v for k, v in resposta.getheaders()}
            return resposta.status, json.loads(bruto or b"{}"), cabecalhos_resposta
        finally:
            conexao.close()


class HealthTeste(ServidorTestCase):
    def test_health_200_com_envelope_e_campos(self) -> None:
        status, corpo, cabecalhos = self.pedir("GET", "/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(corpo["ok"])
        self.assertTrue(corpo["request_id"].startswith("req_"))
        dados = corpo["data"]
        self.assertEqual(dados["status"], "ok")
        self.assertEqual(dados["checks"]["database"]["status"], "ok")
        self.assertEqual(dados["checks"]["apple_credential"]["status"], "unknown")
        self.assertEqual(dados["checks"]["caldav"]["status"], "unknown")
        self.assertIn("server_time", dados)
        self.assertIn("version", dados)
        self.assertEqual(cabecalhos["content-type"], "application/json; charset=utf-8")
        self.assertEqual(cabecalhos["x-content-type-options"], "nosniff")
        self.assertEqual(cabecalhos["cache-control"], "no-store")
        self.assertNotIn("access-control-allow-origin", cabecalhos)
        self.assertNotRegex(cabecalhos.get("server", ""), r"\d")

    def test_x_request_id_do_cliente_e_preservado(self) -> None:
        status, corpo, cabecalhos = self.pedir(
            "GET", "/v1/health", cabecalhos={"X-Request-Id": "req_CLIENTE123"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(corpo["request_id"], "req_CLIENTE123")
        self.assertEqual(cabecalhos["x-request-id"], "req_CLIENTE123")


class RoteamentoTeste(ServidorTestCase):
    rotas_extra = (("GET", "/v1/eventos/{id}", lambda ctx, p: (200, {"id": p["id"]})),)

    def test_rota_inexistente_404(self) -> None:
        status, corpo, _ = self.pedir("GET", "/v1/nao-existe")
        self.assertEqual(status, 404)
        self.assertFalse(corpo["ok"])
        self.assertEqual(corpo["error"]["code"], ROTA_NAO_ENCONTRADA)
        self.assertIn("request_id", corpo)

    def test_metodo_errado_405(self) -> None:
        status, corpo, _ = self.pedir("POST", "/v1/health")
        self.assertEqual(status, 405)
        self.assertEqual(corpo["error"]["code"], METODO_NAO_PERMITIDO)

    def test_parametro_de_caminho_e_decodificado(self) -> None:
        status, corpo, _ = self.pedir("GET", "/v1/eventos/evt_1%2F2")
        self.assertEqual(status, 200)
        self.assertEqual(corpo["data"]["id"], "evt_1/2")

    def test_caminho_com_parent_404(self) -> None:
        status, corpo, _ = self.pedir("GET", "/v1/../etc/passwd")
        self.assertEqual(status, 404)
        self.assertEqual(corpo["error"]["code"], ROTA_NAO_ENCONTRADA)


class GuardaTeste(ServidorTestCase):
    def test_host_errado_421(self) -> None:
        status, corpo, _ = self.pedir(
            "GET", "/v1/health", cabecalhos={"Host": "evil.tld"}
        )
        self.assertEqual(status, 421)
        self.assertFalse(corpo["ok"])
        self.assertIn("code", corpo["error"])

    def test_host_localhost_421_ou_200_conforme_porta(self) -> None:
        status, _, _ = self.pedir(
            "GET", "/v1/health", cabecalhos={"Host": f"localhost:{self.porta}"}
        )
        self.assertEqual(status, 200)

    def test_origin_403(self) -> None:
        status, corpo, _ = self.pedir(
            "GET",
            "/v1/health",
            cabecalhos={"Origin": "http://site-malicioso.tld"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(corpo["error"]["code"], ORIGEM_PROIBIDA)

    def test_options_405(self) -> None:
        status, _, _ = self.pedir("OPTIONS", "/v1/health")
        self.assertEqual(status, 405)

    def test_corpo_acima_do_limite_413(self) -> None:
        status, corpo, _ = self.pedir(
            "POST",
            "/v1/health",
            corpo=b"x" * (MAX_CORPO + 1),
            cabecalhos={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 413)
        self.assertEqual(corpo["error"]["code"], "PAYLOAD_EXCEDIDO")

    def test_transfer_encoding_400(self) -> None:
        status, corpo, _ = self.pedir(
            "POST",
            "/v1/health",
            corpo=b"{}",
            cabecalhos={"Transfer-Encoding": "chunked"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(corpo["error"]["code"], "REQUISICAO_INVALIDA")


class ErroInternoTeste(ServidorTestCase):
    rotas_extra = (("GET", "/v1/explode", handler_que_explode),)

    def test_500_sem_vazar_traceback(self) -> None:
        status, corpo, _ = self.pedir("GET", "/v1/explode")
        self.assertEqual(status, 500)
        self.assertFalse(corpo["ok"])
        self.assertEqual(corpo["error"]["code"], ERRO_INTERNO)
        texto = json.dumps(corpo)
        self.assertNotIn("Traceback", texto)
        self.assertNotIn("RuntimeError", texto)
        self.assertNotIn("agenda/server.py", texto)


class RouterTeste(unittest.TestCase):
    def test_rota_sem_escopo_fora_da_allowlist_falha_no_boot(self) -> None:
        router = Router()
        with self.assertRaises(ValueError):
            router.add("GET", "/v1/qualquer", lambda ctx, p: (200, {}))

    def test_health_pode_ser_registrada_sem_escopo(self) -> None:
        router = Router()
        router.add("GET", "/v1/health", lambda ctx, p: (200, {}))
        rota, params = router.match("GET", "/v1/health")
        self.assertEqual(rota.pattern, "/v1/health")
        self.assertEqual(params, {})

    def test_padrao_invalido_falha(self) -> None:
        router = Router()
        with self.assertRaises(ValueError):
            router.add("GET", "/v1/x/{a-b}", lambda ctx, p: (200, {}), scopes=("read",))


if __name__ == "__main__":
    unittest.main()
