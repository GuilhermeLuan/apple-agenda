"""Testes do servidor: envelope, roteamento, Host, Origin, limite e erro interno."""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agenda.config import Settings
from agenda.errors import (
    BANCO_INDISPONIVEL,
    ERRO_INTERNO,
    METODO_NAO_PERMITIDO,
    ORIGEM_PROIBIDA,
    ROTA_NAO_ENCONTRADA,
)
from agenda.router import Router
from agenda.server import MAX_CORPO, build_router, create_server
from agenda.storage.db import connect, init_db

RAIZ = Path(__file__).resolve().parents[1]


def _tmp_dir() -> Path:
    """Pasta temporária própria, criada uma vez por processo de teste."""
    import tempfile

    global _TMP
    try:
        return _TMP
    except NameError:
        pass
    _TMP = Path(tempfile.mkdtemp(prefix="agenda-server-"))
    return _TMP


def settings_de_teste(
    db_path: Path | None = None,
    logs_dir: Path | None = None,
    **troca: object,
) -> Settings:
    base: dict[str, object] = {
        "env": "dev",
        "host": "127.0.0.1",
        "port": 0,
        # sem default para pasta do repositório: um teste que esquecesse o
        # argumento migraria o banco de verdade
        "db_path": db_path or _tmp_dir() / "agenda.db",
        "logs_dir": logs_dir or _tmp_dir() / "logs",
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
        self.tmp = tempfile.TemporaryDirectory(prefix="agenda-teste-")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.settings = settings_de_teste(base / "data" / "agenda.db", base / "logs")
        self._migrar_banco()
        self.token = self._emitir_token()
        self.router = build_router(self.settings)
        for metodo, padrao, handler in self.rotas_extra:
            self.router.add(metodo, padrao, handler, scopes=("events:*:read",))  # type: ignore[arg-type]
        self.servidor = create_server(self.settings, self.router)
        self.porta = self.servidor.server_address[1]
        self.thread = threading.Thread(target=self.servidor.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._encerrar)

    def _migrar_banco(self) -> None:
        conexao = connect(self.settings.db_path)
        try:
            init_db(conexao)
        finally:
            conexao.close()

    def _emitir_token(self) -> str:
        from agenda import tokens

        conexao = connect(self.settings.db_path)
        try:
            return tokens.emitir(
                conexao,
                "teste",
                (
                    "events:pessoal:read",
                    "events:pessoal:create",
                    "events:pessoal:update",
                    "reminders:lembretes:read",
                    "reminders:lembretes:create",
                    "reminders:lembretes:update",
                ),
            ).token
        finally:
            conexao.close()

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
        cabecalhos = dict(cabecalhos or {})
        if self.token and not any(k.lower() == "authorization" for k in cabecalhos):
            cabecalhos["Authorization"] = f"Bearer {self.token}"
        conexao = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=10)
        try:
            conexao.request(metodo, caminho, body=corpo, headers=cabecalhos)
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

    def test_x_request_id_do_cliente_e_ignorado(self) -> None:
        status, corpo, cabecalhos = self.pedir(
            "GET", "/v1/health", cabecalhos={"X-Request-Id": "req_CLIENTE123"}
        )
        self.assertEqual(status, 200)
        self.assertNotEqual(corpo["request_id"], "req_CLIENTE123")
        self.assertTrue(corpo["request_id"].startswith("req_"))
        self.assertEqual(cabecalhos["x-request-id"], corpo["request_id"])


class HealthSemBancoTeste(ServidorTestCase):
    """Banco ausente ou vazio não pode passar no health (04 §4.1: 503)."""

    def setUp(self) -> None:
        super().setUp()
        Path(self.settings.db_path).unlink(missing_ok=True)

    def test_banco_ausente_503(self) -> None:
        status, corpo, _ = self.pedir("GET", "/v1/health")
        self.assertEqual(status, 503)
        self.assertFalse(corpo["ok"])
        self.assertEqual(corpo["error"]["code"], BANCO_INDISPONIVEL)
        self.assertNotIn("Traceback", corpo["error"]["message"])


class HealthBancoVazioTeste(ServidorTestCase):
    def setUp(self) -> None:
        super().setUp()
        caminho = Path(self.settings.db_path)
        caminho.unlink(missing_ok=True)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_bytes(b"")  # sqlite3 conectaria e SELECT 1 passaria

    def test_banco_sem_esquema_503(self) -> None:
        status, corpo, _ = self.pedir("GET", "/v1/health")
        self.assertEqual(status, 503)
        self.assertEqual(corpo["error"]["code"], BANCO_INDISPONIVEL)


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


class SerializacaoTeste(ServidorTestCase):
    rotas_extra = (
        (
            "GET",
            "/v1/quebra-json",
            lambda ctx, p: (200, {"quando": __import__("datetime").datetime.now()}),
        ),
    )

    def test_payload_nao_serializavel_vira_500_com_envelope(self) -> None:
        status, corpo, _ = self.pedir("GET", "/v1/quebra-json")
        self.assertEqual(status, 500)
        self.assertFalse(corpo["ok"])
        self.assertEqual(corpo["error"]["code"], ERRO_INTERNO)


class BootTeste(unittest.TestCase):
    """Sobe `python3 -m agenda` de verdade: migra, aceita requisição e sai no SIGTERM."""

    def test_boot_cria_esquema(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="agenda-boot-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        db_path = base / "data" / "agenda.db"
        logs_dir = base / "logs"

        with socket.socket() as sonda:
            sonda.bind(("127.0.0.1", 0))
            porta = sonda.getsockname()[1]

        ambiente = {
            chave: valor
            for chave, valor in os.environ.items()
            if not chave.startswith(("AGENDA_", "APPLE_"))
        }
        ambiente.update(
            {
                "APPLE_ID": "boot@exemplo.com",
                "APPLE_APP_PASSWORD": "senha-falsa-de-teste",
                # Config recusa porta 0; a efêmera é escolhida e liberada aqui.
                "AGENDA_PORT": str(porta),
                "AGENDA_DB_PATH": str(db_path),
                "AGENDA_LOGS_DIR": str(logs_dir),
                "PYTHONPATH": str(RAIZ),
                "PYTHONUNBUFFERED": "1",
            }
        )
        processo = subprocess.Popen(
            [sys.executable, "-m", "agenda"],
            cwd=base,
            env=ambiente,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(self._matar, processo)

        log = logs_dir / "app.log"
        prazo = time.time() + 30
        texto = ""
        while time.time() < prazo:
            if log.exists():
                texto = log.read_text(encoding="utf-8", errors="replace")
                if "ouvindo em" in texto:
                    break
            if processo.poll() is not None:
                break
            time.sleep(0.05)

        saida = b""
        if processo.poll() is not None and processo.stdout is not None:
            saida = processo.stdout.read() or b""
        self.assertIn("ouvindo em", texto, msg=saida.decode("utf-8", "replace"))

        processo.send_signal(signal.SIGTERM)
        self.assertEqual(processo.wait(timeout=20), 0)

        self.assertTrue(db_path.is_file())
        conexao = sqlite3.connect(db_path)
        try:
            tabelas = {
                linha[0]
                for linha in conexao.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            versao = conexao.execute("SELECT MAX(versao) FROM schema_version").fetchone()[0]
        finally:
            conexao.close()
        self.assertIn("schema_version", tabelas)
        self.assertIn("audit_log", tabelas)
        self.assertIn("tokens", tabelas)
        self.assertIn("idempotency", tabelas)
        self.assertGreaterEqual(versao, 1)

    def _matar(self, processo: subprocess.Popen) -> None:
        if processo.poll() is None:
            processo.kill()
            processo.wait(timeout=10)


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


class PurgaNoBootTeste(unittest.TestCase):
    """A purga de retenção roda no boot, em conexão própria."""

    def test_purga_apaga_auditoria_vencida_no_boot(self):
        from datetime import datetime, timedelta, timezone

        from agenda.server import _purgar_uma_vez
        from agenda.storage import db as storage_db

        with tempfile.TemporaryDirectory(prefix="agenda-purga-") as raiz:
            settings = settings_de_teste(
                Path(raiz) / "agenda.db", Path(raiz) / "logs"
            )
            conn = storage_db.connect(settings.db_path)
            storage_db.init_db(conn)
            velho = (datetime.now(timezone.utc) - timedelta(days=200)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            conn.execute(
                "INSERT INTO audit_log (ts, categoria, acao, resultado) "
                "VALUES (?, 'escrita', 'event.create', 'success')",
                (velho,),
            )
            conn.close()

            _purgar_uma_vez(settings)

            conn = storage_db.connect(settings.db_path)
            try:
                restantes = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
                ctx = conn.execute("SELECT COUNT(*) FROM purge_ctx").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(restantes, 0)
            self.assertEqual(ctx, 0)
