"""Testes de segurança, limites HTTP, redaction e robustez da v1."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

from agenda import tokens
from agenda.handlers.health import health as health_handler
from agenda.log_redaction import redigir_texto
from agenda.server import configurar_log
from agenda.storage.repo import IdempotencyRepo, ResourcesRepo
from tests.test_http_v1 import (
    H_LEMBRETES,
    H_PESSOAL,
    V1Base,
    fixture,
    ics_evento,
    ics_lembrete,
)


class EscopoCentralTest(V1Base):
    def test_tabela_de_rotas_nega_token_so_leitura(self) -> None:
        self.semear_calendarios()
        leitura = self.emitir("leitura", (
            "events:pessoal:read", "reminders:lembretes:read",
        ))
        # GET permitido
        self.assert_ok(self.req(
            "GET", "/v1/events", token=leitura,
            params={"from": "2026-12-15", "to": "2026-12-15"},
        ))
        self.assert_ok(self.req("GET", "/v1/reminders", token=leitura))
        # Escritas negadas sem escopo, sem tocar a Apple
        chave = str(uuid.uuid4())
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/events", token=leitura,
            json_body={
                "calendar_id": "qualquer", "title": "X",
                "start": "2026-12-15T14:00:00-03:00",
                "end": "2026-12-15T15:00:00-03:00",
            },
            headers={"Idempotency-Key": chave},
        ), "ESCOPO_INSUFICIENTE", 403)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/reminders", token=leitura,
            json_body={"list_id": "qualquer", "title": "X"},
            headers={"Idempotency-Key": chave},
        ), "ESCOPO_INSUFICIENTE", 403)
        self.servidor.limiter.reset()
        self.assert_erro(self.req(
            "POST", "/v1/reminders/rem_000000000000000000000000/complete",
            token=leitura, json_body={},
        ), "ESCOPO_INSUFICIENTE", 403)
        self.assertEqual(self.apple.puts, 0)

    def test_audit_read_nao_acessa_agenda(self) -> None:
        operador = self.emitir("op", ("audit:read",), operador=True)
        self.semear_calendarios()
        self.assert_erro(self.req(
            "GET", "/v1/calendars", token=operador
        ), "ESCOPO_INSUFICIENTE", 403)
        self.assert_erro(self.req(
            "GET", "/v1/events", token=operador,
            params={"from": "2026-12-15", "to": "2026-12-15"},
        ), "ESCOPO_INSUFICIENTE", 403)
        self.assert_ok(self.req("GET", "/v1/audit", token=operador))

    def test_alias_fora_do_escopo_nao_vaza_na_listagem(self) -> None:
        token = self.emitir("so-pessoal", ("events:pessoal:read",))
        data = self.assert_ok(self.req("GET", "/v1/calendars", token=token))
        self.assertEqual([i["name"] for i in data["items"]], ["Pessoal"])


class EndurecimentoHttpTest(V1Base):
    def test_metodos_desconhecidos_e_head_405(self) -> None:
        for metodo in ("OPTIONS", "TRACE", "PUT", "PATCH", "DELETE"):
            r = self.req(metodo, "/v1/health")
            self.assertEqual(r.status, 405, (metodo, r.body))
            self.assertEqual(r.json["error"]["code"], "METODO_NAO_PERMITIDO")
        r = self.req("HEAD", "/v1/health")
        self.assertEqual(r.status, 405)
        self.assertEqual(r.headers.get("x-request-id", "")[:4], "req_")

    def test_host_origin_e_headers_de_resposta(self) -> None:
        r = self.req("GET", "/v1/health", headers={"Origin": "http://evil.tld"})
        self.assertEqual(r.status, 403)
        self.assertEqual(r.json["error"]["code"], "ORIGEM_PROIBIDA")
        r = self.req("GET", "/v1/health", headers={"Host": "evil.tld"})
        self.assertEqual(r.status, 421)
        self.assertEqual(r.json["error"]["code"], "HOST_INVALIDO")
        r = self.req("GET", "/v1/health")
        self.assertEqual(r.headers.get("content-security-policy"), "default-src 'none'")
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r.headers.get("cache-control"), "no-store")
        self.assertNotIn("access-control-allow-origin", r.headers)
        self.assertTrue(r.headers.get("x-request-id", "").startswith("req_"))
        self.assertNotRegex(r.headers.get("server", ""), r"\d")

    def test_limites_de_cabecalho_url_e_corpo(self) -> None:
        # 51 cabeçalhos -> 431
        headers = {f"X-T{i}": "1" for i in range(48)}
        r = self.req("GET", "/v1/health", headers=headers)
        self.assertEqual(r.status, 431, r.body)
        self.assertEqual(r.json["error"]["code"], "CABECALHOS_EXCEDIDOS")
        # cabeçalho gigante -> 431
        r = self.req("GET", "/v1/health", headers={"X-Grande": "x" * 9000})
        self.assertEqual(r.status, 431, r.body)
        # URL grande -> 400 REQUISICAO_INVALIDA
        r = self.req("GET", "/v1/health?" + "a" * 2050)
        self.assertEqual(r.status, 400, r.body)
        # corpo > 64 KiB -> 413
        r = self.req("POST", "/v1/events", body=b"x" * (64 * 1024 + 1),
                     headers={"Content-Type": "application/json"})
        self.assertEqual(r.status, 413, r.body)
        self.assertEqual(r.json["error"]["code"], "PAYLOAD_EXCEDIDO")
        # Transfer-Encoding -> 400
        r = self.req("POST", "/v1/events", body=b"{}",
                     headers={"Content-Type": "application/json",
                              "Transfer-Encoding": "chunked"})
        self.assertEqual(r.status, 400, r.body)

    def test_content_type_e_json_estrito(self) -> None:
        self.semear_calendarios()
        self.servidor.limiter.reset()
        r = self.req("POST", "/v1/events", body=b"{}",
                     headers={"Content-Type": "text/plain",
                              "Idempotency-Key": str(uuid.uuid4())})
        self.assertEqual(r.status, 415, r.body)
        self.assertEqual(r.json["error"]["code"], "TIPO_CONTEUDO_INVALIDO")

        def post_raw(raw: bytes):
            self.servidor.limiter.reset()
            return self.req(
                "POST", "/v1/events", body=raw,
                headers={"Content-Type": "application/json",
                         "Idempotency-Key": str(uuid.uuid4())},
            )

        for bruto in (
            b"{",                         # malformado
            b'{"a":1,"a":2}',             # chave duplicada
            b'{"x": "\\ud800"}',          # surrogate inválido
            b'\xff\xfe',                  # UTF-8 inválido
            b'{"title": "X", "start": {}}',  # tipo errado
        ):
            r = post_raw(bruto)
            self.assertEqual(r.status, 400, (bruto, r.body))
            self.assertIn(
                r.json["error"]["code"],
                ("REQUISICAO_INVALIDA", "VALIDACAO_FALHOU", "PARAMETROS_OBRIGATORIOS"),
            )

    def test_rate_limit_health_e_audit_com_retry_after(self) -> None:
        self.servidor.limiter.reset()
        status = [self.req("GET", "/v1/health").status for _ in range(7)]
        self.assertIn(429, status)
        # a última deve ser 429 com os headers exigidos
        r = self.req("GET", "/v1/health")
        self.assertEqual(r.status, 429)
        self.assertEqual(r.json["error"]["code"], "LIMITE_REQUISICOES")
        self.assertIn("retry-after", r.headers)
        self.assertEqual(r.headers.get("x-ratelimit-remaining"), "0")
        self.servidor.limiter.reset()

    def test_rate_limit_frontier_auth_failure(self) -> None:
        self.servidor.limiter.reset()
        for _ in range(5):
            self.assertEqual(self.req("GET", "/v1/health", token=None).status, 401)
        r = self.req("GET", "/v1/health", token=None)
        self.assertEqual(r.status, 429)
        self.assertIn("retry-after", r.headers)


class IdempotenciaHttpTest(V1Base):
    def setUp(self) -> None:
        super().setUp()
        self.cals = self.semear_calendarios()
        self.cal = self.cals["Pessoal"]

    def corpo(self, title: str = "Evento"):
        return {
            "calendar_id": self.cal,
            "title": title,
            "start": "2026-12-15T14:00:00-03:00",
            "end": "2026-12-15T15:00:00-03:00",
        }

    def test_mesma_chave_em_rotas_diferentes_e_independente(self) -> None:
        chave = str(uuid.uuid4())
        self.servidor.limiter.reset()
        e = self.req("POST", "/v1/events", json_body=self.corpo(),
                     headers={"Idempotency-Key": chave})
        self.assert_ok(e, 201)
        self.servidor.limiter.reset()
        r = self.req("POST", "/v1/reminders",
                     json_body={"list_id": self.cals["Lembretes"], "title": "L"},
                     headers={"Idempotency-Key": chave})
        self.assert_ok(r, 201)
        self.assertEqual(self.apple.puts, 2)

    def test_erro_de_validacao_replay_terminal(self) -> None:
        chave = str(uuid.uuid4())
        corpo = self.corpo()
        del corpo["title"]
        self.servidor.limiter.reset()
        r1 = self.req("POST", "/v1/events", json_body=corpo,
                      headers={"Idempotency-Key": chave})
        self.assert_erro(r1, "PARAMETROS_OBRIGATORIOS", 400)
        r2 = self.req("POST", "/v1/events", json_body=corpo,
                      headers={"Idempotency-Key": chave})
        self.assert_erro(r2, "PARAMETROS_OBRIGATORIOS", 400)
        self.assertEqual(r2.headers.get("idempotent-replay"), "true")
        self.assertEqual(self.apple.puts, 0)

    def test_concorrencia_mesma_chave_cria_um_evento(self) -> None:
        chave = str(uuid.uuid4())
        entrou = threading.Event()
        soltar = threading.Event()
        original = self.apple.put_recurso

        def put_lento(*args, **kwargs):
            entrou.set()
            soltar.wait(timeout=5)
            return original(*args, **kwargs)

        with mock.patch("agenda.caldav.put_recurso", put_lento):
            resultados = []

            def primeiro():
                resultados.append(self.req(
                    "POST", "/v1/events", json_body=self.corpo(),
                    headers={"Idempotency-Key": chave},
                ))

            t = threading.Thread(target=primeiro)
            t.start()
            self.assertTrue(entrou.wait(timeout=5))
            self.servidor.limiter.reset()
            segundo = self.req("POST", "/v1/events", json_body=self.corpo(),
                               headers={"Idempotency-Key": chave})
            self.assert_erro(segundo, "IDEMPOTENCIA_EM_VOO", 409)
            soltar.set()
            t.join(timeout=10)
        self.assertEqual(len(resultados), 1)
        self.assert_ok(resultados[0], 201)
        self.assertEqual(self.apple.puts, 1)

    def test_orfaos_de_crash_no_boot_viram_503(self) -> None:
        from agenda.server import _preparar_banco

        antigo = datetime.now(timezone.utc) - timedelta(minutes=10)
        IdempotencyRepo.reservar(
            self.conn, chave="orfa-chave", token_id="t", rota="/v1/events",
            body_hash="h", agora=antigo,
        )
        self.conn.execute(
            "INSERT INTO audit_log (ts, categoria, acao, resultado) "
            "VALUES ('2026-12-11T12:00:00Z', 'escrita', 'event.create', 'pending')"
        )
        _preparar_banco(self.settings)
        linha = IdempotencyRepo.get(self.conn, "orfa-chave", "t", "/v1/events")
        self.assertEqual(linha["status"], 503)
        self.assertIn("CONFIRMACAO_PENDENTE", linha["resposta_json"])
        audits = list(self.conn.execute(
            "SELECT resultado FROM audit_log WHERE acao='event.create'"
        ))
        self.assertEqual(audits[0]["resultado"], "unknown")

    def test_inflight_antigo_503_confirmacao_pendente(self) -> None:
        antigo = datetime.now(timezone.utc) - timedelta(minutes=10)
        reserva = IdempotencyRepo.reservar(
            self.conn, chave="velha", token_id="t", rota="/v1/events",
            body_hash="h", agora=antigo,
        )
        self.assertEqual(reserva.estado, "livre")
        agora = IdempotencyRepo.reservar(
            self.conn, chave="velha", token_id="t", rota="/v1/events",
            body_hash="h",
        )
        self.assertEqual(agora.estado, "replay")
        self.assertEqual(agora.status, 503)
        self.assertIn("CONFIRMACAO_PENDENTE", agora.resposta_json)


class RedactionTest(V1Base):
    def test_senha_canario_nao_aparece_em_log_resposta_ou_banco(self) -> None:
        configurar_log(self.settings)
        token = self.token
        # 401, 400 e erro interno
        self.req("GET", "/v1/health", token="oaa_v1_" + "x" * 43)
        self.servidor.limiter.reset()
        self.req("POST", "/v1/events", body=b"{",
                 headers={"Content-Type": "application/json",
                          "Idempotency-Key": str(uuid.uuid4())})
        self.servidor.limiter.reset()

        def explode(ctx, params):
            import logging

            logging.getLogger("agenda.teste").exception(
                "falha com Authorization: Bearer %s e Basic abcdef", token
            )
            raise RuntimeError("erro com senha-canario-v1 e token " + token)

        self.router.add("GET", "/v1/explode", explode, scopes=("events:*:read",))
        self.req("GET", "/v1/explode")

        log_path = self.settings.logs_dir / "app.log"
        texto = log_path.read_text(encoding="utf-8")
        self.assertNotIn("senha-canario-v1", texto)
        self.assertNotIn(token, texto)
        self.assertNotIn("oaa_v1_" + "x" * 43, texto)
        self.assertIn("[REDACTED]", texto)
        # banco não guarda senha nem token em claro
        arquivos = b""
        for caminho in self.settings.db_path.parent.iterdir():
            if caminho.is_file():
                arquivos += caminho.read_bytes()
        self.assertNotIn(b"senha-canario-v1", arquivos)
        self.assertNotIn(token.encode(), arquivos)

    def test_redigir_padroes(self) -> None:
        texto = "Authorization: Bearer oaa_v1_abcdefghijklmnop Basic QWxhZGRpbjpvcGVu password=segredo"
        saida = redigir_texto(texto)
        for segredo in ("oaa_v1_abcdefghijklmnop", "QWxhZGRpbjpvcGVu", "segredo"):
            self.assertNotIn(segredo, saida)
        self.assertIn("[REDACTED]", saida)


class SaudeAtivaTest(V1Base):
    def test_verificar_saude_ok_e_degradado_sem_chamar_apple_no_endpoint(self) -> None:
        from agenda.handlers import health as h

        estado = h.verificar_saude(self.settings)
        self.assertEqual(estado["apple_credential"]["status"], "ok")
        self.assertEqual(estado["caldav"]["status"], "ok")
        with mock.patch("agenda.caldav.propfind_calendarios",
                        side_effect=AssertionError("health não pode chamar Apple")):
            data = self.assert_ok(self.req("GET", "/v1/health"))
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["checks"]["caldav"]["status"], "ok")

        # credencial inválida -> degraded com motivo de uma linha
        from agenda.caldav import CredencialAppleInvalida

        self.apple.erro_calendarios = CredencialAppleInvalida()
        estado = h.verificar_saude(self.settings)
        self.assertEqual(estado["apple_credential"]["status"], "error")
        data = self.assert_ok(self.req("GET", "/v1/health"))
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["checks"]["apple_credential"]["message"],
                         "Credencial recusada pela Apple")

        from agenda.caldav import AppleIndisponivel

        self.apple.erro_calendarios = AppleIndisponivel()
        estado = h.verificar_saude(self.settings)
        self.assertEqual(estado["caldav"]["status"], "error")
        data = self.assert_ok(self.req("GET", "/v1/health"))
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["checks"]["apple_credential"]["message"],
                         "Sem conexão com a Apple")

    def test_ciclo_de_alerta_uma_vez_por_incidente(self) -> None:
        from agenda.handlers import health as h

        estado = {
            "apple_credential": {"status": "error", "message": "Sem conexão com a Apple"},
            "caldav": {"status": "error", "message": "Sem conexão com o shard"},
        }
        with self.assertLogs("agenda.saude", level="ERROR") as logs:
            self.assertFalse(h.avaliar_alerta_agora(self.settings, estado, 1000.0))
            self.assertTrue(h.avaliar_alerta_agora(self.settings, estado, 1000.0 + 15 * 60))
            self.assertFalse(h.avaliar_alerta_agora(self.settings, estado, 1000.0 + 16 * 60))
        self.assertEqual(len(logs.output), 1)
        self.assertFalse(h.avaliar_alerta_agora(
            self.settings, {"apple_credential": {"status": "ok"}, "caldav": {"status": "ok"}},
            2000.0,
        ))


class MaisRotasTest(V1Base):
    def setUp(self) -> None:
        super().setUp()
        self.cals = self.semear_calendarios()
        self.cal = self.cals["Pessoal"]

    def test_evento_rdate_422(self) -> None:
        bruto = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//x//PT-BR\r\n"
            "BEGIN:VEVENT\r\nUID:rdate-1\r\nDTSTART:20261215T170000Z\r\n"
            "DTEND:20261215T180000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\n"
            "RDATE:20261220T140000Z\r\nSUMMARY:X\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        ).encode("utf-8")
        self.apple.seed(H_PESSOAL, "rdate.ics", bruto)
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-12-15", "to": "2026-12-20"}
        ), "RECORRENCIA_NAO_SUPORTADA", 422)

    def test_1000_ocorrencias_422(self) -> None:
        for indice in range(12):
            self.apple.seed(H_PESSOAL, f"s{indice}.ics", ics_evento(
                f"s-{indice}", inicio="20260101T120000Z", fim="20260101T130000Z",
                rrule="FREQ=DAILY;COUNT=200",
            ))
        self.assert_erro(self.req(
            "GET", "/v1/events", params={"from": "2026-01-01", "to": "2026-03-31"}
        ), "RESULTADO_MUITO_GRANDE", 422)

    def test_consulta_pesada_limitada(self) -> None:
        self.servidor.limiter.reset()
        r1 = self.req("GET", "/v1/events",
                      params={"from": "2026-01-01", "to": "2026-03-01"})
        self.assert_ok(r1)
        r2 = self.req("GET", "/v1/events",
                      params={"from": "2026-01-01", "to": "2026-03-01"})
        self.assert_erro(r2, "LIMITE_REQUISICOES", 429)
        self.assertIn("retry-after", r2.headers)

    def test_evento_replay_com_mesmo_corpo_e_campos_extras(self) -> None:
        self.servidor.limiter.reset()
        base = {
            "calendar_id": self.cal,
            "title": "X",
            "start": "2026-12-15T14:00:00-03:00",
            "end": "2026-12-15T15:00:00-03:00",
            "campo_desconhecido": 1,
        }
        self.assert_erro(self.req(
            "POST", "/v1/events", json_body=base,
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ), "VALIDACAO_FALHOU", 400)

    def test_lembrete_sem_list_id_com_uma_lista(self) -> None:
        self.servidor.limiter.reset()
        r = self.req("POST", "/v1/reminders",
                     json_body={"title": "Sem list_id"},
                     headers={"Idempotency-Key": str(uuid.uuid4())})
        data = self.assert_ok(r, 201)
        self.assertEqual(data["list_id"], self.cals["Lembretes"])
        self.assertIsNone(data["due"])


if __name__ == "__main__":
    unittest.main()
