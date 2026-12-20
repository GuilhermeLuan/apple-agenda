"""Testes da camada de banco (INI-3): DDL, índices, gatilhos, migração e backup."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

from agenda.storage import db as storage_db
from agenda.storage.db import (
    SchemaError,
    SchemaMaisNovoError,
    backup,
    connect,
    current_version,
    init_db,
    rollback_to,
)

TABELAS = {
    "schema_version",
    "shard_cache",
    "calendars",
    "resources",
    "tokens",
    "idempotency",
    "audit_log",
    "purge_ctx",
}

INDICES = {
    "idx_resources_uid",
    "idx_audit_ts",
    "idx_audit_categoria_ts",
    "idx_idem_expira",
}

GATILHOS = {"audit_sem_update", "audit_delete_so_no_purge", "shard_uma_linha"}

TS = "2026-12-11T12:00:00Z"


def nomes(conn: sqlite3.Connection, tipo: str) -> set[str]:
    linhas = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'",
        (tipo,),
    )
    return {linha[0] for linha in linhas}


def esquema(conn: sqlite3.Connection) -> list[str]:
    linhas = conn.execute(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
    )
    return sorted(linha[0] for linha in linhas)


class BancoTestCase(unittest.TestCase):
    """Um arquivo de banco migrado por teste, em diretório temporário."""

    def setUp(self) -> None:
        # umask de produção por padrão: 022. O defeito de permissão tem que
        # aparecer aqui, e não só na máquina de quem escreveu o teste.
        umask_anterior = os.umask(0o022)
        self.addCleanup(os.umask, umask_anterior)

        self.dir = Path(tempfile.mkdtemp(prefix="agenda-test-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.caminho = self.dir / "agenda.db"
        self.conn = connect(self.caminho)
        self.addCleanup(self.conn.close)
        self.versao = init_db(self.conn)

    def auditoria(self, resultado: str = "success", **extra) -> int:
        campos = {
            "ts": TS,
            "categoria": "escrita",
            "acao": "event.create",
            "resultado": resultado,
            **extra,
        }
        colunas = ", ".join(campos)
        marcas = ", ".join("?" for _ in campos)
        cur = self.conn.execute(
            f"INSERT INTO audit_log ({colunas}) VALUES ({marcas})",
            tuple(campos.values()),
        )
        return int(cur.lastrowid)

    def resultado(self, audit_id: int) -> str:
        linha = self.conn.execute(
            "SELECT resultado FROM audit_log WHERE audit_id = ?", (audit_id,)
        ).fetchone()
        return str(linha[0])

    def modo(self, caminho: Path) -> int:
        return stat.S_IMODE(caminho.stat().st_mode)

    def calendario(self, calendar_id: str = "cal_7f3a91c2b4de") -> str:
        self.conn.execute(
            "INSERT INTO calendars (calendar_id, href, nome, tipo, sincronizado_em) "
            "VALUES (?, ?, 'Pessoal', 'calendar', ?)",
            (calendar_id, f"https://p.example/{calendar_id}/", TS),
        )
        return calendar_id


class TestEsquema(BancoTestCase):
    def test_migracao_aplicada_uma_vez(self) -> None:
        self.assertEqual(self.versao, 2)
        self.assertEqual(current_version(self.conn), 2)
        self.assertEqual(init_db(self.conn), 2)
        total = self.conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
        self.assertEqual(total, 2)

    def test_quick_check_ok(self) -> None:
        self.assertEqual(self.conn.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_oito_tabelas(self) -> None:
        self.assertEqual(nomes(self.conn, "table"), TABELAS)

    def test_quatro_indices(self) -> None:
        self.assertEqual(nomes(self.conn, "index"), INDICES)

    def test_tres_gatilhos(self) -> None:
        self.assertEqual(nomes(self.conn, "trigger"), GATILHOS)

    def test_pragmas_da_conexao(self) -> None:
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        self.assertEqual(self.conn.execute("PRAGMA synchronous").fetchone()[0], 2)

    def test_strict_recusa_tipo_errado(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, ?, ?)",
                (b"p1.example", TS),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO calendars (calendar_id, href, nome, tipo, somente_leitura, "
                "sincronizado_em) VALUES ('cal_1', 'https://p/1', 'Pessoal', 'calendar', "
                "'talvez', ?)",
                (TS,),
            )

    def test_recriar_do_zero_reproduz_esquema(self) -> None:
        outro = connect(self.dir / "novo.db")
        self.addCleanup(outro.close)
        init_db(outro)
        self.assertEqual(esquema(self.conn), esquema(outro))

        self.assertEqual(rollback_to(self.conn), 0)
        self.assertEqual(current_version(self.conn), 0)
        self.assertEqual(init_db(self.conn), 2)
        self.assertEqual(esquema(self.conn), esquema(outro))


class TestAuditoria(BancoTestCase):
    def test_update_de_identidade_aborta(self) -> None:
        audit_id = self.auditoria(agente="resumo-diario")
        with self.assertRaises(sqlite3.IntegrityError) as erro:
            self.conn.execute(
                "UPDATE audit_log SET acao = 'event.update' WHERE audit_id = ?",
                (audit_id,),
            )
        self.assertIn("somente inclusao", str(erro.exception))

    def test_pending_para_success_passa(self) -> None:
        audit_id = self.auditoria(resultado="pending")
        self.conn.execute(
            "UPDATE audit_log SET resultado = 'success' WHERE audit_id = ?", (audit_id,)
        )
        self.assertEqual(self.resultado(audit_id), "success")

    def test_pending_para_failed_passa(self) -> None:
        audit_id = self.auditoria(resultado="pending")
        self.conn.execute(
            "UPDATE audit_log SET resultado = 'failed', erro_codigo = 'APPLE_INDISPONIVEL', "
            "http_status = 503 WHERE audit_id = ?",
            (audit_id,),
        )
        self.assertEqual(self.resultado(audit_id), "failed")

    def test_pending_para_unknown_passa(self) -> None:
        audit_id = self.auditoria(resultado="pending")
        self.conn.execute(
            "UPDATE audit_log SET resultado = 'unknown' WHERE audit_id = ?", (audit_id,)
        )
        self.assertEqual(self.resultado(audit_id), "unknown")

    def test_success_para_failed_aborta(self) -> None:
        audit_id = self.auditoria(resultado="success")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE audit_log SET resultado = 'failed' WHERE audit_id = ?", (audit_id,)
            )
        self.assertEqual(self.resultado(audit_id), "success")

    def test_failed_para_success_aborta(self) -> None:
        audit_id = self.auditoria(resultado="failed")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE audit_log SET resultado = 'success' WHERE audit_id = ?", (audit_id,)
            )
        self.assertEqual(self.resultado(audit_id), "failed")

    def test_linha_fechada_nao_aceita_nada(self) -> None:
        audit_id = self.auditoria(resultado="success")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE audit_log SET resultado = 'unknown' WHERE audit_id = ?", (audit_id,)
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE audit_log SET http_status = 201 WHERE audit_id = ?", (audit_id,)
            )

    def test_pending_nao_pode_mudar_identidade(self) -> None:
        audit_id = self.auditoria(resultado="pending", antes='{"title":"A"}')
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE audit_log SET resultado = 'unknown', acao = 'event.delete' "
                "WHERE audit_id = ?",
                (audit_id,),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE audit_log SET resultado = 'unknown', antes = NULL "
                "WHERE audit_id = ?",
                (audit_id,),
            )

    def test_delete_fora_do_purge_aborta(self) -> None:
        self.auditoria()
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM audit_log")

    def test_delete_dentro_do_purge_passa(self) -> None:
        self.auditoria()
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("INSERT INTO purge_ctx (id) VALUES (1)")
        self.conn.execute("DELETE FROM audit_log")
        self.conn.execute("DELETE FROM purge_ctx")
        self.conn.execute("COMMIT")
        total = self.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        self.assertEqual(total, 0)

    def test_ts_sem_fracao_de_segundo(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.auditoria(ts="2026-12-11T12:00:00.123Z")
        with self.assertRaises(sqlite3.IntegrityError):
            self.auditoria(ts="2026-12-11 12:00:00")


class TestShardCache(BancoTestCase):
    def test_segundo_insert_comum_aborta(self) -> None:
        self.conn.execute(
            "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, 'p1.example', ?)",
            (TS,),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, 'p2.example', ?)",
                (TS,),
            )

    def test_segunda_linha_aborta(self) -> None:
        self.conn.execute(
            "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, 'p1.example', ?)",
            (TS,),
        )
        with self.assertRaises(sqlite3.IntegrityError) as erro:
            self.conn.execute(
                "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (2, 'p2.example', ?)",
                (TS,),
            )
        self.assertIn("uma linha", str(erro.exception))

    def test_upsert_renova_host(self) -> None:
        self.conn.execute(
            "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, 'p1.example', ?)",
            (TS,),
        )
        self.conn.execute(
            "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, 'p2.example', ?) "
            "ON CONFLICT(id) DO UPDATE SET host = excluded.host, "
            "descoberto_em = excluded.descoberto_em",
            (TS,),
        )
        linha = self.conn.execute("SELECT id, host FROM shard_cache").fetchall()
        self.assertEqual([tuple(linha[0])], [(1, "p2.example")])


class TestRelacoes(BancoTestCase):
    def test_cascade_apaga_recursos(self) -> None:
        calendar_id = self.calendario()
        self.conn.execute(
            "INSERT INTO resources (resource_id, calendar_id, href, kind, raw_ics, "
            "sincronizado_em) VALUES ('evt_1', ?, 'https://p.example/e1.ics', 'VEVENT', ?, ?)",
            (calendar_id, b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", TS),
        )
        self.conn.execute("DELETE FROM calendars WHERE calendar_id = ?", (calendar_id,))
        total = self.conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
        self.assertEqual(total, 0)

    def test_fk_recusa_calendario_inexistente(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO resources (resource_id, calendar_id, href, kind, raw_ics, "
                "sincronizado_em) VALUES ('evt_1', 'cal_nao_existe', 'https://p/e.ics', "
                "'VEVENT', ?, ?)",
                (b"x", TS),
            )


class TestMigracao(BancoTestCase):
    def test_banco_mais_novo_falha_fechado(self) -> None:
        self.conn.execute(
            "INSERT INTO schema_version (versao, aplicado_em) VALUES (99, ?)", (TS,)
        )
        with self.assertRaises(SchemaMaisNovoError) as erro:
            init_db(self.conn)
        self.assertIn("99", str(erro.exception))

    def test_migracao_quebrada_nao_grava_versao(self) -> None:
        migracoes = self.dir / "migrations"
        migracoes.mkdir()
        for nome in ("001_inicial.sql", "002_idempotency_rota.sql"):
            shutil.copy(
                Path(storage_db.MIGRATIONS_DIR) / nome, migracoes / nome
            )
        (migracoes / "003_quebrada.sql").write_text(
            "-- +migrate up\nCREATE TABLE meio (id INTEGER PRIMARY KEY) STRICT;\n"
            "INSERT INTO tabela_que_nao_existe VALUES (1);\n-- +migrate down\nDROP TABLE meio;\n",
            encoding="utf-8",
        )

        original = storage_db.MIGRATIONS_DIR
        storage_db.MIGRATIONS_DIR = migracoes
        self.addCleanup(setattr, storage_db, "MIGRATIONS_DIR", original)

        with self.assertRaises(SchemaError) as erro:
            init_db(self.conn)
        self.assertIn("003", str(erro.exception))
        self.assertEqual(current_version(self.conn), 2)
        self.assertNotIn("meio", nomes(self.conn, "table"))

    def test_rollback_recusa_com_auditoria(self) -> None:
        self.auditoria()
        with self.assertRaises(SchemaError) as erro:
            rollback_to(self.conn)
        self.assertIn("audit_log", str(erro.exception))
        self.assertEqual(current_version(self.conn), 2)


class TestPermissoes(BancoTestCase):
    """Com umask 022, banco e backup ainda precisam sair 600 (03 §6, S23)."""

    def test_banco_e_auxiliares_do_wal_em_600(self) -> None:
        for nome in ("agenda.db", "agenda.db-wal", "agenda.db-shm"):
            caminho = self.dir / nome
            self.assertTrue(caminho.exists(), nome)
            self.assertEqual(oct(self.modo(caminho)), oct(0o600), nome)

    def test_backup_em_600(self) -> None:
        destino = self.dir / "backup.db"
        backup(self.conn, destino)
        self.assertEqual(oct(self.modo(destino)), oct(0o600))
        for sufixo in ("-wal", "-shm"):
            auxiliar = destino.parent / f"{destino.name}{sufixo}"
            if auxiliar.exists():
                self.assertEqual(oct(self.modo(auxiliar)), oct(0o600), auxiliar.name)


class TestBackup(BancoTestCase):
    def test_backup_copia_esquema_e_dados(self) -> None:
        self.calendario()
        destino = self.dir / "backup-2026-12-11.db"
        backup(self.conn, destino)
        self.assertTrue(destino.exists())

        copia = sqlite3.connect(destino)
        self.addCleanup(copia.close)
        self.assertEqual(copia.execute("PRAGMA quick_check").fetchone()[0], "ok")
        self.assertEqual(copia.execute("SELECT COUNT(*) FROM calendars").fetchone()[0], 1)
        self.assertEqual(current_version(copia), 2)

    def test_backup_recusa_sobrescrever(self) -> None:
        destino = self.dir / "backup.db"
        destino.write_bytes(b"nao me apague")
        with self.assertRaises(SchemaError):
            backup(self.conn, destino)
        self.assertEqual(destino.read_bytes(), b"nao me apague")


if __name__ == "__main__":
    unittest.main()
