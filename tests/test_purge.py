"""Testes do purge de retenção em lotes (INI-20)."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agenda.storage.db import connect, init_db
from agenda.storage.purge import RETENCOES, ResultadoPurge, purgar
from agenda.storage.repo import AuditRepo, para_ts, transacao

AGORA = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)


def ts_ha(dias: float = 0, segundos: float = 0) -> str:
    return para_ts(AGORA - timedelta(days=dias, seconds=segundos))


class PurgeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="agenda-purge-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.conn = connect(self.dir / "agenda.db")
        self.addCleanup(self.conn.close)
        init_db(self.conn)

    def auditoria(self, categoria: str, ts: str, acao: str = "event.create") -> int:
        return AuditRepo.registrar_pending(
            self.conn, categoria=categoria, acao=acao, ts=ts, resultado="success"
        )

    def total_audit(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]

    def rodar(self, **kwargs) -> ResultadoPurge:
        kwargs.setdefault("agora", AGORA)
        kwargs.setdefault("pausa", 0)
        return purgar(self.conn, **kwargs)


class TestRetencoes(PurgeTestCase):
    def test_prazos_dos_documentos(self) -> None:
        """02 §6.2 e 05 §7: escrita e admin 90 dias; leitura e autenticacao 30."""
        self.assertEqual(RETENCOES["escrita"], timedelta(days=90))
        self.assertEqual(RETENCOES["admin"], timedelta(days=90))
        self.assertEqual(RETENCOES["leitura"], timedelta(days=30))
        self.assertEqual(RETENCOES["autenticacao"], timedelta(days=30))

    def test_cada_categoria_respeita_o_proprio_prazo(self) -> None:
        # vencidos (um segundo além do prazo)
        vencidos = {
            "escrita": self.auditoria("escrita", ts_ha(dias=90, segundos=1)),
            "admin": self.auditoria("admin", ts_ha(dias=90, segundos=1)),
            "leitura": self.auditoria("leitura", ts_ha(dias=30, segundos=1)),
            "autenticacao": self.auditoria("autenticacao", ts_ha(dias=30, segundos=1)),
        }
        # no limite exato ficam: o corte é `<`
        na_borda = {
            "escrita": self.auditoria("escrita", ts_ha(dias=90)),
            "admin": self.auditoria("admin", ts_ha(dias=90)),
            "leitura": self.auditoria("leitura", ts_ha(dias=30)),
            "autenticacao": self.auditoria("autenticacao", ts_ha(dias=30)),
        }
        # dentro do prazo: 89 dias para escrita, 29 para leitura
        dentro = {
            "escrita": self.auditoria("escrita", ts_ha(dias=89)),
            "admin": self.auditoria("admin", ts_ha(dias=89)),
            "leitura": self.auditoria("leitura", ts_ha(dias=29)),
            "autenticacao": self.auditoria("autenticacao", ts_ha(dias=29)),
        }

        resultado = self.rodar()

        self.assertEqual(
            resultado.por_categoria,
            {"escrita": 1, "admin": 1, "leitura": 1, "autenticacao": 1},
        )
        restantes = {
            linha[0] for linha in self.conn.execute("SELECT audit_id FROM audit_log")
        }
        for audit_id in vencidos.values():
            self.assertNotIn(audit_id, restantes)
        for audit_id in list(na_borda.values()) + list(dentro.values()):
            self.assertIn(audit_id, restantes)

    def test_linha_recem_criada_nao_e_apagada(self) -> None:
        recente = self.auditoria("leitura", para_ts(AGORA - timedelta(seconds=1)))
        agora_mesmo = self.auditoria("escrita", para_ts(AGORA))
        resultado = self.rodar()
        self.assertEqual(resultado.auditados, 0)
        restantes = {linha[0] for linha in self.conn.execute("SELECT audit_id FROM audit_log")}
        self.assertEqual(restantes, {recente, agora_mesmo})

    def test_categoria_de_escrita_antiga_sai_e_leitura_recente_fica(self) -> None:
        velha = self.auditoria("escrita", ts_ha(dias=120))
        recente_leitura = self.auditoria("leitura", ts_ha(dias=10))
        resultado = self.rodar()
        self.assertEqual(resultado.por_categoria["escrita"], 1)
        self.assertEqual(resultado.por_categoria["leitura"], 0)
        restantes = {linha[0] for linha in self.conn.execute("SELECT audit_id FROM audit_log")}
        self.assertEqual(restantes, {recente_leitura})
        self.assertNotIn(velha, restantes)


class TestGatilho(PurgeTestCase):
    def test_delete_fora_do_purge_ctx_continua_abortando(self) -> None:
        self.auditoria("escrita", ts_ha(dias=200))
        with self.assertRaises(sqlite3.IntegrityError) as erro:
            self.conn.execute("DELETE FROM audit_log")
        self.assertIn("fora do purge", str(erro.exception))
        self.assertEqual(self.total_audit(), 1)

    def test_purge_ctx_nao_fica_para_tras(self) -> None:
        self.auditoria("escrita", ts_ha(dias=200))
        self.rodar()
        restantes = self.conn.execute("SELECT COUNT(*) FROM purge_ctx").fetchone()[0]
        self.assertEqual(restantes, 0)
        # a porta fechou de novo: DELETE solto aborta
        self.auditoria("escrita", ts_ha(dias=200))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM audit_log")

    def test_falha_no_meio_do_lote_desfaz_tudo(self) -> None:
        for _ in range(3):
            self.auditoria("escrita", ts_ha(dias=200))
        self.conn.execute(
            "CREATE TRIGGER bloqueia_purge BEFORE DELETE ON audit_log "
            "WHEN EXISTS (SELECT 1 FROM purge_ctx) "
            "BEGIN SELECT RAISE(ABORT, 'falha simulada'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.rodar()
        self.assertEqual(self.total_audit(), 3)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM purge_ctx").fetchone()[0], 0
        )


class TestIdempotenciaDoPurge(PurgeTestCase):
    def test_duas_execucoes_a_segunda_apaga_zero(self) -> None:
        self.auditoria("escrita", ts_ha(dias=200))
        self.auditoria("leitura", ts_ha(dias=60))

        primeira = self.rodar()
        self.assertEqual(primeira.total, 2)

        segunda = self.rodar()
        self.assertEqual(segunda.total, 0)
        self.assertEqual(segunda.auditados, 0)
        self.assertEqual(segunda.idempotencia, 0)

    def test_idempotency_vencida_sai_e_a_viva_fica(self) -> None:
        inserir = (
            "INSERT INTO idempotency (chave, token_id, rota, body_hash, status, "
            "criado_em, expira_em) VALUES (?, ?, '/v1/events', 'h', 201, ?, ?)"
        )
        self.conn.execute(inserir, ("velha", "t1", ts_ha(dias=2), ts_ha(dias=1)))
        self.conn.execute(inserir, ("velha", "t2", ts_ha(dias=2), ts_ha(dias=1)))
        self.conn.execute(
            inserir, ("viva", "t1", para_ts(AGORA), para_ts(AGORA + timedelta(hours=23)))
        )

        resultado = self.rodar()
        self.assertEqual(resultado.idempotencia, 2)
        restantes = {
            (linha[0], linha[1])
            for linha in self.conn.execute("SELECT chave, token_id FROM idempotency")
        }
        self.assertEqual(restantes, {("viva", "t1")})


class TestLotes(PurgeTestCase):
    def test_nenhuma_transacao_passa_do_lote(self) -> None:
        with transacao(self.conn):
            for _ in range(400):
                self.auditoria("escrita", ts_ha(dias=200))

        resultado = self.rodar(lote=100)
        self.assertEqual(resultado.por_categoria["escrita"], 400)
        self.assertEqual(resultado.maior_lote, 100)
        self.assertEqual(resultado.lotes_por_categoria["escrita"], 4)
        self.assertEqual(resultado.lotes, 4)
        self.assertEqual(self.total_audit(), 0)

    def test_lote_maior_que_o_volume_termina_em_uma_transacao(self) -> None:
        with transacao(self.conn):
            for _ in range(400):
                self.auditoria("escrita", ts_ha(dias=200))
        resultado = self.rodar(lote=500)
        self.assertEqual(resultado.por_categoria["escrita"], 400)
        self.assertEqual(resultado.lotes_por_categoria["escrita"], 1)
        self.assertEqual(resultado.lotes, 1)
        self.assertEqual(resultado.maior_lote, 400)

    def test_volume_cinco_mil_linhas(self) -> None:
        inicio = time.perf_counter()
        with transacao(self.conn):
            for _ in range(400):
                self.auditoria("escrita", ts_ha(dias=200))
            for indice in range(4600):
                categoria = ("escrita", "leitura", "autenticacao", "admin")[indice % 4]
                self.auditoria(categoria, ts_ha(dias=1))
        montagem = time.perf_counter() - inicio
        self.assertEqual(self.total_audit(), 5000)

        inicio = time.perf_counter()
        resultado = self.rodar(lote=100)
        duracao = time.perf_counter() - inicio
        print(
            f"\n[volume] 5.000 linhas montadas em {montagem:.2f}s; "
            f"purge de 400 em {duracao:.2f}s, "
            f"{resultado.lotes_por_categoria['escrita']} transacoes, "
            f"maior lote {resultado.maior_lote}"
        )

        self.assertEqual(resultado.auditados, 400)
        self.assertEqual(resultado.maior_lote, 100)
        self.assertEqual(resultado.lotes_por_categoria["escrita"], 4)
        self.assertLessEqual(resultado.maior_lote, resultado.lotes * 100)
        self.assertEqual(self.total_audit(), 4600)

    def test_lote_invalido_recusa(self) -> None:
        with self.assertRaises(ValueError):
            purgar(self.conn, agora=AGORA, lote=0)


if __name__ == "__main__":
    unittest.main()
