"""Repositórios finos sobre o esquema de `agenda.storage.db`.

Contrato: `docs/06-interfaces.md` §8 (classes e `conn` como primeiro argumento),
`docs/05-dados.md` §3 (colunas) e §9 (consultas críticas).

Regra da camada: nenhum método decide regra de negócio, nenhum método chama a
Apple, nenhum método copia título, data ou local para coluna própria.
`resources` guarda o `.ics` cru, byte a byte.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

FORMATO_TS = "%Y-%m-%dT%H:%M:%SZ"

PREFIXO_RESOURCE = {"VEVENT": "evt_", "VTODO": "rem_"}

# tamanho do id estável: 24 hex (96 bits), conforme 03 §5.7
_HEX_ID = 24

# estados de `reservar`
LIVRE = "livre"
EM_VOO = "em_voo"
REPLAY = "replay"
CONFLITANTE = "conflitante"

_NAO_ENVIADO = object()


def agora_utc() -> str:
    """Agora em UTC no único formato aceito pelas colunas de tempo."""
    return datetime.now(timezone.utc).strftime(FORMATO_TS)


def para_ts(momento: datetime) -> str:
    """Converte um datetime para o formato do banco (assume UTC se não houver fuso)."""
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(timezone.utc).strftime(FORMATO_TS)


def de_ts(texto: str) -> datetime:
    """Lê uma coluna de tempo do banco."""
    return datetime.strptime(texto, FORMATO_TS).replace(tzinfo=timezone.utc)


def resource_id(href: str, kind: str = "VEVENT") -> str:
    """Id estável de um recurso: prefixo por tipo + SHA-256 do href (03 §5.7)."""
    try:
        prefixo = PREFIXO_RESOURCE[kind]
    except KeyError as erro:
        raise ValueError(f"kind invalido: {kind!r}; use VEVENT ou VTODO") from erro
    digest = hashlib.sha256(href.encode("utf-8")).hexdigest()[:_HEX_ID]
    return f"{prefixo}{digest}"


@contextmanager
def transacao(conn: sqlite3.Connection) -> Iterator[None]:
    """Transação explícita; aninhada, apenas participa da externa."""
    if conn.in_transaction:
        yield
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _json_ou_texto(valor: Any) -> Any:
    """Snapshot vai como JSON compacto; texto e NULL passam direto."""
    if valor is None or isinstance(valor, str):
        return valor
    if isinstance(valor, (bytes, bytearray)):
        raise TypeError("snapshot nao pode ser bytes; use dict, list ou str")
    return json.dumps(valor, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class CalendarsRepo:
    """Metadados de calendário e de lista de lembretes (cache descartável)."""

    @staticmethod
    def upsert_calendar(
        conn: sqlite3.Connection,
        *,
        calendar_id: str,
        href: str,
        nome: str,
        tipo: str,
        cor: str | None = None,
        somente_leitura: bool = False,
        sincronizado_em: str | None = None,
    ) -> str:
        conn.execute(
            """
            INSERT INTO calendars (calendar_id, href, nome, tipo, cor,
                                   somente_leitura, sincronizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(calendar_id) DO UPDATE SET
                href            = excluded.href,
                nome            = excluded.nome,
                tipo            = excluded.tipo,
                cor             = excluded.cor,
                somente_leitura = excluded.somente_leitura,
                sincronizado_em = excluded.sincronizado_em
            """,
            (
                calendar_id,
                href,
                nome,
                tipo,
                cor,
                int(bool(somente_leitura)),
                sincronizado_em or agora_utc(),
            ),
        )
        return calendar_id

    @staticmethod
    def get_calendar(conn: sqlite3.Connection, calendar_id: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM calendars WHERE calendar_id = ?", (calendar_id,)
        ).fetchone()

    @staticmethod
    def get_por_href(conn: sqlite3.Connection, href: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM calendars WHERE href = ?", (href,)).fetchone()

    @staticmethod
    def list_calendars(
        conn: sqlite3.Connection,
        *,
        ids: Iterable[str] | None = None,
        tipo: str | None = None,
    ) -> list[sqlite3.Row]:
        """F1 (05 §9): calendários visíveis, opcionalmente restritos por id e tipo."""
        sql = (
            "SELECT calendar_id, nome, tipo, cor, somente_leitura "
            "FROM calendars WHERE 1 = 1"
        )
        parametros: list[Any] = []

        if ids is not None:
            lista = list(ids)
            if not lista:
                return []
            sql += f" AND calendar_id IN ({', '.join('?' for _ in lista)})"
            parametros.extend(lista)

        if tipo is not None:
            sql += " AND tipo = ?"
            parametros.append(tipo)

        sql += " ORDER BY nome"
        return list(conn.execute(sql, parametros))

    @staticmethod
    def list_completos(
        conn: sqlite3.Connection, *, tipo: str | None = None
    ) -> list[sqlite3.Row]:
        """Linhas completas (com href e sincronizado_em) para os handlers."""
        if tipo is None:
            return list(
                conn.execute(
                    "SELECT * FROM calendars ORDER BY nome"
                )
            )
        return list(
            conn.execute(
                "SELECT * FROM calendars WHERE tipo = ? ORDER BY nome", (tipo,)
            )
        )

    @staticmethod
    def delete_calendar(conn: sqlite3.Connection, calendar_id: str) -> int:
        """Apaga o calendário; `resources` cai por ON DELETE CASCADE."""
        cur = conn.execute("DELETE FROM calendars WHERE calendar_id = ?", (calendar_id,))
        return cur.rowcount


class ResourcesRepo:
    """Cache cru dos `.ics`. Chave natural real: `(calendar_id, href)`.

    `uid` não é único: mestre e overrides de uma série compartilham o mesmo UID
    com hrefs diferentes (03 §5.4), então o UPSERT usa `(calendar_id, href)`,
    que é o que o esquema garante com UNIQUE.
    """

    @staticmethod
    def upsert_resource(
        conn: sqlite3.Connection,
        *,
        calendar_id: str,
        href: str,
        kind: str,
        raw_ics: bytes,
        uid: str | None = None,
        etag: str | None = None,
        sincronizado_em: str | None = None,
        eh_recorrente: bool | None = None,
    ) -> str:
        """Grava ou atualiza um recurso e devolve o `resource_id` estável."""
        if not isinstance(raw_ics, (bytes, bytearray, memoryview)):
            raise TypeError("raw_ics precisa ser bytes, sem decodificacao")
        conteudo = bytes(raw_ics)
        rid = resource_id(href, kind)
        recorrente = (
            int(bool(eh_recorrente))
            if eh_recorrente is not None
            else int(b"RRULE" in conteudo.upper())
        )

        conn.execute(
            """
            INSERT INTO resources (resource_id, calendar_id, href, kind, uid, etag,
                                   raw_ics, eh_recorrente, sincronizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(calendar_id, href) DO UPDATE SET
                resource_id     = excluded.resource_id,
                kind            = excluded.kind,
                uid             = excluded.uid,
                etag            = excluded.etag,
                raw_ics         = excluded.raw_ics,
                eh_recorrente   = excluded.eh_recorrente,
                sincronizado_em = excluded.sincronizado_em
            """,
            (
                rid,
                calendar_id,
                href,
                kind,
                uid,
                etag,
                conteudo,
                recorrente,
                sincronizado_em or agora_utc(),
            ),
        )
        return rid

    @classmethod
    def upsert_muitos(
        cls, conn: sqlite3.Connection, itens: Iterable[Mapping[str, Any]]
    ) -> int:
        """Grava um lote numa única transação; sem commit por linha."""
        total = 0
        with transacao(conn):
            for item in itens:
                cls.upsert_resource(conn, **item)
                total += 1
        return total

    @staticmethod
    def get_resource_por_id(
        conn: sqlite3.Connection, resource_id_: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM resources WHERE resource_id = ?", (resource_id_,)
        ).fetchone()

    @staticmethod
    def get_por_href(
        conn: sqlite3.Connection, calendar_id: str, href: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM resources WHERE calendar_id = ? AND href = ?",
            (calendar_id, href),
        ).fetchone()

    @staticmethod
    def list_resources(
        conn: sqlite3.Connection, calendar_id: str
    ) -> list[sqlite3.Row]:
        return list(
            conn.execute(
                "SELECT * FROM resources WHERE calendar_id = ? ORDER BY resource_id",
                (calendar_id,),
            )
        )

    @staticmethod
    def list_hrefs_e_etags(
        conn: sqlite3.Connection, calendar_id: str
    ) -> list[sqlite3.Row]:
        """Mapa href -> etag para a sincronização incremental (03 §5.2)."""
        return list(
            conn.execute(
                "SELECT resource_id, href, etag FROM resources "
                "WHERE calendar_id = ? ORDER BY href",
                (calendar_id,),
            )
        )

    @staticmethod
    def delete_resource_por_href(
        conn: sqlite3.Connection, calendar_id: str, href: str
    ) -> int:
        cur = conn.execute(
            "DELETE FROM resources WHERE calendar_id = ? AND href = ?",
            (calendar_id, href),
        )
        return cur.rowcount

    @staticmethod
    def delete_recursos_fora(
        conn: sqlite3.Connection, calendar_id: str, hrefs: Iterable[str]
    ) -> int:
        """Remove do cache o href que não veio no PROPFIND."""
        mantidos = list(hrefs)
        with transacao(conn):
            if mantidos:
                marcas = ", ".join("?" for _ in mantidos)
                cur = conn.execute(
                    f"DELETE FROM resources WHERE calendar_id = ? "
                    f"AND href NOT IN ({marcas})",
                    (calendar_id, *mantidos),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM resources WHERE calendar_id = ?", (calendar_id,)
                )
        return cur.rowcount

    @staticmethod
    def contar_recorrentes(
        conn: sqlite3.Connection, calendar_id: str | None = None
    ) -> int:
        if calendar_id is None:
            linha = conn.execute(
                "SELECT COUNT(*) FROM resources WHERE eh_recorrente = 1"
            ).fetchone()
        else:
            linha = conn.execute(
                "SELECT COUNT(*) FROM resources WHERE eh_recorrente = 1 "
                "AND calendar_id = ?",
                (calendar_id,),
            ).fetchone()
        return int(linha[0])

    @staticmethod
    def contar(conn: sqlite3.Connection, calendar_id: str | None = None) -> int:
        if calendar_id is None:
            linha = conn.execute("SELECT COUNT(*) FROM resources").fetchone()
        else:
            linha = conn.execute(
                "SELECT COUNT(*) FROM resources WHERE calendar_id = ?", (calendar_id,)
            ).fetchone()
        return int(linha[0])


class ShardRepo:
    """Descoberta do shard: uma linha só (03 §5.1)."""

    TTL = timedelta(hours=24)

    @staticmethod
    def get_shard(conn: sqlite3.Connection) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM shard_cache WHERE id = 1").fetchone()

    @staticmethod
    def renovar_shard(
        conn: sqlite3.Connection, host: str, *, descoberto_em: str | None = None
    ) -> str:
        """UPSERT em `id = 1`: é o único caminho que o gatilho permite."""
        conn.execute(
            """
            INSERT INTO shard_cache (id, host, descoberto_em) VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                host          = excluded.host,
                descoberto_em = excluded.descoberto_em
            """,
            (host, descoberto_em or agora_utc()),
        )
        return host

    @classmethod
    def get_host_valido(
        cls,
        conn: sqlite3.Connection,
        *,
        agora: datetime | None = None,
        ttl: timedelta | None = None,
    ) -> str | None:
        """Host se a descoberta ainda vale; `None` quando precisa descobrir de novo."""
        linha = cls.get_shard(conn)
        if linha is None:
            return None
        referencia = agora or datetime.now(timezone.utc)
        if referencia.tzinfo is None:
            referencia = referencia.replace(tzinfo=timezone.utc)
        validade = ttl if ttl is not None else cls.TTL
        if referencia - de_ts(linha["descoberto_em"]) >= validade:
            return None
        return str(linha["host"])


@dataclass(frozen=True)
class Reserva:
    """Resultado de `IdempotencyRepo.reservar`.

    `estado` é um de LIVRE, EM_VOO, REPLAY, CONFLITANTE. Em REPLAY, `status` e
    `resposta_json` são a resposta original para devolver ao agente.
    """

    estado: str
    status: int | None = None
    resposta_json: str | None = None

    @property
    def liberada(self) -> bool:
        return self.estado == LIVRE


class IdempotencyRepo:
    """Reserva de chave antes do PUT na Apple (03 §5.6, 05 §9)."""

    VALIDADE = timedelta(hours=24)

    @classmethod
    def reservar(
        cls,
        conn: sqlite3.Connection,
        *,
        chave: str,
        token_id: str,
        body_hash: str,
        rota: str,
        agora: datetime | None = None,
        validade: timedelta | None = None,
    ) -> Reserva:
        """Reserva atômica: um ganha `livre`, os outros veem o que já existe."""
        referencia = agora or datetime.now(timezone.utc)
        expira = para_ts(referencia + (validade or cls.VALIDADE))
        criado = para_ts(referencia)

        with transacao(conn):
            linha = conn.execute(
                "SELECT body_hash, status, resposta_json, criado_em FROM idempotency "
                "WHERE chave = ? AND token_id = ? AND rota = ?",
                (chave, token_id, rota),
            ).fetchone()

            if linha is not None:
                if linha["body_hash"] != body_hash:
                    return Reserva(CONFLITANTE)
                if linha["status"] is None:
                    from agenda.errors import CONFIRMACAO_PENDENTE, mensagem, status_de

                    try:
                        criado_em = datetime.strptime(
                            str(linha["criado_em"]), FORMATO_TS
                        ).replace(tzinfo=timezone.utc)
                    except ValueError:
                        criado_em = referencia
                    if referencia - criado_em > timedelta(minutes=5):
                        corpo = {
                            "ok": False,
                            "error": {
                                "code": CONFIRMACAO_PENDENTE,
                                "message": mensagem(CONFIRMACAO_PENDENTE),
                            },
                        }
                        conn.execute(
                            "UPDATE idempotency SET status = ?, resposta_json = ? "
                            "WHERE chave = ? AND token_id = ? AND rota = ? AND status IS NULL",
                            (
                                status_de(CONFIRMACAO_PENDENTE),
                                _json_ou_texto(corpo),
                                chave,
                                token_id,
                                rota,
                            ),
                        )
                        return Reserva(
                            REPLAY,
                            status_de(CONFIRMACAO_PENDENTE),
                            _json_ou_texto(corpo),
                        )
                    return Reserva(EM_VOO)
                return Reserva(REPLAY, linha["status"], linha["resposta_json"])

            conn.execute(
                "INSERT INTO idempotency (chave, token_id, rota, body_hash, status, "
                "criado_em, expira_em) VALUES (?, ?, ?, ?, NULL, ?, ?)",
                (chave, token_id, rota, body_hash, criado, expira),
            )
            return Reserva(LIVRE)

    @staticmethod
    def concluir(
        conn: sqlite3.Connection,
        *,
        chave: str,
        token_id: str,
        status: int,
        resposta_json: str | None = None,
        rota: str | None = None,
        agora: datetime | None = None,
        validade: timedelta | None = None,
    ) -> int:
        """Fecha a reserva com a resposta; devolve quantas linhas mudaram."""
        expira = para_ts(
            (agora or datetime.now(timezone.utc)) + (validade or IdempotencyRepo.VALIDADE)
        )
        sql = (
            "UPDATE idempotency SET status = ?, resposta_json = ?, expira_em = ? "
            "WHERE chave = ? AND token_id = ? AND status IS NULL"
        )
        parametros: list[Any] = [
            status,
            _json_ou_texto(resposta_json),
            expira,
            chave,
            token_id,
        ]
        if rota is not None:
            sql += " AND rota = ?"
            parametros.append(rota)
        cur = conn.execute(sql, parametros)
        return cur.rowcount

    @staticmethod
    def liberar(
        conn: sqlite3.Connection,
        *,
        chave: str,
        token_id: str,
        rota: str,
    ) -> int:
        """Apaga reserva que falhou antes do envio: a chave volta a ficar livre."""
        cur = conn.execute(
            "DELETE FROM idempotency WHERE chave = ? AND token_id = ? AND rota = ? "
            "AND status IS NULL",
            (chave, token_id, rota),
        )
        return cur.rowcount

    @staticmethod
    def get(
        conn: sqlite3.Connection,
        chave: str,
        token_id: str,
        rota: str | None = None,
    ) -> sqlite3.Row | None:
        if rota is None:
            return conn.execute(
                "SELECT * FROM idempotency WHERE chave = ? AND token_id = ? "
                "ORDER BY criado_em LIMIT 1",
                (chave, token_id),
            ).fetchone()
        return conn.execute(
            "SELECT * FROM idempotency WHERE chave = ? AND token_id = ? AND rota = ?",
            (chave, token_id, rota),
        ).fetchone()

    @staticmethod
    def marcar_orfaos_failed(
        conn: sqlite3.Connection,
        *,
        antes_de: datetime | None = None,
        limite: timedelta = timedelta(minutes=5),
    ) -> int:
        """Fecha a reserva órfã de crash com `503 CONFIRMACAO_PENDENTE` (05 §9).

        A chave ficou em voo e o `PUT` pode ter chegado à Apple: o agente tem
        de consultar o id antes de repetir, e não repetir às cegas. Por isso
        não é `409 IDEMPOTENCIA_EM_VOO` (que é "ainda voando, espere") nem
        `503 APPLE_INDISPONIVEL` (que sugere que nada foi escrito).
        """
        from agenda.errors import CONFIRMACAO_PENDENTE, mensagem, status_de

        corpo = {
            "ok": False,
            "error": {
                "code": CONFIRMACAO_PENDENTE,
                "message": mensagem(CONFIRMACAO_PENDENTE),
            },
        }
        corte = para_ts((antes_de or datetime.now(timezone.utc)) - limite)
        cur = conn.execute(
            "UPDATE idempotency SET status = ?, resposta_json = ? "
            "WHERE status IS NULL AND criado_em < ?",
            (status_de(CONFIRMACAO_PENDENTE), _json_ou_texto(corpo), corte),
        )
        return cur.rowcount


class AuditRepo:
    """Auditoria somente inclusão, com a única transição permitida pelo gatilho."""

    @staticmethod
    def registrar_pending(
        conn: sqlite3.Connection,
        *,
        categoria: str,
        acao: str,
        ts: str | None = None,
        request_id: str | None = None,
        token_id: str | None = None,
        agente: str | None = None,
        recurso_tipo: str | None = None,
        recurso_id: str | None = None,
        calendar_id: str | None = None,
        alias: str | None = None,
        uid: str | None = None,
        antes: Any = None,
        depois: Any = None,
        resultado: str = "pending",
        http_status: int | None = None,
        apple_status: int | None = None,
        etag: str | None = None,
        idempotency_key: str | None = None,
        erro_codigo: str | None = None,
        duracao_ms: int | None = None,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO audit_log (ts, categoria, request_id, token_id, agente, acao,
                                   recurso_tipo, recurso_id, calendar_id, alias, uid,
                                   antes, depois, resultado, http_status, apple_status,
                                   etag, idempotency_key, erro_codigo, duracao_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts or agora_utc(),
                categoria,
                request_id,
                token_id,
                agente,
                acao,
                recurso_tipo,
                recurso_id,
                calendar_id,
                alias,
                uid,
                _json_ou_texto(antes),
                _json_ou_texto(depois),
                resultado,
                http_status,
                apple_status,
                etag,
                idempotency_key,
                erro_codigo,
                duracao_ms,
            ),
        )
        return int(cur.lastrowid)

    @staticmethod
    def fechar_resultado(
        conn: sqlite3.Connection,
        audit_id: int,
        *,
        resultado: str,
        http_status: int | None | object = _NAO_ENVIADO,
        apple_status: int | None | object = _NAO_ENVIADO,
        etag: str | None | object = _NAO_ENVIADO,
        erro_codigo: str | None | object = _NAO_ENVIADO,
        duracao_ms: int | None | object = _NAO_ENVIADO,
        depois: Any = _NAO_ENVIADO,
    ) -> int:
        """Fecha o registro. Não toca em `ts`, `acao`, `categoria` nem no resto."""
        campos = {"resultado": resultado}
        opcionais = {
            "http_status": http_status,
            "apple_status": apple_status,
            "etag": etag,
            "erro_codigo": erro_codigo,
            "duracao_ms": duracao_ms,
            "depois": depois,
        }
        for nome, valor in opcionais.items():
            if valor is not _NAO_ENVIADO:
                campos[nome] = _json_ou_texto(valor) if nome == "depois" else valor

        atribuicoes = ", ".join(f"{nome} = ?" for nome in campos)
        cur = conn.execute(
            f"UPDATE audit_log SET {atribuicoes} WHERE audit_id = ?",
            (*campos.values(), audit_id),
        )
        return cur.rowcount

    @staticmethod
    def marcar_orfaos_unknown(conn: sqlite3.Connection) -> int:
        """Boot: `pending` de processo que caiu vira `unknown` (03 §6)."""
        cur = conn.execute(
            "UPDATE audit_log SET resultado = 'unknown' WHERE resultado = 'pending'"
        )
        return cur.rowcount

    @staticmethod
    def consultar(
        conn: sqlite3.Connection,
        *,
        de: str,
        ate: str,
        agente: str | None = None,
        acao: str | None = None,
        limite: int = 50,
        cursor: int | None = None,
        categoria: str = "escrita",
    ) -> list[sqlite3.Row]:
        """F11 (05 §9). Cursor é `audit_id` decrescente: nunca repete linha.

        `pending` fica fora: não é resultado de API (04 §4.9).
        """
        sql = (
            "SELECT audit_id, ts, agente, acao, recurso_tipo, recurso_id, calendar_id, "
            "alias, uid, resultado, request_id, antes, depois "
            "FROM audit_log "
            "WHERE categoria = ? AND resultado IN ('success', 'failed', 'unknown') "
            "AND ts >= ? AND ts < ?"
        )
        parametros: list[Any] = [categoria, de, ate]

        if agente is not None:
            sql += " AND agente = ?"
            parametros.append(agente)
        if acao is not None:
            sql += " AND acao = ?"
            parametros.append(acao)
        if cursor is not None:
            sql += " AND audit_id < ?"
            parametros.append(cursor)

        sql += " ORDER BY audit_id DESC LIMIT ?"
        parametros.append(int(limite))
        return list(conn.execute(sql, parametros))

    @staticmethod
    def get(conn: sqlite3.Connection, audit_id: int) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM audit_log WHERE audit_id = ?", (audit_id,)
        ).fetchone()
