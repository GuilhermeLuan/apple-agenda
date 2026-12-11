"""Teste da própria base de testes.

Sem este arquivo, `AgendaTestCase` pode quebrar no `setUp` e ninguém percebe:
nenhum outro teste herdava dela. Este caso sobe o servidor real, autentica com
o token emitido pela base e chama `GET /v1/health`.
"""

from __future__ import annotations

from tests.base import AgendaTestCase


class TestBase(AgendaTestCase):
    def test_base_sobe_servidor_real_e_health_responde(self) -> None:
        self.assertFalse(
            self.stub,
            "base caiu no stub: agenda.server não subiu nesta worktree",
        )
        self.assertGreaterEqual(self.schema_version, 1)

        resposta = self.cliente().get("/v1/health")
        dados = self.assert_ok(resposta)

        self.assertEqual(dados["status"], "ok")
        self.assertEqual(dados["checks"]["database"]["status"], "ok")
        self.assertEqual(dados["checks"]["apple_credential"]["status"], "unknown")

        self.assertRegex(self.token, r"^oaa_v1_[A-Za-z0-9_-]{43}$")
        self.assertIn("events:pessoal:read", self.escopos)
        self.assertIn("events:pessoal:create", self.escopos)
        self.assertNotIn("events:pessoal:delete", self.escopos)
