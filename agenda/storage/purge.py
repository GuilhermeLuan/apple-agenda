"""Purge de retenção em lotes.

Contrato: `docs/05-dados.md` §7 (rotina e prazos) e `docs/02-seguranca.md` §6.2
(retenção por categoria, DELETE só pela porta do `purge_ctx`).

Regras que este módulo respeita:
- o gatilho `audit_delete_so_no_purge` só deixa apagar auditoria com a linha
  `purge_ctx (id = 1)` presente na mesma transação;
- cada transação apaga no máximo `lote` linhas, para não segurar o write lock
  de um serviço em uso;
- a linha `purge_ctx` sai antes do `COMMIT`, inclusive quando algo falha
  (rollback desfaz o INSERT junto).
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from agenda.storage.repo import para_ts, transacao

# Prazos do 02 §6.2 e da tabela do 05 §7. O documento manda: escrita e
# administração 90 dias; leitura e falha de autenticação 30 dias.
RETENCOES: dict[str, timedelta] = {
    "escrita": timedelta(days=90),
    "admin": timedelta(days=90),
    "leitura": timedelta(days=30),
    "autenticacao": timedelta(days=30),
}

LOTE_PADRAO = 500
PAUSA_PADRAO = 0.2


@dataclass
class ResultadoPurge:
    """O que uma execução apagou, e em quantas transações."""

    por_categoria: dict[str, int] = field(default_factory=dict)
    lotes_por_categoria: dict[str, int] = field(default_factory=dict)
    idempotencia: int = 0
    lotes: int = 0
    maior_lote: int = 0

    @property
    def auditados(self) -> int:
        return sum(self.por_categoria.values())

    @property
    def total(self) -> int:
        return self.auditados + self.idempotencia

    def resumo(self) -> dict[str, object]:
        return {
            "audit": self.auditados,
            "por_categoria": dict(self.por_categoria),
            "lotes_por_categoria": dict(self.lotes_por_categoria),
            "idempotencia": self.idempotencia,
            "lotes": self.lotes,
            "maior_lote": self.maior_lote,
        }


def purgar(
    conn: sqlite3.Connection,
    *,
    agora: datetime | None = None,
    lote: int = LOTE_PADRAO,
    pausa: float = PAUSA_PADRAO,
    dormir: Callable[[float], None] = time.sleep,
) -> ResultadoPurge:
    """Apaga o que passou do prazo, em lotes, e devolve a contagem.

    `agora` existe para o teste congelar o relógio; em produção é o instante da
    execução. Idempotente: a segunda execução apaga zero.
    """
    if lote < 1:
        raise ValueError("lote precisa ser >= 1")

    referencia = _utc(agora)
    resultado = ResultadoPurge()

    for categoria, retencao in RETENCOES.items():
        corte = para_ts(referencia - retencao)
        inicio = resultado.lotes
        apagados = _purgar_categoria(conn, categoria, corte, lote, pausa, dormir, resultado)
        resultado.por_categoria[categoria] = apagados
        resultado.lotes_por_categoria[categoria] = resultado.lotes - inicio

    resultado.idempotencia = _purgar_idempotencia(
        conn, para_ts(referencia), lote, pausa, dormir, resultado
    )
    return resultado


def _purgar_categoria(
    conn: sqlite3.Connection,
    categoria: str,
    corte: str,
    lote: int,
    pausa: float,
    dormir: Callable[[float], None],
    resultado: ResultadoPurge,
) -> int:
    total = 0
    # A checagem fora da transação evita abrir e fechar uma transação vazia só
    # para descobrir que o lote anterior foi o último. Novo registro vencido
    # não nasce no meio do purge: `ts` já passou.
    while _tem_vencido(
        conn, "SELECT 1 FROM audit_log WHERE categoria = ? AND ts < ? LIMIT 1", (categoria, corte)
    ):
        apagados = _apagar_lote(
            conn,
            """
            DELETE FROM audit_log
            WHERE audit_id IN (
                SELECT audit_id FROM audit_log
                WHERE categoria = ? AND ts < ?
                ORDER BY ts, audit_id
                LIMIT ?
            )
            """,
            (categoria, corte, lote),
            lote,
            resultado,
        )
        total += apagados
        if apagados == 0:
            break
        if pausa:
            dormir(pausa)
    return total


def _purgar_idempotencia(
    conn: sqlite3.Connection,
    agora: str,
    lote: int,
    pausa: float,
    dormir: Callable[[float], None],
    resultado: ResultadoPurge,
) -> int:
    """Reserva vencida não precisa do `purge_ctx`: o gatilho só cobre o audit.

    O corte é por `rowid`: a PK é `(chave, token_id)`, então filtrar por `chave`
    apagaria mais de um token na mesma chave e furaria o tamanho do lote.
    """
    total = 0
    while _tem_vencido(
        conn, "SELECT 1 FROM idempotency WHERE expira_em < ? LIMIT 1", (agora,)
    ):
        apagados = _apagar_lote(
            conn,
            """
            DELETE FROM idempotency
            WHERE rowid IN (
                SELECT rowid FROM idempotency
                WHERE expira_em < ?
                ORDER BY expira_em, rowid
                LIMIT ?
            )
            """,
            (agora, lote),
            lote,
            resultado,
        )
        total += apagados
        if apagados == 0:
            break
        if pausa:
            dormir(pausa)
    return total


def _tem_vencido(conn: sqlite3.Connection, sql: str, parametros: tuple) -> bool:
    return conn.execute(sql, parametros).fetchone() is not None


def _apagar_lote(
    conn: sqlite3.Connection,
    sql: str,
    parametros: tuple,
    lote: int,
    resultado: ResultadoPurge,
) -> int:
    """Uma transação por lote: marca o `purge_ctx`, apaga, desmarca."""
    with transacao(conn):
        conn.execute(
            "INSERT INTO purge_ctx (id) VALUES (1) ON CONFLICT(id) DO NOTHING"
        )
        apagados = conn.execute(sql, parametros).rowcount
        conn.execute("DELETE FROM purge_ctx WHERE id = 1")

    resultado.lotes += 1
    if apagados > resultado.maior_lote:
        resultado.maior_lote = apagados
    if apagados > lote:  # pragma: no cover - guarda contra regressão do lote
        raise AssertionError(f"lote de {apagados} passou do limite {lote}")
    return apagados


def _utc(momento: datetime | None) -> datetime:
    if momento is None:
        return datetime.now(timezone.utc)
    if momento.tzinfo is None:
        return momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(timezone.utc)


__all__ = [
    "LOTE_PADRAO",
    "PAUSA_PADRAO",
    "RETENCOES",
    "ResultadoPurge",
    "purgar",
]
