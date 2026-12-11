"""Base de testes da API agenda (contrato: docs/06-interfaces.md §9).

`AgendaTestCase` cria um banco SQLite migrado num arquivo temporário, settings
reais, token com escopo granular e um cliente HTTP contra o servidor real em
porta efêmera.

O banco fica em arquivo, não em `:memory:`, porque `GET /v1/health` abre o
`db_path` numa conexão separada e somente leitura: um banco em memória por
conexão apareceria vazio e o health responderia 503.

Se `agenda.server` ainda não existir, o cliente aponta para um stub HTTP
declarado que responde 503 `STUB_SEM_SERVIDOR`. O teste nunca finge sucesso, e
`tests/test_base.py` falha se a base cair no stub.
"""

from __future__ import annotations

import http.client
import json as _json
import tempfile
import threading
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

CODIGO_STUB = "STUB_SEM_SERVIDOR"


@dataclass(frozen=True)
class Response:
    """Resposta HTTP já lida; `json` devolve o envelope parseado."""

    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    @property
    def json(self) -> Any:
        if not self.body:
            return None
        return _json.loads(self.text)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def __repr__(self) -> str:
        return f"<Response {self.status} {self.text[:160]!r}>"


class ClienteHTTP:
    """Cliente mínimo: fala com o servidor real em porta efêmera."""

    def __init__(self, base_url: str, token: str | None = None,
                 timeout: float = 5.0) -> None:
        host_port = base_url.split("://", 1)[-1]
        host, _, porta = host_port.partition(":")
        self.host = host
        self.port = int(porta or "80")
        self.token = token
        self.timeout = timeout
        self.ultimo_pedido: dict[str, Any] | None = None

    def get(self, path: str, **kw: Any) -> Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, json: dict | None = None, **kw: Any) -> Response:
        return self.request("POST", path, json=json, **kw)

    def request(self, method: str, path: str, *, json: dict | None = None,
                params: dict[str, Any] | None = None,
                headers: dict[str, str] | None = None) -> Response:
        if not path.startswith("/"):
            path = "/" + path
        if params:
            pares: list[tuple[str, str]] = []
            for chave, valor in params.items():
                if valor is None:
                    continue
                valores = valor if isinstance(valor, (list, tuple)) else [valor]
                pares.extend((chave, str(v)) for v in valores)
            if pares:
                path = f"{path}?{urlencode(pares)}"

        corpo = b"" if json is None else _json.dumps(json).encode("utf-8")
        cabecalhos = {
            "Accept": "application/json",
            "X-API-Version": "1",
            "X-Request-Id": f"req_qa_{uuid.uuid4().hex[:12]}",
            "Connection": "close",
        }
        if self.token:
            cabecalhos["Authorization"] = f"Bearer {self.token}"
        if json is not None:
            cabecalhos["Content-Type"] = "application/json"
        if headers:
            cabecalhos.update(headers)
        self.ultimo_pedido = {
            "method": method, "path": path, "headers": dict(cabecalhos), "json": json,
        }

        conexao = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conexao.request(method, path, body=corpo or None, headers=cabecalhos)
            resposta = conexao.getresponse()
            dados = resposta.read()
            return Response(
                status=resposta.status,
                headers={k.lower(): v for k, v in resposta.getheaders()},
                body=dados,
            )
        finally:
            conexao.close()


def _settings_de_teste(db_path: Path, logs_dir: Path) -> Any:
    """Settings reais; assinatura errada quebra aqui, sem fallback silencioso."""
    from agenda.config import Settings

    return Settings(
        env="dev",
        host="127.0.0.1",
        port=0,
        db_path=db_path,
        logs_dir=logs_dir,
        apple_username="qa-teste",
        apple_app_password="senha-de-teste-sem-valor",
        fuso_padrao="America/Sao_Paulo",
        janela_max_dias=90,
        allow_delete=False,
        log_level="WARNING",
    )


def _novo_servidor_stub() -> Any:
    """Stub declarado: 503 + código explícito, nunca resposta de sucesso falsa."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _StubHandler(BaseHTTPRequestHandler):
        def _responder(self) -> None:
            corpo = _json.dumps({
                "ok": False,
                "error": {
                    "code": CODIGO_STUB,
                    "message": (
                        "agenda.server ainda não existe nesta worktree; "
                        "esta requisição não exercitou a API real."
                    ),
                    "details": {"path": self.path},
                },
                "request_id": f"req_stub_{uuid.uuid4().hex[:12]}",
            }).encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(corpo)

        do_GET = _responder
        do_POST = _responder
        do_PATCH = _responder
        do_DELETE = _responder

        def log_message(self, *args: Any) -> None:  # silêncio no pytest
            pass

    return ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)


class AgendaTestCase(unittest.TestCase):
    """Base para testes de integração: banco migrado, settings, cliente HTTP."""

    stub: bool = False

    def setUp(self) -> None:
        try:
            from agenda.storage import db as agenda_db
        except ImportError as exc:  # módulo ainda não existe nesta worktree
            raise unittest.SkipTest(
                "agenda.storage.db ainda não existe nesta worktree"
            ) from exc

        self.tmp = tempfile.TemporaryDirectory(prefix="agenda-qa-")
        self.addCleanup(self.tmp.cleanup)
        raiz = Path(self.tmp.name)
        self.db_path = raiz / "data" / "agenda.db"
        self.settings = _settings_de_teste(self.db_path, raiz / "logs")

        self.conn = agenda_db.connect(self.db_path)
        self.addCleanup(self.conn.close)
        self.schema_version = agenda_db.init_db(self.conn)

        self.token, self.token_id, self.escopos = self._emitir_token()
        self._servidor = None
        self._thread: threading.Thread | None = None
        self.base_url = self._subir_servidor()
        self.addCleanup(self._derrubar_servidor)

    def tearDown(self) -> None:
        # Recursos são liberados por addCleanup, na ordem inversa do registro.
        pass

    def cliente(self, token: str | None = None) -> ClienteHTTP:
        """Cliente autenticado; `token=""` testa requisição sem credencial."""
        return ClienteHTTP(self.base_url, token=self.token if token is None else token)

    # -- apoio -----------------------------------------------------------

    def assert_ok(self, resposta: Response) -> Any:
        """Exige 2xx e envelope `ok: true`; devolve o `data`."""
        self.assertTrue(
            resposta.ok,
            f"esperava 2xx, veio {resposta.status}: {resposta.text}",
        )
        corpo = resposta.json
        self.assertIsInstance(corpo, dict, f"corpo não é JSON de objeto: {resposta.text}")
        self.assertTrue(corpo.get("ok"), f"envelope de erro: {resposta.text}")
        self.assertIn("request_id", corpo)
        return corpo.get("data")

    def assert_erro(self, resposta: Response, codigo: str, status: int | None = None) -> dict:
        """Exige envelope de erro com o código esperado."""
        if status is not None:
            self.assertEqual(resposta.status, status, resposta.text)
        corpo = resposta.json
        self.assertIsInstance(corpo, dict, f"corpo não é JSON de objeto: {resposta.text}")
        self.assertFalse(corpo.get("ok"), f"esperava erro, veio: {resposta.text}")
        erro = corpo.get("error") or {}
        self.assertEqual(erro.get("code"), codigo, resposta.text)
        self.assertIn("request_id", corpo)
        return erro

    # -- interno ---------------------------------------------------------

    def _emitir_token(self) -> tuple[str, str, tuple[str, ...]]:
        """Token real, com escopo granular; sem fallback para token fake."""
        from agenda import tokens

        emitido = tokens.emitir(self.conn, "qa", tokens.preset_escrita(["pessoal"]))
        return emitido.token, emitido.token_id, emitido.escopos

    def _subir_servidor(self) -> str:
        try:
            from agenda.server import build_router, create_server
        except ImportError:
            self.stub = True
            self._servidor = _novo_servidor_stub()
            self._thread = threading.Thread(
                target=self._servidor.serve_forever,
                daemon=True,
                name="agenda-qa-stub",
            )
            self._thread.start()
            host, porta = self._servidor.server_address[:2]
            return f"http://{host}:{porta}"

        roteador = build_router(self.settings)
        self._servidor = create_server(self.settings, roteador)
        self._thread = threading.Thread(
            target=self._servidor.serve_forever,
            daemon=True,
            name="agenda-qa-http",
        )
        self._thread.start()
        host, porta = self._servidor.server_address[:2]
        return f"http://{host}:{porta}"

    def _derrubar_servidor(self) -> None:
        if self._servidor is None:
            return
        self._servidor.shutdown()
        self._servidor.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._servidor = None
        self._thread = None
