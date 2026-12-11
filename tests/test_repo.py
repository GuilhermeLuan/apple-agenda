"""Testes dos repositórios (INI-12) sobre o esquema real da migração 001."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agenda.storage.db import connect, init_db
from agenda.storage.repo import (
    CONFLITANTE,
    EM_VOO,
    LIVRE,
    REPLAY,
    AuditRepo,
    CalendarsRepo,
    IdempotencyRepo,
    ResourcesRepo,
    ShardRepo,
    agora_utc,
    de_ts,
    para_ts,
    resource_id,
    transacao,
)

TS = "2026-12-11T12:00:00Z"
HREF = "https://p171-caldav.icloud.com/1/calendars/pessoal/evt-1.ics"


def ics(uid: str = "uid-1", *, resumo: str = "Reunião de arquitetura", rrule: str | None = None) -> bytes:
    linhas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//teste//PT-BR",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "DTSTART:20261215T170000Z",
        "DTEND:20261215T180000Z",
        f"SUMMARY:{resumo}",
    ]
    if rrule:
        linhas.append(f"RRULE:{rrule}")
    linhas += ["END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(linhas).encode("utf-8")


class RepoTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="agenda-repo-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.caminho = self.dir / "agenda.db"
        self.conn = connect(self.caminho)
        self.addCleanup(self.conn.close)
        init_db(self.conn)

    def outra_conexao(self) -> sqlite3.Connection:
        conn = connect(self.caminho)
        self.addCleanup(conn.close)
        return conn

    def calendario(self, calendar_id: str = "cal_7f3a91c2b4de", nome: str = "Pessoal") -> str:
        CalendarsRepo.upsert_calendar(
            self.conn,
            calendar_id=calendar_id,
            href=f"https://p.example/{calendar_id}/",
            nome=nome,
            tipo="calendar",
            cor="#1E90FF",
            sincronizado_em=TS,
        )
        return calendar_id


class TestCalendars(RepoTestCase):
    def test_upsert_cria_e_atualiza(self) -> None:
        self.calendario()
        CalendarsRepo.upsert_calendar(
            self.conn,
            calendar_id="cal_7f3a91c2b4de",
            href="https://p.example/cal_7f3a91c2b4de/",
            nome="Pessoal (novo)",
            tipo="calendar",
            cor="#FF0000",
            somente_leitura=True,
            sincronizado_em=TS,
        )
        total = self.conn.execute("SELECT COUNT(*) FROM calendars").fetchone()[0]
        self.assertEqual(total, 1)
        linha = CalendarsRepo.get_calendar(self.conn, "cal_7f3a91c2b4de")
        self.assertEqual(linha["nome"], "Pessoal (novo)")
        self.assertEqual(linha["somente_leitura"], 1)

    def test_list_calendars_f1(self) -> None:
        self.calendario("cal_1", "Zebra")
        self.calendario("cal_2", "Abacaxi")
        self.calendario("cal_3", "Lembretes")
        self.conn.execute("UPDATE calendars SET tipo = 'reminders' WHERE calendar_id = 'cal_3'")

        todos = CalendarsRepo.list_calendars(self.conn)
        self.assertEqual([linha["nome"] for linha in todos], ["Abacaxi", "Lembretes", "Zebra"])

        filtrado = CalendarsRepo.list_calendars(self.conn, ids=["cal_1", "cal_3"])
        self.assertEqual([linha["nome"] for linha in filtrado], ["Lembretes", "Zebra"])

        self.assertEqual(CalendarsRepo.list_calendars(self.conn, ids=[]), [])
        lembretes = CalendarsRepo.list_calendars(self.conn, tipo="reminders")
        self.assertEqual([linha["calendar_id"] for linha in lembretes], ["cal_3"])

    def test_apagar_calendario_apaga_recursos(self) -> None:
        calendar_id = self.calendario()
        ResourcesRepo.upsert_resource(
            self.conn, calendar_id=calendar_id, href=HREF, kind="VEVENT", raw_ics=ics()
        )
        CalendarsRepo.delete_calendar(self.conn, calendar_id)
        self.assertEqual(ResourcesRepo.contar(self.conn), 0)


class TestResources(RepoTestCase):
    def test_resource_id_estavel(self) -> None:
        self.assertEqual(resource_id("https://x/1.ics", "VEVENT")[:4], "evt_")
        self.assertEqual(resource_id("https://x/1.ics", "VTODO")[:4], "rem_")
        self.assertEqual(len(resource_id("https://x/1.ics")), 28)
        esperado = hashlib.sha256(b"https://x/1.ics").hexdigest()[:24]
        self.assertEqual(resource_id("https://x/1.ics"), f"evt_{esperado}")

    def test_upsert_grava_blob_byte_a_byte(self) -> None:
        calendar_id = self.calendario()
        conteudo = ics(resumo="Reunião com acentuação e emoji 📅")
        rid = ResourcesRepo.upsert_resource(
            self.conn,
            calendar_id=calendar_id,
            href=HREF,
            kind="VEVENT",
            raw_ics=conteudo,
            uid="uid-1",
            etag='"etag-1"',
        )
        linha = ResourcesRepo.get_resource_por_id(self.conn, rid)
        self.assertEqual(linha["resource_id"], resource_id(HREF, "VEVENT"))
        self.assertIsInstance(linha["raw_ics"], bytes)
        self.assertEqual(hashlib.sha256(linha["raw_ics"]).digest(), hashlib.sha256(conteudo).digest())
        self.assertEqual(linha["etag"], '"etag-1"')

    def test_upsert_repetido_nao_duplica(self) -> None:
        calendar_id = self.calendario()
        for etag in ('"a"', '"b"', '"c"'):
            ResourcesRepo.upsert_resource(
                self.conn,
                calendar_id=calendar_id,
                href=HREF,
                kind="VEVENT",
                raw_ics=ics(),
                uid="uid-1",
                etag=etag,
            )
        self.assertEqual(ResourcesRepo.contar(self.conn), 1)
        linha = ResourcesRepo.get_por_href(self.conn, calendar_id, HREF)
        self.assertEqual(linha["etag"], '"c"')

    def test_mestre_e_override_com_mesmo_uid_convivem(self) -> None:
        """Prova por que o UPSERT não pode ser por (calendar_id, uid)."""
        calendar_id = self.calendario()
        mestre = "https://p.example/serie.ics"
        override = "https://p.example/serie-20261215.ics"
        ResourcesRepo.upsert_resource(
            self.conn,
            calendar_id=calendar_id,
            href=mestre,
            kind="VEVENT",
            raw_ics=ics("uid-serie", rrule="FREQ=WEEKLY"),
            uid="uid-serie",
        )
        ResourcesRepo.upsert_resource(
            self.conn,
            calendar_id=calendar_id,
            href=override,
            kind="VEVENT",
            raw_ics=ics("uid-serie"),
            uid="uid-serie",
        )
        self.assertEqual(ResourcesRepo.contar(self.conn, calendar_id), 2)
        self.assertEqual(ResourcesRepo.contar_recorrentes(self.conn, calendar_id), 1)

    def test_eh_recorrente_marcado_na_gravacao(self) -> None:
        calendar_id = self.calendario()
        ResourcesRepo.upsert_resource(
            self.conn,
            calendar_id=calendar_id,
            href="https://p.example/a.ics",
            kind="VEVENT",
            raw_ics=ics("a"),
        )
        ResourcesRepo.upsert_resource(
            self.conn,
            calendar_id=calendar_id,
            href="https://p.example/b.ics",
            kind="VEVENT",
            raw_ics=ics("b", rrule="FREQ=DAILY;INTERVAL=1"),
        )
        self.assertEqual(ResourcesRepo.contar_recorrentes(self.conn), 1)
        self.assertEqual(ResourcesRepo.contar_recorrentes(self.conn, "cal_inexistente"), 0)

    def test_eh_recorrente_forcado_no_argumento(self) -> None:
        calendar_id = self.calendario()
        ResourcesRepo.upsert_resource(
            self.conn,
            calendar_id=calendar_id,
            href="https://p.example/c.ics",
            kind="VEVENT",
            raw_ics=ics("c"),
            eh_recorrente=True,
        )
        self.assertEqual(ResourcesRepo.contar_recorrentes(self.conn), 1)

    def test_list_hrefs_e_etags(self) -> None:
        calendar_id = self.calendario()
        for indice, etag in enumerate(['"a"', None]):
            ResourcesRepo.upsert_resource(
                self.conn,
                calendar_id=calendar_id,
                href=f"https://p.example/{indice}.ics",
                kind="VEVENT",
                raw_ics=ics(f"u{indice}"),
                etag=etag,
            )
        linhas = ResourcesRepo.list_hrefs_e_etags(self.conn, calendar_id)
        self.assertEqual([linha["href"] for linha in linhas], [f"https://p.example/{i}.ics" for i in range(2)])
        self.assertEqual(linhas[0]["etag"], '"a"')
        self.assertIsNone(linhas[1]["etag"])

    def test_delete_por_href_e_fora_do_propfind(self) -> None:
        calendar_id = self.calendario()
        for indice in range(3):
            ResourcesRepo.upsert_resource(
                self.conn,
                calendar_id=calendar_id,
                href=f"https://p.example/{indice}.ics",
                kind="VEVENT",
                raw_ics=ics(f"u{indice}"),
            )
        apagados = ResourcesRepo.delete_recursos_fora(
            self.conn, calendar_id, ["https://p.example/0.ics"]
        )
        self.assertEqual(apagados, 2)
        self.assertEqual(ResourcesRepo.contar(self.conn, calendar_id), 1)

        self.assertEqual(
            ResourcesRepo.delete_resource_por_href(
                self.conn, calendar_id, "https://p.example/0.ics"
            ),
            1,
        )
        self.assertEqual(
            ResourcesRepo.delete_resource_por_href(
                self.conn, calendar_id, "https://p.example/0.ics"
            ),
            0,
        )

    def test_reconstruir_cache_reproduz_ids(self) -> None:
        calendar_id = self.calendario()
        hrefs = [f"https://p.example/{indice}.ics" for indice in range(5)]
        for indice, href in enumerate(hrefs):
            ResourcesRepo.upsert_resource(
                self.conn, calendar_id=calendar_id, href=href, kind="VEVENT", raw_ics=ics(f"u{indice}")
            )
        antes = sorted(
            linha["resource_id"] for linha in ResourcesRepo.list_resources(self.conn, calendar_id)
        )

        self.conn.execute("DELETE FROM resources")
        self.conn.execute("DELETE FROM calendars")
        self.assertEqual(ResourcesRepo.contar(self.conn), 0)

        self.calendario()
        for indice, href in enumerate(hrefs):
            ResourcesRepo.upsert_resource(
                self.conn, calendar_id=calendar_id, href=href, kind="VEVENT", raw_ics=ics(f"u{indice}")
            )
        depois = sorted(
            linha["resource_id"] for linha in ResourcesRepo.list_resources(self.conn, calendar_id)
        )
        self.assertEqual(antes, depois)

    def test_mil_recursos_em_menos_de_cinco_segundos(self) -> None:
        calendar_id = self.calendario()
        itens = [
            {
                "calendar_id": calendar_id,
                "href": f"https://p.example/{indice}.ics",
                "kind": "VEVENT",
                "raw_ics": ics(f"uid-{indice}", rrule="FREQ=WEEKLY" if indice % 7 == 0 else None),
                "uid": f"uid-{indice}",
                "etag": f'"etag-{indice}"',
            }
            for indice in range(1000)
        ]
        inicio = time.perf_counter()
        total = ResourcesRepo.upsert_muitos(self.conn, itens)
        duracao = time.perf_counter() - inicio
        print(f"\n[volume] 1.000 recursos em {duracao:.2f}s")
        self.assertEqual(total, 1000)
        self.assertEqual(ResourcesRepo.contar(self.conn), 1000)
        self.assertLess(duracao, 5.0)

    def test_nao_copia_titulo_data_ou_local(self) -> None:
        colunas = {linha["name"] for linha in self.conn.execute("PRAGMA table_info(resources)")}
        self.assertEqual(
            colunas,
            {
                "resource_id",
                "calendar_id",
                "href",
                "kind",
                "uid",
                "etag",
                "raw_ics",
                "eh_recorrente",
                "sincronizado_em",
            },
        )


class TestShard(RepoTestCase):
    def test_renovar_e_ler(self) -> None:
        self.assertIsNone(ShardRepo.get_shard(self.conn))
        self.assertIsNone(ShardRepo.get_host_valido(self.conn))

        ShardRepo.renovar_shard(self.conn, "p171-caldav.icloud.com", descoberto_em=TS)
        self.assertEqual(ShardRepo.get_shard(self.conn)["host"], "p171-caldav.icloud.com")
        self.assertEqual(ShardRepo.get_host_valido(self.conn), "p171-caldav.icloud.com")

    def test_renovar_de_novo_faz_upsert(self) -> None:
        ShardRepo.renovar_shard(self.conn, "p171.example", descoberto_em=TS)
        ShardRepo.renovar_shard(self.conn, "p172.example", descoberto_em="2026-12-11T13:00:00Z")
        total = self.conn.execute("SELECT COUNT(*) FROM shard_cache").fetchone()[0]
        self.assertEqual(total, 1)
        self.assertEqual(ShardRepo.get_shard(self.conn)["host"], "p172.example")

    def test_host_expira_em_24h(self) -> None:
        ShardRepo.renovar_shard(self.conn, "p171.example", descoberto_em=TS)
        referencia = de_ts(TS)
        valido = ShardRepo.get_host_valido(
            self.conn, agora=referencia + timedelta(hours=23)
        )
        self.assertEqual(valido, "p171.example")
        expirado = ShardRepo.get_host_valido(
            self.conn, agora=referencia + timedelta(hours=24, seconds=1)
        )
        self.assertIsNone(expirado)

    def test_insert_comum_de_shard_aborta(self) -> None:
        ShardRepo.renovar_shard(self.conn, "p171.example", descoberto_em=TS)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, 'outro', ?)",
                (TS,),
            )


class TestIdempotency(RepoTestCase):
    def test_fluxo_livre_em_voo_replay(self) -> None:
        chave, token, corpo = "chave-1", "tok-1", "hash-abc"
        primeira = IdempotencyRepo.reservar(
            self.conn, chave=chave, token_id=token, rota="/v1/events", body_hash=corpo
        )
        self.assertEqual(primeira.estado, LIVRE)
        self.assertTrue(primeira.liberada)

        segunda = IdempotencyRepo.reservar(
            self.conn, chave=chave, token_id=token, rota="/v1/events", body_hash=corpo
        )
        self.assertEqual(segunda.estado, EM_VOO)

        self.assertEqual(
            IdempotencyRepo.concluir(
                self.conn,
                chave=chave,
                token_id=token,
                status=201,
                resposta_json={"ok": True, "id": "evt_1"},
            ),
            1,
        )
        terceira = IdempotencyRepo.reservar(
            self.conn, chave=chave, token_id=token, rota="/v1/events", body_hash=corpo
        )
        self.assertEqual(terceira.estado, REPLAY)
        self.assertEqual(terceira.status, 201)
        self.assertIn("evt_1", terceira.resposta_json)

    def test_corpo_diferente_e_conflito(self) -> None:
        IdempotencyRepo.reservar(
            self.conn, chave="k", token_id="t", rota="/v1/events", body_hash="hash-1"
        )
        conflito = IdempotencyRepo.reservar(
            self.conn, chave="k", token_id="t", rota="/v1/events", body_hash="hash-2"
        )
        self.assertEqual(conflito.estado, CONFLITANTE)

    def test_chave_e_por_token(self) -> None:
        IdempotencyRepo.reservar(
            self.conn, chave="k", token_id="t1", rota="/v1/events", body_hash="h"
        )
        outro = IdempotencyRepo.reservar(
            self.conn, chave="k", token_id="t2", rota="/v1/events", body_hash="h"
        )
        self.assertEqual(outro.estado, LIVRE)

    def test_expira_em_24h(self) -> None:
        momento = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        IdempotencyRepo.reservar(
            self.conn, chave="k", token_id="t", rota="/v1/events", body_hash="h", agora=momento
        )
        linha = IdempotencyRepo.get(self.conn, "k", "t")
        self.assertEqual(linha["criado_em"], "2026-12-11T12:00:00Z")
        self.assertEqual(linha["expira_em"], "2026-12-12T12:00:00Z")

    def test_duas_conexoes_um_ganha_outro_ve_em_voo(self) -> None:
        outra = self.outra_conexao()
        primeira = IdempotencyRepo.reservar(
            self.conn, chave="k", token_id="t", rota="/v1/events", body_hash="h"
        )
        segunda = IdempotencyRepo.reservar(
            outra, chave="k", token_id="t", rota="/v1/events", body_hash="h"
        )
        self.assertEqual(primeira.estado, LIVRE)
        self.assertEqual(segunda.estado, EM_VOO)

    def test_corrida_de_cinco_threads_so_uma_reserva(self) -> None:
        estados: list[str] = []
        trava = threading.Lock()
        barreira = threading.Barrier(5)

        def reservar() -> None:
            conn = connect(self.caminho)
            try:
                barreira.wait()
                reserva = IdempotencyRepo.reservar(
                    conn, chave="corrida", token_id="t", rota="/v1/events", body_hash="h"
                )
                with trava:
                    estados.append(reserva.estado)
            finally:
                conn.close()

        threads = [threading.Thread(target=reservar) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(estados), 5)
        self.assertEqual(estados.count(LIVRE), 1)
        self.assertEqual(estados.count(EM_VOO), 4)

    def test_orfaos_de_crash_viram_failed(self) -> None:
        antigo = datetime.now(timezone.utc) - timedelta(minutes=10)
        IdempotencyRepo.reservar(
            self.conn, chave="velha", token_id="t", rota="/v1/events", body_hash="h", agora=antigo
        )
        IdempotencyRepo.reservar(
            self.conn, chave="nova", token_id="t", rota="/v1/events", body_hash="h"
        )
        self.assertEqual(IdempotencyRepo.marcar_orfaos_failed(self.conn), 1)
        self.assertEqual(IdempotencyRepo.get(self.conn, "velha", "t")["status"], 503)
        self.assertIsNone(IdempotencyRepo.get(self.conn, "nova", "t")["status"])


class TestAudit(RepoTestCase):
    def test_pending_e_fechamento(self) -> None:
        audit_id = AuditRepo.registrar_pending(
            self.conn,
            categoria="escrita",
            acao="event.create",
            agente="resumo-diario",
            token_id="tok-1",
            recurso_tipo="event",
            recurso_id="evt_1",
            calendar_id="cal_1",
            depois={"title": "Reunião", "start": TS},
            request_id="req_1",
        )
        linha = AuditRepo.get(self.conn, audit_id)
        self.assertEqual(linha["resultado"], "pending")
        self.assertIn("Reunião", linha["depois"])

        self.assertEqual(
            AuditRepo.fechar_resultado(
                self.conn, audit_id, resultado="success", http_status=201, etag='"etag-1"'
            ),
            1,
        )
        linha = AuditRepo.get(self.conn, audit_id)
        self.assertEqual(linha["resultado"], "success")
        self.assertEqual(linha["http_status"], 201)
        self.assertEqual(linha["etag"], '"etag-1"')
        self.assertEqual(linha["acao"], "event.create")

    def test_fechar_nao_aceita_segundo_update(self) -> None:
        audit_id = AuditRepo.registrar_pending(self.conn, categoria="escrita", acao="event.create")
        AuditRepo.fechar_resultado(self.conn, audit_id, resultado="failed", erro_codigo="APPLE_INDISPONIVEL")
        with self.assertRaises(sqlite3.IntegrityError):
            AuditRepo.fechar_resultado(self.conn, audit_id, resultado="success")

    def test_marcar_orfaos_unknown_so_toca_pending(self) -> None:
        pending = AuditRepo.registrar_pending(
            self.conn, categoria="escrita", acao="event.create"
        )
        concluido = AuditRepo.registrar_pending(
            self.conn, categoria="escrita", acao="event.update", resultado="success"
        )
        self.assertEqual(AuditRepo.marcar_orfaos_unknown(self.conn), 1)
        self.assertEqual(AuditRepo.get(self.conn, pending)["resultado"], "unknown")
        self.assertEqual(AuditRepo.get(self.conn, concluido)["resultado"], "success")
        self.assertEqual(AuditRepo.marcar_orfaos_unknown(self.conn), 0)

    def test_marcar_orfaos_nao_muda_outra_coluna(self) -> None:
        audit_id = AuditRepo.registrar_pending(
            self.conn, categoria="escrita", acao="event.create", http_status=500
        )
        AuditRepo.marcar_orfaos_unknown(self.conn)
        linha = AuditRepo.get(self.conn, audit_id)
        self.assertEqual(linha["resultado"], "unknown")
        self.assertEqual(linha["http_status"], 500)

    def test_consultar_por_periodo_e_filtros(self) -> None:
        AuditRepo.registrar_pending(
            self.conn, categoria="escrita", acao="event.create", agente="a",
            ts="2026-12-01T10:00:00Z", resultado="success",
        )
        AuditRepo.registrar_pending(
            self.conn, categoria="escrita", acao="reminder.complete", agente="b",
            ts="2026-12-02T10:00:00Z", resultado="success",
        )
        AuditRepo.registrar_pending(
            self.conn, categoria="leitura", acao="events.list", agente="a",
            ts="2026-12-02T11:00:00Z", resultado="success",
        )
        AuditRepo.registrar_pending(
            self.conn, categoria="escrita", acao="event.create", agente="a",
            ts="2026-12-03T10:00:00Z", resultado="pending",
        )

        linhas = AuditRepo.consultar(
            self.conn, de="2026-12-01T00:00:00Z", ate="2026-12-04T00:00:00Z"
        )
        self.assertEqual(len(linhas), 2)
        self.assertEqual([linha["acao"] for linha in linhas],
                         ["reminder.complete", "event.create"])

        por_agente = AuditRepo.consultar(
            self.conn, de="2026-12-01T00:00:00Z", ate="2026-12-04T00:00:00Z", agente="a"
        )
        self.assertEqual(len(por_agente), 1)

        por_acao = AuditRepo.consultar(
            self.conn, de="2026-12-01T00:00:00Z", ate="2026-12-04T00:00:00Z",
            acao="reminder.complete",
        )
        self.assertEqual(len(por_acao), 1)

        vazio = AuditRepo.consultar(
            self.conn, de="2026-12-05T00:00:00Z", ate="2026-12-06T00:00:00Z"
        )
        self.assertEqual(vazio, [])

    def test_cursor_nao_repete_nem_pula_linha(self) -> None:
        for indice in range(5):
            AuditRepo.registrar_pending(
                self.conn,
                categoria="escrita",
                acao="event.create",
                agente=f"agente-{indice}",
                ts="2026-12-11T12:00:00Z",
                resultado="success",
            )

        vistos: list[int] = []
        cursor = None
        while True:
            pagina = AuditRepo.consultar(
                self.conn,
                de="2026-12-11T00:00:00Z",
                ate="2026-12-12T00:00:00Z",
                limite=2,
                cursor=cursor,
            )
            if not pagina:
                break
            vistos.extend(linha["audit_id"] for linha in pagina)
            cursor = pagina[-1]["audit_id"]

        self.assertEqual(len(vistos), 5)
        self.assertEqual(len(set(vistos)), 5)
        self.assertEqual(vistos, sorted(vistos, reverse=True))

    def test_delete_fora_do_purge_continua_barrado(self) -> None:
        AuditRepo.registrar_pending(self.conn, categoria="escrita", acao="event.create")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM audit_log")


class TestMigracao002(RepoTestCase):
    def test_banco_v1_sobe_para_v2_e_fecha_auditoria(self) -> None:
        """Banco criado só com a 001 (versão já em uso) recebe a 002 no boot."""
        from agenda.storage import db as storage_db

        migracoes = self.dir / "migracoes-v1"
        migracoes.mkdir()
        shutil.copy(
            Path(storage_db.MIGRATIONS_DIR) / "001_inicial.sql",
            migracoes / "001_inicial.sql",
        )

        original = storage_db.MIGRATIONS_DIR
        storage_db.MIGRATIONS_DIR = migracoes
        self.addCleanup(setattr, storage_db, "MIGRATIONS_DIR", original)

        v1 = connect(self.dir / "antigo.db")
        self.addCleanup(v1.close)
        self.assertEqual(init_db(v1), 1)
        audit_id = AuditRepo.registrar_pending(v1, categoria="escrita", acao="event.create")
        with self.assertRaises(sqlite3.IntegrityError):
            AuditRepo.fechar_resultado(v1, audit_id, resultado="success")

        storage_db.MIGRATIONS_DIR = original
        self.assertEqual(init_db(v1), 2)
        AuditRepo.fechar_resultado(v1, audit_id, resultado="success", http_status=201)
        self.assertEqual(AuditRepo.get(v1, audit_id)["resultado"], "success")


class TestTransacao(RepoTestCase):
    def test_rollback_nao_deixa_lixo(self) -> None:
        calendar_id = self.calendario()
        with self.assertRaises(RuntimeError):
            with transacao(self.conn):
                ResourcesRepo.upsert_resource(
                    self.conn,
                    calendar_id=calendar_id,
                    href="https://p.example/x.ics",
                    kind="VEVENT",
                    raw_ics=ics(),
                )
                raise RuntimeError("falha no meio do lote")
        self.assertEqual(ResourcesRepo.contar(self.conn), 0)

    def test_transacao_aninhada_participa_da_externa(self) -> None:
        calendar_id = self.calendario()
        with transacao(self.conn):
            ResourcesRepo.upsert_resource(
                self.conn, calendar_id=calendar_id, href="https://p.example/a.ics",
                kind="VEVENT", raw_ics=ics("a"),
            )
            with transacao(self.conn):
                ResourcesRepo.upsert_resource(
                    self.conn, calendar_id=calendar_id, href="https://p.example/b.ics",
                    kind="VEVENT", raw_ics=ics("b"),
                )
        self.assertEqual(ResourcesRepo.contar(self.conn), 2)
        self.assertFalse(self.conn.in_transaction)

    def test_agora_utc_no_formato_do_banco(self) -> None:
        texto = agora_utc()
        self.assertEqual(len(texto), 20)
        self.assertTrue(texto.endswith("Z"))
        self.assertEqual(para_ts(de_ts(texto)), texto)


if __name__ == "__main__":
    unittest.main()
